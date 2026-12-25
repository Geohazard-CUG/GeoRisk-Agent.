import os
from pathlib import Path
import shutil
import sys
import tempfile
import time


PROJECT_ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(PROJECT_ROOT))
sys.path.insert(0, str(PROJECT_ROOT / "src"))

_TEMPORARY_ROOT = Path(
    tempfile.mkdtemp(prefix="landslide-assistant-smoke-")
)
os.environ["QGIS_CUSTOM_CONFIG_PATH"] = str(
    _TEMPORARY_ROOT / "qgis-config"
)

from osgeo import gdal, osr  # noqa: E402
from qgis.core import (  # noqa: E402
    QgsApplication,
    QgsLayoutExporter,
    QgsPrintLayout,
    QgsProject,
    QgsRasterLayer,
)
from qgis.PyQt.QtCore import QEvent, QPoint, QPointF, Qt  # noqa: E402
from qgis.PyQt.QtGui import QMouseEvent  # noqa: E402
from qgis.PyQt.QtTest import QTest  # noqa: E402
from qgis.PyQt.QtWidgets import (  # noqa: E402
    QApplication,
    QMainWindow,
    QMessageBox,
)
from qgis_plugin.landslide_ai_qgis.assistant_window import (  # noqa: E402
    AssistantWindow,
)
from qgis_plugin.landslide_ai_qgis.backend import output_paths  # noqa: E402
from qgis_plugin.landslide_ai_qgis.standalone_viewer import (  # noqa: E402
    LayoutDragTool,
)
from landslide_ai_agent import project as project_meta  # noqa: E402


class FakeQgisWindow(QMainWindow):
    pass


class FakeIface:
    def __init__(self):
        self._main = FakeQgisWindow()

    def mainWindow(self):
        return self._main

    def activeLayer(self):
        return None

    def mapCanvas(self):
        return None


def _create_raster(
    path: Path,
    origin_x: float = 110.0,
) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    dataset = gdal.GetDriverByName("GTiff").Create(
        str(path),
        8,
        8,
        1,
        gdal.GDT_Float32,
    )
    dataset.SetGeoTransform(
        (origin_x, 0.01, 0.0, 30.0, 0.0, -0.01)
    )
    srs = osr.SpatialReference()
    srs.ImportFromEPSG(4326)
    dataset.SetProjection(srs.ExportToWkt())
    band = dataset.GetRasterBand(1)
    band.Fill(1.0)
    band.FlushCache()
    dataset.Close()


def _wait_until(app, predicate, timeout_ms: int = 1500) -> bool:
    deadline = time.monotonic() + timeout_ms / 1000.0
    while True:
        app.processEvents()
        if predicate():
            return True
        if time.monotonic() >= deadline:
            return False
        QTest.qWait(10)


