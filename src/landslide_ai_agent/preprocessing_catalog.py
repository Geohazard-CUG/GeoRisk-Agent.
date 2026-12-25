from __future__ import annotations

import difflib
import os
import re
import struct
import uuid
import zipfile
from collections import defaultdict
from datetime import datetime
from pathlib import Path
from xml.etree import ElementTree

import numpy as np

from .config import ASPECT_FILE, DIRECT_FEATURE_FILES, LABEL_FILE


CORE_ROLES = ("landslide_label", "elevation", "slope")

STANDARD_ROLE_FILES = {
    "landslide_label": LABEL_FILE,
    **dict(DIRECT_FEATURE_FILES),
    "aspect": ASPECT_FILE,
}

STANDARD_ROLE_LABELS = {
    "landslide_label": "滑坡标签",
    "elevation": "高程",
    "slope": "坡度",
    "curvature": "曲率",
    "plan_curvature": "平面曲率",
    "profile_curvature": "剖面曲率",
    "surface_roughness": "地表粗糙度",
    "topographic_relief": "地形起伏度",
    "twi": "地形湿度指数",
    "rainfall": "降雨",
    "ndvi": "NDVI",
    "land_use": "土地利用",
    "lithology": "岩性",
    "dist_to_fault": "距断层距离",
    "dist_to_river": "距河流距离",
    "aspect": "坡向",
}

STANDARD_CATEGORICAL_ROLES = frozenset(
    {"landslide_label", "land_use", "lithology"}
)

STANDARD_ROLE_TYPES = {
    role: (
        "label"
        if role == "landslide_label"
        else "categorical"
        if role in STANDARD_CATEGORICAL_ROLES
        else "continuous"
    )
    for role in STANDARD_ROLE_FILES
}

RASTER_EXTENSIONS = frozenset({".tif", ".tiff", ".img", ".vrt"})
LABEL_STEM_ALIASES = {
    "landslide_locations": "landslide_label",
    "landslide_label": "landslide_label",
}
SHAPEFILE_SIDECAR_EXTENSIONS = frozenset(
    {".shx", ".dbf", ".prj", ".qpj", ".cpg", ".sbn", ".sbx", ".qix"}
)
EXCEL_MAPPING_EXTENSIONS = frozenset({".xls", ".xlsx"})
PROJECT_MAPPING_FILENAME = "因子映射.xlsx"
FACTOR_MAPPING_SHEET_NAME = "因子映射"
CUSTOM_MAPPING_CODES = frozenset(
    {"custom", "自定义", "自定义因子"}
)
IGNORE_MAPPING_CODES = frozenset(
    {"ignore", "忽略", "不参与", "不参与建模"}
)
MAPPING_COLUMN_ALIASES = {
    "role": {
        "标准因子代码",
        "因子代码",
        "标准因子",
        "role",
        "factor_code",
    },
    "label": {
        "标准因子名称",
        "因子名称",
        "名称",
        "label",
    },
    "source_file": {
        "源文件名",
        "源文件",
        "文件名",
        "source_file",
        "file",
    },
    "factor_type": {
        "因子类型",
        "类型",
        "factor_type",
        "type",
    },
    "enabled": {
        "是否启用",
        "启用",
        "参与建模",
        "enabled",
    },
    "note": {
        "备注",
        "说明",
        "note",
        "notes",
    },
}
MAPPING_TYPE_ALIASES = {
    "continuous": "continuous",
    "连续": "continuous",
    "连续型": "continuous",
    "categorical": "categorical",
    "分类": "categorical",
    "分类型": "categorical",
    "label": "label",
    "0/1标签": "label",
    "标签": "label",
    "aspect_auto": "aspect_auto",
    "auto": "aspect_auto",
    "自动": "aspect_auto",
    "自动识别": "aspect_auto",
    "角度自动": "aspect_auto",
}


def _normalized_stem(stem: str) -> str:
    return stem.strip().casefold()


def _compact_name(value: str) -> str:
    return re.sub(r"[^a-z0-9]+", "", value.casefold())


def _standard_role_for_file(path: Path) -> str | None:
    suffix = path.suffix.casefold()
    stem = _normalized_stem(path.stem)
    if suffix == ".shp":
        return LABEL_STEM_ALIASES.get(stem)
    if suffix not in RASTER_EXTENSIONS:
        return None
    if stem in LABEL_STEM_ALIASES:
        return LABEL_STEM_ALIASES[stem]
    for role, filename in STANDARD_ROLE_FILES.items():
        if stem == _normalized_stem(Path(filename).stem):
            return role
    return None


def _suggest_role(path: Path) -> tuple[str | None, str | None]:
    suffix = path.suffix.casefold()
    if suffix != ".shp" and suffix not in RASTER_EXTENSIONS:
        return None, None
    candidates = (
        LABEL_STEM_ALIASES
        if suffix == ".shp"
        else {
            Path(filename).stem: role
            for role, filename in STANDARD_ROLE_FILES.items()
        }
    )
    compact = _compact_name(path.stem)
    for candidate, role in candidates.items():
        if compact == _compact_name(candidate):
            return (
                role,
                "文件用途明确，但名称包含空格、连字符或其他非标准字符",
            )

    scored: list[tuple[float, str, str]] = []
    for candidate, role in candidates.items():
        ratio = difflib.SequenceMatcher(
            None,
            compact,
            _compact_name(candidate),
        ).ratio()
        scored.append((ratio, candidate, role))
    scored.sort(reverse=True)
    if scored and scored[0][0] >= 0.72:
        ratio, candidate, role = scored[0]
        return (
            role,
            f"名称接近标准文件 {candidate}（相似度 {ratio:.0%}）",
        )
    return None, None


def _mapping_header_key(value) -> str:
    return re.sub(
        r"[\s_\-（）()]+",
        "",
        str(value or "").strip().casefold(),
    )


def _mapping_boolean(value, default: bool = True) -> tuple[bool | None, str | None]:
    if value is None or not str(value).strip():
        return default, None
    if isinstance(value, bool):
        return value, None
    text = str(value).strip().casefold()
    if text in {"是", "启用", "参与", "true", "yes", "y", "1"}:
        return True, None
    if text in {"否", "停用", "不启用", "忽略", "false", "no", "n", "0"}:
        return False, None
    return None, "“是否启用”只能填写是/否、TRUE/FALSE 或 1/0"


