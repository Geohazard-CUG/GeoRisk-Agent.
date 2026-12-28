from __future__ import annotations

import json
import re
import sys
from datetime import datetime
from pathlib import Path
from typing import Any

from docx import Document
from docx.enum.table import WD_CELL_VERTICAL_ALIGNMENT, WD_TABLE_ALIGNMENT
from docx.enum.text import WD_ALIGN_PARAGRAPH, WD_BREAK
from docx.oxml import OxmlElement
from docx.oxml.ns import qn
from docx.shared import Cm, Inches, Pt, RGBColor


CLASS_NAMES = {
    1: "极低易发性",
    2: "低易发性",
    3: "中易发性",
    4: "高易发性",
    5: "极高易发性",
}
FEATURE_NAMES = {
    "elevation": "高程",
    "slope": "坡度",
    "curvature": "曲率",
    "plan_curvature": "平面曲率",
    "profile_curvature": "剖面曲率",
    "surface_roughness": "地表粗糙度",
    "topographic_relief": "地形起伏度",
    "twi": "地形湿度指数",
    "rainfall": "降雨量",
    "ndvi": "归一化植被指数",
    "land_use": "土地利用",
    "lithology": "岩性",
    "dist_to_fault": "距断层距离",
    "dist_to_river": "距水系距离",
    "aspect_sin": "坡向正弦分量",
    "aspect_cos": "坡向余弦分量",
    "aspect_flat": "平坦坡向指示",
    "aspect_value": "坡向连续分值",
    "aspect": "坡向",
    "slope_length": "坡长",
    "dist_to_road": "距道路距离",
    "ndbi": "归一化建筑指数 (NDBI)",
    "mndwi": "改进归一化水体指数 (MNDWI)",
    "spi": "水流强度指数 (SPI)",
}
MODEL_NAMES = {
    "random_forest": "随机森林",
    "logistic_regression": "逻辑回归",
    "xgboost": "XGBoost",
    "mlp": "多层感知机 (MLP)",
}
REPORT_FILENAME = "地质灾害评价报告.docx"
REPORT_PAYLOAD_FILENAME = "report_payload.json"
REPORT_TITLE = "滑坡地质灾害风险评价报告"
REPORT_COMPILER = "中国地质大学（武汉）QYY"
ACHIEVEMENT_CONTENT = "滑坡易发性五级分区、空间验证及专题制图。"
REPORT_TEMPLATE_PATH = (
    Path(__file__).resolve().parent
    / "assets"
    / "地质灾害评价报告_信息量法模板.docx"
)


def _read_json(path: Path) -> dict[str, Any]:
    if not path.is_file():
        return {}
    try:
        payload = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError):
        return {}
    return payload if isinstance(payload, dict) else {}


def _number(value: Any, digits: int = 4) -> str:
    try:
        return f"{float(value):.{digits}f}"
    except (TypeError, ValueError):
        return "未提供"


def _percent(value: Any, digits: int = 2) -> str:
    try:
        return f"{float(value):.{digits}f}%"
    except (TypeError, ValueError):
        return "未提供"


def _wkt_block_bounds(
    text: str,
    keyword: str,
) -> tuple[int, int] | None:
    match = re.search(rf"\b{keyword}\s*\[", text, re.IGNORECASE)
    if not match:
        return None
    start = text.find("[", match.start())
    depth = 0
    for index in range(start, len(text)):
        char = text[index]
        if char == "[":
            depth += 1
        elif char == "]":
            depth -= 1
            if depth == 0:
                return start + 1, index
    return None


def _wkt_epsg_at_top_level(text: str, start: int, end: int) -> str | None:
    for match in re.finditer(
        r'(?:AUTHORITY|ID)\s*\[\s*"EPSG"\s*,\s*"?(\d+)"?\s*\]',
        text[start:end],
        re.IGNORECASE,
    ):
        prefix = text[start : start + match.start()]
        depth = prefix.count("[") - prefix.count("]")
        if depth == 0:
            return match.group(1)
    return None


def _short_crs(value: Any) -> str:
    """Render a long WKT/PROJ CRS as a short EPSG code for the report."""
    if value is None:
        return "未提供"
    text = str(value).strip()
    if not text:
        return "未提供"
    direct = re.search(
        r"\bEPSG\s*[:：]\s*(\d{4,6})\b",
        text,
        re.IGNORECASE,
    )
    if direct:
        return f"EPSG:{direct.group(1)}"
    proj_init = re.search(
        r"\+init\s*=\s*epsg\s*:\s*(\d+)",
        text,
        re.IGNORECASE,
    )
    if proj_init:
        return f"EPSG:{proj_init.group(1)}"
    for keyword in ("PROJCS", "PROJCRS"):
        bounds = _wkt_block_bounds(text, keyword)
        if bounds is not None:
            code = _wkt_epsg_at_top_level(text, *bounds)
            if code:
                return f"EPSG:{code}"
            break
    # 对没有 EPSG 编码的投影坐标系（例如当前秭归分析所用的
    # Albers 等积投影），报告只展示其地理基准 EPSG:4326。
    for keyword in ("GEOGCS", "GEOGCRS"):
        bounds = _wkt_block_bounds(text, keyword)
        if bounds is not None:
            code = _wkt_epsg_at_top_level(text, *bounds)
            if code:
                return f"EPSG:{code}"
            break
    authorities = re.findall(
        r'(?:AUTHORITY|ID)\s*\[\s*"EPSG"\s*,\s*"?(\d+)"?\s*\]',
        text,
        re.IGNORECASE,
    )
    if authorities:
        return f"EPSG:{authorities[-1]}"
    upper = text.upper()
    if "WGS 84" in upper or "WGS_1984" in upper or "WGS84" in upper:
        return "EPSG:4326"
    name = re.split(r"[\[(]", text, maxsplit=1)[0].strip()
    return name or "未提供"


def _cover_date(value: Any) -> str:
    if not value:
        return datetime.now().strftime("%Y/%m/%d")
    text = str(value).strip()
    try:
        return datetime.fromisoformat(text).strftime("%Y/%m/%d")
    except ValueError:
        return text[:10].replace("-", "/")


def _display_path(
    value: str | Path | None,
    project_root: Path,
) -> str:
    if not value:
        return "未提供"
    path = Path(value)
    if not path.is_absolute():
        return path.as_posix()
    try:
        return path.relative_to(project_root).as_posix()
    except ValueError:
        return path.name


def _latest_map_image(output_root: Path) -> Path | None:
    preferred = (
        output_root / "reports" / "信息量法专题图.jpg",
        output_root / "reports" / "report_map.jpg",
        output_root / "reports" / "report_map.png",
    )
    for path in preferred:
        if path.is_file():
            return path
    candidates = sorted(
        (output_root / "qgis_maps").glob("*.png"),
        key=lambda path: path.stat().st_mtime,
        reverse=True,
    )
    return candidates[0] if candidates else None


def _current_model_record(
    summary: dict[str, Any],
    output_root: Path,
) -> dict[str, Any]:
    models = summary.get("models") or []
    normalized = str(output_root.resolve()).casefold()
    for record in models:
        if (
            str(Path(record.get("output_root", "")).resolve()).casefold()
            == normalized
        ):
            return record
    if models:
        return models[-1]
    return {}


def _extract_geo_stats(data_dir: Path | None) -> dict[str, Any]:
    """Extract real geographic bounds and elevation/slope statistics from rasters."""
    if data_dir is None or not data_dir.is_dir():
        return {}
    stats_out: dict[str, Any] = {}
    elev_path = data_dir / "elevation.tif"
    slope_path = data_dir / "slope.tif"
    if not elev_path.is_file() and not slope_path.is_file():
        return {}
    try:
        import numpy as np
        import rasterio
        from rasterio.warp import transform_bounds

        if elev_path.is_file():
            with rasterio.open(elev_path) as src:
                arr = src.read(1).astype(np.float64)
                if src.nodata is not None:
                    arr[arr == src.nodata] = np.nan
                finite = arr[np.isfinite(arr)]
                if finite.size > 0:
                    stats_out["elevation_min"] = round(float(finite.min()), 1)
                    stats_out["elevation_max"] = round(float(finite.max()), 1)
                    stats_out["elevation_mean"] = round(float(finite.mean()), 1)
                if src.crs:
                    try:
                        w = transform_bounds(src.crs, "EPSG:4326", *src.bounds)
                        stats_out["lon_min"] = round(float(w[0]), 4)
                        stats_out["lat_min"] = round(float(w[1]), 4)
                        stats_out["lon_max"] = round(float(w[2]), 4)
                        stats_out["lat_max"] = round(float(w[3]), 4)
                    except Exception:
                        pass
        if slope_path.is_file():
            with rasterio.open(slope_path) as src:
                arr = src.read(1).astype(np.float64)
                if src.nodata is not None:
                    arr[arr == src.nodata] = np.nan
                finite = arr[np.isfinite(arr)]
                if finite.size > 0:
                    stats_out["slope_mean"] = round(float(finite.mean()), 1)
                    stats_out["slope_max"] = round(float(finite.max()), 1)
    except Exception:
        return stats_out
    return stats_out


def _load_or_compute_analytics(
    output_root: Path,
    data_dir: Path | None,
) -> dict[str, Any]:
    """Load reports/enhanced_analytics.json, computing it on-the-fly if inputs exist."""
    analytics_path = output_root / "reports" / "enhanced_analytics.json"
    if analytics_path.is_file():
        loaded = _read_json(analytics_path)
        if loaded.get("status") == "success":
            rfr_path = output_root / "reports" / "susceptibility_raster_fr.json"
            if rfr_path.is_file():
                fresh_rfr = _read_json(rfr_path)
                if fresh_rfr.get("status") == "success" and fresh_rfr.get("rows"):
                    loaded["susceptibility_raster_fr"] = fresh_rfr
            tmap = (loaded.get("thematic_map") or {}).get("figure_path")
            smap = (loaded.get("study_area_map") or {}).get("figure_path")
            if tmap and Path(tmap).is_file() and (not (data_dir and (data_dir / "elevation.tif").is_file()) or (smap and Path(smap).is_file())):
                return loaded
    samples_csv = output_root / "samples" / "model_samples.csv"
    model_art = output_root / "model" / "model_artifact.joblib"
    class_tif = output_root / "prediction" / "susceptibility_class.tif"
    if samples_csv.is_file() and model_art.is_file() and class_tif.is_file():
        try:
            from .analytics import generate_enhanced_analytics

            return generate_enhanced_analytics(output_root, data_dir=data_dir)
        except Exception:
            pass
    return _read_json(analytics_path)


