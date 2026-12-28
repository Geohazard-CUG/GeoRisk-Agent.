from __future__ import annotations

import json
import os
from contextlib import ExitStack
from datetime import datetime, timezone
from pathlib import Path

import numpy as np
import pandas as pd


FEATURE_FILES = {
    "elevation": "elevation.tif",
    "slope": "slope.tif",
    "curvature": "curvature.tif",
    "plan_curvature": "plan_curvature.tif",
    "profile_curvature": "profile_curvature.tif",
    "surface_roughness": "surface_roughness.tif",
    "topographic_relief": "topographic_relief.tif",
    "twi": "twi.tif",
    "rainfall": "rainfall.tif",
    "ndvi": "ndvi.tif",
    "land_use": "land_use.tif",
    "lithology": "lithology.tif",
    "dist_to_fault": "dist_to_fault.tif",
    "dist_to_river": "dist_to_river.tif",
}
ASPECT_FILE = "aspect.tif"
LABEL_FILE = "landslide_locations.tif"
EXCLUDED_FEATURES = {"curvature", "surface_roughness"}
NODATA_VALUE = -9999.0


def _read_window_as_float(source, window) -> np.ndarray:
    masked = source.read(1, window=window, masked=True)
    return masked.astype(np.float32).filled(np.nan)


def _aspect_features(aspect: np.ndarray) -> dict[str, np.ndarray]:
    flat = np.isclose(aspect, -1.0)
    angle = np.where(flat, 0.0, aspect)
    radians = np.deg2rad(angle)
    return {
        "aspect_sin": np.sin(radians).astype(np.float32),
        "aspect_cos": np.cos(radians).astype(np.float32),
        "aspect_flat": flat.astype(np.uint8),
    }


def _configure_rasterio_proj() -> None:
    """Use the PROJ database bundled with the project's Rasterio wheel."""
    import rasterio

    proj_data = Path(rasterio.__file__).resolve().parent / "proj_data"
    if (proj_data / "proj.db").exists():
        os.environ["PROJ_LIB"] = str(proj_data)
        os.environ["PROJ_DATA"] = str(proj_data)


def train_production_model(
    n_estimators: int = 500,
    seed: int = 42,
    samples_dir: str | Path | None = None,
    cv_path: str | Path | None = None,
    output_dir: str | Path | None = None,
) -> dict:
    """Train the final model on all samples after spatial validation."""
    from joblib import dump
    from sklearn.ensemble import RandomForestClassifier

    if n_estimators < 10:
        raise ValueError("n_estimators 至少为 10")
    if samples_dir is None or cv_path is None or output_dir is None:
        raise ValueError(
            "必须显式提供 samples_dir、cv_path 和 output_dir；"
            "不再使用程序目录下的默认成果目录。"
        )

    samples_dir = Path(samples_dir)
    samples_path = samples_dir / "model_samples.csv"
    metadata_path = samples_dir / "model_samples_metadata.json"
    cv_path = Path(cv_path)

    required = (samples_path, metadata_path, cv_path)
    missing = [str(path) for path in required if not path.exists()]
    if missing:
        raise FileNotFoundError(
            "训练生产模型前缺少文件：\n" + "\n".join(missing)
        )

    frame = pd.read_csv(samples_path)
    sample_metadata = json.loads(metadata_path.read_text(encoding="utf-8"))
    cv_result = json.loads(cv_path.read_text(encoding="utf-8"))
    if frame.isna().any().any():
        raise ValueError("样本表包含缺失值")
    if frame["label"].nunique() < 2:
        raise ValueError("全量训练集必须同时包含正负样本")

    features = [
        column
        for column in sample_metadata["feature_columns"]
        if column not in EXCLUDED_FEATURES
    ]
    missing_features = set(features) - set(frame.columns)
    if missing_features:
        raise ValueError(
            f"样本表缺少特征列：{sorted(missing_features)}"
        )

    model = RandomForestClassifier(
        n_estimators=n_estimators,
        class_weight="balanced_subsample",
        min_samples_leaf=2,
        max_features="sqrt",
        random_state=seed,
        n_jobs=-1,
    )
    model.fit(frame[features], frame["label"])
    feature_imputation_values = {
        feature: float(frame[feature].median())
        for feature in features
    }

    output_dir = Path(output_dir)
    output_dir.mkdir(parents=True, exist_ok=False)

    model_path = output_dir / "susceptibility_model.joblib"
    report_path = output_dir / "training_report.json"
    importance_path = output_dir / "feature_importance.csv"

    artifact = {
        "model": model,
        "feature_columns": features,
        "excluded_features": sorted(EXCLUDED_FEATURES),
        "feature_imputation_values": feature_imputation_values,
        "missing_features": sample_metadata.get(
            "missing_features",
            [],
        ),
        "sample_metadata": sample_metadata,
        "cross_validation_summary": cv_result["summary"],
        "training_parameters": {
            "n_estimators": n_estimators,
            "seed": seed,
            "trained_on": "all_samples",
        },
    }
    dump(artifact, model_path, compress=3)

    importance = pd.DataFrame(
        {
            "feature": features,
            "importance": model.feature_importances_,
        }
    ).sort_values("importance", ascending=False)
    importance.to_csv(importance_path, index=False)

    result = {
        "status": "success",
        "training_parameters": artifact["training_parameters"],
        "training_samples": {
            "total": int(len(frame)),
            "positive": int((frame["label"] == 1).sum()),
            "negative": int((frame["label"] == 0).sum()),
        },
        "feature_columns": features,
        "excluded_features": sorted(EXCLUDED_FEATURES),
        "cross_validation_summary": cv_result["summary"],
        "outputs": {
            "model": str(model_path),
            "report": str(report_path),
            "feature_importance": str(importance_path),
        },
    }
    report_path.write_text(
        json.dumps(result, ensure_ascii=False, indent=2),
        encoding="utf-8",
    )
    return result


