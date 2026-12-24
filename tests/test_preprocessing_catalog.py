import json
import struct
import tempfile
import unittest
from pathlib import Path

import numpy as np
import pandas as pd
import rasterio
from rasterio.crs import CRS
from rasterio.transform import from_origin

from landslide_ai_agent.config import WorkflowConfig
from landslide_ai_agent.inference import _write_probability_raster
from landslide_ai_agent.models import create_estimator
from landslide_ai_agent.preprocessing import run_preprocessing_workflow
from landslide_ai_agent.preprocessing_catalog import scan_data_folder
from landslide_ai_agent.samples import build_samples


def _write_raster(path: Path, values: np.ndarray) -> None:
    nodata = 255 if values.dtype == np.uint8 else -9999.0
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


def _write_point_shapefile(
    path: Path,
    points: list[tuple[float, float]],
) -> None:
    records = []
    for index, (x, y) in enumerate(points, start=1):
        content = struct.pack("<idd", 1, x, y)
        records.append(
            struct.pack(">ii", index, len(content) // 2)
            + content
        )
    body = b"".join(records)
    total_bytes = 100 + len(body)
    header = struct.pack(
        ">7i",
        9994,
        0,
        0,
        0,
        0,
        0,
        total_bytes // 2,
    ) + struct.pack(
        "<ii8d",
        1000,
        1,
        0,
        0,
        25,
        25,
        0,
        0,
        0,
        0,
    )
    path.write_bytes(header + body)
    path.with_suffix(".prj").write_text(
        CRS.from_epsg(3857).to_wkt(),
        encoding="utf-8",
    )


def _core_arrays():
    row, col = np.indices((25, 25))
    labels = np.zeros((25, 25), dtype=np.uint8)
    labels[(row % 5 == 1) & (col % 5 == 1)] = 1
    elevation = (500 + row * 3 + col).astype(np.float32)
    slope = (row * 2 + col).astype(np.float32)
    return row, col, labels, elevation, slope


class PreprocessingCatalogTests(unittest.TestCase):
    def test_scan_recognizes_case_and_extension_variants(self):
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            _, _, labels, elevation, slope = _core_arrays()
            _write_raster(root / "Landslide_Label.TIF", labels)
            _write_raster(root / "Elevation.tiff", elevation)
            _write_raster(root / "slope.tif", slope)
            _write_raster(
                root / "soil_moisture.tif",
                elevation + 1,
            )
            nested = root / "nested"
            nested.mkdir()
            _write_raster(nested / "rainfall.tif", elevation)

            result = scan_data_folder(root)

            self.assertTrue(
                {"landslide_label", "elevation", "slope"}.issubset(
                    result["recognized_roles"]
                )
            )
            self.assertEqual(result["missing_core_roles"], [])
            self.assertEqual(
                result["default_grid_reference"],
                "elevation",
            )
            self.assertIn("aspect", result["missing_optional_roles"])
            self.assertNotIn("rainfall", result["recognized_roles"])
            self.assertEqual(
                [item["name"] for item in result["unrecognized_files"]],
                ["soil_moisture.tif"],
            )

    def test_scan_flags_duplicates_and_typos_without_guessing(self):
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            _, _, labels, elevation, _ = _core_arrays()
            _write_raster(root / "landslide_label.tif", labels)
            _write_raster(root / "elevation.tif", elevation)
            _write_raster(root / "elevation.tiff", elevation)
            _write_raster(root / "slop.tif", elevation)

            result = scan_data_folder(root)

            self.assertEqual(
                result["duplicates"][0]["role"],
                "elevation",
            )
            typo = next(
                item
                for item in result["files"]
                if item["name"] == "slop.tif"
            )
            self.assertEqual(typo["status"], "suspected")
            self.assertEqual(typo["suggested_role"], "slope")
            self.assertNotIn("slope", result["recognized_roles"])
            self.assertIn("slope", result["missing_core_roles"])
            self.assertTrue(result["warnings"])

    def test_missing_core_factor_blocks_preprocessing(self):
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            source = root / "source"
            source.mkdir()
            _, _, labels, elevation, _ = _core_arrays()
            _write_raster(source / "landslide_label.tif", labels)
            _write_raster(source / "elevation.tif", elevation)

            with self.assertRaisesRegex(
                ValueError,
                "缺少核心因子：坡度",
            ):
                run_preprocessing_workflow(
                    source_dir=source,
                    output_dir=root / "standard" / "formal",
                )
            self.assertFalse(
                (root / "standard" / "formal").exists()
            )

    def test_shapefile_label_is_rasterized_to_reference_grid(self):
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            source = root / "source"
            source.mkdir()
            _, _, _, elevation, slope = _core_arrays()
            _write_raster(source / "elevation.tif", elevation)
            _write_raster(source / "slope.tif", slope)
            _write_point_shapefile(
                source / "landslide_locations.shp",
                [(2.5, 22.5), (12.5, 12.5), (22.5, 2.5)],
            )

            scan = scan_data_folder(source)
            self.assertEqual(
                scan["recognized_roles"].count("landslide_label"),
                1,
            )
            output = root / "area" / "standard" / "formal"
            result = run_preprocessing_workflow(
                source_dir=source,
                output_dir=output,
            )

            self.assertEqual(result["status"], "success")
            with rasterio.open(
                output / "landslide_locations.tif"
            ) as dataset:
                labels = dataset.read(1)
                self.assertEqual(dataset.dtypes[0], "uint8")
            self.assertEqual(int((labels == 1).sum()), 3)
            manifest = json.loads(
                (output / "dataset_manifest.json").read_text(
                    encoding="utf-8"
                )
            )
            self.assertEqual(
                manifest["vector_label"]["feature_count"],
                3,
            )

    def test_custom_factors_enter_samples_training_and_prediction(self):
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            source = root / "source"
            source.mkdir()
            row, col, labels, elevation, slope = _core_arrays()
            _write_raster(source / "landslide_label.tif", labels)
            _write_raster(source / "elevation.tif", elevation)
            _write_raster(source / "slope.tif", slope)
            _write_raster(
                source / "soil_moisture.tif",
                (row + col / 10).astype(np.float32),
            )
            _write_raster(
                source / "soil_type.tif",
                ((row + col) % 3).astype(np.float32),
            )

            output = root / "area" / "standard" / "formal"
            result = run_preprocessing_workflow(
                source_dir=source,
                custom_factors=[
                    {
                        "path": source / "soil_moisture.tif",
                        "label": "土壤湿度",
                        "type": "continuous",
                    },
                    {
                        "path": source / "soil_type.tif",
                        "label": "土壤类型",
                        "type": "categorical",
                    },
                ],
                output_dir=output,
            )
            self.assertEqual(
                result["role_types"]["custom_02"],
                "categorical",
            )

            samples = build_samples(
                WorkflowConfig(
                    data_dir=output,
                    output_root=root / "analysis",
                    negative_ratio=5.0,
                )
            )
            self.assertIn("custom_01", samples["feature_columns"])
            self.assertIn("custom_02", samples["feature_columns"])
            self.assertEqual(
                samples["categorical_features"],
                ["custom_02"],
            )
            self.assertEqual(
                samples["feature_labels"]["custom_02"],
                "土壤类型",
            )

            frame = pd.DataFrame(
                {
                    "custom_01": [1.0, 2.0, 3.0, 4.0],
                    "custom_02": [0, 1, 0, 2],
                }
            )
            model = create_estimator(
                "logistic_regression",
                42,
                {},
                categorical_features=("custom_02",),
            )
            model.fit(frame, [0, 1, 0, 1])
            transformed = model.named_steps[
                "preprocess"
            ].get_feature_names_out()
            self.assertTrue(
                any(name.startswith("custom_02_") for name in transformed)
            )

            class _CustomModel:
                def predict_proba(self, values):
                    score = np.clip(
                        values["custom_01"].to_numpy(dtype=float) / 20,
                        0.05,
                        0.95,
                    )
                    return np.column_stack([1 - score, score])

            artifact = {
                "run_id": "custom-test",
                "model_id": "test",
                "model": _CustomModel(),
                "calibrator": {
                    "method": "sigmoid_prior_weighted",
                    "coefficient": 1.0,
                    "intercept": 0.0,
                    "negative_weight": 1.0,
                    "training_rows": 10,
                },
                "feature_columns": ["custom_01", "custom_02"],
                "feature_imputation_values": {
                    "custom_01": 5.0,
                    "custom_02": 0.0,
                },
            }
            (
                chunks,
                _width,
                _height,
                prediction,
            ) = _write_probability_raster(
                WorkflowConfig(
                    data_dir=output,
                    output_root=root / "prediction",
                    chunk_rows=8,
                ),
                artifact,
                root / "probability.tif",
            )
            self.assertGreater(sum(chunk.size for chunk in chunks), 0)
            self.assertEqual(
                prediction["available_feature_columns"],
                ["custom_01", "custom_02"],
            )
            self.assertEqual(
                prediction["feature_labels"]["custom_01"],
                "土壤湿度",
            )


if __name__ == "__main__":
    unittest.main()
