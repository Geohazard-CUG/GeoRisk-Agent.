from __future__ import annotations

import json
import os
import time
from datetime import datetime, timezone
from pathlib import Path

import numpy as np
import pandas as pd

from .calibration import (
    apply_sigmoid_calibrator,
    calibration_curve_frame,
    fit_sigmoid_calibrator,
    weighted_calibration_metrics,
)
from .config import WorkflowConfig
from .inference import predict_probability_and_classes
from .models import (
    create_estimator,
    feature_importance,
    get_model_definition,
    list_models,
    predict_positive_probability,
)
from .samples import build_samples


RENAME_RETRY_DELAYS = (0.2, 0.5, 1.0)


def _write_json(path: Path, payload: dict) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(
        json.dumps(payload, ensure_ascii=False, indent=2),
        encoding="utf-8",
    )


def _ensure_output_root(output_root: Path) -> bool:
    """Create the output directory recursively and report whether it existed."""
    existed = output_root.exists()
    if existed and not output_root.is_dir():
        raise ValueError(
            f"成果输出路径已存在但不是目录：{output_root}"
        )
    output_root.mkdir(parents=True, exist_ok=True)
    return not existed


def validate_replace_target(
    output_root: Path,
    data_dir: Path,
) -> Path | None:
    """Validate a replace target and return its resolved path."""
    if not output_root.exists():
        return None
    if output_root.is_symlink():
        raise ValueError("为保护数据，output_root 不能是符号链接")
    if not any(output_root.iterdir()):
        return None

    resolved = output_root.resolve()
    project_root = Path(__file__).resolve().parents[2]
    protected = {
        project_root.resolve(),
        Path(data_dir).resolve(),
    }
    for variable in ("USERPROFILE", "HOME"):
        value = os.getenv(variable)
        if value and value != "~":
            protected.add(Path(value).resolve())
    if resolved in protected or resolved.parent == resolved:
        raise ValueError(
            f"拒绝替换过宽或受保护的目录：{resolved}"
        )
    return resolved


def _archive_existing_output(
    output_root: Path,
    data_dir: Path,
) -> Path | None:
    """Move a generated result directory aside before replacement."""
    resolved = validate_replace_target(output_root, data_dir)
    if resolved is None:
        return None

    timestamp = datetime.now().strftime("%Y%m%d_%H%M%S_%f")
    backup = resolved.with_name(
        f".{resolved.name}.backup_{timestamp}"
    )
    if backup.exists():
        raise FileExistsError(f"备份目录已存在：{backup}")
    for attempt in range(len(RENAME_RETRY_DELAYS) + 1):
        try:
            resolved.rename(backup)
            return backup
        except PermissionError as error:
            if attempt >= len(RENAME_RETRY_DELAYS):
                raise PermissionError(
                    "无法备份旧成果目录，目录可能被 QGIS 图层、"
                    "资源管理器、文档编辑器或杀毒软件占用：\n"
                    f"{resolved}\n"
                    f"目标备份路径：{backup}\n"
                    "请关闭占用该目录的程序后重试，"
                    "或改用新的成果目录。"
                ) from error
            time.sleep(RENAME_RETRY_DELAYS[attempt])
    raise AssertionError("unreachable")


def _classification_metrics(
    labels: np.ndarray,
    probabilities: np.ndarray,
) -> dict:
    from sklearn.metrics import (
        average_precision_score,
        roc_auc_score,
    )

    return {
        "roc_auc": float(roc_auc_score(labels, probabilities)),
        "average_precision": float(
            average_precision_score(labels, probabilities)
        ),
    }


