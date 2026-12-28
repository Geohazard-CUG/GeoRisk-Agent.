from __future__ import annotations

import argparse
import json
import math
import os
import struct
import sys
from collections import OrderedDict
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any

from docx import Document
from docx.enum.text import WD_ALIGN_PARAGRAPH
from docx.oxml import OxmlElement
from docx.oxml.ns import qn
from docx.shared import Cm, Pt

from . import state_db


BRIEF_FILENAME = "地质灾害风险简报.docx"
BRIEF_PAYLOAD_FILENAME = "risk_brief_payload.json"
RISK_GRADES = ("风险很大", "风险大", "风险较大", "风险较小")
GRADE_COLORS = ("#D73027", "#FC8D59", "#FFFFBF", "#1A9850")
CLASS_COLORS = ("#1A9850", "#91CF60", "#FFFFBF", "#FC8D59", "#D73027")

CLASS_NAMES = {
    1: "极低易发性",
    2: "低易发性",
    3: "中易发性",
    4: "高易发性",
    5: "极高易发性",
}

DEFAULT_ISSUER_SUFFIXES = ("规划和自然资源局", "气象局")


def _configure_proj_env() -> None:
    import rasterio

    proj_data = Path(rasterio.__file__).resolve().parent / "proj_data"
    if (proj_data / "proj.db").exists():
        os.environ["PROJ_LIB"] = str(proj_data)
        os.environ["PROJ_DATA"] = str(proj_data)


def _read_json(path: Path) -> dict[str, Any]:
    try:
        payload = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError):
        return {}
    return payload if isinstance(payload, dict) else {}


def _resolve_project_root(output_root: Path) -> Path:
    if output_root.parent.name == "output":
        return output_root.parent.parent
    for candidate in output_root.parents:
        if (
            (candidate / "agent.py").is_file()
            and (candidate / "src" / "landslide_ai_agent").is_dir()
        ):
            return candidate
    return output_root.parent


def _format_local_time(value: Any) -> str | None:
    if not value:
        return None
    text = str(value).strip()
    if not text:
        return None
    try:
        parsed = datetime.fromisoformat(text.replace("Z", "+00:00"))
    except ValueError:
        return None
    if parsed.tzinfo is None:
        parsed = parsed.replace(tzinfo=timezone.utc)
    local = parsed.astimezone(timezone(timedelta(hours=8)))
    return local.strftime("%Y年%m月%d日%H时%M分")


def _build_time_range(
    workflow: dict[str, Any],
    prediction: dict[str, Any],
) -> tuple[str, dict[str, Any]]:
    start_raw = workflow.get("started_at_utc") or prediction.get(
        "created_at_utc"
    )
    end_raw = (
        workflow.get("completed_at_utc")
        or prediction.get("created_at_utc")
        or start_raw
    )
    if not start_raw and prediction.get("created_at_utc"):
        start_raw = prediction.get("created_at_utc")
    if not start_raw and end_raw:
        start_raw = end_raw
    start_text = _format_local_time(start_raw)
    end_text = _format_local_time(end_raw)
    if start_text and end_text:
        if start_text == end_text:
            text = f"（{start_text}）"
        else:
            text = f"（{start_text}—{end_text}）"
    elif start_text or end_text:
        text = f"（{start_text or end_text}）"
    else:
        text = "（分析时间未记录）"
    return text, {
        "start_utc": start_raw,
        "end_utc": end_raw,
        "start_display": start_text,
        "end_display": end_text,
        "text": text,
    }


def _latest_map_image(output_root: Path) -> Path | None:
    preferred = (
        output_root / "reports" / "信息量法专题图.jpg",
        output_root / "reports" / "report_map.jpg",
        output_root / "reports" / "report_map.png",
    )
    for path in preferred:
        if path.is_file():
            return path
    maps_dir = output_root / "qgis_maps"
    for pattern in ("*.png", "*.jpg", "*.jpeg"):
        candidates = sorted(
            maps_dir.glob(pattern),
            key=lambda path: path.stat().st_mtime,
            reverse=True,
        )
        if candidates:
            return candidates[0]
    return None


# ----------------------------------------------------------------------
# lightweight shapefile / GeoJSON readers (no external geo packages)
# ----------------------------------------------------------------------
def _dbf_encoding(dbf_path: Path) -> str:
    cpg_path = dbf_path.with_suffix(".cpg")
    if not cpg_path.is_file():
        return "utf-8"
    try:
        label = cpg_path.read_text(
            encoding="ascii",
            errors="replace",
        ).strip().lower()
    except OSError:
        return "utf-8"
    if any(token in label for token in ("936", "gbk", "gb2312", "gb18030")):
        return "gbk"
    if any(token in label for token in ("65001", "utf-8", "utf8")):
        return "utf-8"
    return "utf-8"


