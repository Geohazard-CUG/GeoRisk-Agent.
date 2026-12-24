from __future__ import annotations

import struct
from pathlib import Path

from .project import active_project_root


VECTOR_SUFFIXES = {".shp", ".geojson", ".gpkg"}
RASTER_SUFFIXES = {".tif", ".tiff"}
SUPPORTED_SUFFIXES = VECTOR_SUFFIXES | RASTER_SUFFIXES

GEOMETRY_TYPES = {
    1: "point",
    3: "line",
    5: "polygon",
    8: "multipoint",
    11: "multipolygon",
    13: "multiline",
    15: "multipolygon",
    18: "multipolygon",
}


def _shapefile_metadata(path: Path) -> dict:
    with path.open("rb") as stream:
        header = stream.read(100)
    if len(header) < 68:
        return {"warning": "shapefile 文件头不完整"}

    shape_type = struct.unpack("<i", header[32:36])[0]
    xmin, ymin, xmax, ymax = struct.unpack("<4d", header[36:68])
    prj_path = path.with_suffix(".prj")
    prj = (
        prj_path.read_text(encoding="utf-8", errors="replace")
        if prj_path.exists()
        else None
    )
    return {
        "geometry": GEOMETRY_TYPES.get(shape_type, str(shape_type)),
        "bounds": [xmin, ymin, xmax, ymax],
        "source_crs": prj,
    }


def list_mappable_layers(
    root: str | Path,
    recursive: bool = True,
) -> dict:
    root_path = Path(root)
    if not root_path.is_absolute():
        root_path = active_project_root() / root_path
    root_path = root_path.resolve()
    if not root_path.exists():
        raise FileNotFoundError(f"图层目录不存在：{root_path}")

    if root_path.is_file():
        iterator = [root_path]
    else:
        iterator = (
            root_path.rglob("*")
            if recursive
            else root_path.glob("*")
        )
    layers = []
    for path in sorted(iterator):
        if not path.is_file():
            continue
        suffix = path.suffix.lower()
        if suffix not in SUPPORTED_SUFFIXES:
            continue

        kind = "vector" if suffix in VECTOR_SUFFIXES else "raster"
        metadata = {
            "source": str(path.resolve()),
            "relative_path": (
                path.name
                if root_path.is_file()
                else str(path.relative_to(root_path))
            ),
            "filename": path.name,
            "kind": kind,
            "format": suffix.lstrip("."),
            "size_bytes": path.stat().st_size,
        }
        if suffix == ".shp":
            metadata.update(_shapefile_metadata(path))
        layers.append(metadata)

    return {
        "status": "success",
        "root": str(root_path),
        "recursive": recursive,
        "supported_formats": sorted(
            suffix.lstrip(".") for suffix in SUPPORTED_SUFFIXES
        ),
        "count": len(layers),
        "layers": layers,
    }