def _cross_validate_and_calibrate(
    config: WorkflowConfig,
    samples_path: Path,
    sample_metadata: dict,
    output_dir: Path,
) -> dict:
    frame = pd.read_csv(samples_path)
    if frame.isna().any().any():
        raise ValueError("样本表包含缺失值")

    feature_columns = [
        column
        for column in sample_metadata["feature_columns"]
        if column not in config.excluded_features
    ]
    required = {
        "label",
        "spatial_fold",
        *feature_columns,
    }
    missing = required - set(frame.columns)
    if missing:
        raise ValueError(f"样本表缺少列：{sorted(missing)}")

    negative_weight = float(
        sample_metadata["negative_inverse_sampling_weight"]
    )
    oof_raw = np.full(len(frame), np.nan, dtype=np.float64)
    fold_rows = []

    for fold in range(config.n_folds):
        train_mask = frame["spatial_fold"] != fold
        test_mask = frame["spatial_fold"] == fold
        if not train_mask.any() or not test_mask.any():
            raise ValueError(f"空间折 {fold} 为空")

        model = create_estimator(
            config.model_name,
            config.seed,
            config.model_parameters,
            categorical_features=tuple(
                sample_metadata.get("categorical_features") or ()
            ),
        )
        model.fit(
            frame.loc[train_mask, feature_columns],
            frame.loc[train_mask, "label"],
        )
        raw = predict_positive_probability(
            model,
            frame.loc[test_mask, feature_columns],
        )
        oof_raw[test_mask.to_numpy()] = raw
        labels = frame.loc[test_mask, "label"].to_numpy()
        calibration = weighted_calibration_metrics(
            labels,
            raw,
            negative_weight,
        )
        fold_rows.append(
            {
                "fold": fold,
                "train_count": int(train_mask.sum()),
                "test_count": int(test_mask.sum()),
                "discrimination": _classification_metrics(
                    labels,
                    raw,
                ),
                "uncalibrated": calibration,
            }
        )

    if not np.isfinite(oof_raw).all():
        raise ValueError("折外预测没有覆盖全部样本")

    labels = frame["label"].to_numpy()
    fold_values = frame["spatial_fold"].to_numpy()
    for row in fold_rows:
        fold = row["fold"]
        calibration_mask = fold_values != fold
        calibrator = fit_sigmoid_calibrator(
            oof_raw[calibration_mask],
            labels[calibration_mask],
            negative_weight,
        )
        current_mask = fold_values == fold
        calibrated = apply_sigmoid_calibrator(
            oof_raw[current_mask],
            calibrator,
        )
        row["calibrator"] = calibrator
        row["calibrated"] = weighted_calibration_metrics(
            labels[current_mask],
            calibrated,
            negative_weight,
        )

    final_calibrator = fit_sigmoid_calibrator(
        oof_raw,
        labels,
        negative_weight,
    )

    metric_names = ("roc_auc", "average_precision")
    summary = {}
    for name in metric_names:
        values = np.asarray(
            [row["discrimination"][name] for row in fold_rows],
            dtype=np.float64,
        )
        summary[name] = {
            "mean": float(values.mean()),
            "std": float(values.std(ddof=1)),
            "min": float(values.min()),
            "max": float(values.max()),
        }
    for calibration_name in ("brier_score", "log_loss", "expected_calibration_error"):
        for calibration_state in ("uncalibrated", "calibrated"):
            values = np.asarray(
                [
                    row[calibration_state][calibration_name]
                    for row in fold_rows
                ],
                dtype=np.float64,
            )
            summary[f"{calibration_state}_{calibration_name}"] = {
                "mean": float(values.mean()),
                "std": float(values.std(ddof=1)),
                "min": float(values.min()),
                "max": float(values.max()),
            }

    output_dir.mkdir(parents=True, exist_ok=False)
    oof_frame = frame[
        ["sample_id", "row", "col", "label", "spatial_fold"]
    ].copy()
    oof_frame["raw_probability"] = oof_raw
    oof_frame["calibrated_probability"] = apply_sigmoid_calibrator(
        oof_raw,
        final_calibrator,
    )
    oof_frame.to_csv(
        output_dir / "oof_predictions.csv",
        index=False,
        float_format="%.10g",
    )
    calibration_curve_frame(fold_rows).to_csv(
        output_dir / "reliability_curve.csv",
        index=False,
    )

    result = {
        "status": "success",
        "model_id": config.model_name,
        "model_parameters": config.model_parameters,
        "feature_columns": feature_columns,
        "negative_inverse_sampling_weight": negative_weight,
        "domain_prevalence": sample_metadata["domain_prevalence"],
        "summary": summary,
        "per_fold": fold_rows,
        "final_calibrator": final_calibrator,
        "interpretation": (
            "发生概率由空间折外预测和逆抽样权重校准；"
            "标签来自当前滑坡编目，不能等同于多年实测频率。"
        ),
    }
    _write_json(output_dir / "calibration_metrics.json", result)
    return result