def _load_sibling_risk_summary(output_root: Path) -> dict[str, Any]:
    """Detect completed H×V risk_run summary alongside susceptibility_run."""
    for cand in (
        output_root.parent / "risk_run" / "risk_summary.json",
        output_root / "risk_run" / "risk_summary.json",
    ):
        if cand.is_file():
            data = _read_json(cand)
            if data and (data.get("classes") or data.get("class_stats") or data.get("risk_classes")):
                return {**data, "evaluated": True, "source_path": str(cand)}
    return {"evaluated": False}


def build_report_payload(output_root: str | Path) -> dict[str, Any]:
    """Normalize existing workflow outputs into a report-ready data model."""
    output_root = Path(output_root).resolve()
    project_root = (
        output_root.parent.parent
        if output_root.parent.name == "output"
        else output_root.parent
    )
    reports_dir = output_root / "reports"
    workflow = _read_json(output_root / "workflow_manifest.json")
    prediction = _read_json(
        output_root / "prediction" / "prediction_metadata.json"
    )
    calibration = _read_json(
        output_root / "cross_validation" / "calibration_metrics.json"
    )
    samples = _read_json(output_root / "samples" / "sample_metadata.json")
    training = _read_json(output_root / "model" / "training_report.json")
    summary = _read_json(reports_dir / "evaluation_summary.json")
    model_record = _current_model_record(summary, output_root)
    config = workflow.get("config") or samples.get("config") or {}
    grid = samples.get("grid") or {}
    classification = prediction.get("classification") or {}
    metrics = calibration.get("summary") or {}
    feature_columns = (
        (prediction.get("feature_inputs") or {}).get("feature_columns")
        or calibration.get("feature_columns")
        or config.get("available_features")
        or []
    )
    feature_labels = (
        (prediction.get("feature_inputs") or {}).get("feature_labels")
        or {}
    )
    class_rows = model_record.get("class_rows") or []
    if not class_rows:
        boundaries = classification.get("score_boundaries") or {}
        area_km2 = classification.get("area_km2") or {}
        fractions = classification.get("actual_fractions") or {}
        counts = classification.get("actual_counts") or {}
        for class_id in range(1, 6):
            boundary = boundaries.get(str(class_id)) or {}
            class_rows.append(
                {
                    "等级编号": class_id,
                    "易发性等级": CLASS_NAMES[class_id],
                    "像元数": counts.get(str(class_id), 0),
                    "面积_km2": area_km2.get(str(class_id), 0),
                    "面积占比_显示": _percent(
                        float(fractions.get(str(class_id), 0)) * 100
                    ),
                    "最低概率": boundary.get("minimum"),
                    "最高概率": boundary.get("maximum"),
                }
            )

    figures_dir = output_root / "figures"
    figures = [
        {
            "title": title,
            "path": str(path),
        }
        for path, title in (
            (
                figures_dir / "01_validation_calibration.png",
                "空间验证与概率校准",
            ),
            (
                figures_dir / "04_roc_pr_curves.png",
                "ROC 曲线与 PR 曲线",
            ),
            (
                figures_dir / "03_feature_importance.png",
                "评价因子重要性",
            ),
            (
                figures_dir / "02_class_fractions.png",
                "易发性等级面积占比",
            ),
        )
        if path.is_file()
    ]
    map_image = _latest_map_image(output_root)
    warnings = list(
        dict.fromkeys(
            [
                *list(prediction.get("quality_warnings") or []),
                *list(samples.get("quality_warnings") or []),
                *list(training.get("quality_warnings") or []),
            ]
        )
    )
    unavailable = list(
        (prediction.get("feature_inputs") or {}).get(
            "unavailable_feature_columns",
            [],
        )
        or samples.get("missing_features")
        or []
    )
    outputs = workflow.get("outputs") or {}
    resolved_data_dir = Path(config["data_dir"]) if config.get("data_dir") else None
    geo_stats = _extract_geo_stats(resolved_data_dir)
    analytics = _load_or_compute_analytics(output_root, resolved_data_dir)
    multi_model = _read_json(reports_dir / "multi_model_comparison.json")
    risk_real = _load_sibling_risk_summary(output_root)

    # Read study area display name from project.json if present
    study_area_name = "研究区"
    for pjson in (
        project_root / "project.json",
        output_root.parent.parent / "project.json",
    ):
        if pjson.is_file():
            pm = _read_json(pjson)
            if pm.get("name"):
                study_area_name = str(pm["name"])
                break

    # Fix geographic-CRS area calculation (degree^2 -> km^2) when class_rows report ~0 km^2
    total_area_km2 = sum(float(row.get("面积_km2") or 0) for row in class_rows)
    if total_area_km2 < 0.01 and grid.get("transform"):
        import math

        tf = grid["transform"]
        dx, dy = abs(float(tf[0])), abs(float(tf[4]))
        if dx < 1.0 and dy < 1.0:
            mid_lat = (
                0.5 * (geo_stats["lat_min"] + geo_stats["lat_max"])
                if geo_stats.get("lat_min") is not None and geo_stats.get("lat_max") is not None
                else float(tf[5]) - 0.5 * dy * float(grid.get("height") or 0)
            )
            px_km2 = (dx * 111.32 * max(0.2, math.cos(math.radians(mid_lat)))) * (dy * 111.32)
            for row in class_rows:
                px_cnt = int(row.get("像元数") or 0)
                row["面积_km2"] = round(px_cnt * px_km2, 4)
            total_area_km2 = sum(float(row.get("面积_km2") or 0) for row in class_rows)

    def _cn_feature_label(feat: str) -> str:
        raw = str(feature_labels.get(feat) or "").strip()
        if raw and raw != feat:
            return raw
        return FEATURE_NAMES.get(feat, feat)

    report_mode = "dual_risk" if risk_real.get("evaluated") else "susceptibility"
    eval_type = (
        "一般调查区滑坡易发性与综合风险评价"
        if report_mode == "dual_risk"
        else "一般调查区统计模型易发性评价"
    )
    hazard_status = "success" if risk_real.get("evaluated") else "not_evaluated"
    vuln_status = "success" if risk_real.get("evaluated") else "not_evaluated"
    risk_status = "success" if risk_real.get("evaluated") else "not_evaluated"

    payload = {
        "schema_version": "2.0",
        "report_mode": report_mode,
        "generated_at": datetime.now().astimezone().isoformat(
            timespec="seconds"
        ),
        "report_title": REPORT_TITLE,
        "evaluation_type": eval_type,
        "compiler": REPORT_COMPILER,
        "achievement_content": (
            "滑坡易发性五级分区、空间验证、SHAP 可解释性、栅格频率比检验、专题制图及综合风险区划。"
            if report_mode == "dual_risk"
            else "滑坡易发性五级分区、空间验证、SHAP 可解释性、栅格频率比检验及专题制图。"
        ),
        "run_id": output_root.name,
        "output_root": _display_path(output_root, project_root),
        "status": {
            "workflow": workflow.get("status"),
            "susceptibility": prediction.get("status"),
            "hazard": hazard_status,
            "vulnerability": vuln_status,
            "risk": risk_status,
        },
        "project": {
            "name": "滑坡地质灾害易发性评价",
            "study_area_name": study_area_name,
            "data_dir": _display_path(
                config.get("data_dir"),
                project_root,
            ),
            "crs": _short_crs(grid.get("crs")),
            "crs_full": grid.get("crs"),
            "pixel_size": (
                f"{abs(float(grid['transform'][0])):.0f} m"
                if grid.get("transform") and abs(float(grid["transform"][0])) >= 1.0
                else (
                    f"{abs(float(grid['transform'][0])) * 111320:.0f} m"
                    if grid.get("transform")
                    else "30 m"
                )
            ),
            "width": grid.get("width"),
            "height": grid.get("height"),
            "valid_pixels": prediction.get("valid_pixels"),
            "area_km2": total_area_km2,
            "total_area_km2": total_area_km2,
            "geo_stats": geo_stats,
        },
        "data": {
            "landslide_inventory": _display_path((
                samples.get("source_files") or {}
            ).get("landslide_locations.tif"),
                project_root,
            ),
            "features": [
                {
                    "id": feature,
                    "name": _cn_feature_label(feature),
                }
                for feature in feature_columns
            ],
            "samples": {
                "positive": samples.get("sampled_positive"),
                "negative": samples.get("sampled_negative"),
                "total": samples.get("sample_total"),
                "domain_prevalence": samples.get(
                    "domain_prevalence"
                ),
                "negative_buffer_m": config.get("negative_buffer_m", 0.0),
                "oversampling_method": config.get("oversampling_method", "none"),
            },
            "quality_warnings": warnings,
            "unavailable_features": unavailable,
        },
        "factors": [
            {
                "name": feature,
                "label": _cn_feature_label(feature),
            }
            for feature in feature_columns
        ],
        "samples": {
            "sampled_positive": samples.get("sampled_positive"),
            "sampled_negative": samples.get("sampled_negative"),
            "sample_total": samples.get("sample_total"),
        },
        "model": {
            "id": config.get("model_name")
            or calibration.get("model_id"),
            "name": MODEL_NAMES.get(
                config.get("model_name")
                or calibration.get("model_id"),
                config.get("model_name")
                or calibration.get("model_id")
                or "未提供",
            ),
            "model_name": MODEL_NAMES.get(
                config.get("model_name")
                or calibration.get("model_id"),
                config.get("model_name")
                or calibration.get("model_id")
                or "未提供",
            ),
            "n_folds": config.get("n_folds") or 5,
            "parameters": config.get("model_parameters") or {},
            "seed": config.get("seed"),
            "cross_validation": {
                "folds": config.get("n_folds"),
                "block_rows": config.get("block_rows"),
                "block_cols": config.get("block_cols"),
                "calibration_method": config.get("calibration_method"),
            },
            "metrics": {
                "roc_auc": metrics.get("roc_auc"),
                "average_precision": metrics.get("average_precision"),
                "calibrated_brier": metrics.get(
                    "calibrated_brier_score"
                ),
                "calibrated_log_loss": metrics.get(
                    "calibrated_log_loss"
                ),
                "calibrated_ece": metrics.get(
                    "calibrated_expected_calibration_error"
                ),
            },
        },
        "validation": {
            "roc_auc": metrics.get("roc_auc"),
            "pr_auc": metrics.get("average_precision"),
            "brier_score": metrics.get("calibrated_brier_score"),
        },
        "susceptibility": {
            "classification_method": config.get(
                "classification_method"
            )
            or classification.get("method"),
            "class_fractions": config.get("class_fractions") or {},
            "classes": class_rows,
            "probability_statistics": prediction.get(
                "probability_statistics"
            )
            or {},
            "interpretation": prediction.get("interpretation"),
        },
        "analytics": analytics,
        "multi_model": multi_model,
        "risk_real": risk_real,
        "hazard": {
            "status": hazard_status,
            "reason": (
                "已完成基于易发性与降雨重现期的危险性指数合成。"
                if hazard_status == "success"
                else (
                    "当前成果未包含连续10年以上降雨重现期资料"
                    "或地震工况资料，尚未开展危险性评价。"
                )
            ),
        },
        "vulnerability": {
            "status": vuln_status,
            "reason": (
                "已完成区域承灾体易损性指数空间评估。"
                if vuln_status == "success"
                else (
                    "当前成果未包含受威胁人员、房屋、道路和基础设施"
                    "等承灾体调查数据，尚未开展易损性评价。"
                )
            ),
        },
        "risk": {
            "status": risk_status,
            "reason": (
                "已完成危险性与易损性叠加（Risk=H×V）四级风险区划。"
                if risk_status == "success"
                else (
                    "危险性结果和承灾体易损性结果均未形成，"
                    "未生成四等级地质灾害风险区划。"
                )
            ),
            "matrix": [
                ["极高", "极高", "高", "中"],
                ["极高", "高", "中", "中"],
                ["高", "高", "中", "低"],
                ["高", "中", "低", "低"],
            ],
        },
        "figures": figures,
        "map_image": (
            (analytics.get("thematic_map") or {}).get("figure_path")
            or (str(map_image) if map_image else None)
        ),
        "outputs": {
            key: (
                [
                    _display_path(item, project_root)
                    for item in value
                ]
                if isinstance(value, list)
                else _display_path(value, project_root)
            )
            for key, value in outputs.items()
        },
    }

    from .report_narrative import generate_report_narrative

    payload["narrative"] = generate_report_narrative(payload)
    return payload


