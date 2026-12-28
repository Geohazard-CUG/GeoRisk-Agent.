"""Statistical & explainability analytics for landslide susceptibility reports.

Provides lightweight, zero-bloat implementations (using NumPy / SciPy / scikit-learn /
rasterio / Matplotlib) of:
1. Factor-level Frequency Ratio (FR) tables with Fisher-Jenks natural breaks (and
   geomorphological 9-direction aspect binning + categorical factor support).
2. Factor Pearson correlation matrix, collinearity diagnostics, and heatmap figure.
3. Model explainability via SHAP (using the ``shap`` library when installed, or exact
   built-in Tree-path / Linear / Monte-Carlo Shapley attribution) with global
   importance + beeswarm summary plot.
4. Five-level susceptibility raster Frequency Ratio (FR) validation table.
5. Exact Sun & Xu (2014) fast DeLong test for comparing two correlated ROC-AUC scores.
"""

from __future__ import annotations

import json
import math
from pathlib import Path
from typing import Any

import joblib
import matplotlib
import numpy as np
import pandas as pd
from scipy import stats

matplotlib.use("Agg")

import matplotlib.pyplot as plt
from matplotlib.colors import Normalize
from matplotlib.cm import ScalarMappable

from .config import ASPECT_FILE, DIRECT_FEATURE_FILES, LABEL_FILE
from .preprocessing_catalog import STANDARD_ROLE_LABELS
from .reporting import CLASS_LABELS, MODEL_LABELS
from .visualization import _configure_rasterio_proj, _set_plot_style


FEATURE_UNITS: dict[str, str] = {
    "elevation": "m",
    "slope": "°",
    "aspect": "°",
    "topographic_relief": "m",
    "rainfall": "mm",
    "dist_to_fault": "m",
    "dist_to_river": "m",
    "dist_to_road": "m",
    "slope_length": "m",
}

ASPECT_CLASSES: list[tuple[int, str, float, float]] = [
    (1, "平面", -1.0, 0.0),
    (2, "北", 337.5, 22.5),
    (3, "东北", 22.5, 67.5),
    (4, "东", 67.5, 112.5),
    (5, "东南", 112.5, 157.5),
    (6, "南", 157.5, 202.5),
    (7, "西南", 202.5, 247.5),
    (8, "西", 247.5, 292.5),
    (9, "西北", 292.5, 337.5),
]


def _read_json(path: Path) -> dict[str, Any]:
    if not path.is_file():
        return {}
    try:
        loaded = json.loads(path.read_text(encoding="utf-8"))
        return loaded if isinstance(loaded, dict) else {}
    except (OSError, json.JSONDecodeError):
        return {}


def _display_label(feature: str, feature_labels: dict[str, str] | None = None) -> str:
    if feature_labels and feature in feature_labels:
        cand = str(feature_labels[feature]).strip()
        if cand and cand != feature:
            return cand
    if feature in STANDARD_ROLE_LABELS:
        return STANDARD_ROLE_LABELS[feature]
    if feature.startswith("aspect"):
        return STANDARD_ROLE_LABELS.get("aspect", "坡向")
    extra = {
        "slope_length": "坡长",
        "dist_to_road": "距道路距离",
        "ndbi": "NDBI",
        "mndwi": "MNDWI",
        "spi": "水流强度指数",
    }
    return extra.get(feature, feature)


def _format_num(value: float) -> str:
    if abs(value) >= 100:
        return f"{value:.0f}"
    if abs(value) >= 10:
        return f"{value:.1f}"
    return f"{value:.2f}"


# ---------------------------------------------------------------------------
# 1. Fisher-Jenks Natural Breaks & Factor Frequency Ratio (FR)
# ---------------------------------------------------------------------------

def jenks_breaks(
    values: np.ndarray,
    n_classes: int = 5,
    max_sample: int = 1200,
) -> list[float]:
    """Compute Fisher-Jenks natural break upper/inner edges for a 1D array.

    Returns ``n_classes - 1`` strictly increasing interior cut points.
    Falls back cleanly to quantiles if the distribution has few unique values.
    """
    arr = np.asarray(values, dtype=np.float64)
    arr = arr[np.isfinite(arr)]
    if arr.size == 0 or n_classes <= 1:
        return []

    unique_vals = np.unique(arr)
    if unique_vals.size <= n_classes:
        if unique_vals.size <= 1:
            return []
        mids = 0.5 * (unique_vals[:-1] + unique_vals[1:])
        return [float(x) for x in mids]

    # Deterministic stratified quantile subsample keeps O(k * n^2) fast (<30 ms)
    if arr.size > max_sample:
        qs = np.linspace(0.0, 1.0, max_sample)
        sample = np.quantile(arr, qs)
    else:
        sample = np.sort(arr)

    n = sample.size
    k = min(n_classes, int(np.unique(sample).size))
    if k <= 1:
        return []

    # Prefix sums for O(1) within-class SSE: sum(x^2) - (sum(x))^2 / count
    prefix_x = np.concatenate(([0.0], np.cumsum(sample)))
    prefix_x2 = np.concatenate(([0.0], np.cumsum(sample * sample)))

    lower = np.zeros((k + 1, n + 1), dtype=np.int32)
    variance = np.full((k + 1, n + 1), np.inf, dtype=np.float64)
    variance[0, 0] = 0.0

    # Base class (1 class covering sample[0:j])
    idx = np.arange(1, n + 1, dtype=np.float64)
    s1 = prefix_x[1:]
    s2 = prefix_x2[1:]
    variance[1, 1:] = np.maximum(0.0, s2 - (s1 * s1) / idx)
    lower[1, 1:] = 1

    # Vectorized DP over class count c = 2..k
    for c in range(2, k + 1):
        for j in range(c, n + 1):
            # Previous split point m in [c-1, j-1] (0-based start of last class)
            m = np.arange(c - 1, j, dtype=np.int32)
            cnt = (j - m).astype(np.float64)
            seg_x = prefix_x[j] - prefix_x[m]
            seg_x2 = prefix_x2[j] - prefix_x2[m]
            seg_var = np.maximum(0.0, seg_x2 - (seg_x * seg_x) / cnt)
            total_cost = variance[c - 1, m] + seg_var
            best_offset = int(np.argmin(total_cost))
            variance[c, j] = float(total_cost[best_offset])
            lower[c, j] = int(m[best_offset]) + 1  # 1-based start index

    # Backtrack interior cut points
    cuts: list[float] = []
    pos = n
    for c in range(k, 1, -1):
        start_1based = int(lower[c, pos])
        cut_idx = max(0, min(n - 1, start_1based - 1))
        # Place cut midpoint between sample[cut_idx-1] and sample[cut_idx]
        if cut_idx > 0:
            cuts.append(float(0.5 * (sample[cut_idx - 1] + sample[cut_idx])))
        else:
            cuts.append(float(sample[cut_idx]))
        pos = max(1, start_1based - 1)

    cuts = sorted(set(cuts))
    # Guarantee strictly valid interior cuts
    vmin, vmax = float(arr.min()), float(arr.max())
    cuts = [c for c in cuts if vmin < c < vmax]
    if not cuts:
        qs = np.linspace(0.0, 1.0, k + 1)[1:-1]
        cuts = sorted({float(x) for x in np.quantile(arr, qs) if vmin < x < vmax})
    return cuts


def _bin_aspect_values(aspect_arr: np.ndarray) -> np.ndarray:
    """Classify aspect degrees (-1 or NaN flat, [0, 360) clockwise from North) into 1..9."""
    out = np.zeros(aspect_arr.shape, dtype=np.int32)
    flat = aspect_arr < 0
    out[flat] = 1
    valid = ~flat & np.isfinite(aspect_arr)
    deg = np.mod(aspect_arr[valid], 360.0)
    cls = np.zeros(deg.shape, dtype=np.int32)
    cls[(deg >= 337.5) | (deg < 22.5)] = 2
    cls[(deg >= 22.5) & (deg < 67.5)] = 3
    cls[(deg >= 67.5) & (deg < 112.5)] = 4
    cls[(deg >= 112.5) & (deg < 157.5)] = 5
    cls[(deg >= 157.5) & (deg < 202.5)] = 6
    cls[(deg >= 202.5) & (deg < 247.5)] = 7
    cls[(deg >= 247.5) & (deg < 292.5)] = 8
    cls[(deg >= 292.5) & (deg < 337.5)] = 9
    out[valid] = cls
    return out


def _fr_levels_from_arrays(
    values: np.ndarray,
    labels: np.ndarray,
    *,
    factor_name: str,
    is_categorical: bool,
    is_aspect: bool,
    n_classes: int = 5,
    method: str = "jenks",
) -> list[dict[str, Any]]:
    valid = np.isfinite(values) & np.isfinite(labels) & ((labels == 0) | (labels == 1))
    vals = values[valid]
    labs = (labels[valid] == 1)
    total_pixels = int(vals.size)
    total_landslides = int(labs.sum())
    if total_pixels == 0 or total_landslides == 0:
        return []

    unit = FEATURE_UNITS.get(factor_name, "")
    is_degree_aspect = bool(
        is_aspect and float(np.nanmax(vals)) > 10.0 and float(np.nanmin(vals)) >= -1.5
    )
    if is_aspect and not is_degree_aspect:
        unit = ""
    unit_suffix = f" {unit}" if unit else ""
    levels: list[dict[str, Any]] = []

    if is_degree_aspect:
        binned = _bin_aspect_values(vals)
        for code, name, _, _ in ASPECT_CLASSES:
            mask = binned == code
            z_px = int(mask.sum())
            if z_px == 0:
                continue
            ls_px = int((mask & labs).sum())
            z_pct = z_px / total_pixels * 100.0
            ls_pct = ls_px / total_landslides * 100.0
            fr = (ls_pct / z_pct) if z_pct > 0 else 0.0
            levels.append(
                {
                    "level": len(levels) + 1,
                    "range_label": name,
                    "zone_pixels": z_px,
                    "zone_pct": round(z_pct, 2),
                    "landslide_pixels": ls_px,
                    "landslide_pct": round(ls_pct, 2),
                    "fr": round(fr, 3),
                }
            )
        return levels

    if is_categorical:
        cats = np.unique(np.round(vals).astype(np.int64))
        for idx, cat in enumerate(cats, start=1):
            mask = np.round(vals).astype(np.int64) == cat
            z_px = int(mask.sum())
            ls_px = int((mask & labs).sum())
            z_pct = z_px / total_pixels * 100.0
            ls_pct = ls_px / total_landslides * 100.0
            fr = (ls_pct / z_pct) if z_pct > 0 else 0.0
            levels.append(
                {
                    "level": idx,
                    "range_label": f"类别 {int(cat)}",
                    "category_code": int(cat),
                    "zone_pixels": z_px,
                    "zone_pct": round(z_pct, 2),
                    "landslide_pixels": ls_px,
                    "landslide_pct": round(ls_pct, 2),
                    "fr": round(fr, 3),
                }
            )
        return levels

    # Continuous factor
    if method == "quantile":
        qs = np.linspace(0.0, 1.0, n_classes + 1)[1:-1]
        vmin, vmax = float(vals.min()), float(vals.max())
        cuts = sorted({float(x) for x in np.quantile(vals, qs) if vmin < x < vmax})
    else:
        cuts = jenks_breaks(vals, n_classes=n_classes)

    edges = [-math.inf, *cuts, math.inf]
    for i in range(len(edges) - 1):
        lo, hi = edges[i], edges[i + 1]
        if i == 0:
            mask = vals <= hi
            rlabel = f"≤ {_format_num(hi)}{unit_suffix}" if math.isfinite(hi) else "全部"
        elif i == len(edges) - 2:
            mask = vals > lo
            rlabel = f"> {_format_num(lo)}{unit_suffix}"
        else:
            mask = (vals > lo) & (vals <= hi)
            rlabel = f"{_format_num(lo)}–{_format_num(hi)}{unit_suffix}"

        z_px = int(mask.sum())
        if z_px == 0:
            continue
        ls_px = int((mask & labs).sum())
        z_pct = z_px / total_pixels * 100.0
        ls_pct = ls_px / total_landslides * 100.0
        fr = (ls_pct / z_pct) if z_pct > 0 else 0.0
        levels.append(
            {
                "level": len(levels) + 1,
                "range_label": rlabel,
                "lower": None if not math.isfinite(lo) else round(lo, 4),
                "upper": None if not math.isfinite(hi) else round(hi, 4),
                "zone_pixels": z_px,
                "zone_pct": round(z_pct, 2),
                "landslide_pixels": ls_px,
                "landslide_pct": round(ls_pct, 2),
                "fr": round(fr, 3),
            }
        )
    return levels


