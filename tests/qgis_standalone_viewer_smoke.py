import os
from pathlib import Path
import json
import shutil
import sys
import tempfile


PROJECT_ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(PROJECT_ROOT))

from qgis.core import (  # noqa: E402
    QgsApplication,
    QgsProject,
    QgsVectorLayer,
)
from qgis.PyQt.QtWidgets import QPushButton  # noqa: E402

from qgis_plugin.landslide_ai_qgis.standalone_viewer import (  # noqa: E402
    StandaloneMapWindow,
)


class FakeIface:
    @staticmethod
    def mainWindow():
        return None


def main() -> None:
    app = QgsApplication([], False)
    app.initQgis()
    project = QgsProject.instance()
    temporary = Path(
        tempfile.mkdtemp(prefix="landslide-viewer-smoke-")
    )
    vector_path = temporary / "sample.geojson"
    vector_path.write_text(
        json.dumps(
            {
                "type": "FeatureCollection",
                "features": [
                    {
                        "type": "Feature",
                        "properties": {"id": 1},
                        "geometry": {
                            "type": "Point",
                            "coordinates": [110.0, 30.0],
                        },
                    }
                ],
            }
        ),
        encoding="utf-8",
    )
    layer = QgsVectorLayer(
        str(vector_path),
        "sample",
        "ogr",
    )
    assert layer.isValid()
    project.addMapLayer(layer)

    window = StandaloneMapWindow(FakeIface(), temporary)
    window.refresh_map()
    assert window.canvas.layerCount() >= 1
    assert window.history_combo.currentData() is None
    assert window.history_combo.isEnabled() is False
    window.zoom_to_data()

    xyz_layer = window._xyz_layer("vec", "天地图测试", "test-token")
    assert xyz_layer is not None
    assert window.tabs.count() == 2
    assert [
        window.tabs.tabText(index)
        for index in range(window.tabs.count())
    ] == ["地图视图", "布局预览"]
    assert window.banner_label.pixmap() is not None
    assert not window.banner_label.pixmap().isNull()
    assert not any(
        "cesium" in button.text().lower()
        for button in window.findChildren(QPushButton)
    )
    window.close()
    if hasattr(window, "dispose"):
        window.dispose()
    shutil.rmtree(temporary, ignore_errors=True)
    print("Standalone viewer API smoke test OK")
    sys.stdout.flush()
    os._exit(0)


if __name__ == "__main__":
    main()
