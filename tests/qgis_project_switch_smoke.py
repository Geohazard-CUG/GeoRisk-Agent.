import json
import os
import shutil
import sys
import tempfile
from pathlib import Path


PROJECT_ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(PROJECT_ROOT))
sys.path.insert(0, str(PROJECT_ROOT / "src"))

from qgis.core import QgsApplication, QgsProject, QgsSettings, QgsVectorLayer  # noqa: E402

from landslide_ai_agent import project as project_meta  # noqa: E402
from qgis_plugin.landslide_ai_qgis.dock_widget import LandslideAIDock  # noqa: E402


class FakeIface:
    @staticmethod
    def mainWindow():
        return None


def _geojson(path: Path, x: float) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(
        json.dumps(
            {
                "type": "FeatureCollection",
                "features": [
                    {
                        "type": "Feature",
                        "properties": {"name": path.stem},
                        "geometry": {
                            "type": "Point",
                            "coordinates": [x, 30.0],
                        },
                    }
                ],
            }
        ),
        encoding="utf-8",
    )


def _prepare_project_fixture(dock, root: Path, layer_name: str, x: float):
    project_meta.create_project(root, root.name)
    paths = project_meta.resolve_project_paths(root)
    data_file = paths.data_dir / f"{layer_name.lower()}.geojson"
    _geojson(data_file, x)
    qgs = QgsProject.instance()
    qgs.clear()
    qgs.setFileName(str(paths.qgis_project))
    layer = QgsVectorLayer(str(data_file), layer_name, "ogr")
    assert layer.isValid(), layer_name
    qgs.addMapLayer(layer)
    saved, detail = dock._save_qgis_project(root)
    assert saved, detail
    qgs.clear()
    return paths


def main() -> None:
    app = QgsApplication([], False)
    app.initQgis()
    settings = QgsSettings()
    previous_app = settings.value(
        "landslide_ai/project_root",
        "",
        type=str,
    )
    previous_current = settings.value(
        "landslide_ai/current_project_dir",
        "",
        type=str,
    )
    recent_path = project_meta.recent_projects_file()
    recent_existed = recent_path.is_file()
    recent_backup = recent_path.read_bytes() if recent_existed else None
    settings.setValue(
        "landslide_ai/project_root",
        str(PROJECT_ROOT),
    )
    settings.setValue(
        "landslide_ai/current_project_dir",
        str(PROJECT_ROOT),
    )
    temporary = Path(tempfile.mkdtemp(prefix="landslide-project-smoke-"))
    dock = LandslideAIDock(
        FakeIface(),
        None,
        PROJECT_ROOT / "qgis_plugin" / "landslide_ai_qgis",
    )
    try:
        # The program checkout is not a study project, so a stale setting
        # pointing at it must be discarded on startup.
        assert dock.current_project_dir is None
        root_a = temporary / "Projects" / "项目甲"
        root_b = temporary / "Projects" / "项目乙"
        paths_a = _prepare_project_fixture(
            dock,
            root_a,
            "layer_a",
            112.0,
        )
        _prepare_project_fixture(
            dock,
            root_b,
            "layer_b",
            114.0,
        )
        assert dock.switch_project(root_a), "open project A from no project failed"
        assert dock.current_project_dir == root_a.resolve()
        names = {
            layer.name()
            for layer in QgsProject.instance().mapLayers().values()
        }
        assert names == {"layer_a"}, names

        assert dock.switch_project(root_b), "switch to project B failed"
        names = {
            layer.name()
            for layer in QgsProject.instance().mapLayers().values()
        }
        assert names == {"layer_b"}, names
        assert dock.current_project_dir == root_b.resolve()
        assert Path(
            dock.settings.value(
                "landslide_ai/current_project_dir",
                "",
                type=str,
            )
        ) == root_b.resolve()
        assert dock.current_area_label.text() == "当前项目：项目乙"
        payload_b = json.loads(
            (root_b / "project.json").read_text(encoding="utf-8")
        )
        assert payload_b.get("qgis_project_saved_at")

        root_c = temporary / "Projects" / "空白项目"
        project_meta.create_project(root_c, "空白项目")
        assert dock.switch_project(root_c), "switch to blank project failed"
        assert QgsProject.instance().mapLayers() == {}
        assert Path(QgsProject.instance().fileName()).resolve() == (
            root_c / "project.qgz"
        ).resolve()

        # Copying the whole project folder must keep the saved QGIS layer
        # usable because project paths are written relative to project.qgz.
        copied = temporary / "Copied" / "项目甲"
        shutil.copytree(root_a, copied)
        project_meta.open_project(copied)
        assert dock._load_qgis_project(copied)
        copied_layers = [
            layer
            for layer in QgsProject.instance().mapLayers().values()
        ]
        assert len(copied_layers) == 1
        assert copied_layers[0].name() == "layer_a"
        assert copied_layers[0].isValid(), copied_layers[0].source()
        source_path = Path(copied_layers[0].source()).resolve()
        assert copied.resolve() in source_path.parents
        assert paths_a.root.resolve() not in source_path.parents
    finally:
        dock.close()
        QgsProject.instance().clear()
        if previous_app:
            settings.setValue(
                "landslide_ai/project_root",
                previous_app,
            )
        else:
            settings.remove("landslide_ai/project_root")
        if previous_current:
            settings.setValue(
                "landslide_ai/current_project_dir",
                previous_current,
            )
        else:
            settings.remove("landslide_ai/current_project_dir")
        settings.sync()
        if recent_existed and recent_backup is not None:
            recent_path.parent.mkdir(parents=True, exist_ok=True)
            recent_path.write_bytes(recent_backup)
        else:
            recent_path.unlink(missing_ok=True)
        app.exitQgis()
        shutil.rmtree(temporary, ignore_errors=True)
    print("QGIS project switch smoke test OK")
    sys.stdout.flush()
    os._exit(0)


if __name__ == "__main__":
    main()
