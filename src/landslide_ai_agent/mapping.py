from __future__ import annotations

import json
import math
import os
import shutil
from datetime import datetime
from pathlib import Path
from urllib.parse import unquote, urlparse

from .map_catalog import RASTER_SUFFIXES, VECTOR_SUFFIXES
from .map_specs import (
    GraticuleSpec,
    LayerSpec,
    parse_layer_specs,
)
from .map_styles import resolve_style


MAP_EXTENT_PADDING = 0.04
GREEN_TO_RED_COLORS = (
    "#1A9850",
    "#91CF60",
    "#FFFFBF",
    "#FC8D59",
    "#D73027",
)
NORTH_ARROW_PATH = (
    Path(__file__).resolve().parent
    / "assets"
    / "north_arrow.svg"
)
GENERATED_SUSCEPTIBILITY_LAYER_PREFIX = "滑坡易发性"
GENERATED_SUSCEPTIBILITY_RASTER_NAMES = {
    "susceptibility_class.tif",
    "susceptibility.tif",
}


def current_area_output_root() -> Path | None:
    """Return the current research area's latest completed output root."""
    try:
        from . import project as project_meta
        from . import state_db

        root = project_meta.active_project_root()
        store = state_db.StateStore(root)
        store.ensure_bootstrapped(
            default_data_dir=state_db.default_data_dir_for(root),
            default_output_root=state_db.default_output_root_for(root),
        )
        area = store.current_area_with_run()
        if area and area.get("output_root"):
            return Path(area["output_root"])
    except Exception:
        return None
    return None


def _hex_to_rgb(color: str) -> tuple[int, int, int]:
    value = color.lstrip("#")
    if len(value) != 6:
        raise ValueError(f"颜色必须为 #RRGGBB 格式：{color}")
    try:
        return tuple(
            int(value[index : index + 2], 16)
            for index in (0, 2, 4)
        )
    except ValueError as error:
        raise ValueError(f"颜色必须为 #RRGGBB 格式：{color}") from error


def _green_to_red_palette(class_count: int = 5) -> list[str]:
    if class_count < 2:
        raise ValueError("分级数必须至少为 2")
    if class_count == 5:
        return list(GREEN_TO_RED_COLORS)

    anchors = [
        _hex_to_rgb(GREEN_TO_RED_COLORS[0]),
        _hex_to_rgb(GREEN_TO_RED_COLORS[2]),
        _hex_to_rgb(GREEN_TO_RED_COLORS[-1]),
    ]
    palette = []
    for index in range(class_count):
        position = index / (class_count - 1) * 2.0
        segment = min(int(position), 1)
        fraction = position - segment
        start = anchors[segment]
        end = anchors[segment + 1]
        rgb = tuple(
            round(start[channel] + (end[channel] - start[channel]) * fraction)
            for channel in range(3)
        )
        palette.append("#" + "".join(f"{value:02X}" for value in rgb))
    return palette


def _extract_layer_id(payload: dict) -> str | None:
    for key in ("id", "layer_id"):
        value = payload.get(key)
        if value:
            return str(value)
    for key in ("layer", "active_layer", "result", "data"):
        nested = payload.get(key)
        if isinstance(nested, dict):
            layer_id = _extract_layer_id(nested)
            if layer_id:
                return layer_id
    return None


