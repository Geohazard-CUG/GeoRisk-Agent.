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
}
MODEL_NAMES = {
    "random_forest": "随机森林",
    "logistic_regression": "逻辑回归",
    "xgboost": "XGBoost",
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

    return {
        "schema_version": "1.0",
        "generated_at": datetime.now().astimezone().isoformat(
            timespec="seconds"
        ),
        "report_title": REPORT_TITLE,
        "evaluation_type": "一般调查区统计模型易发性评价",
        "compiler": REPORT_COMPILER,
        "achievement_content": ACHIEVEMENT_CONTENT,
        "run_id": output_root.name,
        "output_root": _display_path(output_root, project_root),
        "status": {
            "workflow": workflow.get("status"),
            "susceptibility": prediction.get("status"),
            "hazard": "not_evaluated",
            "vulnerability": "not_evaluated",
            "risk": "not_evaluated",
        },
        "project": {
            "name": "滑坡地质灾害易发性评价",
            "data_dir": _display_path(
                config.get("data_dir"),
                project_root,
            ),
            "crs": _short_crs(grid.get("crs")),
            "crs_full": grid.get("crs"),
            "pixel_size": (
                f"{abs(float(grid['transform'][0])):.0f} m"
                if grid.get("transform")
                else "30 m"
            ),
            "width": grid.get("width"),
            "height": grid.get("height"),
            "valid_pixels": prediction.get("valid_pixels"),
            "area_km2": sum(
                float(row.get("面积_km2") or 0)
                for row in class_rows
            ),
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
                    "name": feature_labels.get(
                        feature,
                        FEATURE_NAMES.get(feature, feature),
                    ),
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
            },
            "quality_warnings": warnings,
            "unavailable_features": unavailable,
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
        "hazard": {
            "status": "not_evaluated",
            "reason": (
                "当前成果未包含连续10年以上降雨重现期资料"
                "或地震工况资料，尚未开展危险性评价。"
            ),
        },
        "vulnerability": {
            "status": "not_evaluated",
            "reason": (
                "当前成果未包含受威胁人员、房屋、道路和基础设施"
                "等承灾体调查数据，尚未开展易损性评价。"
            ),
        },
        "risk": {
            "status": "not_evaluated",
            "reason": (
                "危险性结果和承灾体易损性结果均未形成，"
                "未生成四等级地质灾害风险区划。"
            ),
            "matrix": [
                ["极高", "极高", "高", "中"],
                ["极高", "高", "中", "中"],
                ["高", "高", "中", "低"],
                ["高", "中", "低", "低"],
            ],
        },
        "figures": figures,
        "map_image": str(map_image) if map_image else None,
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


def _add_caption(doc: Document, text: str) -> None:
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
    metrics = payload["model"]["metrics"]
    roc = metrics.get("roc_auc") or {}
    ap = metrics.get("average_precision") or {}
    high_area = sum(
        float(row.get("面积_km2") or 0)
        for row in payload["susceptibility"]["classes"]
        if int(row.get("等级编号") or 0) >= 4
    )
    _add_body(
        doc,
        (
            f"本报告利用{payload['model']['name']}模型开展滑坡地质灾害"
            f"易发性评价。评价区共使用{len(payload['data']['features'])}个"
            f"评价因子，样本总数为{payload['data']['samples']['total'] or '未提供'}，"
            f"采用{payload['model']['cross_validation']['folds'] or '未提供'}折"
            "空间分块交叉验证并进行发生概率校准。"
        ),
    )
    _add_body(
        doc,
        (
            f"模型空间交叉验证的平均ROC-AUC为{_number(roc.get('mean'))}，"
            f"平均AP为{_number(ap.get('mean'))}。高和极高易发性区面积合计"
            f"约{high_area:.2f} km²，占已评价区域"
            f"{_percent(high_area / payload['project']['area_km2'] * 100 if payload['project']['area_km2'] else None)}。"
        ),
    )
    _add_body(
        doc,
        (
            "现阶段成果为观测期发生概率的相对易发性评价，不等同于多年"
            "年均发生频率。由于缺少连续10年以上降雨或地震工况资料以及"
            "承灾体调查数据，本报告尚未完成危险性、易损性和四等级风险区划。"
        ),
    )

    doc.add_page_break()
    _add_heading(doc, "目录", 1)
    _add_toc_field(doc)
    doc.add_page_break()


def _add_project_section(
    doc: Document,
    payload: dict[str, Any],
) -> None:
    _add_heading(doc, "1  项目概况与报告范围", 1)
    _add_body(
        doc,
        (
            "本报告面向一般调查区滑坡地质灾害易发性评价，评价单元为规则"
            "栅格单元。报告汇总模型训练、空间验证、概率校准、五级分类、"
            "评价图表和专题制图成果，并给出后续危险性、易损性和风险评价"
            "所需资料条件。"
        ),
    )
    _add_table(
        doc,
        ["项目", "内容"],
        [
            ["评价区面积", f"{payload['project']['area_km2']:.2f} km²"],
            ["有效像元数", payload["project"]["valid_pixels"] or "未提供"],
            [
                "栅格尺寸",
                (
                    f"{payload['project']['width']} × "
                    f"{payload['project']['height']}"
                    if payload["project"]["width"]
                    else "未提供"
                ),
            ],
            ["坐标系", payload["project"]["crs"] or "未提供"],
            ["评价单元", payload["project"]["pixel_size"]],
            ["数据目录", payload["project"]["data_dir"] or "未提供"],
            ["成果运行编号", payload["run_id"]],
            ["成果目录", payload["output_root"]],
        ],
        widths=[4.2, 11.6],
        alignments=[
            WD_ALIGN_PARAGRAPH.CENTER,
            WD_ALIGN_PARAGRAPH.LEFT,
        ],
    )


def _add_data_section(
    doc: Document,
    payload: dict[str, Any],
) -> None:
    _add_heading(doc, "2  评价数据与质量控制", 1)
    _add_heading(doc, "2.1  数据组成", 2)
    _add_body(
        doc,
        (
            "评价数据由滑坡编目、地形地貌、地质构造、水系、降雨、植被、"
            "土地利用及基础区位因子组成。模型训练使用滑坡位置正样本和"
            "空间背景负样本，并以同一栅格网格完成对齐。"
        ),
    )
    _add_table(
        doc,
        ["序号", "评价因子", "字段名称"],
        [
            [index, item["name"], item["id"]]
            for index, item in enumerate(
                payload["data"]["features"],
                start=1,
            )
        ],
        widths=[1.5, 6.5, 7.7],
        alignments=[
            WD_ALIGN_PARAGRAPH.CENTER,
            WD_ALIGN_PARAGRAPH.LEFT,
            WD_ALIGN_PARAGRAPH.LEFT,
        ],
    )
    _add_caption(doc, "表 1  滑坡易发性评价因子")

    _add_heading(doc, "2.2  样本与质量控制", 2)
    samples = payload["data"]["samples"]
    _add_table(
        doc,
        ["项目", "数量或比例"],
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
    _add_caption(doc, "表 2  样本与数据可用性")
    warnings = payload["data"]["quality_warnings"]
    if warnings:
        _add_body(doc, "数据质量记录如下：")
        for warning in warnings:
            _add_body(doc, f"（{warnings.index(warning) + 1}）{warning}")
    else:
        _add_body(
            doc,
            "现有成果未记录缺失因子、栅格不一致或中位数兜底警告。",
        )


def _add_model_section(
    doc: Document,
    payload: dict[str, Any],
) -> None:
    _add_heading(doc, "3  模型与空间验证", 1)
    model = payload["model"]
    cross_validation = model["cross_validation"]
    parameters = model["parameters"]
    _add_body(
        doc,
        (
            f"本次评价采用{model['name']}分类模型。模型参数记录为："
            f"{json.dumps(parameters, ensure_ascii=False) if parameters else '未提供'}。"
            "空间交叉验证采用分块方式，避免随机拆分造成空间自相关高估。"
        ),
    )
    _add_table(
        doc,
        ["配置项", "取值"],
        [
            ["模型", model["name"]],
            ["随机种子", model["seed"] or "未提供"],
            ["交叉验证折数", cross_validation["folds"] or "未提供"],
            [
                "空间块大小",
                (
                    f"{cross_validation['block_rows']} × "
                    f"{cross_validation['block_cols']}"
                    if cross_validation["block_rows"]
                    else "未提供"
                ),
            ],
            [
                "概率校准方法",
                cross_validation["calibration_method"] or "未提供",
            ],
            [
                "分类方法",
                payload["susceptibility"]["classification_method"]
                or "未提供",
            ],
        ],
        widths=[5.0, 10.7],
        alignments=[
            WD_ALIGN_PARAGRAPH.LEFT,
            WD_ALIGN_PARAGRAPH.LEFT,
        ],
    )
    _add_caption(doc, "表 3  模型与验证配置")

    metrics = model["metrics"]
    rows = []
    for label, key, digits in (
        ("ROC-AUC", "roc_auc", 4),
        ("平均精度 AP", "average_precision", 4),
        ("校准 Brier Score", "calibrated_brier", 4),
        ("校准 LogLoss", "calibrated_log_loss", 4),
        ("校准 ECE", "calibrated_ece", 4),
    ):
        value = metrics.get(key) or {}
        rows.append(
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
        ["指标", "均值", "标准差", "最小值", "最大值"],
        rows,
        widths=[4.8, 2.8, 2.8, 2.7, 2.7],
        alignments=[
            WD_ALIGN_PARAGRAPH.LEFT,
            WD_ALIGN_PARAGRAPH.CENTER,
            WD_ALIGN_PARAGRAPH.CENTER,
            WD_ALIGN_PARAGRAPH.CENTER,
            WD_ALIGN_PARAGRAPH.CENTER,
        ],
    )
    _add_caption(doc, "表 4  空间交叉验证与概率校准指标")
    _add_body(
        doc,
        (
            "ROC-AUC和AP用于评价模型区分能力，Brier Score、LogLoss和ECE"
            "用于评价概率误差和校准程度。上述指标反映当前样本和验证方案"
            "下的模型表现，不作为未来灾害发生频率的直接估计。"
        ),
    )


def _add_susceptibility_section(
    doc: Document,
    payload: dict[str, Any],
) -> None:
    _add_heading(doc, "4  地质灾害易发性评价", 1)
    _add_heading(doc, "4.1  评价方法", 2)
    _add_body(
        doc,
        (
            "以规则栅格为评价单元，利用滑坡编目样本和背景样本建立分类"
            "模型，输出连续发生概率，再按既定分位数比例划分五级易发性。"
            "该结果表达观测条件下不同空间位置发生滑坡的相对可能性。"
        ),
    )
    fractions = payload["susceptibility"]["class_fractions"] or {}
    if fractions:
        _add_body(
            doc,
            (
                "五级面积比例设置为：极低 "
                f"{_percent(float(fractions.get('very_low', 0)) * 100)}，低 "
                f"{_percent(float(fractions.get('low', 0)) * 100)}，中 "
                f"{_percent(float(fractions.get('moderate', 0)) * 100)}，高 "
                f"{_percent(float(fractions.get('high', 0)) * 100)}，极高 "
                f"{_percent(float(fractions.get('very_high', 0)) * 100)}。"
            ),
        )
    class_rows = []
    for row in payload["susceptibility"]["classes"]:
        class_rows.append(
            [
                row.get("等级编号"),
                row.get("易发性等级"),
                row.get("像元数"),
                _number(row.get("面积_km2"), 4),
                row.get("面积占比_显示")
                or _percent(row.get("面积占比_pct")),
                _number(row.get("最低概率"), 6),
                _number(row.get("最高概率"), 6),
            ]
        )
    _add_table(
        doc,
        [
            "编号",
            "易发性等级",
            "像元数",
            "面积/km²",
            "占比",
            "最低概率",
            "最高概率",
        ],
        class_rows,
        widths=[1.2, 3.3, 2.2, 2.4, 1.8, 2.4, 2.4],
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
    _add_caption(doc, "表 5  五级易发性面积与概率区间")
    stats = payload["susceptibility"]["probability_statistics"]
    if stats:
        _add_body(
            doc,
            (
                "连续概率栅格的主要统计值为：最小值 "
                f"{_number(stats.get('min'), 6)}，均值 "
                f"{_number(stats.get('mean'), 6)}，中位数 "
                f"{_number(stats.get('median'), 6)}，P95 "
                f"{_number(stats.get('p95'), 6)}，最大值 "
                f"{_number(stats.get('max'), 6)}。"
            ),
        )
    _add_body(
        doc,
        (
            payload["susceptibility"].get("interpretation")
            or "该结果反映观测样本条件下的相对发生概率，不是多年实测频率。"
        ),
    )


def _add_risk_standard_section(
    doc: Document,
    payload: dict[str, Any],
) -> None:
    _add_heading(doc, "5  地质灾害风险评价", 1)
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
            "诱发因素概率和影响范围。"
        ),
    )
    _add_body(
        doc,
        "本次成果尚缺少连续降雨序列和地震工况数据，危险性评价未开展。",
    )
    _add_heading(doc, "5.2.3  承灾体易损性评价", 3)
    _add_body(
        doc,
        (
            "应在承灾体调查基础上，分别评价人员、房屋、道路和基础设施等"
            "承灾体易损性，再叠加形成综合易损性。"
        ),
    )
    _add_body(
        doc,
        "本次成果尚缺少受威胁人员和承灾体资产数据，易损性评价未开展。",
    )
    _add_heading(doc, "5.2.4  风险叠加与风险区划", 3)
    _add_body(
        doc,
        (
            "危险性评价结果与综合易损性评价结果应采用统一空间网格叠加，"
            "依据本报告表6确定风险等级，形成极高、高、中、低四级风险区划。"
            "由于危险性和易损性结果均未形成，当前未生成风险区划。"
        ),
    )
    _add_risk_matrix(doc, payload["risk"]["matrix"])
    _add_caption(doc, "表 6  危险性与易损性四级风险叠加矩阵")

    _add_heading(doc, "5.3  重点调查区地质灾害风险评价", 2)
    _add_body(
        doc,
        (
            "重点调查区应对地质灾害及隐患密集区的斜坡单元逐一开展稳定性"
            "评价，并结合10年、20年、50年和100年重现期降雨工况，或基本"
            "地震、多遇地震和罕遇地震工况开展危险性评价。本次成果不包含"
            "重点调查区斜坡单元和详细承灾体调查，该部分不适用。"
        ),
    )
    _add_heading(doc, "5.4  单体地质灾害风险评价", 2)
    _add_body(
        doc,
        (
            "单体地质灾害风险评价应针对调查点或勘查点开展稳定性、发生"
            "概率、潜在影响范围、承灾体易损性和单体风险等级评价。本次"
            "成果为区域栅格评价，不包含单体勘查对象，该部分不适用。"
        ),
    )

    _add_heading(doc, "5.5  地质灾害风险管控", 2)
    _add_body(
        doc,
        (
            "当前可基于高和极高易发性区提出初步管控关注建议，包括工程"
            "治理、避险搬迁、排危除险和监测预警等方向。上述建议尚未经过"
            "四等级风险评价和野外核查，不能替代正式风险管控方案。"
        ),
    )
    _add_table(
        doc,
        ["风险管控对象", "建议工作内容"],
        [
            [
                "高和极高易发性区",
                "开展现场核查，识别受威胁对象，补充危险性和易损性调查。",
            ],
            [
                "规模较大的工程活动",
                "在风险评价完成前开展专题地质灾害调查与专项评估。",
            ],
            [
                "异常高值区",
                "复核输入数据、模型响应和空间边界，必要时补充调查。",
            ],
        ],
        widths=[5.2, 10.5],
        alignments=[
            WD_ALIGN_PARAGRAPH.LEFT,
            WD_ALIGN_PARAGRAPH.LEFT,
        ],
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
    _add_heading(doc, "7  结论与局限性", 1)
    metrics = payload["model"]["metrics"]
    roc = metrics.get("roc_auc") or {}
    class_rows = payload["susceptibility"]["classes"]
    very_high = next(
        (
            row
            for row in class_rows
            if int(row.get("等级编号") or 0) == 5
        ),
        {},
    )
    _add_body(
        doc,
        (
            f"已完成一般调查区滑坡易发性评价。空间交叉验证平均ROC-AUC为"
            f"{_number(roc.get('mean'))}；极高易发性区面积约"
            f"{_number(very_high.get('面积_km2'), 2)} km²，占评价区"
            f"{very_high.get('面积占比_显示') or '未提供'}。"
        ),
    )
    _add_body(
        doc,
        (
            "现有成果可用于识别相对高易发空间位置，为后续调查、危险性"
            "分析和风险管控资料补充提供依据。评价结果不表示多年年均发生"
            "频率，不能直接作为四等级风险区划或工程治理设计依据。"
        ),
    )
    limitations = [
        "缺少不少于连续10年降雨资料或地震工况资料，未开展危险性评价。",
        "缺少受威胁人员和承灾体资产调查，未开展易损性评价。",
        "未完成危险性与易损性叠加，未形成极高、高、中、低四级风险区划。",
        "区域栅格结果尚未经过区划边界、风险异常区和重点地段的野外核查。",
        "滑坡编目完整性和代表性直接影响样本质量及模型外推能力。",
    ]
    for index, item in enumerate(limitations, start=1):
        _add_body(doc, f"（{index}）{item}")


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

    template_exists = REPORT_TEMPLATE_PATH.is_file()
    doc = _open_report_template()
    _configure_document(
        doc,
        preserve_template_styles=template_exists,
    )
    _add_cover(doc, payload)
    _add_summary(doc, payload)
    _add_project_section(doc, payload)
    _add_data_section(doc, payload)
    _add_model_section(doc, payload)
    _add_susceptibility_section(doc, payload)
    _add_risk_standard_section(doc, payload)
    _add_figures_section(doc, payload)
    _add_conclusion_section(doc, payload)
    _add_appendix_section(doc, payload)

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