def _read_dbf(dbf_path: Path) -> tuple[list[str], list[dict[str, Any]]]:
    data = dbf_path.read_bytes()
    if len(data) < 32:
        raise ValueError(f"DBF 文件头不完整：{dbf_path}")
    num_records, header_len, record_len = struct.unpack("<IHH", data[4:12])
    fields: list[tuple[str, str, int, int]] = []
    offset = 32
    while offset + 32 <= header_len and data[offset] != 0x0D:
        name = (
            data[offset : offset + 11]
            .split(b"\x00", 1)[0]
            .decode("ascii", errors="replace")
            .strip()
            .lower()
        )
        field_type = chr(data[offset + 11])
        length = data[offset + 16]
        decimals = data[offset + 17]
        fields.append((name, field_type, length, decimals))
        offset += 32
    encoding = _dbf_encoding(dbf_path)
    records: list[dict[str, Any]] = []
    position = header_len
    for _index in range(num_records):
        if position + record_len > len(data):
            break
        record = data[position : position + record_len]
        position += record_len
        if record[:1] == b"*":
            records.append({})
            continue
        cursor = 1
        row: dict[str, Any] = {}
        for name, field_type, length, decimals in fields:
            raw = record[cursor : cursor + length]
            cursor += length
            value: Any
            if field_type == "C":
                try:
                    text = raw.decode(encoding)
                except (UnicodeDecodeError, LookupError):
                    text = raw.decode("gbk", errors="replace")
                value = text.replace("\x00", "").strip()
            elif field_type in ("N", "F"):
                text = (
                    raw.decode("ascii", errors="ignore")
                    .replace("\x00", "")
                    .strip()
                )
                if not text:
                    value = None
                elif field_type == "N" and decimals == 0 and "." not in text:
                    try:
                        value = int(text)
                    except ValueError:
                        value = None
                else:
                    try:
                        value = float(text)
                    except ValueError:
                        value = None
            elif field_type == "I":
                try:
                    value = struct.unpack("<i", raw[:4])[0]
                except struct.error:
                    value = None
            else:
                try:
                    value = raw.decode(encoding).replace("\x00", "").strip()
                except (UnicodeDecodeError, LookupError):
                    value = (
                        raw.decode("gbk", errors="replace")
                        .replace("\x00", "")
                        .strip()
                    )
                if isinstance(value, str) and not value:
                    value = None
            row[name] = value
        records.append(row)
    return [item[0] for item in fields], records


def _read_shp_geometries(shp_path: Path) -> list[dict[str, Any] | None]:
    import numpy as np

    data = shp_path.read_bytes()
    if len(data) < 100:
        raise ValueError(f"SHP 文件头不完整：{shp_path}")
    position = 100
    geometries: list[dict[str, Any] | None] = []
    while position + 8 <= len(data):
        _record_number, content_words = struct.unpack(
            ">II",
            data[position : position + 8],
        )
        position += 8
        content = data[position : position + content_words * 2]
        position += content_words * 2
        if len(content) < 4:
            geometries.append(None)
            continue
        shape_type = struct.unpack("<i", content[:4])[0]
        if shape_type == 0:
            geometries.append(None)
            continue
        if shape_type not in (5, 15, 25):
            raise ValueError(
                f"仅支持面状 Shapefile，当前几何类型为 {shape_type}：{shp_path}"
            )
        if len(content) < 44:
            geometries.append(None)
            continue
        num_parts, num_points = struct.unpack("<ii", content[36:44])
        if num_parts <= 0 or num_points <= 0:
            geometries.append(None)
            continue
        parts = list(
            struct.unpack(
                f"<{num_parts}i",
                content[44 : 44 + 4 * num_parts],
            )
        )
        points_offset = 44 + 4 * num_parts
        points = np.frombuffer(
            content,
            dtype="<f8",
            count=num_points * 2,
            offset=points_offset,
        ).reshape(-1, 2)
        rings: list[list[list[float]]] = []
        current: list[list[list[float]]] | None = None
        for index, start in enumerate(parts):
            end = (
                parts[index + 1]
                if index + 1 < len(parts)
                else num_points
            )
            ring = points[start:end]
            if len(ring) < 4:
                continue
            xs = ring[:, 0]
            ys = ring[:, 1]
            signed_area = 0.5 * float(
                np.sum(xs[:-1] * ys[1:] - xs[1:] * ys[:-1])
            )
            coords = [
                [float(x), float(y)]
                for x, y in ring
            ]
            if coords[0] != coords[-1]:
                coords.append(list(coords[0]))
            if signed_area <= 0:
                current = [coords]
                rings.append(current)
            else:
                if current is None:
                    current = [coords]
                    rings.append(current)
                else:
                    current.append(coords)
        if not rings:
            geometries.append(None)
        elif len(rings) == 1:
            geometries.append(
                {"type": "Polygon", "coordinates": rings[0]}
            )
        else:
            geometries.append(
                {"type": "MultiPolygon", "coordinates": rings}
            )
    return geometries


def _read_geojson(
    path: Path,
) -> tuple[list[str], list[dict[str, Any]], list[dict[str, Any] | None]]:
    payload = json.loads(path.read_text(encoding="utf-8"))
    features = payload.get("features") or []
    records: list[dict[str, Any]] = []
    geometries: list[dict[str, Any] | None] = []
    fields: list[str] = []
    for feature in features:
        properties = feature.get("properties") or {}
        row = {}
        for key, value in properties.items():
            lowered = str(key).strip().lower()
            row[lowered] = value
            if lowered not in fields:
                fields.append(lowered)
        records.append(row)
        geometries.append(feature.get("geometry"))
    return fields, records, geometries


def _load_admin_layer(
    path: Path,
) -> tuple[list[str], list[dict[str, Any]], list[dict[str, Any] | None]]:
    suffix = path.suffix.lower()
    if suffix == ".shp":
        shp_path = path
        dbf_path = path.with_suffix(".dbf")
        if not dbf_path.is_file():
            raise FileNotFoundError(f"缺少 DBF 属性文件：{dbf_path}")
        fields, records = _read_dbf(dbf_path)
        geometries = _read_shp_geometries(shp_path)
        return fields, records, geometries
    if suffix == ".geojson":
        return _read_geojson(path)
    raise ValueError(
        f"风险简报表层当前支持 .shp 与 .geojson 面矢量：{path}"
    )


def _source_crs_for_admin(path: Path):
    from rasterio.crs import CRS

    if path.suffix.lower() == ".geojson":
        return CRS.from_epsg(4326)
    prj_path = path.with_suffix(".prj")
    if not prj_path.is_file():
        return None
    try:
        text = prj_path.read_text(encoding="utf-8", errors="replace")
        return CRS.from_wkt(text)
    except Exception:
        return None


# ----------------------------------------------------------------------
# zoning / statistics
# ----------------------------------------------------------------------
def _risk_grade_index(class_value: int) -> int | None:
    if class_value >= 5:
        return 0
    if class_value == 4:
        return 1
    if class_value == 3:
        return 2
    if class_value >= 1:
        return 3
    return None


