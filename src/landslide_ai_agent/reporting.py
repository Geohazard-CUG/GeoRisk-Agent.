from __future__ import annotations

import html
import json
import os
from pathlib import Path

import numpy as np
import pandas as pd


MODEL_LABELS = {
    "random_forest": "随机森林",
    "logistic_regression": "逻辑回归",
    "xgboost": "XGBoost",
    "mlp": "多层感知机 (MLP)",
}

CLASS_LABELS = {
    1: "极低易发性",
    2: "低易发性",
    3: "中易发性",
    4: "高易发性",
    5: "极高易发性",
}

METHOD_LABELS = {
    "fixed": "固定概率阈值",
    "quantile": "分位数比例",
}


def _read_json(path: Path) -> dict:
    if not path.is_file():
        return {}
    return json.loads(path.read_text(encoding="utf-8"))


def _resolve_path(value: str | Path, project_root: Path) -> Path:
    path = Path(value)
    return path if path.is_absolute() else project_root / path


def _raster_area_statistics(class_path: Path) -> tuple[dict, float]:
    import rasterio

    counts = {value: 0 for value in range(1, 6)}
    with rasterio.open(class_path) as source:
        transform = source.transform
        pixel_area_m2 = abs(
            transform.a * transform.e
            - transform.b * transform.d
        )
        for _, window in source.block_windows(1):
            data = source.read(1, window=window).astype(np.uint8)
            valid = data[(data >= 1) & (data <= 5)]
            values, frequencies = np.unique(
                valid,
                return_counts=True,
            )
            for value, frequency in zip(
                values,
                frequencies,
                strict=True,
            ):
                counts[int(value)] += int(frequency)
    return counts, pixel_area_m2


def _class_rows(
    output_root: Path,
    prediction: dict,
) -> tuple[list[dict], float]:
    classification = prediction.get("classification") or {}
    counts = {
        int(key): int(value)
        for key, value in (
            classification.get("actual_counts") or {}
        ).items()
    }
    areas = {
        int(key): float(value)
        for key, value in (classification.get("area_km2") or {}).items()
    }
    pixel_area_m2 = float(classification.get("pixel_area_m2") or 0)

    if (
        not counts
        or set(counts) != set(range(1, 6))
        or not areas
        or pixel_area_m2 <= 0
    ):
        class_path = prediction.get("class_raster")
        if class_path:
            class_path = _resolve_path(
                class_path,
                output_root.parent.parent,
            )
            if class_path.is_file():
                counts, pixel_area_m2 = _raster_area_statistics(class_path)
                areas = {
                    value: count * pixel_area_m2 / 1_000_000.0
                    for value, count in counts.items()
                }

    total = sum(counts.values())
    boundaries = classification.get("score_boundaries") or {}
    rows = []
    for value in range(1, 6):
        count = int(counts.get(value, 0))
        percentage = (count / total * 100.0) if total else 0.0
        boundary = boundaries.get(str(value)) or {}
        rows.append(
            {
                "等级编号": value,
                "易发性等级": CLASS_LABELS[value],
                "像元数": count,
                "面积_km2": float(areas.get(value, 0.0)),
                "面积占比_pct": percentage,
                "面积占比_显示": f"{percentage:.2f}%",
                "最低概率": boundary.get(
                    "minimum",
                    boundary.get("lowest_score"),
                ),
                "最高概率": boundary.get(
                    "maximum",
                    boundary.get("highest_score"),
                ),
            }
        )
    return rows, pixel_area_m2