def _read_xlsx_rows(path: Path) -> list[tuple[str, list[list[object]]]]:
    """Read visible cell values from an xlsx workbook without extra packages."""

    main_ns = "http://schemas.openxmlformats.org/spreadsheetml/2006/main"
    rel_ns = (
        "http://schemas.openxmlformats.org/officeDocument/2006/relationships"
    )
    package_rel_ns = (
        "http://schemas.openxmlformats.org/package/2006/relationships"
    )
    with zipfile.ZipFile(path) as archive:
        names = set(archive.namelist())
        shared: list[str] = []
        if "xl/sharedStrings.xml" in names:
            root = ElementTree.fromstring(
                archive.read("xl/sharedStrings.xml")
            )
            for item in root.findall(f"{{{main_ns}}}si"):
                shared.append(
                    "".join(
                        node.text or ""
                        for node in item.iter(f"{{{main_ns}}}t")
                    )
                )
        workbook = ElementTree.fromstring(
            archive.read("xl/workbook.xml")
        )
        relationships = {}
        relationships_path = "xl/_rels/workbook.xml.rels"
        if relationships_path in names:
            rel_root = ElementTree.fromstring(
                archive.read(relationships_path)
            )
            for rel in rel_root.findall(
                f"{{{package_rel_ns}}}Relationship"
            ):
                relationships[rel.attrib.get("Id", "")] = rel.attrib.get(
                    "Target", ""
                )
        sheets: list[tuple[str, list[list[object]]]] = []
        for sheet in workbook.findall(
            f".//{{{main_ns}}}sheet"
        ):
            name = sheet.attrib.get("name", "")
            relationship_id = sheet.attrib.get(
                f"{{{rel_ns}}}id", ""
            )
            target = relationships.get(relationship_id, "")
            if not target:
                continue
            if target.startswith("/"):
                member = target.lstrip("/")
            elif target.startswith("xl/"):
                member = target
            else:
                member = f"xl/{target.lstrip('/')}"
            if member not in names:
                continue
            root = ElementTree.fromstring(archive.read(member))
            rows: list[list[object]] = []
            for row in root.findall(f".//{{{main_ns}}}sheetData/{{{main_ns}}}row"):
                values: dict[int, object] = {}
                for cell in row.findall(f"{{{main_ns}}}c"):
                    reference = cell.attrib.get("r", "")
                    letters = re.match(r"[A-Za-z]+", reference)
                    column = 0
                    if letters:
                        for character in letters.group(0).upper():
                            column = column * 26 + ord(character) - 64
                        column -= 1
                    else:
                        column = len(values)
                    cell_type = cell.attrib.get("t", "")
                    if cell_type == "inlineStr":
                        value: object = "".join(
                            node.text or ""
                            for node in cell.iter(f"{{{main_ns}}}t")
                        )
                    else:
                        value_node = cell.find(f"{{{main_ns}}}v")
                        raw = (
                            value_node.text
                            if value_node is not None
                            else ""
                        )
                        if cell_type == "s":
                            try:
                                value = shared[int(raw or "0")]
                            except (IndexError, ValueError):
                                value = ""
                        elif cell_type == "b":
                            value = str(raw).strip() == "1"
                        else:
                            value = raw
                    values[column] = value
                if values:
                    rows.append(
                        [
                            values.get(index, "")
                            for index in range(max(values) + 1)
                        ]
                    )
            sheets.append((name, rows))
        return sheets


def _read_xls_rows(path: Path) -> list[tuple[str, list[list[object]]]]:
    try:
        import xlrd
    except ImportError as error:
        raise RuntimeError(
            "读取 .xls 映射表需要 xlrd；请使用应用虚拟环境扫描，"
            "或将映射表另存为 .xlsx"
        ) from error
    try:
        workbook = xlrd.open_workbook(str(path), on_demand=True)
    except Exception as error:
        raise ValueError(f"无法读取 Excel 文件：{path.name}") from error
    sheets: list[tuple[str, list[list[object]]]] = []
    try:
        for sheet_name in workbook.sheet_names():
            sheet = workbook.sheet_by_name(sheet_name)
            sheets.append(
                (
                    sheet_name,
                    [sheet.row_values(index) for index in range(sheet.nrows)],
                )
            )
    finally:
        workbook.release_resources()
    return sheets


def read_excel_workbook_rows(
    path: str | Path,
) -> list[tuple[str, list[list[object]]]]:
    workbook_path = Path(path).expanduser().resolve()
    suffix = workbook_path.suffix.casefold()
    if suffix == ".xlsx":
        return _read_xlsx_rows(workbook_path)
    if suffix == ".xls":
        return _read_xls_rows(workbook_path)
    raise ValueError(f"不支持的 Excel 文件类型：{workbook_path.name}")