def _train_production_model(
    config: WorkflowConfig,
    samples_path: Path,
    sample_metadata: dict,
    calibration_result: dict,
    output_dir: Path,
) -> dict:
    from joblib import dump

    frame = pd.read_csv(samples_path)
    features = calibration_result["feature_columns"]
    model = create_estimator(
        config.model_name,
        config.seed,
        config.model_parameters,
        categorical_features=tuple(
            sample_metadata.get("categorical_features") or ()
        ),
    )
    model.fit(frame[features], frame["label"])

    output_dir.mkdir(parents=True, exist_ok=False)
    model_path = output_dir / "model_artifact.joblib"
    artifact = {
        "run_id": config.output_root.name,
        "model_id": config.model_name,
        "model": model,
        "feature_columns": features,
        "feature_labels": dict(
            sample_metadata.get("feature_labels") or {}
        ),
        "categorical_features": list(
            sample_metadata.get("categorical_features") or []
        ),
        "excluded_features": list(config.excluded_features),
        "feature_imputation_values": sample_metadata.get(
            "feature_imputation_values",
            {},
        ),
        "missing_features": sample_metadata.get(
            "missing_features",
            [],
        ),
        "quality_warnings": sample_metadata.get(
            "quality_warnings",
            [],
        ),
        "model_parameters": config.model_parameters,
        "calibrator": calibration_result["final_calibrator"],
        "sample_metadata": sample_metadata,
        "cross_validation_summary": calibration_result["summary"],
    }
    dump(artifact, model_path, compress=3)

    importance_values = feature_importance(model, features)
    importance_path = output_dir / "feature_importance.csv"
    if importance_values is not None:
        pd.DataFrame(
            {
                "feature": features,
                "importance": importance_values,
            }
        ).sort_values(
            "importance",
            ascending=False,
        ).to_csv(importance_path, index=False)

    report = {
        "status": "success",
        "model_id": config.model_name,
        "training_rows": int(len(frame)),
        "features": features,
        "missing_features": sample_metadata.get(
            "missing_features",
            [],
        ),
        "quality_warnings": sample_metadata.get(
            "quality_warnings",
            [],
        ),
        "feature_importance": (
            str(importance_path)
            if importance_values is not None
            else None
        ),
        "model_artifact": str(model_path),
    }
    _write_json(output_dir / "training_report.json", report)
    return {
        **report,
        "artifact_path": model_path,
    }