def _set_run_font(
    run,
    *,
    chinese: str = "宋体",
    latin: str = "Times New Roman",
    size: float = 10.5,
    bold: bool = False,
    color: str = "000000",
) -> None:
    run.font.name = latin
    run.font.size = Pt(size)
    run.font.bold = bold
    run.font.color.rgb = RGBColor.from_string(color)
    run._element.get_or_add_rPr().rFonts.set(qn("w:eastAsia"), chinese)
    run._element.get_or_add_rPr().rFonts.set(qn("w:ascii"), latin)
    run._element.get_or_add_rPr().rFonts.set(qn("w:hAnsi"), latin)


def _set_cell_shading(cell, fill: str) -> None:
    properties = cell._tc.get_or_add_tcPr()
    shading = properties.find(qn("w:shd"))
    if shading is None:
        shading = OxmlElement("w:shd")
        properties.append(shading)
    shading.set(qn("w:fill"), fill)


def _set_cell_borders(cell, color: str = "D9D9D9", size: str = "6") -> None:
    properties = cell._tc.get_or_add_tcPr()
    borders = properties.first_child_found_in("w:tcBorders")
    if borders is None:
        borders = OxmlElement("w:tcBorders")
        properties.append(borders)
    for edge in ("top", "left", "bottom", "right", "insideH", "insideV"):
        element = borders.find(qn(f"w:{edge}"))
        if element is None:
            element = OxmlElement(f"w:{edge}")
            borders.append(element)
        element.set(qn("w:val"), "single")
        element.set(qn("w:sz"), size)
        element.set(qn("w:color"), color)

def _set_three_line_table_borders(table) -> None:
    """将表格设置为标准三线表样式（无竖线，首尾粗线，表头下细线）"""
    tbl = table._tbl
    tblPr = tbl.tblPr
    borders = OxmlElement('w:tblBorders')
    
    # 定义边框样式
    for edge in ('top', 'left', 'bottom', 'right', 'insideH', 'insideV'):
        element = OxmlElement(f'w:{edge}')
        if edge in ('top', 'bottom'):
            element.set(qn('w:val'), 'single')
            element.set(qn('w:sz'), '12')  # 粗线（1.5磅，sz是八分之一磅）
        elif edge == 'insideH':
            element.set(qn('w:val'), 'single')
            element.set(qn('w:sz'), '6')   # 细线（0.75磅）
        else:
            element.set(qn('w:val'), 'none') # 去掉竖线和左右边框
            element.set(qn('w:sz'), '0')
        element.set(qn('w:space'), '0')
        element.set(qn('w:color'), '000000')
        borders.append(element)
        
    tblPr.append(borders)


def _set_cell_margins(cell, top: int = 80, bottom: int = 80) -> None:
    properties = cell._tc.get_or_add_tcPr()
    margins = properties.first_child_found_in("w:tcMar")
    if margins is None:
        margins = OxmlElement("w:tcMar")
        properties.append(margins)
    for key, value in (
        ("top", top),
        ("left", 110),
        ("bottom", bottom),
        ("right", 110),
    ):
        node = margins.find(qn(f"w:{key}"))
        if node is None:
            node = OxmlElement(f"w:{key}")
            margins.append(node)
        node.set(qn("w:w"), str(value))
        node.set(qn("w:type"), "dxa")


def _remove_paragraph_borders(element) -> None:
    properties = element.find(qn("w:pPr"))
    if properties is None:
        return
    borders = properties.find(qn("w:pBdr"))
    if borders is not None:
        properties.remove(borders)


def _write_cell(
    cell,
    text: Any,
    *,
    bold: bool = False,
    color: str = "000000",
    align: WD_ALIGN_PARAGRAPH | None = None,
    size: float = 9,
) -> None:
    cell.text = ""
    paragraph = cell.paragraphs[0]
    paragraph.alignment = align or WD_ALIGN_PARAGRAPH.LEFT
    paragraph.paragraph_format.space_before = Pt(0)
    paragraph.paragraph_format.space_after = Pt(0)
    paragraph.paragraph_format.line_spacing = 1.05
    run = paragraph.add_run(str(text))
    _set_run_font(
        run,
        size=size,
        bold=bold,
        color=color,
    )
    cell.vertical_alignment = WD_CELL_VERTICAL_ALIGNMENT.CENTER
    # _set_cell_borders(cell)
    _set_cell_margins(cell)


def _set_repeat_table_header(row) -> None:
    properties = row._tr.get_or_add_trPr()
    repeat = OxmlElement("w:tblHeader")
    repeat.set(qn("w:val"), "true")
    properties.append(repeat)


def _prevent_row_split(row) -> None:
    properties = row._tr.get_or_add_trPr()
    cant_split = OxmlElement("w:cantSplit")
    properties.append(cant_split)


def _add_table(
    doc: Document,
    headers: list[str],
    rows: list[list[Any]],
    *,
    widths: list[float] | None = None,
    alignments: list[int] | None = None,
) -> Any:
    table = doc.add_table(rows=1, cols=len(headers))
    table.alignment = WD_TABLE_ALIGNMENT.CENTER
    table.autofit = False
    header = table.rows[0]
    _set_repeat_table_header(header)
    _prevent_row_split(header)
    for index, value in enumerate(headers):
        cell = header.cells[index]
        _write_cell(
            cell,
            value,
            bold=True,
            color="000000",
            align=WD_ALIGN_PARAGRAPH.CENTER,
        )
        if widths:
            cell.width = Cm(widths[index])
    for row_index, values in enumerate(rows):
        row = table.add_row()
        _prevent_row_split(row)
        for index, value in enumerate(values):
            cell = row.cells[index]
            alignment = (
                alignments[index]
                if alignments and index < len(alignments)
                else WD_ALIGN_PARAGRAPH.LEFT
            )
            _write_cell(
                cell,
                value,
                align=alignment,
            )
            if widths:
                cell.width = Cm(widths[index])

    _set_three_line_table_borders(table)
    for row in table.rows:
        for cell in row.cells:
            properties = cell._tc.get_or_add_tcPr()
            rcBorders = properties.find(qn("w:tcBorders"))
            if rcBorders is not None:
                properties.remove(rcBorders)
            _set_cell_margins(cell, top=50, bottom=50)

    doc.add_paragraph().paragraph_format.space_after = Pt(0)
    return table


def _next_table_num(doc: Document) -> int:
    n = getattr(doc, "_georisk_table_seq", 0) + 1
    setattr(doc, "_georisk_table_seq", n)
    return n


def _add_caption(doc: Document, text: str) -> None:
    if text.startswith("表 ") and not text.startswith("表 A") and not text.startswith("表 B") and not text.startswith("表 C"):
        # Normalize sequential table numbering automatically
        m = re.match(r"^表\s+\d+\s+(.*)$", text)
        if m:
            text = f"表 {_next_table_num(doc)}  {m.group(1)}"
    paragraph = doc.add_paragraph()
    paragraph.alignment = WD_ALIGN_PARAGRAPH.CENTER
    paragraph.paragraph_format.space_before = Pt(2)
    paragraph.paragraph_format.space_after = Pt(8)
    run = paragraph.add_run(text)
    _set_run_font(run, chinese="宋体", latin="Times New Roman", size=9)


