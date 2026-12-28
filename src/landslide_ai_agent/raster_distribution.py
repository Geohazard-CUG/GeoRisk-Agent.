from __future__ import annotations

import json
import re
from pathlib import Path

import matplotlib
import numpy as np

matplotlib.use("Agg")

import matplotlib.pyplot as plt
from matplotlib import font_manager
import rasterio


BLUE = "#2563eb"
GREEN = "#16a34a"
ORANGE = "#ea580c"
GRAY = "#64748b"
INK = "#0f172a"


def _set_plot_style() -> None:
    preferred_fonts = [
        "Hiragino Sans GB",
        "PingFang SC",
        "Noto Sans CJK SC",
        "Noto Sans SC",
        "Source Han Sans SC",
        "WenQuanYi Micro Hei",
        "WenQuanYi Zen Hei",
        "Microsoft YaHei",
        "SimHei",
        "Heiti SC",
        "STHeiti",
        "Songti SC",
        "Arial Unicode MS",
        "等线",
        "DejaVu Sans",
    ]
    available = {item.name for item in font_manager.fontManager.ttflist}
    fonts = [name for name in preferred_fonts if name in available]
    if "DejaVu Sans" not in fonts:
        fonts.append("DejaVu Sans")
    plt.rcParams.update(
        {
            "font.family": "sans-serif",
            "font.sans-serif": fonts or ["DejaVu Sans"],
            "axes.unicode_minus": False,
            "axes.edgecolor": "#cbd5e1",
            "axes.labelcolor": INK,
            "axes.titleweight": "bold",
            "axes.titlesize": 13,
            "figure.facecolor": "white",
            "axes.facecolor": "white",
            "grid.color": "#e2e8f0",
            "grid.linewidth": 0.8,
        }
    )


def _safe_stem(path: Path) -> str:
    stem = re.sub(r'[<>:"/\\|?*\x00-\x1f]+', "_", path.stem).strip(" .")
    return stem or "raster"


def plot_raster_distribution(
    raster_path: str | Path,
    output_dir: str | Path,
    *,
    bins: int = 60,
) -> dict:
    """Plot a first-band frequency histogram, CDF and summary statistics."""
    source_path = Path(raster_path).expanduser().resolve()
    if not source_path.is_file():
        raise FileNotFoundError(f"栅格文件不存在：{source_path}")
    if not source_path.name.lower().endswith(
        (".tif", ".tiff", ".img", ".vrt", ".jp2")
    ):
        raise ValueError(f"不支持的栅格格式：{source_path.suffix}")

    with rasterio.open(source_path) as source:
        if source.count < 1:
            raise ValueError("栅格没有可读取的波段")
        band = source.read(1, masked=True)
        total_cells = int(band.size)
        values = np.asarray(band.compressed(), dtype=np.float64)

    values = values[np.isfinite(values)]
    if values.size == 0:
        raise ValueError("栅格没有有效像元，无法生成分布图")
    bins = max(10, min(200, int(bins)))

    destination = Path(output_dir).expanduser().resolve()
    destination.mkdir(parents=True, exist_ok=True)
    stem = _safe_stem(source_path)
    histogram_path = destination / f"{stem}_histogram.png"
    cdf_path = destination / f"{stem}_cdf.png"
    statistics_path = destination / f"{stem}_statistics.json"

    percentiles = {
        str(percentile): round(float(np.percentile(values, percentile)), 4)
        for percentile in (5, 15, 25, 50, 75, 85, 95, 99)
    }
    statistics = {
        "status": "success",
        "source_raster": str(source_path),
        "valid_cells": int(values.size),
        "nodata_cells": int(total_cells - values.size),
        "min": round(float(values.min()), 4),
        "max": round(float(values.max()), 4),
        "mean": round(float(values.mean()), 4),
        "std": round(float(values.std()), 4),
        "median": round(float(np.median(values)), 4),
        "percentiles": percentiles,
        "histogram_bins": bins,
    }

    _set_plot_style()
    mean_value = float(values.mean())
    median_value = float(np.median(values))

    figure, axis = plt.subplots(figsize=(10, 6))
    axis.hist(
        values,
        bins=bins,
        color=BLUE,
        edgecolor="white",
        linewidth=0.4,
        alpha=0.9,
    )
    axis.axvline(
        mean_value,
        color=ORANGE,
        linestyle="--",
        linewidth=1.4,
        label=f"均值 {mean_value:.2f}",
    )
    axis.axvline(
        median_value,
        color=GREEN,
        linestyle=":",
        linewidth=1.6,
        label=f"中位数 {median_value:.2f}",
    )
    axis.set_title(f"{source_path.stem} 有效像元频率分布")
    axis.set_xlabel("栅格值")
    axis.set_ylabel("像元数")
    axis.grid(axis="y", alpha=0.8)
    axis.legend()
    axis.spines[["top", "right"]].set_visible(False)
    figure.tight_layout()
    figure.savefig(histogram_path, dpi=180)
    plt.close(figure)

    sorted_values = np.sort(values)
    cumulative = np.arange(1, sorted_values.size + 1) / sorted_values.size * 100
    if sorted_values.size > 200_000:
        indexes = np.linspace(
            0,
            sorted_values.size - 1,
            200_000,
            dtype=np.int64,
        )
        sorted_values = sorted_values[indexes]
        cumulative = cumulative[indexes]

    figure, axis = plt.subplots(figsize=(10, 6))
    axis.plot(
        sorted_values,
        cumulative,
        color=BLUE,
        linewidth=2,
        label="经验累积分布",
    )
    for percentile in (15, 50, 85, 95):
        value = float(np.percentile(values, percentile))
        axis.axvline(
            value,
            color=GRAY,
            linestyle=":",
            linewidth=0.9,
            alpha=0.8,
        )
        axis.annotate(
            f"P{percentile}: {value:.2f}",
            xy=(value, percentile),
            xytext=(5, -14),
            textcoords="offset points",
            fontsize=8,
            color=INK,
        )
    axis.set_title(f"{source_path.stem} 有效像元累积分布")
    axis.set_xlabel("栅格值")
    axis.set_ylabel("累积百分比 / %")
    axis.set_ylim(0, 102)
    axis.grid(True, alpha=0.6)
    axis.legend(loc="lower right")
    axis.spines[["top", "right"]].set_visible(False)
    figure.tight_layout()
    figure.savefig(cdf_path, dpi=180)
    plt.close(figure)

    statistics_path.write_text(
        json.dumps(statistics, ensure_ascii=False, indent=2) + "\n",
        encoding="utf-8",
    )
    return {
        **statistics,
        "output_root": str(destination),
        "histogram_chart": str(histogram_path),
        "cdf_chart": str(cdf_path),
        "distribution_report": str(statistics_path),
    }
