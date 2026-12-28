"""Unit and integration tests for landslide_ai_agent.analytics."""

from __future__ import annotations

from pathlib import Path

import numpy as np
import pandas as pd
import pytest
from sklearn.ensemble import RandomForestClassifier
from sklearn.metrics import roc_auc_score

from landslide_ai_agent.analytics import (
    _compute_shap_matrix,
    compute_delong_matrix,
    compute_factor_frequency_ratio,
    compute_pearson_correlation,
    compute_shap_analysis,
    compute_susceptibility_raster_fr,
    delong_roc_test,
    generate_enhanced_analytics,
    jenks_breaks,
)
from landslide_ai_agent.models.registry import create_estimator, feature_importance


REPO_ROOT = Path(__file__).resolve().parents[1]
DEMO_OUTPUT = REPO_ROOT / "data" / "projects" / "demo_zigui" / "outputs" / "susceptibility_run"


def test_jenks_breaks_separates_bimodal_clusters() -> None:
    rng = np.random.default_rng(7)
    vals = np.concatenate(
        [
            rng.normal(10.0, 0.8, 120),
            rng.normal(50.0, 0.8, 120),
            rng.normal(90.0, 0.8, 120),
        ]
    )
    cuts = jenks_breaks(vals, n_classes=3)
    assert len(cuts) == 2
    assert 20.0 < cuts[0] < 40.0
    assert 60.0 < cuts[1] < 80.0
    # Degenerate constant array returns empty
    assert jenks_breaks(np.ones(50), n_classes=5) == []


def test_delong_roc_test_matches_sklearn_and_significance() -> None:
    rng = np.random.default_rng(42)
    y = np.array([0] * 200 + [1] * 200)
    strong = y * 0.8 + rng.normal(0.0, 0.35, size=y.size)
    weak = y * 0.25 + rng.normal(0.0, 0.65, size=y.size)

    res = delong_roc_test(y, strong, weak)
    assert abs(res["auc_a"] - roc_auc_score(y, strong)) < 1e-3
    assert abs(res["auc_b"] - roc_auc_score(y, weak)) < 1e-3
    assert res["auc_diff"] > 0.15
    assert res["z_stat"] > 3.0
    assert res["p_value"] < 0.01
    assert res["significant_005"] is True
    assert res["significant_001"] is True

    # Identical scores give zero diff and p=1
    same = delong_roc_test(y, strong, strong)
    assert same["auc_diff"] == 0.0
    assert same["p_value"] == 1.0
    assert same["significant_005"] is False

    # Pairwise matrix
    matrix = compute_delong_matrix(y, {"random_forest": strong, "logistic_regression": weak})
    assert len(matrix) == 1
    assert matrix[0]["model_a"] == "random_forest"
    assert matrix[0]["model_b"] == "logistic_regression"


def test_exact_tree_path_shap_efficiency_and_mlp_registry() -> None:
    rng = np.random.default_rng(123)
    X = pd.DataFrame(
        {
            "elevation": rng.normal(500, 120, 160),
            "slope": rng.normal(25, 8, 160),
            "land_use": rng.integers(1, 5, 160).astype(float),
            "lithology": rng.integers(1, 4, 160).astype(float),
        }
    )
    y = ((X["slope"] > 26) | (X["elevation"] < 460)).astype(int).to_numpy()

    rf = RandomForestClassifier(n_estimators=25, max_depth=5, random_state=42)
    rf.fit(X, y)
    sv, base, method = _compute_shap_matrix(rf, X.iloc[:40], seed=42)
    assert sv.shape == (40, 4)
    preds = rf.predict_proba(X.iloc[:40])[:, 1]
    # Exact efficiency: base + sum(shap) == predicted probability
    np.testing.assert_allclose(base + sv.sum(axis=1), preds, atol=1e-6)

    # MLP model registration & feature importance + permutation SHAP
    mlp = create_estimator("mlp", seed=42, parameters={"hidden_layer_sizes": (16,), "max_iter": 80})
    mlp.fit(X, y)
    imp = feature_importance(mlp, list(X.columns))
    assert imp is not None and len(imp) == 4 and np.all(imp >= 0)
    sv_mlp, _, method_mlp = _compute_shap_matrix(mlp, X.iloc[:20], seed=42)
    assert sv_mlp.shape == (20, 4)
    assert method_mlp in {"permutation_shap", "shap_tree_explainer"}


@pytest.mark.skipif(not DEMO_OUTPUT.is_dir(), reason="demo_zigui susceptibility_run not present")
def test_demo_zigui_enhanced_analytics_end_to_end() -> None:
    res = generate_enhanced_analytics(DEMO_OUTPUT, shap_max_samples=120)
    assert res["status"] == "success"

    # Factor FR
    fr = res["factor_fr"]
    assert fr["factor_count"] >= 8
    for fac in fr["factors"]:
        zone_sum = sum(lv["zone_pct"] for lv in fac["levels"])
        ls_sum = sum(lv["landslide_pct"] for lv in fac["levels"])
        assert abs(zone_sum - 100.0) < 0.2
        assert abs(ls_sum - 100.0) < 0.2

    # Pearson
    pr = res["pearson"]
    mat = np.asarray(pr["matrix"])
    assert mat.shape[0] == mat.shape[1] >= 8
    np.testing.assert_allclose(np.diag(mat), 1.0, atol=1e-4)
    assert Path(pr["figure_path"]).is_file()

    # SHAP
    sh = res["shap"]
    assert len(sh["rankings"]) >= 8
    assert Path(sh["figure_path"]).is_file()

    # Five-level susceptibility raster FR
    rfr = res["susceptibility_raster_fr"]
    assert len(rfr["rows"]) == 5
    assert abs(sum(r["zone_pct"] for r in rfr["rows"]) - 100.0) < 0.2
    assert abs(sum(r["landslide_pct"] for r in rfr["rows"]) - 100.0) < 0.2
    assert rfr["rows"][4]["fr"] > rfr["rows"][0]["fr"]