def compute_factor_frequency_ratio(
    output_root: str | Path,
    *,
    data_dir: str | Path | None = None,
    n_classes: int = 5,
    method: str = "jenks",
) -> dict[str, Any]:
    """Compute Frequency Ratio (FR) statistics for all active conditioning factors.

    Uses full-extent rasters from ``data_dir`` when available (most accurate for
    regional zoning area ratios), and cleanly falls back to ``model_samples.csv``.
    """
    output_root = Path(output_root)
    manifest = _read_json(output_root / "workflow_manifest.json")
    sample_meta = _read_json(output_root / "samples" / "sample_metadata.json")
    cfg = manifest.get("config") or sample_meta.get("config") or {}

    resolved_data_dir = Path(data_dir) if data_dir is not None else (
        Path(cfg["data_dir"]) if cfg.get("data_dir") else None
    )
    feature_labels = dict(sample_meta.get("feature_labels") or cfg.get("feature_labels") or {})
    categorical_set = set(sample_meta.get("categorical_features") or cfg.get("categorical_features") or ("land_use", "lithology"))
    active_columns = list(sample_meta.get("feature_columns") or cfg.get("available_features") or [])

    # Deduplicate aspect_sin/cos/flat into single geomorphological "aspect" factor
    logical_factors: list[str] = []
    has_aspect = False
    for col in active_columns:
        if col.startswith("aspect"):
            if not has_aspect:
                logical_factors.append("aspect")
                has_aspect = True
        elif col not in logical_factors:
            logical_factors.append(col)

    source_mode = "samples"
    factors_out: list[dict[str, Any]] = []

    label_tif = (resolved_data_dir / LABEL_FILE) if resolved_data_dir else None
    if label_tif is not None and label_tif.is_file():
        import rasterio

        _configure_rasterio_proj()
        with rasterio.open(label_tif) as lsrc:
            label_raw = lsrc.read(1).astype(np.float64)
            if lsrc.nodata is not None:
                label_raw[label_raw == lsrc.nodata] = np.nan
            label_shape = label_raw.shape

        # Resolve custom files from dataset_manifest if present
        ds_manifest = _read_json(resolved_data_dir / "dataset_manifest.json")
        canonical = ds_manifest.get("canonical_files") or {}

        raster_success = 0
        for factor in logical_factors:
            filename = (
                ASPECT_FILE
                if factor == "aspect"
                else canonical.get(factor) or DIRECT_FEATURE_FILES.get(factor) or f"{factor}.tif"
            )
            fpath = resolved_data_dir / filename
            if not fpath.is_file():
                continue
            with rasterio.open(fpath) as fsrc:
                if fsrc.shape != label_shape:
                    continue
                vals = fsrc.read(1).astype(np.float64)
                if fsrc.nodata is not None:
                    vals[vals == fsrc.nodata] = np.nan
            levels = _fr_levels_from_arrays(
                vals.ravel(),
                label_raw.ravel(),
                factor_name=factor,
                is_categorical=factor in categorical_set,
                is_aspect=(factor == "aspect"),
                n_classes=n_classes,
                method=method,
            )
            if levels:
                raster_success += 1
                factors_out.append(
                    {
                        "factor": factor,
                        "label": _display_label(factor, feature_labels),
                        "type": "aspect" if factor == "aspect" else ("categorical" if factor in categorical_set else "continuous"),
                        "unit": FEATURE_UNITS.get(factor, ""),
                        "binning_method": "9-direction" if factor == "aspect" else ("category" if factor in categorical_set else method),
                        "max_fr": max(item["fr"] for item in levels),
                        "levels": levels,
                    }
                )
        if raster_success > 0:
            source_mode = "rasters"

    # Fallback to model_samples.csv if rasters are missing
    if not factors_out:
        samples_path = output_root / "samples" / "model_samples.csv"
        if samples_path.is_file():
            df = pd.read_csv(samples_path)
            labels = df["label"].to_numpy(dtype=np.float64)
            for factor in logical_factors:
                if factor == "aspect" and {"aspect_sin", "aspect_cos"}.issubset(df.columns):
                    sin_v = df["aspect_sin"].to_numpy(dtype=np.float64)
                    cos_v = df["aspect_cos"].to_numpy(dtype=np.float64)
                    deg = np.mod(np.degrees(np.arctan2(sin_v, cos_v)), 360.0)
                    if "aspect_flat" in df.columns:
                        deg = np.where(df["aspect_flat"].to_numpy() > 0.5, -1.0, deg)
                    vals = deg
                elif factor in df.columns:
                    vals = df[factor].to_numpy(dtype=np.float64)
                else:
                    continue
                levels = _fr_levels_from_arrays(
                    vals,
                    labels,
                    factor_name=factor,
                    is_categorical=factor in categorical_set,
                    is_aspect=(factor == "aspect"),
                    n_classes=n_classes,
                    method=method,
                )
                if levels:
                    factors_out.append(
                        {
                            "factor": factor,
                            "label": _display_label(factor, feature_labels),
                            "type": "aspect" if factor == "aspect" else ("categorical" if factor in categorical_set else "continuous"),
                            "unit": FEATURE_UNITS.get(factor, ""),
                            "binning_method": "9-direction" if factor == "aspect" else ("category" if factor in categorical_set else method),
                            "max_fr": max(item["fr"] for item in levels),
                            "levels": levels,
                        }
                    )

    reports_dir = output_root / "reports"
    reports_dir.mkdir(parents=True, exist_ok=True)
    result = {
        "status": "success" if factors_out else "empty",
        "source_mode": source_mode,
        "binning_method": method,
        "n_classes": n_classes,
        "factor_count": len(factors_out),
        "factors": factors_out,
    }
    json_path = reports_dir / "factor_frequency_ratio.json"
    json_path.write_text(json.dumps(result, ensure_ascii=False, indent=2), encoding="utf-8")

    flat_rows = []
    for fac in factors_out:
        for lv in fac["levels"]:
            flat_rows.append(
                {
                    "评价因子": fac["label"],
                    "因子代码": fac["factor"],
                    "等级": lv["level"],
                    "分级范围": lv["range_label"],
                    "分区像元数": lv["zone_pixels"],
                    "分区占比(%)": lv["zone_pct"],
                    "滑坡像元数": lv["landslide_pixels"],
                    "滑坡占比(%)": lv["landslide_pct"],
                    "频率比(FR)": lv["fr"],
                }
            )
    csv_path = reports_dir / "factor_frequency_ratio.csv"
    pd.DataFrame(flat_rows).to_csv(csv_path, index=False, encoding="utf-8-sig")
    result["json_path"] = str(json_path)
    result["csv_path"] = str(csv_path)
    return result


# ---------------------------------------------------------------------------
# 2. Pearson Correlation Analysis & Heatmap
# ---------------------------------------------------------------------------

def compute_pearson_correlation(
    output_root: str | Path,
    *,
    collinearity_threshold: float = 0.7,
    output_figure: str | Path | None = None,
) -> dict[str, Any]:
    """Compute Pearson correlation matrix on modeling factors and render heatmap."""
    output_root = Path(output_root)
    samples_path = output_root / "samples" / "model_samples.csv"
    sample_meta = _read_json(output_root / "samples" / "sample_metadata.json")
    feature_labels = dict(sample_meta.get("feature_labels") or {})

    if not samples_path.is_file():
        raise FileNotFoundError(f"缺少样本文件：{samples_path}")

    df = pd.read_csv(samples_path)
    meta_cols = {"sample_id", "row", "col", "x", "y", "label", "block_id", "spatial_fold"}
    raw_cols = [c for c in (sample_meta.get("feature_columns") or df.columns) if c in df.columns and c not in meta_cols]

    # Collapse aspect_sin/cos/flat into continuous aspect angle (0-360) for cleaner correlation
    work = pd.DataFrame(index=df.index)
    col_order: list[str] = []
    aspect_added = False
    for col in raw_cols:
        if col.startswith("aspect"):
            if not aspect_added and {"aspect_sin", "aspect_cos"}.issubset(df.columns):
                deg = np.mod(np.degrees(np.arctan2(df["aspect_sin"], df["aspect_cos"])), 360.0)
                work["aspect"] = deg
                col_order.append("aspect")
                aspect_added = True
        else:
            vals = pd.to_numeric(df[col], errors="coerce")
            if vals.nunique(dropna=True) > 1:
                work[col] = vals
                col_order.append(col)

    labels = [_display_label(c, feature_labels) for c in col_order]
    n_feat = len(col_order)
    corr = np.eye(n_feat, dtype=np.float64)
    pvals = np.zeros((n_feat, n_feat), dtype=np.float64)
    high_pairs: list[dict[str, Any]] = []

    for i in range(n_feat):
        xi = work[col_order[i]].to_numpy(dtype=np.float64)
        for j in range(i + 1, n_feat):
            xj = work[col_order[j]].to_numpy(dtype=np.float64)
            mask = np.isfinite(xi) & np.isfinite(xj)
            if mask.sum() >= 3 and np.std(xi[mask]) > 0 and np.std(xj[mask]) > 0:
                r, p = stats.pearsonr(xi[mask], xj[mask])
                r_val, p_val = float(r), float(p)
            else:
                r_val, p_val = 0.0, 1.0
            corr[i, j] = corr[j, i] = r_val
            pvals[i, j] = pvals[j, i] = p_val
            if abs(r_val) >= collinearity_threshold:
                high_pairs.append(
                    {
                        "factor_a": col_order[i],
                        "label_a": labels[i],
                        "factor_b": col_order[j],
                        "label_b": labels[j],
                        "r": round(r_val, 4),
                        "p_value": round(p_val, 6),
                    }
                )

    high_pairs.sort(key=lambda item: abs(item["r"]), reverse=True)
    off_diag = np.abs(corr - np.eye(n_feat))
    max_abs_r = float(off_diag.max()) if n_feat > 1 else 0.0

    # Render heatmap
    figures_dir = output_root / "figures"
    figures_dir.mkdir(parents=True, exist_ok=True)
    fig_path = Path(output_figure) if output_figure else (figures_dir / "05_pearson_correlation.png")
    if n_feat >= 2:
        _plot_pearson_heatmap(corr, pvals, labels, fig_path)

    reports_dir = output_root / "reports"
    reports_dir.mkdir(parents=True, exist_ok=True)
    result = {
        "status": "success",
        "factors": col_order,
        "labels": labels,
        "matrix": [[round(float(v), 4) for v in row] for row in corr],
        "p_values": [[round(float(v), 6) for v in row] for row in pvals],
        "collinearity_threshold": collinearity_threshold,
        "max_abs_r": round(max_abs_r, 4),
        "high_correlation_pairs": high_pairs,
        "passes_collinearity_check": len(high_pairs) == 0,
        "figure_path": str(fig_path) if fig_path.is_file() else None,
    }
    json_path = reports_dir / "pearson_correlation.json"
    json_path.write_text(json.dumps(result, ensure_ascii=False, indent=2), encoding="utf-8")
    result["json_path"] = str(json_path)
    return result


def _plot_pearson_heatmap(
    corr: np.ndarray,
    pvals: np.ndarray,
    labels: list[str],
    output_path: Path,
) -> None:
    _set_plot_style()
    n = len(labels)
    fig_size = max(6.8, min(11.5, 0.62 * n + 2.4))
    fig, ax = plt.subplots(figsize=(fig_size, fig_size * 0.88))

    # Mask strict upper triangle for clean academic publication appearance
    masked = np.ma.masked_where(np.triu(np.ones_like(corr, dtype=bool), k=1), corr)
    cmap = plt.get_cmap("RdBu_r").with_extremes(bad="#f8fafc")

    im = ax.imshow(masked, cmap=cmap, vmin=-1.0, vmax=1.0, aspect="equal")
    cbar = fig.colorbar(im, ax=ax, fraction=0.042, pad=0.03)
    cbar.set_label("Pearson 相关系数 (r)", fontsize=10)
    cbar.ax.tick_params(labelsize=9)

    ax.set_xticks(np.arange(n))
    ax.set_yticks(np.arange(n))
    ax.set_xticklabels(labels, rotation=40, ha="right", fontsize=9.5)
    ax.set_yticklabels(labels, fontsize=9.5)

    # Annotate lower triangle + diagonal
    font_sz = 8.5 if n <= 12 else 7.2
    for i in range(n):
        for j in range(i + 1):
            val = corr[i, j]
            text_color = "white" if abs(val) >= 0.58 else "#0f172a"
            sig = ""
            if i != j:
                if pvals[i, j] < 0.01:
                    sig = "**"
                elif pvals[i, j] < 0.05:
                    sig = "*"
            ax.text(
                j,
                i,
                f"{val:.2f}{sig}",
                ha="center",
                va="center",
                color=text_color,
                fontsize=font_sz,
                fontweight="bold" if i == j or abs(val) >= 0.7 else "normal",
            )

    ax.set_title("评价因子 Pearson 相关性检验热力图（* p<0.05，** p<0.01）", fontsize=12.5, pad=12)
    ax.spines["top"].set_visible(False)
    ax.spines["right"].set_visible(False)
    ax.set_xticks(np.arange(-0.5, n, 1), minor=True)
    ax.set_yticks(np.arange(-0.5, n, 1), minor=True)
    ax.grid(which="minor", color="white", linestyle="-", linewidth=1.2)
    ax.tick_params(which="minor", bottom=False, left=False)

    fig.tight_layout()
    fig.savefig(output_path, dpi=200, bbox_inches="tight")
    plt.close(fig)