def _add_body(doc: Document, text: str, *, indent: bool = True) -> None:
    paragraph = doc.add_paragraph()
    paragraph.paragraph_format.space_before = Pt(0)
    paragraph.paragraph_format.space_after = Pt(6)
    paragraph.paragraph_format.line_spacing = 1.5
    if indent:
        paragraph.paragraph_format.first_line_indent = Cm(0.74)
    run = paragraph.add_run(text)
    _set_run_font(run, size=10.5)


def _add_heading(doc: Document, text: str, level: int) -> None:
    paragraph = doc.add_heading(level=level)
    paragraph.paragraph_format.keep_with_next = True
    run = paragraph.add_run(text)
    _set_run_font(
        run,
        chinese="黑体",
        latin="Arial",
        size={1: 16, 2: 13, 3: 11.5}.get(level, 11.5),
        bold=True,
        color="000000",
    )


def _add_figure(
    doc: Document,
    path: str | Path,
    title: str,
    number: int,
) -> None:
    image_path = Path(path)
    if not image_path.is_file():
        return
    paragraph = doc.add_paragraph()
    paragraph.alignment = WD_ALIGN_PARAGRAPH.CENTER
    paragraph.paragraph_format.keep_with_next = True
    paragraph.paragraph_format.space_before = Pt(6)
    run = paragraph.add_run()
    run.add_picture(str(image_path), width=Inches(6.25))
    _add_caption(doc, f"图 {number}  {title}")


def _add_equation(doc: Document, expr: str, eq_num: str) -> None:
    """Insert a centered native Word OMML equation with right-aligned equation number."""
    from docx.oxml import parse_xml

    table = doc.add_table(rows=1, cols=2)
    table.alignment = WD_TABLE_ALIGNMENT.CENTER
    table.autofit = False
    for cell in table.rows[0].cells:
        tc_pr = cell._tc.get_or_add_tcPr()
        borders = OxmlElement("w:tcBorders")
        for edge in ("top", "left", "bottom", "right", "insideH", "insideV"):
            el = OxmlElement(f"w:{edge}")
            el.set(qn("w:val"), "none")
            borders.append(el)
        tc_pr.append(borders)
    c_eq, c_num = table.rows[0].cells
    c_eq.width = Cm(13.8)
    c_num.width = Cm(2.0)
    c_eq.vertical_alignment = WD_CELL_VERTICAL_ALIGNMENT.CENTER
    c_num.vertical_alignment = WD_CELL_VERTICAL_ALIGNMENT.CENTER

    p_eq = c_eq.paragraphs[0]
    p_eq.alignment = WD_ALIGN_PARAGRAPH.CENTER
    p_eq.paragraph_format.space_before = Pt(4)
    p_eq.paragraph_format.space_after = Pt(4)
    safe_expr = (
        expr.replace("&", "&amp;")
        .replace("<", "&lt;")
        .replace(">", "&gt;")
    )
    omml = parse_xml(
        '<m:oMath xmlns:m="http://schemas.openxmlformats.org/officeDocument/2006/math">'
        f"<m:r><m:t>{safe_expr}</m:t></m:r>"
        "</m:oMath>"
    )
    p_eq._p.append(omml)

    p_num = c_num.paragraphs[0]
    p_num.alignment = WD_ALIGN_PARAGRAPH.RIGHT
    p_num.paragraph_format.space_before = Pt(4)
    p_num.paragraph_format.space_after = Pt(4)
    r_num = p_num.add_run(f"({eq_num})")
    _set_run_font(r_num, chinese="宋体", latin="Times New Roman", size=10.5)


def _add_page_number(paragraph) -> None:
    paragraph.alignment = WD_ALIGN_PARAGRAPH.CENTER
    run = paragraph.add_run()
    begin = OxmlElement("w:fldChar")
    begin.set(qn("w:fldCharType"), "begin")
    instruction = OxmlElement("w:instrText")
    instruction.set(qn("xml:space"), "preserve")
    instruction.text = " PAGE "
    separate = OxmlElement("w:fldChar")
    separate.set(qn("w:fldCharType"), "separate")
    text = OxmlElement("w:t")
    text.text = "1"
    end = OxmlElement("w:fldChar")
    end.set(qn("w:fldCharType"), "end")
    run._r.extend([begin, instruction, separate, text, end])


def _add_toc_field(doc: Document) -> None:
    paragraph = doc.add_paragraph()
    run = paragraph.add_run()
    begin = OxmlElement("w:fldChar")
    begin.set(qn("w:fldCharType"), "begin")
    instruction = OxmlElement("w:instrText")
    instruction.set(qn("xml:space"), "preserve")
    instruction.text = r'TOC \o "1-2" \h \z \u'
    separate = OxmlElement("w:fldChar")
    separate.set(qn("w:fldCharType"), "separate")
    fallback = OxmlElement("w:t")
    fallback.text = "目录将在文档打开后自动更新"
    end = OxmlElement("w:fldChar")
    end.set(qn("w:fldCharType"), "end")
    run._r.extend([begin, instruction, separate, fallback, end])


def _enable_update_fields(doc: Document) -> None:
    settings = doc.settings.element
    update = settings.find(qn("w:updateFields"))
    if update is None:
        update = OxmlElement("w:updateFields")
        settings.append(update)
    update.set(qn("w:val"), "true")


def _clear_paragraph_content(paragraph) -> None:
    for child in list(paragraph._p):
        if child.tag != qn("w:pPr"):
            paragraph._p.remove(child)


def _open_report_template() -> Document:
    """Open the packaged report template and keep its visual system."""

    if not REPORT_TEMPLATE_PATH.is_file():
        return Document()
    document = Document(REPORT_TEMPLATE_PATH)
    body = document._element.body
    for child in list(body):
        if child.tag != qn("w:sectPr"):
            body.remove(child)
    return document


def _configure_document(
    doc: Document,
    *,
    preserve_template_styles: bool = False,
) -> None:
    section = doc.sections[0]
    section.page_height = Cm(29.7)
    section.page_width = Cm(21.0)
    section.top_margin = Cm(2.5)
    section.bottom_margin = Cm(2.3)
    section.left_margin = Cm(2.5)
    section.right_margin = Cm(2.3)
    section.header_distance = Cm(1.2)
    section.footer_distance = Cm(1.2)
    section.different_first_page_header_footer = True

    if not preserve_template_styles:
        styles = doc.styles
        normal = styles["Normal"]
        normal.font.name = "Times New Roman"
        normal.font.size = Pt(10.5)
        normal._element.rPr.rFonts.set(qn("w:eastAsia"), "宋体")
        normal.paragraph_format.line_spacing = 1.5
        normal.paragraph_format.space_after = Pt(6)

        for style_name, size in (
            ("Heading 1", 16),
            ("Heading 2", 13),
            ("Heading 3", 11.5),
        ):
            style = styles[style_name]
            style.font.name = "Arial"
            style.font.size = Pt(size)
            style.font.bold = True
            style.font.color.rgb = RGBColor(0, 0, 0)
            style._element.rPr.rFonts.set(qn("w:eastAsia"), "黑体")
            style.paragraph_format.space_before = Pt(12)
            style.paragraph_format.space_after = Pt(7)
            style.paragraph_format.keep_with_next = True

        title = styles["Title"]
        title.font.name = "Arial"
        title.font.size = Pt(26)
        title.font.bold = True
        title.font.color.rgb = RGBColor(0, 0, 0)
        title._element.rPr.rFonts.set(qn("w:eastAsia"), "黑体")
        title.paragraph_format.alignment = WD_ALIGN_PARAGRAPH.CENTER
        title.paragraph_format.space_before = Pt(72)
        title.paragraph_format.space_after = Pt(24)
        _remove_paragraph_borders(title._element)

    for header in section.header.paragraphs:
        _clear_paragraph_content(header)
    for header in section.first_page_header.paragraphs:
        _clear_paragraph_content(header)
    for footer in section.footer.paragraphs:
        _clear_paragraph_content(footer)
    for footer in section.first_page_footer.paragraphs:
        _clear_paragraph_content(footer)

    header = section.header.paragraphs[0]
    header.alignment = WD_ALIGN_PARAGRAPH.RIGHT
    run = header.add_run(REPORT_TITLE)
    _set_run_font(run, size=8.5, color="666666")
    _add_page_number(section.footer.paragraphs[0])
    first_header = section.first_page_header.paragraphs[0]
    _clear_paragraph_content(first_header)
    _clear_paragraph_content(section.first_page_footer.paragraphs[0])

    doc.core_properties.title = REPORT_TITLE
    doc.core_properties.subject = (
        "基于现有工作流成果生成的标准化地质灾害评价报告"
    )
    doc.core_properties.author = "Landslide AI Agent"
    doc.core_properties.keywords = (
        "地质灾害; 滑坡; 易发性; 危险性; 易损性; 风险评价"
    )
    _enable_update_fields(doc)


def _add_cover(doc: Document, payload: dict[str, Any]) -> None:
    title = doc.add_paragraph()
    title.alignment = WD_ALIGN_PARAGRAPH.CENTER
    title.paragraph_format.space_before = Pt(90)
    title.paragraph_format.space_after = Pt(18)
    title.paragraph_format.line_spacing = 1.0
    title_run = title.add_run(payload["report_title"])
    _set_run_font(
        title_run,
        chinese="黑体",
        latin="Arial",
        size=26,
        bold=True,
    )

    subtitle = doc.add_paragraph()
    subtitle.alignment = WD_ALIGN_PARAGRAPH.CENTER
    subtitle.paragraph_format.space_before = Pt(0)
    subtitle.paragraph_format.space_after = Pt(0)
    subtitle.paragraph_format.line_spacing = 1.0
    subtitle_run = subtitle.add_run(payload["evaluation_type"])
    _set_run_font(subtitle_run, size=13)

    compiler = doc.add_paragraph()
    compiler.alignment = WD_ALIGN_PARAGRAPH.CENTER
    compiler.paragraph_format.space_before = Pt(180)
    compiler.paragraph_format.space_after = Pt(8)
    compiler.paragraph_format.line_spacing = 1.0
    compiler_run = compiler.add_run(
        f"编制单位：{payload.get('compiler') or REPORT_COMPILER}"
    )
    _set_run_font(compiler_run, size=14)

    generated = doc.add_paragraph()
    generated.alignment = WD_ALIGN_PARAGRAPH.CENTER
    generated.paragraph_format.space_before = Pt(0)
    generated.paragraph_format.space_after = Pt(0)
    generated.paragraph_format.line_spacing = 1.0
    generated_run = generated.add_run(
        f"生成时间：{_cover_date(payload.get('generated_at'))}"
    )
    _set_run_font(generated_run, size=14)

    content = doc.add_paragraph()
    content.alignment = WD_ALIGN_PARAGRAPH.CENTER
    content.paragraph_format.space_before = Pt(210)
    content.paragraph_format.space_after = Pt(0)
    content.paragraph_format.line_spacing = 1.0
    content_run = content.add_run(
        "成果内容："
        f"{payload.get('achievement_content') or ACHIEVEMENT_CONTENT}"
    )
    _set_run_font(content_run, size=10.5)

    doc.add_page_break()


