from __future__ import annotations

import json
import os
from contextlib import ExitStack
from datetime import datetime, timezone
from pathlib import Path

import numpy as np
import pandas as pd

from .calibration import apply_sigmoid_calibrator
from .classification import CLASS_NAMES, classify_scores
from .config import (
    WorkflowConfig,
    discover_feature_availability,
)
from .models import predict_positive_probability


NODATA_VALUE = -9999.0


def _configure_rasterio_proj() -> None:
    import rasterio

    proj_data = Path(rasterio.__file__).resolve().parent / "proj_data"
    if (proj_data / "proj.db").exists():
        os.environ["PROJ_LIB"] = str(proj_data)
        os.environ["PROJ_DATA"] = str(proj_data)


def _read_window(source, window) -> np.ndarray:
    return (
        source.read(1, window=window, masked=True)
        .astype(np.float32)
        .filled(np.nan)
    )


def _aspect_features(aspect: np.ndarray) -> dict[str, np.ndarray]:
    finite = np.isfinite(aspect)
    flat = np.isclose(aspect, -1.0)
    angle = np.where(flat, 0.0, aspect)
    radians = np.deg2rad(angle)
    return {
        "aspect_sin": np.where(
            finite,
            np.sin(radians),
            np.nan,
        ).astype(np.float32),
        "aspect_cos": np.where(
            finite,
            np.cos(radians),
            np.nan,
        ).astype(np.float32),
        "aspect_flat": np.where(
            finite,
            flat.astype(np.float32),
            np.nan,
        ).astype(np.float32),
    }