def parse_factor_mapping_workbook(path: str | Path) -> dict:
    """Parse and validate one Excel factor-name mapping workbook."""

    workbook_path = Path(path).expanduser().resolve()
    payload = {
        "workbook": str(workbook_path),
        "name": workbook_path.name,
        "recognized": False,
        "valid": False,
        "sheet": None,
        "rows": [],
        "pending_rows": [],
        "issues": [],
        "row_issues": [],
    }
    try:
        sheets = read_excel_workbook_rows(workbook_path)
    except (OSError, ValueError, RuntimeError, zipfile.BadZipFile) as error:
        payload["issues"].append(str(error))
        return payload
    selected = None
    for sheet_name, rows in sheets:
        if sheet_name.strip() == FACTOR_MAPPING_SHEET_NAME:
            selected = (sheet_name, rows)
            break
    if selected is None:
        for sheet_name, rows in sheets:
            header = rows[0] if rows else []
            keys = {_mapping_header_key(value) for value in header}
            if (
                keys & {
                    _mapping_header_key(alias)
                    for alias in MAPPING_COLUMN_ALIASES["role"]
                }
                and keys & {
                    _mapping_header_key(alias)
                    for alias in MAPPING_COLUMN_ALIASES["source_file"]
                }
            ):
                selected = (sheet_name, rows)
                break
    if selected is None:
        payload["issues"].append(
            "未找到名为“因子映射”的工作表，也未找到含“标准因子代码”"
            "和“源文件名”列的工作表"
        )
        return payload
    sheet_name, rows = selected
    if not rows:
        payload["issues"].append("映射工作表为空")
        payload["sheet"] = sheet_name
        return payload
    header_keys = [_mapping_header_key(value) for value in rows[0]]
    columns: dict[str, int] = {}
    for field, aliases in MAPPING_COLUMN_ALIASES.items():
        normalized_aliases = {
            _mapping_header_key(alias) for alias in aliases
        }
        for index, key in enumerate(header_keys):
            if key in normalized_aliases:
                columns[field] = index
                break
    if "role" not in columns or "source_file" not in columns:
        payload["sheet"] = sheet_name
        payload["issues"].append(
            "映射表必须包含“标准因子代码”和“源文件名”两列"
        )
        return payload
    payload["recognized"] = True
    payload["sheet"] = sheet_name
    normalized_rows: list[dict] = []
    standard_label_keys = {
        _mapping_header_key(label): role
        for role, label in STANDARD_ROLE_LABELS.items()
    }
    custom_codes = {value.casefold() for value in CUSTOM_MAPPING_CODES}
    ignore_codes = {value.casefold() for value in IGNORE_MAPPING_CODES}
    for row_number, row in enumerate(rows[1:], start=2):
        def cell(field: str):
            index = columns.get(field)
            return row[index] if index is not None and index < len(row) else ""

        source_value = str(cell("source_file") or "").strip()
        role_value = str(cell("role") or "").strip()
        label_value = str(cell("label") or "").strip()
        if not source_value and not role_value and not label_value:
            continue
        item = {
            "row": row_number,
            "role": None,
            "label": label_value,
            "source_file": source_value,
            "factor_type": str(cell("factor_type") or "").strip(),
            "enabled": True,
            "note": str(cell("note") or "").strip()[:200],
            "valid": True,
            "pending": False,
            "kind": "standard",
            "errors": [],
        }
        if not source_value:
            item["errors"].append("源文件名不能为空")
        elif (
            Path(source_value).name != source_value
            or "/" in source_value
            or "\\" in source_value
            or source_value in {".", ".."}
        ):
            item["errors"].append(
                "源文件名只能填写数据文件夹顶层的文件名，不能包含路径"
            )
        enabled, enabled_error = _mapping_boolean(cell("enabled"))
        if enabled_error:
            item["errors"].append(enabled_error)
        elif enabled is not None:
            item["enabled"] = enabled
        role_key = role_value.casefold()
        standard_role = (
            role_key if role_key in STANDARD_ROLE_FILES else ""
        )
        if not standard_role and role_value:
            standard_role = standard_label_keys.get(
                _mapping_header_key(role_value),
                "",
            )
        if not item["enabled"]:
            item["kind"] = "ignore"
            if standard_role:
                item["role"] = standard_role
                item["label"] = (
                    item["label"] or STANDARD_ROLE_LABELS[standard_role]
                )
            elif role_key in ignore_codes:
                item["role"] = "ignore"
        elif not role_value:
            if enabled_error is None:
                item["pending"] = True
                item["valid"] = False
                item["errors"].append(
                    "尚未指定因子：请填写标准因子代码、custom 或 ignore"
                )
        elif role_key in custom_codes:
            item["kind"] = "custom"
            item["role"] = "custom"
            custom_label = item["label"]
            item["custom_label"] = custom_label
            if not custom_label:
                item["errors"].append(
                    "自定义因子必须填写“标准因子名称”"
                )
            elif len(custom_label) > 60:
                item["errors"].append(
                    "自定义因子名称不能超过 60 个字符"
                )
            elif (
                _mapping_header_key(custom_label)
                in standard_label_keys
            ):
                item["errors"].append(
                    f"自定义因子名称“{custom_label}”与标准因子重名"
                )
            raw_type = item["factor_type"].strip()
            if not raw_type:
                item["factor_type"] = "continuous"
            else:
                normalized_type = (
                    MAPPING_TYPE_ALIASES.get(raw_type.casefold())
                    or MAPPING_TYPE_ALIASES.get(raw_type)
                    or ""
                )
                if normalized_type in {"continuous", "categorical"}:
                    item["factor_type"] = normalized_type
                else:
                    item["errors"].append(
                        "自定义因子类型只能填写“连续型”或“分类型”"
                    )
            item["custom_type"] = item["factor_type"]
        elif role_key in ignore_codes:
            item["kind"] = "ignore"
            item["enabled"] = False
            item["role"] = "ignore"
        elif standard_role:
            item["role"] = standard_role
            item["label"] = (
                item["label"] or STANDARD_ROLE_LABELS[standard_role]
            )
            expected_type = (
                "aspect_auto"
                if standard_role == "aspect"
                else STANDARD_ROLE_TYPES.get(standard_role)
            )
            raw_type = item["factor_type"]
            if raw_type and expected_type:
                normalized_type = (
                    MAPPING_TYPE_ALIASES.get(
                        raw_type.strip().casefold()
                    )
                    or MAPPING_TYPE_ALIASES.get(raw_type.strip(), "")
                )
                if normalized_type != expected_type:
                    item["errors"].append(
                        "因子类型与标准因子不一致；"
                        f"{STANDARD_ROLE_LABELS[standard_role]}应填写 "
                        f"{expected_type}"
                    )
                else:
                    item["factor_type"] = normalized_type
            elif expected_type:
                item["factor_type"] = expected_type
        else:
            item["errors"].append(
                f"不支持的标准因子代码：{role_value}"
                "（自定义填 custom，忽略填 ignore）"
            )
        item["valid"] = not item["errors"]
        normalized_rows.append(item)

    if not normalized_rows:
        payload["issues"].append("映射工作表没有数据行")
        return payload

    by_source: dict[str, list[dict]] = defaultdict(list)
    by_role: dict[str, list[dict]] = defaultdict(list)
    by_custom: dict[str, list[dict]] = defaultdict(list)
    for item in normalized_rows:
        if not item["valid"]:
            continue
        if item["source_file"]:
            by_source[item["source_file"].casefold()].append(item)
        if (
            item["enabled"]
            and item["kind"] == "standard"
            and item["role"] in STANDARD_ROLE_FILES
        ):
            by_role[item["role"]].append(item)
        elif item["enabled"] and item["kind"] == "custom":
            custom_key = str(
                item.get("custom_label") or item["label"]
            ).casefold()
            by_custom[custom_key].append(item)
    for items in by_source.values():
        if len(items) > 1:
            for item in items:
                item["errors"].append(
                    f"源文件名“{item['source_file']}”在映射表中重复"
                )
                item["valid"] = False
    for items in by_role.values():
        if len(items) > 1:
            for item in items:
                item["errors"].append(
                    f"标准因子“{STANDARD_ROLE_LABELS[items[0]['role']]}”"
                    "被多个源文件重复映射"
                )
                item["valid"] = False
    for items in by_custom.values():
        if len(items) > 1:
            for item in items:
                item["errors"].append(
                    f"自定义因子名称“{item['label']}”重复"
                )
                item["valid"] = False
    for item in normalized_rows:
        if not item["valid"]:
            if item.get("pending"):
                payload["pending_rows"].append(item)
            else:
                message = "；".join(item["errors"])
                issue = f"第 {item['row']} 行：{message}"
                payload["issues"].append(issue)
                payload["row_issues"].append(
                    {
                        "row": item["row"],
                        "source_file": item["source_file"],
                        "message": message,
                        "issue": issue,
                    }
                )
    payload["rows"] = normalized_rows
    payload["valid"] = any(item["valid"] for item in normalized_rows)
    return payload


