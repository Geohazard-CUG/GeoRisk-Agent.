import os
from pathlib import Path
import sys
from urllib.parse import quote


PROJECT_ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(PROJECT_ROOT))

from qgis.core import (  # noqa: E402
    QgsApplication,
    QgsCoordinateReferenceSystem,
    QgsCoordinateTransform,
    QgsMapRendererParallelJob,
    QgsMapSettings,
    QgsProject,
    QgsRasterLayer,
    QgsRectangle,
)
from qgis.PyQt.QtCore import QSize  # noqa: E402
from qgis.PyQt.QtGui import QColor  # noqa: E402

from qgis_plugin.landslide_ai_qgis.standalone_viewer import (  # noqa: E402
    StandaloneViewerWidget,
)


def render(layer, output_path: Path):
    extent_4326 = QgsRectangle(102, 20, 125, 45)
    transform = QgsCoordinateTransform(
        QgsCoordinateReferenceSystem("EPSG:4326"),
        QgsCoordinateReferenceSystem("EPSG:3857"),
        QgsProject.instance(),
    )
    settings = QgsMapSettings()
    settings.setLayers([layer])
    settings.setDestinationCrs(
        QgsCoordinateReferenceSystem("EPSG:3857")
    )
    settings.setExtent(transform.transformBoundingBox(extent_4326))
    settings.setOutputSize(QSize(900, 600))
    settings.setBackgroundColor(QColor("#FFFFFF"))
    job = QgsMapRendererParallelJob(settings)
    job.start()
    job.waitForFinished()
    image = job.renderedImage()
    image.save(str(output_path))
    colors = {
        image.pixelColor(x, y).name()
        for x in range(0, image.width(), 50)
        for y in range(0, image.height(), 50)
    }
    print(output_path.name, "colors", len(colors), sorted(colors)[:8])


def main():
    app = QgsApplication([], False)
    app.initQgis()
    output_dir = PROJECT_ROOT / "output" / "ui"
    output_dir.mkdir(parents=True, exist_ok=True)

    td = StandaloneViewerWidget._xyz_layer(
        "vec",
        "tianditu",
        "74d64a1fd3a4b56961b7f81e69f26e99",
    )
    print("tianditu", td.isValid(), td.providerType())
    render(td, output_dir / "tianditu_job.png")

    os_url = "https://tile.openstreetmap.org/{z}/{x}/{y}.png"
    os_uri = (
        "type=xyz&url="
        + quote(os_url, safe="")
        + "&zmin=0&zmax=19"
    )
    osm = QgsRasterLayer(os_uri, "osm", "wms")
    print("osm", osm.isValid(), osm.providerType())
    render(osm, output_dir / "osm_job.png")

    local = QgsRasterLayer(
        str(PROJECT_ROOT / "data" / "slope.tif"),
        "local",
        "gdal",
    )
    settings = QgsMapSettings()
    settings.setLayers([local])
    settings.setDestinationCrs(local.crs())
    settings.setExtent(local.extent())
    settings.setOutputSize(QSize(900, 600))
    settings.setBackgroundColor(QColor("#FFFFFF"))
    job = QgsMapRendererParallelJob(settings)
    job.start()
    job.waitForFinished()
    image = job.renderedImage()
    image.save(str(output_dir / "local_job.png"))
    colors = {
        image.pixelColor(x, y).name()
        for x in range(0, image.width(), 50)
        for y in range(0, image.height(), 50)
    }
    print("local", local.isValid(), "colors", len(colors))
    sys.stdout.flush()
    os._exit(0)


if __name__ == "__main__":
    main()
