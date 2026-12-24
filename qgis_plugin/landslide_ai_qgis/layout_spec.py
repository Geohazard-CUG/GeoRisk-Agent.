from __future__ import annotations

from dataclasses import dataclass, field
from typing import Literal


Orientation = Literal["auto","landscape","portrait" ]

PAGE_SIZES_MM = {
    "A4": (210.0, 297.0),
    "A3": (297.0, 420.0),
}


@dataclass
class ElementBox:
    x: float
    y: float
    width: float
    height: float

    def validate(self, name: str) -> None:
        if self.width <= 0 or self.height <= 0:
            raise ValueError(f"{name} 的宽和高必须大于 0")
        if self.x < 0 or self.y < 0:
            raise ValueError(f"{name} 的坐标不能为负数")


@dataclass
class LayoutDesignSpec:
    title: str = "研究区滑坡风险评价"
    page_size: str = "A4"
    orientation: Orientation = "landscape"
    margin: float = 10.0
    source_mode: str = "class"
    title_box: ElementBox = field(
        default_factory=lambda: ElementBox(10, 8, 277, 12)
    )
    map_box: ElementBox = field(
        default_factory=lambda: ElementBox(10, 28, 200, 170)
    )
    scalebar_box: ElementBox = field(
        default_factory=lambda: ElementBox(80, 190, 50, 8)
    )
    north_arrow_box: ElementBox = field(
        default_factory=lambda: ElementBox(190, 32, 12, 16)
    )
    legend_box: ElementBox = field(
        default_factory=lambda: ElementBox(215, 32, 55, 30)
    )
    title_font_size: float = 17.0
    legend_title: str = "图例"
    scalebar_style: str = "Single Box"
    show_scalebar: bool = True
    show_north_arrow: bool = True
    show_legend: bool = True
    show_outer_border: bool = True
    border_color: str = "#334155"
    border_width: float = 0.35
    show_grid: bool = True
    grid_crs: str = "EPSG:4326"
    grid_interval_x: float = 10.0 / 60.0
    grid_interval_y: float = 10.0 / 60.0

    def validate(self) -> None:
        if self.page_size not in PAGE_SIZES_MM:
            raise ValueError("页面尺寸必须是 A4 或 A3")
        if self.orientation not in {"auto", "portrait", "landscape"}:
            raise ValueError("页面方向必须是 auto、portrait 或 landscape")
        if not self.title.strip():
            raise ValueError("图名不能为空")
        if self.margin < 0:
            raise ValueError("页边距不能为负数")
        if self.source_mode not in {"class", "probability", "map"}:
            raise ValueError(
                "成果类型必须是 class、probability 或 map"
            )
        if self.title_font_size <= 0:
            raise ValueError("图名字号必须大于 0")
        if self.border_width <= 0:
            raise ValueError("边框宽度必须大于 0")
        if self.grid_interval_x <= 0 or self.grid_interval_y <= 0:
            raise ValueError("格网间隔必须大于 0")
        self.map_box.validate("地图框")
        self.title_box.validate("图名框")
        if self.show_scalebar:
            self.scalebar_box.validate("比例尺")
        if self.show_north_arrow:
            self.north_arrow_box.validate("指北针")
        if self.show_legend:
            self.legend_box.validate("图例")
        page_width, page_height = page_dimensions(
            self.page_size,
            self.orientation,
            map_width=self.map_box.width,
            map_height=self.map_box.height,
        )
        if self.margin * 2 >= min(page_width, page_height):
            raise ValueError("页边距过大，无法生成有效页面边框")
        boxes = [
            ("图名框", self.title_box),
            ("地图框", self.map_box),
        ]
        if self.show_scalebar:
            boxes.append(("比例尺", self.scalebar_box))
        if self.show_north_arrow:
            boxes.append(("指北针", self.north_arrow_box))
        if self.show_legend:
            boxes.append(("图例", self.legend_box))
        for name, box in boxes:
            if box.x + box.width > page_width + 1e-6:
                raise ValueError(f"{name} 超出页面右边界")
            if box.y + box.height > page_height + 1e-6:
                raise ValueError(f"{name} 超出页面下边界")


def page_dimensions(
    page_size: str,
    orientation: Orientation = "auto",
    map_width: float = 1.0,
    map_height: float = 1.0,
) -> tuple[float, float]:
    if page_size not in PAGE_SIZES_MM:
        raise ValueError("页面尺寸必须是 A4 或 A3")
    short_side, long_side = PAGE_SIZES_MM[page_size]
    if orientation == "auto":
        orientation = (
            "landscape" if map_width >= map_height else "portrait"
        )
    if orientation == "landscape":
        return long_side, short_side
    if orientation == "portrait":
        return short_side, long_side
    raise ValueError("页面方向必须是 auto、portrait 或 landscape")