def run_analysis_workflow(config: WorkflowConfig) -> dict:
    """Run all deterministic tabular-analysis stages with safe reuse."""
    definition = get_model_definition(config.model_name)
    if not definition.available:
        raise RuntimeError(
            f"模型 {config.model_name} 不可用，"
            f"依赖为 {definition.dependency}"
        )
    if definition.task_type != "tabular_classification":
        raise ValueError(
            f"{config.model_name} 不能用于当前逐像元分类工作流"
        )

    output_root = Path(config.output_root).resolve()
    config.output_root = output_root
    manifest_path = output_root / "workflow_manifest.json"
    previous = None
    mismatched = []
    if manifest_path.exists():
        previous = json.loads(
            manifest_path.read_text(encoding="utf-8")
        )
        previous_config = previous.get("config", {})
        current_config = json.loads(
            json.dumps(config.to_dict(), ensure_ascii=False)
        )
        consistency_fields = (
            "model_name",
            "model_parameters",
            "seed",
            "block_rows",
            "block_cols",
            "n_folds",
            "excluded_features",
            "classification_method",
            "classification_boundaries",
            "available_features",
        )
        if config.model_name == "logistic_regression":
            consistency_fields += ("feature_encoding_version",)
        mismatched = [
            field
            for field in consistency_fields
            if (
                not (
                    field == "available_features"
                    and field not in previous_config
                )
                and previous_config.get(field)
                != current_config.get(field)
            )
        ]
        if mismatched and config.result_policy == "reuse":
            return {
                "status": "success",
                "reused_existing_result": True,
                "output_root": str(output_root.resolve()),
                "output_root_status": "existing",
                "output_directory_created": False,
                "manifest": str(manifest_path),
                "stages": previous.get("stages", {}),
                "outputs": previous.get("outputs", {}),
                "requested_config_mismatches": mismatched,
                "existing_config": previous_config,
                "note": (
                    "已按 result_policy=reuse 使用现有成果；"
                    "现有成果与本次请求参数存在差异，未覆盖已有文件。"
                ),
            }

    config.validate()
    backup = None
    if config.result_policy == "replace":
        backup = _archive_existing_output(
            output_root,
            config.data_dir,
        )
    output_root_created = _ensure_output_root(output_root)
    output_status = "created" if output_root_created else "existing"
    action = "已自动创建" if output_root_created else "已存在"
    print(
        f"成果目录{action}：{output_root.resolve()}",
        flush=True,
    )
    manifest = {
        "status": "running",
        "started_at_utc": datetime.now(timezone.utc).isoformat(),
        "config": config.to_dict(),
        "output_root": str(output_root.resolve()),
        "output_root_status": output_status,
        "replace_backup": str(backup) if backup else None,
        "stages": {},
        "available_models": list_models(),
    }

    def save_manifest() -> None:
        _write_json(manifest_path, manifest)

    save_manifest()

    samples_dir = output_root / "samples"
    samples_path = samples_dir / "model_samples.csv"
    sample_metadata_path = samples_dir / "sample_metadata.json"
    if samples_path.exists() and sample_metadata_path.exists():
        sample_metadata = json.loads(
            sample_metadata_path.read_text(encoding="utf-8")
        )
        available_now = set(
            config.to_dict()["available_features"]
        )
        unavailable_recorded = (
            set(sample_metadata.get("feature_columns", []))
            - available_now
        )
        if unavailable_recorded:
            raise ValueError(
                "现有样本引用了当前已缺失的因子："
                f"{', '.join(sorted(unavailable_recorded))}。"
                "请使用新的 output_root 重新建模。"
            )
        manifest["stages"]["samples"] = "reused"
    else:
        sample_metadata = build_samples(config, samples_dir)
        manifest["stages"]["samples"] = "completed"
    save_manifest()

    calibration_dir = output_root / "cross_validation"
    calibration_path = calibration_dir / "calibration_metrics.json"
    if calibration_path.exists():
        calibration_result = json.loads(
            calibration_path.read_text(encoding="utf-8")
        )
        manifest["stages"]["cross_validation"] = "reused"
    else:
        calibration_result = _cross_validate_and_calibrate(
            config,
            samples_path,
            sample_metadata,
            calibration_dir,
        )
        manifest["stages"]["cross_validation"] = "completed"
    save_manifest()

    model_dir = output_root / "model"
    model_path = model_dir / "model_artifact.joblib"
    if model_path.exists():
        production = {
            "status": "success",
            "model_id": config.model_name,
            "artifact_path": model_path,
        }
        manifest["stages"]["model"] = "reused"
    else:
        production = _train_production_model(
            config,
            samples_path,
            sample_metadata,
            calibration_result,
            model_dir,
        )
        manifest["stages"]["model"] = "completed"
    save_manifest()

    prediction_dir = output_root / "prediction"
    prediction_metadata_path = (
        prediction_dir / "prediction_metadata.json"
    )
    if prediction_metadata_path.exists():
        prediction = json.loads(
            prediction_metadata_path.read_text(encoding="utf-8")
        )
        manifest["stages"]["prediction"] = "reused"
    else:
        prediction = predict_probability_and_classes(
            config,
            model_path,
            prediction_dir,
        )
        manifest["stages"]["prediction"] = "completed"
    save_manifest()

    figures_summary_path = output_root / "figures" / "figure_summary.json"
    if figures_summary_path.exists():
        figures = json.loads(
            figures_summary_path.read_text(encoding="utf-8")
        )
        manifest["stages"]["figures"] = "reused"
    else:
        from .visualization import generate_workflow_figures

        figures = generate_workflow_figures(output_root)
        manifest["stages"]["figures"] = "completed"

    analytics_summary_path = (
        output_root / "reports" / "enhanced_analytics.json"
    )
    if analytics_summary_path.exists():
        analytics = json.loads(
            analytics_summary_path.read_text(encoding="utf-8")
        )
        manifest["stages"]["analytics"] = "reused"
    else:
        from .analytics import generate_enhanced_analytics

        analytics = generate_enhanced_analytics(
            output_root,
            data_dir=config.data_dir,
        )
        manifest["stages"]["analytics"] = "completed"

    report_summary_path = (
        output_root / "reports" / "evaluation_summary.json"
    )
    if report_summary_path.exists():
        report = json.loads(
            report_summary_path.read_text(encoding="utf-8")
        )
        manifest["stages"]["report"] = "reused"
    else:
        from .reporting import write_evaluation_report

        report = write_evaluation_report(output_root)
        manifest["stages"]["report"] = "completed"

    manifest["status"] = "completed"
    manifest["completed_at_utc"] = datetime.now(timezone.utc).isoformat()
    manifest["outputs"] = {
        "samples": str(samples_path),
        "calibration": str(calibration_path),
        "model": str(model_path),
        "probability_raster": prediction["outputs"][
            "probability_tif"
        ],
        "class_raster": prediction["outputs"]["class_tif"],
        "figures": figures["generated_figures"],
        "enhanced_analytics": analytics.get("summary_json")
        or str(analytics_summary_path),
        "pearson_heatmap": (analytics.get("pearson") or {}).get("figure_path"),
        "shap_summary_figure": (analytics.get("shap") or {}).get("figure_path"),
        "evaluation_report": report.get("summary_json")
        or str(report_summary_path),
        "model_comparison_csv": report.get("comparison_csv"),
        "model_comparison_html": report.get("comparison_html"),
    }
    manifest["calibration_summary"] = calibration_result["summary"]
    save_manifest()

    return {
        "status": "success",
        "output_root": str(output_root.resolve()),
        "output_root_status": output_status,
        "output_directory_created": output_root_created,
        "manifest": str(manifest_path),
        "replace_backup": str(backup) if backup else None,
        "result_policy": config.result_policy,
        "stages": manifest["stages"],
        "calibration_summary": calibration_result["summary"],
        "prediction": prediction,
        "model": production,
        "report": report,
    }
