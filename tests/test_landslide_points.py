import json
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

import numpy as np
import rasterio
from rasterio.crs import CRS
from rasterio.transform import from_origin

from landslide_ai_agent import project as project_meta
from landslide_ai_agent.landslide_points import (
    _point_coordinates,
    analyze_landslide_point_statistics,
    create_demo_landslide_points_from_label,
    import_landslide_points,
    write_point_shapefile,
)
from landslide_ai_agent.preprocessing import run_preprocessing_workflow


def _write_raster(
    path: Path,
    values: np.ndarray,
    *,
    nodata=0,
    transform=None,
) -> None:
    with rasterio.open(
        path,
        "w",
        driver="GTiff",
        width=values.shape[1],
        height=values.shape[0],
        count=1,
        dtype=str(values.dtype),
        crs="EPSG:3857",
        transform=transform or from_origin(0, values.shape[0], 1, 1),
        nodata=nodata,
    ) as destination:
        destination.write(values, 1)


class LandslidePointTests(unittest.TestCase):
    @staticmethod
    def _write_factor_set(root: Path) -> None:
        row, column = np.indices((20, 20))
        _write_raster(
            root / "landslide_locations.tif",
            ((row % 4 == 0) & (column % 4 == 0)).astype(np.uint8),
            nodata=255,
        )
        _write_raster(
            root / "elevation.tif",
            (100 + row + column).astype(np.float32),
            nodata=-9999,
        )
        _write_raster(
            root / "slope.tif",
            (row / 2 + column).astype(np.float32),
            nodata=-9999,
        )

    @staticmethod
    def _write_points(path: Path, x_offset: float = 0.0) -> Path:
        return write_point_shapefile(
            [(x_offset + 1.5, 18.5), (x_offset + 5.5, 14.5)],
            path,
            CRS.from_epsg(3857),
            [
                {
                    "POINT_ID": 1,
                    "SOURCE": "TEST",
                    "SYNTHETIC": "NO",
                    "NOTE": "",
                },
                {
                    "POINT_ID": 2,
                    "SOURCE": "TEST",
                    "SYNTHETIC": "NO",
                    "NOTE": "",
                },
            ],
        )

    def test_preprocessing_copies_selected_points_into_project_input(self):
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            source = root / "source"
            source.mkdir()
            self._write_factor_set(source)
            points = self._write_points(root / "external" / "landslide_point.shp")
            project_root = root / "project"
            output = project_root / "data" / "standard" / "formal"

            result = run_preprocessing_workflow(
                source_dir=source,
                output_dir=output,
                landslide_point_path=points,
            )

            self.assertEqual(result["status"], "success")
            copied = project_root / "input" / "landslide_point.shp"
            self.assertEqual(
                result["outputs"]["landslide_points"],
                str(copied),
            )
            for suffix in (".shp", ".shx", ".dbf", ".prj"):
                self.assertEqual(
                    points.with_suffix(suffix).read_bytes(),
                    copied.with_suffix(suffix).read_bytes(),
                )

    def test_point_conflict_is_checked_before_standard_data_is_written(self):
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            source = root / "source"
            source.mkdir()
            self._write_factor_set(source)
            project_root = root / "project"
            existing = self._write_points(
                project_root / "input" / "landslide_point.shp",
                x_offset=20,
            )
            existing_bytes = existing.read_bytes()
            supplied = self._write_points(
                root / "external" / "landslide_point.shp"
            )
            output = project_root / "data" / "standard" / "formal"

            with self.assertRaisesRegex(FileExistsError, "已有不同"):
                run_preprocessing_workflow(
                    source_dir=source,
                    output_dir=output,
                    landslide_point_path=supplied,
                )

            self.assertFalse(output.exists())
            self.assertEqual(existing.read_bytes(), existing_bytes)

    def test_missing_points_tool_returns_explicit_message(self):
        import model_tools

        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary) / "项目"
            project_meta.create_project(root)
            with patch.object(model_tools, "_project_root", return_value=root):
                result = model_tools.call_local_tool(
                    "analyze_landslide_point_statistics"
                )
            self.assertEqual(result["status"], "failed")
            self.assertEqual(result["reason"], "missing_points")
            self.assertIn("尚未输入灾害点数据", result["message"])
            self.assertEqual(result["results"], [])

    def test_importing_new_points_removes_stale_backed_up_sidecars(self):
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary) / "project"
            old = self._write_points(
                root / "input" / "landslide_point.shp"
            )
            old.with_suffix(".qpj").write_text(
                "旧坐标系附属文件",
                encoding="utf-8",
            )
            supplied = self._write_points(
                root / "external" / "landslide_point.shp",
                x_offset=20,
            )

            imported, note = import_landslide_points(root, supplied)

            self.assertEqual(
                imported,
                (root / "input" / "landslide_point.shp").resolve(),
            )
            self.assertFalse(imported.with_suffix(".qpj").exists())
            backups = list(
                (root / "input" / "backups").glob(
                    "landslide_point_*/landslide_point.qpj"
                )
            )
            self.assertEqual(len(backups), 1)
            self.assertIn("已备份", note)
            self.assertEqual(
                imported.read_bytes(),
                supplied.read_bytes(),
            )

    def test_statistics_count_five_classes_and_create_preview_outputs(self):
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            classes = np.zeros((10, 10), dtype=np.uint8)
            classes[0:2, :] = 1
            classes[2:4, :] = 2
            classes[4:6, :] = 3
            classes[6:8, :] = 4
            classes[8:10, :] = 5
            classes[0, 9] = 0
            class_path = root / "susceptibility_class.tif"
            _write_raster(class_path, classes)
            points = [
                (0.5, 9.5),
                (0.5, 7.5),
                (0.5, 5.5),
                (0.5, 3.5),
                (0.5, 1.5),
                (10.5, 1.0),
                (9.5, 9.5),
            ]
            point_path = write_point_shapefile(
                points,
                root / "input" / "landslide_point.shp",
                CRS.from_epsg(3857),
                [
                    {
                        "POINT_ID": index,
                        "SOURCE": "USER",
                        "SYNTHETIC": "NO",
                        "NOTE": "",
                    }
                    for index in range(1, len(points) + 1)
                ],
            )
            output_root = root / "output" / "points"
            result = analyze_landslide_point_statistics(
                point_path,
                class_path,
                output_root,
            )
            self.assertEqual(result["input_points"], 7)
            self.assertEqual(result["valid_points"], 5)
            self.assertEqual(
                result["invalid_or_nodata_points"],
                2,
            )
            self.assertEqual(
                [item["点数"] for item in result["classes"]],
                [1, 1, 1, 1, 1],
            )
            for path in result["outputs"].values():
                self.assertTrue(Path(path).is_file())
            payload = json.loads(
                Path(
                    result["outputs"][
                        "landslide_point_statistics_json"
                    ]
                ).read_text(encoding="utf-8")
            )
            self.assertEqual(payload["valid_points"], 5)

    def test_demo_points_are_derived_only_from_label_one_pixels(self):
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            labels = np.zeros((12, 12), dtype=np.uint8)
            labels[1:4, 2:5] = 1
            labels[7:10, 8:11] = 1
            label_path = root / "landslide_locations.tif"
            _write_raster(
                label_path,
                labels,
                nodata=255,
                transform=from_origin(
                    1000,
                    2000,
                    10,
                    10,
                ),
            )
            output = root / "demo" / "landslide_point.shp"
            result = create_demo_landslide_points_from_label(
                label_path,
                output,
                count=8,
            )
            self.assertEqual(result, output.resolve())
            points, crs = _point_coordinates(output)
            self.assertEqual(len(points), 8)
            self.assertEqual(crs.to_epsg(), 3857)
            with rasterio.open(label_path) as dataset:
                for x, y in points:
                    row, column = dataset.index(x, y)
                    self.assertEqual(int(labels[row, column]), 1)
            metadata = json.loads(
                output.with_name(
                    "landslide_point_metadata.json"
                ).read_text(encoding="utf-8")
            )
            self.assertTrue(metadata["synthetic"])
            self.assertIn("不是历史灾害记录", metadata["disclaimer"])


if __name__ == "__main__":
    unittest.main()