def scan_data_folder(
    source_dir: str | Path,
    *,
    mapping_path: str | Path | None = None,
    exclude_mapping_path: str | Path | None = None,
    core_roles: tuple[str, ...] = CORE_ROLES,
) -> dict:
    """Scan one folder and optionally apply an explicitly selected mapping."""
    root = Path(source_dir).expanduser()
    if not root.is_absolute():
        root = (Path.cwd() / root).resolve()
    else:
        root = root.resolve()
    if not root.exists():
        raise FileNotFoundError(f"数据文件夹不存在：{root}")
    if not root.is_dir():
        raise ValueError(f"数据路径不是文件夹：{root}")

    excluded_mapping: Path | None = None
    if (
        exclude_mapping_path is not None
        and str(exclude_mapping_path).strip()
    ):
        try:
            excluded_mapping = (
                Path(exclude_mapping_path).expanduser().resolve()
            )
        except OSError:
            excluded_mapping = None
    excel_files = sorted(
        (
            path
            for path in root.iterdir()
            if path.is_file()
            and path.suffix.casefold() in EXCEL_MAPPING_EXTENSIONS
            and (
                excluded_mapping is None
                or path.resolve() != excluded_mapping
            )
        ),
        key=lambda item: item.name.casefold(),
    )
    manual_mapping: Path | None = None
    manual_mapping_issue: str | None = None
    if mapping_path is not None and str(mapping_path).strip():
        try:
            manual_mapping = Path(mapping_path).expanduser().resolve()
        except OSError as error:
            manual_mapping_issue = f"无法解析所选 Excel 映射文件：{error}"
        if manual_mapping is not None:
            if (
                manual_mapping.suffix.casefold()
                not in EXCEL_MAPPING_EXTENSIONS
            ):
                manual_mapping_issue = (
                    "所选 Excel 映射文件必须是 .xls 或 .xlsx："
                    f"{manual_mapping}"
                )
            elif not manual_mapping.is_file():
                manual_mapping_issue = (
                    f"所选 Excel 映射文件不存在：{manual_mapping}"
                )

    parsed_mappings: list[dict] = []
    recognized_mappings: list[dict] = []
    usable_mappings: list[dict] = []
    mapping_issues: list[str] = []
    pending_mapping_rows: list[dict] = []
    skipped_mapping_rows: list[dict] = []
    custom_factors: list[dict] = []
    selected_mapping: dict | None = None
    mapping_warnings: list[str] = []
    manual_mapping_attempted = (
        mapping_path is not None and bool(str(mapping_path).strip())
    )
    if manual_mapping_issue is not None:
        mapping_issues.append(manual_mapping_issue)
        mapping_warnings.append(
            "所选 Excel 映射表不可用，系统未擅自改用数据文件夹中的映射表"
        )
    elif manual_mapping is not None:
        workbook = parse_factor_mapping_workbook(manual_mapping)
        parsed_mappings = [workbook]
        mapping_issues.extend(workbook.get("issues") or [])
        pending_mapping_rows.extend(
            workbook.get("pending_rows") or []
        )
        if workbook.get("recognized"):
            selected_mapping = workbook
            if not workbook.get("pending_rows") and not workbook.get("valid"):
                mapping_warnings.append(
                    f"Excel 映射表 {workbook['name']} 没有可应用的有效行"
                )
        else:
            mapping_warnings.append(
                f"所选的 Excel 文件 {workbook['name']} "
                "未找到可用的“因子映射”表"
            )
    else:
        parsed_mappings = [
            parse_factor_mapping_workbook(path) for path in excel_files
        ]
        mapping_issues.extend(
            issue
            for parsed in parsed_mappings
            for issue in parsed.get("issues") or []
        )
        recognized_mappings = [
            workbook
            for workbook in parsed_mappings
            if workbook.get("recognized")
        ]
        usable_mappings = [
            workbook
            for workbook in recognized_mappings
            if workbook.get("valid")
        ]
        selected_mapping = (
            usable_mappings[0] if len(usable_mappings) == 1 else None
        )
        if selected_mapping is not None:
            pending_mapping_rows.extend(
                selected_mapping.get("pending_rows") or []
            )
        if len(recognized_mappings) > 1:
            mapping_issues.append(
                "发现多个因子映射表，系统不会擅自选择，"
                "请只保留一个有效映射表"
            )
            mapping_warnings.append(
                "发现多个因子映射表，未自动应用任何自动映射"
            )
        elif len(recognized_mappings) == 1 and not usable_mappings:
            pending_mapping_rows.extend(
                recognized_mappings[0].get("pending_rows") or []
            )
            mapping_warnings.append(
                f"Excel 映射表 {recognized_mappings[0]['name']} "
                "没有可应用的有效行"
            )

    files: list[dict] = []
    unsupported_files: list[str] = []
    for path in sorted(root.iterdir(), key=lambda item: item.name.casefold()):
        if not path.is_file():
            continue
        suffix = path.suffix.casefold()
        if suffix in EXCEL_MAPPING_EXTENSIONS:
            continue
        if suffix in SHAPEFILE_SIDECAR_EXTENSIONS:
            continue
        if suffix != ".shp" and suffix not in RASTER_EXTENSIONS:
            unsupported_files.append(path.name)
            continue
        role = _standard_role_for_file(path)
        if suffix == ".shp" and role is None:
            suggested_role, reason = _suggest_role(path)
        else:
            suggested_role, reason = (None, None)
        if role is None and suffix != ".shp":
            suggested_role, reason = _suggest_role(path)

        files.append(
            {
                "name": path.name,
                "path": str(path),
                "extension": suffix,
                "status": "recognized" if role else (
                    "suspected" if suggested_role else "unrecognized"
                ),
                "role": role,
                "role_label": (
                    STANDARD_ROLE_LABELS.get(role) if role else None
                ),
                "role_type": (
                    STANDARD_ROLE_TYPES.get(role) if role else None
                ),
                "suggested_role": suggested_role,
                "suggested_role_label": (
                    STANDARD_ROLE_LABELS.get(suggested_role)
                    if suggested_role
                    else None
                ),
                "suggestion_reason": reason,
                "mapping_source": None,
                "mapping_row": None,
            }
        )

    files_by_name = {
        item["name"].casefold(): item for item in files
    }
    missing_pending_keys = {
        (
            int(row.get("row") or 0),
            str(row.get("source_file") or "").strip().casefold(),
        )
        for row in pending_mapping_rows
        if str(row.get("source_file") or "").strip()
        and str(row.get("source_file") or "").strip().casefold()
        not in files_by_name
    }
    if missing_pending_keys:
        pending_mapping_rows[:] = [
            row
            for row in pending_mapping_rows
            if (
                int(row.get("row") or 0),
                str(row.get("source_file") or "").strip().casefold(),
            )
            not in missing_pending_keys
        ]
    for parsed_mapping in parsed_mappings:
        for issue_item in parsed_mapping.get("row_issues") or []:
            source_name = str(
                issue_item.get("source_file") or ""
            ).strip()
            if (
                not source_name
                or Path(source_name).name != source_name
                or "/" in source_name
                or "\\" in source_name
                or source_name.casefold() in files_by_name
            ):
                continue
            issue_text = str(issue_item.get("issue") or "")
            if issue_text in mapping_issues:
                mapping_issues.remove(issue_text)
    applied_mapping_rows: list[dict] = []
    ignored_files: list[dict] = []
    if selected_mapping is not None:
        disabled_sources: set[str] = {
            item["source_file"].casefold()
            for item in selected_mapping.get("rows") or []
            if item.get("valid")
            and (
                not item.get("enabled")
                or item.get("kind") == "ignore"
            )
        }
        for item in files:
            if item["name"].casefold() in disabled_sources:
                item.update(
                    {
                        "status": "ignored_by_mapping",
                        "role": None,
                        "role_label": None,
                        "role_type": None,
                        "suggested_role": None,
                        "suggested_role_label": None,
                        "suggestion_reason": "Excel 映射表已停用该文件",
                        "mapping_source": selected_mapping["name"],
                    }
                )
                ignored_files.append(
                    {
                        "name": item["name"],
                        "path": item["path"],
                        "reason": "Excel 映射表已忽略该文件",
                    }
                )
        for mapping_row in selected_mapping.get("rows") or []:
            source_name = str(
                mapping_row.get("source_file") or ""
            ).strip()
            target = files_by_name.get(source_name.casefold())
            if (
                source_name
                and Path(source_name).name == source_name
                and "/" not in source_name
                and "\\" not in source_name
                and target is None
            ):
                reason = (
                    "数据文件夹顶层找不到该文件"
                    if (root / source_name).exists() is False
                    else "该文件不是支持的栅格或 Shapefile"
                )
                skipped_mapping_rows.append(
                    {
                        **mapping_row,
                        "applied": False,
                        "reason": reason,
                    }
                )
                applied_mapping_rows.append(
                    {
                        **mapping_row,
                        "applied": False,
                        "reason": reason,
                    }
                )
                continue
            if not mapping_row.get("valid"):
                applied_mapping_rows.append(
                    {
                        **mapping_row,
                        "applied": False,
                        "reason": "映射行待处理或无效",
                    }
                )
                continue
            if (
                not mapping_row.get("enabled")
                or mapping_row.get("kind") == "ignore"
            ):
                applied_mapping_rows.append(
                    {
                        **mapping_row,
                        "applied": False,
                        "reason": "映射表已忽略该文件",
                    }
                )
                continue
            suffix = target["extension"]
            if mapping_row.get("kind") == "custom":
                if suffix == ".shp":
                    reason = "Shapefile 不能作为自定义因子"
                    mapping_issues.append(
                        f"{selected_mapping['name']} 第 "
                        f"{mapping_row['row']} 行：{source_name}；{reason}"
                    )
                    applied_mapping_rows.append(
                        {
                            **mapping_row,
                            "applied": False,
                            "reason": reason,
                        }
                    )
                    continue
                label = str(
                    mapping_row.get("custom_label")
                    or mapping_row.get("label")
                    or ""
                ).strip()
                factor_type = (
                    mapping_row.get("custom_type")
                    or mapping_row.get("factor_type")
                    or "continuous"
                )
                target.update(
                    {
                        "status": "excel_custom",
                        "role": None,
                        "role_label": None,
                        "role_type": None,
                        "custom_label": label,
                        "custom_type": factor_type,
                        "suggested_role": None,
                        "suggested_role_label": None,
                        "suggestion_reason": (
                            f"Excel 自定义因子：{selected_mapping['name']}"
                            f" / {selected_mapping['sheet']} 第 "
                            f"{mapping_row['row']} 行"
                        ),
                        "mapping_source": selected_mapping["name"],
                        "mapping_row": mapping_row["row"],
                        "mapping_note": mapping_row.get("note") or "",
                    }
                )
                custom_factors.append(
                    {
                        "path": target["path"],
                        "label": label,
                        "type": factor_type,
                    }
                )
                applied_mapping_rows.append(
                    {**mapping_row, "applied": True}
                )
                continue
            role = mapping_row["role"]
            if role not in STANDARD_ROLE_FILES:
                reason = "标准因子代码无效"
                mapping_issues.append(
                    f"{selected_mapping['name']} 第 "
                    f"{mapping_row['row']} 行：{source_name}；{reason}"
                )
                applied_mapping_rows.append(
                    {
                        **mapping_row,
                        "applied": False,
                        "reason": reason,
                    }
                )
                continue
            if (
                (suffix == ".shp" and role != "landslide_label")
                or (
                    role == "landslide_label"
                    and suffix != ".shp"
                    and suffix not in RASTER_EXTENSIONS
                )
            ):
                reason = "文件格式与标准因子不兼容"
                mapping_issues.append(
                    f"{selected_mapping['name']} 第 "
                    f"{mapping_row['row']} 行：{source_name}；{reason}"
                )
                applied_mapping_rows.append(
                    {
                        **mapping_row,
                        "applied": False,
                        "reason": reason,
                    }
                )
                continue
            target.update(
                {
                    "status": "excel_mapped",
                    "role": role,
                    "role_label": STANDARD_ROLE_LABELS[role],
                    "role_type": STANDARD_ROLE_TYPES[role],
                    "custom_label": None,
                    "custom_type": None,
                    "suggested_role": None,
                    "suggested_role_label": None,
                    "suggestion_reason": (
                        f"Excel 映射：{selected_mapping['name']}"
                        f" / {selected_mapping['sheet']} 第 "
                        f"{mapping_row['row']} 行"
                    ),
                    "mapping_source": selected_mapping["name"],
                    "mapping_row": mapping_row["row"],
                    "mapping_note": mapping_row.get("note") or "",
                }
            )
            applied_mapping_rows.append({**mapping_row, "applied": True})

    kept_files: list[dict] = []
    for item in files:
        if (
            item["extension"] == ".shp"
            and item["role"] != "landslide_label"
            and item.get("status") != "ignored_by_mapping"
        ):
            unsupported_files.append(item["name"])
            continue
        kept_files.append(item)
    files = kept_files

    by_role: dict[str, list[dict]] = defaultdict(list)
    for item in files:
        if item["role"]:
            by_role[item["role"]].append(item)
    duplicates = []
    for role, items in sorted(by_role.items()):
        if len(items) <= 1:
            continue
        paths = [item["path"] for item in items]
        for item in items:
            item["status"] = "duplicate"
            item["duplicate_paths"] = paths
        duplicates.append(
            {
                "role": role,
                "role_label": STANDARD_ROLE_LABELS[role],
                "paths": paths,
            }
        )

    unique_roles = {
        role: items[0]
        for role, items in by_role.items()
        if len(items) == 1
    }
    missing_core_roles = [
        role
        for role in core_roles
        if role not in unique_roles
    ]
    missing_optional_roles = [
        role
        for role in STANDARD_ROLE_FILES
        if role not in core_roles and role not in unique_roles
    ]
    if "elevation" in unique_roles:
        default_grid_reference = "elevation"
    elif "slope" in unique_roles:
        default_grid_reference = "slope"
    else:
        default_grid_reference = next(
            (
                role
                for role in unique_roles
                if role != "landslide_label"
                and unique_roles[role]["extension"] != ".shp"
            ),
            None,
        )

    warnings: list[str] = []
    warnings.extend(mapping_warnings)
    if mapping_issues:
        warnings.append(
            "Excel 映射存在未采用的行或问题："
            + "；".join(mapping_issues[:8])
        )
    if duplicates:
        warnings.append(
            "以下标准因子出现多个候选文件，需要只保留一个："
            + "、".join(
                f"{item['role_label']}（{len(item['paths'])} 个）"
                for item in duplicates
            )
        )
    suspected = [item for item in files if item["status"] == "suspected"]
    if suspected:
        warnings.append(
            "发现疑似命名错误，系统未自动改名或猜测："
            + "、".join(
                f"{item['name']} → 疑似{item['suggested_role_label']}"
                for item in suspected
            )
        )
    unrecognized = [
        item for item in files if item["status"] == "unrecognized"
    ]
    if unrecognized:
        warnings.append(
            "发现未定义栅格，可命名后作为自定义因子，或选择忽略："
            + "、".join(item["name"] for item in unrecognized)
        )

    pending_files = [
        {
            "name": item["name"],
            "path": item["path"],
            "status": item["status"],
            "suggested_role_label": item.get("suggested_role_label"),
        }
        for item in files
        if item["status"] in {"unrecognized", "suspected", "duplicate"}
    ]

    return {
        "source_dir": str(root),
        "core_roles": list(core_roles),
        "core_role_labels": [
            STANDARD_ROLE_LABELS[role] for role in core_roles
        ],
        "files": files,
        "recognized_roles": list(unique_roles),
        "recognized_files": {
            role: item["path"] for role, item in unique_roles.items()
        },
        "duplicates": duplicates,
        "suspected_files": suspected,
        "unrecognized_files": unrecognized,
        "pending_files": pending_files,
        "unsupported_files": unsupported_files,
        "excel_files": [path.name for path in excel_files],
        "custom_factors": custom_factors,
        "ignored_files": ignored_files,
        "excel_mapping": (
            {
                "file": selected_mapping["name"],
                "path": str(selected_mapping["workbook"]),
                "sheet": selected_mapping["sheet"],
                "rows": applied_mapping_rows,
                "issues": mapping_issues,
                "pending_rows": pending_mapping_rows,
                "skipped_rows": skipped_mapping_rows,
                "custom_factors": custom_factors,
                "ignored_files": ignored_files,
                "manual_selection": manual_mapping_attempted,
            }
            if selected_mapping is not None
            else {
                "file": None,
                "path": (
                    str(manual_mapping)
                    if manual_mapping is not None
                    else None
                ),
                "sheet": None,
                "rows": applied_mapping_rows,
                "issues": mapping_issues,
                "pending_rows": pending_mapping_rows,
                "skipped_rows": skipped_mapping_rows,
                "custom_factors": [],
                "ignored_files": [],
                "manual_selection": manual_mapping_attempted,
            }
        ),
        "has_excel_mapping": selected_mapping is not None,
        "missing_core_roles": missing_core_roles,
        "missing_core_role_labels": [
            STANDARD_ROLE_LABELS[role]
            for role in missing_core_roles
        ],
        "missing_optional_roles": missing_optional_roles,
        "missing_optional_role_labels": [
            STANDARD_ROLE_LABELS[role]
            for role in missing_optional_roles
        ],
        "default_grid_reference": default_grid_reference,
        "warnings": warnings,
    }