def _raster_class_render_code(
    layer_id: str,
    class_count: int,
    classification: str,
    palette: list[str],
) -> str:
    if classification not in {
        "quantile",
        "equal_interval",
        "class",
    }:
        raise ValueError(
            "classification 必须是 quantile、equal_interval 或 class"
        )
    return f"""
from qgis.core import (
    QgsColorRampShader,
    QgsProject,
    QgsRasterLayer,
    QgsRasterShader,
    QgsSingleBandPseudoColorRenderer,
)
from qgis.PyQt.QtGui import QColor
import math

layer = QgsProject.instance().mapLayer({layer_id!r})
if not isinstance(layer, QgsRasterLayer) or not layer.isValid():
    raise ValueError("指定图层不是有效的栅格图层")
provider = layer.dataProvider()
extent = layer.extent()
width = max(1, layer.width())
height = max(1, layer.height())
scale = min(1.0, math.sqrt(250000.0 / (width * height)))
block_width = max(1, round(width * scale))
block_height = max(1, round(height * scale))
block = provider.block(1, extent, block_width, block_height)
if block is None or not block.isValid():
    raise ValueError("无法读取栅格采样值")
values = []
for row in range(block.height()):
    for column in range(block.width()):
        if block.isNoData(row, column):
            continue
        value = block.value(row, column)
        if math.isfinite(value):
            values.append(float(value))
if not values:
    raise ValueError("栅格没有可用的有限数值")

class_count = {class_count}
classification = {classification!r}
palette = {palette!r}
if classification == "class":
    minimum = 0.5
    maximum = class_count + 0.5
    item_values = [
        float(index) for index in range(1, class_count + 1)
    ]
elif classification == "equal_interval":
    minimum = min(values)
    maximum = max(values)
    if maximum <= minimum:
        raise ValueError("栅格值为常数，无法执行五级分级渲染")
    item_values = [
        minimum + (maximum - minimum) * index / class_count
        for index in range(class_count)
    ]
else:
    values.sort()
    minimum = values[0]
    maximum = values[-1]
    if maximum <= minimum:
        raise ValueError("栅格值为常数，无法执行五级分级渲染")
    quantile_positions = (
        (0.15, 0.55, 0.80, 0.95)
        if class_count == 5
        else tuple(
            index / class_count
            for index in range(1, class_count)
        )
    )
    item_values = [minimum] + [
        values[
            min(
                len(values) - 1,
                round(position * (len(values) - 1)),
            )
        ]
        for position in quantile_positions
    ]
if any(
    left >= right
    for left, right in zip(item_values, item_values[1:])
):
    raise ValueError("栅格值过于集中，无法生成五级断点")

items = [
    QgsColorRampShader.ColorRampItem(
        value,
        QColor(color),
        (
            f"{{value:g}}–{{item_values[index + 1]:g}}"
            if index + 1 < len(item_values)
            else f"{{value:g}} 以上"
        ),
    )
    for index, (value, color) in enumerate(
        zip(item_values, palette, strict=True)
    )
]
shader_function = QgsColorRampShader(minimum, maximum)
shader_function.setColorRampType(QgsColorRampShader.Discrete)
shader_function.setColorRampItemList(items)
shader = QgsRasterShader()
shader.setRasterShaderFunction(shader_function)
renderer = QgsSingleBandPseudoColorRenderer(provider, 1, shader)
renderer.setClassificationMin(minimum)
renderer.setClassificationMax(maximum)
layer.setRenderer(renderer)
layer.triggerRepaint()
print("renderer_applied", layer.id(), layer.name())
"""


async def _call_mcp_json(
    session,
    tool_name: str,
    arguments: dict,
) -> dict:
    result = await session.call_tool(tool_name, arguments=arguments)
    text_parts = [
        item.text
        for item in result.content
        if hasattr(item, "text")
    ]
    text = "\n".join(text_parts).strip()

    if result.is_error:
        raise RuntimeError(
            f"QGIS 工具 {tool_name} 执行失败：{text or '无返回内容'}"
        )

    if text:
        try:
            return json.loads(text)
        except json.JSONDecodeError:
            return {"text": text}

    structured = getattr(result, "structuredContent", None)
    if structured:
        return structured
    return {}


def _layer_source_path(source) -> Path | None:
    text = str(source or "").strip()
    if not text:
        return None
    if text.lower().startswith("file://"):
        parsed = urlparse(text)
        raw_path = unquote(parsed.path)
        if parsed.netloc and parsed.netloc.lower() != "localhost":
            raw_path = f"//{parsed.netloc}{raw_path}"
        if (
            len(raw_path) >= 3
            and raw_path[0] == "/"
            and raw_path[2] == ":"
        ):
            raw_path = raw_path[1:]
    else:
        if "://" in text:
            return None
        base = text.split("|", 1)[0].strip()
        if not base or base.lower().startswith(
            ("memory:", "point?", "line?", "polygon?")
        ):
            return None
        for prefix in ("GPKG:", "OGR:", "GDAL:"):
            if base.upper().startswith(prefix):
                candidate = base[len(prefix):]
                if candidate[:1] in {"/", "\\"} or (
                    len(candidate) >= 2 and candidate[1] == ":"
                ):
                    base = candidate
                    break
                return None
        raw_path = base
    if not raw_path:
        return None
    try:
        return Path(raw_path).expanduser().resolve()
    except OSError:
        try:
            return Path(raw_path).expanduser().absolute()
        except OSError:
            return None


def _path_is_within_root(path: Path, root: Path) -> bool:
    try:
        path_text = os.path.normcase(str(path.resolve()))
        root_text = os.path.normcase(str(root.resolve()))
        return os.path.commonpath([path_text, root_text]) == root_text
    except (OSError, ValueError):
        return False


def _layer_source_within_root(source, root: Path) -> bool:
    path = _layer_source_path(source)
    if path is None:
        return False
    return _path_is_within_root(path, root)


def _is_generated_susceptibility_layer(layer: dict) -> bool:
    name = str(layer.get("name") or "").strip()
    if not name.startswith(GENERATED_SUSCEPTIBILITY_LAYER_PREFIX):
        return False
    path = _layer_source_path(layer.get("source"))
    if path is None:
        return False
    if path.name.lower() not in GENERATED_SUSCEPTIBILITY_RASTER_NAMES:
        return False
    return path.parent.name.lower() in {"prediction", "production"}