def _pick_name_field(
    fields: list[str],
    records: list[dict[str, Any]],
) -> str | None:
    preferred = (
        "xzmc",
        "township",
        "town_name",
        "town",
        "xiangzhen",
        "xzqmc",
        "乡镇",
        "乡镇名",
        "name",
        "mc",
        "行政单元",
        "unit_name",
        "qxmc",
    )
    available = [field for field in preferred if field in fields]
    available.extend(
        field for field in fields if field not in available
    )
    fallback = None
    for field in available:
        values = [
            str(row.get(field)).strip()
            for row in records
            if row.get(field) not in (None, "")
        ]
        if not values:
            continue
        unique = set(values)
        if len(unique) > 1 or len(records) <= 1:
            return field
        if fallback is None:
            fallback = field
    return fallback


def _pick_region_field(
    fields: list[str],
    records: list[dict[str, Any]],
) -> str | None:
    for field in ("qxmc", "county", "county_name", "县", "区县", "city"):
        if field not in fields:
            continue
        values = [
            str(row.get(field)).strip()
            for row in records
            if row.get(field) not in (None, "")
        ]
        if values:
            return values[0]
    return None


def _unit_label_for_admin(path: Path, grouped: bool) -> str:
    name = path.name.lower()
    if "xiepodanyuan" in name or "斜坡单元" in str(path):
        return "斜坡单元"
    if grouped:
        return "评价单元"
    return "乡镇"


def _whole_area_lines(
    region_name: str,
    classification: dict[str, Any],
    raster_class_areas: dict[int, float],
) -> tuple[list[str], dict[str, Any]]:
    area_km2 = classification.get("area_km2") or {}
    fractions = classification.get("actual_fractions") or {}
    grade_areas = [0.0, 0.0, 0.0, 0.0]
    grade_fractions = [0.0, 0.0, 0.0, 0.0]
    for class_id in range(1, 6):
        grade = _risk_grade_index(class_id)
        if grade is None:
            continue
        area_value = area_km2.get(str(class_id))
        if area_value is None:
            area_value = raster_class_areas.get(class_id, 0.0)
        grade_areas[grade] += float(area_value or 0.0)
        fraction_value = fractions.get(str(class_id))
        if fraction_value is not None:
            grade_fractions[grade] += float(fraction_value or 0.0)
    total_area = sum(grade_areas)
    if sum(grade_fractions) <= 0 and total_area > 0:
        grade_fractions = [value / total_area for value in grade_areas]
    parts = []
    for grade, label in enumerate(RISK_GRADES):
        parts.append(
            f"{label}（{grade_areas[grade]:.2f}平方公里，"
            f"占比{grade_fractions[grade] * 100:.1f}%）"
        )
    line = f"{region_name}（全区）：" + "，".join(parts) + "。"
    totals = {
        "mode": "whole_area",
        "grade_areas_km2": {
            label: round(grade_areas[index], 4)
            for index, label in enumerate(RISK_GRADES)
        },
        "grade_fractions": {
            label: round(grade_fractions[index], 6)
            for index, label in enumerate(RISK_GRADES)
        },
        "total_area_km2": round(total_area, 4),
    }
    return [line], totals