def _add_summary(
    doc: Document,
    payload: dict[str, Any],
) -> None:
    _add_heading(doc, "摘要", 1)
    narrative = payload.get("narrative") or {}
    abstract_text = narrative.get("abstract")
    if abstract_text:
        _add_body(doc, str(abstract_text))
    else:
        metrics = payload["model"]["metrics"]
        roc = metrics.get("roc_auc") or {}
        _add_body(
            doc,
            (
                f"本报告利用{payload['model']['name']}模型开展滑坡地质灾害易发性评价，"
                f"空间交叉验证平均 ROC-AUC 为 {_number(roc.get('mean'))}。"
            ),
        )
    keywords = narrative.get("keywords") or [
        "滑坡易发性评价",
        payload["model"]["name"],
        "空间交叉验证",
        "频率比",
        "SHAP 可解释性",
    ]
    p_kw = doc.add_paragraph()
    p_kw.paragraph_format.first_line_indent = Cm(0)
    p_kw.paragraph_format.space_before = Pt(6)
    p_kw.paragraph_format.space_after = Pt(6)
    r_lbl = p_kw.add_run("关键词：")
    _set_run_font(r_lbl, chinese="黑体", latin="Times New Roman", size=10.5, bold=True)
    r_val = p_kw.add_run("；".join(str(k) for k in keywords))
    _set_run_font(r_val, chinese="宋体", latin="Times New Roman", size=10.5)

    doc.add_page_break()
    _add_heading(doc, "目录", 1)
    _add_toc_field(doc)
    doc.add_page_break()


def _add_project_section(
    doc: Document,
    payload: dict[str, Any],
) -> None:
    _add_heading(doc, "1  研究区概况与报告范围", 1)
    narrative = payload.get("narrative") or {}
    _add_body(
        doc,
        str(
            narrative.get("study_area_overview")
            or (
                "本报告面向一般调查区滑坡地质灾害易发性评价，评价单元为规则栅格单元，"
                "系统汇总数据准备、因子频率比统计、模型训练、空间交叉验证、SHAP 可解释性、"
                "五级易发性分区与专题制图成果。"
            )
        ),
    )
    geo = (payload.get("project") or {}).get("geo_stats") or {}
    rows = [
        ["研究区名称", payload["project"].get("study_area_name") or payload["project"]["name"]],
        ["有效评价面积", f"{payload['project']['area_km2']:.2f} km²"],
        ["有效像元数", payload["project"]["valid_pixels"] or "未提供"],
        [
            "栅格尺寸",
            (
                f"{payload['project']['width']} × {payload['project']['height']}"
                if payload["project"]["width"]
                else "未提供"
            ),
        ],
        ["参考坐标系", payload["project"]["crs"] or "未提供"],
        ["评价单元分辨率", payload["project"]["pixel_size"]],
    ]
    if geo.get("elevation_min") is not None and geo.get("elevation_max") is not None:
        rows.append(
            [
                "高程范围与均值",
                f"{geo['elevation_min']:.0f}–{geo['elevation_max']:.0f} m（均值 {geo.get('elevation_mean', 0):.0f} m）",
            ]
        )
    if geo.get("slope_mean") is not None:
        rows.append(
            [
                "坡度均值与最大值",
                f"均值 {geo['slope_mean']:.1f}°，最大 {geo.get('slope_max', 0):.1f}°",
            ]
        )
    rows.extend(
        [
            ["成果运行编号", payload["run_id"]],
            ["报告模式", "易发性 + 综合风险评价（Risk=H×V）" if payload.get("report_mode") == "dual_risk" else "滑坡易发性专题评价"],
        ]
    )
    _add_table(
        doc,
        ["属性项", "参数值"],
        rows,
        widths=[4.4, 11.4],
        alignments=[
            WD_ALIGN_PARAGRAPH.CENTER,
            WD_ALIGN_PARAGRAPH.LEFT,
        ],
    )
    _add_caption(doc, "表 1  研究区空间范围与运行基础信息")


def _add_data_section(
    doc: Document,
    payload: dict[str, Any],
) -> None:
    _add_heading(doc, "2  数据源与评价因子频率比分析", 1)
    _add_heading(doc, "2.1  评价因子体系与数据来源", 2)
    _add_body(
        doc,
        (
            f"本次评价共采用 {len(payload['data']['features'])} 项对齐至统一空间网格的环境影响因子，"
            "涵盖地形地貌、地质构造、水文气象及地表覆盖特征，具体因子清单见表 2。"
        ),
    )
    _add_table(
        doc,
        ["序号", "评价因子", "字段名称", "分辨率"],
        [
            [index, item["name"], item["id"], payload["project"]["pixel_size"]]
            for index, item in enumerate(
                payload["data"]["features"],
                start=1,
            )
        ],
        widths=[1.4, 5.4, 6.2, 2.7],
        alignments=[
            WD_ALIGN_PARAGRAPH.CENTER,
            WD_ALIGN_PARAGRAPH.LEFT,
            WD_ALIGN_PARAGRAPH.LEFT,
            WD_ALIGN_PARAGRAPH.CENTER,
        ],
    )
    _add_caption(doc, "表 2  滑坡易发性评价因子清单")

    _add_heading(doc, "2.2  样本构建与质量控制", 2)
    samples = payload["data"]["samples"]
    buf_m = float(samples.get("negative_buffer_m") or 0.0)
    oversamp = str(samples.get("oversampling_method") or "none")
    _add_table(
        doc,
        ["项目", "数量或配置"],
        [
            ["滑坡正样本", samples.get("positive") or "未提供"],
            ["背景负样本", samples.get("negative") or "未提供"],
            ["样本总数", samples.get("total") or "未提供"],
            [
                "评价区正样本比例",
                _percent(
                    float(samples["domain_prevalence"]) * 100
                    if samples.get("domain_prevalence") is not None
                    else None
                ),
            ],
            [
                "负样本缓冲约束",
                f"滑坡外 {buf_m:.0f} m 缓冲区采负样本" if buf_m > 0 else "全区非滑坡随机采负样本",
            ],
            [
                "过采样平衡策略",
                oversamp.upper() if oversamp not in {"", "none"} else "未启用（保持原始 1:1 采样）",
            ],
            [
                "缺失评价因子",
                "、".join(payload["data"]["unavailable_features"])
                or "无",
            ],
        ],
        widths=[5.2, 10.5],
        alignments=[
            WD_ALIGN_PARAGRAPH.LEFT,
            WD_ALIGN_PARAGRAPH.LEFT,
        ],
    )
    _add_caption(doc, "表 3  样本构建与数据可用性")
    warnings = payload["data"]["quality_warnings"]
    if warnings:
        _add_body(doc, "数据质量记录如下：")
        for idx, warning in enumerate(warnings, start=1):
            _add_body(doc, f"（{idx}）{warning}")

    # 2.3 Dynamic Factor Frequency Ratio (FR) table
    factor_fr = (payload.get("analytics") or {}).get("factor_fr") or {}
    fr_factors = factor_fr.get("factors") or []
    if fr_factors:
        _add_heading(doc, "2.3  评价因子分级频率比（FR）分析", 2)
        _add_body(
            doc,
            (
                "频率比（Frequency Ratio，FR）用于定量表征各评价因子不同属性分级区间与滑坡发生的空间相关性。"
                "FR > 1 表明该分级区间有利于滑坡孕育与发生，数值越大相关性越强；FR < 1 则表明该区间滑坡相对不易发生。"
                "连续因子默认采用 Fisher-Jenks 自然断点法划分为 5 级，坡向按 9 方位划分，分类因子按原始类别统计，计算公式如式(1)所示："
            ),
        )
        _add_equation(doc, "FR = (Nᵢ / N) / (Sᵢ / S)", "1")
        _add_body(
            doc,
            "式中，Nᵢ 为第 i 分级区间内滑坡像元数，N 为研究区总滑坡像元数；Sᵢ 为第 i 分级区间像元数，S 为研究区总有效像元数。",
            indent=False,
        )
        fr_rows = []
        for fac in fr_factors:
            for idx, lv in enumerate(fac.get("levels") or []):
                fr_rows.append(
                    [
                        fac["label"] if idx == 0 else "",
                        lv["level"],
                        lv["range_label"],
                        f"{lv['zone_pct']:.2f}%",
                        f"{lv['landslide_pct']:.2f}%",
                        f"{lv['fr']:.3f}",
                    ]
                )
        _add_table(
            doc,
            ["评价因子", "等级", "分级范围", "分区占比", "滑坡占比", "频率比 FR"],
            fr_rows,
            widths=[3.0, 1.3, 4.5, 2.3, 2.3, 2.3],
            alignments=[
                WD_ALIGN_PARAGRAPH.LEFT,
                WD_ALIGN_PARAGRAPH.CENTER,
                WD_ALIGN_PARAGRAPH.LEFT,
                WD_ALIGN_PARAGRAPH.RIGHT,
                WD_ALIGN_PARAGRAPH.RIGHT,
                WD_ALIGN_PARAGRAPH.RIGHT,
            ],
        )
        _add_caption(doc, "表 4  各评价因子分级频率比（FR）统计汇总")