def default_project_mapping_path(project_root: str | Path) -> Path:
    """Return the generated mapping workbook stored inside one project."""
    from .project import resolve_project_paths

    paths = resolve_project_paths(project_root)
    return paths.input_dir / PROJECT_MAPPING_FILENAME


def _mapping_type_label(role: str) -> str:
    if role == "landslide_label":
        return "0/1标签"
    if role == "aspect":
        return "自动识别"
    if role in STANDARD_CATEGORICAL_ROLES:
        return "分类型"
    return "连续型"


def write_factor_mapping_workbook(
    path: str | Path,
    scan_result: dict,
    *,
    source_dir: str | Path | None = None,
) -> dict:
    """Write an editable, pre-filled Excel mapping draft for one scan."""
    from openpyxl import Workbook
    from openpyxl.styles import Alignment, Font, PatternFill
    from openpyxl.worksheet.datavalidation import DataValidation

    target = Path(path).expanduser().resolve()
    if target.suffix.casefold() != ".xlsx":
        raise ValueError("自动生成的因子映射表必须是 .xlsx 文件")
    target.parent.mkdir(parents=True, exist_ok=True)

    workbook = Workbook()
    sheet = workbook.active
    sheet.title = FACTOR_MAPPING_SHEET_NAME

    headers = [
        "标准因子代码",
        "标准因子名称",
        "源文件名",
        "因子类型",
        "是否启用",
        "备注",
    ]
    header_fill = PatternFill("solid", fgColor="1F4E78")
    header_font = Font(color="FFFFFF", bold=True)
    pending_fill = PatternFill("solid", fgColor="FFF2CC")
    duplicate_fill = PatternFill("solid", fgColor="FCE4D6")
    ignored_fill = PatternFill("solid", fgColor="EDEDED")
    wrap = Alignment(vertical="center", wrap_text=True)

    sheet.append(headers)
    for column in range(1, len(headers) + 1):
        cell = sheet.cell(row=1, column=column)
        cell.fill = header_fill
        cell.font = header_font
        cell.alignment = Alignment(
            horizontal="center",
            vertical="center",
        )
    sheet.row_dimensions[1].height = 24

    files = list(scan_result.get("files") or [])
    role_order = {
        role: index for index, role in enumerate(STANDARD_ROLE_FILES)
    }
    standard_items: list[dict] = []
    custom_items: list[dict] = []
    ignored_items: list[dict] = []
    pending_items: list[dict] = []
    for item in files:
        status = item.get("status")
        if status == "ignored_by_mapping":
            ignored_items.append(item)
        elif status == "excel_custom":
            custom_items.append(item)
        elif (
            status in {"recognized", "excel_mapped"}
            and item.get("role") in STANDARD_ROLE_FILES
        ):
            standard_items.append(item)
        else:
            pending_items.append(item)
    standard_items.sort(
        key=lambda item: (
            role_order.get(str(item.get("role")), 999),
            item["name"].casefold(),
        )
    )
    pending_items.sort(key=lambda item: item["name"].casefold())
    ignored_items.sort(key=lambda item: item["name"].casefold())

    row_fills: list[PatternFill | None] = []
    for item in standard_items:
        role = item["role"]
        note = str(item.get("mapping_note") or "").strip()
        if not note and role in CORE_ROLES:
            note = "核心因子"
        sheet.append(
            [
                role,
                STANDARD_ROLE_LABELS[role],
                item["name"],
                _mapping_type_label(role),
                "是",
                note,
            ]
        )
        row_fills.append(None)
    for item in custom_items:
        custom_type = (
            "categorical"
            if item.get("custom_type") == "categorical"
            else "continuous"
        )
        sheet.append(
            [
                "custom",
                str(item.get("custom_label") or ""),
                item["name"],
                "分类型" if custom_type == "categorical" else "连续型",
                "是",
                str(item.get("mapping_note") or "自定义因子"),
            ]
        )
        row_fills.append(None)
    for item in pending_items:
        role = item.get("role")
        if (
            item.get("status") == "duplicate"
            and role in STANDARD_ROLE_FILES
        ):
            sheet.append(
                [
                    role,
                    STANDARD_ROLE_LABELS[role],
                    item["name"],
                    _mapping_type_label(role),
                    "是",
                    "重复映射：请只保留一个文件，另一个改为 custom 或 ignore",
                ]
            )
            row_fills.append(duplicate_fill)
            continue
        suggested = str(item.get("suggested_role_label") or "").strip()
        if suggested:
            reason = str(item.get("suggestion_reason") or "").strip()
            note = (
                f"疑似{suggested}"
                + (f"：{reason}" if reason else "")
                + "；请确认后填写标准因子代码，或改为 ignore"
            )
        else:
            note = "待确认：请填写标准因子代码、custom 或 ignore"
        sheet.append(["", "", item["name"], "", "", note[:200]])
        row_fills.append(pending_fill)
    for item in ignored_items:
        sheet.append(["ignore", "", item["name"], "", "否", "不参与建模"])
        row_fills.append(ignored_fill)

    last_row = sheet.max_row
    for row_index in range(2, last_row + 1):
        fill = row_fills[row_index - 2] if row_index - 2 < len(row_fills) else None
        for column_index in range(1, len(headers) + 1):
            cell = sheet.cell(row=row_index, column=column_index)
            cell.alignment = wrap
            if fill is not None:
                cell.fill = fill
            if column_index in {1, 3}:
                cell.number_format = "@"

    widths = [24, 20, 34, 14, 10, 52]
    for column_index, width in enumerate(widths, start=1):
        sheet.column_dimensions[
            sheet.cell(row=1, column=column_index).column_letter
        ].width = width
    sheet.freeze_panes = "A2"
    sheet.auto_filter.ref = f"A1:F{max(2, last_row)}"

    role_codes = [*STANDARD_ROLE_FILES.keys(), "custom", "ignore"]
    role_validation = DataValidation(
        type="list",
        formula1=f'"{",".join(role_codes)}"',
        allow_blank=True,
    )
    # The list is a convenience dropdown; standard Chinese names are also
    # valid and must not be blocked by Excel's strict list validation.
    role_validation.showErrorMessage = False
    role_validation.error = "请填写标准因子代码、custom 或 ignore"
    role_validation.errorTitle = "因子代码无效"
    type_validation = DataValidation(
        type="list",
        formula1='"连续型,分类型,0/1标签,自动识别"',
        allow_blank=True,
    )
    enabled_validation = DataValidation(
        type="list",
        formula1='"是,否"',
        allow_blank=True,
    )
    validation_end = max(200, last_row + 50)
    for validation in (
        role_validation,
        type_validation,
        enabled_validation,
    ):
        sheet.add_data_validation(validation)
    role_validation.add(f"A2:A{validation_end}")
    type_validation.add(f"D2:D{validation_end}")
    enabled_validation.add(f"E2:E{validation_end}")

    help_sheet = workbook.create_sheet("填写说明")
    help_sheet["A1"] = "因子映射表填写说明"
    help_sheet["A1"].font = Font(size=14, bold=True)
    help_lines = [
        "用途：说明工程数据文件夹顶层的源文件对应哪个因子；不会把表格数值当作因子。",
        "源文件名：只填所选数据文件夹顶层的实际文件名，不能包含路径。",
        "标准因子：在“标准因子代码”中选择或填写代码/中文名称；因子类型由系统固定。",
        "自定义因子：标准因子代码填 custom，标准因子名称填自定义名称（不超过 60 字），因子类型填 连续型 或 分类型。",
        "忽略文件：标准因子代码填 ignore，或将“是否启用”填“否”。",
        "黄色行表示待确认，橙色行表示重复映射；修改并保存本文件后，回到 QGIS 点击“重新读取”。",
        "核心因子：滑坡标签、高程、坡度必须同时具备；其余标准因子可缺失。",
        "灾害点：landslide_point.shp 是可选输入，不需要写进本映射表。",
    ]
    row = 3
    for line in help_lines:
        help_sheet.cell(row=row, column=1, value=line)
        help_sheet.cell(row=row, column=1).alignment = Alignment(
            wrap_text=True,
            vertical="center",
        )
        help_sheet.merge_cells(
            start_row=row,
            start_column=1,
            end_row=row,
            end_column=4,
        )
        help_sheet.row_dimensions[row].height = 28
        row += 1
    row += 1
    help_sheet.cell(row=row, column=1, value="标准因子代码参考")
    help_sheet.cell(row=row, column=1).font = Font(bold=True)
    row += 1
    reference_headers = [
        "标准因子代码",
        "标准因子名称",
        "因子类型",
        "是否核心",
    ]
    for column, header in enumerate(reference_headers, start=1):
        cell = help_sheet.cell(row=row, column=column, value=header)
        cell.fill = header_fill
        cell.font = header_font
    row += 1
    for role in STANDARD_ROLE_FILES:
        help_sheet.cell(row=row, column=1, value=role)
        help_sheet.cell(
            row=row,
            column=2,
            value=STANDARD_ROLE_LABELS[role],
        )
        help_sheet.cell(
            row=row,
            column=3,
            value=_mapping_type_label(role),
        )
        help_sheet.cell(
            row=row,
            column=4,
            value="是" if role in CORE_ROLES else "否",
        )
        row += 1
    help_sheet.cell(row=row, column=1, value="custom")
    help_sheet.cell(row=row, column=2, value="填写自定义因子名称")
    help_sheet.cell(row=row, column=3, value="连续型/分类型")
    help_sheet.cell(row=row, column=4, value="否")
    row += 1
    help_sheet.cell(row=row, column=1, value="ignore")
    help_sheet.cell(row=row, column=2, value="不参与建模")
    help_sheet.cell(row=row, column=4, value="否")
    help_sheet.column_dimensions["A"].width = 28
    help_sheet.column_dimensions["B"].width = 24
    help_sheet.column_dimensions["C"].width = 18
    help_sheet.column_dimensions["D"].width = 14

    summary_sheet = workbook.create_sheet("检查摘要")
    summary_sheet["A1"] = "映射表生成摘要"
    summary_sheet["A1"].font = Font(size=14, bold=True)
    missing_core = list(
        scan_result.get("missing_core_role_labels") or []
    )
    core_status = (
        "已齐全（滑坡标签、高程、坡度）"
        if not missing_core
        else "缺少：" + "、".join(missing_core)
    )
    pending_names = sorted(
        {
            str(item.get("name") or "")
            for item in pending_items
            if item.get("name")
        }
    )
    skipped_rows = (
        (scan_result.get("excel_mapping") or {}).get("skipped_rows") or []
    )
    summary_rows = [
        ("数据文件夹", str(source_dir or scan_result.get("source_dir") or "")),
        ("生成时间", datetime.now().strftime("%Y-%m-%d %H:%M:%S")),
        ("核心因子", core_status),
        ("标准因子文件", str(len(standard_items))),
        ("自定义因子文件", str(len(custom_items))),
        ("已忽略文件", str(len(ignored_items))),
        ("待处理文件", str(len(pending_items))),
        (
            "待处理清单",
            "、".join(pending_names) if pending_names else "无",
        ),
        ("已跳过映射行", str(len(skipped_rows))),
        (
            "说明",
            "本页为生成时快照；修改“因子映射”并保存后，回到 QGIS 点击“重新读取”。",
        ),
    ]
    for row_index, (key, value) in enumerate(summary_rows, start=3):
        summary_sheet.cell(row=row_index, column=1, value=key).font = Font(
            bold=True
        )
        summary_sheet.cell(row=row_index, column=2, value=value)
    summary_sheet.column_dimensions["A"].width = 16
    summary_sheet.column_dimensions["B"].width = 72

    temporary = target.with_name(
        f".{target.stem}.{uuid.uuid4().hex}.tmp.xlsx"
    )
    try:
        workbook.save(temporary)
    except OSError as error:
        raise RuntimeError(
            f"无法生成因子映射表：{target}\n{error}"
        ) from error
    finally:
        workbook.close()
    try:
        os.replace(temporary, target)
    except OSError as error:
        try:
            temporary.unlink()
        except OSError:
            pass
        raise RuntimeError(
            "无法写入因子映射表，可能正被 Excel 打开：\n"
            f"{target}"
        ) from error
    return {
        "path": str(target),
        "files": len(files),
        "pending": len(pending_items),
        "ignored": len(ignored_items),
        "custom": len(custom_items),
    }


