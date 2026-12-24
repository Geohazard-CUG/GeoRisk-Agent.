from __future__ import annotations

import math

import numpy as np
import pandas as pd


EPSILON = 1e-6


def logit(probability: np.ndarray | float) -> np.ndarray:
    values = np.clip(
        np.asarray(probability, dtype=np.float64),
        EPSILON,
        1.0 - EPSILON,
    )
    return np.log(values / (1.0 - values))


def sigmoid(value: np.ndarray | float) -> np.ndarray:
    values = np.asarray(value, dtype=np.float64)
    return 1.0 / (1.0 + np.exp(-np.clip(values, -50.0, 50.0)))


def fit_sigmoid_calibrator(
    raw_probability: np.ndarray,
    labels: np.ndarray,
    negative_weight: float = 1.0,
) -> dict:
    """Fit a Platt calibrator, optionally restoring target prior prevalence."""
    from sklearn.linear_model import LogisticRegression

    raw_probability = np.asarray(raw_probability, dtype=np.float64)
    labels = np.asarray(labels, dtype=np.int8)
    if raw_probability.ndim != 1 or labels.ndim != 1:
        raise ValueError("校准输入必须是一维数组")
    if raw_probability.size != labels.size:
        raise ValueError("概率和标签数量不一致")
    if not set(np.unique(labels)).issubset({0, 1}):
        raise ValueError("校准标签必须是 0/1")
    if negative_weight <= 0:
        raise ValueError("negative_weight 必须大于 0")

    x = logit(raw_probability).reshape(-1, 1)
    sample_weight = np.where(labels == 1, 1.0, negative_weight)
    estimator = LogisticRegression(
        C=1_000_000.0,
        solver="lbfgs",
        max_iter=2000,
    )
    estimator.fit(x, labels, sample_weight=sample_weight)

    return {
        "method": "sigmoid_prior_weighted",
        "coefficient": float(estimator.coef_[0, 0]),
        "intercept": float(estimator.intercept_[0]),
        "negative_weight": float(negative_weight),
        "training_rows": int(labels.size),
    }


def apply_sigmoid_calibrator(
    raw_probability: np.ndarray,
    calibrator: dict,
) -> np.ndarray:
    if calibrator.get("method") != "sigmoid_prior_weighted":
        raise ValueError("不支持的校准器")
    linear = (
        float(calibrator["coefficient"]) * logit(raw_probability)
        + float(calibrator["intercept"])
    )
    return sigmoid(linear)


def weighted_calibration_metrics(
    labels: np.ndarray,
    probabilities: np.ndarray,
    negative_weight: float,
    n_bins: int = 10,
) -> dict:
    labels = np.asarray(labels, dtype=np.float64)
    probabilities = np.clip(
        np.asarray(probabilities, dtype=np.float64),
        EPSILON,
        1.0 - EPSILON,
    )
    weights = np.where(labels == 1, 1.0, negative_weight)
    weights = weights / weights.sum()

    brier = float(
        np.sum(weights * (probabilities - labels) ** 2)
    )
    log_loss = float(
        -np.sum(
            weights
            * (
                labels * np.log(probabilities)
                + (1.0 - labels) * np.log(1.0 - probabilities)
            )
        )
    )

    order = np.argsort(probabilities, kind="mergesort")
    bins = np.array_split(order, n_bins)
    rows = []
    ece = 0.0
    for index, selected in enumerate(bins, start=1):
        if selected.size == 0:
            continue
        bin_weights = weights[selected]
        bin_weight_sum = float(bin_weights.sum())
        mean_probability = float(
            np.sum(bin_weights * probabilities[selected])
            / bin_weight_sum
        )
        observed_fraction = float(
            np.sum(bin_weights * labels[selected])
            / bin_weight_sum
        )
        ece += bin_weight_sum * abs(
            observed_fraction - mean_probability
        )
        rows.append(
            {
                "bin": index,
                "count": int(selected.size),
                "mean_probability": mean_probability,
                "observed_fraction": observed_fraction,
                "weight": bin_weight_sum,
            }
        )

    return {
        "brier_score": brier,
        "log_loss": log_loss,
        "expected_calibration_error": float(ece),
        "reliability_bins": rows,
    }


def calibration_curve_frame(
    metrics_per_fold: list[dict],
) -> pd.DataFrame:
    rows = []
    for result in metrics_per_fold:
        fold = result["fold"]
        for row in result["calibrated"]["reliability_bins"]:
            rows.append({"fold": fold, **row})
    return pd.DataFrame(rows)


def safe_logit(value: float) -> float:
    return float(logit(value))


def is_finite_number(value: float) -> bool:
    return math.isfinite(float(value))