def _add_model_section(
    doc: Document,
    payload: dict[str, Any],
) -> None:
    _add_heading(doc, "3  建模方法与验证原理", 1)
    model = payload["model"]
    cross_validation = model["cross_validation"]
    parameters = model["parameters"]
    model_id = str(model.get("id") or "random_forest")

    _add_heading(doc, "3.1  易发性预测模型原理", 2)
    if model_id == "logistic_regression":
        _add_body(
            doc,
            "逻辑回归（Logistic Regression，LR）通过 Sigmoid 连接函数建立滑坡发生对数几率与多元评价因子之间的线性映射，参数物理意义明确、稳健性强，其预测概率表达式如式(2)所示：",
        )
        _add_equation(doc, "P(y=1|x) = 1 / [1 + exp(-(β_0 + Σ β_j x_j))]", "2")
    elif model_id == "mlp":
        _add_body(
            doc,
            "多层感知机（Multilayer Perceptron，MLP）通过多层非线性隐藏神经元与反向传播优化捕获评价因子间的高阶复杂耦合关系，适合刻画地形、岩性与水文因子的非线性致灾机制，前向传播如式(2)所示：",
        )
        _add_equation(doc, "P(y=1|x) = σ(W_L · φ(... φ(W_1 x + b_1)) + b_L)", "2")
    else:
        _add_body(
            doc,
            (
                f"本次评价采用 {model['name']} 算法构建滑坡易发性分类模型。"
                "随机森林（Random Forest）通过 Bootstrap 自助重采样与节点特征随机子集构建多棵决策树，"
                "并对全部基学习器的正类预测概率取集成均值（式(2)），可有效抑制过拟合并刻画多因子非线性交互作用："
            ),
        )
        _add_equation(doc, "P_RF(y=1|x) = (1 / T) Σ_{t=1}^{T} h_t(x)", "2")

    _add_body(
        doc,
        (
            f"模型参数记录为：{json.dumps(parameters, ensure_ascii=False) if parameters else '默认参数'}。"
            "为消除样本空间自相关导致的精度虚高，模型验证采用空间分块交叉验证，并利用先验加权 Sigmoid 校准将输出映射为一致的相对发生概率。"
        ),
    )

    _add_heading(doc, "3.2  相关性检验、SHAP 可解释性与显著性验证原理", 2)
    _add_body(
        doc,
        "评价因子多重共线性采用 Pearson 相关系数 r 检验（式(3)）；模型特征贡献归因基于博弈论 Shapley 值（SHAP，式(4)），量化每个因子在样本级和全局尺度上对滑坡预测概率的正负边际贡献；多模型 ROC-AUC 差异检验采用非参数 DeLong 显著性检验（式(5)）。",
    )
    _add_equation(doc, "r = Σ(x_i - x̄)(y_i - ȳ) / √[Σ(x_i - x̄)² · Σ(y_i - ȳ)²]", "3")
    _add_equation(doc, "φ_j(x) = Σ_{S⊆F\\{j}} [|S|!(|F|-|S|-1)! / |F|!] · [f(S∪{j}) - f(S)]", "4")
    _add_equation(doc, "Z = (AUC_A - AUC_B) / √[Var(AUC_A) + Var(AUC_B) - 2·Cov(AUC_A, AUC_B)]", "5")

    _add_table(
        doc,
        ["配置项", "取值"],
        [
            ["主评价模型", model["name"]],
            ["随机种子", model["seed"] or "未提供"],
            ["空间交叉验证折数", cross_validation["folds"] or "未提供"],
            [
                "空间分块尺寸",
                (
                    f"{cross_validation['block_rows']} × {cross_validation['block_cols']}"
                    if cross_validation["block_rows"]
                    else "未提供"
                ),
            ],
            ["概率校准方法", cross_validation["calibration_method"] or "未提供"],
            ["易发性分级方法", payload["susceptibility"]["classification_method"] or "未提供"],
        ],
        widths=[5.0, 10.7],
        alignments=[WD_ALIGN_PARAGRAPH.LEFT, WD_ALIGN_PARAGRAPH.LEFT],
    )
    _add_caption(doc, "表 5  模型训练与空间验证配置")


def _add_susceptibility_section(
    doc: Document,
    payload: dict[str, Any],
) -> None:
    _add_heading(doc, "4  评价结果与分析", 1)
    narrative = payload.get("narrative") or {}
    analytics = payload.get("analytics") or {}
    multi = payload.get("multi_model") or {}
    fig_num = 1

    # 4.1 Correlation & SHAP
    _add_heading(doc, "4.1  评价因子相关性检验与 SHAP 可解释性", 2)
    _add_heading(doc, "4.1.1  评价因子 Pearson 相关性检验", 3)
    _add_body(
        doc,
        str(narrative.get("correlation_analysis") or "采用 Pearson 相关系数检验各评价因子之间的线性相关性。"),
    )
    pearson_fig = (analytics.get("pearson") or {}).get("figure_path")
    if pearson_fig and Path(pearson_fig).is_file():
        _add_figure(doc, pearson_fig, "评价因子 Pearson 相关性检验热力图", fig_num)
        fig_num += 1

    _add_heading(doc, "4.1.2  评价因子重要性与 SHAP 归因分析", 3)
    _add_body(
        doc,
        str(narrative.get("shap_analysis") or "基于 SHAP 归因方法评估各因子对滑坡预测的全局贡献与边际方向。"),
    )
    shap_fig = (analytics.get("shap") or {}).get("figure_path")
    if shap_fig and Path(shap_fig).is_file():
        _add_figure(doc, shap_fig, "评价因子 SHAP 全局重要度排序与样本级蜂群归因图", fig_num)
        fig_num += 1

    # 4.2 Model accuracy validation
    _add_heading(doc, "4.2  模型精度验证与概率校准", 2)
    _add_body(
        doc,
        str(narrative.get("validation_analysis") or "采用空间分块交叉验证与概率校准指标综合检验模型外推性能。"),
    )
    metrics = payload["model"]["metrics"]
    m_rows = []
    for label, key, digits in (
        ("ROC-AUC", "roc_auc", 4),
        ("平均精度 AP (PR-AUC)", "average_precision", 4),
        ("校准 Brier Score", "calibrated_brier", 4),
        ("校准 LogLoss", "calibrated_log_loss", 4),
        ("校准 ECE", "calibrated_ece", 4),
    ):
        value = metrics.get(key) or {}
        m_rows.append(
            [
                label,
                _number(value.get("mean"), digits),
                _number(value.get("std"), digits),
                _number(value.get("min"), digits),
                _number(value.get("max"), digits),
            ]
        )
    _add_table(
        doc,
        ["评价指标", "均值", "标准差", "最小值", "最大值"],
        m_rows,
        widths=[4.8, 2.8, 2.8, 2.7, 2.7],
        alignments=[
            WD_ALIGN_PARAGRAPH.LEFT,
            WD_ALIGN_PARAGRAPH.CENTER,
            WD_ALIGN_PARAGRAPH.CENTER,
            WD_ALIGN_PARAGRAPH.CENTER,
            WD_ALIGN_PARAGRAPH.CENTER,
        ],
    )
    _add_caption(doc, "表 6  空间交叉验证与概率校准指标统计")

    for fig_item in payload.get("figures") or []:
        fp = Path(fig_item["path"])
        if fp.name in {"01_validation_calibration.png", "04_roc_pr_curves.png"} and fp.is_file():
            _add_figure(doc, fp, fig_item["title"], fig_num)
            fig_num += 1

    # Optional multi-model ROC comparison & DeLong significance test
    if multi.get("models") and len(multi["models"]) >= 2:
        _add_heading(doc, "4.2.1  多模型对比与 DeLong 显著性检验", 3)
        mm_rows = [
            [
                m["model_name"],
                f"{m['auc_mean']:.4f} ± {m['auc_std']:.4f}",
                f"{m['oof_roc_auc']:.4f}",
                f"{m['oof_pr_auc']:.4f}",
                f"{m['oof_f1']:.4f}",
            ]
            for m in multi["models"]
        ]
        _add_table(
            doc,
            ["候选模型", "空间折均值 AUC±SD", "OOF ROC-AUC", "OOF PR-AUC", "OOF F1"],
            mm_rows,
            widths=[3.6, 3.8, 2.8, 2.8, 2.7],
            alignments=[
                WD_ALIGN_PARAGRAPH.LEFT,
                WD_ALIGN_PARAGRAPH.CENTER,
                WD_ALIGN_PARAGRAPH.CENTER,
                WD_ALIGN_PARAGRAPH.CENTER,
                WD_ALIGN_PARAGRAPH.CENTER,
            ],
        )
        _add_caption(doc, "表 7  多模型空间交叉验证精度对比")
        if multi.get("roc_figure_path") and Path(multi["roc_figure_path"]).is_file():
            _add_figure(doc, multi["roc_figure_path"], "多模型空间交叉验证 ROC 曲线对比", fig_num)
            fig_num += 1
        delong = multi.get("delong_tests") or []
        if delong:
            dl_rows = [
                [
                    f"{d['label_a']} vs {d['label_b']}",
                    f"{d['auc_diff']:+.4f}",
                    f"{d['z_stat']:.3f}",
                    f"{d['p_value']:.4f}",
                    "显著 (p<0.01)" if d["significant_001"] else ("显著 (p<0.05)" if d["significant_005"] else "不显著"),
                ]
                for d in delong
            ]
            _add_table(
                doc,
                ["模型对比组合", "AUC 差值", "DeLong Z 值", "p 值", "显著性结论"],
                dl_rows,
                widths=[4.6, 2.5, 2.7, 2.5, 3.4],
                alignments=[
                    WD_ALIGN_PARAGRAPH.LEFT,
                    WD_ALIGN_PARAGRAPH.CENTER,
                    WD_ALIGN_PARAGRAPH.CENTER,
                    WD_ALIGN_PARAGRAPH.CENTER,
                    WD_ALIGN_PARAGRAPH.CENTER,
                ],
            )
            _add_caption(doc, "表 8  多模型 ROC-AUC 差异 DeLong 显著性检验")

    # 4.3 Susceptibility raster FR & Thematic Map
    _add_heading(doc, "4.3  易发性分区统计与专题制图", 2)
    _add_body(
        doc,
        str(narrative.get("susceptibility_analysis") or "结合校准概率将研究区划分为五级易发区，并统计各分区滑坡密度与频率比。"),
    )

    rfr = analytics.get("susceptibility_raster_fr") or {}
    rfr_rows = rfr.get("rows") or []
    if rfr_rows:
        t_rows = [
            [
                r["model_name"] if idx == 0 else "",
                r["class_label"],
                r["landslide_pixels"],
                f"{r['landslide_pct']:.2f}",
                r["zone_pixels"],
                f"{r['zone_pct']:.2f}",
                f"{r['fr']:.3f}",
            ]
            for idx, r in enumerate(rfr_rows)
        ]
        _add_table(
            doc,
            ["模型", "易发性等级", "滑坡栅格数", "滑坡占比(%)", "分区栅格数", "分区占比(%)", "频率比 FR"],
            t_rows,
            widths=[2.4, 2.4, 2.2, 2.2, 2.2, 2.2, 2.1],
            alignments=[
                WD_ALIGN_PARAGRAPH.CENTER,
                WD_ALIGN_PARAGRAPH.CENTER,
                WD_ALIGN_PARAGRAPH.RIGHT,
                WD_ALIGN_PARAGRAPH.RIGHT,
                WD_ALIGN_PARAGRAPH.RIGHT,
                WD_ALIGN_PARAGRAPH.RIGHT,
                WD_ALIGN_PARAGRAPH.RIGHT,
            ],
        )
        _add_caption(doc, "表 9  五级易发性分区栅格与频率比（FR）统计")

    class_rows = []
    for row in payload["susceptibility"]["classes"]:
        class_rows.append(
            [
                row.get("等级编号"),
                row.get("易发性等级"),
                row.get("像元数"),
                _number(row.get("面积_km2"), 4),
                row.get("面积占比_显示") or _percent(row.get("面积占比_pct")),
                _number(row.get("最低概率"), 5),
                _number(row.get("最高概率"), 5),
            ]
        )
    _add_table(
        doc,
        ["编号", "易发性等级", "像元数", "面积/km²", "占比", "最低概率", "最高概率"],
        class_rows,
        widths=[1.2, 3.2, 2.2, 2.4, 1.9, 2.4, 2.4],
        alignments=[
            WD_ALIGN_PARAGRAPH.CENTER,
            WD_ALIGN_PARAGRAPH.LEFT,
            WD_ALIGN_PARAGRAPH.CENTER,
            WD_ALIGN_PARAGRAPH.RIGHT,
            WD_ALIGN_PARAGRAPH.RIGHT,
            WD_ALIGN_PARAGRAPH.RIGHT,
            WD_ALIGN_PARAGRAPH.RIGHT,
        ],
    )
    _add_caption(doc, "表 10  五级易发性面积与概率阈值区间")

    if payload.get("map_image") and Path(payload["map_image"]).is_file():
        _add_figure(doc, payload["map_image"], "研究区滑坡易发性分区专题图", fig_num)
        fig_num += 1
    for fig_item in payload.get("figures") or []:
        fp = Path(fig_item["path"])
        if fp.name == "02_class_fractions.png" and fp.is_file():
            _add_figure(doc, fp, fig_item["title"], fig_num)
            fig_num += 1


