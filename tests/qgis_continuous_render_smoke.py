import os
from pathlib import Path
import sys


PROJECT_ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(PROJECT_ROOT))

from qgis.core import QgsApplication, QgsRectangle  # noqa: E402
from qgis.PyQt.QtCore import QEventLoop, QTimer  # noqa: E402

from qgis_plugin.landslide_ai_qgis.standalone_viewer import (  # noqa: E402
    StandaloneViewerWidget,
)


class FakeIface:
    @staticmethod
    def mainWindow():
        return None


def main():
    app = QgsApplication([], False)
    app.initQgis()
    viewer = StandaloneViewerWidget(FakeIface(), PROJECT_ROOT)
    print("viewer created", flush=True)
    viewer.resize(1100, 700)
    viewer.show()
    viewer.source_combo.setCurrentIndex(
        viewer.source_combo.findData("probability")
    )
    print("probability selected", flush=True)
    viewer.basemap_combo.setCurrentIndex(0)
    viewer.show_river.setChecked(False)
    print("river disabled", flush=True)
    viewer.refresh_map()
    print("map refreshed", flush=True)
    viewer.open_layout_designer()
    viewer.designer_panel.generate_layout()
    QgsApplication.instance().processEvents()
    current_layout = viewer.current_layout()
    from qgis.core import QgsLayoutItemMap

    layout_map = next(
        item
        for item in current_layout.items()
        if isinstance(item, QgsLayoutItemMap)
    )
    print(
        "layout_layers",
        [layer.name() for layer in layout_map.layers()],
        flush=True,
    )
    loop = QEventLoop()
    QTimer.singleShot(4000, loop.quit)
    loop.exec_()
    print("event loop finished", flush=True)
    output = PROJECT_ROOT / "output" / "ui" / "continuous_render.png"
    output.parent.mkdir(parents=True, exist_ok=True)
    viewer.canvas.grab().save(str(output))
    viewer.grab().save(
        str(PROJECT_ROOT / "output" / "ui" / "map_ui_preview.png")
    )
    no_river_output = (
        PROJECT_ROOT / "output" / "ui" / "continuous_no_river.png"
    )
    viewer.canvas.grab().save(str(no_river_output))
    viewer.source_combo.setCurrentIndex(
        viewer.source_combo.findData("class")
    )
    viewer.refresh_map()
    loop = QEventLoop()
    QTimer.singleShot(2000, loop.quit)
    loop.exec_()
    class_output = (
        PROJECT_ROOT / "output" / "ui" / "class_no_river.png"
    )
    viewer.canvas.grab().save(str(class_output))
    viewer.show_river.setChecked(True)
    viewer.refresh_map()
    loop = QEventLoop()
    QTimer.singleShot(3000, loop.quit)
    loop.exec_()
    river_output = (
        PROJECT_ROOT / "output" / "ui" / "continuous_with_river.png"
    )
    viewer.canvas.grab().save(str(river_output))
    print("layers", viewer.canvas.layerCount())
    print("river", viewer._river_layer.isValid() if viewer._river_layer else None)
    print("output", output)
    print("no_river", no_river_output)
    print("with_river", river_output)
    print("class_no_river", class_output)
    sys.stdout.flush()
    viewer.close()
    os._exit(0)


if __name__ == "__main__":
    main()