async def _list_project_layers_with_sources(
    session,
) -> list[dict]:
    layers: list[dict] = []
    offset = 0
    limit = 200
    while True:
        payload = await _call_mcp_json(
            session,
            "get_layers",
            {"limit": limit, "offset": offset},
        )
        batch = (
            payload.get("layers")
            if isinstance(payload, dict)
            else None
        )
        if not isinstance(batch, list) or not batch:
            break
        for item in batch:
            if isinstance(item, dict) and item.get("id"):
                layers.append(dict(item))
        if len(batch) < limit:
            break
        offset += len(batch)
    detailed: list[dict] = []
    for layer in layers:
        state = dict(layer)
        try:
            info = await _call_mcp_json(
                session,
                "get_layer_info",
                {"layer_id": str(state["id"])},
            )
        except Exception:
            info = {}
        if isinstance(info, dict):
            if info.get("source") is not None:
                state["source"] = info.get("source")
            if info.get("name"):
                state["name"] = info.get("name")
        detailed.append(state)
    return detailed


async def _remove_project_layers(
    session,
    should_remove,
) -> tuple[list[dict], list[dict]]:
    removed: list[dict] = []
    remaining: list[dict] = []
    for layer in await _list_project_layers_with_sources(session):
        layer_id = str(layer.get("id") or "")
        if not layer_id:
            continue
        try:
            target = bool(should_remove(layer))
        except Exception:
            target = False
        if not target:
            remaining.append(layer)
            continue
        await _call_mcp_json(
            session,
            "remove_layer",
            {"layer_id": layer_id},
        )
        removed.append(
            {
                "id": layer_id,
                "name": str(layer.get("name") or ""),
                "source": str(layer.get("source") or ""),
            }
        )
    return removed, remaining


async def release_layers_for_output_root(
    session,
    output_root: str | Path,
) -> list[dict]:
    """Remove project layers that read files from an output directory."""
    root = Path(output_root).resolve()
    removed, _remaining = await _remove_project_layers(
        session,
        lambda layer: _layer_source_within_root(
            layer.get("source"),
            root,
        ),
    )
    return removed


async def prepare_project_layers_for_mapping(
    session,
    output_root: str | Path,
) -> list[dict]:
    """Remove stale result layers and hide other layers before mapping."""
    root = Path(output_root).resolve()
    removed, remaining = await _remove_project_layers(
        session,
        lambda layer: (
            _layer_source_within_root(layer.get("source"), root)
            or _is_generated_susceptibility_layer(layer)
        ),
    )
    for layer in remaining:
        layer_id = str(layer.get("id") or "")
        if not layer_id:
            continue
        await _call_mcp_json(
            session,
            "set_layer_visibility",
            {
                "layer_id": layer_id,
                "visible": False,
            },
        )
    return removed


def _vector_style_code(
    layer_id: str,
    style: dict,
) -> str:
    fill_color = style.get("fill_color")
    outline_color = style.get("outline_color") or "#475569"
    line_color = style.get("line_color") or fill_color or "#475569"
    line_width = float(style.get("line_width", 0.6))
    marker_size = float(style.get("marker_size", 2.4))

    fill_expression = (
        "QColor(0, 0, 0, 0)"
        if fill_color is None
        else f"QColor({fill_color!r})"
    )
    return f"""
from qgis.core import (
    QgsFillSymbol,
    QgsLineSymbol,
    QgsMarkerSymbol,
    QgsProject,
    QgsSingleSymbolRenderer,
    QgsWkbTypes,
)
from qgis.PyQt.QtGui import QColor

layer = QgsProject.instance().mapLayer({layer_id!r})
geometry_type = layer.geometryType()
if geometry_type == QgsWkbTypes.PolygonGeometry:
    symbol = QgsFillSymbol()
    symbol.setColor({fill_expression})
    symbol.symbolLayer(0).setStrokeColor(QColor({outline_color!r}))
    symbol.symbolLayer(0).setStrokeWidth({line_width!r})
elif geometry_type == QgsWkbTypes.LineGeometry:
    symbol = QgsLineSymbol()
    symbol.setColor(QColor({line_color!r}))
    symbol.setWidth({line_width!r})
    symbol.symbolLayer(0).setCapStyle(1)
    symbol.symbolLayer(0).setJoinStyle(1)
elif geometry_type == QgsWkbTypes.PointGeometry:
    symbol = QgsMarkerSymbol.createSimple(
        {{"name": "circle", "size": {str(marker_size)!r}}}
    )
    symbol.setColor({fill_expression})
    symbol.symbolLayer(0).setStrokeColor(QColor({outline_color!r}))
else:
    symbol = QgsMarkerSymbol.createSimple(
        {{"name": "circle", "size": {str(marker_size)!r}}}
    )
    symbol.setColor({fill_expression})
layer.setRenderer(QgsSingleSymbolRenderer(symbol))
layer.triggerRepaint()
"""


