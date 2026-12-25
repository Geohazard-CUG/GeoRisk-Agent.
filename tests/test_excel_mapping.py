import json
import os
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

import numpy as np
import rasterio
import xlwt
from openpyxl import load_workbook
from openpyxl import Workbook
from rasterio.transform import from_origin

from landslide_ai_agent.preprocessing import run_preprocessing_workflow
from landslide_ai_agent.preprocessing_catalog import (
    default_project_mapping_path,
    ensure_factor_mapping_workbook,
    parse_factor_mapping_workbook,
    scan_data_folder,
)
from landslide_ai_agent import project as project_meta
from qgis_plugin.landslide_ai_qgis.backend import (
    prepare_factor_mapping_in_application,
)


def _write_raster(path: Path, values: np.ndarray, *, nodata=255) -> None:
    with rasterio.open(
        path,
        "w",
        driver="GTiff",
        width=values.shape[1],
        height=values.shape[0],
        count=1,
        dtype=str(values.dtype),
        crs="EPSG:3857",
        transform=from_origin(0, values.shape[0], 1, 1),
        nodata=nodata,
    ) as destination:
        destination.write(values, 1)


def _write_mapping(path: Path, rows: list[tuple]) -> None:
    workbook = xlwt.Workbook(encoding="utf-8")
    sheet = workbook.add_sheet("因子映射")
    headers = [
        "标准因子代码",
        "标准因子名称",
        "源文件名",
        "因子类型",
        "是否启用",
        "备注",
    ]
    for column, header in enumerate(headers):
        sheet.write(0, column, header)
    for row_index, row in enumerate(rows, start=1):
        for column, value in enumerate(row):
            sheet.write(row_index, column, value)
    workbook.save(str(path))


