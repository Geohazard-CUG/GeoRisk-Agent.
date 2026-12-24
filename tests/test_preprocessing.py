import csv
import json
import os
import tempfile
import unittest
from pathlib import Path

import numpy as np
import rasterio
from rasterio.transform import from_origin

_PROJ_DATA = Path(rasterio.__file__).resolve().parent / "proj_data"
if (_PROJ_DATA / "proj.db").is_file():
    os.environ["PROJ_LIB"] = str(_PROJ_DATA)
    os.environ["PROJ_DATA"] = str(_PROJ_DATA)

from landslide_ai_agent.preprocessing import (
    run_preprocessing_workflow,
)
from landslide_ai_agent.config import WorkflowConfig
from landslide_ai_agent.project import create_project, resolve_project_paths
from landslide_ai_agent.samples import build_samples


def _write_raster(
    path: Path,
    values: np.ndarray,
    *,
    crs: str = "EPSG:3857",
    resolution: float = 1.0,
    nodata: float = -9999.0,
) -> None:
    profile = {
        "driver": "GTiff",
        "width": values.shape[1],
        "height": values.shape[0],
        "count": 1,
        "dtype": values.dtype,
        "crs": crs,
        "transform": from_origin(0, values.shape[0] * resolution, resolution, resolution),
        "nodata": nodata,
    }
    with rasterio.open(path, "w", **profile) as destination:
        destination.write(values, 1)