def _model_record(output_root: Path) -> dict:
    prediction = _read_json(
        output_root / "prediction" / "prediction_metadata.json"
    )
    calibration = _read_json(
        output_root
        / "cross_validation"
        / "calibration_metrics.json"
    )
    workflow = _read_json(output_root / "workflow_manifest.json")
    summary = calibration.get("summary") or {}
    config = workflow.get("config") or {}
    model_id = (
        prediction.get("model_id")
        or calibration.get("model_id")
        or config.get("model_name")
        or output_root.name
    )
    classification = prediction.get("classification") or {}
    method = (
        classification.get("method")
        or config.get("classification_method")
        or "quantile"
    )
    rows, pixel_area_m2 = _class_rows(output_root, prediction)
    return {
        "model_id": model_id,
        "model_name": MODEL_LABELS.get(model_id, model_id),
        "output_root": str(output_root),
        "classification_method": method,
        "classification_thresholds": classification.get("thresholds"),
        "pixel_area_m2": pixel_area_m2,
        "roc_auc_mean": (
            summary.get("roc_auc") or {}
        ).get("mean"),
        "roc_auc_std": (
            summary.get("roc_auc") or {}
        ).get("std"),
        "average_precision_mean": (
            summary.get("average_precision") or {}
        ).get("mean"),
        "calibrated_brier_mean": (
            summary.get("calibrated_brier_score") or {}
        ).get("mean"),
        "calibrated_log_loss_mean": (
            summary.get("calibrated_log_loss") or {}
        ).get("mean"),
        "calibrated_ece_mean": (
            summary.get("calibrated_expected_calibration_error") or {}
        ).get("mean"),
        "class_rows": rows,
    }


def _metrics_frame(records: list[dict]) -> pd.DataFrame:
    rows = []
    for record in records:
        class_percentages = {
            row["等级编号"]: row["面积占比_显示"]
            for row in record["class_rows"]
        }
        rows.append(
            {
                "模型": record["model_name"],
                "模型ID": record["model_id"],
                "分类方法": METHOD_LABELS.get(
                    record["classification_method"],
                    record["classification_method"],
                ),
                "ROC_AUC": record["roc_auc_mean"],
                "ROC_AUC_std": record["roc_auc_std"],
                "AP": record["average_precision_mean"],
                "校准Brier": record["calibrated_brier_mean"],
                "校准LogLoss": record["calibrated_log_loss_mean"],
                "校准ECE": record["calibrated_ece_mean"],
                "极低占比": class_percentages.get(1),
                "低占比": class_percentages.get(2),
                "中占比": class_percentages.get(3),
                "高占比": class_percentages.get(4),
                "极高占比": class_percentages.get(5),
                "成果目录": record["output_root"],
            }
        )
    return pd.DataFrame(rows)


def _html_table(frame: pd.DataFrame) -> str:
    return frame.to_html(
        index=False,
        border=0,
        classes="report-table",
        escape=True,
    )


def _write_html(
    output_root: Path,
    records: list[dict],
    metrics: pd.DataFrame,
    area_tables: list[tuple[str, pd.DataFrame]],
) -> Path:
    reports_dir = output_root / "reports"
    reports_dir.mkdir(parents=True, exist_ok=True)
    reports_dir_html = output_root.parent / "reports"
    reports_dir_html.mkdir(parents=True, exist_ok=True)
    target = reports_dir_html / "model_comparison.html"

    sections = [
        "<h1>滑坡易发性模型对比报告</h1>",
        "<h2>模型指标与面积占比</h2>",
        _html_table(metrics),
    ]
    for record in records:
        sections.append(
            f"<h2>{html.escape(record['model_name'])}</h2>"
            f"<p>分类方法：{html.escape(record['classification_method'])}；"
            f"成果目录：{html.escape(record['output_root'])}</p>"
        )
        figures = (
            Path(record["output_root"])
            / "figures"
        )
        for filename, title in (
            ("01_validation_calibration.png", "空间验证与概率校准"),
            ("02_class_fractions.png", "五级面积占比"),
            ("03_feature_importance.png", "特征重要性"),
            ("04_roc_pr_curves.png", "ROC 与 PR 曲线"),
        ):
            path = figures / filename
            if path.is_file():
                relative = path.relative_to(reports_dir_html.parent)
                sections.append(
                    f"<h3>{title}</h3>"
                    f'<img src="{html.escape(relative.as_posix())}" '
                    'alt="{}">'.format(html.escape(title))
                )
    for model_name, table in area_tables:
        sections.append(
            f"<h3>{html.escape(model_name)}分级面积表</h3>"
            f"{_html_table(table)}"
        )

    document = f"""<!doctype html>
<html lang="zh-CN">
<head>
<meta charset="utf-8">
<title>滑坡易发性模型对比报告</title>
<style>
body {{ font-family: "等线", "DengXian", sans-serif; margin: 32px;
       color: #172033; background: #f8fafc; }}
h1, h2, h3 {{ color: #0f172a; }}
.report-table {{ border-collapse: collapse; width: 100%; background: white;
                 margin: 12px 0 28px; font-size: 13px; }}
.report-table th, .report-table td {{ border: 1px solid #cbd5e1;
                                    padding: 7px 9px; text-align: right; }}
.report-table th {{ background: #e2e8f0; }}
img {{ max-width: 100%; background: white; margin-bottom: 24px; }}
</style>
</head>
<body>
{''.join(sections)}
</body>
</html>
"""
    target.write_text(document, encoding="utf-8")
    return target