# ---------------------------------------------------------------------------
# 3. SHAP Explainability (Native shap OR Built-in Exact Tree-Path / Linear / MC)
# ---------------------------------------------------------------------------

def _tree_path_shap_contributions(
    tree_estimator: Any,
    X: np.ndarray,
) -> tuple[np.ndarray, float]:
    """Compute exact root-to-leaf path probability contributions for one sklearn tree.

    Satisfies exact efficiency: ``bias + sum_j contrib[i, j] == proba_pos[i]``.
    """
    tree = tree_estimator.tree_
    values = tree.value[:, 0, :]
    row_sums = values.sum(axis=1, keepdims=True)
    row_sums = np.where(row_sums == 0, 1.0, row_sums)
    pos_prob = (values[:, 1] / row_sums[:, 0]) if values.shape[1] >= 2 else values[:, 0]

    feature_idx = tree.feature
    n_samples, n_features = X.shape
    contrib = np.zeros((n_samples, n_features), dtype=np.float64)
    base_val = float(pos_prob[0])

    indicator = tree_estimator.decision_path(X)
    indptr = indicator.indptr
    indices = indicator.indices

    for i in range(n_samples):
        nodes = indices[indptr[i] : indptr[i + 1]]
        for k in range(len(nodes) - 1):
            parent = int(nodes[k])
            child = int(nodes[k + 1])
            feat = int(feature_idx[parent])
            if feat >= 0:
                contrib[i, feat] += pos_prob[child] - pos_prob[parent]

    return contrib, base_val


def _compute_shap_matrix(
    model: Any,
    X_df: pd.DataFrame,
    *,
    seed: int = 42,
) -> tuple[np.ndarray, float, str]:
    """Compute (n_samples, n_features) Shapley values for positive class probability."""
    n_samples, n_features = X_df.shape
    X_np = X_df.to_numpy(dtype=np.float64)

    # 1. Use official `shap` package if installed
    try:
        import shap  # type: ignore

        if hasattr(model, "estimators_") and hasattr(model, "predict_proba"):
            explainer = shap.TreeExplainer(model)
            sv = explainer.shap_values(X_df)
            if isinstance(sv, list):
                sv_arr = np.asarray(sv[1], dtype=np.float64)
                base = float(explainer.expected_value[1])
            elif np.ndim(sv) == 3:
                sv_arr = np.asarray(sv[:, :, 1], dtype=np.float64)
                ev = np.asarray(explainer.expected_value).ravel()
                base = float(ev[1] if ev.size > 1 else ev[0])
            else:
                sv_arr = np.asarray(sv, dtype=np.float64)
                base = float(np.asarray(explainer.expected_value).ravel()[0])
            return sv_arr, base, "shap_tree_explainer"
    except Exception:
        pass

    # 2. Exact built-in tree-path attribution for RandomForest / ExtraTrees
    if hasattr(model, "estimators_") and isinstance(getattr(model, "estimators_"), list):
        estimators = model.estimators_
        if estimators and hasattr(estimators[0], "tree_"):
            total_contrib = np.zeros((n_samples, n_features), dtype=np.float64)
            total_bias = 0.0
            for est in estimators:
                c, b = _tree_path_shap_contributions(est, X_np)
                total_contrib += c
                total_bias += b
            inv = 1.0 / len(estimators)
            return total_contrib * inv, total_bias * inv, "exact_tree_path_shap"

    # 3. Exact linear Shapley for sklearn Pipeline(..., LogisticRegression)
    if hasattr(model, "named_steps") and "classifier" in model.named_steps:
        clf = model.named_steps["classifier"]
        prep = model.named_steps.get("preprocess")
        if hasattr(clf, "coef_") and prep is not None:
            Xt = np.asarray(prep.transform(X_df), dtype=np.float64)
            coef = np.asarray(clf.coef_, dtype=np.float64).ravel()
            mean_Xt = Xt.mean(axis=0, keepdims=True)
            # Log-odds exact linear Shapley per transformed column
            trans_shap = (Xt - mean_Xt) * coef[None, :]
            # Map transformed columns back to source columns
            out = np.zeros((n_samples, n_features), dtype=np.float64)
            out_names = (
                list(prep.get_feature_names_out())
                if hasattr(prep, "get_feature_names_out")
                else list(X_df.columns)
            )
            col_to_idx = {c: idx for idx, c in enumerate(X_df.columns)}
            for j, tname in enumerate(out_names):
                matched = None
                if tname in col_to_idx:
                    matched = col_to_idx[tname]
                else:
                    for c, idx in col_to_idx.items():
                        if tname.startswith(f"{c}_") or tname.endswith(f"__{c}") or f"__{c}_" in tname:
                            matched = idx
                            break
                if matched is not None:
                    out[:, matched] += trans_shap[:, j]
            base = float(clf.intercept_[0] + float(mean_Xt @ coef))
            return out, base, "exact_linear_shap"

    # 4. General antithetic Monte-Carlo permutation Shapley (MLP / custom models)
    rng = np.random.default_rng(seed)
    n_perm = 24
    bg_size = min(40, n_samples)
    bg_idx = rng.choice(n_samples, size=bg_size, replace=False)
    bg = X_df.iloc[bg_idx].to_numpy(dtype=np.float64)

    def _predict_pos(arr: np.ndarray) -> np.ndarray:
        frame = pd.DataFrame(arr, columns=X_df.columns)
        if hasattr(model, "predict_proba"):
            return np.asarray(model.predict_proba(frame)[:, 1], dtype=np.float64)
        return np.asarray(model.predict(frame), dtype=np.float64)

    base_val = float(_predict_pos(bg).mean())
    shap_vals = np.zeros((n_samples, n_features), dtype=np.float64)
    col_means = bg.mean(axis=0)

    for _ in range(n_perm):
        perm = rng.permutation(n_features)
        cur = np.tile(col_means, (n_samples, 1))
        prev_pred = _predict_pos(cur)
        for feat_idx in perm:
            cur[:, feat_idx] = X_np[:, feat_idx]
            new_pred = _predict_pos(cur)
            shap_vals[:, feat_idx] += new_pred - prev_pred
            prev_pred = new_pred
    shap_vals /= n_perm
    return shap_vals, base_val, "permutation_shap"


