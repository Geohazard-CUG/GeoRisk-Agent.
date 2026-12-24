import sys

from qgis.PyQt.QtCore import QTimer
from qgis.PyQt.QtGui import QIcon
from qgis.PyQt.QtWidgets import QAction, QApplication


class LandslideAIPlugin:
    def __init__(self, iface):
        self.iface = iface
        self.action = None
        self.dock = None
        self.plugin_dir = None

    def initGui(self):
        from pathlib import Path

        self.plugin_dir = Path(__file__).resolve().parent
        self.action = QAction(
            QIcon(str(self.plugin_dir / "icon.png")),
            "Landslide AI Agent",
            self.iface.mainWindow(),
        )
        self.action.setObjectName("LandslideAIAgentAction")
        self.action.triggered.connect(self.show_dock)
        self.iface.addToolBarIcon(self.action)
        self.iface.addPluginToMenu("&Landslide AI", self.action)
        app = QApplication.instance()
        if app is not None:
            app.aboutToQuit.connect(self._stop_backend_processes)
        QTimer.singleShot(0, self.show_dock)

    def show_dock(self):
        from .assistant_window import AssistantWindow

        if self.dock is None:
            self.dock = AssistantWindow(
                self.iface,
                self.plugin_dir,
            )
            self.dock.setObjectName("LandslideAIAgentDock")
        project_root, _ = self.dock.assistant._backend_paths()
        if project_root is not None and (
            self.dock.viewer is None or self.dock.viewer.isHidden()
        ):
            self.dock.open_viewer()
            return
        self.dock.show_centered()

    def unload(self):
        app = QApplication.instance()
        if app is not None:
            try:
                app.aboutToQuit.disconnect(
                    self._stop_backend_processes
                )
            except (RuntimeError, TypeError):
                pass
        if self.action is not None:
            self.iface.removePluginMenu("&Landslide AI", self.action)
            self.iface.removeToolBarIcon(self.action)
        if self.dock is not None:
            self.dock.shutdown()
            self.dock.deleteLater()
            self.dock = None
        self._purge_submodules()

    def _stop_backend_processes(self):
        if self.dock is None:
            return
        self.dock.assistant.stop_agent()
        self.dock.assistant.stop_knowledge_service()

    def _purge_submodules(self):
        package_name = __package__
        if not package_name:
            return
        prefix = f"{package_name}."
        for module_name in sorted(sys.modules):
            if (
                module_name.startswith(prefix)
                and module_name != __name__
            ):
                sys.modules.pop(module_name, None)