def _analyze_admin_units(
    output_root: Path,
    class_raster: Path,
    admin_path: Path,
    region_name: str,
) -> dict[str, Any]:
    """Classify admin / slope-unit polygons using the class raster."""
    import numpy as np
    import rasterio
    from rasterio.crs import CRS
    from rasterio.features import rasterize
    from rasterio.warp import transform_geom

    _configure_proj_env()
    fields, records, geometries = _load_admin_layer(admin_path)
    if not geometries:
        raise ValueError(f"边界矢量没有可用面要素：{admin_path}")
    name_field = _pick_name_field(fields, records)
    region_field_value = _pick_region_field(fields, records)
    names: list[str] = []
    valid_indices: list[int] = []
    for index, geometry in enumerate(geometries):
        if not geometry:
            continue
        row = records[index] if index < len(records) else {}
        if name_field:
            raw_name = row.get(name_field)
            name = (
                str(raw_name).strip()
                if raw_name not in (None, "")
                else f"单元{index + 1}"
            )
        else:
            name = f"单元{index + 1}"
        names.append(name)
        valid_indices.append(index)
    if not valid_indices:
        raise ValueError(f"边界矢量没有有效面要素：{admin_path}")

    with rasterio.open(class_raster) as dataset:
        array = dataset.read(1)
        transform = dataset.transform
        destination_crs = dataset.crs
        shape = (dataset.height, dataset.width)

    source_crs = _source_crs_for_admin(admin_path)
    transformed: list[dict[str, Any]] = []
    for index in valid_indices:
        geometry = geometries[index]
        if source_crs is None or destination_crs is None:
            transformed.append(geometry)
            continue
        try:
            if source_crs != destination_crs:
                geometry = transform_geom(
                    source_crs,
                    destination_crs,
                    geometry,
                )
            transformed.append(geometry)
        except Exception:
            transformed.append(None)

    shapes = [
        (geometry, position + 1)
        for position, geometry in enumerate(transformed)
        if geometry is not None
    ]
    if not shapes:
        raise ValueError("边界矢量无法转换到栅格坐标系")
    labels = rasterize(
        shapes,
        out_shape=shape,
        transform=transform,
        fill=0,
        all_touched=True,
        dtype="int32",
    )
    valid_pixels = (
        (labels > 0) & (array >= 1) & (array <= 5)
    )
    label_values = labels[valid_pixels].astype(np.int64)
    class_values = array[valid_pixels].astype(np.int64)
    count_table = np.zeros((len(valid_indices) + 1, 6), dtype=np.int64)
    if label_values.size:
        flat = label_values * 6 + class_values
        bincount = np.bincount(
            flat,
            minlength=(len(valid_indices) + 1) * 6,
        )
        count_table = bincount.reshape((len(valid_indices) + 1, 6))

    pixel_km2 = abs(float(transform.a) * float(transform.e)) / 1e6
    unit_records: list[dict[str, Any]] = []
    for position, unit_name in enumerate(names):
        row = count_table[position + 1, 1:6]
        total_pixels = int(row.sum())
        if total_pixels <= 0:
            continue
        max_count = int(row.max())
        # tie-break toward the higher susceptibility class
        dominant_class = (
            int(np.flatnonzero(row == max_count)[-1]) + 1
        )
        grade = _risk_grade_index(dominant_class)
        if grade is None:
            continue
        unit_records.append(
            {
                "name": unit_name,
                "grade": grade,
                "class_id": dominant_class,
                "area_km2": total_pixels * pixel_km2,
                "geometry": transformed[position],
            }
        )
    if not unit_records:
        raise ValueError("边界矢量未覆盖任何有效易发性像元")

    unique_names = {item["name"] for item in unit_records}
    grouped = (
        len(unit_records) > 1
        and len(unique_names) < len(unit_records)
    )
    unit_label = _unit_label_for_admin(admin_path, grouped)
    grades = {label: 0 for label in RISK_GRADES}
    for item in unit_records:
        grades[RISK_GRADES[item["grade"]]] += 1

    if grouped:
        groups: "OrderedDict[str, dict[str, Any]]" = OrderedDict()
        for unit in unit_records:
            unit_name = unit["name"]
            group = groups.setdefault(
                unit_name,
                {
                    "name": unit_name,
                    "counts": [0, 0, 0, 0],
                    "area_km2": 0.0,
                    "unit_count": 0,
                },
            )
            group["counts"][unit["grade"]] += 1
            group["area_km2"] += unit["area_km2"]
            group["unit_count"] += 1
        lines = []
        group_stats = []
        for group in groups.values():
            parts = [
                f"{RISK_GRADES[index]}（{group['counts'][index]}个{unit_label}）"
                for index in range(4)
            ]
            lines.append(f"{group['name']}：" + "，".join(parts) + "。")
            group_stats.append(
                {
                    "name": group["name"],
                    "unit_count": group["unit_count"],
                    "area_km2": round(group["area_km2"], 3),
                    "counts": {
                        RISK_GRADES[index]: group["counts"][index]
                        for index in range(4)
                    },
                }
            )
        mode = "grouped_units"
    else:
        parts = [
            f"{RISK_GRADES[index]}（{grades[RISK_GRADES[index]]}个{unit_label}）"
            for index in range(4)
        ]
        lines = [f"{region_name}：" + "，".join(parts) + "。"]
        group_stats = [
            {
                "name": unit["name"],
                "grade": RISK_GRADES[unit["grade"]],
                "area_km2": round(unit["area_km2"], 3),
            }
            for unit in unit_records
        ]
        mode = "unit_grades"

    return {
        "lines": lines,
        "mode": mode,
        "unit_label": unit_label,
        "group_stats": group_stats,
        "grade_counts": grades,
        "classified_unit_count": len(unit_records),
        "region_field_value": region_field_value,
        "name_field": name_field,
        "total_mapped_area_km2": round(
            sum(item["area_km2"] for item in unit_records),
            3,
        ),
        "units": unit_records,
        "grouped": grouped,
        "geographic": bool(
            destination_crs is not None and destination_crs.is_geographic
        ),
    }


# ----------------------------------------------------------------------
# map fallback
# ----------------------------------------------------------------------
def _render_fallback_map(
    class_raster: Path,
    output_path: Path,
    title: str,
) -> Path | None:
    try:
        import matplotlib

        matplotlib.use("Agg")
        import matplotlib.pyplot as plt
        from matplotlib.colors import ListedColormap
        from matplotlib.patches import Patch
        import numpy as np
        import rasterio

        _configure_proj_env()
        with rasterio.open(class_raster) as dataset:
            array = dataset.read(1)
        data = np.ma.masked_where(
            (array < 1) | (array > 5),
            array,
        )
        colors = [
            "#1A9850",
            "#91CF60",
            "#FFFFBF",
            "#FC8D59",
            "#D73027",
        ]
        cmap = ListedColormap(colors)
        from matplotlib import font_manager
        _cjk_pref = [
            "Hiragino Sans GB", "PingFang SC", "Noto Sans CJK SC", "Noto Sans SC",
            "Source Han Sans SC", "WenQuanYi Micro Hei", "WenQuanYi Zen Hei",
            "Microsoft YaHei", "SimHei", "Heiti SC", "STHeiti", "Songti SC",
            "Arial Unicode MS", "DejaVu Sans",
        ]
        _avail = {f.name for f in font_manager.fontManager.ttflist}
        _fonts = [n for n in _cjk_pref if n in _avail]
        if "DejaVu Sans" not in _fonts:
            _fonts.append("DejaVu Sans")
        plt.rcParams["font.family"] = "sans-serif"
        plt.rcParams["font.sans-serif"] = _fonts
        plt.rcParams["axes.unicode_minus"] = False
        figure, axis = plt.subplots(figsize=(10, 7.2), dpi=200)
        axis.imshow(data, cmap=cmap, vmin=0.5, vmax=5.5)
        axis.set_axis_off()
        axis.set_title(title, fontsize=16, pad=12)
        handles = [
            Patch(
                facecolor=colors[index],
                edgecolor="#555555",
                label=CLASS_NAMES[index + 1],
            )
            for index in range(5)
        ]
        axis.legend(
            handles=handles,
            loc="lower right",
            title="图例",
            frameon=False,
            fontsize=9,
        )
        output_path.parent.mkdir(parents=True, exist_ok=True)
        figure.tight_layout()
        figure.savefig(output_path, bbox_inches="tight")
        plt.close(figure)
        return output_path
    except Exception:
        return None


