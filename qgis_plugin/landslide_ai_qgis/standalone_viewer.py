from __future__ import annotations

import json
from pathlib import Path

from qgis.core import (
    QgsBlockingNetworkRequest,
    QgsCoordinateReferenceSystem,
    QgsCoordinateTransform,
    QgsLayoutExporter,
    QgsLayoutItem,
    QgsLayoutPoint,
    QgsLayoutSize,
    QgsFillSymbol,
    QgsLineSymbol,
    QgsProject,
    QgsRasterLayer,
    QgsRectangle,
    QgsSingleSymbolRenderer,
    QgsSettings,
    QgsUnitTypes,
    QgsVectorLayer,
    QgsWkbTypes,
)
from qgis.gui import (
    QgsLayoutView,
    QgsLayoutViewTool,
    QgsMapCanvas,
    QgsMapToolPan,
    QgsMapToolZoom,
)
from qgis.PyQt.QtCore import QEvent, QTimer, QUrl, Qt, pyqtSignal
from qgis.PyQt.QtNetwork import QNetworkRequest
from qgis.PyQt.QtGui import QColor, QFontMetrics, QKeySequence
from qgis.PyQt.QtWidgets import (
    QComboBox,
    QCheckBox,
    QFileDialog,
    QHBoxLayout,
    QLabel,
    QMessageBox,
    QPushButton,
    QShortcut,
    QSplitter,
    QStackedWidget,
    QTabWidget,
    QVBoxLayout,
    QWidget,
)

from .backend import (
    TIANDITU_LAYERS,
    list_completed_workflow_runs,
    output_paths,
    river_vector,
)
from .report_layout import export_project_layout_for_report


class LayoutDragTool(QgsLayoutViewTool):
    """Consume layout mouse events without activating the native select tool."""

    def __init__(self, view, owner):
        super().__init__(view, "Landslide layout drag")
        self.owner = owner
        self._drag_item = None
        self._drag_handle = None
        self._drag_start = None
        self._drag_moved = False
        self._drag_finish_pending = False
        self._pending_drag_position = None
        self._drag_update_timer = QTimer(self)
        self._drag_update_timer.setSingleShot(True)
        self._drag_update_timer.setInterval(0)
        self._drag_update_timer.timeout.connect(self._flush_drag_update)

    def activate(self):
        super().activate()
        self.setCursor(Qt.ArrowCursor)

    def _flush_drag_update(self):
        if self._drag_item is None:
            return
        if self._pending_drag_position is not None:
            self._drag_moved = (
                self.owner._drag_layout_item(
                    self._drag_item,
                    self._drag_handle,
                    self._drag_start,
                    self._pending_drag_position,
                )
                or self._drag_moved
            )
            self._pending_drag_position = None
        if self._drag_finish_pending:
            self.owner._finish_layout_drag(
                self._drag_item,
                self._drag_moved,
            )
            self._drag_item = None
            self._drag_handle = None
            self._drag_start = None
            self._drag_moved = False
            self._drag_finish_pending = False

    def _cancel_drag(self):
        self._pending_drag_position = None
        self._drag_update_timer.stop()
        if self._drag_item is not None:
            self.owner._finish_layout_drag(self._drag_item, False)
        self._drag_item = None
        self._drag_handle = None
        self._drag_start = None
        self._drag_moved = False
        self._drag_finish_pending = False

    def layoutPressEvent(self, event):
        if event is not None and event.button() == Qt.LeftButton:
            item, handle = self.owner._layout_hit_test(event.layoutPoint())
            if item is not None:
                self.owner._select_layout_item(item)
                self.owner._begin_layout_drag(item, handle)
                self._drag_item = item
                self._drag_handle = handle
                self._drag_start = event.layoutPoint()
                self._drag_moved = False
                event.accept()
                return
        super().layoutPressEvent(event)

    def layoutMoveEvent(self, event):
        if event is None:
            return
        if self._drag_item is not None:
            self._pending_drag_position = event.layoutPoint()
            self._drag_update_timer.start()
            event.accept()
            return
        _, handle = self.owner._layout_hit_test(event.layoutPoint())
        if handle in {"left", "right"}:
            self.setCursor(Qt.SizeHorCursor)
        elif handle in {"top", "bottom"}:
            self.setCursor(Qt.SizeVerCursor)
        elif handle in {"top_left", "bottom_right"}:
            self.setCursor(Qt.SizeFDiagCursor)
        elif handle in {"top_right", "bottom_left"}:
            self.setCursor(Qt.SizeBDiagCursor)
        elif handle == "move":
            self.setCursor(Qt.SizeAllCursor)
        else:
            self.setCursor(Qt.ArrowCursor)
        super().layoutMoveEvent(event)

    def layoutReleaseEvent(self, event):
        if (
            event is not None
            and event.button() == Qt.LeftButton
            and self._drag_item is not None
        ):
            self._pending_drag_position = event.layoutPoint()
            self._drag_finish_pending = True
            self._drag_update_timer.start()
            event.accept()
            return
        super().layoutReleaseEvent(event)

    def deactivate(self):
        self._cancel_drag()
        super().deactivate()


class EditableLayoutView(QgsLayoutView):
    """Layout view with a Qt-safe drag and resize interaction layer."""

    def __init__(self, owner, parent=None):
        super().__init__(parent)
        self.owner = owner
        self.setMouseTracking(True)


