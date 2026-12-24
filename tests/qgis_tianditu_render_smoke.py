import os
from pathlib import Path
import sys


PROJECT_ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(PROJECT_ROOT))

from qgis.core import (  # noqa: E402
    QgsApplication,
    QgsProject,
    QgsRasterLayer,
)
from qgis.PyQt.QtCore import QEventLoop, QTimer  # noqa: E402

from qgis_plugin.landslide_ai_qgis.standalone_viewer import (  # noqa: E402
    StandaloneViewerWidget,
)
from qgis_plugin.landslide_ai_qgis.backend import output_paths  # noqa: E402
from qgis_plugin.landslide_ai_qgis.renderer import (  # noqa: E402
    apply_green_red_renderer,
)


class FakeIface:
    @staticmethod
    def mainWindow():
        return None


def main() -> None:
    app = QgsApplication([], False)
    app.initQgis()
    viewer = StandaloneViewerWidget(FakeIface(), PROJECT_ROOT)
    viewer.resize(1100, 700)
    viewer.show()
    viewer.settings.setValue(
        "landslide_ai/tianditu_token",
        "74d64a1fd3a4b56961b7f81e69f26e99"
    )
    viewer.basemap_combo.setCurrentIndex(
        viewer.basemap_combo.findData("vec")
    )
    _, class_path = output_paths(PROJECT_ROOT)
    if class_path.is_file():
        class_layer = QgsRasterLayer(
            str(class_path),
            "test_susceptibility",
            "gdal",
        )
        apply_green_red_renderer(class_layer, "class")
        QgsProject.instance().addMapLayer(class_layer)
    viewer.refresh_map()
    viewer.canvas.refresh()
    loop = QEventLoop()
    QTimer.singleShot(12000, loop.quit)
    loop.exec_()
    output = PROJECT_ROOT / "output" / "ui" / "tianditu_render.png"
    output.parent.mkdir(parents=True, exist_ok=True)
    viewer.canvas.grab().save(str(output))
    print("layers", viewer.canvas.layerCount())
    print("output", output)
    sys.stdout.flush()
    viewer.close()
    os._exit(0)


if __name__ == "__main__":
    main()