def _graticule_code(
    layout_name: str,
    specification: GraticuleSpec,
) -> str:
    return f"""
from qgis.core import (
    QgsCoordinateReferenceSystem,
    QgsLayoutItemMap,
    QgsLayoutItemMapGrid,
    QgsProject,
    QgsTextFormat,
)
from qgis.PyQt.QtGui import QColor, QFont

layout = QgsProject.instance().layoutManager().layoutByName({layout_name!r})
map_item = next(
    item
    for item in layout.items()
    if isinstance(item, QgsLayoutItemMap)
)
grid_stack = map_item.grids()
grid = grid_stack.grid("Graticule")
if grid is None:
    grid = QgsLayoutItemMapGrid("Graticule", map_item)
    grid_stack.addGrid(grid)

grid.setEnabled(True)
grid.setCrs(QgsCoordinateReferenceSystem({specification.crs!r}))
grid.setUnits(QgsLayoutItemMapGrid.MapUnit)
grid.setIntervalX({specification.interval_x!r})
grid.setIntervalY({specification.interval_y!r})
grid.setStyle(QgsLayoutItemMapGrid.Solid)

line_color = QColor({specification.line_color!r})
line_color.setAlphaF({specification.opacity!r})
grid.setGridLineColor(line_color)
grid.setGridLineWidth({specification.line_width!r})

grid.setFrameStyle(QgsLayoutItemMapGrid.ExteriorTicks)
grid.setFrameWidth(0.35)
grid.setFramePenColor(QColor("#4B5563"))
for side in (
    QgsLayoutItemMapGrid.FrameLeft,
    QgsLayoutItemMapGrid.FrameRight,
    QgsLayoutItemMapGrid.FrameTop,
    QgsLayoutItemMapGrid.FrameBottom,
):
    grid.setFrameSideFlag(side, True)

grid.setAnnotationEnabled(True)
grid.setAnnotationFormat(QgsLayoutItemMapGrid.DecimalWithSuffix)
grid.setAnnotationPosition(
    QgsLayoutItemMapGrid.OutsideMapFrame,
    QgsLayoutItemMapGrid.Top,
)
grid.setAnnotationPosition(
    QgsLayoutItemMapGrid.OutsideMapFrame,
    QgsLayoutItemMapGrid.Bottom,
)
grid.setAnnotationPosition(
    QgsLayoutItemMapGrid.OutsideMapFrame,
    QgsLayoutItemMapGrid.Left,
)
grid.setAnnotationPosition(
    QgsLayoutItemMapGrid.OutsideMapFrame,
    QgsLayoutItemMapGrid.Right,
)
grid.setAnnotationDisplay(
    QgsLayoutItemMapGrid.LongitudeOnly,
    QgsLayoutItemMapGrid.Top,
)
grid.setAnnotationDisplay(
    QgsLayoutItemMapGrid.LongitudeOnly,
    QgsLayoutItemMapGrid.Bottom,
)
grid.setAnnotationDisplay(
    QgsLayoutItemMapGrid.LatitudeOnly,
    QgsLayoutItemMapGrid.Left,
)
grid.setAnnotationDisplay(
    QgsLayoutItemMapGrid.LatitudeOnly,
    QgsLayoutItemMapGrid.Right,
)
grid.setAnnotationDirection(
    QgsLayoutItemMapGrid.Horizontal,
    QgsLayoutItemMapGrid.Top,
)
grid.setAnnotationDirection(
    QgsLayoutItemMapGrid.Horizontal,
    QgsLayoutItemMapGrid.Bottom,
)
grid.setAnnotationDirection(
    QgsLayoutItemMapGrid.VerticalDescending,
    QgsLayoutItemMapGrid.Left,
)
grid.setAnnotationDirection(
    QgsLayoutItemMapGrid.VerticalDescending,
    QgsLayoutItemMapGrid.Right,
)
grid.setAnnotationPrecision({specification.precision})
grid.setAnnotationFrameDistance(1.2)
annotation_format = QgsTextFormat()
annotation_font = QFont("等线")
annotation_font.setPointSizeF({specification.font_size!r})
annotation_format.setFont(annotation_font)
annotation_format.setSize({specification.font_size!r})
annotation_format.setColor(QColor({specification.text_color!r}))
grid.setAnnotationTextFormat(annotation_format)
grid.refresh()
map_item.invalidateCache()
layout.refresh()
"""


def _layout_extent_code(
    layout_name: str,
    xmin: float,
    ymin: float,
    xmax: float,
    ymax: float,
) -> str:
    return f"""
from qgis.core import QgsLayoutItemMap, QgsProject, QgsRectangle

layout = QgsProject.instance().layoutManager().layoutByName({layout_name!r})
map_item = next(
    item
    for item in layout.items()
    if isinstance(item, QgsLayoutItemMap)
)
map_item.zoomToExtent(
    QgsRectangle({xmin!r}, {ymin!r}, {xmax!r}, {ymax!r})
)
map_item.invalidateCache()
layout.refresh()
"""


def _padded_extent(
    xmin: float,
    ymin: float,
    xmax: float,
    ymax: float,
    padding: float = MAP_EXTENT_PADDING,
) -> tuple[float, float, float, float]:
    width = xmax - xmin
    height = ymax - ymin
    return (
        xmin - width * padding,
        ymin - height * padding,
        xmax + width * padding,
        ymax + height * padding,
    )