# ----------------------------------------------------------------------
# slope-unit map rendering
# ----------------------------------------------------------------------
def _iter_polygon_rings(geometry: Any):
    if not isinstance(geometry, dict):
        return
    geometry_type = geometry.get("type")
    coordinates = geometry.get("coordinates")
    if not coordinates:
        return
    if geometry_type == "Polygon":
        yield coordinates
    elif geometry_type == "MultiPolygon":
        for polygon in coordinates:
            yield polygon


def _geometry_bounds(
    geometry: Any,
) -> tuple[float, float, float, float] | None:
    min_x = min_y = float("inf")
    max_x = max_y = float("-inf")
    found = False
    for rings in _iter_polygon_rings(geometry):
        for ring in rings:
            for point in ring:
                if len(point) < 2:
                    continue
                x = float(point[0])
                y = float(point[1])
                if not (math.isfinite(x) and math.isfinite(y)):
                    continue
                min_x = min(min_x, x)
                min_y = min(min_y, y)
                max_x = max(max_x, x)
                max_y = max(max_y, y)
                found = True
    if not found:
        return None
    return min_x, min_y, max_x, max_y


def _polygon_path(rings: list[Any]):
    from matplotlib.path import Path as MplPath

    vertices: list[tuple[float, float]] = []
    codes: list[int] = []
    for ring in rings:
        if len(ring) < 4:
            continue
        points = [
            (float(point[0]), float(point[1]))
            for point in ring
            if len(point) >= 2
        ]
        if len(points) < 4:
            continue
        if points[0] != points[-1]:
            points.append(points[0])
        vertices.extend(points)
        codes.append(MplPath.MOVETO)
        codes.extend([MplPath.LINETO] * (len(points) - 2))
        codes.append(MplPath.CLOSEPOLY)
    if not vertices:
        return None
    return MplPath(vertices, codes)


def _nice_scale_km(width_m: float) -> int:
    target = max(width_m * 0.15, 1.0)
    for candidate in (1, 2, 5, 10, 20, 50, 100, 200, 500, 1000):
        if candidate * 1000 >= target:
            return candidate
    return 1000


def _add_scale_bar(
    axis,
    bounds: tuple[float, float, float, float],
    geographic: bool,
) -> None:
    from matplotlib.patches import Rectangle

    min_x, min_y, max_x, max_y = bounds
    width = max_x - min_x
    height = max_y - min_y
    if width <= 0 or height <= 0:
        return
    if geographic:
        mean_lat = (min_y + max_y) / 2.0
        meters_per_degree = 111320.0 * max(
            math.cos(math.radians(mean_lat)),
            0.05,
        )
    else:
        meters_per_degree = 1.0
    width_m = width * meters_per_degree
    length_km = _nice_scale_km(width_m)
    length_data = length_km * 1000.0 / meters_per_degree
    x0 = min_x + width * 0.04
    y0 = min_y + height * 0.06
    bar_height = height * 0.012
    half = length_data / 2.0
    axis.add_patch(
        Rectangle(
            (x0, y0),
            half,
            bar_height,
            facecolor="#222222",
            edgecolor="#222222",
            linewidth=0.6,
            zorder=15,
        )
    )
    axis.add_patch(
        Rectangle(
            (x0 + half, y0),
            half,
            bar_height,
            facecolor="#FFFFFF",
            edgecolor="#222222",
            linewidth=0.6,
            zorder=15,
        )
    )
    axis.text(
        x0 + length_data / 2.0,
        y0 + bar_height * 1.8,
        f"{length_km} km",
        ha="center",
        va="bottom",
        fontsize=8,
        color="#222222",
        zorder=16,
    )