def _write_probability_raster(
    config: WorkflowConfig,
    model_artifact: dict,
    probability_path: Path,
) -> tuple[list[np.ndarray], int, int, dict]:
    import rasterio
    from rasterio.windows import Window

    model = model_artifact["model"]
    calibrator = model_artifact["calibrator"]
    features = list(model_artifact["feature_columns"])
    availability = discover_feature_availability(config.data_dir)
    feature_files = availability["available_features"]
    feature_roles = availability.get("feature_roles") or {}
    feature_source_files = {
        feature: feature_files[feature]
        for feature in features
        if feature in feature_files
    }
    aspect_features = set(
        feature
        for feature, role in feature_roles.items()
        if role == "aspect"
    )
    aspect_filename = next(
        (
            feature_files[feature]
            for feature in aspect_features
            if feature in feature_files
        ),
        None,
    )
    if (
        aspect_filename is not None
        and "aspect_value" in features
        and "aspect_value" not in feature_source_files
    ):
        feature_source_files["aspect_value"] = aspect_filename
    aspect_feature_names = aspect_features | {"aspect_value"}
    missing_features = [
        feature
        for feature in features
        if feature not in feature_source_files
    ]
    required_files = set(feature_source_files.values())
    if not required_files:
        raise FileNotFoundError(
            "模型需要的影响因子栅格全部缺失，无法执行易发性预测："
            + "、".join(missing_features)
        )

    probability_chunks: list[np.ndarray] = []
    with ExitStack() as stack:
        source_paths = {
            filename: config.data_dir / filename
            for filename in required_files
        }
        label_filename = availability.get("label_file")
        label_path = (
            config.data_dir / label_filename
            if label_filename
            else None
        )
        reference_filename = None
        if label_path is not None and label_path.is_file():
            source_paths[label_filename] = label_path
            reference_filename = label_filename
        else:
            reference_filename = sorted(required_files)[0]

        sources = {}
        unreadable_files = {}
        for filename, path in source_paths.items():
            try:
                sources[filename] = stack.enter_context(
                    rasterio.open(path)
                )
            except (OSError, rasterio.errors.RasterioIOError) as error:
                unreadable_files[filename] = str(error)

        if reference_filename not in sources:
            remaining = next(iter(sources), None)
            if remaining is None:
                raise FileNotFoundError(
                    "没有可读取的因子或标签栅格，无法确定预测网格"
                )
            reference_filename = remaining
        reference = sources[reference_filename]
        grid = (
            reference.crs,
            reference.width,
            reference.height,
            reference.transform,
        )
        incompatible_files = dict(unreadable_files)
        for filename, source in list(sources.items()):
            if filename == reference_filename:
                continue
            if (
                source.crs,
                source.width,
                source.height,
                source.transform,
            ) != grid:
                incompatible_files[filename] = (
                    f"{filename} 与预测参考栅格网格不一致"
                )
                sources.pop(filename)

        if aspect_filename in sources:
            aspect_representation = (
                sources[aspect_filename].tags().get("aspect_representation")
                or availability.get("aspect_representation")
                or ("continuous" if "aspect_value" in features else "angles")
            )
        else:
            aspect_representation = None

        def feature_is_available(feature: str) -> bool:
            filename = feature_source_files.get(feature)
            if filename not in sources:
                return False
            if feature not in aspect_feature_names:
                return True
            if aspect_representation == "continuous":
                return feature == "aspect_value"
            return feature in {
                "aspect_sin",
                "aspect_cos",
                "aspect_flat",
            }

        available_columns = [
            feature for feature in features if feature_is_available(feature)
        ]
        unavailable_columns = [
            feature for feature in features if feature not in available_columns
        ]
        if not available_columns:
            raise FileNotFoundError(
                "模型特征栅格均缺失或网格不一致，无法执行易发性预测："
                + "、".join(unavailable_columns)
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

        with rasterio.open(probability_path, "w", **profile) as output:
            output.set_band_description(
                1,
                "calibrated landslide occurrence probability",
            )
            output.update_tags(
                run_id=model_artifact["run_id"],
                model_id=model_artifact["model_id"],
                probability_type="calibrated relative occurrence probability",
            )
            imputed_cells = 0
            imputed_by_feature = {
                feature: 0 for feature in features
            }
            artifact_imputation = model_artifact.get(
                "feature_imputation_values"
            ) or {}
            metadata_imputation = (
                model_artifact.get("sample_metadata", {}) or {}
            ).get("feature_imputation_values") or {}
            fallback_values = {}
            for feature in features:
                value = artifact_imputation.get(
                    feature,
                    metadata_imputation.get(feature, 0.0),
                )
                try:
                    value = float(value)
                except (TypeError, ValueError):
                    value = 0.0
                fallback_values[feature] = (
                    value if np.isfinite(value) else 0.0
                )

            for row_start in range(
                0,
                reference.height,
                config.chunk_rows,
            ):
                row_count = min(
                    config.chunk_rows,
                    reference.height - row_start,
                )
                window = Window(
                    0,
                    row_start,
                    reference.width,
                    row_count,
                )
                source_values = {
                    filename: _read_window(source, window)
                    for filename, source in sources.items()
                }
                aspect_values = {}
                if aspect_filename in source_values:
                    if aspect_representation == "continuous":
                        aspect_values = {
                            "aspect_value": source_values[
                                aspect_filename
                            ]
                        }
                    else:
                        aspect_values = _aspect_features(
                            source_values[aspect_filename]
                        )

                feature_values = {}
                valid = np.ones(
                    (row_count, reference.width),
                    dtype=bool,
                )
                for feature in features:
                    filename = feature_source_files.get(feature)
                    if (
                        feature in aspect_feature_names
                        and filename == aspect_filename
                        and aspect_values
                    ):
                        values = aspect_values.get(feature)
                        if values is None:
                            values = np.full(
                                (row_count, reference.width),
                                np.nan,
                                dtype=np.float32,
                            )
                    elif filename in source_values:
                        values = source_values[filename]
                    else:
                        values = np.full(
                            (row_count, reference.width),
                            np.nan,
                            dtype=np.float32,
                        )
                    feature_values[feature] = values
                    if feature in available_columns:
                        valid &= np.isfinite(values)

                if label_filename in source_values:
                    valid &= np.isfinite(
                        source_values[label_filename]
                    )

                for feature in features:
                    values = feature_values[feature]
                    missing = ~np.isfinite(values)
                    count = int(np.count_nonzero(missing & valid))
                    if count:
                        imputed_cells += count
                        imputed_by_feature[feature] += count
                    feature_values[feature] = np.where(
                        missing,
                        fallback_values[feature],
                        values,
                    ).astype(np.float32)

                chunk = np.full(
                    (row_count, reference.width),
                    NODATA_VALUE,
                    dtype=np.float32,
                )
                if valid.any():
                    matrix = pd.DataFrame(
                        {
                            feature: feature_values[feature][valid]
                            for feature in features
                        },
                        columns=features,
                    )
                    raw = predict_positive_probability(model, matrix)
                    calibrated = apply_sigmoid_calibrator(
                        raw,
                        calibrator,
                    )
                    chunk[valid] = calibrated.astype(np.float32)
                    probability_chunks.append(
                        calibrated.astype(np.float64)
                    )
                output.write(chunk, 1, window=window)
                progress = (
                    row_start + row_count
                ) / reference.height * 100
                print(
                    f"概率预测：{progress:5.1f}%",
                    flush=True,
                )

    warnings = []
    if missing_features:
        warnings.append(
            "以下已训练因子在当前输入中缺失，"
            "预测时使用训练样本中位数兜底："
            + "、".join(missing_features)
        )
    if incompatible_files:
        warnings.append(
            "以下栅格不可读或网格不一致，已使用训练中位数兜底："
            + "、".join(sorted(incompatible_files))
        )
    if imputed_cells:
        warnings.append(
            f"预测区共有 {imputed_cells} 个有效像元特征值"
            "使用了中位数兜底。"
        )
    prediction_info = {
        "feature_columns": features,
        "feature_labels": {
            feature: availability.get("feature_labels", {}).get(
                feature,
                feature,
            )
            for feature in features
        },
        "feature_source_files": {
            feature: str(config.data_dir / filename)
            for feature, filename in feature_source_files.items()
        },
        "available_feature_columns": available_columns,
        "unavailable_feature_columns": unavailable_columns,
        "missing_features": missing_features,
        "incompatible_or_unreadable_files": incompatible_files,
        "feature_imputation_values": fallback_values,
        "imputed_feature_value_counts": imputed_by_feature,
        "imputed_feature_value_total": imputed_cells,
        "quality_warnings": warnings,
        "aspect_representation": aspect_representation,
        "reference_grid_file": str(
            config.data_dir / reference_filename
        ),
    }
    return (
        probability_chunks,
        reference.width,
        reference.height,
        prediction_info,
    )


def _write_class_raster(
    probability_values: list[np.ndarray],
    probability_path: Path,
    class_path: Path,
    method: str,
    fixed_boundaries: tuple[float, ...],
    fractions: dict[str, float],
) -> dict:
    import rasterio
    from rasterio.windows import Window

    scores = np.concatenate(probability_values)
    total = int(scores.size)
    classes, class_metadata = classify_scores(
        scores,
        method=method,
        fixed_boundaries=fixed_boundaries,
        fractions=fractions,
    )

    with rasterio.open(probability_path) as source:
        transform = source.transform
        pixel_area_m2 = abs(
            transform.a * transform.e
            - transform.b * transform.d
        )
        profile = source.profile.copy()
        profile.update(dtype="uint8", nodata=0, compress="LZW")
        with rasterio.open(class_path, "w", **profile) as destination:
            destination.set_band_description(1, "landslide susceptibility class")
            destination.write_colormap(
                1,
                {
                    0: (0, 0, 0, 0),
                    1: (26, 152, 80, 255),
                    2: (145, 207, 96, 255),
                    3: (255, 255, 191, 255),
                    4: (252, 141, 89, 255),
                    5: (215, 48, 39, 255),
                },
            )
            score_offset = 0
            for row_start in range(
                0,
                source.height,
                max(1, source.height // 32),
            ):
                row_count = min(
                    max(1, source.height // 32),
                    source.height - row_start,
                )
                window = Window(
                    0,
                    row_start,
                    source.width,
                    row_count,
                )
                values = source.read(1, window=window, masked=True)
                valid_mask = ~values.mask if np.ma.is_masked(values) else np.ones(
                    values.shape,
                    dtype=bool,
                )
                count = int(valid_mask.sum())
                raster_classes = np.zeros(values.shape, dtype=np.uint8)
                raster_classes[valid_mask] = classes[
                    score_offset : score_offset + count
                ]
                destination.write(raster_classes, 1, window=window)
                score_offset += count

    actual = {
        str(class_value): class_metadata["actual_counts"][
            str(class_value)
        ]
        for class_value in range(1, 6)
    }
    return {
        **class_metadata,
        "actual_counts": actual,
        "actual_fractions": {
            str(key): value / total
            for key, value in actual.items()
        },
        "pixel_area_m2": float(pixel_area_m2),
        "area_km2": {
            str(class_value): (
                actual[str(class_value)] * pixel_area_m2 / 1_000_000.0
            )
            for class_value in range(1, 6)
        },
        "class_names": {
            str(key): value for key, value in CLASS_NAMES.items()
        },
        "tie_policy": "stable raster row-major order at equal scores",
    }


def predict_probability_and_classes(
    config: WorkflowConfig,
    model_artifact_path: str | Path,
    output_dir: str | Path | None = None,
) -> dict:
    from joblib import load

    _configure_rasterio_proj()
    model_artifact_path = Path(model_artifact_path)
    if not model_artifact_path.exists():
        raise FileNotFoundError(model_artifact_path)
    if output_dir is None:
        output_dir = config.output_root / "prediction"
    output_dir = Path(output_dir)
    if output_dir.exists():
        raise FileExistsError(f"预测目录已存在：{output_dir}")
    output_dir.mkdir(parents=True, exist_ok=False)

    artifact = load(model_artifact_path)
    probability_path = output_dir / "susceptibility_probability.tif"
    class_path = output_dir / "susceptibility_class.tif"
    metadata_path = output_dir / "prediction_metadata.json"

    chunks, width, height, prediction_info = _write_probability_raster(
        config,
        artifact,
        probability_path,
    )
    scores = np.concatenate(chunks)
    class_metadata = _write_class_raster(
        chunks,
        probability_path,
        class_path,
        config.classification_method,
        config.classification_boundaries,
        config.class_fractions,
    )

    metadata = {
        "status": "success",
        "created_at_utc": datetime.now(timezone.utc).isoformat(),
        "model_id": artifact["model_id"],
        "probability_raster": str(probability_path),
        "class_raster": str(class_path),
        "width": width,
        "height": height,
        "valid_pixels": int(scores.size),
        "probability_statistics": {
            "min": float(scores.min()),
            "mean": float(scores.mean()),
            "median": float(np.median(scores)),
            "p95": float(np.quantile(scores, 0.95)),
            "max": float(scores.max()),
        },
        "classification": class_metadata,
        "feature_inputs": prediction_info,
        "interpretation": (
            "基于滑坡编目样本和空间先验权重的观测期发生概率估计；"
            "不是多年实测年均发生频率。"
        ),
        "quality_warnings": prediction_info["quality_warnings"],
        "outputs": {
            "probability_tif": str(probability_path),
            "class_tif": str(class_path),
            "metadata_json": str(metadata_path),
        },
    }
    metadata_path.write_text(
        json.dumps(metadata, ensure_ascii=False, indent=2),
        encoding="utf-8",
    )
    return metadata
