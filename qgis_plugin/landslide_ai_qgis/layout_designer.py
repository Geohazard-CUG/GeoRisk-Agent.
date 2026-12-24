from __future__ import annotations

import math
from datetime import datetime
from pathlib import Path

from qgis.core import (
    QgsCoordinateReferenceSystem,
    QgsCoordinateTransform,
    QgsFillSymbol,
    QgsLayoutItemLabel,
    QgsLayoutItemMap,
    QgsLayoutItemMapGrid,
    QgsLayoutItemPicture,
    QgsLayoutItemScaleBar,
    QgsLayoutItemShape,
    QgsLayoutMeasurement,
    QgsLayoutPoint,
    QgsLayoutSize,
    QgsPrintLayout,
    QgsProject,
    QgsPointXY,
    QgsRasterLayer,
    QgsRectangle,
    QgsSettings,
    QgsUnitTypes,
    QgsLineSymbol,
)
from qgis.PyQt.QtCore import QEventLoop, Qt
from qgis.PyQt.QtGui import QColor, QFont
from qgis.PyQt.QtWidgets import (
    QCheckBox,
    QColorDialog,
    QComboBox,
    QDialogButtonBox,
    QDoubleSpinBox,
    QFormLayout,
    QGridLayout,
    QGroupBox,
    QHBoxLayout,
    QLabel,
    QLineEdit,
    QMessageBox,
    QPushButton,
    QScrollArea,
    QTabWidget,
    QSpinBox,
    QVBoxLayout,
    QWidget,
)

from .backend import green_to_red_palette, output_paths
from .layout_spec import ElementBox, LayoutDesignSpec, page_dimensions

try:
    from qgis.core import Qgis

    DISTANCE_KILOMETERS = Qgis.DistanceKilometers
except (ImportError, AttributeError):
    DISTANCE_KILOMETERS = QgsUnitTypes.DistanceKilometers


