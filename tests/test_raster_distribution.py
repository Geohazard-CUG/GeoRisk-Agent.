import json
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

import numpy as np
import rasterio
from rasterio.transform import from_origin

from assistant_protocol import extract_artifacts
from landslide_ai_agent.project import create_project, resolve_project_paths
from landslide_ai_agent.raster_distribution import plot_raster_distribution
from model_tools import call_local_tool


def _write_test_raster(path: Path, values: np.ndarray) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    height, width = values.shape
    with rasterio.open(
        path,
        "w",
        driver="GTiff",
        height=height,
        width=width,
        count=1,
        dtype="float32",
        crs="EPSG:32650",
        transform=from_origin(500000, 3400000, 30, 30),
        nodata=-9999,
    ) as destination:
        destination.write(values.astype("float32"), 1)


class RasterDistributionTests(unittest.TestCase):
    def test_creates_histogram_cdf_and_statistics_without_nodata(self):
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            raster = root / "elevation.tif"
            values = np.array(
                [
                    [100, 110, -9999, 120],
                    [130, 140, 150, -9999],
                    [160, 170, -9999, 180],
                ],
                dtype="float32",
            )
            _write_test_raster(raster, values)
            output_dir = root / "output"

            result = plot_raster_distribution(
                raster,
                output_dir,
                bins=30,
            )

            histogram = Path(result["histogram_chart"])
            cdf = Path(result["cdf_chart"])
            report = Path(result["distribution_report"])
            self.assertTrue(histogram.is_file())
            self.assertTrue(cdf.is_file())
            self.assertTrue(report.is_file())
            self.assertEqual(histogram.read_bytes()[:8], b"\x89PNG\r\n\x1a\n")
            self.assertEqual(cdf.read_bytes()[:8], b"\x89PNG\r\n\x1a\n")
            self.assertEqual(result["valid_cells"], 9)
            self.assertEqual(result["nodata_cells"], 3)
            self.assertEqual(result["min"], 100)
            self.assertEqual(result["max"], 180)
            self.assertEqual(result["mean"], 140)
            self.assertEqual(result["median"], 140)
            self.assertEqual(result["percentiles"]["50"], 140)
            stored = json.loads(report.read_text(encoding="utf-8"))
            self.assertEqual(stored["valid_cells"], 9)
            self.assertEqual(stored["histogram_bins"], 30)

    def test_all_nodata_raster_is_rejected(self):
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            raster = root / "nodata.tif"
            _write_test_raster(
                raster,
                np.full((4, 4), -9999, dtype="float32"),
            )
            with self.assertRaisesRegex(ValueError, "没有有效像元"):
                plot_raster_distribution(raster, root / "output")

    def test_local_tool_defaults_to_project_elevation_and_output(self):
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary) / "项目"
            create_project(root, "分布图测试")
            paths = resolve_project_paths(root)
            _write_test_raster(
                paths.data_dir / "elevation.tif",
                np.array(
                    [
                        [10, 20, -9999],
                        [30, 40, 50],
                    ],
                    dtype="float32",
                ),
            )

            with patch("model_tools._project_root", return_value=root):
                with patch(
                    "model_tools._current_area_record",
                    return_value=None,
                ):
                    result = call_local_tool(
                        "plot_raster_distribution",
                        {},
                    )

            output_root = Path(result["output_root"]).resolve()
            self.assertEqual(
                output_root.parent,
                (paths.output_dir / "distributions").resolve(),
            )
            self.assertEqual(result["valid_cells"], 5)
            artifacts = extract_artifacts(
                json.dumps(result, ensure_ascii=False)
            )
            kinds = {
                Path(item["path"]).name: item["kind"]
                for item in artifacts
            }
            self.assertEqual(
                kinds["elevation_histogram.png"],
                "chart",
            )
            self.assertEqual(kinds["elevation_cdf.png"], "chart")
            self.assertEqual(
                kinds["elevation_statistics.json"],
                "report",
            )

    def test_local_tool_rejects_raster_outside_project(self):
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary) / "项目"
            create_project(root, "分布图测试")
            outside = Path(temporary) / "outside.tif"
            _write_test_raster(
                outside,
                np.array([[1, 2]], dtype="float32"),
            )
            with patch("model_tools._project_root", return_value=root):
                with patch(
                    "model_tools._current_area_record",
                    return_value=None,
                ):
                    with self.assertRaisesRegex(ValueError, "当前研究项目内"):
                        call_local_tool(
                            "plot_raster_distribution",
                            {"raster_path": str(outside)},
                        )


if __name__ == "__main__":
    unittest.main()
