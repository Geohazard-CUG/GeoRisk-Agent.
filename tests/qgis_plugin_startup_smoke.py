import os
from pathlib import Path
import shutil
import sys
import tempfile


PROJECT_ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(PROJECT_ROOT))
sys.path.insert(0, str(PROJECT_ROOT / "src"))

from qgis.core import QgsApplication, QgsSettings  # noqa: E402
from qgis.PyQt.QtWidgets import QMainWindow  # noqa: E402

from landslide_ai_agent import project as project_meta  # noqa: E402
from qgis_plugin.landslide_ai_qgis.assistant_window import (  # noqa: E402
    AssistantWindow,
)
from qgis_plugin.landslide_ai_qgis.plugin import (  # noqa: E402
    LandslideAIPlugin,
)


class FakeIface:
    def __init__(self):
        self._main_window = QMainWindow()

    def mainWindow(self):
        return self._main_window

    def addToolBarIcon(self, _action):
        pass

    def removeToolBarIcon(self, _action):
        pass

    def addPluginToMenu(self, _menu, _action):
        pass

    def removePluginMenu(self, _menu, _action):
        pass


def main() -> None:
    app = QgsApplication([], False)
    app.initQgis()
    settings = QgsSettings()
    previous_root = settings.value(
        "landslide_ai/project_root",
        "",
        type=str,
    )
    previous_current = settings.value(
        "landslide_ai/current_project_dir",
        "",
        type=str,
    )
    temporary = Path(tempfile.mkdtemp(prefix="landslide-startup-smoke-"))
    project_root = temporary / "项目启动"
    project_meta.create_project(project_root, "项目启动")
    settings.setValue("landslide_ai/project_root", str(PROJECT_ROOT))
    settings.setValue(
        "landslide_ai/current_project_dir",
        str(project_root),
    )

    plugin = LandslideAIPlugin(FakeIface())
    first_show = []
    original_show_event = AssistantWindow.showEvent

    def recording_show_event(window, event):
        original_show_event(window, event)
        first_show.append(
            {
                "width": window.width(),
                "viewer_ready": (
                    window.viewer is not None
                    and not window.viewer.isHidden()
                    and window.viewer.tabs.count() == 2
                ),
            }
        )

    AssistantWindow.showEvent = recording_show_event
    try:
        plugin.initGui()
        for _ in range(3):
            app.processEvents()

        assert plugin.dock is not None
        assert plugin.action.text() == "滑坡风险评价智能体"
        assert plugin.dock.isVisible()
        assert plugin.dock.windowTitle() == "滑坡风险评价智能体"
        assert plugin.dock.viewer is not None
        assert plugin.dock.viewer.isVisible()
        assert plugin.dock.viewer.tabs.count() == 2
        assert first_show
        assert first_show[0]["width"] >= 1200
        assert first_show[0]["viewer_ready"]
        print("Plugin startup workbench smoke test OK")
        sys.stdout.flush()
    finally:
        AssistantWindow.showEvent = original_show_event
        plugin.unload()
        settings.setValue("landslide_ai/project_root", previous_root)
        if previous_current:
            settings.setValue(
                "landslide_ai/current_project_dir",
                previous_current,
            )
        else:
            settings.remove("landslide_ai/current_project_dir")
        settings.sync()
        shutil.rmtree(temporary, ignore_errors=True)
    os._exit(0)


if __name__ == "__main__":
    main()