def _add_risk_standard_section(
    doc: Document,
    payload: dict[str, Any],
) -> None:
    _add_heading(doc, "5  地质灾害风险评价与管控（工程扩展章）", 1)
    risk_real = payload.get("risk_real") or {}
    if risk_real.get("evaluated"):
        _add_heading(doc, "5.1  区域综合风险评价实测结果（Risk = H × V）", 2)
        scenario_lbl = risk_real.get("scenario_label") or risk_real.get("scenario") or "典型降雨设防工况"
        formula = risk_real.get("formula") or "Risk = Hazard × Vulnerability"
        h_vh_pct = risk_real.get("high_and_very_high_risk_pct")
        _add_body(
            doc,
            (
                f"基于已接入的危险性与承灾体易损性空间数据，在「{scenario_lbl}」下按公式 {formula} 完成了区域综合风险评价。"
                f"研究区平均危险性指数 {risk_real.get('mean_hazard', '—')}、平均易损性指数 {risk_real.get('mean_vulnerability', '—')}、"
                f"平均综合风险指数 {risk_real.get('mean_risk_index', '—')}，其中高与极高风险区合计占比 {h_vh_pct}%。"
            ),
        )
        c_stats = risk_real.get("class_stats") or []
        if c_stats:
            _add_table(
                doc,
                ["风险等级", "像元数", "面积 (km²)", "面积占比 (%)"],
                [
                    [c.get("label"), c.get("pixels"), f"{float(c.get('area_km2', 0)):.2f}", f"{float(c.get('ratio_pct', 0)):.2f}%"]
                    for c in c_stats
                ],
                widths=[3.8, 3.6, 4.2, 4.1],
                alignments=[
                    WD_ALIGN_PARAGRAPH.CENTER,
                    WD_ALIGN_PARAGRAPH.RIGHT,
                    WD_ALIGN_PARAGRAPH.RIGHT,
                    WD_ALIGN_PARAGRAPH.RIGHT,
                ],
            )
            _add_caption(doc, f"表 11  {scenario_lbl}综合风险分区统计")

        t_stats = risk_real.get("township_risk_stats") or []
        if t_stats:
            _add_table(
                doc,
                ["行政单元", "面积 (km²)", "平均风险指数", "高+极高风险占比", "高风险受威胁人口"],
                [
                    [
                        t.get("name"),
                        f"{float(t.get('area_km2', 0)):.2f}",
                        f"{float(t.get('mean_risk_index', 0)):.3f}",
                        f"{float(t.get('high_and_very_high_pct', 0)):.2f}%",
                        t.get("estimated_high_risk_population", "—"),
                    ]
                    for t in t_stats[:12]
                ],
                widths=[4.6, 2.5, 2.8, 3.0, 2.8],
                alignments=[
                    WD_ALIGN_PARAGRAPH.LEFT,
                    WD_ALIGN_PARAGRAPH.RIGHT,
                    WD_ALIGN_PARAGRAPH.RIGHT,
                    WD_ALIGN_PARAGRAPH.RIGHT,
                    WD_ALIGN_PARAGRAPH.RIGHT,
                ],
            )
            _add_caption(doc, "表 12  分乡镇综合风险与受威胁人口统计")

    if risk_real.get("evaluated"):
        _add_heading(doc, "5.2  危险性与易损性叠加矩阵", 2)
        _add_body(
            doc,
            "依据《地质灾害风险调查评价技术要求》，将危险性与综合易损性在统一空间网格上叠加形成极高、高、中、低分级风险区划，叠加判别矩阵如下：",
        )
        _add_risk_matrix(doc, payload["risk"]["matrix"])
        _add_caption(doc, "表 13  危险性与易损性四级风险叠加矩阵")

        _add_heading(doc, "5.3  分级风险管控建议", 2)
        _add_table(
            doc,
            ["风险管控对象", "建议管控措施"],
            [
                ["极高与高风险区", "优先开展工程治理、避险搬迁复核与加密专业监测（InSAR+GNSS+雨量计），强降雨预警时落实转移避险。"],
                ["中风险区与重点乡镇", "加强汛前汛中群测群防巡查，规范切坡建房与工程开挖审批，动态更新隐患台账。"],
                ["低与极低风险区", "结合国土空间规划落实一般性地质灾害防治要求，重大工程建设前按规开展地质灾害危险性评估。"],
            ],
            widths=[4.4, 11.3],
            alignments=[WD_ALIGN_PARAGRAPH.LEFT, WD_ALIGN_PARAGRAPH.LEFT],
        )
        _add_caption(doc, "表 14  区域分级风险管控建议")
        return

    _add_heading(doc, "5.1  基本规定", 2)
    _add_body(
        doc,
        (
            "地质灾害风险评价应在地质灾害易发性、危险性和易损性评价的"
            "基础上，采用定性与定量相结合的方法开展，并将风险划分为极高、"
            "高、中、低四个等级。评价应结合孕灾主控地质条件组合、成灾规律"
            "和成灾模式建立风险评价指标体系。"
        ),
    )
    _add_body(
        doc,
        (
            "承灾体易损性宜采用半定量方法确定，单体地质灾害勘查点可采用"
            "定量方法。人员易损性应取易损性区间值的高值。评价应按滑坡、"
            "崩塌、泥石流、地面塌陷、地裂缝和地面沉降分类型开展，并根据"
            "评价区实际情况叠加确定综合风险等级。"
        ),
    )
    _add_body(
        doc,
        (
            "风险区划结果应进行实地核查，复核区划边界、风险等级和异常区，"
            "必要时补充调查，并对评价结果进行局限性评述。"
        ),
    )

    _add_heading(doc, "5.2  一般调查区地质灾害风险评价", 2)
    _add_heading(doc, "5.2.1  易发性评价", 3)
    _add_body(
        doc,
        (
            "本报告第4章已利用统计分类模型在栅格单元上完成滑坡易发性"
            "评价，并给出空间交叉验证、概率校准和五级面积统计结果。"
        ),
    )
    _add_heading(doc, "5.2.2  危险性评价", 3)
    _add_body(
        doc,
        (
            "危险性评价应在易发性基础上，利用不少于连续10年的降雨资料"
            "或地震资料，分析不同工况下地质灾害发生的频率、规模、强度、"
            "诱发因素概率和影响范围。本次成果尚缺少连续降雨序列和地震工况数据，危险性评价未开展。"
        ),
    )
    _add_heading(doc, "5.2.3  承灾体易损性评价", 3)
    _add_body(
        doc,
        (
            "应在承灾体调查基础上，分别评价人员、房屋、道路和基础设施等"
            "承灾体易损性，再叠加形成综合易损性。本次成果尚缺少受威胁人员和承灾体资产数据，易损性评价未开展。"
        ),
    )
    _add_heading(doc, "5.2.4  风险叠加与风险区划", 3)
    _add_body(
        doc,
        (
            "危险性评价结果与综合易损性评价结果应采用统一空间网格叠加，"
            "依据下表确定风险等级，形成极高、高、中、低四级风险区划。"
            "由于危险性和易损性结果均未形成，当前未生成风险区划。"
        ),
    )
    _add_risk_matrix(doc, payload["risk"]["matrix"])
    _add_caption(doc, "表 6  危险性与易损性四级风险叠加矩阵")

    _add_heading(doc, "5.3  地质灾害风险管控", 2)
    _add_table(
        doc,
        ["风险管控对象", "建议工作内容"],
        [
            ["高和极高易发性区", "开展现场核查，识别受威胁对象，补充危险性和易损性调查。"],
            ["规模较大的工程活动", "在风险评价完成前开展专题地质灾害调查与专项评估。"],
            ["异常高值区", "复核输入数据、模型响应和空间边界，必要时补充调查。"],
        ],
        widths=[5.2, 10.5],
        alignments=[WD_ALIGN_PARAGRAPH.LEFT, WD_ALIGN_PARAGRAPH.LEFT],
    )
    _add_caption(doc, "表 7  当前成果适用的初步管控建议")


