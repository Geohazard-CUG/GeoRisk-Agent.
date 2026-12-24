import os
import tempfile
import unittest
from pathlib import Path

import numpy as np
import pandas as pd
import rasterio
from rasterio.transform import from_origin

_PROJ_DATA = Path(rasterio.__file__).resolve().parent / "proj_data"
if (_PROJ_DATA / "proj.db").is_file():
    os.environ["PROJ_LIB"] = str(_PROJ_DATA)
    os.environ["PROJ_DATA"] = str(_PROJ_DATA)

from landslide_ai_agent.config import WorkflowConfig
from landslide_ai_agent.inference import _write_probability_raster
from landslide_ai_agent.samples import build_samples


def _write_raster(
    path: Path,
    values: np.ndarray,
    nodata: float = -9999.0,
    tags: dict[str, str] | None = None,
) -> None:
    profile = {
        "driver": "GTiff",
        "width": values.shape[1],
        "height": values.shape[0],
        "count": 1,
        "dtype": "float32",
        "crs": "EPSG:3857",
        "transform": from_origin(0, 20, 1, 1),
        "nodata": nodata,
    }
    with rasterio.open(path, "w", **profile) as destination:
        destination.write(values.astype(np.float32), 1)
        if tags:
            destination.update_tags(**tags)


class _SlopeModel:
    def predict_proba(self, frame: pd.DataFrame) -> np.ndarray:
        positive = np.clip(
            0.05 + frame["slope"].to_numpy(dtype=float) / 100.0,
            0.01,
            0.99,
        )
        return np.column_stack([1.0 - positive, positive])


class _ContinuousAspectModel:
    def predict_proba(self, frame: pd.DataFrame) -> np.ndarray:
        positive = np.clip(
            0.2 + frame["aspect_value"].to_numpy(dtype=float),
            0.05,
            0.95,
        )
        return np.column_stack([1.0 - positive, positive])