def ensure_factor_mapping_workbook(
    source_dir: str | Path,
    mapping_path: str | Path,
    *,
    template_path: str | Path | None = None,
    overwrite: bool = False,
) -> dict:
    """Reuse one project mapping or generate a draft from current files."""
    source_root = Path(source_dir).expanduser().resolve()
    target = Path(mapping_path).expanduser().resolve()
    if not source_root.is_dir():
        raise FileNotFoundError(f"数据文件夹不存在：{source_root}")

    if target.is_file() and not overwrite:
        result = scan_data_folder(
            source_root,
            mapping_path=target,
        )
        result.update(
            {
                "mapping_generated": False,
                "mapping_path": str(target),
                "mapping_origin": "existing_project_mapping",
            }
        )
        return result

    template: Path | None = None
    if template_path is not None and str(template_path).strip():
        template = Path(template_path).expanduser().resolve()
        if not template.is_file():
            raise FileNotFoundError(
                f"所选 Excel 映射表不存在：{template}"
            )
        initial = scan_data_folder(
            source_root,
            mapping_path=template,
        )
        origin = "generated_from_template"
    else:
        initial = scan_data_folder(
            source_root,
            exclude_mapping_path=target if overwrite else None,
        )
        origin = (
            "generated_from_source_excel"
            if initial.get("has_excel_mapping")
            else "generated_from_folder"
        )
    write_factor_mapping_workbook(
        target,
        initial,
        source_dir=source_root,
    )
    result = scan_data_folder(
        source_root,
        mapping_path=target,
    )
    result.update(
        {
            "mapping_generated": True,
            "mapping_path": str(target),
            "mapping_origin": origin,
        }
    )
    return result


