from __future__ import annotations

import difflib
import re
import struct
from collections import defaultdict
from pathlib import Path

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


def scan_data_folder(
    source_dir: str | Path,
    *,
    core_roles: tuple[str, ...] = CORE_ROLES,
) -> dict:
    """Scan one folder (non-recursively) for standard and extra rasters."""
    root = Path(source_dir).expanduser()
    if not root.is_absolute():
        root = (Path.cwd() / root).resolve()
    else:
        root = root.resolve()
    if not root.exists():
        raise FileNotFoundError(f"数据文件夹不存在：{root}")
    if not root.is_dir():
        raise ValueError(f"数据路径不是文件夹：{root}")

    files: list[dict] = []
    unsupported_files: list[str] = []
    for path in sorted(root.iterdir(), key=lambda item: item.name.casefold()):
        if not path.is_file():
            continue
        suffix = path.suffix.casefold()
        if suffix in SHAPEFILE_SIDECAR_EXTENSIONS:
            continue
        if suffix != ".shp" and suffix not in RASTER_EXTENSIONS:
            unsupported_files.append(path.name)
            continue
        role = _standard_role_for_file(path)
        if suffix == ".shp" and role is None:
            suggested_role, reason = _suggest_role(path)
            if suggested_role != "landslide_label":
                unsupported_files.append(path.name)
                continue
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
            }
        )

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
        "unsupported_files": unsupported_files,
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
