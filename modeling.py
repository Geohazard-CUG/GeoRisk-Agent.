from __future__ import annotations

import json
from datetime import datetime, timezone
from pathlib import Path

import numpy as np
import pandas as pd


LABEL_FILE = "landslide_locations.tif"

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

EXCLUDED_FEATURES = {
    "surface_roughness",
    "curvature",
}


def _read_masked_float(path: Path) -> tuple[np.ndarray, dict]:
    """Read one raster band as float32 and encode its nodata as NaN."""
    import rasterio

    with rasterio.open(path) as src:
        if src.count != 1:
            raise ValueError(f"{path.name} 应为单波段栅格，实际为 {src.count} 波段")

        masked = src.read(1, masked=True)
        array = masked.astype(np.float32).filled(np.nan)
        metadata = {
            "crs": str(src.crs),
            "width": src.width,
            "height": src.height,
            "transform": tuple(src.transform),
            "nodata": src.nodata,
        }

    return array, metadata


def _same_grid(reference: dict, current: dict, filename: str) -> None:
    keys = ("crs", "width", "height", "transform")
    mismatches = [key for key in keys if reference[key] != current[key]]

    if mismatches:
        raise ValueError(
            f"{filename} 与标签栅格网格不一致：{', '.join(mismatches)}"
        )


def _aspect_features(aspect: np.ndarray) -> dict[str, np.ndarray]:
    """Convert aspect degrees to circular features; flat is -1 in this dataset."""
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


def assign_spatial_folds(
    positive_mask: np.ndarray,
    block_rows: int = 5,
    block_cols: int = 5,
    n_folds: int = 5,
    seed: int = 42,
) -> tuple[np.ndarray, np.ndarray]:
    """Assign every spatial block to a fold, balanced by positive counts."""
    if block_rows < 1 or block_cols < 1 or n_folds < 2:
        raise ValueError("空间块数和折数必须为正，且折数至少为 2")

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
    tie_breakers = rng.random(n_blocks)
    order = np.lexsort((tie_breakers, positive_counts))

    fold_by_block = np.empty(n_blocks, dtype=np.int16)
    fold_by_block[order] = np.arange(n_blocks) % n_folds

    return block_ids, fold_by_block[block_ids]