def _normalized_path(value: str | Path | None) -> str:
    if not value:
        return ""
    try:
        return os.path.normcase(str(Path(value).resolve()))
    except OSError:
        return os.path.normcase(str(value))


def _same_research_area(
    output_root: Path,
    candidate_root: Path,
) -> bool:
    current = _read_json(
        output_root / "workflow_manifest.json"
    ).get("config") or {}
    candidate = _read_json(
        candidate_root / "workflow_manifest.json"
    ).get("config") or {}
    current_data = current.get("data_dir")
    candidate_data = candidate.get("data_dir")
    if not current_data or not candidate_data:
        return True
    return _normalized_path(current_data) == _normalized_path(
        candidate_data
    )


def write_evaluation_report(output_root: str | Path) -> dict:
    """Write per-model tables and refresh a multi-model comparison."""
    output_root = Path(output_root).resolve()
    candidate_roots = [output_root]
    seen = {_normalized_path(output_root)}
    for metadata_path in output_root.parent.glob(
        "*/prediction/prediction_metadata.json"
    ):
        candidate_root = metadata_path.parent.parent
        key = _normalized_path(candidate_root)
        if key in seen or not _same_research_area(
            output_root,
            candidate_root,
        ):
            continue
        seen.add(key)
        candidate_roots.append(candidate_root)

    def completed_key(root: Path) -> tuple[str, float]:
        manifest_path = root / "workflow_manifest.json"
        manifest = _read_json(manifest_path)
        mtime = (
            manifest_path.stat().st_mtime
            if manifest_path.is_file()
            else 0.0
        )
        return (str(manifest.get("completed_at_utc") or ""), mtime)

    ordered_roots = [
        output_root,
        *sorted(
            candidate_roots[1:],
            key=completed_key,
            reverse=True,
        ),
    ]
    records = []
    selected = set()
    for candidate_root in ordered_roots:
        try:
            record = _model_record(candidate_root)
        except (OSError, ValueError, KeyError):
            continue
        if record["roc_auc_mean"] is None:
            continue
        record_key = (
            record["model_id"],
            record["classification_method"],
        )
        if record_key in selected:
            continue
        selected.add(record_key)
        records.append(record)
    if not records:
        records = [_model_record(output_root)]

    reports_dir = output_root / "reports"
    reports_dir.mkdir(parents=True, exist_ok=True)
    metrics = _metrics_frame(records)
    metrics_path = reports_dir / "model_metrics.csv"
    metrics.to_csv(
        metrics_path,
        index=False,
        encoding="utf-8-sig",
        float_format="%.4f",
    )

    area_tables = []
    area_paths = []
    for record in records:
        table = pd.DataFrame(record["class_rows"])
        candidate_reports = (
            Path(record["output_root"]) / "reports"
        )
        candidate_reports.mkdir(parents=True, exist_ok=True)
        area_path = candidate_reports / "classification_area_statistics.csv"
        table.to_csv(
            area_path,
            index=False,
            encoding="utf-8-sig",
            float_format="%.6f",
        )
        area_paths.append(str(area_path))
        area_tables.append((record["model_name"], table))

    comparison_csv = output_root.parent / "model_comparison.csv"
    metrics.to_csv(
        comparison_csv,
        index=False,
        encoding="utf-8-sig",
        float_format="%.4f",
    )
    comparison_html = _write_html(
        output_root,
        records,
        metrics,
        area_tables,
    )
    summary = {
        "status": "success",
        "model_count": len(records),
        "classification_area_csv": area_paths,
        "metrics_csv": str(metrics_path),
        "comparison_csv": str(comparison_csv),
        "comparison_html": str(comparison_html),
        "models": records,
    }
    summary_path = reports_dir / "evaluation_summary.json"
    summary_path.write_text(
        json.dumps(summary, ensure_ascii=False, indent=2),
        encoding="utf-8",
    )
    summary["summary_json"] = str(summary_path)
    return summary

