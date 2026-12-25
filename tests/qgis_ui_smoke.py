"""Optional QGIS/PyQt smoke checks for result image preview behavior.

Run with the QGIS Python launcher, for example:

    python-qgis-ltr.bat tests/qgis_ui_smoke.py
"""

from __future__ import annotations

import os
import sys
import tempfile
from pathlib import Path

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
REPOSITORY_ROOT = Path(__file__).resolve().parents[1]
if str(REPOSITORY_ROOT / "src") not in sys.path:
    sys.path.insert(0, str(REPOSITORY_ROOT / "src"))

from qgis.core import QgsApplication  # noqa: E402
from qgis.PyQt.QtCore import QPoint, Qt, QTimer  # noqa: E402
from qgis.PyQt.QtGui import QColor, QImage  # noqa: E402
from qgis.PyQt.QtTest import QTest  # noqa: E402
from qgis.PyQt.QtWidgets import QWidget  # noqa: E402


def main() -> None:
    application = QgsApplication([], False)
    application.initQgis()
    try:
        from qgis_plugin.landslide_ai_qgis.dock_widget import (
            ImagePreviewDialog,
            PreprocessingDialog,
            ResultTextBrowser,
            ResultTextDocument,
            RESULT_IMAGE_SCHEME,
            RESULT_LINK_SCHEME,
        )
        from qgis_plugin.landslide_ai_qgis.preprocessing_dialog import (
            PreprocessingAdvancedDialog,
        )

        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            first_path = root / "first.png"
            second_path = root / "second.png"
            for path, color in (
                (first_path, QColor("#2563eb")),
                (second_path, QColor("#dc2626")),
            ):
                image = QImage(320, 180, QImage.Format_RGB32)
                image.fill(color)
                assert image.save(str(path))

            dialog = ImagePreviewDialog(
                [first_path, second_path],
                start_index=0,
                maximized=True,
            )
            dialog.show()
            application.processEvents()
            assert dialog.pixmap.isNull() is False
            assert dialog.windowState() & Qt.WindowMaximized
            assert dialog.next_button.isEnabled()
            dialog.next_button.click()
            assert dialog.index == 1
            assert dialog._current() == second_path
            dialog._actual_size()
            assert dialog.fit_to_window is False
            assert dialog.zoom == 1.0
            dialog.image_label.doubleClicked.emit()
            assert dialog.fit_to_window is True
            dialog.close()

            parent = QWidget()
            parent.resize(420, 300)
            parent.show()
            application.processEvents()
            first_frame_dialog = ImagePreviewDialog(
                [first_path, second_path],
                start_index=0,
                maximized=False,
                parent=parent,
            )
            rendered_sizes = []

            def check_first_frame():
                pixmap = first_frame_dialog.image_label.pixmap()
                rendered_sizes.append(
                    (pixmap.width(), pixmap.height())
                )
                first_frame_dialog.close()

            QTimer.singleShot(200, check_first_frame)
            first_frame_dialog.exec_()
            parent.close()
            assert rendered_sizes, "预览对话框未进入事件循环"
            assert (
                rendered_sizes[0][0] > 100
                and rendered_sizes[0][1] > 100
            ), rendered_sizes

            document = ResultTextDocument()
            browser = ResultTextBrowser()
            browser.setDocument(document)
            image = QImage(320, 180, QImage.Format_RGB32)
            image.fill(QColor("#0f766e"))
            resource_url = f"{RESULT_IMAGE_SCHEME}/1/0"
            image_url = f"{RESULT_IMAGE_SCHEME}://preview/0"
            document.register_image(resource_url, image)
            browser.setHtml(
                f'<a href="{image_url}">'
                f'<img src="{resource_url}" width="160" height="90">'
                "</a>"
            )
            browser.resize(360, 220)
            browser.show()
            application.processEvents()

            image_point = None
            for y in range(0, min(browser.viewport().height(), 160), 8):
                for x in range(0, min(browser.viewport().width(), 260), 8):
                    if browser.anchorAt(QPoint(x, y)) == image_url:
                        image_point = QPoint(x, y)
                        break
                if image_point is not None:
                    break
            assert image_point is not None, "找不到可点击的成果图片锚点"

            clicked = []
            double_clicked = []
            browser.imageClicked.connect(clicked.append)
            browser.imageDoubleClicked.connect(double_clicked.append)
            QTest.mouseClick(
                browser.viewport(),
                Qt.LeftButton,
                Qt.NoModifier,
                image_point,
            )
            QTest.qWait(
                max(
                    400,
                    int(browser._image_click_timer.interval()) + 80,
                )
            )
            assert clicked == [image_url], clicked

            clicked.clear()
            double_clicked.clear()
            QTest.mouseDClick(
                browser.viewport(),
                Qt.LeftButton,
                Qt.NoModifier,
                image_point,
            )
            application.processEvents()
            QTest.qWait(
                max(
                    400,
                    int(browser._image_click_timer.interval()) + 80,
                )
            )
            assert double_clicked == [image_url], double_clicked
            assert clicked == [], clicked

            file_href = f"{RESULT_LINK_SCHEME}://artifact/0"
            browser.setHtml(
                f'<a href="{file_href}">滑坡易发性概率.tif</a>'
            )
            application.processEvents()
            file_point = None
            for y in range(0, 120, 6):
                for x in range(0, 260, 6):
                    if browser.anchorAt(QPoint(x, y)) == file_href:
                        file_point = QPoint(x, y)
                        break
                if file_point is not None:
                    break
            assert file_point is not None, "找不到普通成果文件链接"
            file_links = []
            browser.anchorClicked.connect(file_links.append)
            QTest.mouseClick(
                browser.viewport(),
                Qt.LeftButton,
                Qt.NoModifier,
                file_point,
            )
            application.processEvents()
            assert len(file_links) == 1, file_links
            assert file_links[0].scheme() == RESULT_LINK_SCHEME
            assert file_links[0].host() == "artifact"
            browser.close()

            project_root = root / "project"
            project_root.mkdir()
            (project_root / "project.json").write_text(
                "{}",
                encoding="utf-8",
            )
            source = root / "source"
            source.mkdir()
            for name in (
                "landslide_locations.tif",
                "elevation.tif",
                "slope.tif",
                "soil_moisture.tif",
                "landslide_point.shp",
                "landslide_point.shx",
                "landslide_point.dbf",
                "landslide_point.prj",
            ):
                (source / name).write_bytes(b"")
            prepare_calls = []

            def fake_prepare(folder, mapping_path, *, overwrite=False):
                target = Path(mapping_path).resolve()
                existed = target.is_file()
                target.parent.mkdir(parents=True, exist_ok=True)
                target.write_bytes(b"placeholder")
                prepare_calls.append((Path(folder).resolve(), target, overwrite))
                source_root = Path(folder).resolve()
                recognized = {
                    "landslide_label": source_root / "landslide_locations.tif",
                    "elevation": source_root / "elevation.tif",
                    "slope": source_root / "slope.tif",
                }
                files = [
                    {
                        "path": str(path),
                        "name": path.name,
                        "extension": ".tif",
                        "status": "recognized",
                        "role": role,
                        "role_label": {
                            "landslide_label": "滑坡标签",
                            "elevation": "高程",
                            "slope": "坡度",
                        }[role],
                    }
                    for role, path in recognized.items()
                ]
                custom_path = source_root / "soil_moisture.tif"
                custom_factor = {
                    "path": str(custom_path),
                    "label": "土壤湿度",
                    "type": "continuous",
                }
                files.append(
                    {
                        "path": str(custom_path),
                        "name": custom_path.name,
                        "extension": ".tif",
                        "status": "excel_custom",
                        "role": None,
                        "role_label": None,
                        "custom_label": "土壤湿度",
                        "custom_type": "continuous",
                    }
                )
                return {
                    "source_dir": str(source_root),
                    "mapping_path": str(target),
                    "mapping_generated": not existed,
                    "files": files,
                    "recognized_files": {
                        role: str(path)
                        for role, path in recognized.items()
                    },
                    "recognized_roles": list(recognized),
                    "duplicates": [],
                    "pending_files": [],
                    "custom_factors": [custom_factor],
                    "ignored_files": [],
                    "missing_core_roles": [],
                    "missing_core_role_labels": [],
                    "default_grid_reference": "elevation",
                    "excel_mapping": {
                        "file": target.name,
                        "path": str(target),
                        "sheet": "因子映射",
                        "rows": [],
                        "issues": [],
                        "pending_rows": [],
                        "skipped_rows": [],
                        "custom_factors": [custom_factor],
                        "ignored_files": [],
                    },
                }

            dialog = PreprocessingDialog(
                project_root,
                prepare_function=fake_prepare,
                initial_source_dir=source,
                request_new_project_for_external=False,
            )
            for _ in range(300):
                if not dialog._mapping_busy:
                    break
                QTest.qWait(10)
            assert not dialog._mapping_busy
            expected_mapping = (
                project_root / "input" / "因子映射.xlsx"
            ).resolve()
            assert dialog.windowTitle() == "准备工程数据集"
            assert dialog.width() <= 700
            assert dialog.height() <= 500
            assert not hasattr(dialog, "table")
            assert dialog.mapping_path == expected_mapping
            assert expected_mapping.is_file()
            assert Path(dialog.scan_result["source_dir"]) == source.resolve()
            assert "映射已就绪" in dialog.scan_summary_label.text()
            assert (
                Path(dialog.options["landslide_point_path"])
                == (source / "landslide_point.shp").resolve()
            )
            advanced = PreprocessingAdvancedDialog(
                project_root,
                options=dialog.options,
                scan_result=dialog.scan_result,
            )
            advanced.grid_reference_combo.setCurrentIndex(
                advanced.grid_reference_combo.findData("elevation")
            )
            advanced._accept_options()
            assert advanced.options["grid_reference"] == "elevation"
            dialog.options = dict(advanced.options)
            dialog._show_scan_summary(dialog.scan_result)
            dialog._accept_payload()
            for _ in range(300):
                if not dialog._mapping_busy:
                    break
                QTest.qWait(10)
            assert not dialog._mapping_busy
            assert dialog.payload is not None
            assert Path(dialog.payload["mapping_path"]) == expected_mapping
            assert dialog.payload["grid_reference"] == "elevation"
            assert dialog.payload["custom_factors"] == [
                {
                    "path": str((source / "soil_moisture.tif").resolve()),
                    "label": "土壤湿度",
                    "type": "continuous",
                }
            ]
            assert prepare_calls
            assert all(
                mapping_path == expected_mapping
                for _folder, mapping_path, _overwrite in prepare_calls
            )
            advanced.close()
            dialog.close()

            from qgis.core import (
                QgsLayoutItemLabel,
                QgsLayoutPoint,
                QgsLayoutSize,
                QgsPrintLayout,
                QgsProject,
                QgsUnitTypes,
            )
            from qgis_plugin.landslide_ai_qgis.report_layout import (
                REPORT_LAYOUT_FILENAME,
                export_project_layout_for_report,
                select_report_layout,
            )

            layout_manager = QgsProject.instance().layoutManager()
            old_layout = QgsPrintLayout(QgsProject.instance())
            old_layout.initializeDefaults()
            old_layout.setName("滑坡易发性出图_20261220_090000")
            layout_manager.addLayout(old_layout)
            report_layout = QgsPrintLayout(QgsProject.instance())
            report_layout.initializeDefaults()
            report_layout.setName("滑坡易发性出图_20261224_120000")
            report_layout.pageCollection().page(0).setPageSize(
                QgsLayoutSize(
                    210,
                    297,
                    QgsUnitTypes.LayoutMillimeters,
                )
            )
            label = QgsLayoutItemLabel(report_layout)
            label.setText("布局预览报告配图")
            label.attemptMove(
                QgsLayoutPoint(
                    20,
                    20,
                    QgsUnitTypes.LayoutMillimeters,
                )
            )
            label.attemptResize(
                QgsLayoutSize(
                    120,
                    20,
                    QgsUnitTypes.LayoutMillimeters,
                )
            )
            report_layout.addLayoutItem(label)
            layout_manager.addLayout(report_layout)
            assert select_report_layout() == report_layout
            layout_root = root / "layout_report"
            exported = export_project_layout_for_report(
                project_root,
                output_root=layout_root,
                preferred_layout=report_layout,
                refresh=True,
            )
            assert exported == (
                layout_root / "reports" / REPORT_LAYOUT_FILENAME
            ).resolve()
            assert exported.is_file()
            assert exported.read_bytes()[:8] == b"\x89PNG\r\n\x1a\n"
    finally:
        application.exitQgis()

    print("QGIS image preview smoke checks passed")


if __name__ == "__main__":
    main()
