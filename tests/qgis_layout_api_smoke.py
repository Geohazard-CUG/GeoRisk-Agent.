from pathlib import Path
import sys


PROJECT_ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(PROJECT_ROOT))

from qgis.core import (  # noqa: E402
    QgsApplication,
    QgsCoordinateReferenceSystem,
    QgsFillSymbol,
    QgsLayerTree,
    QgsLayoutItemLegend,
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
    QgsRasterLayer,
    QgsUnitTypes,
)

from qgis_plugin.landslide_ai_qgis.layout_designer import (  # noqa: E402
    DISTANCE_KILOMETERS,
)


def main() -> None:
    app = QgsApplication([], False)
    app.initQgis()
    layout = QgsPrintLayout(QgsProject.instance())
    layout.initializeDefaults()
    layout.setName("layout_api_smoke")
    layout.pageCollection().page(0).setPageSize(
        QgsLayoutSize(
            297,
            210,
            QgsUnitTypes.LayoutMillimeters,
        )
    )

    map_item = QgsLayoutItemMap(layout)
    layout.addLayoutItem(map_item)
    map_item.attemptMove(
        QgsLayoutPoint(
            10,
            20,
            QgsUnitTypes.LayoutMillimeters,
        )
    )
    map_item.attemptResize(
        QgsLayoutSize(
            277,
            135,
            QgsUnitTypes.LayoutMillimeters,
        )
    )
    for method in (
        "setLayers",
        "zoomToExtent",
        "setFrameEnabled",
        "setFrameStrokeWidth",
        "attemptMove",
        "attemptResize",
    ):
        assert hasattr(map_item, method), method

    layer = QgsRasterLayer(
        str(PROJECT_ROOT / "data" / "slope.tif"),
        "slope",
        "gdal",
    )
    assert layer.isValid()
    map_item.setLayers([layer])
    map_item.zoomToExtent(layer.extent())
    map_item.setFrameEnabled(True)
    map_item.setFrameStrokeWidth(
        QgsLayoutMeasurement(
            0.35,
            QgsUnitTypes.LayoutMillimeters,
        )
    )

    grid = QgsLayoutItemMapGrid("Graticule", map_item)
    map_item.grids().addGrid(grid)
    grid.setEnabled(True)
    grid.setCrs(QgsCoordinateReferenceSystem("EPSG:4326"))
    grid.setUnits(QgsLayoutItemMapGrid.MapUnit)
    grid.setIntervalX(0.1)
    grid.setIntervalY(0.1)
    grid.setStyle(QgsLayoutItemMapGrid.Solid)
    grid.setFrameStyle(QgsLayoutItemMapGrid.ExteriorTicks)

    scalebar = QgsLayoutItemScaleBar(layout)
    layout.addLayoutItem(scalebar)
    for method in (
        "setLinkedMap",
        "setUnits",
        "setUnitLabel",
        "setNumberOfSegments",
        "setStyle",
        "applyDefaultSize",
    ):
        assert hasattr(scalebar, method), method
    scalebar.setUnits(DISTANCE_KILOMETERS)
    scalebar.setLinkedMap(map_item)
    scalebar.applyDefaultSize()

    legend = QgsLayoutItemLegend(layout)
    layout.addLayoutItem(legend)
    for method in (
        "setLinkedMap",
        "setAutoUpdateModel",
        "setColumnCount",
        "setTitle",
    ):
        assert hasattr(legend, method), method
    legend.setLinkedMap(map_item)
    legend.setAutoUpdateModel(False)
    print("legend linked", flush=True)
    tree = QgsLayerTree()
    tree.addLayer(layer)
    print("legend tree populated", flush=True)
    legend.model().setRootGroup(tree)
    print("legend model rebound", flush=True)

    picture = QgsLayoutItemPicture(layout)
    layout.addLayoutItem(picture)
    assert hasattr(picture, "setPicturePath")
    assert hasattr(picture, "setMode")

    shape = QgsLayoutItemShape(layout)
    layout.addLayoutItem(shape)
    assert hasattr(shape, "setShapeType")
    assert hasattr(shape, "setSymbol")
    shape.setShapeType(QgsLayoutItemShape.Rectangle)
    shape.setSymbol(
        QgsFillSymbol.createSimple(
            {
                "style": "no",
                "outline_style": "solid",
                "outline_color": "#334155",
                "outline_width": "0.35",
            }
        )
    )
    layout.refresh()
    print("layout refreshed", flush=True)
    print("QGIS layout API smoke test OK")


if __name__ == "__main__":
    main()
