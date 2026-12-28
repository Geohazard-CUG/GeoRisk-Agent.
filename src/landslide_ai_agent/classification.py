from __future__ import annotations

import numpy as np


CLASS_NAMES = {
    1: "极低易发性",
    2: "低易发性",
    3: "中易发性",
    4: "高易发性",
    5: "极高易发性",
}


def _quantile_class_counts(
    total: int,
    fractions: dict[str, float],
) -> dict[int, int]:
    very_high = int(np.floor(total * fractions["very_high"]))
    high = int(np.floor(total * fractions["high"]))
    moderate = int(np.floor(total * fractions["moderate"]))
    low = int(np.floor(total * fractions["low"]))
    very_low = total - very_high - high - moderate - low
    return {
        5: very_high,
        4: high,
        3: moderate,
        2: low,
        1: very_low,
    }


def classify_scores(
    scores: np.ndarray,
    method: str,
    fixed_boundaries: tuple[float, ...] = (),
    fractions: dict[str, float] | None = None,
) -> tuple[np.ndarray, dict]:
    """Return susceptibility classes 1-5 and classification metadata."""
    scores = np.asarray(scores, dtype=np.float64).reshape(-1)
    total = int(scores.size)
    if total == 0:
        raise ValueError("没有可用于分级的结果数值")

    thresholds = None
    class_counts = None
    if method == "quantile":
        if fractions is None:
            raise ValueError("quantile 分类需要 class_fractions")
        class_counts = _quantile_class_counts(total, fractions)
        c1 = float(fractions["very_low"])
        c2 = c1 + float(fractions["low"])
        c3 = c2 + float(fractions["moderate"])
        c4 = c3 + float(fractions["high"])
        raw_thresholds = np.quantile(scores, [c1, c2, c3, c4])
        thresholds = raw_thresholds
        s_min = float(scores.min())
        s_max = float(scores.max())
        # Use clean 3-decimal probability cutoffs when strictly increasing and
        # strictly inside (min, max) so boundary ties stay together in the lower
        # class and actual area fractions naturally approximate target ratios
        # (matching standard ArcGIS Reclassify & academic Table 6 conventions).
        for decimals in (3, 4, 5):
            cand = np.round(raw_thresholds, decimals)
            if (
                np.all(np.diff(cand) > 0)
                and float(cand[0]) > s_min
                and float(cand[-1]) < s_max
            ):
                thresholds = cand
                break
        classes = np.full(total, 5, dtype=np.uint8)
        classes[scores <= thresholds[3]] = 4
        classes[scores <= thresholds[2]] = 3
        classes[scores <= thresholds[1]] = 2
        classes[scores <= thresholds[0]] = 1
        tie_policy = (
            "probability-threshold cutoff: scores <= threshold remain in "
            "the lower class; next class starts strictly at > threshold"
        )
    elif method == "fixed":
        thresholds = np.asarray(fixed_boundaries, dtype=np.float64)
        if thresholds.size != 4 or not np.isfinite(thresholds).all():
            raise ValueError("五级分类必须提供 4 个有限阈值")
        thresholds = np.sort(thresholds)
        classes = (
            np.searchsorted(thresholds, scores, side="right") + 1
        ).astype(np.uint8)
        tie_policy = "equal scores always assigned to the same class"
    else:
        raise ValueError(
            f"未知分类方法：{method}；仅支持 quantile 或 fixed"
        )

    actual_counts = {
        str(value): int((classes == value).sum())
        for value in range(1, 6)
    }
    boundaries = {}
    for value in range(1, 6):
        class_scores = scores[classes == value]
        if class_scores.size:
            boundaries[str(value)] = {
                "minimum": float(class_scores.min()),
                "maximum": float(class_scores.max()),
            }

    metadata = {
        "method": method,
        "thresholds": (
            [float(value) for value in thresholds]
            if thresholds is not None
            else None
        ),
        "target_counts": (
            {str(key): value for key, value in class_counts.items()}
            if class_counts is not None
            else None
        ),
        "actual_counts": actual_counts,
        "actual_fractions": {
            key: value / total for key, value in actual_counts.items()
        },
        "score_boundaries": boundaries,
        "class_names": {
            str(key): value for key, value in CLASS_NAMES.items()
        },
        "tie_policy": tie_policy,
    }
    return classes, metadata

