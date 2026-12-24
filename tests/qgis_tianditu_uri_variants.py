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
    QgsMessageLog,
    QgsProject,
    QgsRasterLayer,
    QgsRectangle,
)
from qgis.PyQt.QtCore import QSize  # noqa: E402
from qgis.PyQt.QtGui import QColor  # noqa: E402


TOKEN = os.environ.get("TIANDITU_TOKEN", "")
OUTPUT = PROJECT_ROOT / "output" / "ui"


def render(layer, name):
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
    settings.setExtent(
        transform.transformBoundingBox(
            QgsRectangle(102, 20, 125, 45)
        )
    )
    settings.setOutputSize(QSize(900, 600))
    settings.setBackgroundColor(QColor("#FFFFFF"))
    job = QgsMapRendererParallelJob(settings)
    job.start()
    job.waitForFinished()
    image = job.renderedImage()
    image.save(str(OUTPUT / f"{name}.png"))
    colors = {
        image.pixelColor(x, y).name()
        for x in range(0, image.width(), 50)
        for y in range(0, image.height(), 50)
    }
    print(name, layer.isValid(), len(colors))


def xyz_uri(encoded=True):
    url = (
        "https://t0.tianditu.gov.cn/vec_w/wmts?"
        "SERVICE=WMTS&REQUEST=GetTile&VERSION=1.0.0"
        "&LAYER=vec&STYLE=default&TILEMATRIXSET=w"
        "&FORMAT=tiles&TILEMATRIX={z}&TILEROW={y}"
        f"&TILECOL={{x}}&tk={TOKEN}"
    )
    if encoded:
        url = quote(url, safe="")
    return f"type=xyz&url={url}&zmin=0&zmax=18&crs=EPSG:3857"


def xyz_amp_encoded_uri():
    url = (
        "https://t0.tianditu.gov.cn/vec_w/wmts?"
        "SERVICE=WMTS&REQUEST=GetTile&VERSION=1.0.0"
        "&LAYER=vec&STYLE=default&TILEMATRIXSET=w"
        "&FORMAT=tiles&TILEMATRIX={z}&TILEROW={y}"
        f"&TILECOL={{x}}&tk={TOKEN}"
    )
    url = url.replace("&", "%26")
    return f"type=xyz&url={url}&zmin=0&zmax=18&crs=EPSG:3857"


def capabilities_uri(encoded_url=True):
    url = (
        "https://t0.tianditu.gov.cn/vec_w/wmts?"
        "SERVICE=WMTS&REQUEST=GetCapabilities&VERSION=1.0.0"
        f"&tk={TOKEN}"
    )
    if encoded_url:
        url = quote(url, safe="")
    return (
        f"url={url}&layers=vec&styles=default"
        "&format=image/png&crs=EPSG:3857"
    )


def main():
    app = QgsApplication([], False)
    app.initQgis()
    QgsApplication.messageLog().messageReceived.connect(
        lambda message, tag, level: print(
            "LOG", tag, level, message
        )
    )
    OUTPUT.mkdir(parents=True, exist_ok=True)
    variants = [
        ("xyz_encoded", xyz_uri(True)),
        ("xyz_plain", xyz_uri(False)),
        ("xyz_amp_encoded", xyz_amp_encoded_uri()),
    ]
    for name, uri in variants:
        layer = QgsRasterLayer(uri, name, "wms")
        print(name, "valid", layer.isValid())
        if layer.isValid():
            render(layer, name)
    sys.stdout.flush()
    os._exit(0)


if __name__ == "__main__":
    main()