def _read_shapefile_crs(path: Path):
    from rasterio.crs import CRS

    for suffix in (".prj", ".qpj"):
        candidate = path.with_suffix(suffix)
        if not candidate.is_file():
            continue
        raw = candidate.read_bytes()
        text = None
        for encoding in ("utf-8-sig", "gb18030", "latin-1"):
            try:
                text = raw.decode(encoding).strip().strip("\x00")
                break
            except UnicodeDecodeError:
                continue
        if text:
            try:
                return CRS.from_wkt(text)
            except Exception:
                try:
                    return CRS.from_user_input(text)
                except Exception:
                    continue
    raise ValueError(
        f"滑坡标签 Shapefile 缺少可读取的坐标系文件：{path}"
    )


def _close_ring(ring: list[list[float]]) -> list[list[float]]:
    if ring and ring[0] != ring[-1]:
        return [*ring, list(ring[0])]
    return ring


def _ring_area(ring: list[list[float]]) -> float:
    if len(ring) < 3:
        return 0.0
    coordinates = _close_ring(ring)
    return abs(
        sum(
            x1 * y2 - x2 * y1
            for (x1, y1), (x2, y2) in zip(
                coordinates,
                coordinates[1:],
            )
        )
    ) / 2.0


def _point_in_ring(point: list[float], ring: list[list[float]]) -> bool:
    x, y = point
    inside = False
    coordinates = _close_ring(ring)
    for (x1, y1), (x2, y2) in zip(coordinates, coordinates[1:]):
        if (y1 > y) != (y2 > y):
            intersection = (x2 - x1) * (y - y1) / (y2 - y1) + x1
            if x < intersection:
                inside = not inside
    return inside