def build_model_samples(
    negative_ratio: float = 1.0,
    seed: int = 42,
    block_rows: int = 5,
    block_cols: int = 5,
    n_folds: int = 5,
    test_fold: int = 0,
    data_dir: str | Path | None = None,
    output_dir: str | Path | None = None,
) -> dict:
    """Build a reproducible CSV of landslide presence/absence samples."""
    import rasterio

    if data_dir is None or output_dir is None:
        raise ValueError(
            "必须显式提供 data_dir 和 output_dir；"
            "不再使用程序目录下的默认研究区。"
        )
    formal_dir = Path(data_dir)
    if negative_ratio <= 0:
        raise ValueError("negative_ratio 必须大于 0")
    if not 0 <= test_fold < n_folds:
        raise ValueError("test_fold 必须位于有效折号范围内")

    label_path = formal_dir / LABEL_FILE
    if not label_path.exists():
        raise FileNotFoundError(f"找不到标签栅格：{label_path}")

    labels, reference = _read_masked_float(label_path)
    valid = np.isfinite(labels) & np.isin(labels, (0.0, 1.0))
    if not valid.any():
        raise ValueError("标签栅格没有可用的 0/1 像元")

    features: dict[str, np.ndarray] = {}
    source_files = {LABEL_FILE: str(label_path)}
    missing_features = []
    incompatible_features = []
    source_arrays = {}

    for feature_name, filename in FEATURE_FILES.items():
        path = formal_dir / filename
        if not path.exists():
            missing_features.append(feature_name)
            continue

        values, metadata = _read_masked_float(path)
        try:
            _same_grid(reference, metadata, filename)
        except ValueError:
            incompatible_features.append(feature_name)
            continue
        source_arrays[filename] = values
        source_files[filename] = str(path)

    aspect_path = formal_dir / ASPECT_FILE
    if aspect_path.exists():
        aspect, metadata = _read_masked_float(aspect_path)
        try:
            _same_grid(reference, metadata, ASPECT_FILE)
            source_arrays[ASPECT_FILE] = aspect
            source_files[ASPECT_FILE] = str(aspect_path)
        except ValueError:
            incompatible_features.extend(
                ["aspect_sin", "aspect_cos", "aspect_flat"]
            )
    else:
        missing_features.extend(
            ["aspect_sin", "aspect_cos", "aspect_flat"]
        )

    for feature_name, filename in FEATURE_FILES.items():
        if filename in source_arrays:
            features[feature_name] = source_arrays[filename]
    if ASPECT_FILE in source_arrays:
        features.update(_aspect_features(source_arrays[ASPECT_FILE]))
    if not features:
        raise ValueError(
            "没有可用的影响因子栅格；缺失因子："
            + "、".join(missing_features)
        )

    feature_coverage = np.ones(labels.shape, dtype=bool)
    for values in features.values():
        feature_coverage &= np.isfinite(values)
    valid &= feature_coverage

    positive_mask = valid & (labels == 1.0)
    negative_mask = valid & (labels == 0.0)

    n_positive = int(positive_mask.sum())
    n_negative_available = int(negative_mask.sum())
    n_negative = min(
        n_negative_available,
        int(round(n_positive * negative_ratio)),
    )

    if n_positive == 0:
        raise ValueError("共同有效区域内没有正样本")
    if n_negative == 0:
        raise ValueError("共同有效区域内没有可抽取的负样本")

    rng = np.random.default_rng(seed)
    positive_indices = np.flatnonzero(positive_mask)
    negative_candidates = np.flatnonzero(negative_mask)
    negative_indices = rng.choice(
        negative_candidates,
        size=n_negative,
        replace=False,
    )

    selected_indices = np.concatenate(
        (positive_indices, negative_indices)
    )
    labels_selected = np.concatenate(
        (
            np.ones(n_positive, dtype=np.uint8),
            np.zeros(n_negative, dtype=np.uint8),
        )
    )

    block_ids, spatial_folds = assign_spatial_folds(
        positive_mask,
        block_rows=block_rows,
        block_cols=block_cols,
        n_folds=n_folds,
        seed=seed,
    )

    selected_rows, selected_cols = np.unravel_index(
        selected_indices,
        labels.shape,
    )
    x_coords, y_coords = rasterio.transform.xy(
        rasterio.Affine(*reference["transform"]),
        selected_rows,
        selected_cols,
        offset="center",
    )

    selected_block_ids = block_ids[selected_rows, selected_cols]
    selected_folds = spatial_folds[selected_rows, selected_cols]

    data = {
        "sample_id": np.arange(1, selected_indices.size + 1),
        "row": selected_rows,
        "col": selected_cols,
        "x": np.asarray(x_coords, dtype=np.float64),
        "y": np.asarray(y_coords, dtype=np.float64),
        "label": labels_selected,
        "block_id": selected_block_ids,
        "spatial_fold": selected_folds,
    }

    feature_imputation_values = {}
    incomplete_feature_counts = {}
    for feature_name, values in features.items():
        selected_values = values[selected_rows, selected_cols]
        finite = np.isfinite(selected_values)
        if not finite.any():
            missing_features.append(feature_name)
            continue
        median = float(np.median(selected_values[finite]))
        data[feature_name] = np.where(
            finite,
            selected_values,
            median,
        ).astype(np.float32)
        feature_imputation_values[feature_name] = median
        incomplete_feature_counts[feature_name] = int(
            selected_values.size - finite.sum()
        )
    if not feature_imputation_values:
        raise ValueError("抽样后没有包含有效数值的影响因子")

    frame = pd.DataFrame(data)
    frame["split"] = np.where(
        frame["spatial_fold"] == test_fold,
        "test",
        "train",
    )

    split_counts = (
        frame.groupby(["split", "label"])
        .size()
        .to_dict()
    )

    for split_name in ("train", "test"):
        for label_value in (0, 1):
            if split_counts.get((split_name, label_value), 0) == 0:
                raise ValueError(
                    f"空间划分后 {split_name} 集缺少 label={label_value} 的样本"
                )

    output_dir = Path(output_dir)
    output_dir.mkdir(parents=True, exist_ok=False)

    csv_path = output_dir / "model_samples.csv"
    metadata_path = output_dir / "model_samples_metadata.json"
    frame.to_csv(csv_path, index=False, float_format="%.10g")

    metadata = {
        "created_at_utc": datetime.now(timezone.utc).isoformat(),
        "seed": seed,
        "negative_ratio": negative_ratio,
        "label_file": str(label_path),
        "source_files": source_files,
        "grid": reference,
        "common_valid_pixels": int(valid.sum()),
        "positive_pixels": n_positive,
        "negative_available_pixels": n_negative_available,
        "sample_counts": {
            "total": int(len(frame)),
            "positive": n_positive,
            "negative": n_negative,
        },
        "split_counts": {
            f"{split}_{label}": int(count)
            for (split, label), count in split_counts.items()
        },
        "feature_columns": list(feature_imputation_values),
        "missing_features": list(dict.fromkeys(missing_features)),
        "incompatible_features": list(
            dict.fromkeys(incompatible_features)
        ),
        "feature_imputation_values": feature_imputation_values,
        "feature_imputed_value_counts": incomplete_feature_counts,
        "spatial_split": {
            "block_rows": block_rows,
            "block_cols": block_cols,
            "n_folds": n_folds,
            "test_fold": test_fold,
        },
        "outputs": {
            "samples_csv": str(csv_path),
            "metadata_json": str(metadata_path),
        },
    }
    metadata_path.write_text(
        json.dumps(metadata, ensure_ascii=False, indent=2),
        encoding="utf-8",
    )

    return {
        "status": "success",
        **metadata,
    }