def _render_unit_map(
    units: list[dict[str, Any]],
    output_path: Path,
    *,
    region_name: str,
    unit_label: str | None,
    grouped: bool,
    geographic: bool,
) -> Path | None:
    """Render the configured slope-unit/admin polygons by susceptibility."""
    try:
        import matplotlib

        matplotlib.use("Agg")
        import matplotlib.pyplot as plt
        from collections import defaultdict
        from matplotlib import patheffects
        from matplotlib.collections import PatchCollection
        from matplotlib.patches import Patch, PathPatch

        from matplotlib import font_manager
        _cjk_pref = [
            "Hiragino Sans GB", "PingFang SC", "Noto Sans CJK SC", "Noto Sans SC",
            "Source Han Sans SC", "WenQuanYi Micro Hei", "WenQuanYi Zen Hei",
            "Microsoft YaHei", "SimHei", "Heiti SC", "STHeiti", "Songti SC",
            "Arial Unicode MS", "DejaVu Sans",
        ]
        _avail = {f.name for f in font_manager.fontManager.ttflist}
        _fonts = [n for n in _cjk_pref if n in _avail]
        if "DejaVu Sans" not in _fonts:
            _fonts.append("DejaVu Sans")
        plt.rcParams["font.family"] = "sans-serif"
        plt.rcParams["font.sans-serif"] = _fonts
        plt.rcParams["axes.unicode_minus"] = False
        figure, axis = plt.subplots(figsize=(10.4, 7.6), dpi=200)
        figure.subplots_adjust(
            left=0.02,
            right=0.79,
            top=0.98,
            bottom=0.04,
        )
        patches = []
        colors = []
        bounds_list = []
        for unit in units:
            geometry = unit.get("geometry")
            if not geometry:
                continue
            bounds = _geometry_bounds(geometry)
            if bounds is None:
                continue
            bounds_list.append(bounds)
            class_id = int(unit.get("class_id") or 3)
            color = CLASS_COLORS[max(0, min(4, class_id - 1))]
            for rings in _iter_polygon_rings(geometry):
                path = _polygon_path(rings)
                if path is None:
                    continue
                patches.append(PathPatch(path))
                colors.append(color)
        if not patches or not bounds_list:
            plt.close(figure)
            return None
        collection = PatchCollection(
            patches,
            facecolor=colors,
            edgecolor="#6B6B6B",
            linewidth=0.18,
            antialiased=True,
            zorder=2,
        )
        axis.add_collection(collection)
        min_x = min(item[0] for item in bounds_list)
        min_y = min(item[1] for item in bounds_list)
        max_x = max(item[2] for item in bounds_list)
        max_y = max(item[3] for item in bounds_list)
        width = max_x - min_x
        height = max_y - min_y
        pad_x = width * 0.03 if width > 0 else 1.0
        pad_y = height * 0.03 if height > 0 else 1.0
        axis.set_xlim(min_x - pad_x, max_x + pad_x)
        axis.set_ylim(min_y - pad_y, max_y + pad_y)
        if geographic:
            mean_lat = (min_y + max_y) / 2.0
            axis.set_aspect(
                1.0 / max(math.cos(math.radians(mean_lat)), 0.05)
            )
        else:
            axis.set_aspect("equal")
        axis.set_axis_off()
        if grouped:
            group_points: dict[str, list[tuple[float, float]]] = (
                defaultdict(list)
            )
            for unit in units:
                geometry = unit.get("geometry")
                if not geometry:
                    continue
                bounds = _geometry_bounds(geometry)
                if bounds is None:
                    continue
                group_points[str(unit.get("name") or "")].append(
                    (
                        (bounds[0] + bounds[2]) / 2.0,
                        (bounds[1] + bounds[3]) / 2.0,
                    )
                )
            for name, points in group_points.items():
                if not name or not points:
                    continue
                center_x = sum(point[0] for point in points) / len(points)
                center_y = sum(point[1] for point in points) / len(points)
                axis.text(
                    center_x,
                    center_y,
                    name,
                    fontsize=7.2,
                    ha="center",
                    va="center",
                    color="#222222",
                    zorder=12,
                    path_effects=[
                        patheffects.withStroke(
                            linewidth=2.4,
                            foreground="white",
                        )
                    ],
                )
        handles = [
            Patch(
                facecolor=CLASS_COLORS[index],
                edgecolor="#6B6B6B",
                label=CLASS_NAMES[index + 1],
            )
            for index in range(5)
        ]
        axis.legend(
            handles=handles,
            loc="center left",
            bbox_to_anchor=(1.01, 0.5),
            frameon=False,
            fontsize=9,
            title="易发性等级",
            title_fontsize=10,
        )
        axis.annotate(
            "",
            xy=(0.97, 0.97),
            xytext=(0.97, 0.88),
            xycoords="axes fraction",
            arrowprops={
                "facecolor": "#222222",
                "edgecolor": "#222222",
                "width": 2.5,
                "headwidth": 9,
                "headlength": 10,
            },
            zorder=20,
        )
        axis.text(
            0.97,
            0.985,
            "N",
            transform=axis.transAxes,
            ha="center",
            va="bottom",
            fontsize=10,
            fontweight="bold",
            color="#222222",
            zorder=21,
        )
        map_title = f"{region_name}{unit_label or ''}易发性"
        axis.text(
            0.01,
            0.995,
            map_title,
            transform=axis.transAxes,
            ha="left",
            va="top",
            fontsize=11,
            fontweight="bold",
            color="#222222",
            zorder=22,
            path_effects=[
                patheffects.withStroke(
                    linewidth=2.6,
                    foreground="white",
                )
            ],
        )
        _add_scale_bar(axis, (min_x, min_y, max_x, max_y), geographic)
        output_path.parent.mkdir(parents=True, exist_ok=True)
        figure.savefig(
            output_path,
            bbox_inches="tight",
            facecolor="white",
        )
        plt.close(figure)
        return output_path
    except Exception:
        return None


# ----------------------------------------------------------------------
# docx rendering
# ----------------------------------------------------------------------
def _set_run_font(
    run,
    *,
    chinese: str = "宋体",
    size: float = 11,
    bold: bool = False,
    latin: str = "Times New Roman",
) -> None:
    run.font.name = latin
    run.font.size = Pt(size)
    run.font.bold = bold
    run._element.get_or_add_rPr().rFonts.set(
        qn("w:eastAsia"),
        chinese,
    )


def _add_paragraph(
    document: Document,
    text: str,
    *,
    chinese: str = "宋体",
    size: float = 11,
    bold: bool = False,
    alignment=WD_ALIGN_PARAGRAPH.LEFT,
    first_line_indent: float | None = None,
    space_after: float = 2,
    line_spacing: float = 1.25,
):
    paragraph = document.add_paragraph()
    paragraph.alignment = alignment
    paragraph.paragraph_format.space_after = Pt(space_after)
    paragraph.paragraph_format.line_spacing = line_spacing
    if first_line_indent is not None:
        paragraph.paragraph_format.first_line_indent = Cm(
            first_line_indent
        )
    run = paragraph.add_run(text)
    _set_run_font(run, chinese=chinese, size=size, bold=bold)
    return paragraph


def _configure_document(document: Document) -> None:
    section = document.sections[0]
    section.page_width = Cm(21.0)
    section.page_height = Cm(29.7)
    section.top_margin = Cm(2.2)
    section.bottom_margin = Cm(2.2)
    section.left_margin = Cm(2.4)
    section.right_margin = Cm(2.4)
    normal_style = document.styles["Normal"]
    normal_style.font.name = "Times New Roman"
    normal_style.font.size = Pt(11)
    normal_style.element.rPr.rFonts.set(qn("w:eastAsia"), "宋体")


def _add_issuer_lines(document: Document, issuers: list[str]) -> None:
    _add_paragraph(document, "", size=10, space_after=2)
    for index, issuer in enumerate(issuers):
        _add_paragraph(
            document,
            issuer,
            size=12,
            alignment=WD_ALIGN_PARAGRAPH.RIGHT,
            space_after=10 if index == 0 else 2,
            line_spacing=1.1,
        )