class LayoutDesignerDialog(QWidget):
    def __init__(
        self,
        iface,
        project_root: Path,
        plugin_dir: Path,
        embedded: bool = False,
        on_layout_created=None,
        map_layers_provider=None,
    ):
        super().__init__(None if embedded else iface.mainWindow())
        self.iface = iface
        self.project_root = Path(project_root)
        self.plugin_dir = Path(plugin_dir)
        self.embedded = bool(embedded)
        self.on_layout_created = on_layout_created
        self.map_layers_provider = map_layers_provider
        self.settings = QgsSettings()
        self._designer = None
        self._modal_result = 0
        self._modal_loop = None
        if self.embedded:
            self.setWindowFlags(Qt.Widget)
            from .ui_theme import WORKBENCH_STYLE

            self.setStyleSheet(WORKBENCH_STYLE)
        else:
            self.setWindowFlags(
                Qt.Dialog
                | Qt.WindowTitleHint
                | Qt.WindowCloseButtonHint
            )
        self.setWindowTitle("滑坡易发性出图设计器")
        self.resize(720, 820)
        self._build_ui()
        self._load_settings()
        if self.embedded and self.map_layers_provider is not None:
            map_index = self.source_combo.findData("map")
            if map_index >= 0:
                self.source_combo.setCurrentIndex(map_index)

    def exec_(self) -> int:
        """Show the widget modally for legacy non-embedded callers."""
        self._modal_result = 0
        self._modal_loop = QEventLoop(self)
        self.setWindowModality(Qt.ApplicationModal)
        self.show()
        self.raise_()
        self.activateWindow()
        self._modal_loop.exec_()
        self._modal_loop = None
        return self._modal_result

    def accept(self) -> None:
        self._modal_result = 1
        if self._modal_loop is not None:
            self._modal_loop.quit()
        self.hide()

    def reject(self) -> None:
        self._modal_result = 0
        if self._modal_loop is not None:
            self._modal_loop.quit()
        self.hide()

    def closeEvent(self, event) -> None:
        if self._modal_loop is not None:
            self._modal_result = 0
            self._modal_loop.quit()
        super().closeEvent(event)

    @staticmethod
    def _number_field(
        parent: QWidget,
        minimum: float,
        maximum: float,
        value: float,
        decimals: int = 1,
    ) -> QDoubleSpinBox:
        field = QDoubleSpinBox(parent)
        field.setRange(minimum, maximum)
        field.setDecimals(decimals)
        field.setValue(value)
        field.setSingleStep(1.0 if decimals == 1 else 0.01)
        return field

    def _element_fields(
        self,
        parent: QWidget,
        default: ElementBox,
    ) -> tuple[QDoubleSpinBox, QDoubleSpinBox, QDoubleSpinBox, QDoubleSpinBox]:
        layout = QGridLayout()
        layout.setHorizontalSpacing(6)
        layout.setVerticalSpacing(4)
        labels = ("X", "Y", "宽", "高")
        values = (default.x, default.y, default.width, default.height)
        fields = []
        for index, (label, value) in enumerate(zip(labels, values)):
            row = index // 2
            column = (index % 2) * 2
            layout.addWidget(QLabel(label, parent), row, column)
            field = self._number_field(parent, 0.0, 1000.0, value)
            layout.addWidget(field, row, column + 1)
            fields.append(field)
        parent_layout = parent.layout()
        if parent_layout is None:
            parent.setLayout(layout)
        else:
            parent_layout.addLayout(layout)
        return tuple(fields)

    def _build_ui(self):
        outer = QVBoxLayout(self)
        if self.embedded:
            header = QHBoxLayout()
            header.setContentsMargins(8, 8, 8, 4)
            header_title = QLabel("布局设计器", self)
            header_title.setStyleSheet(
                "font-size: 14px; font-weight: 400; color: #111827;"
            )
            header.addWidget(header_title)
            header.addStretch(1)
            self.hide_panel_button = QPushButton("关闭", self)
            self.hide_panel_button.setToolTip(
                "关闭出图设计器面板"
            )
            self.hide_panel_button.setMinimumWidth(64)
            self.hide_panel_button.clicked.connect(self.hide)
            header.addWidget(self.hide_panel_button)
            outer.addLayout(header)
        scroll = QScrollArea(self)
        scroll.setWidgetResizable(True)
        container = QWidget(scroll)
        form = QVBoxLayout(container)
        scroll.setWidget(container)
        outer.addWidget(scroll, 1)

        if not self.embedded:
            title_label = QLabel("布局设计器", container)
            title_label.setStyleSheet(
                "font-size: 14px; font-weight: 400; color: #111827;"
                " padding: 4px 2px 8px 2px;"
            )
            form.addWidget(title_label)

        tabs = QTabWidget(container)
        layout_page = QWidget(container)
        layout_page_layout = QVBoxLayout(layout_page)
        layout_page_layout.setContentsMargins(4, 4, 4, 4)
        legend_page = QWidget(container)
        legend_page_layout = QVBoxLayout(legend_page)
        legend_page_layout.setContentsMargins(4, 4, 4, 4)
        grid_page = QWidget(container)
        grid_page_layout = QVBoxLayout(grid_page)
        grid_page_layout.setContentsMargins(4, 4, 4, 4)

        page_group = QGroupBox("图幅与图名", container)
        page_form = QFormLayout(page_group)
        self.title_edit = QLineEdit(page_group)
        self.title_font_size = QSpinBox(page_group)
        self.title_font_size.setRange(6, 72)
        self.title_font_size.setValue(17)
        self.page_size_combo = QComboBox(page_group)
        self.page_size_combo.addItems(["A4", "A3"])
        self.orientation_combo = QComboBox(page_group)
        self.orientation_combo.addItem("自动", "auto")
        self.orientation_combo.addItem("横向", "landscape")
        self.orientation_combo.addItem("纵向", "portrait")
        self.source_combo = QComboBox(page_group)
        self.source_combo.addItem("当前地图视图图层", "map")
        self.source_combo.addItem("五级分类栅格（绿→红）", "class")
        self.source_combo.addItem("连续概率栅格（五级分位）", "probability")
        if self.map_layers_provider is not None:
            self.source_combo.setCurrentIndex(
                self.source_combo.findData("map")
            )
        self.margin_field = self._number_field(page_group, 0, 50, 10)
        page_form.addRow("图名", self.title_edit)
        page_form.addRow("图名字号", self.title_font_size)
        page_form.addRow("纸张", self.page_size_combo)
        page_form.addRow("方向", self.orientation_combo)
        page_form.addRow("成果类型", self.source_combo)
        page_form.addRow("页边距 / mm", self.margin_field)
        layout_page_layout.addWidget(page_group)

        title_group = QGroupBox("图名框 / mm", container)
        QVBoxLayout(title_group)
        self.title_fields = self._element_fields(
            title_group,
            ElementBox(10, 8, 190, 12),
        )
        layout_page_layout.addWidget(title_group)

        map_group = QGroupBox("地图框 / mm", container)
        QVBoxLayout(map_group)
        self.map_fields = self._element_fields(
            map_group,
            ElementBox(10, 28, 190, 250),
        )
        layout_page_layout.addWidget(map_group)

        scale_group = QGroupBox("比例尺", container)
        scale_layout = QVBoxLayout(scale_group)
        self.show_scalebar = QCheckBox("显示比例尺", scale_group)
        self.show_scalebar.setChecked(True)
        scale_layout.addWidget(self.show_scalebar)
        self.scalebar_style = QComboBox(scale_group)
        self.scalebar_style.addItems(
            ["Single Box", "Double Box", "Line Ticks Middle", "Line Ticks Up"]
        )
        scale_layout.addWidget(self.scalebar_style)
        self.scalebar_fields = self._element_fields(
            scale_group,
            ElementBox(70, 265, 50, 8),
        )
        legend_page_layout.addWidget(scale_group)

        north_group = QGroupBox("指北针", container)
        north_layout = QVBoxLayout(north_group)
        self.show_north_arrow = QCheckBox("显示指北针", north_group)
        self.show_north_arrow.setChecked(True)
        north_layout.addWidget(self.show_north_arrow)
        self.north_arrow_fields = self._element_fields(
            north_group,
            ElementBox(180, 32, 10, 14),
        )
        legend_page_layout.addWidget(north_group)

        legend_group = QGroupBox("图例", container)
        legend_layout = QVBoxLayout(legend_group)
        self.show_legend = QCheckBox("显示图例", legend_group)
        self.show_legend.setChecked(True)
        self.legend_title_edit = QLineEdit("图例", legend_group)
        legend_layout.addWidget(self.show_legend)
        legend_layout.addWidget(self.legend_title_edit)
        self.legend_fields = self._element_fields(
            legend_group,
            ElementBox(15, 230, 60, 26),
        )
        legend_page_layout.addWidget(legend_group)

        grid_group = QGroupBox("格网与边框", container)
        grid_form = QFormLayout(grid_group)
        self.show_grid = QCheckBox("显示经纬网", grid_group)
        self.show_grid.setChecked(True)
        self.grid_crs_edit = QLineEdit("EPSG:4326", grid_group)
        self.grid_x_field = self._number_field(
            grid_group, 0.001, 100, 10.0 / 60.0, 6
        )
        self.grid_y_field = self._number_field(
            grid_group, 0.001, 100, 10.0 / 60.0, 6
        )
        self.show_outer_border = QCheckBox("显示页面外边框", grid_group)
        self.show_outer_border.setChecked(True)
        self.border_width_field = self._number_field(
            grid_group, 0.05, 5, 0.35, 2
        )
        self.border_color = "#334155"
        self.border_color_button = QPushButton("选择边框颜色", grid_group)
        self.border_color_button.clicked.connect(self._choose_border_color)
        grid_form.addRow(self.show_grid)
        grid_form.addRow("格网 CRS", self.grid_crs_edit)
        grid_form.addRow("经度间隔 / 度（10分=0.166667）", self.grid_x_field)
        grid_form.addRow("纬度间隔 / 度（10分=0.166667）", self.grid_y_field)
        grid_form.addRow(self.show_outer_border)
        grid_form.addRow("边框宽度 / mm", self.border_width_field)
        grid_form.addRow(self.border_color_button)
        grid_page_layout.addWidget(grid_group)
        layout_page_layout.addStretch(1)
        legend_page_layout.addStretch(1)
        grid_page_layout.addStretch(1)
        tabs.addTab(layout_page, "布局")
        tabs.addTab(legend_page, "图例")
        tabs.addTab(grid_page, "格网")
        form.addWidget(tabs, 1)
        form.addStretch(1)

        hint = QLabel(
            (
                "生成布局后会自动刷新右侧“布局预览”，"
                "可在预览页导出 PNG 或 PDF。"
                if self.embedded
                else "生成后会打开 QGIS 原生布局设计器。可继续拖拽、"
                "缩放、修改字体和样式，并从设计器导出 PNG、PDF 或 SVG。"
            ),
            self,
        )
        hint.setWordWrap(True)
        outer.addWidget(hint)

        buttons = QDialogButtonBox(self)
        generate = buttons.addButton(
            (
                "生成布局并刷新预览"
                if self.embedded
                else "生成并打开布局设计器"
            ),
            QDialogButtonBox.AcceptRole,
        )
        if not self.embedded:
            buttons.addButton(QDialogButtonBox.Cancel)
        generate.clicked.connect(self.generate_layout)
        buttons.rejected.connect(self.reject)
        outer.addWidget(buttons)

    def _choose_border_color(self):
        color = QColorDialog.getColor(
            QColor(self.border_color),
            self,
            "选择边框颜色",
        )
        if color.isValid():
            self.border_color = color.name()

    @staticmethod
    def _box(fields) -> ElementBox:
        return ElementBox(
            *(field.value() for field in fields)
        )

    def _spec_from_ui(self) -> LayoutDesignSpec:
        spec = LayoutDesignSpec(
            title=self.title_edit.text().strip(),
            page_size=self.page_size_combo.currentText(),
            orientation=self.orientation_combo.currentData(),
            margin=self.margin_field.value(),
            source_mode=self.source_combo.currentData(),
            title_box=self._box(self.title_fields),
            map_box=self._box(self.map_fields),
            scalebar_box=self._box(self.scalebar_fields),
            north_arrow_box=self._box(self.north_arrow_fields),
            legend_box=self._box(self.legend_fields),
            title_font_size=float(self.title_font_size.value()),
            legend_title=self.legend_title_edit.text().strip() or "图例",
            scalebar_style=self.scalebar_style.currentText(),
            show_scalebar=self.show_scalebar.isChecked(),
            show_north_arrow=self.show_north_arrow.isChecked(),
            show_legend=self.show_legend.isChecked(),
            show_outer_border=self.show_outer_border.isChecked(),
            border_color=self.border_color,
            border_width=self.border_width_field.value(),
            show_grid=self.show_grid.isChecked(),
            grid_crs=self.grid_crs_edit.text().strip(),
            grid_interval_x=self.grid_x_field.value(),
            grid_interval_y=self.grid_y_field.value(),
        )
        spec.validate()
        return spec

    def _layout_layers(
        self,
        spec: LayoutDesignSpec,
    ) -> tuple[list, object, object]:
        if spec.source_mode == "map":
            if self.map_layers_provider is None:
                raise ValueError("当前地图图层数据源不可用")
            provider_result = self.map_layers_provider()
            if len(provider_result) >= 3:
                layers, extent, map_crs = provider_result
            else:
                layers, extent = provider_result
                map_crs = layers[0].crs() if layers else None
            layers = [
                layer for layer in layers
                if layer is not None and layer.isValid()
            ]
            if not layers:
                raise ValueError(
                    "当前地图视图没有可用的出图图层，请先刷新地图"
                )
            project = QgsProject.instance()
            for layer in layers:
                if project.mapLayer(layer.id()) is None:
                    project.addMapLayer(layer, False)
            if extent is None:
                extent = self._combined_extent(layers)
            if map_crs is None or not map_crs.isValid():
                map_crs = layers[0].crs()
            return layers, extent, map_crs

        probability_path, class_path = output_paths(self.project_root)
        path = (
            class_path
            if spec.source_mode == "class"
            else probability_path
        )
        if not path.is_file():
            raise FileNotFoundError(
                f"缺少出图栅格：{path}。请先完成易发性预测。"
            )
        target = path.resolve()
        name = (
            "滑坡易发性_出图分类"
            if spec.source_mode == "class"
            else "滑坡易发性_出图概率"
        )
        project = QgsProject.instance()
        for layer in project.mapLayers().values():
            if not isinstance(layer, QgsRasterLayer) or layer.name() != name:
                continue
            try:
                source = Path(layer.source().split("|", 1)[0]).resolve()
            except OSError:
                continue
            if source == target:
                return [layer], layer.extent(), layer.crs()

        layer = QgsRasterLayer(str(path), name, "gdal")
        if not layer.isValid():
            raise ValueError(f"无法加载出图栅格：{path}")
        from .renderer import apply_green_red_renderer

        apply_green_red_renderer(
            layer,
            classification=(
                        "class"
                        if spec.source_mode == "class"
                        else "continuous"
            ),
        )
        project.addMapLayer(layer, False)
        return [layer], layer.extent(), layer.crs()

    @staticmethod
    def _combined_extent(layers):
        extent = None
        for layer in layers:
            current = layer.extent()
            if current.isEmpty():
                continue
            extent = QgsRectangle(current) if extent is None else extent
            if extent is not current:
                extent.combineExtentWith(current)
        return extent

    def _add_title(self, layout, spec: LayoutDesignSpec):
        label = QgsLayoutItemLabel(layout)
        label.setCustomProperty("landslide_role", "title")
        label.setText(spec.title)
        font = QFont("等线")
        font.setPointSizeF(spec.title_font_size)
        font.setBold(True)
        label.setFont(font)
        label.setZValue(100)
        label.setHAlign(Qt.AlignHCenter)
        label.setVAlign(Qt.AlignVCenter)
        layout.addLayoutItem(label)
        label.attemptMove(
            QgsLayoutPoint(
                spec.title_box.x,
                spec.title_box.y,
                QgsUnitTypes.LayoutMillimeters,
            )
        )
        label.attemptResize(
            QgsLayoutSize(
                spec.title_box.width,
                spec.title_box.height,
                QgsUnitTypes.LayoutMillimeters,
            )
        )

    def _add_legend(self, layout, map_item, layers, spec: LayoutDesignSpec):
        colors = green_to_red_palette(5)
        labels = (
            "极低易发区",
            "低易发区",
            "中易发区",
            "高易发区",
            "极高易发区",
        )
        rows = []
        for index in range(0, 5, 2):
            cells = []
            for offset in range(2):
                item_index = index + offset
                if item_index >= 5:
                    cells.extend(["", ""])
                    continue
                cells.extend(
                    [
                        (
                            "<td style='background:"
                            f"{colors[item_index]}; width:12px;'>"
                            "&nbsp;</td>"
                        ),
                        f"<td style='padding-right:6px;'>{labels[item_index]}</td>",
                    ]
                )
            rows.append("<tr>" + "".join(cells) + "</tr>")

        legend_label = QgsLayoutItemLabel(layout)
        legend_label.setCustomProperty("landslide_role", "legend")
        legend_label.setZValue(80)
        legend_label.setMode(QgsLayoutItemLabel.ModeHtml)
        legend_label.setFont(QFont("等线", 8))
        legend_label.setBackgroundEnabled(True)
        legend_label.setBackgroundColor(QColor(255, 255, 255))
        legend_label.setFrameEnabled(True)
        legend_label.setFrameStrokeColor(QColor("#111111"))
        legend_label.setFrameStrokeWidth(
            QgsLayoutMeasurement(
                0.15,
                QgsUnitTypes.LayoutMillimeters,
            )
        )
        legend_label.setText(
            "<div style=\"font-family:'等线'; font-size:8.5pt;"
            " line-height:1.2;\">"
            f"<b>{spec.legend_title}</b><br/>"
            "<b>易发性结果</b>"
            "<table cellspacing='3' cellpadding='1'>"
            + "".join(rows)
            + "</table></div>"
        )
        if hasattr(legend_label, "setMargin"):
            legend_label.setMargin(0.8)
        layout.addLayoutItem(legend_label)
        legend_label.attemptMove(
            QgsLayoutPoint(
                spec.legend_box.x,
                spec.legend_box.y,
                QgsUnitTypes.LayoutMillimeters,
            )
        )
        legend_label.attemptResize(
            QgsLayoutSize(
                spec.legend_box.width,
                spec.legend_box.height,
                QgsUnitTypes.LayoutMillimeters,
            )
        )

    def _add_scalebar(self, layout, map_item, spec: LayoutDesignSpec):
        background = QgsLayoutItemShape(layout)
        background.setShapeType(QgsLayoutItemShape.Rectangle)
        background.setZValue(59)
        background.setSymbol(
            QgsFillSymbol.createSimple(
                {
                    "style": "solid",
                    "color": "255,255,255,255",
                    "outline_style": "no",
                }
            )
        )
        layout.addLayoutItem(background)
        background.attemptMove(
            QgsLayoutPoint(
                max(spec.map_box.x, spec.scalebar_box.x - 1.0),
                max(spec.map_box.y, spec.scalebar_box.y - 1.0),
                QgsUnitTypes.LayoutMillimeters,
            )
        )
        background.attemptResize(
            QgsLayoutSize(
                spec.scalebar_box.width + 2.0,
                spec.scalebar_box.height + 2.0,
                QgsUnitTypes.LayoutMillimeters,
            )
        )
        scalebar = QgsLayoutItemScaleBar(layout)
        scalebar.setCustomProperty("landslide_role", "scalebar")
        scalebar.setZValue(60)
        scalebar.setLinkedMap(map_item)
        scalebar.setUnits(DISTANCE_KILOMETERS)
        scalebar.setUnitLabel("km")
        scalebar.setNumberOfSegments(2)
        scalebar.setNumberOfSegmentsLeft(0)
        try:
            scalebar.setStyle(spec.scalebar_style)
        except Exception:
            pass
        layout.addLayoutItem(scalebar)
        scalebar.applyDefaultSize()
        scalebar.attemptMove(
            QgsLayoutPoint(
                spec.scalebar_box.x,
                spec.scalebar_box.y,
                QgsUnitTypes.LayoutMillimeters,
            )
        )
        scalebar.attemptResize(
            QgsLayoutSize(
                spec.scalebar_box.width,
                spec.scalebar_box.height,
                QgsUnitTypes.LayoutMillimeters,
            )
        )

    def _add_north_arrow(self, layout, spec: LayoutDesignSpec):
        picture = QgsLayoutItemPicture(layout)
        picture.setCustomProperty("landslide_role", "north_arrow")
        picture.setZValue(60)
        picture.setPicturePath(
            str(self.plugin_dir / "assets" / "north_arrow.svg")
        )
        picture.setMode(QgsLayoutItemPicture.FormatSVG)
        layout.addLayoutItem(picture)
        picture.attemptMove(
            QgsLayoutPoint(
                spec.north_arrow_box.x,
                spec.north_arrow_box.y,
                QgsUnitTypes.LayoutMillimeters,
            )
        )
        picture.attemptResize(
            QgsLayoutSize(
                spec.north_arrow_box.width,
                spec.north_arrow_box.height,
                QgsUnitTypes.LayoutMillimeters,
            )
        )

    def _add_grid(self, map_item, map_box: ElementBox, spec: LayoutDesignSpec):
        del map_box
        grid = QgsLayoutItemMapGrid("经纬网", map_item)
        map_item.grids().addGrid(grid)
        grid.setEnabled(True)
        grid.setCrs(QgsCoordinateReferenceSystem(spec.grid_crs))
        grid.setUnits(QgsLayoutItemMapGrid.MapUnit)
        grid.setIntervalX(spec.grid_interval_x)
        grid.setIntervalY(spec.grid_interval_y)
        # 不要格网线
        # grid.setStyle(QgsLayoutItemMapGrid.FrameAnnotationsOnly)
        # 使用实线格网
        grid.setStyle(QgsLayoutItemMapGrid.Solid)

        # grid.setGridLineColor(QColor(100, 100, 100, 120))  # RGBA，最后一位是透明度
        # # 线条宽度（布局单位，mm）
        # grid.setGridLineWidth(0.2)

        # 构建一个描述虚线样式的字典
        dash_map = {
            "line_color": "100,100,100,180",  # 灰色，半透明
            "line_style": "dash",              # 关键：指定为虚线
            "line_width": "0.2",               # 线宽 (mm)
            "dash_pattern": "4,2",             # 可选：自定义虚线段长与间隔 (mm)
        }
        # 创建虚线符号并应用到网格
        dash_symbol = QgsLineSymbol.createSimple(dash_map)
        grid.setLineSymbol(dash_symbol)

        grid.setFrameStyle(QgsLayoutItemMapGrid.ExteriorTicks)
        grid.setFrameSideFlags(
            QgsLayoutItemMapGrid.FrameTop
            | QgsLayoutItemMapGrid.FrameRight
            | QgsLayoutItemMapGrid.FrameBottom
            | QgsLayoutItemMapGrid.FrameLeft
        )
        grid.setFrameWidth(2.2)
        grid.setFrameMargin(0.0)
        grid.setFramePenSize(0.35)
        grid.setFramePenColor(QColor("#111111"))

        font = QFont("等线")
        font.setPointSizeF(7.0)
        font.setBold(True)
        grid.setAnnotationEnabled(True)
        grid.setAnnotationFont(font)
        grid.setAnnotationFontColor(QColor("#111111"))
        grid.setAnnotationFrameDistance(1.5)
        grid.setAnnotationFormat(
            QgsLayoutItemMapGrid.DegreeMinuteSecond
        )
        grid.setAnnotationPrecision(0)
        grid.setRotatedAnnotationsEnabled(False)
        for side in (
            QgsLayoutItemMapGrid.Top,
            QgsLayoutItemMapGrid.Bottom,
        ):
            grid.setAnnotationDisplay(
                QgsLayoutItemMapGrid.LongitudeOnly,
                side,
            )
            grid.setAnnotationPosition(
                QgsLayoutItemMapGrid.OutsideMapFrame,
                side,
            )
            grid.setAnnotationDirection(
                QgsLayoutItemMapGrid.Horizontal,
                side,
            )
        for side in (
            QgsLayoutItemMapGrid.Left,
            QgsLayoutItemMapGrid.Right,
        ):
            grid.setAnnotationDisplay(
                QgsLayoutItemMapGrid.LatitudeOnly,
                side,
            )
            grid.setAnnotationPosition(
                QgsLayoutItemMapGrid.OutsideMapFrame,
                side,
            )
            grid.setAnnotationDirection(
                QgsLayoutItemMapGrid.Vertical,
                side,
            )

    def _coordinate_ticks(
        self,
        map_item,
        spec: LayoutDesignSpec,
    ):
        grid_crs = QgsCoordinateReferenceSystem(spec.grid_crs)
        map_crs = map_item.crs()
        to_grid = QgsCoordinateTransform(
            map_crs,
            grid_crs,
            QgsProject.instance(),
        )
        to_map = QgsCoordinateTransform(
            grid_crs,
            map_crs,
            QgsProject.instance(),
        )
        map_extent = map_item.extent()
        geographic_extent = to_grid.transformBoundingBox(map_extent)

        def values_between(minimum, maximum, step):
            if step <= 0:
                return []
            first = math.ceil((minimum - 1e-9) / step) * step
            values = []
            value = first
            while value <= maximum + 1e-9:
                values.append(value)
                value += step
            return values

        center = geographic_extent.center()
        longitude_ticks = []
        for value in values_between(
            geographic_extent.xMinimum(),
            geographic_extent.xMaximum(),
            spec.grid_interval_x,
        ):
            point = to_map.transform(
                QgsPointXY(value, center.y())
            )
            fraction = (
                (point.x() - map_extent.xMinimum())
                / map_extent.width()
            )
            if -1e-6 <= fraction <= 1.0 + 1e-6:
                longitude_ticks.append((value, fraction))

        latitude_ticks = []
        for value in values_between(
            geographic_extent.yMinimum(),
            geographic_extent.yMaximum(),
            spec.grid_interval_y,
        ):
            point = to_map.transform(
                QgsPointXY(center.x(), value)
            )
            fraction = (
                (point.y() - map_extent.yMinimum())
                / map_extent.height()
            )
            if -1e-6 <= fraction <= 1.0 + 1e-6:
                latitude_ticks.append((value, fraction))
        return longitude_ticks, latitude_ticks

    @staticmethod
    def _dms(value: float, longitude: bool) -> str:
        hemisphere = (
            ("E" if value >= 0 else "W")
            if longitude
            else ("N" if value >= 0 else "S")
        )
        absolute = abs(value)
        total_seconds = int(round(absolute * 3600.0))
        degrees, remainder = divmod(total_seconds, 3600)
        minutes, seconds = divmod(remainder, 60)
        if longitude:
            return f"{degrees}°{minutes}′{seconds}″{hemisphere}"
        return f"{hemisphere}{degrees}°{minutes}′{seconds}″"

    def _add_coordinate_labels(
        self,
        layout,
        map_item,
        spec: LayoutDesignSpec,
    ):
        longitude_ticks, latitude_ticks = self._coordinate_ticks(
            map_item,
            spec,
        )

        font = QFont("等线")
        font.setPointSizeF(7.0)
        font.setBold(True)

        def add_label(
            text,
            x,
            y,
            width,
            height,
            alignment,
            rotation=0.0,
        ):
            item = QgsLayoutItemLabel(layout)
            item.setZValue(100)
            item.setText(text)
            item.setFont(font)
            item.setHAlign(alignment)
            item.setVAlign(Qt.AlignVCenter)
            layout.addLayoutItem(item)
            item.attemptMove(
                QgsLayoutPoint(
                    x,
                    y,
                    QgsUnitTypes.LayoutMillimeters,
                )
            )
            item.attemptResize(
                QgsLayoutSize(
                    width,
                    height,
                    QgsUnitTypes.LayoutMillimeters,
                )
            )
            item.setItemRotation(rotation, True)

        box = spec.map_box
        page_width, _ = page_dimensions(
            spec.page_size,
            spec.orientation,
            spec.map_box.width,
            spec.map_box.height,
        )
        for value, fraction in longitude_ticks:
            label_width = 32.0
            x = box.x + fraction * box.width - label_width / 2.0
            x = min(
                max(x, 11.0),
                page_width - 11.0 - label_width,
            )
            text = self._dms(value, longitude=True)
            add_label(
                text,
                x,
                box.y - 8.0,
                label_width,
                5.5,
                Qt.AlignHCenter,
            )
            add_label(
                text,
                x,
                box.y + box.height + 2.0,
                label_width,
                5.5,
                Qt.AlignHCenter,
            )

        for value, fraction in latitude_ticks:
            y = box.y + (1.0 - fraction) * box.height - 2.75
            text = self._dms(value, longitude=False)
            add_label(
                text,
                box.x - 18.0,
                y,
                20.0,
                5.5,
                Qt.AlignCenter,
                rotation=270.0,
            )
            add_label(
                text,
                box.x + box.width + 1.0,
                y,
                20.0,
                5.5,
                Qt.AlignCenter,
                rotation=90.0,
            )

    def _add_outer_border(self, layout, spec: LayoutDesignSpec):
        page_width, page_height = page_dimensions(
            spec.page_size,
            spec.orientation,
            spec.map_box.width,
            spec.map_box.height,
        )
        border = QgsLayoutItemShape(layout)
        border.setZValue(200)
        border.setShapeType(QgsLayoutItemShape.Rectangle)
        border.setSymbol(
            QgsFillSymbol.createSimple(
                {
                    "style": "no",
                    "outline_style": "solid",
                    "outline_color": spec.border_color,
                    "outline_width": str(spec.border_width),
                }
            )
        )
        layout.addLayoutItem(border)
        border.attemptMove(
            QgsLayoutPoint(
                spec.margin,
                spec.margin,
                QgsUnitTypes.LayoutMillimeters,
            )
        )
        border.attemptResize(
            QgsLayoutSize(
                page_width - 2 * spec.margin,
                page_height - 2 * spec.margin,
                QgsUnitTypes.LayoutMillimeters,
            )
        )

    def generate_layout(self):
        # 先执行设置迁移，确保使用新的默认坐标
        self._migrate_settings_if_needed()
        try:
            spec = self._spec_from_ui()
            layers, extent, layout_crs = self._layout_layers(spec)
            if extent is None or extent.isEmpty():
                raise ValueError("当前出图数据没有有效范围")
            self._save_settings()
            project = QgsProject.instance()
            layout = QgsPrintLayout(project)
            layout.initializeDefaults()
            layout.setName(
                f"滑坡易发性出图_{datetime.now():%Y%m%d_%H%M%S}"
            )
            page_width, page_height = page_dimensions(
                spec.page_size,
                spec.orientation,
                spec.map_box.width,
                spec.map_box.height,
            )
            layout.pageCollection().page(0).setPageSize(
                QgsLayoutSize(
                    page_width,
                    page_height,
                    QgsUnitTypes.LayoutMillimeters,
                )
            )

            map_item = QgsLayoutItemMap(layout)
            map_item.setCustomProperty("landslide_role", "map")
            if layout_crs is not None and layout_crs.isValid():
                map_item.setCrs(layout_crs)
            map_item.setBackgroundColor(QColor("#FFFFFF"))
            map_item.setFrameEnabled(True)
            map_item.setFrameStrokeColor(QColor(spec.border_color))
            map_item.setFrameStrokeWidth(
                QgsLayoutMeasurement(
                    spec.border_width,
                    QgsUnitTypes.LayoutMillimeters,
                )
            )
            layout.addLayoutItem(map_item)
            map_item.attemptMove(
                QgsLayoutPoint(
                    spec.map_box.x,
                    spec.map_box.y,
                    QgsUnitTypes.LayoutMillimeters,
                )
            )
            map_item.attemptResize(
                QgsLayoutSize(
                    spec.map_box.width,
                    spec.map_box.height,
                    QgsUnitTypes.LayoutMillimeters,
                )
            )
            map_item.setLayers(layers)
            map_item.zoomToExtent(extent)

            self._add_title(layout, spec)
            if spec.show_grid:
                self._add_grid(map_item, spec.map_box, spec)
            if spec.show_legend:
                self._add_legend(layout, map_item, layers, spec)
            if spec.show_scalebar:
                self._add_scalebar(layout, map_item, spec)
            if spec.show_north_arrow:
                self._add_north_arrow(layout, spec)
            if spec.show_outer_border:
                self._add_outer_border(layout, spec)

            project.layoutManager().addLayout(layout)
            layout.refresh()
            if self.embedded and self.on_layout_created is not None:
                self.on_layout_created(layout)
                return
            if hasattr(self.iface, "openLayoutDesigner"):
                self.iface.openLayoutDesigner(layout)
            else:
                from qgis.gui import QgsLayoutDesignerDialog

                self._designer = QgsLayoutDesignerDialog(
                    self.iface.mainWindow()
                )
                self._designer.setCurrentLayout(layout)
                self._designer.show()
            if not self.embedded:
                self.accept()
        except Exception as error:
            QMessageBox.warning(self, "无法生成布局", str(error))

    def _load_settings(self):
        # 执行设置迁移
        self._migrate_settings_if_needed()
        
        defaults = LayoutDesignSpec()
        layout_defaults_version = self.settings.value(
            "landslide_ai/layout/defaults_version",
            0,
            type=int,
        )
        
        # 版本8迁移已在_migrate_settings_if_needed中处理
        self.title_edit.setText(
            self.settings.value(
                "landslide_ai/layout/title",
                defaults.title,
                type=str,
            )
        )
        self.title_font_size.setValue(
            self.settings.value(
                "landslide_ai/layout/title_font_size",
                int(defaults.title_font_size),
                type=int,
            )
        )
        page = self.settings.value(
            "landslide_ai/layout/page_size", "A4", type=str
        )
        self.page_size_combo.setCurrentText(page)
        orientation = self.settings.value(
            "landslide_ai/layout/orientation", "landscape", type=str
        )
        index = self.orientation_combo.findData(orientation)
        if index >= 0:
            self.orientation_combo.setCurrentIndex(index)
        source = self.settings.value(
            "landslide_ai/layout/source_mode", "class", type=str
        )
        index = self.source_combo.findData(source)
        if index >= 0:
            self.source_combo.setCurrentIndex(index)
        self.margin_field.setValue(
            self.settings.value(
                "landslide_ai/layout/margin",
                defaults.margin,
                type=float,
            )
        )
        self._load_fields("title", self.title_fields, defaults.title_box)
        self._load_fields("map", self.map_fields, defaults.map_box)
        self._load_fields(
            "scalebar", self.scalebar_fields, defaults.scalebar_box
        )
        self._load_fields(
            "north_arrow",
            self.north_arrow_fields,
            defaults.north_arrow_box,
        )
        if layout_defaults_version < 7:
            for field, value in zip(
                self.legend_fields,
                (
                    defaults.legend_box.x,
                    defaults.legend_box.y,
                    defaults.legend_box.width,
                    defaults.legend_box.height,
                ),
            ):
                field.setValue(value)
        else:
            self._load_fields(
                "legend",
                self.legend_fields,
                defaults.legend_box,
            )
        self.show_scalebar.setChecked(
            self.settings.value(
                "landslide_ai/layout/show_scalebar", True, type=bool
            )
        )
        self.show_north_arrow.setChecked(
            self.settings.value(
                "landslide_ai/layout/show_north_arrow", True, type=bool
            )
        )
        self.show_legend.setChecked(
            self.settings.value(
                "landslide_ai/layout/show_legend", True, type=bool
            )
        )
        self.show_outer_border.setChecked(
            self.settings.value(
                "landslide_ai/layout/show_outer_border",
                True,
                type=bool,
            )
        )
        self.show_grid.setChecked(
            self.settings.value(
                "landslide_ai/layout/show_grid", True, type=bool
            )
        )
        self.legend_title_edit.setText(
            self.settings.value(
                "landslide_ai/layout/legend_title",
                defaults.legend_title,
                type=str,
            )
        )
        self.scalebar_style.setCurrentText(
            self.settings.value(
                "landslide_ai/layout/scalebar_style",
                defaults.scalebar_style,
                type=str,
            )
        )
        self.grid_crs_edit.setText(
            self.settings.value(
                "landslide_ai/layout/grid_crs",
                defaults.grid_crs,
                type=str,
            )
        )
        self.grid_x_field.setValue(
            defaults.grid_interval_x
            if layout_defaults_version < 5
            else self.settings.value(
                "landslide_ai/layout/grid_x",
                defaults.grid_interval_x,
                type=float,
            )
        )
        self.grid_y_field.setValue(
            defaults.grid_interval_y
            if layout_defaults_version < 5
            else self.settings.value(
                "landslide_ai/layout/grid_y",
                defaults.grid_interval_y,
                type=float,
            )
        )
        self.border_width_field.setValue(
            self.settings.value(
                "landslide_ai/layout/border_width",
                defaults.border_width,
                type=float,
            )
        )
        self.border_color = self.settings.value(
            "landslide_ai/layout/border_color",
            defaults.border_color,
            type=str,
        )

    def _load_fields(self, prefix, fields, default: ElementBox):
        values = (default.x, default.y, default.width, default.height)
        layout_version = self.settings.value(
            "landslide_ai/layout/defaults_version",
            0,
            type=int,
        )
        for name, field, value in zip(
            ("x", "y", "width", "height"),
            fields,
            values,
        ):
            field.setValue(
                value
                if layout_version < 5
                else self.settings.value(
                    f"landslide_ai/layout/{prefix}_{name}",
                    value,
                    type=float,
                )
            )

    def _save_fields(self, prefix, fields):
        for name, field in zip(
            ("x", "y", "width", "height"),
            fields,
        ):
            self.settings.setValue(
                f"landslide_ai/layout/{prefix}_{name}",
                field.value(),
            )


    def _migrate_settings_if_needed(self):
        """检查并执行设置迁移"""
        layout_defaults_version = self.settings.value(
            "landslide_ai/layout/defaults_version",
            0,
            type=int,
        )
        
        # 版本8: 修复纵向布局超出问题,重置所有坐标
        if layout_defaults_version < 8:
            # 清除旧的坐标设置
            for prefix in ["title", "map", "scalebar", "north_arrow", "legend"]:
                for coord in ["x", "y", "width", "height"]:
                    self.settings.remove(f"landslide_ai/layout/{prefix}_{coord}")
            # 更新版本号
            self.settings.setValue("landslide_ai/layout/defaults_version", 8)

    def _save_settings(self):
        self.settings.setValue(
            "landslide_ai/layout/defaults_version",
            8,
        )
        self.settings.setValue(
            "landslide_ai/layout/title", self.title_edit.text()
        )
        self.settings.setValue(
            "landslide_ai/layout/title_font_size",
            self.title_font_size.value(),
        )
        self.settings.setValue(
            "landslide_ai/layout/page_size",
            self.page_size_combo.currentText(),
        )
        self.settings.setValue(
            "landslide_ai/layout/orientation",
            self.orientation_combo.currentData(),
        )
        self.settings.setValue(
            "landslide_ai/layout/source_mode",
            self.source_combo.currentData(),
        )
        self.settings.setValue(
            "landslide_ai/layout/margin",
            self.margin_field.value(),
        )
        self._save_fields("title", self.title_fields)
        self._save_fields("map", self.map_fields)
        self._save_fields("scalebar", self.scalebar_fields)
        self._save_fields("north_arrow", self.north_arrow_fields)
        self._save_fields("legend", self.legend_fields)
        self.settings.setValue(
            "landslide_ai/layout/show_scalebar",
            self.show_scalebar.isChecked(),
        )
        self.settings.setValue(
            "landslide_ai/layout/show_north_arrow",
            self.show_north_arrow.isChecked(),
        )
        self.settings.setValue(
            "landslide_ai/layout/show_legend",
            self.show_legend.isChecked(),
        )
        self.settings.setValue(
            "landslide_ai/layout/show_outer_border",
            self.show_outer_border.isChecked(),
        )
        self.settings.setValue(
            "landslide_ai/layout/show_grid",
            self.show_grid.isChecked(),
        )
        self.settings.setValue(
            "landslide_ai/layout/legend_title",
            self.legend_title_edit.text(),
        )
        self.settings.setValue(
            "landslide_ai/layout/scalebar_style",
            self.scalebar_style.currentText(),
        )
        self.settings.setValue(
            "landslide_ai/layout/grid_crs",
            self.grid_crs_edit.text(),
        )
        self.settings.setValue(
            "landslide_ai/layout/grid_x",
            self.grid_x_field.value(),
        )
        self.settings.setValue(
            "landslide_ai/layout/grid_y",
            self.grid_y_field.value(),
        )
        self.settings.setValue(
            "landslide_ai/layout/border_width",
            self.border_width_field.value(),
        )
        self.settings.setValue(
            "landslide_ai/layout/border_color",
            self.border_color,
        )