def _add_risk_matrix(doc: Document, matrix: list[list[str]]) -> None:
    table = doc.add_table(rows=5, cols=5)
    table.alignment = WD_TABLE_ALIGNMENT.CENTER
    table.autofit = False
    headers = ["易损性＼危险性", "极高", "高", "中", "低"]
    for index, value in enumerate(headers):
        cell = table.rows[0].cells[index]
        _set_cell_shading(cell, "1F4E78")
        _write_cell(
            cell,
            value,
            bold=True,
            color="FFFFFF",
            align=WD_ALIGN_PARAGRAPH.CENTER,
        )
        cell.width = Cm(3.2)
    colors = {
        "极高": ("C00000", "FFFFFF"),
        "高": ("F4CCCC", "000000"),
        "中": ("FFFF00", "000000"),
        "低": ("00B050", "FFFFFF"),
    }
    for row_index, risk_row in enumerate(matrix, start=1):
        vulnerability = ["极高", "高", "中", "低"][row_index - 1]
        label_cell = table.rows[row_index].cells[0]
        _write_cell(
            label_cell,
            vulnerability,
            bold=True,
            align=WD_ALIGN_PARAGRAPH.CENTER,
        )
        _set_cell_shading(label_cell, "E7E6E6")
        label_cell.width = Cm(3.2)
        for column_index, level in enumerate(risk_row, start=1):
            cell = table.rows[row_index].cells[column_index]
            fill, text_color = colors[level]
            _set_cell_shading(cell, fill)
            _write_cell(
                cell,
                level,
                bold=True,
                color=text_color,
                align=WD_ALIGN_PARAGRAPH.CENTER,
            )
            cell.width = Cm(3.2)


def _add_figures_section(
    doc: Document,
    payload: dict[str, Any],
) -> None:
    _add_heading(doc, "6  评价结果与图件", 1)
    figure_number = 1
    if payload.get("map_image"):
        _add_figure(
            doc,
            payload["map_image"],
            "滑坡易发性专题图",
            figure_number,
        )
        figure_number += 1
    for figure in payload["figures"]:
        _add_figure(
            doc,
            figure["path"],
            figure["title"],
            figure_number,
        )
        figure_number += 1
    if figure_number == 1:
        _add_body(
            doc,
            "当前成果目录未找到可插入的专题图或评价图表，请检查制图阶段输出。",
        )


def _add_conclusion_section(
    doc: Document,
    payload: dict[str, Any],
) -> None:
    _add_heading(doc, "6  结论、局限性与防灾建议", 1)
    narrative = payload.get("narrative") or {}
    conclusions = narrative.get("conclusions") or []
    if conclusions:
        for item in conclusions:
            _add_body(doc, str(item).replace("**", ""))
    else:
        metrics = payload["model"]["metrics"]
        roc = metrics.get("roc_auc") or {}
        _add_body(
            doc,
            f"已完成一般调查区滑坡易发性评价，空间交叉验证平均 ROC-AUC 为 {_number(roc.get('mean'))}。",
        )

    if payload.get("report_mode") != "dual_risk":
        _add_body(
            doc,
            "局限性说明：当前阶段尚未接入连续多年降雨重现期与承灾体调查数据，结果反映观测条件下的相对易发性，后续补充承灾体图层后可在本双模式模板中自动扩展完成 Risk=H×V 综合风险评价。",
        )

    _add_heading(doc, "参考文献", 1)
    refs = [
        "[1] Breiman L. Random forests[J]. Machine Learning, 2001, 45(1): 5-32.",
        "[2] Lundberg S M, Lee S I. A unified approach to interpreting model predictions[C]//Advances in Neural Information Processing Systems (NeurIPS), 2017, 30: 4765-4774.",
        "[3] DeLong E R, DeLong D M, Clarke-Pearson D L. Comparing the areas under two or more correlated receiver operating characteristic curves: a nonparametric approach[J]. Biometrics, 1988, 44(3): 837-845.",
        "[4] Sun X, Xu W. Fast implementation of DeLong's algorithm for comparing the areas under correlated receiver operating characteristic curves[J]. IEEE Signal Processing Letters, 2014, 21(11): 1389-1393.",
        "[5] 中华人民共和国自然资源部. 地质灾害风险调查评价技术要求（1:50000）: DD 2019-08[S]. 北京: 中国标准出版社, 2019.",
    ]
    for ref in refs:
        p = doc.add_paragraph()
        p.paragraph_format.first_line_indent = Cm(0)
        p.paragraph_format.left_indent = Cm(0.74)
        p.paragraph_format.first_line_indent = Cm(-0.74)
        p.paragraph_format.space_before = Pt(2)
        p.paragraph_format.space_after = Pt(2)
        r = p.add_run(ref)
        _set_run_font(r, chinese="宋体", latin="Times New Roman", size=9.5)


def _add_appendix_section(
    doc: Document,
    payload: dict[str, Any],
) -> None:
    doc.add_page_break()
    _add_heading(doc, "附录 A  成果文件与运行信息", 1)
    output_rows = []
    for name, value in payload["outputs"].items():
        values = value if isinstance(value, list) else [value]
        output_rows.append(
            [
                name,
                "\n".join(str(item) for item in values if item)
                or "未提供",
            ]
        )
    _add_table(
        doc,
        ["成果项", "路径"],
        output_rows,
        widths=[4.5, 11.2],
        alignments=[
            WD_ALIGN_PARAGRAPH.LEFT,
            WD_ALIGN_PARAGRAPH.LEFT,
        ],
    )
    _add_caption(doc, "表 A.1  成果文件清单")

    _add_heading(doc, "附录 B  数据来源与质量记录", 1)
    _add_table(
        doc,
        ["项目", "内容"],
        [
            [
                "滑坡编目",
                payload["data"]["landslide_inventory"] or "未提供",
            ],
            [
                "数据目录",
                payload["project"]["data_dir"] or "未提供",
            ],
            [
                "参考坐标系",
                payload["project"]["crs"] or "未提供",
            ],
            [
                "缺失因子",
                "、".join(payload["data"]["unavailable_features"])
                or "无",
            ],
            [
                "质量警告",
                "\n".join(payload["data"]["quality_warnings"])
                or "无",
            ],
        ],
        widths=[4.2, 11.5],
        alignments=[
            WD_ALIGN_PARAGRAPH.LEFT,
            WD_ALIGN_PARAGRAPH.LEFT,
        ],
    )
    _add_caption(doc, "表 B.1  数据来源与质量记录")

    doc.add_page_break()
    _add_heading(doc, "附录 C  评价状态与后续工作", 1)
    _add_table(
        doc,
        ["评价事项", "状态", "说明"],
        [
            [
                "易发性评价",
                "已完成",
                "已形成五级易发性分类和连续概率栅格。",
            ],
            [
                "危险性评价",
                "未开展",
                payload["hazard"]["reason"],
            ],
            [
                "易损性评价",
                "未开展",
                payload["vulnerability"]["reason"],
            ],
            [
                "风险评价",
                "未开展",
                payload["risk"]["reason"],
            ],
        ],
        widths=[3.0, 2.3, 10.4],
        alignments=[
            WD_ALIGN_PARAGRAPH.LEFT,
            WD_ALIGN_PARAGRAPH.CENTER,
            WD_ALIGN_PARAGRAPH.LEFT,
        ],
    )
    _add_caption(doc, "表 C.1  评价完成情况")
    _add_body(
        doc,
        (
            "后续应按评价类型补充降雨重现期或地震工况、承灾体调查、"
            "斜坡单元或单体勘查资料。危险性和易损性成果形成后，应使用"
            "统一空间网格重新生成风险区划，并完成实地核查和技术审查。"
        ),
    )


def generate_docx_report(
    output_root: str | Path,
) -> dict[str, Any]:
    """Generate a deterministic DOCX report from an evaluation run."""
    output_root = Path(output_root).resolve()
    payload = build_report_payload(output_root)
    reports_dir = output_root / "reports"
    reports_dir.mkdir(parents=True, exist_ok=True)
    payload_path = reports_dir / REPORT_PAYLOAD_FILENAME
    payload_path.write_text(
        json.dumps(payload, ensure_ascii=False, indent=2),
        encoding="utf-8",
    )

    doc = _open_report_template()
    from .report_template_renderer import render_academic_report

    render_academic_report(doc, payload)

    output_path = reports_dir / REPORT_FILENAME
    doc.save(output_path)
    return {
        "status": "success",
        "report_path": str(output_path),
        "payload_path": str(payload_path),
        "output_root": str(output_root),
        "report_title": payload["report_title"],
        "template_path": (
            str(REPORT_TEMPLATE_PATH)
            if REPORT_TEMPLATE_PATH.is_file()
            else None
        ),
        "hazard_status": payload["status"]["hazard"],
        "vulnerability_status": payload["status"]["vulnerability"],
        "risk_status": payload["status"]["risk"],
    }


def main(argv: list[str] | None = None) -> int:
    arguments = list(sys.argv[1:] if argv is None else argv)
    if len(arguments) != 1:
        print(
            "用法：python -m landslide_ai_agent.report_document "
            "<成果目录>"
        )
        return 2
    result = generate_docx_report(Path(arguments[0]))
    print(json.dumps(result, ensure_ascii=False, indent=2))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