def _write_brief_docx(
    payload: dict[str, Any],
    output_path: Path,
) -> None:
    document = Document()
    _configure_document(document)
    _add_paragraph(
        document,
        payload["report_title"],
        chinese="黑体",
        size=20,
        bold=True,
        alignment=WD_ALIGN_PARAGRAPH.CENTER,
        space_after=8,
        line_spacing=1.15,
    )
    _add_paragraph(
        document,
        payload["time_range"]["text"],
        size=11,
        alignment=WD_ALIGN_PARAGRAPH.CENTER,
        space_after=8,
    )
    for line in payload["lines"]:
        _add_paragraph(
            document,
            line,
            size=11,
            space_after=3,
            line_spacing=1.25,
        )
    if payload.get("fallback_note"):
        _add_paragraph(
            document,
            payload["fallback_note"],
            size=9,
            space_after=6,
            line_spacing=1.1,
        )
    map_image = payload.get("map_image")
    if map_image and Path(map_image).is_file():
        picture_paragraph = document.add_paragraph()
        picture_paragraph.alignment = WD_ALIGN_PARAGRAPH.CENTER
        picture_paragraph.paragraph_format.space_before = Pt(8)
        picture_paragraph.paragraph_format.space_after = Pt(3)
        picture_paragraph.add_run().add_picture(
            str(map_image),
            width=Cm(15.4),
        )
        _add_paragraph(
            document,
            payload["map_caption"],
            size=10.5,
            bold=True,
            alignment=WD_ALIGN_PARAGRAPH.CENTER,
            space_after=4,
        )
    _add_issuer_lines(document, payload["issuers"])
    document.core_properties.title = payload["report_title"]
    output_path.parent.mkdir(parents=True, exist_ok=True)
    document.save(output_path)


# ----------------------------------------------------------------------
# public API
# ----------------------------------------------------------------------
def _resolve_area_and_admin(
    output_root: Path,
    project_root: Path,
    admin_boundary: str | Path | None,
) -> tuple[dict | None, Path | None]:
    store = None
    try:
        store = state_db.StateStore(project_root)
        store.ensure_bootstrapped(
            default_data_dir=state_db.default_data_dir_for(project_root),
            default_output_root=state_db.default_output_root_for(project_root),
        )
    except Exception:
        store = None
    run = None
    area = None
    if store is not None:
        try:
            run = store.get_run_by_output_root(output_root)
            if run is None:
                manifest = _read_json(
                    output_root / "workflow_manifest.json"
                )
                data_dir = (manifest.get("config") or {}).get("data_dir")
                if data_dir:
                    area = store.get_area_by_data_dir(data_dir)
            else:
                area = store.get_area(run["area_id"])
        except Exception:
            area = None
    if admin_boundary:
        candidate = Path(admin_boundary).expanduser()
        if not candidate.is_absolute():
            candidate = project_root / candidate
        candidate = candidate.resolve()
        return area, candidate if candidate.is_file() else None
    if area is None:
        return None, None
    return area, state_db.resolved_admin_boundary(project_root, area)