class PreprocessingWorkflowTests(unittest.TestCase):
    def test_empty_project_data_directory_can_be_prepared_atomically(self):
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            inputs = root / "inputs"
            inputs.mkdir()
            labels = np.zeros((12, 12), dtype=np.uint8)
            labels[2:5, 2:5] = 1
            slope = np.arange(144, dtype=np.float32).reshape(12, 12)
            elevation = np.full((12, 12), 500, dtype=np.float32)
            label_path = inputs / "labels.tif"
            slope_path = inputs / "slope.tif"
            elevation_path = inputs / "elevation.tif"
            _write_raster(label_path, labels, nodata=255)
            _write_raster(slope_path, slope)
            _write_raster(elevation_path, elevation)

            project_root = root / "Projects" / "空白项目"
            create_project(project_root, "空白项目")
            paths = resolve_project_paths(project_root)
            self.assertTrue(paths.data_dir.is_dir())
            self.assertEqual(list(paths.data_dir.iterdir()), [])

            result = run_preprocessing_workflow(
                role_map={
                    "landslide_label": label_path,
                    "elevation": elevation_path,
                    "slope": slope_path,
                },
                grid_reference="slope",
                output_dir=paths.data_dir,
            )
            self.assertEqual(result["status"], "success")
            self.assertTrue(
                (paths.data_dir / "dataset_manifest.json").is_file()
            )
            self.assertTrue(
                (paths.data_dir / "landslide_locations.tif").is_file()
            )
            self.assertEqual(
                [path for path in paths.data_dir.parent.iterdir()
                 if path.name.startswith(".")],
                [],
            )

    def test_explicit_role_map_creates_canonical_grid(self):
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            source = root / "arbitrary_inputs"
            source.mkdir()

            labels = np.zeros((20, 20), dtype=np.uint8)
            labels[3:6, 3:6] = 1
            slope = np.arange(400, dtype=np.float32).reshape(20, 20)
            elevation = np.full((40, 40), 500, dtype=np.float32)
            land_use = np.tile(
                np.array([0, 1, 2, 3], dtype=np.uint8),
                (20, 5),
            )
            aspect = np.full((20, 20), 45, dtype=np.float32)
            aspect[0, 0] = -1

            random_a = source / "random_a.tif"
            random_b = source / "random_b.tif"
            random_c = source / "random_c.tif"
            random_d = source / "random_d.tif"
            random_e = source / "random_e.tif"
            _write_raster(random_a, labels, nodata=255)
            _write_raster(random_b, slope)
            _write_raster(
                random_c,
                elevation,
                resolution=0.5,
                nodata=-9999,
            )
            _write_raster(random_d, land_use, nodata=255)
            _write_raster(random_e, aspect)

            output = (
                root
                / "data"
                / "research_areas"
                / "test_area"
                / "standard"
                / "formal"
            )
            result = run_preprocessing_workflow(
                role_map={
                    "landslide_label": random_a,
                    "slope": random_b,
                    "elevation": random_c,
                    "land_use": random_d,
                    "aspect": random_e,
                },
                grid_reference="elevation",
                output_dir=output,
            )

            self.assertEqual(result["status"], "success")
            self.assertEqual(Path(result["outputs"]["data_dir"]), output)
            self.assertTrue((output / "landslide_locations.tif").is_file())
            self.assertTrue((output / "slope.tif").is_file())
            self.assertTrue((output / "elevation.tif").is_file())
            self.assertTrue((output / "land_use.tif").is_file())
            self.assertTrue((output / "aspect.tif").is_file())

            with rasterio.open(output / "landslide_locations.tif") as ds:
                self.assertEqual((ds.width, ds.height), (40, 40))
                self.assertEqual(ds.crs.to_string(), "EPSG:3857")
            with rasterio.open(output / "land_use.tif") as ds:
                self.assertEqual(ds.dtypes[0], "uint8")
                self.assertEqual((ds.width, ds.height), (40, 40))
            with rasterio.open(output / "aspect.tif") as ds:
                values = ds.read(1, masked=True).compressed()
                self.assertTrue(np.all((values >= 0) | np.isclose(values, -1)))

            manifest = json.loads(
                (output / "dataset_manifest.json").read_text(
                    encoding="utf-8"
                )
            )
            self.assertEqual(
                manifest["schema_version"],
                "standardized_dataset_v2",
            )
            self.assertEqual(
                manifest["role_map"]["slope"],
                str(random_b),
            )
            self.assertEqual(manifest["dataset_id"], "test_area")
            self.assertEqual(
                manifest["categorical_encodings"]["land_use"]["strategy"],
                "preserved_integer_codes",
            )

            with (output / "processing_report.csv").open(
                encoding="utf-8-sig",
                newline="",
            ) as file:
                rows = list(csv.DictReader(file))
            self.assertEqual(len(rows), 5)

    def test_non_integer_lithology_codes_are_canonicalized(self):
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            classes = np.array(
                [-2.0077257, -0.72306967, -0.4712225, 0.35074717, 0.616289],
                dtype=np.float32,
            )
            lithology_values = np.tile(classes, (20, 4)).astype(np.float32)
            labels = np.zeros((20, 20), dtype=np.uint8)
            labels[2:5, 2:5] = 1
            slope = np.arange(400, dtype=np.float32).reshape(20, 20)
            elevation = np.arange(400, dtype=np.float32).reshape(20, 20)

            lithology = root / "lithology_float.tif"
            label_path = root / "labels.tif"
            slope_path = root / "slope.tif"
            elevation_path = root / "elevation.tif"
            _write_raster(lithology, lithology_values)
            _write_raster(label_path, labels, nodata=255)
            _write_raster(slope_path, slope)
            _write_raster(elevation_path, elevation)

            output = root / "area" / "standard" / "formal"
            result = run_preprocessing_workflow(
                role_map={
                    "landslide_label": label_path,
                    "elevation": elevation_path,
                    "slope": slope_path,
                    "lithology": lithology,
                },
                grid_reference="slope",
                output_dir=output,
            )

            self.assertEqual(result["status"], "success")
            self.assertTrue(
                any(
                    "岩性" in warning and "连续整数编码" in warning
                    for warning in result["warnings"]
                )
            )
            with rasterio.open(output / "lithology.tif") as dataset:
                self.assertEqual(dataset.dtypes[0], "uint8")
                encoded = dataset.read(1)
            expected = np.searchsorted(
                np.unique(classes.astype(np.float64)),
                lithology_values.astype(np.float64),
            ).astype(np.uint8)
            np.testing.assert_array_equal(encoded, expected)
            self.assertEqual(set(np.unique(encoded)), {0, 1, 2, 3, 4})

            manifest = json.loads(
                (output / "dataset_manifest.json").read_text(
                    encoding="utf-8"
                )
            )
            encoding = manifest["categorical_encodings"]["lithology"]
            self.assertEqual(
                encoding["strategy"],
                "remapped_to_contiguous_codes",
            )
            self.assertEqual(encoding["category_count"], 5)
            self.assertEqual(
                [item["code"] for item in encoding["mapping"]],
                [0, 1, 2, 3, 4],
            )
            self.assertEqual(
                sorted(
                    item["source_value"]
                    for item in encoding["mapping"]
                ),
                [float(value) for value in np.sort(classes)],
            )

    def test_categorical_factor_with_more_than_255_values_is_rejected(self):
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            labels = np.zeros((16, 16), dtype=np.uint8)
            labels[0, 0] = 1
            slope = np.arange(256, dtype=np.float32).reshape(16, 16)
            elevation = np.arange(256, dtype=np.float32).reshape(16, 16)
            lithology = root / "too_many_classes.tif"
            label_path = root / "labels.tif"
            slope_path = root / "slope.tif"
            elevation_path = root / "elevation.tif"
            _write_raster(
                lithology,
                np.arange(256, dtype=np.float32).reshape(16, 16),
            )
            _write_raster(label_path, labels, nodata=255)
            _write_raster(slope_path, slope)
            _write_raster(elevation_path, elevation)

            output = root / "area" / "standard" / "formal"
            with self.assertRaisesRegex(ValueError, "超过 255 类"):
                run_preprocessing_workflow(
                    role_map={
                        "landslide_label": label_path,
                        "elevation": elevation_path,
                        "slope": slope_path,
                        "lithology": lithology,
                    },
                    grid_reference="slope",
                    output_dir=output,
                )
            self.assertFalse(output.exists())

    def test_non_angular_aspect_is_preserved_as_continuous(self):
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            labels = np.zeros((20, 20), dtype=np.uint8)
            row_index, col_index = np.indices(labels.shape)
            labels[
                (row_index % 5 == 1) & (col_index % 5 == 1)
            ] = 1
            slope = np.arange(400, dtype=np.float32).reshape(20, 20)
            elevation = np.arange(400, dtype=np.float32).reshape(20, 20)
            aspect_values = np.tile(
                np.array([-0.12, -0.04, 0.03, 0.11], dtype=np.float32),
                (20, 5),
            )
            label_path = root / "labels.tif"
            slope_path = root / "slope.tif"
            elevation_path = root / "elevation.tif"
            aspect_path = root / "aspect_scores.tif"
            _write_raster(label_path, labels, nodata=255)
            _write_raster(slope_path, slope)
            _write_raster(elevation_path, elevation)
            _write_raster(aspect_path, aspect_values)

            output = root / "area" / "standard" / "formal"
            result = run_preprocessing_workflow(
                role_map={
                    "landslide_label": label_path,
                    "elevation": elevation_path,
                    "slope": slope_path,
                    "aspect": aspect_path,
                },
                grid_reference="slope",
                output_dir=output,
            )

            self.assertEqual(result["status"], "success")
            self.assertTrue(
                any(
                    "坡向栅格不是 0–360°" in warning
                    for warning in result["warnings"]
                )
            )
            with rasterio.open(output / "aspect.tif") as dataset:
                self.assertEqual(
                    dataset.tags().get("aspect_representation"),
                    "continuous",
                )
                np.testing.assert_allclose(
                    dataset.read(1),
                    aspect_values,
                )

            manifest = json.loads(
                (output / "dataset_manifest.json").read_text(
                    encoding="utf-8"
                )
            )
            self.assertEqual(
                manifest["aspect_representation"],
                "continuous",
            )

            sample_metadata = build_samples(
                WorkflowConfig(
                    data_dir=output,
                    output_root=root / "analysis",
                    negative_ratio=5.0,
                )
            )
            self.assertEqual(
                sample_metadata["aspect_representation"],
                "continuous",
            )
            self.assertIn("aspect_value", sample_metadata["feature_columns"])
            self.assertNotIn(
                "aspect_sin",
                sample_metadata["feature_columns"],
            )

    def test_label_values_must_be_binary(self):
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            labels = root / "labels.tif"
            slope = root / "slope.tif"
            elevation = root / "elevation.tif"
            values = np.zeros((10, 10), dtype=np.uint8)
            values[2:4, 2:4] = 2
            _write_raster(labels, values, nodata=255)
            _write_raster(
                slope,
                np.arange(100, dtype=np.float32).reshape(10, 10),
            )
            _write_raster(
                elevation,
                np.arange(100, dtype=np.float32).reshape(10, 10),
            )

            output = root / "standard" / "formal"
            with self.assertRaises(ValueError):
                run_preprocessing_workflow(
                    role_map={
                        "landslide_label": labels,
                        "elevation": elevation,
                        "slope": slope,
                    },
                    grid_reference="slope",
                    output_dir=output,
                )
            self.assertFalse(output.exists())

    def test_custom_run_output_does_not_replace_default_data(self):
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            labels = root / "labels.tif"
            slope = root / "slope.tif"
            elevation = root / "elevation.tif"
            values = np.zeros((10, 10), dtype=np.uint8)
            values[2:4, 2:4] = 1
            _write_raster(labels, values, nodata=255)
            _write_raster(
                slope,
                np.arange(100, dtype=np.float32).reshape(10, 10),
            )
            _write_raster(
                elevation,
                np.arange(100, dtype=np.float32).reshape(10, 10),
            )
            output = root / "new_area" / "standard" / "formal"
            run_preprocessing_workflow(
                role_map={
                    "landslide_label": labels,
                    "elevation": elevation,
                    "slope": slope,
                },
                grid_reference="slope",
                output_dir=output,
            )
            self.assertTrue((output / "slope.tif").is_file())
            self.assertFalse((root / "default" / "slope.tif").exists())

    def test_preprocessed_output_is_readable_by_existing_samples(self):
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            row_index, col_index = np.indices((25, 25))
            labels = np.zeros((25, 25), dtype=np.uint8)
            labels[
                (row_index % 5 == 1) & (col_index % 5 == 1)
            ] = 1
            slope = np.arange(
                625,
                dtype=np.float32,
            ).reshape(25, 25)
            elevation = np.arange(
                625,
                dtype=np.float32,
            ).reshape(25, 25)
            _write_raster(root / "source_labels.tif", labels, nodata=255)
            _write_raster(root / "source_slope.tif", slope)
            _write_raster(
                root / "source_elevation.tif",
                elevation,
            )
            output = root / "area" / "standard" / "formal"
            run_preprocessing_workflow(
                role_map={
                    "landslide_label": root / "source_labels.tif",
                    "elevation": root / "source_elevation.tif",
                    "slope": root / "source_slope.tif",
                },
                grid_reference="slope",
                output_dir=output,
            )
            metadata = build_samples(
                WorkflowConfig(
                    data_dir=output,
                    output_root=root / "analysis",
                    negative_ratio=5.0,
                )
            )
            self.assertEqual(
                metadata["feature_columns"],
                ["elevation", "slope"],
            )
            self.assertGreater(metadata["positive_pixels"], 0)


if __name__ == "__main__":
    unittest.main()