class ExcelFactorMappingTests(unittest.TestCase):
    def test_xlsx_mapping_is_supported(self):
        with tempfile.TemporaryDirectory() as temporary:
            path = Path(temporary) / "因子映射.xlsx"
            workbook = Workbook()
            sheet = workbook.active
            sheet.title = "因子映射"
            sheet.append(
                [
                    "标准因子代码",
                    "标准因子名称",
                    "源文件名",
                    "因子类型",
                    "是否启用",
                    "备注",
                ]
            )
            sheet.append(
                ["elevation", "高程", "高程模型_最终版.tif", "连续型", "是", ""]
            )
            workbook.save(path)

            parsed = parse_factor_mapping_workbook(path)
            self.assertTrue(parsed["valid"])
            self.assertEqual(parsed["sheet"], "因子映射")
            self.assertEqual(parsed["rows"][0]["role"], "elevation")
            self.assertEqual(
                parsed["rows"][0]["source_file"],
                "高程模型_最终版.tif",
            )

    def test_xls_mapping_identifies_nonstandard_source_names(self):
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            source = root / "source"
            source.mkdir()
            row, column = np.indices((20, 20))
            labels = ((row % 4 == 0) & (column % 4 == 0)).astype(
                np.uint8
            )
            elevation = (100 + row * 2 + column).astype(np.float32)
            slope = (row + column / 2).astype(np.float32)
            _write_raster(source / "历史滑坡_导出.tif", labels)
            _write_raster(source / "DEM_final.tif", elevation, nodata=-9999)
            _write_raster(source / "坡度成果v2.tif", slope, nodata=-9999)
            _write_mapping(
                source / "因子说明.xls",
                [
                    (
                        "landslide_label",
                        "滑坡标签",
                        "历史滑坡_导出.tif",
                        "0/1标签",
                        "是",
                        "",
                    ),
                    (
                        "elevation",
                        "高程",
                        "DEM_final.tif",
                        "连续型",
                        "是",
                        "",
                    ),
                    (
                        "slope",
                        "坡度",
                        "坡度成果v2.tif",
                        "连续型",
                        "是",
                        "",
                    ),
                ],
            )
            parsed = parse_factor_mapping_workbook(source / "因子说明.xls")
            self.assertTrue(parsed["valid"])
            scan = scan_data_folder(source)
            self.assertTrue(scan["has_excel_mapping"])
            self.assertEqual(
                set(scan["recognized_files"]),
                {"landslide_label", "elevation", "slope"},
            )
            self.assertEqual(
                next(
                    item["status"]
                    for item in scan["files"]
                    if item["name"] == "DEM_final.tif"
                ),
                "excel_mapped",
            )
            output = root / "project" / "data" / "standard" / "formal"
            result = run_preprocessing_workflow(
                source_dir=source,
                output_dir=output,
            )
            self.assertEqual(result["status"], "success")
            self.assertEqual(
                result["grid_reference"],
                "elevation",
            )

    def test_explicit_mapping_selection_overrides_folder_autodetect(self):
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            source = root / "source"
            source.mkdir()
            row, column = np.indices((12, 12))
            _write_raster(
                source / "历史滑坡_导出.tif",
                ((row + column) % 3 == 0).astype(np.uint8),
            )
            _write_raster(
                source / "DEM_final.tif",
                (100 + row + column).astype(np.float32),
                nodata=-9999,
            )
            _write_raster(
                source / "坡度成果v2.tif",
                (row + column / 2).astype(np.float32),
                nodata=-9999,
            )
            rows = [
                (
                    "landslide_label",
                    "滑坡标签",
                    "历史滑坡_导出.tif",
                    "0/1标签",
                    "是",
                    "",
                ),
                (
                    "elevation",
                    "高程",
                    "DEM_final.tif",
                    "连续型",
                    "是",
                    "",
                ),
                (
                    "slope",
                    "坡度",
                    "坡度成果v2.tif",
                    "连续型",
                    "是",
                    "",
                ),
            ]
            _write_mapping(source / "方案一.xls", rows)
            _write_mapping(source / "方案二.xls", rows)
            explicit = root / "手动选择" / "最终映射.xls"
            explicit.parent.mkdir()
            _write_mapping(explicit, rows)

            auto = scan_data_folder(source)
            self.assertFalse(auto["has_excel_mapping"])

            manual = scan_data_folder(source, mapping_path=explicit)
            self.assertTrue(manual["has_excel_mapping"])
            self.assertEqual(
                Path(manual["excel_mapping"]["path"]),
                explicit.resolve(),
            )
            self.assertTrue(manual["excel_mapping"]["manual_selection"])
            self.assertEqual(
                set(manual["recognized_files"]),
                {"landslide_label", "elevation", "slope"},
            )
            self.assertTrue(
                all(
                    item["status"] == "excel_mapped"
                    for item in manual["files"]
                )
            )

            missing = scan_data_folder(
                source,
                mapping_path=root / "不存在.xls",
            )
            self.assertFalse(missing["has_excel_mapping"])
            self.assertTrue(
                any("不存在" in warning for warning in missing["warnings"])
            )

    def test_conflicting_excel_mapping_is_rejected_and_not_silent(self):
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            row, column = np.indices((10, 10))
            _write_raster(
                root / "landslide_locations.tif",
                ((row + column) % 3 == 0).astype(np.uint8),
            )
            _write_raster(
                root / "elevation.tif",
                (row + column + 100).astype(np.float32),
                nodata=-9999,
            )
            _write_raster(
                root / "slope.tif",
                (row + column).astype(np.float32),
                nodata=-9999,
            )
            _write_mapping(
                root / "因子映射.xls",
                [
                    ("elevation", "高程", "slope.tif", "连续型", "是", ""),
                ],
            )
            scan = scan_data_folder(root)
            self.assertTrue(scan["has_excel_mapping"])
            self.assertTrue(scan["duplicates"])
            self.assertEqual(
                scan["duplicates"][0]["role"],
                "elevation",
            )
            with self.assertRaisesRegex(ValueError, "多个候选文件"):
                run_preprocessing_workflow(
                    source_dir=root,
                    output_dir=root / "out",
                )

    def test_disabled_mapping_excludes_normally_recognized_file(self):
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            row, column = np.indices((10, 10))
            _write_raster(
                root / "landslide_label.tif",
                ((row + column) % 3 == 0).astype(np.uint8),
            )
            _write_raster(
                root / "elevation.tif",
                (row + column + 100).astype(np.float32),
                nodata=-9999,
            )
            _write_raster(
                root / "slope.tif",
                (row + column).astype(np.float32),
                nodata=-9999,
            )
            _write_raster(
                root / "rainfall.tif",
                (row + column).astype(np.float32),
                nodata=-9999,
            )
            _write_mapping(
                root / "因子映射.xls",
                [
                    ("rainfall", "降雨", "rainfall.tif", "连续型", "否", ""),
                ],
            )
            scan = scan_data_folder(root)
            rainfall = next(
                item
                for item in scan["files"]
                if item["name"] == "rainfall.tif"
            )
            self.assertEqual(
                rainfall["status"],
                "ignored_by_mapping",
            )
            self.assertNotIn("rainfall", scan["recognized_roles"])

    def test_project_mapping_is_prefilled_reused_and_explicitly_regenerated(self):
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            project = root / "project"
            project_meta.create_project(project, "映射测试项目")
            source = project / "input"
            row, column = np.indices((16, 16))
            _write_raster(
                source / "landslide_label.tif",
                ((row + column) % 4 == 0).astype(np.uint8),
            )
            _write_raster(
                source / "elevation.tif",
                (100 + row + column).astype(np.float32),
                nodata=-9999,
            )
            _write_raster(
                source / "slope.tif",
                (row + column / 2).astype(np.float32),
                nodata=-9999,
            )
            _write_raster(
                source / "soil_moisture.tif",
                (1 + row / 10 + column / 10).astype(np.float32),
                nodata=-9999,
            )
            _write_raster(
                source / "unused_layer.tif",
                (row + column).astype(np.float32),
                nodata=-9999,
            )
            target = default_project_mapping_path(project)

            generated = ensure_factor_mapping_workbook(source, target)

            self.assertTrue(generated["mapping_generated"])
            self.assertEqual(Path(generated["mapping_path"]), target.resolve())
            self.assertTrue(target.is_file())
            self.assertEqual(
                set(generated["recognized_files"]),
                {"landslide_label", "elevation", "slope"},
            )
            self.assertEqual(
                {item["name"] for item in generated["pending_files"]},
                {"soil_moisture.tif", "unused_layer.tif"},
            )
            workbook = load_workbook(target)
            try:
                sheet = workbook["因子映射"]
                rows = {
                    str(sheet.cell(row_index, 3).value): row_index
                    for row_index in range(2, sheet.max_row + 1)
                }
                self.assertIn("soil_moisture.tif", rows)
                self.assertIn("unused_layer.tif", rows)
                self.assertEqual(
                    str(
                        sheet.cell(
                            rows["soil_moisture.tif"], 1
                        ).fill.fgColor.rgb
                    )[-6:],
                    "FFF2CC",
                )
                sheet.cell(rows["soil_moisture.tif"], 1, "custom")
                sheet.cell(rows["soil_moisture.tif"], 2, "土壤湿度")
                sheet.cell(rows["soil_moisture.tif"], 4, "连续型")
                sheet.cell(rows["unused_layer.tif"], 1, "ignore")
                sheet.cell(rows["unused_layer.tif"], 5, "否")
                workbook.save(target)
            finally:
                workbook.close()

            reused = ensure_factor_mapping_workbook(source, target)

            self.assertFalse(reused["mapping_generated"])
            self.assertEqual(reused["pending_files"], [])
            self.assertEqual(reused["excel_mapping"]["pending_rows"], [])
            self.assertEqual(reused["excel_mapping"]["issues"], [])
            self.assertEqual(
                {
                    item["name"]
                    for item in reused["ignored_files"]
                },
                {"unused_layer.tif"},
            )
            self.assertEqual(
                [
                    (
                        Path(item["path"]).name,
                        item["label"],
                        item["type"],
                    )
                    for item in reused["custom_factors"]
                ],
                [("soil_moisture.tif", "土壤湿度", "continuous")],
            )

            regenerated = ensure_factor_mapping_workbook(
                source,
                target,
                overwrite=True,
            )

            self.assertTrue(regenerated["mapping_generated"])
            self.assertEqual(regenerated["custom_factors"], [])
            self.assertEqual(regenerated["ignored_files"], [])
            self.assertEqual(
                {item["name"] for item in regenerated["pending_files"]},
                {"soil_moisture.tif", "unused_layer.tif"},
            )

    def test_mapping_custom_ignore_and_skipped_rows_drive_preprocessing(self):
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            source = root / "source"
            source.mkdir()
            row, column = np.indices((24, 24))
            _write_raster(
                source / "历史滑坡_导出.tif",
                ((row + column) % 4 == 0).astype(np.uint8),
            )
            _write_raster(
                source / "DEM_final.tif",
                (100 + row * 2 + column).astype(np.float32),
                nodata=-9999,
            )
            _write_raster(
                source / "坡度成果v2.tif",
                (row + column / 2).astype(np.float32),
                nodata=-9999,
            )
            _write_raster(
                source / "soil_moisture.tif",
                (1 + row / 10 + column / 10).astype(np.float32),
                nodata=-9999,
            )
            _write_raster(
                source / "unused_layer.tif",
                (row + column).astype(np.float32),
                nodata=-9999,
            )
            mapping_path = source / "因子说明.xls"
            _write_mapping(
                mapping_path,
                [
                    (
                        "landslide_label",
                        "滑坡标签",
                        "历史滑坡_导出.tif",
                        "0/1标签",
                        "是",
                        "",
                    ),
                    (
                        "elevation",
                        "高程",
                        "DEM_final.tif",
                        "连续型",
                        "是",
                        "",
                    ),
                    (
                        "slope",
                        "坡度",
                        "坡度成果v2.tif",
                        "连续型",
                        "是",
                        "",
                    ),
                    (
                        "custom",
                        "土壤湿度",
                        "soil_moisture.tif",
                        "连续型",
                        "是",
                        "",
                    ),
                    (
                        "ignore",
                        "",
                        "unused_layer.tif",
                        "",
                        "否",
                        "",
                    ),
                    (
                        "rainfall",
                        "降雨",
                        "已移除的降雨.tif",
                        "连续型",
                        "是",
                        "",
                    ),
                    (
                        "",
                        "",
                        "已删除的待确认文件.tif",
                        "",
                        "是",
                        "",
                    ),
                ],
            )

            scan = scan_data_folder(source, mapping_path=mapping_path)

            self.assertEqual(scan["pending_files"], [])
            self.assertEqual(scan["excel_mapping"]["issues"], [])
            self.assertEqual(
                len(scan["excel_mapping"]["skipped_rows"]),
                2,
            )
            self.assertEqual(
                {
                    item["source_file"]
                    for item in scan["excel_mapping"]["skipped_rows"]
                },
                {"已移除的降雨.tif", "已删除的待确认文件.tif"},
            )
            self.assertEqual(
                scan["custom_factors"][0]["label"],
                "土壤湿度",
            )
            self.assertEqual(
                {item["name"] for item in scan["ignored_files"]},
                {"unused_layer.tif"},
            )

            output = root / "standard" / "formal"
            result = run_preprocessing_workflow(
                source_dir=source,
                mapping_path=mapping_path,
                custom_factors=[],
                output_dir=output,
            )

            self.assertEqual(result["status"], "success")
            self.assertIn("custom_01", result["available_roles"])
            self.assertNotIn("rainfall", result["available_roles"])
            manifest = __import__("json").loads(
                (output / "dataset_manifest.json").read_text(
                    encoding="utf-8"
                )
            )
            self.assertEqual(
                manifest["role_labels"]["custom_01"],
                "土壤湿度",
            )
            self.assertEqual(
                manifest["canonical_files"]["custom_01"],
                "custom_01.tif",
            )

    def test_pending_and_invalid_mapping_block_until_workbook_is_fixed(self):
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            project = root / "project"
            source = root / "source"
            source.mkdir()
            project_meta.create_project(project, "阻塞测试项目")
            row, column = np.indices((16, 16))
            _write_raster(
                source / "landslide_label.tif",
                ((row + column) % 4 == 0).astype(np.uint8),
            )
            _write_raster(
                source / "elevation.tif",
                (100 + row + column).astype(np.float32),
                nodata=-9999,
            )
            _write_raster(
                source / "slope.tif",
                (row + column / 2).astype(np.float32),
                nodata=-9999,
            )
            _write_raster(
                source / "soil_moisture.tif",
                (1 + row / 10 + column / 10).astype(np.float32),
                nodata=-9999,
            )
            mapping_path = default_project_mapping_path(project)
            ensure_factor_mapping_workbook(source, mapping_path)

            with self.assertRaisesRegex(ValueError, "待处理"):
                run_preprocessing_workflow(
                    source_dir=source,
                    mapping_path=mapping_path,
                    output_dir=root / "blocked-1",
                )

            workbook = load_workbook(mapping_path)
            try:
                sheet = workbook["因子映射"]
                target_row = next(
                    index
                    for index in range(2, sheet.max_row + 1)
                    if sheet.cell(index, 3).value == "soil_moisture.tif"
                )
                sheet.cell(target_row, 1, "custom")
                sheet.cell(target_row, 2, "高程")
                sheet.cell(target_row, 4, "连续型")
                workbook.save(mapping_path)
            finally:
                workbook.close()

            with self.assertRaisesRegex(ValueError, "与标准因子重名"):
                run_preprocessing_workflow(
                    source_dir=source,
                    mapping_path=mapping_path,
                    output_dir=root / "blocked-2",
                )

            workbook = load_workbook(mapping_path)
            try:
                sheet = workbook["因子映射"]
                target_row = next(
                    index
                    for index in range(2, sheet.max_row + 1)
                    if sheet.cell(index, 3).value == "soil_moisture.tif"
                )
                sheet.cell(target_row, 2, "土壤湿度")
                workbook.save(mapping_path)
            finally:
                workbook.close()

            result = run_preprocessing_workflow(
                source_dir=source,
                mapping_path=mapping_path,
                output_dir=root / "ready",
            )
            self.assertEqual(result["status"], "success")
            self.assertIn("custom_01", result["available_roles"])

    def test_preprocessing_tool_uses_project_mapping_by_default(self):
        import model_tools

        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary) / "project"
            project_meta.create_project(root, "工具映射项目")
            source = root / "raw"
            source.mkdir()
            mapping_path = default_project_mapping_path(root)
            mapping_path.write_bytes(b"placeholder")
            with patch.object(
                model_tools,
                "_project_root",
                return_value=root,
            ), patch(
                "landslide_ai_agent.preprocessing.run_preprocessing_workflow",
                return_value={"status": "success"},
            ) as workflow:
                result = model_tools.call_local_tool(
                    "run_preprocessing_workflow",
                    {"source_dir": str(source)},
                )

            self.assertEqual(result["status"], "success")
            kwargs = workflow.call_args.kwargs
            self.assertEqual(
                Path(kwargs["mapping_path"]).resolve(),
                mapping_path.resolve(),
            )
            self.assertEqual(
                Path(kwargs["output_dir"]).resolve(),
                (root / "data" / "standard" / "formal").resolve(),
            )

    def test_backend_prepares_project_mapping_with_application_interpreter(self):
        repository_root = Path(__file__).resolve().parents[1]
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            source = root / "source"
            source.mkdir()
            for name in (
                "landslide_label.tif",
                "elevation.tif",
                "slope.tif",
                "soil_moisture.tif",
            ):
                (source / name).write_bytes(b"placeholder")
            mapping_path = root / "project" / "input" / "因子映射.xlsx"

            generated = prepare_factor_mapping_in_application(
                repository_root,
                sys.executable,
                source,
                mapping_path,
            )
            reloaded = prepare_factor_mapping_in_application(
                repository_root,
                sys.executable,
                source,
                mapping_path,
            )

            self.assertTrue(generated["mapping_generated"])
            self.assertEqual(
                Path(generated["mapping_path"]),
                mapping_path.resolve(),
            )
            self.assertTrue(mapping_path.is_file())
            self.assertEqual(
                [item["name"] for item in generated["pending_files"]],
                ["soil_moisture.tif"],
            )
            self.assertFalse(reloaded["mapping_generated"])

    def test_backend_mapping_subprocess_hides_console_window(self):
        repository_root = Path(__file__).resolve().parents[1]
        payload = {"ok": True}
        completed = subprocess.CompletedProcess(
            [],
            0,
            stdout=(
                "@@LANDSLIDE_PREPARE@@"
                + json.dumps(payload, ensure_ascii=False)
            ),
            stderr="",
        )
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            source = root / "source"
            source.mkdir()
            mapping_path = root / "project" / "input" / "因子映射.xlsx"
            with patch(
                "qgis_plugin.landslide_ai_qgis.backend.subprocess.run",
                return_value=completed,
            ) as run:
                result = prepare_factor_mapping_in_application(
                    repository_root,
                    sys.executable,
                    source,
                    mapping_path,
                )
        self.assertEqual(result, payload)
        expected_flags = (
            subprocess.CREATE_NO_WINDOW if os.name == "nt" else 0
        )
        self.assertEqual(
            run.call_args.kwargs["creationflags"],
            expected_flags,
        )


if __name__ == "__main__":
    unittest.main()