def _polygon_geometry(parts: list[list[list[float]]]) -> dict:
    rings = [_close_ring(ring) for ring in parts if len(ring) >= 3]
    if not rings:
        raise ValueError("滑坡标签 Shapefile 中存在空多边形")
    ordered = sorted(rings, key=_ring_area, reverse=True)
    polygons: list[dict] = []
    for ring in ordered:
        area = _ring_area(ring)
        containing = [
            polygon
            for polygon in polygons
            if _ring_area(polygon["outer"]) > area
            and _point_in_ring(ring[0], polygon["outer"])
        ]
        if containing:
            parent = min(
                containing,
                key=lambda item: _ring_area(item["outer"]),
            )
            parent["holes"].append(ring)
        else:
            polygons.append({"outer": ring, "holes": []})
    coordinates = [
        [polygon["outer"], *polygon["holes"]]
        for polygon in polygons
    ]
    if len(coordinates) == 1:
        return {"type": "Polygon", "coordinates": coordinates[0]}
    return {"type": "MultiPolygon", "coordinates": coordinates}


def _read_shapefile_geometries(path: Path) -> list[dict]:
    data = path.read_bytes()
    if len(data) < 100:
        raise ValueError(f"滑坡标签 Shapefile 文件不完整：{path}")
    declared_words = struct.unpack(">i", data[24:28])[0]
    end = min(len(data), max(100, declared_words * 2))
    offset = 100
    geometries: list[dict] = []
    while offset + 8 <= end:
        _record_number, content_words = struct.unpack(
            ">ii",
            data[offset : offset + 8],
        )
        offset += 8
        content_end = offset + content_words * 2
        if content_words < 2 or content_end > len(data):
            raise ValueError(f"滑坡标签 Shapefile 记录损坏：{path}")
        content = data[offset:content_end]
        offset = content_end
        shape_type = struct.unpack("<i", content[:4])[0]
        if shape_type == 0:
            continue
        if shape_type in {1, 11, 21}:
            x, y = struct.unpack("<dd", content[4:20])
            geometries.append(
                {"type": "Point", "coordinates": [x, y]}
            )
            continue
        if shape_type in {8, 18, 28}:
            count = struct.unpack("<i", content[36:40])[0]
            points = [
                [x, y]
                for x, y in (
                    struct.unpack("<dd", content[position : position + 16])
                    for position in range(40, 40 + count * 16, 16)
                )
            ]
            geometries.append(
                {"type": "MultiPoint", "coordinates": points}
            )
            continue
        if shape_type in {
            3,
            5,
            13,
            15,
            23,
            25,
        }:
            part_count, point_count = struct.unpack(
                "<ii",
                content[36:44],
            )
            parts = list(
                struct.unpack(
                    f"<{part_count}i",
                    content[44 : 44 + part_count * 4],
                )
            )
            points_start = 44 + part_count * 4
            points = [
                [x, y]
                for x, y in (
                    struct.unpack(
                        "<dd",
                        content[position : position + 16],
                    )
                    for position in range(
                        points_start,
                        points_start + point_count * 16,
                        16,
                    )
                )
            ]
            part_points = []
            for index, start in enumerate(parts):
                stop = (
                    parts[index + 1]
                    if index + 1 < len(parts)
                    else point_count
                )
                part_points.append(points[start:stop])
            if shape_type in {3, 13, 23}:
                if len(part_points) == 1:
                    geometries.append(
                        {
                            "type": "LineString",
                            "coordinates": part_points[0],
                        }
                    )
                else:
                    geometries.append(
                        {
                            "type": "MultiLineString",
                            "coordinates": part_points,
                        }
                    )
            else:
                geometries.append(_polygon_geometry(part_points))
            continue
        raise ValueError(
            f"不支持的滑坡标签 Shapefile 要素类型 {shape_type}：{path}"
        )
    if not geometries:
        raise ValueError(f"滑坡标签 Shapefile 中没有有效要素：{path}")
    return geometries


def rasterize_label_shapefile(
    shapefile_path: str | Path,
    reference: dict,
) -> tuple[np.ndarray, dict]:
    """Rasterize a landslide label shapefile onto the reference grid."""
    from rasterio.features import rasterize
    from rasterio.warp import transform_geom

    path = Path(shapefile_path).expanduser().resolve()
    if not path.is_file():
        raise FileNotFoundError(f"滑坡标签 Shapefile 不存在：{path}")
    source_crs = _read_shapefile_crs(path)
    geometries = _read_shapefile_geometries(path)
    if not reference.get("crs"):
        raise ValueError("目标网格缺少坐标系，不能栅格化滑坡标签 Shapefile")
    transformed_types = []
    shapes = []
    for geometry in geometries:
        transformed = transform_geom(
            source_crs,
            reference["crs"],
            geometry,
            precision=-1,
        )
        transformed_types.append(transformed["type"])
        shapes.append((transformed, 1))
    raster = rasterize(
        shapes=shapes,
        out_shape=(reference["height"], reference["width"]),
        transform=reference["transform"],
        fill=0,
        all_touched=True,
        dtype="uint8",
    )
    positive_count = int((raster == 1).sum())
    negative_count = int((raster == 0).sum())
    if positive_count == 0:
        raise ValueError(
            "滑坡标签 Shapefile 在目标网格范围内没有栅格化出滑坡像元"
        )
    if negative_count == 0:
        raise ValueError(
            "滑坡标签 Shapefile 覆盖了整个目标网格，缺少非滑坡像元"
        )
    return raster, {
        "source_crs": source_crs.to_string(),
        "feature_count": len(geometries),
        "geometry_types": sorted(set(transformed_types)),
        "rasterization": "all_touched_mask_1",
        "positive_pixels": positive_count,
        "negative_pixels": negative_count,
    }