def _nice_interval(value: float) -> float:
    choices = (
        0.01,
        0.02,
        0.05,
        0.1,
        0.2,
        0.5,
        1.0,
        2.0,
        5.0,
    )
    for choice in choices:
        if choice >= value:
            return choice
    return float(10 ** math.ceil(math.log10(value)))


def _constrain_graticule_density(
    specification: GraticuleSpec,
    lon_span: float,
    lat_span: float,
    max_intervals: int = 10,
) -> GraticuleSpec:
    specification.interval_x = max(
        specification.interval_x,
        _nice_interval(lon_span / max_intervals),
    )
    specification.interval_y = max(
        specification.interval_y,
        _nice_interval(lat_span / max_intervals),
    )
    specification.precision = max(
        specification.precision,
        2,
    )
    return specification


async def _add_overlay_layer(
    session,
    specification: LayerSpec,
) -> dict:
    source = specification.resolve_source()
    if not source.exists():
        raise FileNotFoundError(f"叠加图层不存在：{source}")

    suffix = source.suffix.lower()
    if suffix not in VECTOR_SUFFIXES | RASTER_SUFFIXES:
        raise ValueError(
            f"暂不支持图层格式 {suffix}；"
            f"支持 {sorted(VECTOR_SUFFIXES | RASTER_SUFFIXES)}"
        )

    name = specification.name or source.stem
    source_uri = str(source)
    if (
        suffix == ".gpkg"
        and specification.extra.get("layer_name")
    ):
        source_uri = (
            f"{source}|layername="
            f"{specification.extra['layer_name']}"
        )

    if suffix in VECTOR_SUFFIXES:
        result = await _call_mcp_json(
            session,
            "add_vector_layer",
            {
                "path": source_uri,
                "provider": specification.provider or "ogr",
                "name": name,
            },
        )
    else:
        result = await _call_mcp_json(
            session,
            "add_raster_layer",
            {
                "path": source_uri,
                "provider": specification.provider or "gdal",
                "name": name,
            },
        )

    layer_id = result.get("id")
    if not layer_id:
        raise RuntimeError(f"QGIS 没有返回叠加图层 ID：{result}")

    style = resolve_style(specification.style)
    if suffix in VECTOR_SUFFIXES:
        await _call_mcp_json(
            session,
            "execute_code",
            {
                "code": _vector_style_code(layer_id, style),
                "timeout": 10,
            },
        )
    else:
        raster_arguments = {
            "layer_id": layer_id,
            "style_type": style.get(
                "style_type",
                "singleband_gray",
            ),
            "band": int(style.get("band", 1)),
            "gradient": style.get("gradient", "black_to_white"),
            "contrast": style.get("contrast", "stretch"),
        }
        for key in (
            "color_ramp",
            "classes",
            "min_value",
            "max_value",
            "classification",
            "interpolation",
            "azimuth",
            "altitude",
            "z_factor",
        ):
            if key in style:
                raster_arguments[key] = style[key]
        await _call_mcp_json(
            session,
            "set_raster_style",
            raster_arguments,
        )

    effective_opacity = min(
        specification.opacity,
        float(style.get("opacity", 1.0)),
    )
    await _call_mcp_json(
        session,
        "set_layer_property",
        {
            "layer_id": layer_id,
            "property": "opacity",
            "value": str(effective_opacity),
        },
    )
    await _call_mcp_json(
        session,
        "set_layer_visibility",
        {
            "layer_id": layer_id,
            "visible": specification.visible,
        },
    )
    return {
        "id": layer_id,
        "name": name,
        "source": str(source),
        "kind": "vector" if suffix in VECTOR_SUFFIXES else "raster",
        "style": style,
        "opacity": effective_opacity,
        "z_order": specification.z_order,
        "show_in_legend": specification.show_in_legend,
        "qgis": result,
    }


async def render_qgis_raster(
    session,
    layer_id: str | None = None,
    class_count: int = 5,
    classification: str = "quantile",
) -> dict:
    """Apply a green-to-red graduated renderer to a QGIS raster."""
    if class_count < 2 or class_count > 20:
        raise ValueError("分级数必须位于 2–20")
    palette = _green_to_red_palette(class_count)
    active_layer = None
    if not layer_id:
        active_layer = await _call_mcp_json(
            session,
            "get_active_layer",
            {},
        )
        layer_id = _extract_layer_id(active_layer)
    if not layer_id:
        raise ValueError(
            "QGIS 当前没有活动图层；请先选择栅格图层"
        )

    render_result = await _call_mcp_json(
        session,
        "execute_code",
        {
            "code": _raster_class_render_code(
                str(layer_id),
                class_count,
                classification,
                palette,
            ),
            "timeout": 30,
        },
    )
    return {
        "status": "success",
        "layer": active_layer,
        "layer_id": str(layer_id),
        "classification": classification,
        "class_count": class_count,
        "palette": palette,
        "render": render_result,
        "note": (
            "已修改当前 QGIS 会话中的栅格渲染；"
            "如需长期保留，请单独保存工程或 QML 样式。"
        ),
    }


