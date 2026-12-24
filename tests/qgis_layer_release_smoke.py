import asyncio
import json
import os
import sys
import tempfile
from pathlib import Path
from types import SimpleNamespace


PROJECT_ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(PROJECT_ROOT / "src"))

from osgeo import gdal, osr  # noqa: E402
from qgis.core import (  # noqa: E402
    QgsApplication,
    QgsProject,
    QgsRasterLayer,
)

from landslide_ai_agent.mapping import (  # noqa: E402
    release_layers_for_output_root,
)


class ProjectSession:
    async def call_tool(self, tool_name, arguments=None):
        arguments = arguments or {}
        project = QgsProject.instance()
        if tool_name == "get_layers":
            payload = {
                "layers": [
                    {"id": layer_id, "name": layer.name()}
                    for layer_id, layer in project.mapLayers().items()
                ],
                "total_count": len(project.mapLayers()),
            }
        elif tool_name == "get_layer_info":
            layer = project.mapLayer(arguments["layer_id"])
            payload = {
                "id": layer.id(),
                "name": layer.name(),
                "source": layer.source(),
            }
        elif tool_name == "remove_layer":
            project.removeMapLayer(arguments["layer_id"])
            payload = {"ok": True}
        else:
            payload = {}
        return SimpleNamespace(
            content=[
                SimpleNamespace(
                    text=json.dumps(payload, ensure_ascii=False)
                )
            ],
            is_error=False,
            structuredContent=None,
        )


def _create_raster(path: Path) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    dataset = gdal.GetDriverByName("GTiff").Create(
        str(path),
        4,
        4,
        1,
        gdal.GDT_Byte,
    )
    dataset.SetGeoTransform((0, 1, 0, 4, 0, -1))
    srs = osr.SpatialReference()
    srs.ImportFromEPSG(4326)
    dataset.SetProjection(srs.ExportToWkt())
    band = dataset.GetRasterBand(1)
    band.Fill(1)
    band.FlushCache()
    dataset.Close()


def main() -> None:
    gdal.UseExceptions()
    app = QgsApplication([], False)
    app.initQgis()
    try:
        with tempfile.TemporaryDirectory() as temporary:
            try:
                root = Path(temporary)
                output_root = root / "output" / "susceptibility_test"
                raster = (
                    output_root
                    / "prediction"
                    / "susceptibility_class.tif"
                )
                _create_raster(raster)
                layer = QgsRasterLayer(
                    str(raster),
                    "滑坡易发性_随机森林_20261221_100000",
                    "gdal",
                )
                assert layer.isValid()
                QgsProject.instance().addMapLayer(layer)
                layer_id = layer.id()

                removed = asyncio.run(
                    release_layers_for_output_root(
                        ProjectSession(),
                        output_root,
                    )
                )
                assert [item["id"] for item in removed] == [layer_id]
                backup = root / "output" / "old_backup"
                output_root.rename(backup)
                assert backup.is_dir()
                assert not output_root.exists()
            finally:
                QgsProject.instance().clear()
        print("QGIS layer release smoke test OK")
        sys.stdout.flush()
    finally:
        app.exitQgis()
    os._exit(0)


if __name__ == "__main__":
    main()
