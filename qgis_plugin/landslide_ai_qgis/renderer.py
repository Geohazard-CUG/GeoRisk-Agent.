from __future__ import annotations

import math

from qgis.core import (
    Qgis,
    QgsColorRampShader,
    QgsRasterLayer,
    QgsRasterShader,
    QgsSingleBandPseudoColorRenderer,
)
from qgis.PyQt.QtGui import QColor

from .backend import green_to_red_palette, quantile_breaks


def _sample_raster_values(
    layer: QgsRasterLayer,
    band: int,
    sample_size: int = 250_000,
) -> list[float]:
    provider = layer.dataProvider()
    if provider is None:
        raise ValueError("栅格图层没有可用数据提供器")

    extent = layer.extent()
    width = max(1, layer.width())
    height = max(1, layer.height())
    scale = min(1.0, math.sqrt(sample_size / (width * height)))
    block_width = max(1, round(width * scale))
    block_height = max(1, round(height * scale))
    block = provider.block(
        band,
        extent,
        block_width,
        block_height,
    )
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
    return values


def _equal_interval_values(
    minimum: float,
    maximum: float,
    class_count: int,
) -> list[float]:
    span = maximum - minimum
    if span <= 0:
        raise ValueError("栅格值为常数，无法执行五级分级渲染")
    return [
        minimum + span * index / class_count
        for index in range(class_count)
    ]


def _raster_extrema(
    layer: QgsRasterLayer,
    band: int,
    sampled_values: list[float],
) -> tuple[float, float]:
    try:
        import numpy as np

        provider = layer.dataProvider()
        width = layer.width()
        height = layer.height()
        if width * height > 6_000_000:
            return min(sampled_values), max(sampled_values)
        block = provider.block(
            band,
            layer.extent(),
            width,
            height,
        )
        if block is None or not block.isValid():
            return min(sampled_values), max(sampled_values)
        dtype_map = {
            Qgis.Byte: np.uint8,
            Qgis.UInt16: np.uint16,
            Qgis.Int16: np.int16,
            Qgis.UInt32: np.uint32,
            Qgis.Int32: np.int32,
            Qgis.Float32: np.float32,
            Qgis.Float64: np.float64,
        }
        dtype = dtype_map.get(block.dataType())
        if dtype is None:
            return min(sampled_values), max(sampled_values)
        values = np.frombuffer(
            bytes(block.data()),
            dtype=dtype,
        )
        valid = np.isfinite(values)
        if block.hasNoData():
            valid &= values != block.noDataValue()
        if not valid.any():
            return min(sampled_values), max(sampled_values)
        return (
            float(values[valid].min()),
            float(values[valid].max()),
        )
    except Exception:
        return min(sampled_values), max(sampled_values)


def apply_green_red_renderer(
    layer: QgsRasterLayer,
    classification: str = "quantile",
    class_count: int = 5,
    band: int = 1,
) -> dict:
    """Apply a discrete green-to-red renderer to a QGIS raster layer."""
    if not isinstance(layer, QgsRasterLayer) or not layer.isValid():
        raise TypeError("请选择一个有效的 QGIS 栅格图层")
    if band < 1 or band > layer.bandCount():
        raise ValueError(f"波段号必须在 1–{layer.bandCount()} 之间")
    if classification not in {
        "quantile",
        "equal_interval",
        "class",
        "continuous",
    }:
        raise ValueError(
            "classification 必须是 quantile、equal_interval、"
            "class 或 continuous"
        )

    values = _sample_raster_values(layer, band)
    if not values:
        raise ValueError("栅格没有可用的有限数值")
    data_minimum, data_maximum = _raster_extrema(
        layer,
        band,
        values,
    )

    palette = green_to_red_palette(class_count)
    if classification == "class":
        minimum = 0.5
        maximum = class_count + 0.5
        item_values = [float(index) for index in range(1, class_count + 1)]
    elif classification == "continuous":
        minimum = data_minimum
        maximum = data_maximum
        item_values = [
            minimum,
            *quantile_breaks(values, 5),
        ]
    elif classification == "equal_interval":
        minimum = data_minimum
        maximum = data_maximum
        item_values = _equal_interval_values(
            minimum,
            maximum,
            class_count,
        )
    else:
        minimum = data_minimum
        maximum = data_maximum
        item_values = [
            minimum,
            *quantile_breaks(values, class_count),
        ]

    items = [
        QgsColorRampShader.ColorRampItem(
            value,
            QColor(color),
            (
                f"{value:g}–{item_values[index + 1]:g}"
                if index + 1 < len(item_values)
                else f"{value:g} 以上"
            ),
        )
        for index, (value, color) in enumerate(
            zip(
                item_values,
                palette,
            )
        )
    ]
    shader_function = QgsColorRampShader(minimum, maximum)
    shader_function.setColorRampType(
        QgsColorRampShader.Interpolated
        if classification == "continuous"
        else QgsColorRampShader.Discrete
    )
    shader_function.setColorRampItemList(items)

    shader = QgsRasterShader()
    shader.setRasterShaderFunction(shader_function)
    renderer = QgsSingleBandPseudoColorRenderer(
        layer.dataProvider(),
        band,
        shader,
    )
    renderer.setClassificationMin(minimum)
    renderer.setClassificationMax(maximum)
    layer.setRenderer(renderer)
    layer.setOpacity(1.0)
    layer.triggerRepaint()

    return {
        "layer_id": layer.id(),
        "layer_name": layer.name(),
        "classification": classification,
        "class_count": class_count,
        "band": band,
        "minimum": minimum,
        "maximum": maximum,
        "item_values": item_values,
        "palette": palette,
        "sampled_values": len(values),
    }