def compute_shap_analysis(
    output_root: str | Path,
    *,
    max_samples: int = 300,
    seed: int = 42,
    output_figure: str | Path | None = None,
) -> dict[str, Any]:
    """Compute SHAP explainability values and plot global importance + beeswarm figure."""
    output_root = Path(output_root)
    artifact_path = output_root / "model" / "model_artifact.joblib"
    samples_path = output_root / "samples" / "model_samples.csv"
    if not artifact_path.is_file() or not samples_path.is_file():
        raise FileNotFoundError("缺少模型工件或样本文件，无法执行 SHAP 分析")

    artifact = joblib.load(artifact_path)
    model = artifact["model"]
    feature_columns: list[str] = list(artifact["feature_columns"])
    feature_labels: dict[str, str] = dict(artifact.get("feature_labels") or {})

    df = pd.read_csv(samples_path)
    if len(df) > max_samples:
        # Stratified subsample preserving positive/negative balance
        pos = df[df["label"] == 1]
        neg = df[df["label"] == 0]
        n_pos = min(len(pos), max_samples // 2)
        n_neg = min(len(neg), max_samples - n_pos)
        df_sub = pd.concat(
            [
                pos.sample(n=n_pos, random_state=seed),
                neg.sample(n=n_neg, random_state=seed),
            ],
            ignore_index=True,
        )
    else:
        df_sub = df.reset_index(drop=True)

    X_df = df_sub[feature_columns].copy()
    raw_shap, base_value, method_name = _compute_shap_matrix(model, X_df, seed=seed)

    # Aggregate aspect_sin/aspect_cos/aspect_flat into a single "aspect" row
    agg_names: list[str] = []
    agg_shap_cols: list[np.ndarray] = []
    agg_val_cols: list[np.ndarray] = []
    aspect_indices = [i for i, c in enumerate(feature_columns) if c.startswith("aspect")]

    aspect_done = False
    for i, col in enumerate(feature_columns):
        if col.startswith("aspect"):
            if not aspect_done:
                agg_names.append("aspect")
                agg_shap_cols.append(raw_shap[:, aspect_indices].sum(axis=1))
                if {"aspect_sin", "aspect_cos"}.issubset(X_df.columns):
                    deg = np.mod(np.degrees(np.arctan2(X_df["aspect_sin"], X_df["aspect_cos"])), 360.0)
                    agg_val_cols.append(deg.to_numpy(dtype=np.float64))
                else:
                    agg_val_cols.append(X_df[col].to_numpy(dtype=np.float64))
                aspect_done = True
        else:
            agg_names.append(col)
            agg_shap_cols.append(raw_shap[:, i])
            agg_val_cols.append(X_df[col].to_numpy(dtype=np.float64))

    shap_mat = np.column_stack(agg_shap_cols)
    val_mat = np.column_stack(agg_val_cols)
    display_labels = [_display_label(c, feature_labels) for c in agg_names]

    mean_abs = np.mean(np.abs(shap_mat), axis=0)
    order = np.argsort(-mean_abs)

    rankings: list[dict[str, Any]] = []
    total_abs = float(mean_abs.sum()) or 1.0
    for rank, idx in enumerate(order, start=1):
        sv = shap_mat[:, idx]
        fv = val_mat[:, idx]
        mask = np.isfinite(sv) & np.isfinite(fv)
        if mask.sum() >= 3 and np.std(sv[mask]) > 0 and np.std(fv[mask]) > 0:
            dir_r = float(np.corrcoef(fv[mask], sv[mask])[0, 1])
        else:
            dir_r = 0.0
        direction = "正相关促进" if dir_r > 0.1 else ("负相关抑制" if dir_r < -0.1 else "非线性交互")
        rankings.append(
            {
                "rank": rank,
                "factor": agg_names[idx],
                "label": display_labels[idx],
                "mean_abs_shap": round(float(mean_abs[idx]), 5),
                "share_pct": round(float(mean_abs[idx] / total_abs * 100.0), 2),
                "direction_corr": round(dir_r, 3),
                "direction": direction,
            }
        )

    figures_dir = output_root / "figures"
    figures_dir.mkdir(parents=True, exist_ok=True)
    fig_path = Path(output_figure) if output_figure else (figures_dir / "06_shap_summary.png")
    _plot_shap_summary(
        shap_mat[:, order],
        val_mat[:, order],
        [display_labels[i] for i in order],
        mean_abs[order],
        fig_path,
    )

    reports_dir = output_root / "reports"
    reports_dir.mkdir(parents=True, exist_ok=True)
    result = {
        "status": "success",
        "method": method_name,
        "model_id": artifact.get("model_id", "unknown"),
        "sample_size": int(len(df_sub)),
        "base_value": round(float(base_value), 5),
        "rankings": rankings,
        "figure_path": str(fig_path),
    }
    json_path = reports_dir / "shap_summary.json"
    json_path.write_text(json.dumps(result, ensure_ascii=False, indent=2), encoding="utf-8")
    result["json_path"] = str(json_path)
    return result


def _plot_shap_summary(
    shap_sorted: np.ndarray,
    val_sorted: np.ndarray,
    labels_sorted: list[str],
    mean_abs_sorted: np.ndarray,
    output_path: Path,
    max_display: int = 12,
) -> None:
    _set_plot_style()
    k = min(max_display, len(labels_sorted))
    shap_k = shap_sorted[:, :k]
    val_k = val_sorted[:, :k]
    labels_k = labels_sorted[:k]
    mean_k = mean_abs_sorted[:k]

    fig_h = max(4.6, 0.44 * k + 1.4)
    fig, (ax_bar, ax_bee) = plt.subplots(
        1,
        2,
        figsize=(11.2, fig_h),
        gridspec_kw={"width_ratios": [1.0, 1.45], "wspace": 0.14},
        sharey=True,
    )

    y_pos = np.arange(k)[::-1]  # Most important at top

    # Left panel: Global mean(|SHAP|) bar chart
    bars = ax_bar.barh(y_pos, mean_k, color="#2563eb", alpha=0.86, height=0.62, edgecolor="none")
    ax_bar.set_yticks(y_pos)
    ax_bar.set_yticklabels(labels_k, fontsize=10)
    ax_bar.set_xlabel("平均绝对贡献 mean(|SHAP|)", fontsize=10)
    ax_bar.set_title("(a) 评价因子全局重要度排序", fontsize=11.5, pad=10)
    ax_bar.grid(axis="x", linestyle="--", alpha=0.45)
    ax_bar.set_axisbelow(True)
    ax_bar.spines["top"].set_visible(False)
    ax_bar.spines["right"].set_visible(False)

    xmax = float(mean_k.max()) if k > 0 else 1.0
    ax_bar.set_xlim(0, xmax * 1.24 if xmax > 0 else 1.0)
    for bar, val in zip(bars, mean_k, strict=True):
        ax_bar.text(
            val + xmax * 0.02,
            bar.get_y() + bar.get_height() / 2.0,
            f"{val:.4f}",
            va="center",
            ha="left",
            fontsize=8.5,
            color="#1e293b",
        )

    # Right panel: SHAP Beeswarm scatter plot
    cmap = plt.get_cmap("coolwarm")
    rng = np.random.default_rng(42)
    ax_bee.axvline(0.0, color="#475569", linestyle="--", linewidth=1.0, zorder=1)

    for j in range(k):
        sv = shap_k[:, j]
        fv = val_k[:, j]
        # Robust 5-95 percentile normalization for vivid visual contrast
        lo, hi = np.nanpercentile(fv, [5, 95])
        if hi <= lo:
            norm_v = np.full_like(fv, 0.5)
        else:
            norm_v = np.clip((fv - lo) / (hi - lo), 0.0, 1.0)

        # Density-aware vertical jitter around y_pos[j]
        jitter = rng.normal(0.0, 0.12, size=sv.size)
        jitter = np.clip(jitter, -0.28, 0.28)
        ax_bee.scatter(
            sv,
            y_pos[j] + jitter,
            c=norm_v,
            cmap=cmap,
            vmin=0.0,
            vmax=1.0,
            s=14,
            alpha=0.72,
            edgecolors="none",
            zorder=2,
        )

    ax_bee.set_xlabel("SHAP 值（对滑坡发生概率的边际影响）", fontsize=10)
    ax_bee.set_title("(b) 样本级 SHAP 蜂群归因分布", fontsize=11.5, pad=10)
    ax_bee.grid(axis="x", linestyle="--", alpha=0.45)
    ax_bee.set_axisbelow(True)
    ax_bee.spines["top"].set_visible(False)
    ax_bee.spines["right"].set_visible(False)

    sm = ScalarMappable(norm=Normalize(0.0, 1.0), cmap=cmap)
    sm.set_array([])
    cbar = fig.colorbar(sm, ax=ax_bee, fraction=0.036, pad=0.03)
    cbar.set_ticks([0.05, 0.95])
    cbar.set_ticklabels(["低值", "高值"])
    cbar.set_label("因子取值水平", fontsize=9.5)

    fig.subplots_adjust(left=0.14, right=0.93, top=0.90, bottom=0.13)
    fig.savefig(output_path, dpi=200, bbox_inches="tight")
    plt.close(fig)


# ---------------------------------------------------------------------------
# 4. Five-level Susceptibility Raster Frequency Ratio (Table 6)
# ---------------------------------------------------------------------------

def compute_susceptibility_raster_fr(
    output_root: str | Path,
    *,
    data_dir: str | Path | None = None,
) -> dict[str, Any]:
    """Compute Table 6: 5-level susceptibility raster statistics with landslide FR."""
    output_root = Path(output_root)
    manifest = _read_json(output_root / "workflow_manifest.json")
    pred_meta = _read_json(output_root / "prediction" / "prediction_metadata.json")
    cfg = manifest.get("config") or {}

    class_tif = output_root / "prediction" / "susceptibility_class.tif"
    if not class_tif.is_file():
        alt = pred_meta.get("outputs", {}).get("class_tif")
        if alt:
            class_tif = Path(alt)
    if not class_tif.is_file():
        raise FileNotFoundError(f"缺少易发性分级栅格：{class_tif}")

    resolved_data_dir = Path(data_dir) if data_dir is not None else (
        Path(cfg["data_dir"]) if cfg.get("data_dir") else None
    )
    label_tif = (resolved_data_dir / LABEL_FILE) if resolved_data_dir else None

    model_id = str(pred_meta.get("model_id") or cfg.get("model_name") or output_root.name)
    model_name = MODEL_LABELS.get(model_id, model_id)

    import rasterio

    _configure_rasterio_proj()
    zone_counts = {c: 0 for c in range(1, 6)}
    ls_counts = {c: 0 for c in range(1, 6)}
    pixel_area_m2 = 0.0

    with rasterio.open(class_tif) as csrc:
        tf = csrc.transform
        pixel_area_m2 = abs(tf.a * tf.e - tf.b * tf.d)
        has_label_raster = label_tif is not None and label_tif.is_file()
        if has_label_raster:
            with rasterio.open(label_tif) as lsrc:
                if lsrc.shape == csrc.shape:
                    for _, window in csrc.block_windows(1):
                        cls = csrc.read(1, window=window).astype(np.int32)
                        lab = lsrc.read(1, window=window)
                        valid_cls = (cls >= 1) & (cls <= 5)
                        for lv in range(1, 6):
                            m = valid_cls & (cls == lv)
                            zone_counts[lv] += int(m.sum())
                            ls_counts[lv] += int((m & (lab == 1)).sum())
                else:
                    has_label_raster = False

        if not has_label_raster:
            # Count zone pixels from raster and landslide hits from model_samples.csv
            for _, window in csrc.block_windows(1):
                cls = csrc.read(1, window=window).astype(np.int32)
                for lv in range(1, 6):
                    zone_counts[lv] += int((cls == lv).sum())
            samples_path = output_root / "samples" / "model_samples.csv"
            if samples_path.is_file():
                df = pd.read_csv(samples_path)
                pos = df[df["label"] == 1]
                cls_full = csrc.read(1)
                for r, col in zip(pos["row"].astype(int), pos["col"].astype(int)):
                    if 0 <= r < cls_full.shape[0] and 0 <= col < cls_full.shape[1]:
                        lv = int(cls_full[r, col])
                        if 1 <= lv <= 5:
                            ls_counts[lv] += 1

    total_zone = sum(zone_counts.values())
    total_ls = sum(ls_counts.values())
    rows: list[dict[str, Any]] = []
    frs: list[float] = []

    for lv in range(1, 6):
        z_px = zone_counts[lv]
        l_px = ls_counts[lv]
        z_pct = (z_px / total_zone * 100.0) if total_zone else 0.0
        l_pct = (l_px / total_ls * 100.0) if total_ls else 0.0
        fr = (l_pct / z_pct) if z_pct > 0 else 0.0
        frs.append(fr)
        rows.append(
            {
                "model_id": model_id,
                "model_name": model_name,
                "level": lv,
                "class_label": CLASS_LABELS[lv],
                "landslide_pixels": l_px,
                "landslide_pct": round(l_pct, 2),
                "zone_pixels": z_px,
                "zone_pct": round(z_pct, 2),
                "area_km2": round(z_px * pixel_area_m2 / 1_000_000.0, 3),
                "fr": round(fr, 3),
            }
        )

    is_monotonic = all(frs[i] <= frs[i + 1] for i in range(len(frs) - 1))
    high_very_high_ls_pct = round(rows[3]["landslide_pct"] + rows[4]["landslide_pct"], 2)
    high_very_high_zone_pct = round(rows[3]["zone_pct"] + rows[4]["zone_pct"], 2)

    reports_dir = output_root / "reports"
    reports_dir.mkdir(parents=True, exist_ok=True)
    result = {
        "status": "success",
        "model_id": model_id,
        "model_name": model_name,
        "total_zone_pixels": total_zone,
        "total_landslide_pixels": total_ls,
        "is_fr_monotonic": is_monotonic,
        "high_very_high_landslide_pct": high_very_high_ls_pct,
        "high_very_high_zone_pct": high_very_high_zone_pct,
        "rows": rows,
    }
    json_path = reports_dir / "susceptibility_raster_fr.json"
    json_path.write_text(json.dumps(result, ensure_ascii=False, indent=2), encoding="utf-8")

    csv_df = pd.DataFrame(
        [
            {
                "模型": r["model_name"],
                "易发性等级": r["class_label"],
                "滑坡栅格数": r["landslide_pixels"],
                "滑坡占比(%)": r["landslide_pct"],
                "分区栅格数": r["zone_pixels"],
                "分区占比(%)": r["zone_pct"],
                "频率比(FR)": r["fr"],
            }
            for r in rows
        ]
    )
    csv_path = reports_dir / "susceptibility_raster_fr.csv"
    csv_df.to_csv(csv_path, index=False, encoding="utf-8-sig")
    result["json_path"] = str(json_path)
    result["csv_path"] = str(csv_path)
    return result


# ---------------------------------------------------------------------------
# 5. Fast Exact DeLong Significance Test (Sun & Xu, 2014)
# ---------------------------------------------------------------------------

def _fast_delong_components(
    y_true: np.ndarray,
    scores: np.ndarray,
) -> tuple[float, np.ndarray, np.ndarray]:
    """Return (auc, V10_positive_placements, V01_negative_placements)."""
    y = np.asarray(y_true, dtype=np.int32)
    s = np.asarray(scores, dtype=np.float64)
    pos = s[y == 1]
    neg = s[y == 0]
    m, n = pos.size, neg.size
    if m == 0 or n == 0:
        raise ValueError("DeLong 检验要求同时包含正样本与负样本")

    # Midranks for positives, negatives, and combined array
    tx = stats.rankdata(pos, method="average")
    ty = stats.rankdata(neg, method="average")
    tz = stats.rankdata(np.concatenate([pos, neg]), method="average")

    v10 = (tz[:m] - tx) / n
    v01 = 1.0 - (tz[m:] - ty) / m
    auc = float(v10.mean())
    return auc, v10, v01


def delong_roc_test(
    y_true: np.ndarray,
    scores_a: np.ndarray,
    scores_b: np.ndarray,
) -> dict[str, Any]:
    """Two-sided correlated DeLong test comparing ROC-AUC of model A vs model B."""
    y = np.asarray(y_true, dtype=np.int32)
    sa = np.asarray(scores_a, dtype=np.float64)
    sb = np.asarray(scores_b, dtype=np.float64)
    if not (y.size == sa.size == sb.size):
        raise ValueError("DeLong 检验输入数组长度不一致")

    auc_a, v10_a, v01_a = _fast_delong_components(y, sa)
    auc_b, v10_b, v01_b = _fast_delong_components(y, sb)

    m = v10_a.size
    n = v01_a.size

    # Covariance matrices S10 (2x2) and S01 (2x2)
    s10 = np.cov(np.vstack([v10_a, v10_b]), ddof=1) if m > 1 else np.zeros((2, 2))
    s01 = np.cov(np.vstack([v01_a, v01_b]), ddof=1) if n > 1 else np.zeros((2, 2))
    cov = s10 / m + s01 / n

    diff = auc_a - auc_b
    var_diff = float(cov[0, 0] + cov[1, 1] - 2.0 * cov[0, 1])
    se_diff = math.sqrt(max(0.0, var_diff))

    if se_diff == 0.0:
        z_stat = 0.0
        p_val = 1.0
    else:
        z_stat = diff / se_diff
        p_val = float(2.0 * stats.norm.sf(abs(z_stat)))

    ci_low = diff - 1.959963984540054 * se_diff
    ci_high = diff + 1.959963984540054 * se_diff
    return {
        "auc_a": round(auc_a, 4),
        "auc_b": round(auc_b, 4),
        "auc_diff": round(diff, 4),
        "se_diff": round(se_diff, 5),
        "z_stat": round(z_stat, 4),
        "p_value": round(p_val, 6),
        "ci95_low": round(ci_low, 4),
        "ci95_high": round(ci_high, 4),
        "significant_005": p_val < 0.05,
        "significant_001": p_val < 0.01,
    }


def compute_delong_matrix(
    y_true: np.ndarray,
    model_scores: dict[str, np.ndarray],
) -> list[dict[str, Any]]:
    """Pairwise DeLong ROC-AUC significance tests across multiple models."""
    names = list(model_scores.keys())
    rows: list[dict[str, Any]] = []
    for i in range(len(names)):
        for j in range(i + 1, len(names)):
            ma, mb = names[i], names[j]
            res = delong_roc_test(y_true, model_scores[ma], model_scores[mb])
            rows.append(
                {
                    "model_a": ma,
                    "label_a": MODEL_LABELS.get(ma, ma),
                    "model_b": mb,
                    "label_b": MODEL_LABELS.get(mb, mb),
                    **res,
                }
            )
    return rows


# ---------------------------------------------------------------------------
# 6. Study Area Overview Map (Fig. 1) & High-Res Susceptibility Thematic Map
# ---------------------------------------------------------------------------

def _format_dms(deg: float, is_lon: bool) -> str:
    """Format decimal degree as ArcGIS-style DMS label e.g. 110°20'0\"E."""
    hemi = ("E" if deg >= 0 else "W") if is_lon else ("N" if deg >= 0 else "S")
    val = abs(float(deg))
    d = int(val)
    m_float = (val - d) * 60.0
    m = int(m_float)
    s = int(round((m_float - m) * 60.0))
    if s >= 60:
        s = 0
        m += 1
    if m >= 60:
        m = 0
        d += 1
    return f"{d}°{m}'{s}\"{hemi}"


def _compute_dms_ticks(
    left: float,
    right: float,
    bottom: float,
    top: float,
    crs: Any,
    *,
    target_x: int = 5,
    target_y: int = 4,
) -> tuple[list[float], list[str], list[float], list[str]]:
    """Compute clean DMS geographic tick positions along top and left borders."""
    from rasterio.warp import transform as warp_transform

    is_geo = bool(crs is None or getattr(crs, "is_geographic", False))
    try:
        if is_geo:
            lon_min, lon_max = left, right
            lat_min, lat_max = bottom, top
        else:
            xs = [left, right, left, right, 0.5 * (left + right)]
            ys = [bottom, bottom, top, top, 0.5 * (bottom + top)]
            lons, lats = warp_transform(crs, "EPSG:4326", xs, ys)
            lon_min, lon_max = min(lons), max(lons)
            lat_min, lat_max = min(lats), max(lats)

        cand_steps = [
            1 / 60, 2 / 60, 5 / 60, 10 / 60, 15 / 60,
            20 / 60, 30 / 60, 1.0, 2.0, 5.0,
        ]
        span_lon = max(1e-6, lon_max - lon_min)
        span_lat = max(1e-6, lat_max - lat_min)
        step_lon = min(cand_steps, key=lambda s: abs(span_lon / s - target_x))
        step_lat = min(cand_steps, key=lambda s: abs(span_lat / s - target_y))

        first_lon = math.ceil(lon_min / step_lon) * step_lon
        lon_vals = []
        v = first_lon
        while v <= lon_max + 1e-9:
            lon_vals.append(v)
            v += step_lon

        first_lat = math.ceil(lat_min / step_lat) * step_lat
        lat_vals = []
        v = first_lat
        while v <= lat_max + 1e-9:
            lat_vals.append(v)
            v += step_lat

        span_x = right - left
        span_y = top - bottom
        xticks, xlabels = [], []
        if lon_vals:
            if is_geo:
                tx = lon_vals
            else:
                tx, _ = warp_transform("EPSG:4326", crs, lon_vals, [lat_max] * len(lon_vals))
            for x_pos, lon_v in zip(tx, lon_vals):
                if left + 0.03 * span_x <= x_pos <= right - 0.03 * span_x:
                    xticks.append(float(x_pos))
                    xlabels.append(_format_dms(lon_v, True))

        yticks, ylabels = [], []
        if lat_vals:
            if is_geo:
                ty = lat_vals
            else:
                _, ty = warp_transform("EPSG:4326", crs, [lon_min] * len(lat_vals), lat_vals)
            for y_pos, lat_v in zip(ty, lat_vals):
                if bottom + 0.04 * span_y <= y_pos <= top - 0.04 * span_y:
                    yticks.append(float(y_pos))
                    ylabels.append(_format_dms(lat_v, False))

        return xticks, xlabels, yticks, ylabels
    except Exception:
        return [], [], [], []


def _draw_compass_rose(
    ax: Any,
    x0: float = 0.025,
    y0: float = 0.75,
    size: float = 0.20,
) -> None:
    """Draw a classic publication-grade ArcGIS 4-point compass rose (N/S/E/W)."""
    from matplotlib.patches import Circle, Polygon, Wedge

    iax = ax.inset_axes([x0, y0, size, size])
    iax.set_xlim(-1.55, 1.55)
    iax.set_ylim(-1.55, 1.55)
    iax.set_aspect("equal")
    iax.patch.set_alpha(0.0)
    iax.axis("off")

    r_tip = 0.96
    r_mid = 0.22
    arms = [
        ((0.0, r_tip), (-r_mid, r_mid), (r_mid, r_mid)),      # N
        ((r_tip, 0.0), (r_mid, r_mid), (r_mid, -r_mid)),      # E
        ((0.0, -r_tip), (r_mid, -r_mid), (-r_mid, -r_mid)),   # S
        ((-r_tip, 0.0), (-r_mid, -r_mid), (-r_mid, r_mid)),   # W
    ]
    for tip, left_s, right_s in arms:
        iax.add_patch(Polygon([(0, 0), tip, right_s], closed=True, facecolor="#111111", edgecolor="#111111", linewidth=0.75, zorder=3))
        iax.add_patch(Polygon([(0, 0), tip, left_s], closed=True, facecolor="white", edgecolor="#111111", linewidth=0.75, zorder=3))

    r_c = 0.34
    iax.add_patch(Circle((0, 0), r_c, facecolor="white", edgecolor="#111111", linewidth=0.9, zorder=4))
    iax.add_patch(Wedge((0, 0), r_c, 0, 90, facecolor="#111111", edgecolor="#111111", linewidth=0.5, zorder=5))
    iax.add_patch(Wedge((0, 0), r_c, 180, 270, facecolor="#111111", edgecolor="#111111", linewidth=0.5, zorder=5))
    iax.add_patch(Circle((0, 0), r_c, facecolor="none", edgecolor="#111111", linewidth=0.95, zorder=6))

    font_kw = dict(fontsize=9.2, fontweight="bold", color="#111111", family="serif", ha="center", va="center", zorder=7)
    iax.text(0.0, 1.24, "N", **font_kw)
    iax.text(0.0, -1.26, "S", **font_kw)
    iax.text(1.26, 0.0, "E", **font_kw)
    iax.text(-1.26, 0.0, "W", **font_kw)


def _draw_arcgis_scalebar(
    ax: Any,
    left: float,
    right: float,
    bottom: float,
    top: float,
    crs: Any,
    *,
    x_frac: float = 0.05,
    y_frac: float = 0.045,
) -> None:
    """Draw a clean ArcGIS-style U-bracket metric scale bar (0 — N Km)."""
    is_geo = bool(crs is None or getattr(crs, "is_geographic", False))
    span_x = right - left
    if is_geo:
        mid_lat = 0.5 * (bottom + top)
        span_m = span_x * 111_320.0 * max(0.2, math.cos(math.radians(mid_lat)))
    else:
        span_m = span_x

    nice_steps = [200, 500, 1000, 2000, 5000, 10000, 15000, 20000, 30000, 50000]
    bar_m = min(nice_steps, key=lambda s: abs(s - span_m * 0.22))
    bar_frac = max(0.08, min(0.32, bar_m / max(1.0, span_m)))
    right_lbl = f"{bar_m // 1000} Km" if bar_m >= 1000 else f"{bar_m} m"

    x0 = x_frac
    x1 = x_frac + bar_frac
    xm = 0.5 * (x0 + x1)
    th = 0.015
    line_kw = dict(transform=ax.transAxes, color="#111111", lw=1.25, solid_capstyle="butt", zorder=7)
    ax.plot([x0, x1], [y_frac, y_frac], **line_kw)
    ax.plot([x0, x0], [y_frac, y_frac + th], **line_kw)
    ax.plot([xm, xm], [y_frac, y_frac + th * 0.65], **line_kw)
    ax.plot([x1, x1], [y_frac, y_frac + th], **line_kw)

    txt_kw = dict(transform=ax.transAxes, fontsize=9.2, fontweight="bold", color="#111111", family="serif", va="bottom", zorder=7)
    ax.text(x0, y_frac + th + 0.008, "0", ha="center", **txt_kw)
    ax.text(x1, y_frac + th + 0.008, right_lbl, ha="center", **txt_kw)


def _detect_water_mask(
    data_dir: Path | None,
    target_shape: tuple[int, int],
    valid_mask: np.ndarray,
    dem: np.ndarray | None,
) -> np.ndarray | None:
    """Detect river/reservoir water class (e.g. Yangtze/Three Gorges in land_use==1)."""
    if data_dir is None:
        return None
    lu_tif = data_dir / "land_use.tif"
    if not lu_tif.is_file():
        return None
    try:
        import rasterio

        with rasterio.open(lu_tif) as lsrc:
            if lsrc.shape != target_shape:
                return None
            lu = lsrc.read(1)
        water = valid_mask & (lu == 1)
        n_valid = int(valid_mask.sum())
        n_water = int(water.sum())
        if n_valid == 0:
            return None
        frac = n_water / n_valid
        if not (0.003 <= frac <= 0.14):
            return None
        if dem is not None:
            fin_dem = dem[valid_mask & np.isfinite(dem)]
            w_dem = dem[water & np.isfinite(dem)]
            if fin_dem.size > 0 and w_dem.size > 0:
                if float(np.median(w_dem)) > float(np.percentile(fin_dem, 25)):
                    return None
        return water
    except Exception:
        return None


def _tight_padded_window(
    valid_mask: np.ndarray,
    bounds: Any,
    pad_x: float = 0.07,
    pad_y: float = 0.08,
    extra_bottom: float = 0.05,
) -> tuple[float, float, float, float]:
    """Compute tight padded map view around valid study pixels."""
    h, w = valid_mask.shape
    rows, cols = np.nonzero(valid_mask)
    if rows.size == 0:
        return float(bounds.left), float(bounds.right), float(bounds.bottom), float(bounds.top)
    r0, r1 = int(rows.min()), int(rows.max())
    c0, c1 = int(cols.min()), int(cols.max())
    dx = (bounds.right - bounds.left) / max(1, w)
    dy = (bounds.top - bounds.bottom) / max(1, h)
    x_min = bounds.left + c0 * dx
    x_max = bounds.left + (c1 + 1) * dx
    y_max = bounds.top - r0 * dy
    y_min = bounds.top - (r1 + 1) * dy
    sx = max(1e-6, x_max - x_min)
    sy = max(1e-6, y_max - y_min)
    return (
        x_min - pad_x * sx,
        x_max + pad_x * sx,
        y_min - (pad_y + extra_bottom) * sy,
        y_max + pad_y * sy,
    )


def _draw_study_boundary(
    ax: Any,
    valid_mask: np.ndarray,
    extent: list[float],
) -> None:
    """Draw a crisp black outer boundary around the study area mask."""
    from scipy.ndimage import binary_closing, binary_fill_holes

    h, w = valid_mask.shape
    step = max(1, max(h, w) // 650)
    sub = valid_mask[::step, ::step]
    filled = binary_fill_holes(binary_closing(sub, iterations=1))
    sh, sw = filled.shape
    xs = np.linspace(extent[0], extent[1], sw)
    ys = np.linspace(extent[3], extent[2], sh)
    ax.contour(xs, ys, filled.astype(np.float32), levels=[0.5], colors="#111111", linewidths=1.35, zorder=5)


def _apply_arcgis_frame(
    ax: Any,
    vleft: float,
    vright: float,
    vbottom: float,
    vtop: float,
    crs: Any,
) -> None:
    """Style axes with ArcGIS publication black border and top/left DMS labels."""
    ax.set_xlim(vleft, vright)
    ax.set_ylim(vbottom, vtop)
    ax.set_facecolor("white")
    for side in ("top", "bottom", "left", "right"):
        ax.spines[side].set_visible(True)
        ax.spines[side].set_color("#111111")
        ax.spines[side].set_linewidth(1.2)

    xticks, xlabels, yticks, ylabels = _compute_dms_ticks(vleft, vright, vbottom, vtop, crs)
    if xticks:
        ax.set_xticks(xticks)
        ax.set_xticklabels(xlabels, fontsize=8.8, fontweight="bold", family="serif", color="#111111")
    if yticks:
        ax.set_yticks(yticks)
        ax.set_yticklabels(ylabels, fontsize=8.8, fontweight="bold", family="serif", color="#111111", rotation=90, va="center")

    ax.xaxis.tick_top()
    ax.yaxis.tick_left()
    ax.tick_params(
        axis="both",
        which="major",
        direction="in",
        length=4.2,
        width=1.05,
        color="#111111",
        top=True,
        left=True,
        bottom=False,
        right=False,
        labeltop=True,
        labelleft=True,
        labelbottom=False,
        labelright=False,
        pad=4.5,
    )
    ax.grid(False)


def plot_study_area_overview_map(
    output_root: str | Path,
    *,
    data_dir: str | Path | None = None,
    output_figure: str | Path | None = None,
) -> dict[str, Any]:
    """Render Fig. 1 study area topography & landslide distribution in ArcGIS publication style."""
    import rasterio
    from matplotlib.colors import LightSource
    from matplotlib.lines import Line2D
    from matplotlib.patches import Patch

    output_root = Path(output_root)
    manifest = _read_json(output_root / "workflow_manifest.json")
    cfg = manifest.get("config") or {}
    resolved_data_dir = Path(data_dir) if data_dir is not None else (
        Path(cfg["data_dir"]) if cfg.get("data_dir") else None
    )
    elev_tif = (resolved_data_dir / "elevation.tif") if resolved_data_dir else None
    label_tif = (resolved_data_dir / LABEL_FILE) if resolved_data_dir else None
    if elev_tif is None or not elev_tif.is_file():
        return {"status": "skipped", "reason": "missing elevation.tif"}

    _configure_rasterio_proj()
    _set_plot_style()

    with rasterio.open(elev_tif) as src:
        dem = src.read(1).astype(np.float64)
        if src.nodata is not None:
            dem[dem == src.nodata] = np.nan
        bounds = src.bounds
        crs = src.crs
        tf = src.transform
        height, width = dem.shape

    valid_mask = np.isfinite(dem)
    finite = dem[valid_mask]
    if finite.size == 0:
        return {"status": "skipped", "reason": "empty elevation raster"}

    extent = [bounds.left, bounds.right, bounds.bottom, bounds.top]
    med = float(np.nanmedian(dem))
    dem_filled = np.where(valid_mask, dem, med)
    ls = LightSource(azdeg=315, altdeg=45)
    hillshade = ls.hillshade(dem_filled, vert_exag=1.6)

    vmin, vmax = float(np.percentile(finite, 1)), float(np.percentile(finite, 99))
    norm_dem = np.clip((dem_filled - vmin) / max(1e-6, vmax - vmin), 0.0, 1.0)
    cmap_terrain = plt.get_cmap("terrain")
    rgba = cmap_terrain(norm_dem)
    shade = 0.78 + 0.28 * hillshade
    rgba[..., :3] = np.clip(rgba[..., :3] * shade[..., None], 0.0, 1.0)
    rgba[..., 3] = np.where(valid_mask, 1.0, 0.0)

    water_mask = _detect_water_mask(resolved_data_dir, (height, width), valid_mask, dem)
    if water_mask is not None:
        rgba[water_mask, 0] = 0.16
        rgba[water_mask, 1] = 0.71
        rgba[water_mask, 2] = 0.96
        rgba[water_mask, 3] = 1.0

    ls_mask = None
    ls_xs, ls_ys = np.array([]), np.array([])
    if label_tif is not None and label_tif.is_file():
        try:
            with rasterio.open(label_tif) as lsrc:
                if lsrc.shape == (height, width):
                    lab = lsrc.read(1)
                    rows, cols = np.nonzero((lab == 1) & valid_mask)
                    if rows.size > 0:
                        if rows.size > 2500:
                            ls_mask = (lab == 1) & valid_mask
                        else:
                            xs, ys = rasterio.transform.xy(tf, rows, cols, offset="center")
                            ls_xs, ls_ys = np.asarray(xs), np.asarray(ys)
        except Exception:
            pass

    if ls_mask is not None:
        rgba[ls_mask, 0] = 0.89
        rgba[ls_mask, 1] = 0.14
        rgba[ls_mask, 2] = 0.14
        rgba[ls_mask, 3] = 0.95

    vleft, vright, vbottom, vtop = _tight_padded_window(valid_mask, bounds, pad_x=0.07, pad_y=0.06, extra_bottom=0.11)
    aspect_ratio = (vright - vleft) / max(1e-9, vtop - vbottom)
    fig_w = 8.4
    fig_h = max(5.2, min(7.6, fig_w / max(0.85, min(1.8, aspect_ratio))))
    fig, ax = plt.subplots(figsize=(fig_w, fig_h), facecolor="white")

    ax.imshow(rgba, extent=extent, origin="upper", interpolation="bilinear", zorder=2)
    _draw_study_boundary(ax, valid_mask, extent)

    if ls_xs.size > 0:
        ax.scatter(
            ls_xs,
            ls_ys,
            s=12,
            c="#e11d1d",
            marker="o",
            alpha=0.88,
            edgecolors="white",
            linewidths=0.35,
            zorder=6,
        )

    _apply_arcgis_frame(ax, vleft, vright, vbottom, vtop, crs)
    _draw_compass_rose(ax, x0=0.02, y0=0.73, size=0.22)
    _draw_arcgis_scalebar(ax, vleft, vright, vbottom, vtop, crs, x_frac=0.05, y_frac=0.042)

    sm = plt.cm.ScalarMappable(cmap=cmap_terrain, norm=plt.Normalize(vmin=float(finite.min()), vmax=float(finite.max())))
    sm.set_array([])
    cax = ax.inset_axes([0.75, 0.89, 0.21, 0.026])
    cbar = fig.colorbar(sm, cax=cax, orientation="horizontal")
    cbar.set_ticks([float(finite.min()), float(finite.max())])
    cbar.set_ticklabels([f"{finite.min():.0f} m", f"{finite.max():.0f} m"])
    cbar.ax.tick_params(labelsize=7.8, length=2.5, pad=2, color="#111111")
    cbar.outline.set_edgecolor("#111111")
    cbar.outline.set_linewidth(0.7)
    cax.set_title("高程 (m)", fontsize=8.5, fontweight="bold", color="#111111", pad=3)

    handles = [Patch(facecolor="white", edgecolor="#111111", linewidth=1.1, label="研究区范围")]
    if water_mask is not None:
        handles.append(Patch(facecolor="#29b6f6", edgecolor="#0284c7", linewidth=0.6, label="水系"))
    if ls_mask is not None or ls_xs.size > 0:
        handles.append(
            Patch(facecolor="#e32424", edgecolor="#991b1b", linewidth=0.6, label="历史滑坡")
            if ls_mask is not None
            else Line2D([0], [0], marker="o", color="w", markerfacecolor="#e11d1d", markeredgecolor="white", markersize=6.5, label="历史滑坡")
        )
    ax.legend(
        handles=handles,
        loc="lower right",
        bbox_to_anchor=(0.985, 0.018),
        ncol=1 if len(handles) <= 2 else 2,
        frameon=False,
        fontsize=8.8,
        handlelength=1.6,
        handleheight=0.95,
        columnspacing=0.9,
        labelspacing=0.35,
    )

    figures_dir = output_root / "figures"
    figures_dir.mkdir(parents=True, exist_ok=True)
    fig_path = Path(output_figure) if output_figure else (figures_dir / "00_study_area_overview.png")
    fig.savefig(fig_path, dpi=240, bbox_inches="tight", facecolor="white")
    plt.close(fig)
    return {"status": "success", "figure_path": str(fig_path)}


def plot_susceptibility_thematic_map(
    output_root: str | Path,
    *,
    data_dir: str | Path | None = None,
    output_figure: str | Path | None = None,
    class_tif_path: str | Path | None = None,
    model_id: str | None = None,
    title: str | None = None,
) -> dict[str, Any]:
    """Render a publication-grade ArcGIS-style 5-level landslide susceptibility thematic map."""
    import rasterio
    from matplotlib.colors import LightSource, to_rgb
    from matplotlib.patches import Patch

    output_root = Path(output_root)
    manifest = _read_json(output_root / "workflow_manifest.json")
    pred_meta = _read_json(output_root / "prediction" / "prediction_metadata.json")
    cfg = manifest.get("config") or {}

    class_tif = Path(class_tif_path) if class_tif_path is not None else (output_root / "prediction" / "susceptibility_class.tif")
    if not class_tif.is_file():
        return {"status": "skipped", "reason": f"missing {class_tif.name}"}

    resolved_data_dir = Path(data_dir) if data_dir is not None else (
        Path(cfg["data_dir"]) if cfg.get("data_dir") else None
    )
    elev_tif = (resolved_data_dir / "elevation.tif") if resolved_data_dir else None

    _configure_rasterio_proj()
    _set_plot_style()

    with rasterio.open(class_tif) as src:
        cls = src.read(1).astype(np.float32)
        bounds = src.bounds
        crs = src.crs
        height, width = cls.shape

    valid_mask = np.isfinite(cls) & (cls >= 1) & (cls <= 5)
    extent = [bounds.left, bounds.right, bounds.bottom, bounds.top]

    dem = None
    hillshade = None
    if elev_tif is not None and elev_tif.is_file():
        try:
            with rasterio.open(elev_tif) as esrc:
                if esrc.shape == (height, width):
                    dem = esrc.read(1).astype(np.float64)
                    if esrc.nodata is not None:
                        dem[dem == esrc.nodata] = np.nan
                    med = float(np.nanmedian(dem)) if np.isfinite(dem).any() else 0.0
                    dem_filled = np.where(np.isfinite(dem), dem, med)
                    ls = LightSource(azdeg=315, altdeg=45)
                    hillshade = ls.hillshade(dem_filled, vert_exag=1.6)
        except Exception:
            hillshade = None

    palette = ["#5CB346", "#A6D953", "#FFF24D", "#FA9B3D", "#F24438"]
    short_labels = ["极低易发区", "低易发区", "中易发区", "高易发区", "极高易发区"]

    rgba = np.zeros((height, width, 4), dtype=np.float32)
    cls_int = np.round(np.where(valid_mask, cls, 0)).astype(np.int32)
    for k, hex_col in enumerate(palette, start=1):
        r_c, g_c, b_c = to_rgb(hex_col)
        m = cls_int == k
        rgba[m, 0] = r_c
        rgba[m, 1] = g_c
        rgba[m, 2] = b_c
        rgba[m, 3] = 1.0

    if hillshade is not None:
        shade = (0.78 + 0.28 * hillshade).astype(np.float32)
        rgba[..., :3] = np.clip(rgba[..., :3] * shade[..., None], 0.0, 1.0)

    water_mask = _detect_water_mask(resolved_data_dir, (height, width), valid_mask, dem)
    if water_mask is not None:
        rgba[water_mask, 0] = 0.16
        rgba[water_mask, 1] = 0.72
        rgba[water_mask, 2] = 0.96
        rgba[water_mask, 3] = 1.0

    vleft, vright, vbottom, vtop = _tight_padded_window(valid_mask, bounds, pad_x=0.07, pad_y=0.06, extra_bottom=0.14)
    aspect_ratio = (vright - vleft) / max(1e-9, vtop - vbottom)
    fig_w = 8.4
    fig_h = max(5.2, min(7.6, fig_w / max(0.85, min(1.8, aspect_ratio))))
    fig, ax = plt.subplots(figsize=(fig_w, fig_h), facecolor="white")

    ax.imshow(rgba, extent=extent, origin="upper", interpolation="nearest", zorder=2)
    _draw_study_boundary(ax, valid_mask, extent)
    _apply_arcgis_frame(ax, vleft, vright, vbottom, vtop, crs)
    _draw_compass_rose(ax, x0=0.02, y0=0.73, size=0.22)
    _draw_arcgis_scalebar(ax, vleft, vright, vbottom, vtop, crs, x_frac=0.05, y_frac=0.042)

    handles = [Patch(facecolor="white", edgecolor="#111111", linewidth=1.15, label="研究区范围")]
    if water_mask is not None:
        handles.append(Patch(facecolor="#29b6f6", edgecolor="#0284c7", linewidth=0.55, label="水系"))
    for i in range(5):
        handles.append(
            Patch(facecolor=palette[i], edgecolor="#475569", linewidth=0.55, label=short_labels[i])
        )
    ax.legend(
        handles=handles,
        loc="lower right",
        bbox_to_anchor=(0.988, 0.015),
        ncol=2,
        frameon=False,
        fontsize=9.0,
        handlelength=1.8,
        handleheight=1.0,
        columnspacing=1.2,
        labelspacing=0.38,
    )

    resolved_model_id = str(model_id or pred_meta.get("model_id") or cfg.get("model_name") or "random_forest")
    figures_dir = output_root / "figures"
    figures_dir.mkdir(parents=True, exist_ok=True)
    fig_path = Path(output_figure) if output_figure else (figures_dir / "07_susceptibility_thematic_map.png")
    fig.savefig(fig_path, dpi=240, bbox_inches="tight", facecolor="white")
    plt.close(fig)
    return {"status": "success", "figure_path": str(fig_path), "model_id": resolved_model_id}


# ---------------------------------------------------------------------------
# 7. Optional Resampling (SMOTE / Borderline-SMOTE / ADASYN) & Multi-Model CV
# ---------------------------------------------------------------------------

def apply_oversampling(
    X: pd.DataFrame,
    y: np.ndarray,
    method: str = "none",
    *,
    seed: int = 42,
    k_neighbors: int = 5,
) -> tuple[pd.DataFrame, np.ndarray]:
    """Optional minority-class oversampling (smote / borderline_smote / adasyn)."""
    key = (method or "none").strip().lower()
    if key in {"", "none"}:
        return X, y

    y_arr = np.asarray(y, dtype=np.int32)
    pos_mask = y_arr == 1
    neg_mask = y_arr == 0
    n_pos = int(pos_mask.sum())
    n_neg = int(neg_mask.sum())
    if n_pos == 0 or n_neg == 0 or n_pos >= n_neg:
        return X, y_arr

    # Prefer imbalanced-learn if installed
    try:
        if key == "smote":
            from imblearn.over_sampling import SMOTE  # type: ignore

            sampler = SMOTE(random_state=seed, k_neighbors=min(k_neighbors, max(1, n_pos - 1)))
        elif key == "borderline_smote":
            from imblearn.over_sampling import BorderlineSMOTE  # type: ignore

            sampler = BorderlineSMOTE(random_state=seed, k_neighbors=min(k_neighbors, max(1, n_pos - 1)))
        elif key == "adasyn":
            from imblearn.over_sampling import ADASYN  # type: ignore

            sampler = ADASYN(random_state=seed, n_neighbors=min(k_neighbors, max(1, n_pos - 1)))
        else:
            raise ValueError(f"不支持的过采样方法：{method}")
        X_res, y_res = sampler.fit_resample(X, y_arr)
        return pd.DataFrame(X_res, columns=X.columns), np.asarray(y_res, dtype=np.int32)
    except ImportError:
        pass

    # Lightweight zero-bloat scikit-learn fallback
    from sklearn.neighbors import NearestNeighbors

    X_np = X.to_numpy(dtype=np.float64)
    X_pos = X_np[pos_mask]
    n_need = n_neg - n_pos
    rng = np.random.default_rng(seed)

    k_pos = min(k_neighbors + 1, n_pos)
    if k_pos <= 1:
        idx = rng.integers(0, n_pos, size=n_need)
        synth = X_pos[idx]
    else:
        nn_pos = NearestNeighbors(n_neighbors=k_pos).fit(X_pos)
        _, nbrs_pos = nn_pos.kneighbors(X_pos)

        weights = np.ones(n_pos, dtype=np.float64)
        if key in {"borderline_smote", "adasyn"} and X_np.shape[0] > k_neighbors:
            k_all = min(k_neighbors + 1, X_np.shape[0])
            nn_all = NearestNeighbors(n_neighbors=k_all).fit(X_np)
            _, nbrs_all = nn_all.kneighbors(X_pos)
            neg_ratio = np.mean(y_arr[nbrs_all[:, 1:]] == 0, axis=1)
            if key == "borderline_smote":
                danger = (neg_ratio >= 0.5) & (neg_ratio < 1.0)
                if danger.any():
                    weights = danger.astype(np.float64)
            else:  # adasyn
                if neg_ratio.sum() > 0:
                    weights = neg_ratio

        probs = weights / weights.sum()
        base_idx = rng.choice(n_pos, size=n_need, replace=True, p=probs)
        nbr_pick = rng.integers(1, k_pos, size=n_need)
        nbr_idx = nbrs_pos[base_idx, nbr_pick]
        lam = rng.uniform(0.0, 1.0, size=(n_need, 1))
        synth = X_pos[base_idx] + lam * (X_pos[nbr_idx] - X_pos[base_idx])

    X_out = pd.DataFrame(np.vstack([X_np, synth]), columns=X.columns)
    y_out = np.concatenate([y_arr, np.ones(n_need, dtype=np.int32)])
    return X_out, y_out


def compute_multi_model_raster_fr(
    output_root: str | Path,
    *,
    model_ids: tuple[str, ...] = ("random_forest", "logistic_regression", "mlp"),
    data_dir: str | Path | None = None,
    oversampling_method: str = "none",
    max_train_samples: int = 50_000,
    chunk_rows: int = 256,
    save_thematic_maps: bool = True,
    seed: int = 42,
) -> dict[str, Any]:
    """Compute whole-study-area 5-level raster FR statistics for multiple models.

    Uses the exact 45%/25%/15%/10%/5% probability-threshold quantile rule
    (``classify_scores(..., method='quantile', fractions=CLASS_FRACTIONS)``)
    across all valid pixels in the study area for every compared model.
    """
    import rasterio
    from rasterio.windows import Window

    from .classification import classify_scores
    from .config import CLASS_FRACTIONS, discover_feature_availability
    from .models.registry import create_estimator, list_models, predict_positive_probability

    output_root = Path(output_root)
    manifest = _read_json(output_root / "workflow_manifest.json")
    pred_meta = _read_json(output_root / "prediction" / "prediction_metadata.json")
    sample_meta = _read_json(output_root / "samples" / "sample_metadata.json")
    cfg = manifest.get("config") or {}

    resolved_data_dir = (
        Path(data_dir)
        if data_dir is not None
        else (Path(cfg["data_dir"]) if cfg.get("data_dir") else None)
    )
    if resolved_data_dir is None or not resolved_data_dir.is_dir():
        return {"status": "skipped", "reason": "missing_data_dir", "rows": [], "models": []}

    label_tif = resolved_data_dir / LABEL_FILE
    if not label_tif.is_file():
        return {"status": "skipped", "reason": "missing_label_raster", "rows": [], "models": []}

    primary_rfr = compute_susceptibility_raster_fr(output_root, data_dir=resolved_data_dir)
    primary_model_id = str(pred_meta.get("model_id") or cfg.get("model_name") or "")

    available_ids = {m["model_id"] for m in list_models("tabular_classification") if m["available"]}
    selected = [m for m in model_ids if m in available_ids]
    if not selected:
        return {"status": "skipped", "reason": "no_available_models", "rows": [], "models": []}

    # Fit extra models on identical stratified training sample
    samples_path = output_root / "samples" / "model_samples.csv"
    df_all = pd.read_csv(samples_path)
    if max_train_samples > 0 and len(df_all) > max_train_samples:
        rng = np.random.default_rng(seed)
        frac = max_train_samples / float(len(df_all))
        picked_idx: list[np.ndarray] = []
        for _, grp in df_all.groupby(["spatial_fold", "label"], sort=True):
            n_take = min(len(grp), max(1, int(round(len(grp) * frac))))
            picked_idx.append(rng.choice(grp.index.to_numpy(), size=n_take, replace=False))
        df_train = df_all.loc[np.sort(np.concatenate(picked_idx))].reset_index(drop=True)
    else:
        df_train = df_all

    feature_columns = list(sample_meta.get("feature_columns") or [])
    categorical = tuple(sample_meta.get("categorical_features") or ("land_use", "lithology"))
    aspect_rep = str(sample_meta.get("aspect_representation") or "angles")
    fallback_raw = sample_meta.get("feature_imputation_values") or {}
    fallback_vals = {
        col: (float(fallback_raw[col]) if col in fallback_raw and np.isfinite(float(fallback_raw[col])) else 0.0)
        for col in feature_columns
    }

    extra_ids = [m for m in selected if m != primary_model_id]
    fitted_extra: dict[str, Any] = {}
    if extra_ids:
        X_tr, y_tr = apply_oversampling(
            df_train[feature_columns].reset_index(drop=True),
            df_train["label"].to_numpy(dtype=np.int32),
            method=oversampling_method,
            seed=seed,
        )
        for mid in extra_ids:
            if mid == "random_forest":
                m_params: dict[str, Any] = {"n_estimators": 150, "min_samples_leaf": 2}
            elif mid == "mlp" and len(X_tr) >= 1000:
                m_params = {"early_stopping": True, "max_iter": 150, "n_iter_no_change": 10}
            else:
                m_params = {}
            est = create_estimator(
                mid,
                seed=seed,
                parameters=m_params,
                categorical_features=categorical,
            )
            est.fit(X_tr, y_tr)
            fitted_extra[mid] = est

    # Stream whole-study-area rasters ONCE for all extra models simultaneously
    extra_scores: dict[str, list[np.ndarray]] = {mid: [] for mid in extra_ids}
    valid_labels_chunks: list[np.ndarray] = []
    pixel_area_m2 = 0.0
    full_valid_mask: np.ndarray | None = None
    ref_profile: dict[str, Any] | None = None

    if fitted_extra:
        _configure_rasterio_proj()
        avail = discover_feature_availability(resolved_data_dir)
        avail_features = dict(avail.get("available_features") or {})
        feature_roles = dict(avail.get("feature_roles") or {})
        aspect_feats = {f for f, r in feature_roles.items() if r == "aspect"} | {
            "aspect_sin", "aspect_cos", "aspect_flat", "aspect_value"
        }
        aspect_fname = next(
            (avail_features[f] for f in aspect_feats if f in avail_features),
            "aspect.tif",
        )
        feature_files: dict[str, str] = {}
        for col in feature_columns:
            if col in avail_features:
                feature_files[col] = avail_features[col]
            elif col in aspect_feats and aspect_fname:
                feature_files[col] = aspect_fname

        needed_files: dict[str, Path] = {}
        for fname in set(feature_files.values()):
            fpath = resolved_data_dir / fname
            if fpath.is_file():
                needed_files[fname] = fpath

        # Align exact valid-pixel domain with primary model's susceptibility_class.tif
        # so all models share the exact same total study-area pixel count & landslide count.
        class_tif = output_root / "prediction" / "susceptibility_class.tif"
        if not class_tif.is_file():
            alt_cls = (pred_meta.get("outputs") or {}).get("class_tif")
            if alt_cls:
                class_tif = Path(alt_cls)

        opened: dict[str, Any] = {}
        cls_src = None
        try:
            for fname, fpath in needed_files.items():
                opened[fname] = rasterio.open(fpath)
            if class_tif.is_file():
                cls_src = rasterio.open(class_tif)
            with rasterio.open(label_tif) as lsrc:
                ref_shape = (lsrc.height, lsrc.width)
                tf = lsrc.transform
                pixel_area_m2 = abs(tf.a * tf.e - tf.b * tf.d)
                full_valid_mask = np.zeros(ref_shape, dtype=bool)
                ref_profile = (cls_src.profile if cls_src is not None else lsrc.profile).copy()
                ref_profile.update(
                    driver="GTiff",
                    dtype="uint8",
                    count=1,
                    nodata=0,
                    compress="deflate",
                )
                compat = {
                    fname: src
                    for fname, src in opened.items()
                    if (src.height, src.width) == ref_shape
                }
                use_cls_mask = cls_src is not None and (cls_src.height, cls_src.width) == ref_shape
                for row_start in range(0, lsrc.height, chunk_rows):
                    row_count = min(chunk_rows, lsrc.height - row_start)
                    win = Window(0, row_start, lsrc.width, row_count)
                    lab_win = lsrc.read(1, window=win)
                    if use_cls_mask:
                        c_win = cls_src.read(1, window=win)
                        valid = (c_win >= 1) & (c_win <= 5)
                    else:
                        valid = np.ones((row_count, lsrc.width), dtype=bool)
                    if not valid.any():
                        continue

                    src_vals: dict[str, np.ndarray] = {}
                    for fname, src in compat.items():
                        arr = src.read(1, window=win, masked=True)
                        arr_f = np.ma.filled(arr.astype(np.float32), np.nan)
                        arr_f[~np.isfinite(arr_f)] = np.nan
                        src_vals[fname] = arr_f

                    aspect_vals: dict[str, np.ndarray] = {}
                    if aspect_fname in src_vals:
                        a_raw = src_vals[aspect_fname]
                        if aspect_rep == "continuous":
                            aspect_vals = {"aspect_value": a_raw}
                        else:
                            flat = (a_raw < 0)
                            rad = np.deg2rad(np.where(flat, 0.0, a_raw))
                            sin_v = np.where(np.isnan(a_raw), np.nan, np.where(flat, 0.0, np.sin(rad)))
                            cos_v = np.where(np.isnan(a_raw), np.nan, np.where(flat, 0.0, np.cos(rad)))
                            flat_v = np.where(np.isnan(a_raw), np.nan, flat.astype(np.float32))
                            aspect_vals = {"aspect_sin": sin_v, "aspect_cos": cos_v, "aspect_flat": flat_v}

                    if not use_cls_mask:
                        for core_col in ("elevation", "slope"):
                            fn = feature_files.get(core_col)
                            if fn and fn in src_vals:
                                valid &= np.isfinite(src_vals[fn])
                        if not valid.any():
                            continue

                    full_valid_mask[row_start : row_start + row_count, :] = valid

                    chunk_cols: dict[str, np.ndarray] = {}
                    for col in feature_columns:
                        fn = feature_files.get(col)
                        if col in aspect_feats and aspect_vals:
                            vals = aspect_vals.get(col)
                        elif fn and fn in src_vals:
                            vals = src_vals[fn]
                        else:
                            vals = None
                        if vals is None:
                            chunk_cols[col] = np.full(int(valid.sum()), fallback_vals[col], dtype=np.float32)
                        else:
                            v = vals[valid].astype(np.float32, copy=True)
                            bad = ~np.isfinite(v)
                            if bad.any():
                                v[bad] = fallback_vals[col]
                            chunk_cols[col] = v

                    chunk_df = pd.DataFrame(chunk_cols, columns=feature_columns)
                    valid_labels_chunks.append((lab_win[valid] == 1))
                    for mid, est in fitted_extra.items():
                        probs = predict_positive_probability(est, chunk_df).astype(np.float32)
                        extra_scores[mid].append(probs)
        finally:
            if cls_src is not None:
                try:
                    cls_src.close()
                except Exception:
                    pass
            for src in opened.values():
                try:
                    src.close()
                except Exception:
                    pass

    all_rows: list[dict[str, Any]] = []
    model_summaries: list[dict[str, Any]] = []
    labels_flat = np.concatenate(valid_labels_chunks) if valid_labels_chunks else np.zeros(0, dtype=bool)
    total_ls_extra = int(labels_flat.sum())
    total_zone_extra = int(labels_flat.size)
    pred_dir = output_root / "prediction"
    figures_dir = output_root / "figures"
    primary_map_path = figures_dir / "07_susceptibility_thematic_map.png"
    primary_cls_tif = pred_dir / "susceptibility_class.tif"

    for mid in selected:
        if mid == primary_model_id and primary_rfr.get("rows"):
            m_rows = list(primary_rfr["rows"])
            all_rows.extend(m_rows)
            cls_meta = (pred_meta.get("classification") or {})
            if save_thematic_maps and not primary_map_path.is_file() and primary_cls_tif.is_file():
                try:
                    plot_susceptibility_thematic_map(
                        output_root,
                        data_dir=resolved_data_dir,
                        class_tif_path=primary_cls_tif,
                        output_figure=primary_map_path,
                        model_id=mid,
                    )
                except Exception:
                    pass
            model_summaries.append(
                {
                    "model_id": mid,
                    "model_name": primary_rfr["model_name"],
                    "thresholds": cls_meta.get("thresholds"),
                    "is_fr_monotonic": bool(primary_rfr.get("is_fr_monotonic")),
                    "high_very_high_landslide_pct": primary_rfr.get("high_very_high_landslide_pct"),
                    "high_very_high_zone_pct": primary_rfr.get("high_very_high_zone_pct"),
                    "very_high_fr": m_rows[-1]["fr"] if m_rows else 0.0,
                    "class_tif_path": str(primary_cls_tif) if primary_cls_tif.is_file() else None,
                    "thematic_map_path": str(primary_map_path) if primary_map_path.is_file() else None,
                }
            )
            continue

        if mid not in extra_scores or not extra_scores[mid] or total_zone_extra == 0:
            continue

        scores_flat = np.concatenate(extra_scores[mid]).astype(np.float64)
        classes, cmeta = classify_scores(
            scores_flat,
            method="quantile",
            fractions=dict(CLASS_FRACTIONS),
        )
        m_name = MODEL_LABELS.get(mid, mid)
        m_rows = []
        frs: list[float] = []
        for lv in range(1, 6):
            lv_mask = (classes == lv)
            z_px = int(lv_mask.sum())
            l_px = int((lv_mask & labels_flat).sum())
            z_pct = (z_px / total_zone_extra * 100.0) if total_zone_extra else 0.0
            l_pct = (l_px / total_ls_extra * 100.0) if total_ls_extra else 0.0
            fr = (l_pct / z_pct) if z_pct > 0 else 0.0
            frs.append(fr)
            m_rows.append(
                {
                    "model_id": mid,
                    "model_name": m_name,
                    "level": lv,
                    "class_label": CLASS_LABELS[lv],
                    "landslide_pixels": l_px,
                    "landslide_pct": round(l_pct, 2),
                    "zone_pixels": z_px,
                    "zone_pct": round(z_pct, 2),
                    "area_km2": round(z_px * pixel_area_m2 / 1_000_000.0, 3),
                    "fr": round(fr, 3),
                }
            )
        all_rows.extend(m_rows)

        extra_cls_tif: Path | None = None
        extra_map_fig: Path | None = None
        if save_thematic_maps and full_valid_mask is not None and ref_profile is not None:
            try:
                pred_dir.mkdir(parents=True, exist_ok=True)
                extra_cls_tif = pred_dir / f"susceptibility_class_{mid}.tif"
                grid = np.zeros(full_valid_mask.shape, dtype=np.uint8)
                grid[full_valid_mask] = classes.astype(np.uint8)
                with rasterio.open(extra_cls_tif, "w", **ref_profile) as dst:
                    dst.write(grid, 1)
                extra_map_fig = figures_dir / f"07_susceptibility_thematic_map_{mid}.png"
                map_res = plot_susceptibility_thematic_map(
                    output_root,
                    data_dir=resolved_data_dir,
                    class_tif_path=extra_cls_tif,
                    output_figure=extra_map_fig,
                    model_id=mid,
                )
                if map_res.get("status") != "success":
                    extra_map_fig = None
            except Exception:
                extra_map_fig = None

        model_summaries.append(
            {
                "model_id": mid,
                "model_name": m_name,
                "thresholds": cmeta.get("thresholds"),
                "is_fr_monotonic": all(frs[i] <= frs[i + 1] for i in range(len(frs) - 1)),
                "high_very_high_landslide_pct": round(m_rows[3]["landslide_pct"] + m_rows[4]["landslide_pct"], 2),
                "high_very_high_zone_pct": round(m_rows[3]["zone_pct"] + m_rows[4]["zone_pct"], 2),
                "very_high_fr": m_rows[-1]["fr"],
                "class_tif_path": str(extra_cls_tif) if extra_cls_tif and extra_cls_tif.is_file() else None,
                "thematic_map_path": str(extra_map_fig) if extra_map_fig and extra_map_fig.is_file() else None,
            }
        )

    return {
        "status": "success",
        "rows": all_rows,
        "models": model_summaries,
    }


def run_multi_model_comparison(
    output_root: str | Path,
    *,
    model_ids: tuple[str, ...] = ("random_forest", "logistic_regression", "mlp"),
    oversampling_method: str = "none",
    max_samples: int = 50_000,
    include_raster_fr: bool = True,
    data_dir: str | Path | None = None,
    seed: int = 42,
) -> dict[str, Any]:
    """Optional multi-model comparison on identical spatial folds + DeLong tests + ROC figure."""
    from sklearn.metrics import average_precision_score, f1_score, roc_auc_score, roc_curve
    from .models.registry import create_estimator, list_models, predict_positive_probability

    output_root = Path(output_root)
    samples_path = output_root / "samples" / "model_samples.csv"
    sample_meta = _read_json(output_root / "samples" / "sample_metadata.json")
    if not samples_path.is_file():
        raise FileNotFoundError(f"缺少样本文件：{samples_path}")

    df = pd.read_csv(samples_path)
    total_samples = len(df)
    if max_samples > 0 and len(df) > max_samples:
        rng = np.random.default_rng(seed)
        frac = max_samples / float(len(df))
        picked_idx: list[np.ndarray] = []
        for _, grp in df.groupby(["spatial_fold", "label"], sort=True):
            n_take = max(1, int(round(len(grp) * frac)))
            n_take = min(len(grp), n_take)
            picked_idx.append(rng.choice(grp.index.to_numpy(), size=n_take, replace=False))
        df = df.loc[np.sort(np.concatenate(picked_idx))].reset_index(drop=True)

    feature_columns = list(sample_meta.get("feature_columns") or [])
    categorical = tuple(sample_meta.get("categorical_features") or ("land_use", "lithology"))
    available_ids = {m["model_id"] for m in list_models("tabular_classification") if m["available"]}
    selected = [m for m in model_ids if m in available_ids]
    if len(selected) < 2:
        raise ValueError(f"多模型对比至少需要 2 个可用模型，当前可用：{sorted(available_ids)}")

    y_all = df["label"].to_numpy(dtype=np.int32)
    folds = df["spatial_fold"].to_numpy(dtype=np.int32)
    unique_folds = sorted(int(f) for f in np.unique(folds))

    oof_scores: dict[str, np.ndarray] = {}
    model_rows: list[dict[str, Any]] = []

    for mid in selected:
        oof = np.zeros(len(df), dtype=np.float64)
        fold_aucs: list[float] = []
        for f in unique_folds:
            tr = folds != f
            va = folds == f
            X_tr, y_tr = apply_oversampling(
                df.loc[tr, feature_columns].reset_index(drop=True),
                y_all[tr],
                method=oversampling_method,
                seed=seed + f,
            )
            if mid == "random_forest":
                m_params: dict[str, Any] = {"n_estimators": 150, "min_samples_leaf": 2}
            elif mid == "mlp" and len(X_tr) >= 1000:
                m_params = {"early_stopping": True, "max_iter": 150, "n_iter_no_change": 10}
            else:
                m_params = {}
            est = create_estimator(
                mid,
                seed=seed + f,
                parameters=m_params,
                categorical_features=categorical,
            )
            est.fit(X_tr, y_tr)
            probs = predict_positive_probability(est, df.loc[va, feature_columns])
            oof[va] = probs
            if len(np.unique(y_all[va])) == 2:
                fold_aucs.append(float(roc_auc_score(y_all[va], probs)))

        oof_scores[mid] = oof
        overall_auc = float(roc_auc_score(y_all, oof))
        overall_pr = float(average_precision_score(y_all, oof))
        overall_f1 = float(f1_score(y_all, (oof >= 0.5).astype(int), zero_division=0))
        model_rows.append(
            {
                "model_id": mid,
                "model_name": MODEL_LABELS.get(mid, mid),
                "auc_mean": round(float(np.mean(fold_aucs)) if fold_aucs else overall_auc, 4),
                "auc_std": round(float(np.std(fold_aucs)) if fold_aucs else 0.0, 4),
                "oof_roc_auc": round(overall_auc, 4),
                "oof_pr_auc": round(overall_pr, 4),
                "oof_f1": round(overall_f1, 4),
            }
        )

    delong_rows = compute_delong_matrix(y_all, oof_scores)

    # Plot overlaid multi-model ROC figure
    _set_plot_style()
    figures_dir = output_root / "figures"
    figures_dir.mkdir(parents=True, exist_ok=True)
    roc_fig = figures_dir / "08_multi_model_roc.png"
    fig, ax = plt.subplots(figsize=(6.8, 5.4))
    colors = ["#2563eb", "#dc2626", "#16a34a", "#ea580c", "#7c3aed"]
    for idx, row in enumerate(model_rows):
        mid = row["model_id"]
        fpr, tpr, _ = roc_curve(y_all, oof_scores[mid])
        ax.plot(
            fpr,
            tpr,
            lw=2.1,
            color=colors[idx % len(colors)],
            label=f"{row['model_name']} (AUC = {row['oof_roc_auc']:.4f})",
        )
    ax.plot([0, 1], [0, 1], linestyle="--", color="#94a3b8", lw=1.2, label="随机基线 (AUC = 0.5000)")
    ax.set_xlabel("假阳性率 (1 - Specificity)", fontsize=10)
    ax.set_ylabel("真阳性率 (Sensitivity)", fontsize=10)
    ax.set_title("多模型空间交叉验证 ROC 曲线对比", fontsize=12, pad=10)
    ax.legend(loc="lower right", frameon=True, facecolor="white", edgecolor="#cbd5e1", fontsize=9)
    ax.grid(True, linestyle="--", alpha=0.45)
    ax.spines["top"].set_visible(False)
    ax.spines["right"].set_visible(False)
    fig.tight_layout()
    fig.savefig(roc_fig, dpi=200, bbox_inches="tight")
    plt.close(fig)

    raster_fr_rows: list[dict[str, Any]] = []
    model_raster_stats: list[dict[str, Any]] = []
    if include_raster_fr:
        try:
            mrfr = compute_multi_model_raster_fr(
                output_root,
                model_ids=tuple(selected),
                data_dir=data_dir,
                oversampling_method=oversampling_method,
                max_train_samples=max_samples,
                seed=seed,
            )
            if mrfr.get("status") == "success":
                raster_fr_rows = mrfr.get("rows") or []
                model_raster_stats = mrfr.get("models") or []
        except Exception:
            raster_fr_rows = []
            model_raster_stats = []

    reports_dir = output_root / "reports"
    reports_dir.mkdir(parents=True, exist_ok=True)
    result = {
        "status": "success",
        "oversampling_method": oversampling_method,
        "total_sample_count": total_samples,
        "comparison_sample_count": len(df),
        "models": model_rows,
        "delong_tests": delong_rows,
        "raster_fr_rows": raster_fr_rows,
        "model_raster_stats": model_raster_stats,
        "roc_figure_path": str(roc_fig),
    }
    json_path = reports_dir / "multi_model_comparison.json"
    json_path.write_text(json.dumps(result, ensure_ascii=False, indent=2), encoding="utf-8")
    result["json_path"] = str(json_path)
    return result


# ---------------------------------------------------------------------------
# 8. Unified Orchestrator
# ---------------------------------------------------------------------------

def generate_enhanced_analytics(
    output_root: str | Path,
    *,
    data_dir: str | Path | None = None,
    n_classes: int = 5,
    fr_method: str = "jenks",
    shap_max_samples: int = 300,
) -> dict[str, Any]:
    """Run all default single-model statistical & explainability analytics."""
    output_root = Path(output_root)
    summary: dict[str, Any] = {
        "status": "success",
        "output_root": str(output_root.resolve()),
    }

    summary["factor_fr"] = compute_factor_frequency_ratio(
        output_root,
        data_dir=data_dir,
        n_classes=n_classes,
        method=fr_method,
    )
    summary["pearson"] = compute_pearson_correlation(output_root)
    summary["shap"] = compute_shap_analysis(
        output_root,
        max_samples=shap_max_samples,
    )
    summary["susceptibility_raster_fr"] = compute_susceptibility_raster_fr(
        output_root,
        data_dir=data_dir,
    )
    summary["study_area_map"] = plot_study_area_overview_map(
        output_root,
        data_dir=data_dir,
    )
    summary["thematic_map"] = plot_susceptibility_thematic_map(
        output_root,
        data_dir=data_dir,
    )

    out_json = output_root / "reports" / "enhanced_analytics.json"
    out_json.write_text(json.dumps(summary, ensure_ascii=False, indent=2), encoding="utf-8")
    summary["summary_json"] = str(out_json)
    return summary
