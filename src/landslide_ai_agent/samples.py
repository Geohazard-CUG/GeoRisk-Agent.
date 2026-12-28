from __future__ import annotations

import json
import os
from datetime import datetime, timezone
from pathlib import Path

import numpy as np
import pandas as pd

from .config import WorkflowConfig, discover_feature_availability


def _configure_rasterio_proj() -> None:
    import rasterio

    proj_data = Path(rasterio.__file__).resolve().parent / "proj_data"
    if (proj_data / "proj.db").exists():
        os.environ["PROJ_LIB"] = str(proj_data)
        os.environ["PROJ_DATA"] = str(proj_data)


def _read_masked_float(path: Path) -> tuple[np.ndarray, dict]:
    import rasterio

    with rasterio.open(path) as source:
        if source.count != 1:
            raise ValueError(f"{path.name} 必须是单波段栅格")
        array = (
            source.read(1, masked=True)
            .astype(np.float32)
            .filled(np.nan)
        )
        metadata = {
            "crs": str(source.crs),
            "width": source.width,
            "height": source.height,
            "transform": tuple(source.transform),
            "nodata": source.nodata,
            "tags": source.tags(),
        }
    return array, metadata


def _assert_same_grid(
    reference: dict,
    current: dict,
    filename: str,
) -> None:
    keys = ("crs", "width", "height", "transform")
    mismatches = [
        key
        for key in keys
        if reference[key] != current[key]
    ]
    if mismatches:
        raise ValueError(
            f"{filename} 与标签网格不一致：{', '.join(mismatches)}"
        )


def _aspect_features(aspect: np.ndarray) -> dict[str, np.ndarray]:
    finite = np.isfinite(aspect)
    flat = np.isclose(aspect, -1.0)
    radians = np.deg2rad(np.where(flat, 0.0, aspect))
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


def assign_spatial_folds(
    positive_mask: np.ndarray,
    block_rows: int,
    block_cols: int,
    n_folds: int,
    seed: int,
) -> tuple[np.ndarray, np.ndarray]:
    height, width = positive_mask.shape
    row_index, col_index = np.indices((height, width))
    block_row = np.minimum(
        row_index * block_rows // height,
        block_rows - 1,
    )
    block_col = np.minimum(
        col_index * block_cols // width,
        block_cols - 1,
    )
    block_ids = block_row * block_cols + block_col

    n_blocks = block_rows * block_cols
    positive_counts = np.bincount(
        block_ids[positive_mask],
        minlength=n_blocks,
    )
    rng = np.random.default_rng(seed)
    order = np.lexsort(
        (rng.random(n_blocks), positive_counts)
    )
    fold_by_block = np.empty(n_blocks, dtype=np.int16)
    fold_by_block[order] = np.arange(n_blocks) % n_folds
    return block_ids, fold_by_block[block_ids]