def main() -> None:
    gdal.UseExceptions()
    app = QgsApplication([], False)
    app.initQgis()
    QMessageBox.warning = lambda _parent, _title, text, *args: print(
        f"warning dialog: {text}",
        flush=True,
    )
    temporary = _TEMPORARY_ROOT
    project_root = temporary / "项目工作台"
    project_meta.create_project(project_root, "项目工作台")
    slope_path = (
        project_meta.resolve_project_paths(project_root).data_dir
        / "slope.tif"
    )
    _create_raster(slope_path)
    _, layout_class_path = output_paths(project_root)
    _create_raster(layout_class_path)
    slope = QgsRasterLayer(
        str(slope_path),
        "slope",
        "gdal",
    )
    assert slope.isValid()
    QgsProject.instance().addMapLayer(slope)
    iface = FakeIface()
    window = AssistantWindow(
        iface,
        PROJECT_ROOT / "qgis_plugin" / "landslide_ai_qgis",
    )
    window.assistant.current_project_dir = project_root
    window.show()
    print("window shown", flush=True)
    window.open_viewer()
    print("viewer opened", flush=True)
    app.processEvents()

    assert window.parent() is None
    assert window.windowTitle() == "滑坡风险评价智能体"
    assert window.splitter.count() == 2
    assert window.viewer is not None
    assert window.viewer.window() is window
    assert window.assistant.window() is window
    assert window.viewer.canvas.extent().intersects(slope.extent())

    window.viewer.open_layout_designer()
    print("designer opened", flush=True)
    app.processEvents()
    assert window.viewer.designer_panel is not None
    assert not window.viewer.designer_panel.isHidden()
    assert window.viewer.workspace.count() == 2
    _, class_path = output_paths(project_root)
    if class_path.is_file():
        window.viewer.designer_panel.show_grid.setChecked(True)
        window.viewer.designer_panel.show_legend.setChecked(True)
        window.viewer.designer_panel.show_scalebar.setChecked(True)
        window.viewer.designer_panel.show_north_arrow.setChecked(True)
        window.viewer.designer_panel.show_outer_border.setChecked(True)
        print("generating layout", flush=True)
        window.viewer.designer_panel.generate_layout()
        print("layout generated", flush=True)
        app.processEvents()
        assert list(
            QgsProject.instance().layoutManager().layouts()
        )
        current_layout = window.viewer.current_layout()
        assert isinstance(current_layout, QgsPrintLayout)
        QgsLayoutExporter(current_layout)
        from qgis.core import (
            QgsLayoutItemMap,
            QgsLayoutItemMapGrid,
        )

        map_item = next(
            item
            for item in current_layout.items()
            if isinstance(item, QgsLayoutItemMap)
        )
        grid_stack = map_item.grids()
        grid = grid_stack.grid(0) if grid_stack.size() else None
        print(
            "grid",
            grid_stack.size(),
            grid.enabled() if grid else None,
            grid.intervalX() if grid else None,
            grid.intervalY() if grid else None,
            flush=True,
        )
        assert grid_stack.size() == 1
        assert grid is not None
        assert grid.enabled()
        assert grid.annotationEnabled()
        assert grid.frameStyle() == QgsLayoutItemMapGrid.ExteriorTicks
        assert grid.map() is map_item

        map_start_y = float(map_item.positionWithUnits().y())
        window.viewer.designer_panel.map_fields[1].setValue(
            map_start_y + 5.0
        )
        app.processEvents()
        assert abs(
            float(map_item.positionWithUnits().y())
            - (map_start_y + 5.0)
        ) < 0.2
        assert grid.map() is map_item
        moved_output = temporary / "ui" / "workbench_map_moved.png"
        moved_output.parent.mkdir(parents=True, exist_ok=True)
        app.processEvents()
        window.grab().save(str(moved_output))
        print(moved_output, flush=True)
        window.viewer.designer_panel.map_fields[1].setValue(map_start_y)
        app.processEvents()
        assert window.viewer.layout_stack.currentWidget() is (
            window.viewer.layout_view
        )
        title_item = next(
            item
            for item in current_layout.items()
            if hasattr(item, "customProperty")
            and item.customProperty("landslide_role") == "title"
        )
        # Persisted designer settings may put the wide title flush with the
        # right page edge; give the drag test room to move right.
        window.viewer.designer_panel.title_fields[0].setValue(10.0)
        app.processEvents()
        assert abs(
            float(title_item.positionWithUnits().x()) - 10.0
        ) < 0.2
        start_position = title_item.positionWithUnits()
        start_x = float(start_position.x())
        start_y = float(start_position.y())
        view = window.viewer.layout_view
        print(
            "layout view",
            type(view).__name__,
            view.tool(),
            flush=True,
        )
        assert isinstance(view.tool(), LayoutDragTool)
        viewport = view.viewport()
        press_position = view.mapFromScene(
            title_item.sceneBoundingRect().center()
        )
        release_position = press_position + QPoint(18, 12)
        print("hover move", flush=True)
        QTest.mouseMove(viewport, press_position, 10)
        print("hover move done", flush=True)
        print("drag press", press_position.x(), press_position.y(), flush=True)
        QTest.mousePress(
            viewport,
            Qt.LeftButton,
            Qt.NoModifier,
            press_position,
        )
        print("drag move", flush=True)
        QApplication.sendEvent(
            viewport,
            QMouseEvent(
                QEvent.MouseMove,
                QPointF(release_position),
                Qt.NoButton,
                Qt.LeftButton,
                Qt.NoModifier,
            ),
        )
        print("drag release", flush=True)
        QTest.mouseRelease(
            viewport,
            Qt.LeftButton,
            Qt.NoModifier,
            release_position,
        )
        print("release event done", flush=True)
        assert _wait_until(
            app,
            lambda: (
                not view.tool()._drag_finish_pending
                and view.tool()._drag_item is None
            ),
        )
        print("release processed", flush=True)
        dragged_x = title_item.positionWithUnits().x()
        print("post-release position", dragged_x, flush=True)
        undo_stack = current_layout.undoStack().stack()
        assert undo_stack is not None
        assert undo_stack.canUndo()
        assert dragged_x > start_x
        assert window.viewer.designer_panel.title_fields[0].value() == (
            dragged_x
        )
        print("post-release fields synced", flush=True)

        window.activateWindow()
        view.setFocus()
        assert _wait_until(
            app,
            lambda: (
                QApplication.activeWindow() is window
                and view.hasFocus()
            ),
        )
        print("activating undo", flush=True)
        QTest.keyClick(
            viewport,
            Qt.Key_Z,
            Qt.ControlModifier,
        )
        print("undo key sent", flush=True)
        assert _wait_until(
            app,
            lambda: (
                abs(title_item.positionWithUnits().x() - start_x) < 0.2
                and abs(title_item.positionWithUnits().y() - start_y) < 0.2
            ),
        )
        print("undo processed", flush=True)
        assert undo_stack.canRedo()
        assert abs(title_item.positionWithUnits().x() - start_x) < 0.2
        assert abs(title_item.positionWithUnits().y() - start_y) < 0.2
        print("undo asserted", flush=True)

        QTest.keyClick(
            viewport,
            Qt.Key_Y,
            Qt.ControlModifier,
        )
        print("redo key sent", flush=True)
        assert _wait_until(
            app,
            lambda: (
                abs(title_item.positionWithUnits().x() - dragged_x) < 0.2
            ),
        )
        print("redo processed", flush=True)
        assert abs(title_item.positionWithUnits().x() - dragged_x) < 0.2
        print("redo asserted", flush=True)

        for _ in range(12):
            window.viewer.tabs.setCurrentIndex(0)
            app.processEvents()
            window.viewer.tabs.setCurrentIndex(1)
            app.processEvents()
            assert isinstance(view.tool(), LayoutDragTool)
            QTest.mouseMove(viewport, press_position, 1)
            app.processEvents()

    window.viewer.zoom_layout_preview(1)
    app.processEvents()
    assert window.viewer.layout_zoom_label.text().endswith("%")
    shortcut_sequences = {
        shortcut.key().toString()
        for shortcut in window.viewer._layout_shortcuts
    }
    assert shortcut_sequences == {
        "Ctrl+Z",
        "Ctrl+Y",
        "Ctrl+Shift+Z",
    }

    output = temporary / "ui" / "workbench_preview.png"
    output.parent.mkdir(parents=True, exist_ok=True)
    window.grab().save(str(output))
    print("collapsing", flush=True)
    window.collapse_viewer()
    app.processEvents()
    assert window.viewer.isHidden()
    print("collapsed", flush=True)
    print("reopening", flush=True)
    window.open_viewer()
    app.processEvents()
    assert not window.viewer.isHidden()
    print("reopened", flush=True)

    before_new_layer = window.viewer.canvas.extent()
    extra_path = temporary / "extra_slope.tif"
    _create_raster(extra_path, origin_x=111.0)
    extra_layer = QgsRasterLayer(
        str(extra_path),
        "extra_slope",
        "gdal",
    )
    assert extra_layer.isValid()
    extra_layer_id = extra_layer.id()
    QgsProject.instance().addMapLayer(extra_layer)
    window.viewer.tabs.setCurrentIndex(1)
    app.processEvents()
    window.assistant.map_refresh_requested.emit(True)
    QTest.qWait(180)
    app.processEvents()
    assert window.viewer.tabs.currentIndex() == 0
    assert any(
        layer.id() == extra_layer_id
        for layer in window.viewer._loaded_layers
    )
    added_extent = window.viewer.canvas.extent()
    assert added_extent.width() > before_new_layer.width() * 1.5

    panned = type(added_extent)(
        added_extent.center().x() - added_extent.width() * 0.04,
        added_extent.center().y() - added_extent.height() * 0.04,
        added_extent.center().x() + added_extent.width() * 0.04,
        added_extent.center().y() + added_extent.height() * 0.04,
    )
    window.viewer.canvas.setExtent(panned)
    window.viewer.canvas.refresh()
    window.viewer.refresh_current_area(project_root)
    app.processEvents()
    preserved = window.viewer.canvas.extent()
    assert abs(preserved.width() - panned.width()) < (
        panned.width() * 0.01
    )
    assert abs(preserved.xMinimum() - panned.xMinimum()) < (
        panned.width() * 0.01
    )

    QgsProject.instance().removeMapLayer(extra_layer_id)
    window.assistant.map_refresh_requested.emit(True)
    QTest.qWait(180)
    app.processEvents()
    removed_extent = window.viewer.canvas.extent()
    assert removed_extent.width() < added_extent.width() * 0.5
    assert window.viewer.tabs.currentIndex() == 0

    print(output)
    sys.stdout.flush()
    window.shutdown()
    shutil.rmtree(temporary, ignore_errors=True)
    os._exit(0)


if __name__ == "__main__":
    main()