class MissingFactorTests(unittest.TestCase):
    def test_samples_use_available_factor_without_full_suite(self):
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            labels = np.zeros((20, 20), dtype=np.float32)
            labels[
                (np.indices(labels.shape)[0] % 5 == 1)
                & (np.indices(labels.shape)[1] % 5 == 1)
            ] = 1.0
            slope = np.arange(1, labels.size + 1, dtype=np.float32).reshape(
                labels.shape
            )
            elevation = np.arange(
                500,
                900,
                dtype=np.float32,
            ).reshape(labels.shape)
            _write_raster(root / "landslide_locations.tif", labels)
            _write_raster(root / "slope.tif", slope)
            _write_raster(root / "elevation.tif", elevation)

            config = WorkflowConfig(
                data_dir=root,
                output_root=root / "output",
                negative_ratio=5.0,
            )
            metadata = build_samples(config)
            frame = pd.read_csv(metadata["outputs"]["samples_csv"])

            self.assertEqual(
                metadata["feature_columns"],
                ["elevation", "slope"],
            )
            self.assertNotIn("elevation", metadata["missing_features"])
            self.assertIn("aspect_sin", metadata["missing_features"])
            self.assertEqual(frame.isna().sum().sum(), 0)
            self.assertIn("slope", frame.columns)
            self.assertIn("elevation", frame.columns)
            self.assertEqual(frame["spatial_fold"].nunique(), 5)
            self.assertTrue(
                metadata["feature_imputation_values"]["slope"]
                > 0
            )

    def test_prediction_imputes_factor_missing_after_training(self):
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            labels = np.zeros((10, 10), dtype=np.float32)
            labels[2:4, 2:4] = 1.0
            slope = np.arange(1, 101, dtype=np.float32).reshape(10, 10)
            slope[0, 0] = -9999.0
            _write_raster(root / "landslide_locations.tif", labels)
            _write_raster(root / "slope.tif", slope)
            elevation_path = root / "elevation.tif"
            _write_raster(
                elevation_path,
                np.full((10, 10), 500.0, dtype=np.float32),
            )
            elevation_path.unlink()

            output_path = root / "probability.tif"
            artifact = {
                "run_id": "test",
                "model_id": "random_forest",
                "model": _SlopeModel(),
                "calibrator": {
                    "method": "sigmoid_prior_weighted",
                    "coefficient": 1.0,
                    "intercept": 0.0,
                    "negative_weight": 1.0,
                    "training_rows": 10,
                },
                "feature_columns": ["slope", "elevation"],
                "feature_imputation_values": {
                    "slope": 50.0,
                    "elevation": 500.0,
                },
            }
            config = WorkflowConfig(
                data_dir=root,
                output_root=root / "output",
            )

            (
                chunks,
                width,
                height,
                prediction_info,
            ) = _write_probability_raster(
                config,
                artifact,
                output_path,
            )

            self.assertEqual((width, height), (10, 10))
            self.assertGreater(sum(chunk.size for chunk in chunks), 0)
            self.assertIn(
                "elevation",
                prediction_info["missing_features"],
            )
            self.assertGreater(
                prediction_info["imputed_feature_value_total"],
                0,
            )
            with rasterio.open(output_path) as source:
                result = source.read(1, masked=True)
            self.assertGreater(int((~result.mask).sum()), 0)

    def test_partial_factor_nodata_remains_blank(self):
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            labels = np.zeros((10, 10), dtype=np.float32)
            slope = np.arange(1, 101, dtype=np.float32).reshape(10, 10)
            elevation = np.full((10, 10), 500.0, dtype=np.float32)
            elevation[:5, :5] = -9999.0
            _write_raster(root / "landslide_locations.tif", labels)
            _write_raster(root / "slope.tif", slope)
            _write_raster(root / "elevation.tif", elevation)

            output_path = root / "probability.tif"
            artifact = {
                "run_id": "test",
                "model_id": "random_forest",
                "model": _SlopeModel(),
                "calibrator": {
                    "method": "sigmoid_prior_weighted",
                    "coefficient": 1.0,
                    "intercept": 0.0,
                    "negative_weight": 1.0,
                    "training_rows": 10,
                },
                "feature_columns": ["slope", "elevation"],
                "feature_imputation_values": {
                    "slope": 50.0,
                    "elevation": 500.0,
                },
            }
            config = WorkflowConfig(
                data_dir=root,
                output_root=root / "output",
            )
            _write_probability_raster(
                config,
                artifact,
                output_path,
            )
            with rasterio.open(output_path) as source:
                result = source.read(1, masked=True)
            self.assertTrue(result.mask[0, 0])
            self.assertFalse(result.mask[8, 8])

    def test_prediction_uses_continuous_aspect_without_angle_transform(self):
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            labels = np.zeros((10, 10), dtype=np.float32)
            labels[3:5, 3:5] = 1.0
            aspect = (
                np.arange(100, dtype=np.float32).reshape(10, 10) / 1000.0
                - 0.05
            )
            _write_raster(root / "landslide_locations.tif", labels)
            _write_raster(
                root / "aspect.tif",
                aspect,
                tags={"aspect_representation": "continuous"},
            )

            output_path = root / "probability.tif"
            artifact = {
                "run_id": "continuous-aspect-test",
                "model_id": "test",
                "model": _ContinuousAspectModel(),
                "calibrator": {
                    "method": "sigmoid_prior_weighted",
                    "coefficient": 1.0,
                    "intercept": 0.0,
                    "negative_weight": 1.0,
                    "training_rows": 10,
                },
                "feature_columns": ["aspect_value"],
                "feature_imputation_values": {
                    "aspect_value": 0.0,
                },
            }
            config = WorkflowConfig(
                data_dir=root,
                output_root=root / "output",
                chunk_rows=4,
            )

            (
                chunks,
                width,
                height,
                prediction_info,
            ) = _write_probability_raster(
                config,
                artifact,
                output_path,
            )

            self.assertEqual((width, height), (10, 10))
            self.assertGreater(sum(chunk.size for chunk in chunks), 0)
            self.assertEqual(
                prediction_info["available_feature_columns"],
                ["aspect_value"],
            )
            self.assertEqual(
                prediction_info["aspect_representation"],
                "continuous",
            )
            self.assertEqual(
                prediction_info["imputed_feature_value_total"],
                0,
            )


if __name__ == "__main__":
    unittest.main()
