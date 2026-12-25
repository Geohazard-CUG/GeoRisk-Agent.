from __future__ import annotations

import json
import os
from pathlib import Path
from urllib.parse import unquote, urlparse


GREEN_TO_RED_COLORS = (
    "#1A9850",
    "#91CF60",
    "#FFFFBF",
    "#FC8D59",
    "#D73027",
)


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