def build_brief_payload(
    output_root: str | Path,
    *,
    admin_boundary: str | Path | None = None,
    project_root: str | Path | None = None,
    area_name: str | None = None,
    issuers: list[str] | None = None,
) -> dict[str, Any]:
    """Build the risk brief data model from actual workflow outputs."""
    output_root = Path(output_root).resolve()
    if not output_root.is_dir():
        raise FileNotFoundError(f"成果目录不存在：{output_root}")
    project_root_path = (
        Path(project_root).resolve()
        if project_root is not None
        else _resolve_project_root(output_root)
    )
    workflow = _read_json(output_root / "workflow_manifest.json")
    prediction = _read_json(
        output_root / "prediction" / "prediction_metadata.json"
    )
    classification = prediction.get("classification") or {}
    config = workflow.get("config") or {}
    class_raster = (
        output_root
        / "prediction"
        / "susceptibility_class.tif"
    )
    if not class_raster.is_file():
        raise FileNotFoundError(
            f"缺少五级分类栅格，无法生成风险简报：{class_raster}"
        )

    area, resolved_admin = _resolve_area_and_admin(
        output_root,
        project_root_path,
        admin_boundary,
    )
    data_dir = config.get("data_dir")
    if area_name:
        resolved_area_name = str(area_name)
    elif area is not None:
        resolved_area_name = str(area.get("name") or "")
    elif data_dir:
        resolved_area_name = state_db.derive_area_name(
            data_dir,
            state_db.default_data_dir_for(project_root_path),
        )
    else:
        resolved_area_name = "研究区"

    time_range_text, time_range = _build_time_range(
        workflow,
        prediction,
    )

    admin_info = None
    zoning: dict[str, Any] | None = None
    fallback_note = None
    if resolved_admin is not None:
        try:
            zoning = _analyze_admin_units(
                output_root,
                class_raster,
                resolved_admin,
                resolved_area_name,
            )
            admin_info = str(resolved_admin)
        except Exception as error:
            fallback_note = (
                "说明：已配置的乡镇/行政边界矢量无法用于当前成果"
                f"（{type(error).__name__}: {error}），"
                "以下为全区统计结果。"
            )
    elif admin_boundary:
        fallback_note = (
            "说明：指定的乡镇/行政边界矢量文件不存在，"
            "以下为全区统计结果。"
        )

    region_name = resolved_area_name
    if zoning and zoning.get("region_field_value"):
        region_name = str(zoning["region_field_value"]).strip()

    # whole-area class areas as fallback or supplementary statistics
    raster_class_areas: dict[int, float] = {}
    try:
        import numpy as np
        import rasterio

        _configure_proj_env()
        with rasterio.open(class_raster) as dataset:
            pixel_km2 = (
                abs(float(dataset.transform.a) * float(dataset.transform.e))
                / 1e6
            )
            values, counts = np.unique(
                dataset.read(1),
                return_counts=True,
            )
        for value, count in zip(values, counts):
            class_id = int(value)
            if 1 <= class_id <= 5:
                raster_class_areas[class_id] = (
                    float(count) * pixel_km2
                )
    except Exception:
        raster_class_areas = {}

    if zoning is not None:
        lines = zoning["lines"]
        mode = zoning["mode"]
    else:
        lines, totals = _whole_area_lines(
            region_name,
            classification,
            raster_class_areas,
        )
        mode = "whole_area"
        zoning = {
            "mode": mode,
            "unit_label": None,
            "group_stats": [],
            "grade_counts": None,
            "classified_unit_count": 0,
            "total_mapped_area_km2": totals.get("total_area_km2"),
            "whole_area_totals": totals,
        }
        if admin_boundary is None and admin_info is None:
            fallback_note = fallback_note or (
                "说明：当前研究区未配置乡镇/行政边界矢量，"
                "以下为全区统计结果；可在“配置 → 研究区设置”中"
                "指定乡镇或斜坡单元矢量。"
            )

    report_title = f"{region_name}地质灾害气象风险预警报告"
    unit_label = zoning.get("unit_label")
    if unit_label == "斜坡单元":
        map_caption = f"图1  {region_name}斜坡单元易发性专题图"
    elif unit_label:
        map_caption = f"图1  {region_name}{unit_label}易发性专题图"
    else:
        map_caption = f"图1  {region_name}地质灾害易发性专题图"
    map_image = None
    if zoning is not None and zoning.get("units"):
        map_image = _render_unit_map(
            zoning["units"],
            output_root / "reports" / "risk_brief_map.png",
            region_name=region_name,
            unit_label=unit_label,
            grouped=bool(zoning.get("grouped")),
            geographic=bool(zoning.get("geographic")),
        )
    if map_image is None:
        map_image = _latest_map_image(output_root)
    if map_image is None:
        rendered = _render_fallback_map(
            class_raster,
            output_root / "reports" / "risk_brief_map.png",
            map_caption.removeprefix("图1  "),
        )
        map_image = rendered

    resolved_issuers = list(issuers) if issuers else [
        f"{region_name}{suffix}" for suffix in DEFAULT_ISSUER_SUFFIXES
    ]

    payload: dict[str, Any] = {
        "schema_version": "1.0",
        "generated_at": datetime.now().astimezone().isoformat(
            timespec="seconds"
        ),
        "report_title": report_title,
        "region_name": region_name,
        "area_name": resolved_area_name,
        "time_range": time_range,
        "lines": lines,
        "mode": mode,
        "unit_label": zoning.get("unit_label"),
        "grade_counts": zoning.get("grade_counts"),
        "group_stats": zoning.get("group_stats") or [],
        "classified_unit_count": zoning.get("classified_unit_count"),
        "total_mapped_area_km2": zoning.get("total_mapped_area_km2"),
        "admin_boundary": admin_info,
        "admin_boundary_configured": bool(
            resolved_admin or admin_boundary
        ),
        "fallback_note": fallback_note,
        "map_image": str(map_image) if map_image else None,
        "map_caption": map_caption,
        "issuers": resolved_issuers,
        "output_root": str(output_root),
        "workflow_config": {
            "data_dir": data_dir,
            "model_name": config.get("model_name"),
            "classification_method": config.get("classification_method"),
        },
        "classification": {
            "method": classification.get("method"),
            "area_km2": classification.get("area_km2") or {},
            "actual_fractions": (
                classification.get("actual_fractions") or {}
            ),
        },
    }
    return payload


def generate_brief_report(
    output_root: str | Path,
    *,
    admin_boundary: str | Path | None = None,
    project_root: str | Path | None = None,
    area_name: str | None = None,
    issuers: list[str] | None = None,
    output_path: str | Path | None = None,
) -> dict[str, Any]:
    """Generate the DOCX risk brief plus a JSON payload for traceability."""
    output_root = Path(output_root).resolve()
    payload = build_brief_payload(
        output_root,
        admin_boundary=admin_boundary,
        project_root=project_root,
        area_name=area_name,
        issuers=issuers,
    )
    reports_dir = output_root / "reports"
    reports_dir.mkdir(parents=True, exist_ok=True)
    payload_path = reports_dir / BRIEF_PAYLOAD_FILENAME
    payload_path.write_text(
        json.dumps(payload, ensure_ascii=False, indent=2),
        encoding="utf-8",
    )
    report_path = (
        Path(output_path).expanduser().resolve()
        if output_path is not None
        else reports_dir / BRIEF_FILENAME
    )
    _write_brief_docx(payload, report_path)
    return {
        "status": "success",
        "report_path": str(report_path),
        "payload_path": str(payload_path),
        "output_root": str(output_root),
        "report_title": payload["report_title"],
        "time_range_text": payload["time_range"]["text"],
        "lines": payload["lines"],
        "mode": payload["mode"],
        "unit_label": payload["unit_label"],
        "admin_boundary": payload["admin_boundary"],
        "map_image": payload["map_image"],
        "issuers": payload["issuers"],
    }


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(
        prog="python -m landslide_ai_agent.risk_brief",
        description="根据易发性成果生成 DOCX 风险简报",
    )
    parser.add_argument("output_root", help="易发性成果目录")
    parser.add_argument(
        "--admin",
        dest="admin_boundary",
        default=None,
        help="乡镇/行政边界矢量路径（默认使用当前研究区配置）",
    )
    parser.add_argument(
        "--area-name",
        default=None,
        help="覆盖研究区显示名称",
    )
    parser.add_argument(
        "--output",
        default=None,
        help="自定义输出 DOCX 路径",
    )
    arguments = parser.parse_args(argv)
    result = generate_brief_report(
        arguments.output_root,
        admin_boundary=arguments.admin_boundary,
        area_name=arguments.area_name,
        output_path=arguments.output,
    )
    print(json.dumps(result, ensure_ascii=False, indent=2))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