def train_susceptibility_model(
    n_estimators: int = 500,
    seed: int = 42,
    samples_dir: str | Path | None = None,
    output_dir: str | Path | None = None,
) -> dict:
    """Train and evaluate a random-forest baseline on spatial holdout data."""
    from joblib import dump
    from sklearn.ensemble import RandomForestClassifier
    from sklearn.metrics import (
        accuracy_score,
        average_precision_score,
        confusion_matrix,
        f1_score,
        precision_score,
        recall_score,
        roc_auc_score,
    )

    if n_estimators < 10:
        raise ValueError("n_estimators 至少为 10")
    if samples_dir is None or output_dir is None:
        raise ValueError(
            "必须显式提供 samples_dir 和 output_dir；"
            "不再使用程序目录下的默认成果目录。"
        )

    samples_dir = Path(samples_dir)
    samples_path = samples_dir / "model_samples.csv"
    metadata_path = samples_dir / "model_samples_metadata.json"

    if not samples_path.exists() or not metadata_path.exists():
        raise FileNotFoundError("请先生成 model_samples.csv 和对应元数据")

    frame = pd.read_csv(samples_path)
    sample_metadata = json.loads(metadata_path.read_text(encoding="utf-8"))

    required_columns = {"label", "split"}
    if not required_columns.issubset(frame.columns):
        raise ValueError("样本表缺少 label 或 split 列")
    if frame.isna().any().any():
        raise ValueError("样本表包含缺失值")
    if not set(frame["split"].unique()).issubset({"train", "test"}):
        raise ValueError("split 列只能包含 train 和 test")
    if not set(frame["label"].unique()).issubset({0, 1}):
        raise ValueError("label 列只能包含 0 和 1")

    all_features = sample_metadata["feature_columns"]
    feature_columns = [
        column
        for column in all_features
        if column not in EXCLUDED_FEATURES
    ]
    missing_features = set(feature_columns) - set(frame.columns)
    if missing_features:
        raise ValueError(
            f"样本表缺少特征列：{sorted(missing_features)}"
        )

    train_frame = frame[frame["split"] == "train"]
    test_frame = frame[frame["split"] == "test"]
    if train_frame.empty or test_frame.empty:
        raise ValueError("训练集或测试集为空")
    if train_frame["label"].nunique() < 2 or test_frame["label"].nunique() < 2:
        raise ValueError("训练集和测试集都必须同时包含正负样本")

    x_train = train_frame[feature_columns]
    y_train = train_frame["label"]
    x_test = test_frame[feature_columns]
    y_test = test_frame["label"]

    model = RandomForestClassifier(
        n_estimators=n_estimators,
        class_weight="balanced_subsample",
        min_samples_leaf=2,
        max_features="sqrt",
        random_state=seed,
        n_jobs=-1,
    )
    model.fit(x_train, y_train)

    probabilities = model.predict_proba(x_test)[:, 1]
    predictions = (probabilities >= 0.5).astype(np.uint8)
    matrix = confusion_matrix(y_test, predictions, labels=[0, 1])

    metrics = {
        "roc_auc": float(roc_auc_score(y_test, probabilities)),
        "average_precision": float(
            average_precision_score(y_test, probabilities)
        ),
        "accuracy": float(accuracy_score(y_test, predictions)),
        "precision": float(
            precision_score(y_test, predictions, zero_division=0)
        ),
        "recall": float(
            recall_score(y_test, predictions, zero_division=0)
        ),
        "f1": float(f1_score(y_test, predictions, zero_division=0)),
        "confusion_matrix_labels": ["negative", "positive"],
        "confusion_matrix": matrix.tolist(),
    }

    output_dir = Path(output_dir)
    output_dir.mkdir(parents=True, exist_ok=False)

    model_path = output_dir / "random_forest.joblib"
    metrics_path = output_dir / "metrics.json"
    importance_path = output_dir / "feature_importance.csv"
    predictions_path = output_dir / "test_predictions.csv"

    artifact = {
        "model": model,
        "feature_columns": feature_columns,
        "excluded_features": sorted(EXCLUDED_FEATURES),
        "sample_metadata": sample_metadata,
        "training_parameters": {
            "n_estimators": n_estimators,
            "seed": seed,
        },
    }
    dump(artifact, model_path)

    importance = pd.DataFrame(
        {
            "feature": feature_columns,
            "importance": model.feature_importances_,
        }
    ).sort_values("importance", ascending=False)
    importance.to_csv(importance_path, index=False)

    test_output = test_frame[
        ["sample_id", "row", "col", "x", "y", "label", "block_id", "spatial_fold"]
    ].copy()
    test_output["probability"] = probabilities
    test_output["prediction"] = predictions
    test_output.to_csv(
        predictions_path,
        index=False,
        float_format="%.10g",
    )

    result = {
        "status": "success",
        "model": "RandomForestClassifier",
        "training_parameters": artifact["training_parameters"],
        "feature_columns": feature_columns,
        "excluded_features": sorted(EXCLUDED_FEATURES),
        "sample_counts": {
            "train": int(len(train_frame)),
            "test": int(len(test_frame)),
        },
        "metrics": metrics,
        "top_features": importance.head(10).to_dict(orient="records"),
        "outputs": {
            "model": str(model_path),
            "metrics": str(metrics_path),
            "feature_importance": str(importance_path),
            "test_predictions": str(predictions_path),
        },
    }
    metrics_path.write_text(
        json.dumps(result, ensure_ascii=False, indent=2),
        encoding="utf-8",
    )

    return result