def predict_susceptibility_raster(
    data_dir: str | Path | None = None,
    model_dir: str | Path | None = None,
    chunk_rows: int = 64,
) -> dict:
    """Predict the full aligned study area in bounded row chunks."""
    import rasterio
    from joblib import load
    from rasterio.windows import Window

    _configure_rasterio_proj()

    if chunk_rows < 1:
        raise ValueError("chunk_rows 必须大于 0")
    if data_dir is None or model_dir is None:
        raise ValueError(
            "必须显式提供 data_dir 和 model_dir；"
            "不再使用程序目录下的默认研究区或模型目录。"
        )

    formal_dir = Path(data_dir)
    model_dir = Path(model_dir)
    model_path = model_dir / "susceptibility_model.joblib"
    if not model_path.exists():
        raise FileNotFoundError(f"找不到生产模型：{model_path}")

    artifact = load(model_path)
    model = artifact["model"]
    features = artifact["feature_columns"]

    output_path = model_dir / "susceptibility.tif"
    metadata_path = model_dir / "prediction_metadata.json"
    if output_path.exists():
        raise FileExistsError(f"易发性栅格已存在：{output_path}")

    feature_source = {
        name: (
            "aspect"
            if name.startswith("aspect_") or name == "aspect_value"
            else name
        )
        for name in features
    }
    required_sources = set(feature_source.values())
    all_files = {
        name: formal_dir / FEATURE_FILES[name]
        for name in required_sources
        if name != "aspect"
        and (formal_dir / FEATURE_FILES[name]).is_file()
    }
    if (
        "aspect" in required_sources
        and (formal_dir / ASPECT_FILE).is_file()
    ):
        all_files["aspect"] = formal_dir / ASPECT_FILE
    label_path = formal_dir / LABEL_FILE
    if label_path.is_file():
        all_files["label"] = label_path
    if not any(name != "label" for name in all_files):
        raise FileNotFoundError(
            "模型需要的影响因子栅格全部缺失，无法执行预测"
        )

    with ExitStack() as stack:
        sources = {
            name: stack.enter_context(rasterio.open(path))
            for name, path in all_files.items()
        }
        reference_name = (
            "label"
            if "label" in sources
            else next(name for name in sources if name != "label")
        )
        reference = sources[reference_name]
        reference_grid = (
            reference.crs,
            reference.width,
            reference.height,
            reference.transform,
        )
        incompatible_sources = []
        for name, source in list(sources.items()):
            if name == reference_name:
                continue
            current_grid = (
                source.crs,
                source.width,
                source.height,
                source.transform,
            )
            if current_grid != reference_grid:
                incompatible_sources.append(name)
                sources.pop(name)

        aspect_representation = (
            sources["aspect"].tags().get(
                "aspect_representation",
                "angles",
            )
            if "aspect" in sources
            else None
        )

        def source_supports_feature(feature_name: str) -> bool:
            source_name = feature_source[feature_name]
            if source_name not in sources:
                return False
            if source_name != "aspect":
                return True
            if aspect_representation == "continuous":
                return feature_name == "aspect_value"
            return feature_name in {
                "aspect_sin",
                "aspect_cos",
                "aspect_flat",
            }

        available_features = [
            name for name in features if source_supports_feature(name)
        ]
        unavailable_features = [
            name for name in features if name not in available_features
        ]
        if not available_features:
            raise FileNotFoundError(
                "模型特征栅格均缺失或网格不一致，无法执行预测"
            )
        fallback_values = (
            artifact.get("feature_imputation_values") or {}
        )

        profile = {
            "driver": "GTiff",
            "width": reference.width,
            "height": reference.height,
            "count": 1,
            "dtype": "float32",
            "crs": reference.crs,
            "transform": reference.transform,
            "nodata": NODATA_VALUE,
            "compress": "LZW",
            "tiled": True,
            "blockxsize": 256,
            "blockysize": 256,
            "BIGTIFF": "IF_SAFER",
        }

        class_breaks_sorted = None
        probabilities_for_stats = []

        with rasterio.open(output_path, "w", **profile) as destination:
            destination.set_band_description(
                1,
                "landslide susceptibility score",
            )
            destination.update_tags(
                model="RandomForestClassifier",
                features=",".join(features),
                score_type="relative susceptibility, not calibrated frequency",
            )

            for row_start in range(0, reference.height, chunk_rows):
                row_count = min(
                    chunk_rows,
                    reference.height - row_start,
                )
                window = Window(
                    0,
                    row_start,
                    reference.width,
                    row_count,
                )

                source_values = {
                    name: _read_window_as_float(source, window)
                    for name, source in sources.items()
                }
                aspect_values = {}
                if "aspect" in source_values:
                    if aspect_representation == "continuous":
                        aspect_values = {
                            "aspect_value": source_values["aspect"]
                        }
                    else:
                        aspect_values = _aspect_features(
                            source_values["aspect"]
                        )

                values = {}
                valid = np.ones(
                    (row_count, reference.width),
                    dtype=bool,
                )
                for name in features:
                    source_name = feature_source[name]
                    if source_name == "aspect" and aspect_values:
                        current = aspect_values.get(name)
                        if current is None:
                            current = np.full(
                                aspect_values["aspect_sin"].shape
                                if "aspect_sin" in aspect_values
                                else aspect_values["aspect_value"].shape,
                                np.nan,
                                dtype=np.float32,
                            )
                    elif source_name in source_values:
                        current = source_values[source_name]
                    else:
                        current = np.full(
                            (row_count, reference.width),
                            np.nan,
                            dtype=np.float32,
                        )
                    if name in available_features:
                        valid &= np.isfinite(current)
                    missing_value = ~np.isfinite(current)
                    fallback = float(
                        fallback_values.get(name, 0.0)
                    )
                    values[name] = np.where(
                        missing_value,
                        fallback if np.isfinite(fallback) else 0.0,
                        current,
                    ).astype(np.float32)
                if "label" in source_values:
                    valid &= np.isfinite(source_values["label"])

                output_chunk = np.full(
                    (row_count, reference.width),
                    NODATA_VALUE,
                    dtype=np.float32,
                )
                if valid.any():
                    matrix = pd.DataFrame(
                        {
                            name: values[name][valid]
                            for name in features
                        },
                        columns=features,
                    )
                    probabilities = model.predict_proba(matrix)[:, 1]
                    output_chunk[valid] = probabilities.astype(np.float32)
                    probabilities_for_stats.append(
                        probabilities.astype(np.float64)
                    )

                destination.write(
                    output_chunk,
                    1,
                    window=window,
                )
                progress = min(
                    100.0,
                    (row_start + row_count)
                    / reference.height
                    * 100.0,
                )
                print(
                    f"预测进度：{progress:5.1f}% "
                    f"({row_start + row_count}/{reference.height} 行)",
                    flush=True,
                )

    if not probabilities_for_stats:
        raise ValueError("整个研究区没有可预测的有效像元")

    probabilities = np.concatenate(probabilities_for_stats)
    class_breaks = np.quantile(
        probabilities,
        [0.45, 0.70, 0.85, 0.95],
    )
    class_breaks_sorted = [
        float(value)
        for value in class_breaks
    ]

    metadata = {
        "status": "success",
        "created_at_utc": datetime.now(timezone.utc).isoformat(),
        "model_path": str(model_path),
        "raster_path": str(output_path),
        "grid": {
            "crs": str(reference_grid[0]),
            "width": int(reference_grid[1]),
            "height": int(reference_grid[2]),
            "transform": list(reference_grid[3]),
        },
        "feature_columns": features,
        "available_feature_columns": available_features,
        "unavailable_feature_columns": unavailable_features,
        "incompatible_or_missing_sources": incompatible_sources,
        "feature_imputation_values": {
            name: float(fallback_values.get(name, 0.0))
            for name in unavailable_features
        },
        "quality_warnings": (
            [
                "以下模型因子缺失或网格不一致，"
                "预测时使用训练中位数兜底："
                + "、".join(unavailable_features)
            ]
            if unavailable_features
            else []
        ),
        "valid_pixels": int(probabilities.size),
        "probability_statistics": {
            "min": float(probabilities.min()),
            "mean": float(probabilities.mean()),
            "median": float(np.median(probabilities)),
            "p90": float(np.quantile(probabilities, 0.90)),
            "p95": float(np.quantile(probabilities, 0.95)),
            "p99": float(np.quantile(probabilities, 0.99)),
            "max": float(probabilities.max()),
        },
        "suggested_quantile_breaks": class_breaks_sorted,
        "suggested_classes": [
            "very_low",
            "low",
            "moderate",
            "high",
            "very_high",
        ],
        "note": (
            "预测值为相对易发性分数，不是已校准的实际发生频率。"
        ),
    }
    metadata_path.write_text(
        json.dumps(metadata, ensure_ascii=False, indent=2),
        encoding="utf-8",
    )
    return metadata