class StandaloneViewerWidget(QWidget):
    """Embedded map and layout viewer used by the combined workbench."""

    hide_requested = pyqtSignal()
    minimum_width_changed = pyqtSignal(int)
    designer_opening = pyqtSignal()

    def __init__(
        self,
        iface,
        project_root: Path,
        plugin_dir: Path | None = None,
        parent=None,
    ):
        super().__init__(parent)
        self.iface = iface
        self.project_root = Path(project_root)
        self.plugin_dir = Path(
            plugin_dir or Path(__file__).resolve().parent
        )
        self.settings = QgsSettings()
        self._loaded_layers = []
        self._layouts = []
        self._zoom_layer = None
        self._zoom_extent = None
        self._river_layer = None
        self._active_layout = None
        self.layout_view = None
        self.designer_panel = None
        self._layout_tool = None
        self._selected_role_item = None
        self._drag_origin_geometry = None
        self._syncing_geometry = False
        self._designer_fields_bound = False
        self._save_geometry_timer = QTimer(self)
        self._save_geometry_timer.setSingleShot(True)
        self._save_geometry_timer.setInterval(250)
        self._save_geometry_timer.timeout.connect(
            self._save_designer_settings
        )
        self._report_layout_timer = QTimer(self)
        self._report_layout_timer.setSingleShot(True)
        self._report_layout_timer.setInterval(600)
        self._report_layout_timer.timeout.connect(
            self._export_report_layout_snapshot
        )
        self._auto_map_layout_started = False
        self._last_data_signature = None
        self._project_signals_connected = False
        self._project_refresh_timer = QTimer(self)
        self._project_refresh_timer.setSingleShot(True)
        self._project_refresh_timer.setInterval(120)
        self._project_refresh_timer.timeout.connect(
            self._refresh_after_project_change
        )
        self._build_ui()
        self._connect_project_signals()

    def _build_ui(self):
        self.tabs = QTabWidget(self)
        self.tabs.tabBar().setElideMode(Qt.ElideNone)
        self.tabs.tabBar().setExpanding(False)
        layout = QVBoxLayout(self)
        layout.setContentsMargins(0, 0, 0, 0)

        corner = QWidget(self.tabs)
        self._header_corner = corner
        action_row = QHBoxLayout(corner)
        action_row.setSpacing(6)
        action_row.setContentsMargins(4, 2, 4, 0)

        self._completed_runs: list[dict] = []
        self.history_combo = QComboBox(self.tabs)
        self.history_combo.setObjectName("HistoryCombo")
        self.history_combo.setAccessibleName("历史记录")
        self.history_combo.setFixedWidth(184)
        self.history_combo.addItem("暂无已完成成果", None)
        self.history_combo.setEnabled(False)
        self.history_combo.setToolTip(
            "历史记录：暂无已完成成果。完成一次易发性分析后"
            "可在这里切换查看。"
        )

        action_row.addStretch(1)

        self.switch_layout_button = QPushButton("切换布局", self)
        self.switch_layout_button.setToolTip(
            "切换到使用当前地图图层的新版布局"
        )
        self.switch_layout_button.setMinimumSize(82, 32)
        self.switch_layout_button.clicked.connect(
            self.switch_layout_style
        )
        designer_button = QPushButton("出图设计器", self)
        designer_button.setMinimumSize(90, 32)
        designer_button.clicked.connect(self.open_layout_designer)
        hide_button = QPushButton("隐藏", self)
        hide_button.setMinimumSize(60, 32)
        hide_button.clicked.connect(self.hide_requested.emit)
        action_row.addWidget(self.switch_layout_button)
        action_row.addWidget(designer_button)
        action_row.addWidget(hide_button)
        self.tabs.setCornerWidget(corner, Qt.TopRightCorner)

        self.workspace = QSplitter(Qt.Horizontal, self)
        self.workspace.setChildrenCollapsible(False)
        self.workspace.addWidget(self.tabs)
        layout.addWidget(self.workspace)
        self.map_tab = self._build_map_tab()
        self.layout_tab = self._build_layout_tab()
        self.tabs.addTab(self.map_tab, "地图视图")
        self.tabs.addTab(self.layout_tab, "布局预览")
        self.tabs.currentChanged.connect(self._on_tab_changed)
        self.history_combo.activated.connect(self._on_history_activated)
        self.history_combo.currentTextChanged.connect(
            self._update_history_tooltip
        )
        self.tabs.installEventFilter(self)
        self.tabs.tabBar().installEventFilter(self)
        self._base_min_width = 0
        self._last_min_width = 0
        self._position_history_combo()
        QTimer.singleShot(0, self._position_history_combo)
        QTimer.singleShot(0, self.update_minimum_width)

    def _position_history_combo(self):
        if not hasattr(self, "history_combo") or not hasattr(self, "tabs"):
            return
        if self.tabs.count() == 0:
            return
        tab_bar = self.tabs.tabBar()
        tab_rect = tab_bar.tabRect(self.tabs.count() - 1)
        height = self.history_combo.sizeHint().height()
        width = self.history_combo.minimumWidth()
        x = (
            tab_bar.x()
            + tab_rect.right()
            + 1
            + 12
        )
        y = tab_bar.y() + max(
            0,
            (tab_bar.height() - height) // 2,
        )
        self.history_combo.setGeometry(
            max(0, x),
            max(0, y),
            width,
            height,
        )
        self.history_combo.raise_()

    def _content_base_min_width(self) -> int:
        self.ensurePolished()
        for widget in (
            self.tabs.tabBar(),
            self._header_corner,
            self.map_tab,
            self.layout_tab,
        ):
            widget.ensurePolished()
        header_width = (
            self.tabs.tabBar().sizeHint().width()
            + self.history_combo.minimumWidth()
            + 12
            + 16
            + max(
                self._header_corner.minimumSizeHint().width(),
                self._header_corner.sizeHint().width(),
            )
        )
        page_width = max(
            self.map_tab.minimumSizeHint().width(),
            self.layout_tab.minimumSizeHint().width(),
        )
        return max(header_width, page_width, 360)

    def update_minimum_width(self):
        if not hasattr(self, "map_tab"):
            return
        base = self._content_base_min_width()
        self._base_min_width = base
        self.tabs.setMinimumWidth(base)
        total = base
        panel = self.designer_panel
        if panel is not None and not panel.isHidden():
            panel.ensurePolished()
            panel_min = max(
                panel.minimumWidth(),
                panel.minimumSizeHint().width(),
            )
            total += self.workspace.handleWidth() + panel_min
        self.setMinimumWidth(total)
        self._position_history_combo()
        if total != self._last_min_width:
            self._last_min_width = total
            self.minimum_width_changed.emit(total)

    def eventFilter(self, watched, event):
        if watched is self.designer_panel and event.type() in {
            QEvent.Show,
            QEvent.Hide,
        }:
            QTimer.singleShot(0, self.update_minimum_width)
        if (
            hasattr(self, "tabs")
            and watched
            in {
                self.tabs,
                self.tabs.tabBar(),
            }
            and event.type()
            in {
                QEvent.Resize,
                QEvent.Show,
                QEvent.LayoutRequest,
            }
        ):
            QTimer.singleShot(0, self._position_history_combo)
        return super().eventFilter(watched, event)

    def showEvent(self, event):
        super().showEvent(event)
        QTimer.singleShot(0, self._position_history_combo)
        QTimer.singleShot(0, self.update_minimum_width)

    def _on_tab_changed(self, index):
        self.update_minimum_width()
        if index != 1:
            self._suspend_layout_view()
            return
        if self._layouts and self._active_layout is None:
            QTimer.singleShot(0, self.render_layout_preview)
            return
        if (
            index == 1
            and not self._layouts
            and self._loaded_layers
            and not self._auto_map_layout_started
        ):
            self._auto_map_layout_started = True
            QTimer.singleShot(0, self.switch_layout_style)

    def switch_layout_style(self):
        self.open_layout_designer()
        if self.designer_panel is None:
            return
        self.designer_panel.generate_layout()

    def _build_map_tab(self) -> QWidget:
        tab = QWidget(self)
        layout = QVBoxLayout(tab)
        layout.setContentsMargins(4, 4, 4, 4)
        layout.setSpacing(4)

        controls = QHBoxLayout()
        self.source_combo = QComboBox(tab)
        self.source_combo.addItem("当前工程图层", "project")
        self.source_combo.addItem("滑坡易发性五级分类", "class")
        self.source_combo.addItem("滑坡易发性连续概率", "probability")
        self.show_river = QCheckBox("水系叠加", tab)
        self._river_path = None
        self._river_message = ""
        self._update_river_option()
        self.basemap_combo = QComboBox(tab)
        self.basemap_combo.addItem("无在线底图", "none")
        self.basemap_combo.addItem("天地图矢量+注记", "vec")
        self.basemap_combo.addItem("天地图影像+注记", "img")
        refresh_button = QPushButton("刷新", tab)
        refresh_button.clicked.connect(self.refresh_map)

        self.canvas = QgsMapCanvas(tab)
        self.canvas.setCanvasColor(QColor("#FFFFFF"))
        self.canvas.enableAntiAliasing(True)
        self.canvas.setDestinationCrs(
            QgsProject.instance().crs()
            if QgsProject.instance().crs().isValid()
            else QgsCoordinateReferenceSystem("EPSG:3857")
        )
        self.pan_tool = QgsMapToolPan(self.canvas)
        self.zoom_in_tool = QgsMapToolZoom(self.canvas, False)
        self.zoom_out_tool = QgsMapToolZoom(self.canvas, True)
        self.canvas.setMapTool(self.pan_tool)

        pan_button = QPushButton("平移", tab)
        zoom_in_button = QPushButton("放大", tab)
        zoom_out_button = QPushButton("缩小", tab)
        full_extent_button = QPushButton("全图", tab)
        pan_button.clicked.connect(
            lambda: self.canvas.setMapTool(self.pan_tool)
        )
        zoom_in_button.clicked.connect(
            lambda: self.canvas.setMapTool(self.zoom_in_tool)
        )
        zoom_out_button.clicked.connect(
            lambda: self.canvas.setMapTool(self.zoom_out_tool)
        )
        full_extent_button.clicked.connect(self.zoom_to_data)

        controls.addWidget(QLabel("数据", tab))
        controls.addWidget(self.source_combo)
        controls.addWidget(self.show_river)
        controls.addWidget(QLabel("底图", tab))
        controls.addWidget(self.basemap_combo)
        controls.addStretch(1)
        controls.addWidget(pan_button)
        controls.addWidget(zoom_in_button)
        controls.addWidget(zoom_out_button)
        controls.addWidget(full_extent_button)
        controls.addWidget(refresh_button)
        layout.addLayout(controls)

        layout.addWidget(self.canvas, 1)
        self.source_combo.currentIndexChanged.connect(
            self._on_map_source_changed
        )
        self.basemap_combo.currentIndexChanged.connect(self.refresh_map)
        self.show_river.toggled.connect(self._on_river_toggled)
        return tab

    def _update_river_option(self) -> Path | None:
        path, message = river_vector(self.project_root)
        self._river_path = path
        self._river_message = message
        if not hasattr(self, "show_river"):
            return path
        self.show_river.blockSignals(True)
        self.show_river.setEnabled(True)
        self.show_river.setChecked(bool(path))
        self.show_river.setToolTip(message)
        self.show_river.blockSignals(False)
        return path

    def _on_river_toggled(self, checked: bool):
        if checked:
            path, message = river_vector(self.project_root)
            self._river_path = path
            self._river_message = message
            if path is None:
                QMessageBox.information(
                    self,
                    "未配置水系矢量",
                    message,
                )
                self.show_river.blockSignals(True)
                self.show_river.setChecked(False)
                self.show_river.blockSignals(False)
                return
        self.refresh_map()

    def _on_map_source_changed(self, *_args):
        self._update_history_controls()
        self.refresh_map()

    def _update_history_controls(self):
        self.history_combo.setEnabled(bool(self._completed_runs))
        self._update_history_tooltip()

    def _update_history_tooltip(self, *_args):
        if not hasattr(self, "history_combo"):
            return
        if self._completed_runs and self.history_combo.currentData():
            current = self.history_combo.currentText().strip()
            self.history_combo.setToolTip(
                f"历史记录：{current}\n"
                "选择一次已完成成果；选中后自动切换到"
                "“滑坡易发性五级分类”并刷新地图。"
            )
            return
        self.history_combo.setToolTip(
            "历史记录：暂无已完成成果。完成一次易发性分析后"
            "可在这里切换查看。"
        )

    def _on_history_activated(self, index: int):
        selected_root = self.history_combo.itemData(index)
        if not selected_root:
            return
        if self.source_combo.currentData() not in {"class", "probability"}:
            class_index = self.source_combo.findData("class")
            if class_index >= 0:
                self.source_combo.blockSignals(True)
                self.source_combo.setCurrentIndex(class_index)
                self.source_combo.blockSignals(False)
                self._update_history_controls()
        self.refresh_map()

    def _refresh_prediction_history(self):
        previous_runs = list(self._completed_runs)
        selected_root = self.history_combo.currentData()
        follow_latest = bool(previous_runs) and selected_root == str(
            previous_runs[0].get("output_root") or ""
        )
        runs = list_completed_workflow_runs(self.project_root)
        self._completed_runs = runs
        self.history_combo.blockSignals(True)
        try:
            self.history_combo.clear()
            for run in runs:
                self.history_combo.addItem(
                    str(
                        run.get("display_label")
                        or run.get("output_root")
                    ),
                    str(run.get("output_root") or ""),
                )
            if not runs:
                self.history_combo.addItem("暂无已完成成果", None)
            metrics = QFontMetrics(self.history_combo.font())
            texts = [
                self.history_combo.itemText(i)
                for i in range(self.history_combo.count())
            ]
            if hasattr(metrics, "horizontalAdvance"):
                longest = max(
                    (metrics.horizontalAdvance(text) for text in texts),
                    default=0,
                )
            else:
                longest = max(
                    (metrics.width(text) for text in texts),
                    default=0,
                )
            self.history_combo.view().setMinimumWidth(
                max(184, min(420, longest + 56))
            )
            index = (
                self.history_combo.findData(selected_root)
                if selected_root and not follow_latest
                else -1
            )
            self.history_combo.setCurrentIndex(
                index if index >= 0 else 0
            )
        finally:
            self.history_combo.blockSignals(False)
        self._update_history_controls()

    def _selected_prediction_run(self) -> dict | None:
        selected_root = str(self.history_combo.currentData() or "")
        if not selected_root:
            return None
        return next(
            (
                run
                for run in self._completed_runs
                if str(run.get("output_root") or "") == selected_root
            ),
            None,
        )

    def refresh_current_area(self, project_root: Path | None = None):
        if project_root is not None:
            requested_root = Path(project_root)
            if requested_root != self.project_root:
                self._last_data_signature = None
            self.project_root = requested_root
        if self.designer_panel is not None:
            self.designer_panel.project_root = self.project_root
        self._river_layer = None
        self._update_river_option()
        if hasattr(self, "canvas"):
            self._refresh_prediction_history()
            self.refresh_map()

    def _build_layout_tab(self) -> QWidget:
        tab = QWidget(self)
        layout = QVBoxLayout(tab)
        layout.setContentsMargins(4, 4, 4, 4)
        controls = QHBoxLayout()
        self.layout_combo = QComboBox(tab)
        zoom_out_button = QPushButton("−", tab)
        self.layout_zoom_label = QLabel("适应", tab)
        zoom_in_button = QPushButton("+", tab)
        fit_button = QPushButton("⤢", tab)
        zoom_out_button.setToolTip("缩小布局")
        zoom_in_button.setToolTip("放大布局")
        fit_button.setToolTip("适应窗口")
        for zoom_button in (
            zoom_in_button,
            zoom_out_button,
            fit_button,
        ):
            zoom_button.setFixedSize(32, 32)
            zoom_button.setStyleSheet(
                "QPushButton { padding: 0; font-size: 17px; }"
            )
        self.layout_zoom_label.setAlignment(Qt.AlignCenter)
        self.layout_zoom_label.setMinimumWidth(32)
        use_map_button = QPushButton("使用当前地图", tab)
        refresh_button = QPushButton("刷新布局", tab)
        export_button = QPushButton("导出当前布局", tab)
        zoom_out_button.clicked.connect(
            lambda: self.zoom_layout_preview(-1)
        )
        zoom_in_button.clicked.connect(
            lambda: self.zoom_layout_preview(1)
        )
        fit_button.clicked.connect(self.fit_layout_preview)
        use_map_button.clicked.connect(self.switch_layout_style)
        refresh_button.clicked.connect(self.refresh_layouts)
        export_button.clicked.connect(self.export_current_layout)
        self.layout_combo.currentIndexChanged.connect(
            self.render_layout_preview
        )
        controls.addWidget(QLabel("QGIS 打印布局", tab))
        controls.addWidget(self.layout_combo, 1)
        controls.addWidget(use_map_button)
        controls.addWidget(refresh_button)
        controls.addWidget(export_button)
        layout.addLayout(controls)

        self.layout_empty_label = QLabel(
            "尚未生成打印布局\n可点击“切换布局”使用当前地图生成",
            tab,
        )
        self.layout_empty_label.setAlignment(Qt.AlignCenter)
        self.layout_empty_label.setStyleSheet(
            "background: #f8fafc; color: #94a3b8;"
        )

        self.layout_stack = QStackedWidget(tab)
        self.layout_stack.addWidget(self.layout_empty_label)
        self.layout_stack.setCurrentWidget(self.layout_empty_label)
        content_row = QHBoxLayout()
        content_row.setContentsMargins(0, 0, 0, 0)
        content_row.setSpacing(4)
        content_row.addWidget(self.layout_stack, 1)
        side_controls = QVBoxLayout()
        side_controls.setContentsMargins(0, 0, 0, 0)
        side_controls.setSpacing(4)
        side_controls.addWidget(zoom_in_button)
        side_controls.addWidget(self.layout_zoom_label)
        side_controls.addWidget(zoom_out_button)
        side_controls.addStretch(1)
        side_controls.addWidget(fit_button)
        content_row.addLayout(side_controls)
        layout.addLayout(content_row, 1)

        undo_shortcut = QShortcut(QKeySequence("Ctrl+Z"), self)
        undo_shortcut.setContext(Qt.WidgetWithChildrenShortcut)
        undo_shortcut.activated.connect(self.undo_layout)
        redo_shortcut = QShortcut(QKeySequence("Ctrl+Y"), self)
        redo_shortcut.setContext(Qt.WidgetWithChildrenShortcut)
        redo_shortcut.activated.connect(self.redo_layout)
        redo_alt_shortcut = QShortcut(
            QKeySequence("Ctrl+Shift+Z"),
            self,
        )
        redo_alt_shortcut.setContext(Qt.WidgetWithChildrenShortcut)
        redo_alt_shortcut.activated.connect(self.redo_layout)
        self._layout_shortcuts = [
            undo_shortcut,
            redo_shortcut,
            redo_alt_shortcut,
        ]
        self.refresh_layouts()
        return tab

    def refresh_map(self):
        token = self.settings.value(
            "landslide_ai/tianditu_token",
            "",
            type=str,
        ).strip()
        source_mode = self.source_combo.currentData()
        data_layers, data_extent = self._data_layers(source_mode)
        river_layers = self._river_layers()
        base_layers, label_layers = self._basemap_layers(
            self.basemap_combo.currentData(),
            token,
        )
        # QgsMapCanvas list order is top to bottom. Labels stay on top,
        # then susceptibility data, with the online basemap underneath.
        layers = [
            *river_layers,
            *label_layers,
            *data_layers,
            *base_layers,
        ]
        data_signature = self._data_signature(
            source_mode,
            data_layers,
        )
        data_changed = data_signature != self._last_data_signature
        self._last_data_signature = data_signature
        self._loaded_layers = layers
        self._zoom_layer = data_layers[0] if data_layers else None
        self._zoom_extent = data_extent
        self.canvas.setLayers(layers)

        destination_crs = (
            QgsCoordinateReferenceSystem("EPSG:3857")
            if base_layers
            else (
                QgsProject.instance().crs()
                if QgsProject.instance().crs().isValid()
                else (
                    data_layers[0].crs()
                    if data_layers
                    else QgsCoordinateReferenceSystem("EPSG:3857")
                )
            )
        )
        self.canvas.setDestinationCrs(destination_crs)
        current_extent = self.canvas.extent()
        has_current_extent = (
            not current_extent.isEmpty()
            and current_extent.width() > 0
            and current_extent.height() > 0
        )
        if data_extent is not None and (
            data_changed or not has_current_extent
        ):
            self.canvas.setExtent(
                self._transform_extent(
                    data_extent,
                    data_layers[0].crs(),
                    destination_crs,
                )
            )
        elif data_extent is None and data_changed and base_layers:
            world = QgsRectangle(
                -20_037_508,
                -20_037_508,
                20_037_508,
                20_037_508,
            )
            self.canvas.setExtent(world)
        self.canvas.refresh()
        if data_changed and data_extent is not None:
            QTimer.singleShot(0, self.zoom_to_data)

    def _data_signature(self, source_mode: str, layers) -> tuple:
        entries = []
        for layer in layers:
            source = str(layer.source())
            modified = 0
            size = 0
            try:
                source_path = Path(source)
                if source_path.is_file():
                    stat = source_path.stat()
                    modified = stat.st_mtime_ns
                    size = stat.st_size
            except OSError:
                pass
            entries.append(
                (
                    layer.id() if source_mode == "project" else "",
                    layer.name(),
                    source,
                    modified,
                    size,
                )
            )
        return source_mode, tuple(entries)

    def _connect_project_signals(self):
        if self._project_signals_connected:
            return
        project = QgsProject.instance()
        project.layersAdded.connect(
            self._on_project_layers_changed
        )
        project.layersRemoved.connect(
            self._on_project_layers_changed
        )
        self._project_signals_connected = True

    def _disconnect_project_signals(self):
        if not self._project_signals_connected:
            return
        project = QgsProject.instance()
        for signal in (
            project.layersAdded,
            project.layersRemoved,
        ):
            try:
                signal.disconnect(self._on_project_layers_changed)
            except (RuntimeError, TypeError):
                pass
        self._project_signals_connected = False

    def _on_project_layers_changed(self, *_args):
        if self.isVisible():
            self._project_refresh_timer.start()

    def _refresh_after_project_change(self):
        if not self.isVisible() or not hasattr(self, "canvas"):
            return
        self.refresh_current_area(self.project_root)

    def dispose(self):
        self._project_refresh_timer.stop()
        self._report_layout_timer.stop()
        self._disconnect_project_signals()

    def _data_layers(self, source_mode: str):
        project = QgsProject.instance()
        if source_mode == "project":
            layers = [
                layer
                for layer in project.layerTreeRoot().layerOrder()
                if layer.isValid()
            ]
            seen = {layer.id() for layer in layers}
            for layer in project.mapLayers().values():
                if layer.isValid() and layer.id() not in seen:
                    layers.append(layer)
                    seen.add(layer.id())
            extent = self._combined_extent(layers)
            return layers, extent

        run = self._selected_prediction_run()
        if run is not None:
            output_root = Path(str(run.get("output_root") or ""))
            probability_path = Path(
                str(
                    run.get("probability_path")
                    or output_root
                    / "prediction"
                    / "susceptibility_probability.tif"
                )
            )
            class_path = Path(
                str(
                    run.get("class_path")
                    or output_root
                    / "prediction"
                    / "susceptibility_class.tif"
                )
            )
        else:
            probability_path, class_path = output_paths(
                self.project_root
            )
        path = class_path if source_mode == "class" else probability_path
        if not path.is_file():
            QMessageBox.information(
                self,
                "没有预测成果",
                f"未找到栅格：\n{path}",
            )
            return [], None
        version = (
            Path(str(run.get("output_root") or "")).name
            if run is not None
            else ""
        )
        layer_base_name = (
            "滑坡易发性五级分类"
            if source_mode == "class"
            else "滑坡易发性连续概率"
        )
        layer = QgsRasterLayer(
            str(path),
            (
                f"{layer_base_name}（{version}）"
                if version
                else layer_base_name
            ),
            "gdal",
        )
        if not layer.isValid():
            QMessageBox.warning(
                self,
                "加载失败",
                f"无法加载栅格：\n{path}",
            )
            return [], None
        from .renderer import apply_green_red_renderer

        apply_green_red_renderer(
            layer,
            classification=(
                "class"
                if source_mode == "class"
                else "continuous"
            ),
        )
        return [layer], layer.extent()

    def _river_layers(self):
        if not self.show_river.isChecked():
            return []
        path, message = river_vector(self.project_root)
        self._river_path = path
        self._river_message = message
        if path is None or not path.is_file():
            return []
        path = path.resolve()
        self.show_river.setToolTip(message)
        if (
            self._river_layer is None
            or Path(self._river_layer.source()).resolve() != path
        ):
            layer = QgsVectorLayer(str(path), "水系", "ogr")
            if not layer.isValid():
                return []
            if layer.geometryType() == QgsWkbTypes.PolygonGeometry:
                symbol = QgsFillSymbol.createSimple(
                    {
                        "color": "45,143,221,190",
                        "outline_color": "#1d4ed8",
                        "outline_width": "0.25",
                    }
                )
                layer.setOpacity(0.9)
            else:
                symbol = QgsLineSymbol.createSimple(
                    {
                        "line_color": "#2563eb",
                        "line_width": "0.9",
                    }
                )
            layer.setRenderer(QgsSingleSymbolRenderer(symbol))
            self._river_layer = layer
        return [self._river_layer]

    def _basemap_layers(self, mode: str, token: str):
        if mode == "none":
            return [], []
        if not token:
            QMessageBox.information(
                self,
                "需要天地图 tk",
                "请在独立视图的天地图输入框中填写天地图开发者 tk。",
            )
            return [], []
        base_code, label_code = TIANDITU_LAYERS[mode]
        available, detail = self._probe_tianditu(base_code, token)
        if not available:
            QMessageBox.warning(
                self,
                "天地图 tk 不可用",
                (
                    f"{detail}\n\n"
                    "请在天地图开发者控制台创建“浏览器端”类型的 tk。"
                    "服务器端 tk 不能用于当前 WMTS 底图。"
                ),
            )
            return [], []
        base = self._xyz_layer(base_code, f"天地图_{mode}", token)
        label = self._xyz_layer(label_code, f"天地图_{mode}_注记", token)
        base_layers = [layer for layer in (base, label) if layer]
        for layer in base_layers:
            if not layer.isValid():
                QMessageBox.warning(
                    self,
                    "底图加载失败",
                    "天地图底图不可用，请检查 tk 和网络连接。",
                )
                return [], []
        return [base_layers[0]], [base_layers[1]]

    @staticmethod
    def _xyz_layer(code: str, name: str, token: str):
        url = StandaloneViewerWidget._tianditu_url(
            code,
            token,
            zoom="{z}",
            row="{y}",
            column="{x}",
        )
        uri = (
            "type=xyz&url="
            f"{url.replace('&', '%26')}"
            "&zmin=0&zmax=18&crs=EPSG:3857"
        )
        return QgsRasterLayer(uri, name, "wms")

    @staticmethod
    def _tianditu_url(
        code: str,
        token: str,
        zoom: int | str,
        row: int | str,
        column: int | str,
    ) -> str:
        return (
            f"https://t0.tianditu.gov.cn/{code}_w/wmts?"
            "SERVICE=WMTS&REQUEST=GetTile&VERSION=1.0.0"
            f"&LAYER={code}&STYLE=default&TILEMATRIXSET=w"
            f"&FORMAT=tiles&TILEMATRIX={zoom}&TILEROW={row}"
            f"&TILECOL={column}&tk={token}"
        )

    @staticmethod
    def _probe_tianditu(code: str, token: str) -> tuple[bool, str]:
        url = StandaloneViewerWidget._tianditu_url(
            code,
            token,
            zoom=1,
            row=0,
            column=1,
        )
        request = QgsBlockingNetworkRequest()
        error = request.get(
            QNetworkRequest(QUrl(url)),
            forceRefresh=True,
        )
        reply = request.reply()
        content = bytes(reply.content())
        status = reply.attribute(
            QNetworkRequest.HttpStatusCodeAttribute
        )
        if content.lstrip().startswith(b"{"):
            try:
                payload = json.loads(content.decode("utf-8"))
            except (UnicodeDecodeError, json.JSONDecodeError):
                payload = {}
            message = payload.get("msg") or payload.get("message")
            resolution = payload.get("resolve")
            code_value = payload.get("code")
            detail = message or content.decode(
                "utf-8",
                errors="replace",
            )[:300]
            if resolution:
                detail += f"：{resolution}"
            if code_value is not None:
                detail += f"（code={code_value}）"
            return False, detail
        if error != QgsBlockingNetworkRequest.NoError:
            status_text = f"HTTP {status}" if status else "网络请求失败"
            return False, f"天地图请求失败（{status_text}），未返回诊断信息"
        if status and int(status) != 200:
            return False, f"天地图 HTTP 状态码：{status}"
        if not content:
            return False, "天地图返回了空响应"
        return True, ""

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

    @staticmethod
    def _transform_extent(extent, source_crs, destination_crs):
        if source_crs == destination_crs:
            return QgsRectangle(extent)
        transform = QgsCoordinateTransform(
            source_crs,
            destination_crs,
            QgsProject.instance(),
        )
        return transform.transformBoundingBox(extent)

    def zoom_to_data(self):
        if (
            self._zoom_layer is None
            or self._zoom_extent is None
        ):
            return
        self.canvas.setExtent(
            self._transform_extent(
                self._zoom_extent,
                self._zoom_layer.crs(),
                self.canvas.mapSettings().destinationCrs(),
            )
        )
        self.canvas.refresh()

    def refresh_layouts(self):
        self.layout_combo.blockSignals(True)
        self.layout_combo.clear()
        self._layouts = list(
            QgsProject.instance().layoutManager().layouts()
        )
        for layout in self._layouts:
            self.layout_combo.addItem(layout.name())
        self.layout_combo.blockSignals(False)
        if self._layouts:
            self.render_layout_preview()
        else:
            self._detach_layout_signals()
            self._active_layout = None
            self.layout_stack.setCurrentWidget(self.layout_empty_label)
            self.layout_empty_label.setText(
                "当前工程尚无打印布局\n"
                "可点击“切换布局”使用当前地图生成"
            )

    def open_layout_designer(self):
        if (
            self.designer_panel is None
            or self.designer_panel.isHidden()
        ):
            self.designer_opening.emit()
        if self.designer_panel is None:
            from .layout_designer import LayoutDesignerDialog

            self.designer_panel = LayoutDesignerDialog(
                self.iface,
                self.project_root,
                self.plugin_dir,
                embedded=True,
                on_layout_created=self._on_layout_created,
                map_layers_provider=self.map_layers_for_layout,
            )
            self.designer_panel.setMinimumWidth(410)
            self.designer_panel.setMaximumWidth(480)
            self.designer_panel.installEventFilter(self)
            self.workspace.addWidget(self.designer_panel)
            self._bind_designer_geometry_fields()
        else:
            self.designer_panel.project_root = self.project_root
        self.designer_panel.show()
        self.update_minimum_width()
        self.workspace.setSizes([max(520, self.width() - 440), 440])
        QTimer.singleShot(0, self._apply_designer_split)

    def _apply_designer_split(self):
        panel = self.designer_panel
        if panel is None or panel.isHidden():
            return
        panel_width = 440
        content_width = max(
            self._base_min_width,
            self.width() - panel_width - self.workspace.handleWidth(),
        )
        self.workspace.setSizes([content_width, panel_width])

    def map_layers_for_layout(self):
        map_crs = (
            self._zoom_layer.crs()
            if self._zoom_layer is not None
            else (
                self._loaded_layers[0].crs()
                if self._loaded_layers
                else None
            )
        )
        return list(self._loaded_layers), self._zoom_extent, map_crs

    def _on_layout_created(self, layout):
        layout_name = layout.name()
        QTimer.singleShot(
            0,
            lambda: self._activate_created_layout(layout_name),
        )

    def _activate_created_layout(self, layout_name):
        self.refresh_layouts()
        for index, candidate in enumerate(self._layouts):
            if candidate.name() == layout_name:
                self.layout_combo.setCurrentIndex(index)
                break
        self.tabs.setCurrentIndex(1)
        QTimer.singleShot(0, self._export_report_layout_snapshot)

    def current_layout(self):
        index = self.layout_combo.currentIndex()
        if 0 <= index < len(self._layouts):
            return self._layouts[index]
        return None

    def render_layout_preview(self):
        layout = self.current_layout()
        if layout is None or not hasattr(layout, "pageCollection"):
            self.layout_stack.setCurrentWidget(self.layout_empty_label)
            return
        self._ensure_layout_view()
        self._detach_layout_signals()
        self._active_layout = layout
        self.layout_view.setCurrentLayout(layout)
        if self._layout_tool is None:
            self._layout_tool = LayoutDragTool(
                self.layout_view,
                self,
            )
        self.layout_view.setTool(self._layout_tool)
        layout.changed.connect(
            self._on_active_layout_changed,
            Qt.QueuedConnection,
        )
        layout.selectionChanged.connect(
            self._on_active_layout_selection_changed,
            Qt.QueuedConnection,
        )
        self.layout_stack.setCurrentWidget(self.layout_view)
        self.layout_view.setFocus()
        self._sync_selected_item_fields()
        QTimer.singleShot(0, self._refresh_layout_zoom_label)

    def _detach_layout_signals(self):
        if self._active_layout is None:
            return
        try:
            self._active_layout.changed.disconnect(
                self._on_active_layout_changed
            )
        except TypeError:
            pass
        try:
            self._active_layout.selectionChanged.disconnect(
                self._on_active_layout_selection_changed
            )
        except TypeError:
            pass

    def _suspend_layout_view(self):
        if self._report_layout_timer.isActive():
            self._report_layout_timer.stop()
            self._export_report_layout_snapshot()
        self._detach_layout_signals()
        self._selected_role_item = None
        if self.layout_view is None:
            self._active_layout = None
            return
        self.layout_stack.setCurrentWidget(self.layout_empty_label)
        self.layout_view.viewport().update()
        self._active_layout = None

    def _ensure_layout_view(self):
        if self.layout_view is not None:
            return
        self.layout_view = EditableLayoutView(self, self.layout_stack)
        self.layout_view.setBackgroundBrush(QColor("#f8fafc"))
        self.layout_view.setFocusPolicy(Qt.StrongFocus)
        self.layout_stack.addWidget(self.layout_view)

    def _refresh_layout_zoom_label(self):
        if self.layout_view is None:
            return
        try:
            percent = round(
                float(self.layout_view.transform().m11()) * 100
            )
        except (AttributeError, TypeError, ValueError):
            return
        self.layout_zoom_label.setText(f"{percent}%")

    @staticmethod
    def _layout_handle_at(bounds, point, tolerance):
        near_left = abs(point.x() - bounds.left()) <= tolerance
        near_right = abs(point.x() - bounds.right()) <= tolerance
        near_top = abs(point.y() - bounds.top()) <= tolerance
        near_bottom = abs(point.y() - bounds.bottom()) <= tolerance
        if near_left and near_top:
            return "top_left"
        if near_right and near_top:
            return "top_right"
        if near_left and near_bottom:
            return "bottom_left"
        if near_right and near_bottom:
            return "bottom_right"
        if near_left:
            return "left"
        if near_right:
            return "right"
        if near_top:
            return "top"
        if near_bottom:
            return "bottom"
        return None

    def _layout_hit_test(self, scene_position):
        if self._active_layout is None or self.layout_view is None:
            return None, None
        scale = max(abs(self.layout_view.transform().m11()), 0.01)
        base_tolerance = 8.0 / scale
        role_items = [
            item
            for item in self._active_layout.items()
            if hasattr(item, "customProperty")
            and item.customProperty("landslide_role")
        ]
        role_items.sort(key=lambda item: item.zValue(), reverse=True)
        for item in role_items:
            bounds = item.sceneBoundingRect()
            tolerance = min(
                base_tolerance,
                max(
                    1.5,
                    min(bounds.width(), bounds.height()) * 0.25,
                ),
            )
            search_bounds = bounds.adjusted(
                -tolerance,
                -tolerance,
                tolerance,
                tolerance,
            )
            if not search_bounds.contains(scene_position):
                continue
            handle = self._layout_handle_at(
                bounds,
                scene_position,
                tolerance,
            )
            return item, handle or "move"
        return None, None

    def _select_layout_item(self, item):
        self._selected_role_item = item
        self._sync_item_fields(item)

    def _begin_layout_drag(self, item, handle):
        position = item.positionWithUnits()
        size = item.sizeWithUnits()
        self._drag_origin_geometry = (
            float(position.x()),
            float(position.y()),
            float(size.width()),
            float(size.height()),
        )
        item.beginCommand(
            "调整布局元素",
            (
                QgsLayoutItem.UndoIncrementalResize
                if handle != "move"
                else QgsLayoutItem.UndoIncrementalMove
            ),
        )

    def _drag_layout_item(
        self,
        item,
        handle,
        drag_start,
        scene_position,
    ):
        if self._drag_origin_geometry is None:
            return False
        if (scene_position - drag_start).manhattanLength() < 0.01:
            return False
        x, y, width, height = self._drag_origin_geometry
        delta = scene_position - drag_start
        min_size = 3.0
        page = self._active_layout.pageCollection().page(0)
        page_size = page.pageSize()
        page_width = float(page_size.width())
        page_height = float(page_size.height())

        if handle == "move":
            new_x = min(
                max(0.0, x + delta.x()),
                max(0.0, page_width - width),
            )
            new_y = min(
                max(0.0, y + delta.y()),
                max(0.0, page_height - height),
            )
        else:
            new_x, new_y = x, y
            new_width, new_height = width, height
            right = x + width
            bottom = y + height
            if "left" in handle:
                new_x = min(max(0.0, x + delta.x()), right - min_size)
                new_width = right - new_x
            if "right" in handle:
                new_width = max(
                    min_size,
                    min(page_width - x, width + delta.x()),
                )
            if "top" in handle:
                new_y = min(max(0.0, y + delta.y()), bottom - min_size)
                new_height = bottom - new_y
            if "bottom" in handle:
                new_height = max(
                    min_size,
                    min(page_height - y, height + delta.y()),
                )
            width, height = new_width, new_height

        item.attemptMove(
            QgsLayoutPoint(
                new_x,
                new_y,
                QgsUnitTypes.LayoutMillimeters,
            )
        )
        if handle != "move":
            item.attemptResize(
                QgsLayoutSize(
                    width,
                    height,
                    QgsUnitTypes.LayoutMillimeters,
                )
            )
        self._sync_item_fields(item)
        return True

    def _finish_layout_drag(self, item, commit=True):
        self._drag_origin_geometry = None
        if commit:
            item.endCommand()
        else:
            item.cancelCommand()
        self._sync_item_fields(item)
        self._save_geometry_timer.start()

    def _geometry_field_map(self):
        if self.designer_panel is None:
            return {}
        return {
            "title": self.designer_panel.title_fields,
            "map": self.designer_panel.map_fields,
            "scalebar": self.designer_panel.scalebar_fields,
            "north_arrow": self.designer_panel.north_arrow_fields,
            "legend": self.designer_panel.legend_fields,
        }

    def _bind_designer_geometry_fields(self):
        if self._designer_fields_bound:
            return
        for role, fields in self._geometry_field_map().items():
            for field in fields:
                field.valueChanged.connect(
                    lambda _value, role=role:
                    self._apply_geometry_fields(role)
                )
        self._designer_fields_bound = True

    def _role_item(self, role):
        if self._active_layout is None:
            return None
        for item in self._active_layout.items():
            if (
                isinstance(item, QgsLayoutItem)
                and item.customProperty("landslide_role") == role
            ):
                return item
        return None

    def _sync_selected_item_fields(self):
        if (
            self._active_layout is None
            or self._syncing_geometry
            or self.designer_panel is None
        ):
            return
        item = self._selected_role_item
        if item is None:
            selected = self._active_layout.selectedLayoutItems()
            if len(selected) != 1:
                return
            item = selected[0]
        self._sync_item_fields(item)

    def _sync_item_fields(self, item):
        if (
            not isinstance(item, QgsLayoutItem)
            or self._syncing_geometry
            or self.designer_panel is None
        ):
            return
        role = item.customProperty("landslide_role")
        fields = self._geometry_field_map().get(role)
        if not fields:
            return
        position = item.positionWithUnits()
        size = item.sizeWithUnits()
        values = (
            position.x(),
            position.y(),
            size.width(),
            size.height(),
        )
        self._syncing_geometry = True
        try:
            for field, value in zip(fields, values):
                field.blockSignals(True)
                field.setValue(float(value))
                field.blockSignals(False)
        finally:
            self._syncing_geometry = False

    def _on_active_layout_changed(self):
        self._sync_selected_item_fields()
        self._save_geometry_timer.start()
        self._report_layout_timer.start()

    def _on_active_layout_selection_changed(self):
        self._sync_selected_item_fields()

    def _apply_geometry_fields(self, role):
        if self._syncing_geometry or self._active_layout is None:
            return
        item = self._role_item(role)
        fields = self._geometry_field_map().get(role)
        if item is None or not fields:
            return
        x, y, width, height = (field.value() for field in fields)
        self._syncing_geometry = True
        try:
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
            self._active_layout.refresh()
        finally:
            self._syncing_geometry = False
        self._save_geometry_timer.start()

    def _save_designer_settings(self):
        if self.designer_panel is not None:
            self.designer_panel._save_settings()

    def _export_report_layout_snapshot(self):
        layout = self._active_layout or self.current_layout()
        if layout is None:
            return
        try:
            export_project_layout_for_report(
                self.project_root,
                preferred_layout=layout,
            )
        except Exception:
            pass

    def export_current_layout_for_report(
        self,
        output_root: str | Path | None = None,
    ) -> Path | None:
        layout = self.current_layout() or self._active_layout
        if layout is None:
            return None
        return export_project_layout_for_report(
            self.project_root,
            output_root=output_root,
            preferred_layout=layout,
            refresh=True,
        )

    def undo_layout(self):
        if self._active_layout is None:
            return
        layout_undo_stack = self._active_layout.undoStack()
        stack = layout_undo_stack.stack()
        if stack is not None and stack.canUndo():
            stack.undo()
            QTimer.singleShot(0, self._sync_selected_item_fields)

    def redo_layout(self):
        if self._active_layout is None:
            return
        layout_undo_stack = self._active_layout.undoStack()
        stack = layout_undo_stack.stack()
        if stack is not None and stack.canRedo():
            stack.redo()
            QTimer.singleShot(0, self._sync_selected_item_fields)

    def zoom_layout_preview(self, direction: int):
        if self._active_layout is None or self.layout_view is None:
            return
        if direction < 0:
            self.layout_view.zoomOut()
        else:
            self.layout_view.zoomIn()
        QTimer.singleShot(0, self._refresh_layout_zoom_label)

    def fit_layout_preview(self):
        if self._active_layout is not None and self.layout_view is not None:
            self.layout_view.zoomFull()
            QTimer.singleShot(0, self._refresh_layout_zoom_label)

    def resizeEvent(self, event):
        super().resizeEvent(event)
        self._position_history_combo()
        if (
            self.layout_view is not None
            and self.layout_stack.currentWidget() is self.layout_view
        ):
            self.layout_view.centerOn(
                self.layout_view.sceneRect().center()
            )

    def export_current_layout(self):
        layout = self.current_layout()
        if layout is None:
            QMessageBox.information(
                self,
                "没有布局",
                "当前工程尚无打印布局。",
            )
            return
        path, selected_filter = QFileDialog.getSaveFileName(
            self,
            "导出布局",
            str(self.project_root / "output" / "susceptibility_layout.pdf"),
            "PDF (*.pdf);;PNG (*.png)",
        )
        if not path:
            return
        try:
            exporter = QgsLayoutExporter(layout)
            if path.lower().endswith(".png") or "PNG" in selected_filter:
                settings = QgsLayoutExporter.ImageExportSettings()
                settings.dpi = 300
                result = exporter.exportToImage(path, settings)
            else:
                settings = QgsLayoutExporter.PdfExportSettings()
                settings.dpi = 300
                result = exporter.exportToPdf(path, settings)
            if result != QgsLayoutExporter.Success:
                raise RuntimeError(f"导出返回代码：{result}")
            QMessageBox.information(
                self,
                "导出完成",
                path,
            )
        except Exception as error:
            QMessageBox.warning(
                self,
                "导出失败",
                str(error),
            )

StandaloneMapWindow = StandaloneViewerWidget
