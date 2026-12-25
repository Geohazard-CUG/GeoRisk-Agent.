from __future__ import annotations

from pathlib import Path

from qgis.PyQt.QtCore import Qt, QTimer
from qgis.PyQt.QtGui import QColor,QIcon
from qgis.PyQt.QtWidgets import (
    QApplication,
    QGraphicsDropShadowEffect,
    QMainWindow,
    QMessageBox,
    QSplitter,
)

from .dock_widget import LandslideAIDock
from .standalone_viewer import StandaloneViewerWidget
from .ui_theme import WORKBENCH_STYLE


class AssistantWindow(QMainWindow):
    """一个独立的工作台：左侧是助手，右侧是地图/布局"""

    def __init__(self, iface, plugin_dir: Path):
        super().__init__(None)
        self.iface = iface
        self.plugin_dir = Path(plugin_dir)
        self.setWindowTitle("滑坡风险评价智能体")
        self.setWindowIcon(QIcon(str(self.plugin_dir /"icon.png")))
        self.setWindowFlags(self.windowFlags() | Qt.Window)
        self.setStyleSheet(WORKBENCH_STYLE)
        self.resize(420, 720)

        self.splitter = QSplitter(Qt.Horizontal, self)
        self.splitter.setHandleWidth(8)
        self.splitter.setChildrenCollapsible(False)
        self.setCentralWidget(self.splitter)
        self.assistant = LandslideAIDock(
            iface,
            self.splitter,
            self.plugin_dir,
        )
        self.assistant.setMinimumWidth(420)
        self.assistant.setMaximumWidth(420)
        self.splitter.addWidget(self.assistant)
        self.splitter.setStretchFactor(0, 0)
        self.splitter.setStretchFactor(1, 1)
        self._apply_shadow(self.assistant)
        self.viewer = None
        self._width_before_designer = None
        self._designer_expanded_width = 0
        self._pending_map_switch = False
        self._map_refresh_timer = QTimer(self)
        self._map_refresh_timer.setSingleShot(True)
        self._map_refresh_timer.setInterval(120)
        self._map_refresh_timer.timeout.connect(
            self._flush_map_refresh
        )
        self.assistant.viewer_requested.connect(self.open_viewer)
        self.assistant.area_changed.connect(self._on_area_changed)
        self.assistant.map_refresh_requested.connect(
            self._request_map_refresh
        )
        self.assistant.report_layout_provider = (
            self._current_report_layout
        )

    def _current_report_layout(self):
        if self.viewer is None:
            return None
        return self.viewer.current_layout()

    def _on_area_changed(self):
        self._request_map_refresh(False)

    def _request_map_refresh(self, switch_to_map: bool = False):
        self._pending_map_switch = (
            self._pending_map_switch or bool(switch_to_map)
        )
        self._map_refresh_timer.start()

    def _flush_map_refresh(self):
        switch_to_map = self._pending_map_switch
        self._pending_map_switch = False
        project_root, _ = self.assistant._backend_paths()
        if project_root is None:
            return
        if switch_to_map and (
            self.viewer is None or self.viewer.isHidden()
        ):
            self.open_viewer()
        if self.viewer is None:
            return
        if switch_to_map:
            self.viewer.tabs.setCurrentIndex(0)
        self.viewer.refresh_current_area(project_root)
        if (
            not switch_to_map
            and not self.viewer.isHidden()
            and self.viewer.tabs.currentIndex() == 1
        ):
            self.viewer.refresh_layouts()

    def open_viewer(self):
        project_root, _ = self.assistant._backend_paths()
        if project_root is None:
            QMessageBox.warning(
                self,
                "尚未打开研究项目",
                "请先点击“项目”，打开或新建一个研究项目。",
            )
            return

        created = self.viewer is None
        if created:
            self.viewer = StandaloneViewerWidget(
                self.iface,
                project_root,
                self.plugin_dir,
                self.splitter,
            )
            self.viewer.minimum_width_changed.connect(
                self._on_viewer_minimum_width_changed
            )
            self.viewer.designer_opening.connect(
                self._on_designer_opening
            )
            self.splitter.addWidget(self.viewer)
            self.splitter.setStretchFactor(1, 1)
            self.viewer.hide_requested.connect(self.collapse_viewer)
        else:
            self.viewer.refresh_current_area(project_root)
        self.viewer.show()
        self.viewer.update_minimum_width()
        self._on_viewer_minimum_width_changed(
            self.viewer.minimumWidth()
        )
        target_width = max(1200, self.minimumWidth())
        self.splitter.setSizes(
            [
                420,
                max(
                    780,
                    target_width
                    - 420
                    - self.splitter.handleWidth(),
                ),
            ]
        )
        self.resize(target_width, 720)
        self.show_centered()
        if created:
            self.viewer.refresh_current_area(project_root)
            self.viewer.refresh_layouts()
        elif self.viewer.tabs.currentIndex() == 1:
            self.viewer.refresh_layouts()

    def _on_viewer_minimum_width_changed(self, viewer_width: int):
        if self.viewer is None or self.viewer.isHidden():
            return
        required = (
            420
            + self.splitter.handleWidth()
            + max(0, int(viewer_width))
        )
        previous_required = self.minimumWidth()
        self.setMinimumWidth(required)
        if required > previous_required:
            if self.width() < required:
                self.resize(required, self.height())
            if self._width_before_designer is not None:
                self._designer_expanded_width = max(
                    self._width_before_designer,
                    required,
                )
            return
        if required < previous_required:
            restore_width = self._width_before_designer
            expanded_width = self._designer_expanded_width
            self._width_before_designer = None
            self._designer_expanded_width = 0
            if (
                restore_width is not None
                and self.width() <= expanded_width + 8
            ):
                self.resize(
                    max(required, restore_width),
                    self.height(),
                )

    def _on_designer_opening(self):
        self._width_before_designer = self.width()

    def _target_screen(self):
        app = QApplication.instance()
        main = None
        try:
            if self.iface is not None:
                main = self.iface.mainWindow()
        except Exception:
            main = None
        if main is not None and main.isVisible():
            handle = main.windowHandle()
            if handle is not None and handle.screen() is not None:
                return handle.screen()
            if app is not None:
                screen = app.screenAt(main.frameGeometry().center())
                if screen is not None:
                    return screen
        if app is not None:
            screen = app.screenAt(self.frameGeometry().center())
            if screen is not None:
                return screen
            return app.primaryScreen()
        return None

    def center_on_screen(self):
        screen = self._target_screen()
        if screen is None:
            return
        available = screen.availableGeometry()
        frame = self.frameGeometry()
        frame.moveCenter(available.center())
        x = max(
            available.left(),
            min(
                frame.left(),
                available.right() - frame.width() + 1,
            ),
        )
        y = max(
            available.top(),
            min(
                frame.top(),
                available.bottom() - frame.height() + 1,
            ),
        )
        self.move(x, y)

    def show_centered(self):
        self.show()
        self.raise_()
        self.activateWindow()
        self.center_on_screen()
        QTimer.singleShot(0, self.center_on_screen)

    def collapse_viewer(self):
        if self.viewer is None:
            return
        # 关闭设计器面板(如果打开)
        if hasattr(self.viewer, 'designer_panel') and self.viewer.designer_panel is not None:
            self.viewer.designer_panel.hide()
        
        self.viewer._suspend_layout_view()
        self.viewer.hide()
        self._width_before_designer = None
        self._designer_expanded_width = 0
        # 强制设置splitter尺寸
        self.splitter.setSizes([420, 0])
        # 移除最小宽度限制(如果有)
        self.setMinimumWidth(420)
        self.setMaximumWidth(16777215)  # Qt默认最大值
        # 调整窗口大小
        self.setFixedWidth(420)  # 先固定宽度
        self.resize(420, self.height())
        # 强制更新布局
        self.splitter.update()
        self.update()
        # 然后移除固定宽度限制,允许再次打开viewer
        QTimer.singleShot(100, lambda: self.setMaximumWidth(16777215))

    @staticmethod
    def _apply_shadow(widget):
        shadow = QGraphicsDropShadowEffect(widget)
        shadow.setBlurRadius(24)
        shadow.setOffset(0, 6)
        shadow.setColor(QColor(15, 23, 42, 32))
        widget.setGraphicsEffect(shadow)

    def stop_agent(self):
        self.assistant.stop_agent()

    def showEvent(self, event):
        super().showEvent(event)
        self.assistant.ensure_knowledge_service()

    def shutdown(self):
        self._map_refresh_timer.stop()
        if self.viewer is not None and hasattr(self.viewer, "dispose"):
            self.viewer.dispose()
        self.assistant.stop_agent()
        self.assistant.stop_knowledge_service()
        self.close()

    def closeEvent(self, event):
        self._map_refresh_timer.stop()
        if self.viewer is not None and hasattr(self.viewer, "dispose"):
            self.viewer.dispose()
        self.assistant.stop_agent()
        self.assistant.stop_knowledge_service()
        super().closeEvent(event)