def build_samples(
    config: WorkflowConfig,
    output_dir: str | Path | None = None,
) -> dict:
    import rasterio

    config.validate()
    _configure_rasterio_proj()

    output_dir = (
        Path(output_dir)
        if output_dir is not None
        else config.output_root / "samples"
    )
    if output_dir.exists():
        raise FileExistsError(f"样本目录已存在：{output_dir}")

    availability = discover_feature_availability(config.data_dir)
    label_filename = availability.get("label_file")
    if not label_filename:
        raise FileNotFoundError(
            f"找不到滑坡标签栅格：{config.data_dir}"
        )
    label_path = config.data_dir / label_filename
    if not label_path.is_file():
        raise FileNotFoundError(f"找不到滑坡标签栅格：{label_path}")
    labels, reference = _read_masked_float(label_path)
    valid = np.isfinite(labels) & np.isin(labels, (0.0, 1.0))

    arrays: dict[str, np.ndarray] = {}
    source_files = {label_filename: str(label_path)}
    incompatible_sources: dict[str, str] = {}
    source_arrays: dict[str, np.ndarray] = {}
    source_metadata: dict[str, dict] = {}
    for filename, path in availability[
        "available_source_files"
    ].items():
        values, metadata = _read_masked_float(path)
        source_metadata[filename] = metadata
        try:
            _assert_same_grid(reference, metadata, filename)
        except ValueError as error:
            incompatible_sources[filename] = str(error)
            continue
        source_arrays[filename] = values
        source_files[filename] = str(path)

    aspect_filenames = {
        filename
        for feature_name, filename in availability[
            "available_features"
        ].items()
        if availability.get("feature_roles", {}).get(feature_name)
        == "aspect"
    }
    for feature_name, filename in availability[
        "available_features"
    ].items():
        if (
            availability.get("feature_roles", {}).get(feature_name)
            == "aspect"
        ):
            continue
        if filename in source_arrays:
            arrays[feature_name] = source_arrays[filename]
    aspect_filename = next(
        (
            filename
            for filename in aspect_filenames
            if filename in source_arrays
        ),
        None,
    )
    if aspect_filename is not None:
        aspect_representation = (
            source_metadata[aspect_filename]["tags"].get("aspect_representation")
            or availability.get("aspect_representation")
        )
        if not aspect_representation:
            raw_aspect = source_arrays[aspect_filename]
            fin_aspect = raw_aspect[np.isfinite(raw_aspect)]
            if fin_aspect.size > 0 and (
                float(fin_aspect.max()) <= 10.0 or float(fin_aspect.min()) < -1.5
            ):
                aspect_representation = "continuous"
            else:
                aspect_representation = "angles"
        if aspect_representation == "continuous":
            arrays["aspect_value"] = source_arrays[aspect_filename]
        else:
            arrays.update(
                _aspect_features(source_arrays[aspect_filename])
            )
    else:
        aspect_representation = None
    if not arrays:
        details = "\n".join(
            [
                *(
                    f"缺失：{path}"
                    for path in availability["missing_source_files"]
                ),
                *(
                    f"网格不一致：{message}"
                    for message in incompatible_sources.values()
                ),
            ]
        )
        raise ValueError(
            "没有可用的影响因子。"
            + (f"\n{details}" if details else "")
        )

    feature_coverage = np.ones(labels.shape, dtype=bool)
    for values in arrays.values():
        feature_coverage &= np.isfinite(values)
    valid &= feature_coverage

    positive_mask = valid & (labels == 1.0)
    negative_mask = valid & (labels == 0.0)
    buffer_m = float(getattr(config, "negative_buffer_m", 0.0) or 0.0)
    if buffer_m > 0.0 and positive_mask.any():
        from scipy.ndimage import distance_transform_edt

        tf = rasterio.Affine(*reference["transform"])
        px_x = abs(float(tf.a))
        px_y = abs(float(tf.e))
        # Convert degrees to approx meters if geographic CRS
        if px_x < 1.0 and px_y < 1.0:
            px_x *= 111_320.0
            px_y *= 111_320.0
        dist_m = distance_transform_edt(~positive_mask, sampling=(px_y, px_x))
        buffered_neg = negative_mask & (dist_m >= buffer_m)
        if buffered_neg.any():
            negative_mask = buffered_neg
    n_positive = int(positive_mask.sum())
    n_negative_available = int(negative_mask.sum())
    if n_positive == 0:
        raise ValueError("共同有效区域内没有滑坡正样本")

    n_negative = min(
        n_negative_available,
        int(round(n_positive * config.negative_ratio)),
    )
    if n_negative == 0:
        raise ValueError("共同有效区域内没有可用负样本")

    rng = np.random.default_rng(config.seed)
    positive_indices = np.flatnonzero(positive_mask)
    negative_indices = rng.choice(
        np.flatnonzero(negative_mask),
        size=n_negative,
        replace=False,
    )
    selected_indices = np.concatenate(
        (positive_indices, negative_indices)
    )
    selected_labels = np.concatenate(
        (
            np.ones(n_positive, dtype=np.uint8),
            np.zeros(n_negative, dtype=np.uint8),
        )
    )

    block_ids, fold_ids = assign_spatial_folds(
        positive_mask,
        block_rows=config.block_rows,
        block_cols=config.block_cols,
        n_folds=config.n_folds,
        seed=config.seed,
    )
    rows, columns = np.unravel_index(
        selected_indices,
        labels.shape,
    )
    x, y = rasterio.transform.xy(
        rasterio.Affine(*reference["transform"]),
        rows,
        columns,
        offset="center",
    )

    payload = {
        "sample_id": np.arange(1, selected_indices.size + 1),
        "row": rows,
        "col": columns,
        "x": np.asarray(x, dtype=np.float64),
        "y": np.asarray(y, dtype=np.float64),
        "label": selected_labels,
        "block_id": block_ids[rows, columns],
        "spatial_fold": fold_ids[rows, columns],
    }
    feature_imputation_values = {}
    incomplete_feature_counts = {}
    dropped_features = []
    for feature_name, values in arrays.items():
        selected_values = values[rows, columns]
        finite = np.isfinite(selected_values)
        finite_count = int(finite.sum())
        if finite_count == 0:
            dropped_features.append(feature_name)
            continue
        median = float(np.median(selected_values[finite]))
        payload[feature_name] = np.where(
            finite,
            selected_values,
            median,
        ).astype(np.float32)
        feature_imputation_values[feature_name] = median
        incomplete_feature_counts[feature_name] = int(
            selected_values.size - finite_count
        )
    if not feature_imputation_values:
        raise ValueError("抽样后没有包含有效数值的影响因子")
    frame = pd.DataFrame(payload)

    class_counts = (
        frame.groupby(["spatial_fold", "label"])
        .size()
        .unstack(fill_value=0)
    )
    for fold in range(config.n_folds):
        if fold not in class_counts.index:
            raise ValueError(f"空间折 {fold} 没有样本")
        if class_counts.loc[fold].get(0, 0) == 0:
            raise ValueError(f"空间折 {fold} 缺少负样本")
        if class_counts.loc[fold].get(1, 0) == 0:
            raise ValueError(f"空间折 {fold} 缺少正样本")

    output_dir.mkdir(parents=True, exist_ok=False)
    sample_path = output_dir / "model_samples.csv"
    metadata_path = output_dir / "sample_metadata.json"
    frame.to_csv(sample_path, index=False, float_format="%.10g")

    domain_prevalence = n_positive / (
        n_positive + n_negative_available
    )
    available_features = list(feature_imputation_values)
    missing_features = [
        feature_name
        for feature_name in dict.fromkeys(
            [
                *availability["missing_features"],
                *availability["available_features"],
            ]
        )
        if feature_name not in available_features
    ]
    feature_file_entries = list(
        availability["available_features"].items()
    )
    incompatible_features = [
        feature_name
        for feature_name, filename in feature_file_entries
        if filename in incompatible_sources
    ]
    missing_features = list(
        dict.fromkeys([*missing_features, *dropped_features])
    )
    warnings = []
    if missing_features:
        warnings.append(
            "以下影响因子不可用，已从模型输入中排除："
            + "、".join(missing_features)
        )
    if incompatible_features:
        warnings.append(
            "以下影响因子网格与标签不一致，已排除："
            + "、".join(dict.fromkeys(incompatible_features))
        )
    imputed_total = sum(incomplete_feature_counts.values())
    if imputed_total:
        warnings.append(
            f"样本因子存在 {imputed_total} 个缺失值，"
            "已使用各因子训练样本中位数插补。"
        )
    metadata = {
        "status": "success",
        "created_at_utc": datetime.now(timezone.utc).isoformat(),
        "config": config.to_dict(),
        "grid": reference,
        "source_files": source_files,
        "aspect_representation": aspect_representation,
        "feature_columns": available_features,
        "categorical_features": [
            feature_name
            for feature_name in availability.get(
                "categorical_features"
            )
            or []
            if feature_name in available_features
        ],
        "feature_labels": {
            feature_name: availability.get(
                "feature_labels",
                {},
            ).get(feature_name, feature_name)
            for feature_name in available_features
        },
        "role_labels": dict(
            availability.get("role_labels") or {}
        ),
        "role_types": dict(
            availability.get("role_types") or {}
        ),
        "custom_features": [
            feature_name
            for feature_name in availability.get(
                "custom_features"
            )
            or []
            if feature_name in available_features
        ],
        "missing_features": missing_features,
        "incompatible_source_files": incompatible_sources,
        "feature_imputation_values": feature_imputation_values,
        "feature_imputed_value_counts": incomplete_feature_counts,
        "quality_warnings": warnings,
        "common_valid_pixels": int(valid.sum()),
        "positive_pixels": n_positive,
        "negative_available_pixels": n_negative_available,
        "sampled_positive": n_positive,
        "sampled_negative": n_negative,
        "sample_total": int(len(frame)),
        "sample_negative_ratio": n_negative / n_positive,
        "domain_prevalence": float(domain_prevalence),
        "negative_inverse_sampling_weight": float(
            n_negative_available / n_negative
        ),
        "spatial_fold_counts": {
            str(fold): {
                "negative": int(
                    class_counts.loc[fold].get(0, 0)
                ),
                "positive": int(
                    class_counts.loc[fold].get(1, 0)
                ),
            }
            for fold in class_counts.index
        },
        "outputs": {
            "samples_csv": str(sample_path),
            "metadata_json": str(metadata_path),
        },
    }
    metadata_path.write_text(
        json.dumps(metadata, ensure_ascii=False, indent=2),
        encoding="utf-8",
    )
    return metadata