async def export_susceptibility_layout(
    session,
    output_dir: str | Path | None = None,
    output_root: str | Path | None = None,
    overlays: list[dict] | None = None,
    graticule: dict | None = None,
    dpi: int = 300,
) -> dict:
    """Create the QGIS layer, style, layout, and map exports."""
    import rasterio

    proj_data = Path(rasterio.__file__).resolve().parent / "proj_data"
    if (proj_data / "proj.db").exists():
        os.environ["PROJ_LIB"] = str(proj_data)
        os.environ["PROJ_DATA"] = str(proj_data)

    if output_root is None:
        output_root = current_area_output_root()
        if output_root is None:
            raise RuntimeError(
                "未指定成果目录，且当前进程没有绑定含已完成成果的"
                "研究项目。请先打开项目，或显式传入 output_root。"
            )
    output_root = Path(output_root).resolve()
    class_path = (
        output_root
        / "prediction"
        / "susceptibility_class.tif"
    )
    class_metadata_path = (
        output_root
        / "prediction"
        / "prediction_metadata.json"
    )
    legacy_raster_path = (
        output_root
        / "production"
        / "susceptibility.tif"
    )
    legacy_metadata_path = (
        output_root
        / "production"
        / "prediction_metadata.json"
    )
    if class_path.exists() and class_metadata_path.exists():
        raster_path = class_path
        metadata_path = class_metadata_path
        class_mode = True
    else:
        raster_path = legacy_raster_path
        metadata_path = legacy_metadata_path
        class_mode = False
    if not raster_path.exists() or not metadata_path.exists():
        raise FileNotFoundError(
            "缺少正式易发性栅格或预测元数据，请先完成整区预测"
        )

    metadata = json.loads(metadata_path.read_text(encoding="utf-8"))
    overlay_specs = parse_layer_specs(overlays)
    graticule_spec = GraticuleSpec.from_dict(graticule)
    with rasterio.open(raster_path) as source:
        bounds = source.bounds
        xmin = float(bounds.left)
        ymin = float(bounds.bottom)
        xmax = float(bounds.right)
        ymax = float(bounds.top)
        epsg = source.crs.to_epsg() if source.crs else None
        crs_value = f"EPSG:{epsg}" if epsg else str(source.crs)

    if graticule_spec.enabled:
        width = xmax - xmin
        height = ymax - ymin
        if source.crs and source.crs.is_geographic:
            lon_span = abs(width)
            lat_span = abs(height)
        else:
            # Only used to limit label density; the layout extent remains
            # in the source CRS and is unaffected by this approximation.
            lon_span = abs(width) / 100_000.0
            lat_span = abs(height) / 111_000.0
        _constrain_graticule_density(
            graticule_spec,
            lon_span,
            lat_span,
        )

    timestamp = datetime.now().strftime("%Y%m%d_%H%M%S")
    model_id = metadata.get("model_id", "unknown")
    model_labels = {
        "random_forest": "随机森林",
        "logistic_regression": "逻辑回归",
        "xgboost": "XGBoost",
    }
    model_label = model_labels.get(model_id, model_id)
    layer_name = f"滑坡易发性_{model_label}_{timestamp}"
    layout_name = f"滑坡易发性专题图_{timestamp}"

    output_dir = (
        Path(output_dir)
        if output_dir is not None
        else output_root / "qgis_maps"
    ).resolve()
    output_dir.mkdir(parents=True, exist_ok=True)
    pdf_path = output_dir / f"landslide_susceptibility_{timestamp}.pdf"
    png_path = output_dir / f"landslide_susceptibility_{timestamp}.png"
    report_path = output_dir / f"map_report_{timestamp}.json"

    checkpoint = await _call_mcp_json(
        session,
        "create_checkpoint",
        {
            "name": f"before_susceptibility_map_{timestamp}",
        },
    )

    removed_layers = await prepare_project_layers_for_mapping(
        session,
        output_root,
    )

    layer_result = await _call_mcp_json(
        session,
        "add_raster_layer",
        {
            "path": str(raster_path),
            "provider": "gdal",
            "name": layer_name,
        },
    )
    layer_id = layer_result.get("id")
    if not layer_id:
        raise RuntimeError(f"QGIS 没有返回图层 ID：{layer_result}")

    style_result = await _call_mcp_json(
        session,
        "set_raster_style",
        {
            "layer_id": layer_id,
            "style_type": "singleband_pseudocolor",
            "band": 1,
            "color_ramp": "RdYlGn",
            "classes": 5,
            "min_value": 0.5 if class_mode else 0.0,
            "max_value": 5.5 if class_mode else 1.0,
            "classification": (
                "equal_interval" if class_mode else "quantile"
            ),
            "interpolation": "discrete",
            "contrast": "stretch",
        },
    )

    legend_colors = [
        "#1a9850",
        "#91cf60",
        "#ffffbf",
        "#fc8d59",
        "#d73027",
    ]
    legend_labels = [
        "极低易发性",
        "低易发性",
        "中易发性",
        "高易发性",
        "极高易发性",
    ]
    if class_mode:
        class_values = [1.0, 2.0, 3.0, 4.0, 5.0]
        ramp_min, ramp_max = 0.5, 5.5
    else:
        class_values = [
            0.0,
            *metadata["suggested_quantile_breaks"],
            1.0,
        ]
        ramp_min, ramp_max = 0.0, 1.0
    style_items = []
    for value, color, label in zip(
        class_values,
        legend_colors + [legend_colors[-1]],
        legend_labels + [legend_labels[-1]],
        strict=False,
    ):
        if len(style_items) >= len(class_values):
            break
        style_items.append(
            "    QgsColorRampShader.ColorRampItem("
            f"{value!r}, QColor({color!r}), {label!r}),"
        )

    style_code = f"""
from qgis.core import (
    QgsColorRampShader,
    QgsProject,
    QgsRasterShader,
    QgsSingleBandPseudoColorRenderer,
)
from qgis.PyQt.QtGui import QColor

layer = QgsProject.instance().mapLayer({layer_id!r})
provider = layer.dataProvider()
ramp_function = QgsColorRampShader({ramp_min!r}, {ramp_max!r})
ramp_function.setColorRampType(QgsColorRampShader.Discrete)
ramp_function.setColorRampItemList([
{chr(10).join(style_items)}
])
raster_shader = QgsRasterShader()
raster_shader.setRasterShaderFunction(ramp_function)
renderer = QgsSingleBandPseudoColorRenderer(provider, 1, raster_shader)
renderer.setClassificationMin({ramp_min!r})
renderer.setClassificationMax({ramp_max!r})
layer.setRenderer(renderer)
layer.triggerRepaint()
"""
    await _call_mcp_json(
        session,
        "execute_code",
        {
            "code": style_code,
            "timeout": 10,
        },
    )

    loaded_overlays = []
    for specification in sorted(
        overlay_specs,
        key=lambda item: item.z_order,
    ):
        loaded_overlays.append(
            await _add_overlay_layer(
                session,
                specification,
            )
        )

    layer_order = [
        item["id"]
        for item in sorted(
            loaded_overlays,
            key=lambda item: item["z_order"],
            reverse=True,
        )
    ] + [layer_id]
    await _call_mcp_json(
        session,
        "set_layer_order",
        {"layer_ids": layer_order},
    )

    layout_xmin, layout_ymin, layout_xmax, layout_ymax = (
        _padded_extent(xmin, ymin, xmax, ymax)
    )

    extent_result = await _call_mcp_json(
        session,
        "set_canvas_extent",
        {
            "xmin": layout_xmin,
            "ymin": layout_ymin,
            "xmax": layout_xmax,
            "ymax": layout_ymax,
            "crs": crs_value,
        },
    )

    await _call_mcp_json(
        session,
        "create_layout",
        {"name": layout_name},
    )
    await _call_mcp_json(
        session,
        "add_layout_map",
        {
            "layout_name": layout_name,
            "x": 10,
            "y": 20,
            "width": 277,
            "height": 145,
        },
    )
    await _call_mcp_json(
        session,
        "execute_code",
        {
            "code": _layout_extent_code(
                layout_name,
                layout_xmin,
                layout_ymin,
                layout_xmax,
                layout_ymax,
            ),
            "timeout": 10,
        },
    )
    if graticule_spec.enabled:
        await _call_mcp_json(
            session,
            "execute_code",
            {
                "code": _graticule_code(
                    layout_name,
                    graticule_spec,
                ),
                "timeout": 10,
            },
        )
    title_result = await _call_mcp_json(
        session,
        "add_layout_label",
        {
            "layout_name": layout_name,
            "text": "研究区滑坡易发性评价",
            "x": 10,
            "y": 3,
            "width": 277,
            "height": 12,
            "font_size": 17,
            "color": "#0f172a",
        },
    )
    await _call_mcp_json(
        session,
        "add_layout_picture",
        {
            "layout_name": layout_name,
            "path": str(NORTH_ARROW_PATH),
            "x": 271,
            "y": 24,
            "width": 12,
            "height": 15,
        },
    )
    await _call_mcp_json(
        session,
        "add_layout_label",
        {
            "layout_name": layout_name,
            "text": "图例",
            "x": 180,
            "y": 173,
            "width": 105,
            "height": 7,
            "font_size": 10,
            "color": "#0f172a",
        },
    )

    for index, (label, color) in enumerate(
        zip(legend_labels, legend_colors, strict=True)
    ):
        row_y = 181 + index * 5.0
        await _call_mcp_json(
            session,
            "add_layout_label",
            {
                "layout_name": layout_name,
                "text": "■",
                "x": 184,
                "y": row_y,
                "width": 5,
                "height": 5,
                "font_size": 11,
                "color": color,
            },
        )
        await _call_mcp_json(
            session,
            "add_layout_label",
            {
                "layout_name": layout_name,
                "text": label,
                "x": 191,
                "y": row_y,
                "width": 68,
                "height": 5,
                "font_size": 8,
                "color": "#0f172a",
            },
        )

    visible_legend_overlays = [
        item
        for item in loaded_overlays
        if item["show_in_legend"]
    ]
    if len(visible_legend_overlays) > 5:
        visible_legend_overlays = visible_legend_overlays[:4] + [
            {
                **visible_legend_overlays[-1],
                "name": f"其余 {len(visible_legend_overlays) - 4} 个图层",
                "style": {
                    **visible_legend_overlays[-1]["style"],
                    "legend_symbol": "…",
                    "line_color": "#475569",
                    "fill_color": "#475569",
                },
            }
        ]
    for index, overlay in enumerate(visible_legend_overlays):
        row_y = 181 + index * 5.0
        style = overlay["style"]
        symbol = style.get("legend_symbol", "■")
        symbol_color = (
            style.get("line_color")
            or style.get("fill_color")
            or "#475569"
        )
        await _call_mcp_json(
            session,
            "add_layout_label",
            {
                "layout_name": layout_name,
                "text": symbol,
                "x": 248,
                "y": row_y,
                "width": 6,
                "height": 5,
                "font_size": 10,
                "color": symbol_color,
            },
        )
        await _call_mcp_json(
            session,
            "add_layout_label",
            {
                "layout_name": layout_name,
                "text": overlay["name"],
                "x": 255,
                "y": row_y,
                "width": 37,
                "height": 5,
                "font_size": 7,
                "color": "#0f172a",
            },
        )

    await _call_mcp_json(
        session,
        "add_layout_scalebar",
        {
            "layout_name": layout_name,
            "x": 88,
            "y": 181,
            "width": 65,
            "height": 12,
            "style": "Single Box",
        },
    )
    await _call_mcp_json(
        session,
        "add_layout_label",
        {
            "layout_name": layout_name,
            "text": (
                f"模型：{model_label}  |  色带：五级分级\n"
                "概率为观测期发生概率估计，不是实测年均频率"
            ),
            "x": 10,
            "y": 190,
            "width": 110,
            "height": 13,
            "font_size": 7,
            "color": "#475569",
        },
    )

    title_uuid = title_result.get("uuid")
    if title_uuid:
        alignment_code = f"""
from qgis.PyQt.QtCore import Qt
layout = QgsProject.instance().layoutManager().layoutByName({layout_name!r})
target = next(
    item
    for item in layout.items()
    if item.uuid() == {title_uuid!r}
)
horizontal = getattr(Qt, "AlignHCenter", None)
vertical = getattr(Qt, "AlignVCenter", None)
if horizontal is None:
    horizontal = Qt.AlignmentFlag.AlignHCenter
if vertical is None:
    vertical = Qt.AlignmentFlag.AlignVCenter
target.setHAlign(horizontal)
target.setVAlign(vertical)
layout.refresh()
"""
        await _call_mcp_json(
            session,
            "execute_code",
            {
                "code": alignment_code,
                "timeout": 10,
            },
        )

    pdf_result = await _call_mcp_json(
        session,
        "export_layout",
        {
            "layout_name": layout_name,
            "path": str(pdf_path),
            "format": "pdf",
            "dpi": dpi,
        },
    )
    png_result = await _call_mcp_json(
        session,
        "export_layout",
        {
            "layout_name": layout_name,
            "path": str(png_path),
            "format": "png",
            "dpi": dpi,
        },
    )

    result = {
        "status": "success",
        "checkpoint": checkpoint,
        "layer": layer_result,
        "style": style_result,
        "extent": extent_result,
        "overlays": loaded_overlays,
        "removed_stale_layers": removed_layers,
        "graticule": graticule_spec.to_dict(),
        "layout_name": layout_name,
        "exports": {
            "pdf": {
                "path": str(pdf_path),
                **pdf_result,
            },
            "png": {
                "path": str(png_path),
                **png_result,
            },
        },
        "report": str(report_path),
        "note": (
            "专题图已导出；工程中保留一个经过样式处理的"
            "“滑坡易发性_模型”图层及叠加图层，尚未保存工程。"
        ),
    }
    report_path.write_text(
        json.dumps(result, ensure_ascii=False, indent=2),
        encoding="utf-8",
    )
    return result


async def _run_standalone() -> None:
    from mcp import ClientSession, StdioServerParameters
    from mcp.client.stdio import stdio_client

    server_params = StdioServerParameters(
        command=shutil.which("uvx") or "uvx",
        args=[
            "--from",
            "D:\\Users\\Lenovo\\Desktop\\QGIS_AI\\qgis-mcp-main.zip",
            "qgis-mcp-server",
        ],
    )

    async with stdio_client(server_params) as (read, write):
        async with ClientSession(read, write) as session:
            await session.initialize()
            result = await export_susceptibility_layout(session)
            print(json.dumps(result, ensure_ascii=False, indent=2))


if __name__ == "__main__":
    import asyncio

    asyncio.run(_run_standalone())
