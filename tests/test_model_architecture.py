import tempfile
import unittest
from pathlib import Path

import numpy as np
import pandas as pd

from landslide_ai_agent.calibration import (
    apply_sigmoid_calibrator,
    fit_sigmoid_calibrator,
)
from landslide_ai_agent.config import WorkflowConfig
from landslide_ai_agent.classification import (
    _quantile_class_counts,
    classify_scores,
)
from landslide_ai_agent.map_catalog import list_mappable_layers
from landslide_ai_agent.mapping import (
    _raster_class_render_code,
    _constrain_graticule_density,
    _layout_extent_code,
    _padded_extent,
)
from landslide_ai_agent.map_specs import GraticuleSpec, LayerSpec
from landslide_ai_agent.map_styles import resolve_style
from landslide_ai_agent.models import (
    create_estimator,
    get_model_definition,
    list_models,
    predict_positive_probability,
)
from landslide_ai_agent.models.base import (
    TASK_RASTER_INSTANCE_SEGMENTATION,
)
from landslide_ai_agent.project import (
    create_project,
    set_active_project_root,
)


class ModelArchitectureTests(unittest.TestCase):
    def test_registry_contains_expected_models(self):
        model_ids = {item["model_id"] for item in list_models()}
        self.assertIn("random_forest", model_ids)
        self.assertIn("logistic_regression", model_ids)
        self.assertIn("xgboost", model_ids)
        self.assertIn("instance_segmentation", model_ids)

    def test_instance_segmentation_is_separate_task(self):
        definition = get_model_definition("instance_segmentation")
        self.assertEqual(
            definition.task_type,
            TASK_RASTER_INSTANCE_SEGMENTATION,
        )
        with self.assertRaises(ValueError):
            create_estimator("instance_segmentation", 42, {})

    def test_logistic_regression_probability_interface(self):
        features = pd.DataFrame(
            {
                "elevation": [100, 200, 300, 400] * 10,
                "lithology": [1, 2, 3, 1] * 10,
                "land_use": [0, 1, 3, 0] * 10,
            }
        )
        labels = np.array([0, 1, 1, 0] * 10)
        model = create_estimator("logistic_regression", 42, {})
        model.fit(features, labels)
        probabilities = predict_positive_probability(model, features[:4])
        self.assertEqual(probabilities.shape, (4,))
        self.assertTrue(np.isfinite(probabilities).all())

    def test_logistic_regression_one_hot_encodes_categories(self):
        features = pd.DataFrame(
            {
                "elevation": [100, 200, 300, 400],
                "lithology": [1, 2, 3, 4],
                "land_use": [0, 1, 3, 4],
            }
        )
        labels = np.array([0, 1, 1, 0])
        model = create_estimator("logistic_regression", 42, {})
        model.fit(features, labels)

        preprocessor = model.named_steps["preprocess"]
        names = list(preprocessor.get_feature_names_out())
        self.assertIn("lithology_1", names)
        self.assertIn("land_use_0", names)
        self.assertNotIn("lithology", names)
        self.assertNotIn("land_use", names)

    def test_logistic_feature_importance_maps_back_to_source_fields(self):
        from landslide_ai_agent.models import feature_importance

        features = pd.DataFrame(
            {
                "elevation": [100, 200, 300, 400] * 2,
                "lithology": [1, 2, 3, 4] * 2,
                "land_use": [0, 1, 3, 4] * 2,
            }
        )
        labels = np.array([0, 1, 1, 0] * 2)
        model = create_estimator("logistic_regression", 42, {})
        model.fit(features, labels)
        importance = feature_importance(
            model,
            list(features.columns),
        )
        self.assertEqual(importance.shape, (3,))
        self.assertTrue(np.isfinite(importance).all())

    def test_workflow_records_logistic_feature_encoding_version(self):
        config = WorkflowConfig(
            output_root=Path("test-output"),
            data_dir=Path("test-data"),
            model_name="logistic_regression",
        )
        self.assertEqual(
            config.to_dict()["feature_encoding_version"],
            "mixed_one_hot_v1",
        )

    def test_sigmoid_calibrator_is_finite_and_monotonic(self):
        rng = np.random.default_rng(42)
        raw = np.sort(rng.uniform(0.001, 0.999, 1000))
        labels = (rng.uniform(size=1000) < raw).astype(np.int8)
        calibrator = fit_sigmoid_calibrator(
            raw,
            labels,
            negative_weight=28.1,
        )
        calibrated = apply_sigmoid_calibrator(raw, calibrator)
        self.assertTrue(np.isfinite(calibrated).all())
        self.assertTrue(np.all(np.diff(calibrated) >= 0))

    def test_target_class_counts_sum_to_total(self):
        counts = _quantile_class_counts(
            1000,
            {
                "very_high": 0.05,
                "high": 0.15,
                "moderate": 0.25,
                "low": 0.40,
                "very_low": 0.15,
            },
        )
        self.assertEqual(sum(counts.values()), 1000)
        self.assertEqual(counts[5], 50)
        self.assertEqual(counts[4], 150)
        self.assertEqual(counts[3], 250)
        self.assertEqual(counts[2], 400)
        self.assertEqual(counts[1], 150)

    def test_default_quantile_uses_threshold_area_fractions(self):
        scores = np.linspace(0.01, 0.99, 1000)
        classes, metadata = classify_scores(
            scores,
            method="quantile",
            fractions={
                "very_low": 0.45,
                "low": 0.25,
                "moderate": 0.15,
                "high": 0.10,
                "very_high": 0.05,
            },
        )
        fractions = np.asarray(
            [
                metadata["actual_fractions"][str(value)]
                for value in range(1, 6)
            ]
        )
        self.assertTrue(np.isclose(fractions.sum(), 1.0))
        np.testing.assert_allclose(
            fractions,
            [0.45, 0.25, 0.15, 0.10, 0.05],
            atol=0.005,
        )
        self.assertEqual(len(metadata["thresholds"]), 4)

    def test_quantile_ties_stay_in_lower_class_next_starts_strictly_greater(self):
        # 400 values below 0.065, 100 identical values equal to 0.065 (spans 40%..50%),
        # remaining 500 values strictly above 0.065 up to 0.99.
        scores = np.concatenate([
            np.linspace(0.001, 0.064, 400),
            np.full(100, 0.065),
            np.linspace(0.066, 0.99, 500),
        ])
        classes, metadata = classify_scores(
            scores,
            method="quantile",
            fractions={
                "very_low": 0.45,
                "low": 0.25,
                "moderate": 0.15,
                "high": 0.10,
                "very_high": 0.05,
            },
        )
        # All 0.065 pixels must stay in class 1 (very_low); class 2 starts strictly > 0.065.
        self.assertAlmostEqual(metadata["thresholds"][0], 0.065, places=3)
        self.assertTrue(np.all(classes[scores == 0.065] == 1))
        self.assertGreater(scores[classes == 2].min(), 0.065)
        self.assertEqual(metadata["actual_counts"]["1"], 500)

    def test_adaptive_breaks_are_no_longer_supported(self):
        with self.assertRaises(ValueError):
            classify_scores(
                np.linspace(0.01, 0.99, 100),
                method="adaptive_breaks",
            )

    def test_fixed_thresholds_are_data_independent(self):
        scores = np.array([0.01, 0.2, 0.4, 0.6, 0.9])
        classes, metadata = classify_scores(
            scores,
            method="fixed",
            fixed_boundaries=(0.1, 0.3, 0.5, 0.7),
        )
        np.testing.assert_array_equal(
            classes,
            np.array([1, 2, 3, 4, 5], dtype=np.uint8),
        )
        self.assertEqual(
            metadata["thresholds"],
            [0.1, 0.3, 0.5, 0.7],
        )

    def test_generic_layer_catalog_finds_river(self):
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary) / "项目"
            create_project(root, "图层项目")
            river = root / "input" / "river.shp"
            river.write_bytes(b"shapefile")
            set_active_project_root(root)
            try:
                catalog = list_mappable_layers("input")
            finally:
                set_active_project_root(None)
            filenames = {
                layer["filename"]
                for layer in catalog["layers"]
            }
            self.assertIn("river.shp", filenames)
            self.assertEqual(catalog["root"], str((root / "input").resolve()))
            self.assertIn("gpkg", catalog["supported_formats"])
            self.assertIn("tif", catalog["supported_formats"])

    def test_layer_spec_and_water_style(self):
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary) / "项目"
            create_project(root, "图层项目")
            specification = LayerSpec.from_dict(
                {
                    "source": "input/river.shp",
                    "name": "水系",
                    "style": "water",
                    "opacity": 0.88,
                }
            )
            set_active_project_root(root)
            try:
                resolved = specification.resolve_source()
            finally:
                set_active_project_root(None)
            self.assertEqual(resolved, (root / "input" / "river.shp").resolve())
        style = resolve_style(specification.style)
        self.assertEqual(style["fill_color"], "#4FA3D1")
        self.assertEqual(style["geometry"], "polygon")

    def test_graticule_defaults_and_validation(self):
        specification = GraticuleSpec.from_dict(None)
        self.assertTrue(specification.enabled)
        self.assertEqual(specification.crs, "EPSG:4326")
        self.assertEqual(specification.interval_x, 0.1)
        self.assertEqual(specification.font_size, 8.5)
        with self.assertRaises(ValueError):
            GraticuleSpec.from_dict({"interval_x": 0})

    def test_layout_map_uses_explicit_raster_extent(self):
        code = _layout_extent_code(
            "layout",
            144098.57,
            3416793.10,
            205478.57,
            3448713.10,
        )
        self.assertIn("map_item.zoomToExtent", code)
        self.assertIn("144098.57", code)
        self.assertIn("205478.57", code)

    def test_map_extent_padding_adds_visible_margin(self):
        padded = _padded_extent(0, 0, 100, 50, padding=0.04)
        self.assertEqual(padded, (-4, -2, 104, 52))

    def test_graticule_density_is_bounded(self):
        specification = GraticuleSpec.from_dict(
            {
                "interval_x": 0.02,
                "interval_y": 0.02,
                "precision": 3,
            }
        )
        _constrain_graticule_density(
            specification,
            lon_span=0.68,
            lat_span=0.32,
        )
        self.assertEqual(specification.interval_x, 0.1)
        self.assertEqual(specification.interval_y, 0.05)

    def test_qgis_raster_renderer_is_discrete_green_to_red(self):
        code = _raster_class_render_code(
            "layer-1",
            5,
            "quantile",
            [
                "#1A9850",
                "#91CF60",
                "#FFFFBF",
                "#FC8D59",
                "#D73027",
            ],
        )
        self.assertIn("QgsColorRampShader.Discrete", code)
        self.assertIn("QgsSingleBandPseudoColorRenderer", code)
        self.assertIn("#1A9850", code)
        self.assertIn("#D73027", code)
        self.assertIn("0.15, 0.55, 0.80, 0.95", code)
        compile(code, "<qgis_renderer>", "exec")


if __name__ == "__main__":
    unittest.main()