def cross_validate_susceptibility_model(
    n_estimators: int = 500,
    seed: int = 42,
    samples_dir: str | Path | None = None,
    output_dir: str | Path | None = None,
) -> dict:
    """Evaluate the baseline across all spatial folds."""
    from sklearn.ensemble import RandomForestClassifier
    from sklearn.metrics import (
        accuracy_score,
        average_precision_score,
        confusion_matrix,
        f1_score,
        precision_score,
        recall_score,
        roc_auc_score,
    )

    if n_estimators < 10:
        raise ValueError("n_estimators 至少为 10")
    if samples_dir is None or output_dir is None:
        raise ValueError(
            "必须显式提供 samples_dir 和 output_dir；"
            "不再使用程序目录下的默认成果目录。"
        )

    samples_dir = Path(samples_dir)
    samples_path = samples_dir / "model_samples.csv"
    metadata_path = samples_dir / "model_samples_metadata.json"

    if not samples_path.exists() or not metadata_path.exists():
        raise FileNotFoundError("请先生成 model_samples.csv 和对应元数据")

    frame = pd.read_csv(samples_path)
    sample_metadata = json.loads(metadata_path.read_text(encoding="utf-8"))
    if frame.isna().any().any():
        raise ValueError("样本表包含缺失值")

    feature_columns = [
        column
        for column in sample_metadata["feature_columns"]
        if column not in EXCLUDED_FEATURES
    ]
    required_columns = {
        "label",
        "spatial_fold",
        *feature_columns,
    }
    missing_columns = required_columns - set(frame.columns)
    if missing_columns:
        raise ValueError(
            f"样本表缺少必要列：{sorted(missing_columns)}"
        )

    folds = sorted(int(value) for value in frame["spatial_fold"].unique())
    if len(folds) < 2:
        raise ValueError("空间折数少于 2，无法交叉验证")

    per_fold = []
    importances = []

    for fold in folds:
        train_frame = frame[frame["spatial_fold"] != fold]
        test_frame = frame[frame["spatial_fold"] == fold]

        if train_frame["label"].nunique() < 2:
            raise ValueError(f"fold {fold} 的训练集缺少正样本或负样本")
        if test_frame["label"].nunique() < 2:
            raise ValueError(f"fold {fold} 的测试集缺少正样本或负样本")

        model = RandomForestClassifier(
            n_estimators=n_estimators,
            class_weight="balanced_subsample",
            min_samples_leaf=2,
            max_features="sqrt",
            random_state=seed,
            n_jobs=-1,
        )
        model.fit(
            train_frame[feature_columns],
            train_frame["label"],
        )

        probabilities = model.predict_proba(
            test_frame[feature_columns]
        )[:, 1]
        predictions = (probabilities >= 0.5).astype(np.uint8)
        matrix = confusion_matrix(
            test_frame["label"],
            predictions,
            labels=[0, 1],
        )

        per_fold.append(
            {
                "fold": fold,
                "train_count": int(len(train_frame)),
                "test_count": int(len(test_frame)),
                "roc_auc": float(
                    roc_auc_score(
                        test_frame["label"],
                        probabilities,
                    )
                ),
                "average_precision": float(
                    average_precision_score(
                        test_frame["label"],
                        probabilities,
                    )
                ),
                "accuracy": float(
                    accuracy_score(
                        test_frame["label"],
                        predictions,
                    )
                ),
                "precision": float(
                    precision_score(
                        test_frame["label"],
                        predictions,
                        zero_division=0,
                    )
                ),
                "recall": float(
                    recall_score(
                        test_frame["label"],
                        predictions,
                        zero_division=0,
                    )
                ),
                "f1": float(
                    f1_score(
                        test_frame["label"],
                        predictions,
                        zero_division=0,
                    )
                ),
                "confusion_matrix": matrix.tolist(),
            }
        )
        importances.append(
            pd.Series(
                model.feature_importances_,
                index=feature_columns,
            )
        )

    metric_names = (
        "roc_auc",
        "average_precision",
        "accuracy",
        "precision",
        "recall",
        "f1",
    )
    summary = {}
    for metric_name in metric_names:
        values = np.asarray(
            [item[metric_name] for item in per_fold],
            dtype=np.float64,
        )
        summary[metric_name] = {
            "mean": float(values.mean()),
            "std": float(values.std(ddof=1)),
            "min": float(values.min()),
            "max": float(values.max()),
        }

    importance_frame = (
        pd.concat(importances, axis=1)
        .mean(axis=1)
        .rename("mean_importance")
        .sort_values(ascending=False)
        .reset_index()
        .rename(columns={"index": "feature"})
    )

    output_dir = Path(output_dir)
    output_dir.mkdir(parents=True, exist_ok=False)

    metrics_path = output_dir / "spatial_cv_metrics.json"
    importance_path = output_dir / "spatial_cv_feature_importance.csv"
    importance_frame.to_csv(importance_path, index=False)

    result = {
        "status": "success",
        "model": "RandomForestClassifier",
        "training_parameters": {
            "n_estimators": n_estimators,
            "seed": seed,
        },
        "feature_columns": feature_columns,
        "excluded_features": sorted(EXCLUDED_FEATURES),
        "summary": summary,
        "per_fold": per_fold,
        "mean_feature_importance": importance_frame.to_dict(
            orient="records"
        ),
        "outputs": {
            "metrics": str(metrics_path),
            "feature_importance": str(importance_path),
        },
    }
    metrics_path.write_text(
        json.dumps(result, ensure_ascii=False, indent=2),
        encoding="utf-8",
    )

    return result
