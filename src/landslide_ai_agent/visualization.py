from __future__ import annotations

import argparse
import json
import os
from pathlib import Path

import matplotlib
import numpy as np
import pandas as pd

matplotlib.use("Agg")

import matplotlib.pyplot as plt
from matplotlib import font_manager
from matplotlib.colors import LightSource
from sklearn.metrics import (
    average_precision_score,
    confusion_matrix,
    precision_recall_curve,
    roc_auc_score,
    roc_curve,
)


COLORS = {
    "blue": "#2563eb",
    "green": "#16a34a",
    "orange": "#ea580c",
    "red": "#dc2626",
    "gray": "#64748b",
    "ink": "#0f172a",
}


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
    available = {
        item.name
        for item in font_manager.fontManager.ttflist
    }
    fonts = [font for font in preferred_fonts if font in available]
    if "DejaVu Sans" not in fonts:
        fonts.append("DejaVu Sans")

    plt.rcParams.update(
        {
            "font.family": "sans-serif",
            "font.sans-serif": fonts or ["DejaVu Sans"],
            "axes.unicode_minus": False,
            "axes.edgecolor": "#cbd5e1",
            "axes.labelcolor": COLORS["ink"],
            "axes.titleweight": "bold",
            "axes.titlesize": 13,
            "figure.facecolor": "white",
            "axes.facecolor": "white",
            "grid.color": "#e2e8f0",
            "grid.linewidth": 0.8,
        }
    )


def _configure_rasterio_proj() -> None:
    import rasterio

    proj_data = Path(rasterio.__file__).resolve().parent / "proj_data"
    if (proj_data / "proj.db").exists():
        os.environ["PROJ_LIB"] = str(proj_data)
        os.environ["PROJ_DATA"] = str(proj_data)


def _load_inputs(output_root: Path) -> tuple[pd.DataFrame, dict, pd.DataFrame]:
    predictions_path = (
        output_root
        / "model"
        / "test_predictions.csv"
    )
    metrics_path = output_root / "model" / "metrics.json"
    importance_path = (
        output_root
        / "model"
        / "feature_importance.csv"
    )
    samples_path = (
        output_root
        / "samples"
        / "model_samples.csv"
    )

    required = (
        predictions_path,
        metrics_path,
        importance_path,
        samples_path,
    )
    missing = [str(path) for path in required if not path.exists()]
    if missing:
        raise FileNotFoundError("缺少可视化输入文件：\n" + "\n".join(missing))

    predictions = pd.read_csv(predictions_path)
    metrics = json.loads(metrics_path.read_text(encoding="utf-8"))
    importance = pd.read_csv(importance_path)
    samples = pd.read_csv(
        samples_path,
        usecols=["spatial_fold", "split", "label"],
    )

    return predictions, metrics, importance, samples


def plot_model_diagnostics(
    predictions: pd.DataFrame,
    output_path: Path,
) -> None:
    y_true = predictions["label"].to_numpy()
    probabilities = predictions["probability"].to_numpy()

    fpr, tpr, _ = roc_curve(y_true, probabilities)
    roc_auc = roc_auc_score(y_true, probabilities)
    precision, recall, _ = precision_recall_curve(
        y_true,
        probabilities,
    )
    average_precision = average_precision_score(y_true, probabilities)

    predicted = predictions["prediction"].to_numpy()
    matrix = confusion_matrix(y_true, predicted, labels=[0, 1])

    figure, axes = plt.subplots(2, 2, figsize=(13, 10.5))
    figure.suptitle(
        "滑坡易发性随机森林 · 空间测试集诊断",
        fontsize=18,
        fontweight="bold",
        y=0.98,
    )

    axes[0, 0].plot(
        fpr,
        tpr,
        color=COLORS["blue"],
        linewidth=2.5,
        label=f"AUC = {roc_auc:.4f}",
    )
    axes[0, 0].plot([0, 1], [0, 1], "--", color=COLORS["gray"])
    axes[0, 0].fill_between(
        fpr,
        tpr,
        alpha=0.12,
        color=COLORS["blue"],
    )
    axes[0, 0].set_title("ROC 曲线")
    axes[0, 0].set_xlabel("假阳性率")
    axes[0, 0].set_ylabel("真阳性率")
    axes[0, 0].legend(loc="lower right")
    axes[0, 0].grid(True)

    axes[0, 1].plot(
        recall,
        precision,
        color=COLORS["green"],
        linewidth=2.5,
        label=f"AP = {average_precision:.4f}",
    )
    axes[0, 1].fill_between(
        recall,
        precision,
        alpha=0.12,
        color=COLORS["green"],
    )
    axes[0, 1].axhline(
        0.5,
        linestyle="--",
        color=COLORS["gray"],
        linewidth=1,
        label="平衡样本基线",
    )
    axes[0, 1].set_title("精确率—召回率曲线")
    axes[0, 1].set_xlabel("召回率")
    axes[0, 1].set_ylabel("精确率")
    axes[0, 1].set_xlim(0, 1)
    axes[0, 1].set_ylim(0, 1.02)
    axes[0, 1].legend(loc="lower left")
    axes[0, 1].grid(True)

    image = axes[1, 0].imshow(
        matrix,
        cmap="Blues",
    )
    axes[1, 0].set_title("混淆矩阵 · 阈值 0.50")
    axes[1, 0].set_xticks([0, 1], ["预测非滑坡", "预测滑坡"])
    axes[1, 0].set_yticks([0, 1], ["实际非滑坡", "实际滑坡"])
    for row in range(2):
        for column in range(2):
            value = matrix[row, column]
            color = "white" if value > matrix.max() * 0.55 else COLORS["ink"]
            axes[1, 0].text(
                column,
                row,
                f"{value:,}",
                ha="center",
                va="center",
                color=color,
                fontsize=14,
                fontweight="bold",
            )
    figure.colorbar(
        image,
        ax=axes[1, 0],
        fraction=0.046,
        pad=0.04,
    )

    negative = probabilities[y_true == 0]
    positive = probabilities[y_true == 1]
    bins = np.linspace(0, 1, 31)
    axes[1, 1].hist(
        negative,
        bins=bins,
        alpha=0.68,
        color=COLORS["orange"],
        label="实际非滑坡",
    )
    axes[1, 1].hist(
        positive,
        bins=bins,
        alpha=0.62,
        color=COLORS["blue"],
        label="实际滑坡",
    )
    axes[1, 1].axvline(
        0.5,
        linestyle="--",
        color=COLORS["red"],
        linewidth=1.5,
        label="分类阈值",
    )
    axes[1, 1].set_title("预测概率分布")
    axes[1, 1].set_xlabel("预测为滑坡的概率")
    axes[1, 1].set_ylabel("样本数")
    axes[1, 1].legend()
    axes[1, 1].grid(axis="y")

    figure.tight_layout(rect=(0, 0, 1, 0.96))
    figure.savefig(output_path, dpi=180)
    plt.close(figure)


def plot_feature_importance(
    importance: pd.DataFrame,
    output_path: Path,
    feature_labels: dict[str, str] | None = None,
) -> None:
    frame = importance.sort_values("importance", ascending=True)
    display_names = [
        (feature_labels or {}).get(feature, feature)
        for feature in frame["feature"]
    ]
    colors = [
        COLORS["blue"] if value >= 0.05 else "#93c5fd"
        for value in frame["importance"]
    ]

    figure, axis = plt.subplots(figsize=(10, 7))
    bars = axis.barh(
        display_names,
        frame["importance"],
        color=colors,
        edgecolor="white",
    )
    for bar, value in zip(bars, frame["importance"], strict=True):
        axis.text(
            value + 0.003,
            bar.get_y() + bar.get_height() / 2,
            f"{value:.3f}",
            va="center",
            fontsize=9,
            color=COLORS["ink"],
        )

    axis.set_title("随机森林特征重要性", fontsize=17, pad=14)
    axis.set_xlabel("平均不纯度下降")
    axis.set_ylabel("")
    axis.grid(axis="x")
    axis.set_xlim(0, max(frame["importance"]) * 1.17)
    axis.spines[["top", "right"]].set_visible(False)
    figure.tight_layout()
    figure.savefig(output_path, dpi=180)
    plt.close(figure)


def plot_sample_design(
    samples: pd.DataFrame,
    output_path: Path,
) -> None:
    split_counts = (
        samples.groupby(["split", "label"])
        .size()
        .unstack(fill_value=0)
        .reindex(["train", "test"])
    )
    fold_counts = (
        samples.groupby(["spatial_fold", "label"])
        .size()
        .unstack(fill_value=0)
        .sort_index()
    )

    figure, axes = plt.subplots(1, 2, figsize=(13, 5.6))
    split_counts.plot(
        kind="bar",
        stacked=True,
        ax=axes[0],
        color=[COLORS["orange"], COLORS["blue"]],
        width=0.58,
    )
    axes[0].set_title("训练集与空间测试集")
    axes[0].set_xlabel("")
    axes[0].set_ylabel("样本数")
    axes[0].set_xticklabels(
        ["训练集", "空间测试集"],
        rotation=0,
    )
    axes[0].legend(["非滑坡", "滑坡"])
    axes[0].grid(axis="y")

    fold_counts.plot(
        kind="bar",
        stacked=True,
        ax=axes[1],
        color=[COLORS["orange"], COLORS["blue"]],
        width=0.68,
    )
    axes[1].set_title("空间折中的正负样本分布")
    axes[1].set_xlabel("空间折")
    axes[1].set_ylabel("样本数")
    axes[1].set_xticklabels(
        [str(index) for index in fold_counts.index],
        rotation=0,
    )
    axes[1].legend(["非滑坡", "滑坡"])
    axes[1].grid(axis="y")

    for axis in axes:
        axis.spines[["top", "right"]].set_visible(False)

    figure.suptitle(
        "样本设计与空间划分",
        fontsize=17,
        fontweight="bold",
    )
    figure.tight_layout(rect=(0, 0, 1, 0.94))
    figure.savefig(output_path, dpi=180)
    plt.close(figure)


def plot_spatial_cv(
    cv_metrics_path: Path,
    output_path: Path,
) -> bool:
    if not cv_metrics_path.exists():
        return False

    payload = json.loads(cv_metrics_path.read_text(encoding="utf-8"))
    frame = pd.DataFrame(payload["per_fold"])
    figure, axis = plt.subplots(figsize=(10, 5.8))

    positions = np.arange(len(frame))
    width = 0.34
    axis.bar(
        positions - width / 2,
        frame["roc_auc"],
        width,
        color=COLORS["blue"],
        label="ROC AUC",
    )
    axis.bar(
        positions + width / 2,
        frame["average_precision"],
        width,
        color=COLORS["green"],
        label="平均精度 AP",
    )

    for index, row in frame.iterrows():
        axis.text(
            index - width / 2,
            row["roc_auc"] + 0.008,
            f"{row['roc_auc']:.3f}",
            ha="center",
            fontsize=8,
        )
        axis.text(
            index + width / 2,
            row["average_precision"] + 0.008,
            f"{row['average_precision']:.3f}",
            ha="center",
            fontsize=8,
        )

    axis.set_xticks(positions, [f"折 {fold}" for fold in frame["fold"]])
    axis.set_ylim(
        max(0, frame[["roc_auc", "average_precision"]].min().min() - 0.1),
        1.04,
    )
    axis.set_ylabel("指标值")
    axis.set_title("空间交叉验证稳定性", fontsize=17)
    axis.grid(axis="y")
    axis.legend()
    axis.spines[["top", "right"]].set_visible(False)
    figure.tight_layout()
    figure.savefig(output_path, dpi=180)
    plt.close(figure)
    return True


def plot_susceptibility_preview(
    raster_path: Path,
    elevation_path: Path,
    class_breaks: list[float],
    output_path: Path,
) -> bool:
    if not raster_path.exists():
        return False

    import rasterio
    from rasterio.enums import Resampling

    _configure_rasterio_proj()

    with rasterio.open(raster_path) as source:
        sampled_shape = (
            max(1, source.height // 2),
            max(1, source.width // 2),
        )
        score = source.read(
            1,
            masked=True,
            out_shape=sampled_shape,
            resampling=Resampling.bilinear,
        ).astype(np.float32).filled(np.nan)
        extent = (
            source.bounds.left,
            source.bounds.right,
            source.bounds.bottom,
            source.bounds.top,
        )

    with rasterio.open(elevation_path) as source:
        elevation = source.read(
            1,
            masked=True,
            out_shape=sampled_shape,
            resampling=Resampling.bilinear,
        ).astype(np.float32).filled(np.nan)

    valid_scores = score[np.isfinite(score)]
    valid_elevation = elevation[np.isfinite(elevation)]
    if valid_scores.size == 0 or valid_elevation.size == 0:
        return False

    elevation_filled = elevation.copy()
    elevation_filled[~np.isfinite(elevation_filled)] = np.nanmedian(
        valid_elevation
    )
    hillshade = LightSource(
        azdeg=315,
        altdeg=45,
    ).hillshade(
        elevation_filled,
        vert_exag=1.0,
        dx=30.0,
        dy=30.0,
    )

    display_min, display_max = np.quantile(valid_scores, [0.01, 0.99])
    if display_max <= display_min:
        display_min = float(valid_scores.min())
        display_max = float(valid_scores.max())

    figure, (map_axis, histogram_axis) = plt.subplots(
        2,
        1,
        figsize=(14, 9.5),
        gridspec_kw={"height_ratios": [4.2, 1.2]},
    )
    map_axis.imshow(
        hillshade,
        cmap="Greys",
        extent=extent,
        origin="upper",
        alpha=0.72,
    )
    image = map_axis.imshow(
        np.ma.masked_invalid(score),
        cmap="YlOrRd",
        extent=extent,
        origin="upper",
        vmin=display_min,
        vmax=display_max,
        alpha=0.72,
    )
    map_axis.set_title(
        "滑坡易发性快速预览 · 连续随机森林分数",
        fontsize=18,
        pad=12,
    )
    map_axis.set_xlabel("东坐标 / m")
    map_axis.set_ylabel("北坐标 / m")
    map_axis.set_aspect("equal")
    figure.colorbar(
        image,
        ax=map_axis,
        fraction=0.035,
        pad=0.02,
        label="相对易发性分数",
    )

    histogram_axis.hist(
        valid_scores,
        bins=80,
        color=COLORS["orange"],
        alpha=0.78,
    )
    for value in class_breaks:
        histogram_axis.axvline(
            value,
            color=COLORS["ink"],
            linestyle="--",
            linewidth=1,
            alpha=0.7,
        )
    histogram_axis.set_yscale("log")
    histogram_axis.set_xlabel("相对易发性分数")
    histogram_axis.set_ylabel("像元数（对数）")
    histogram_axis.set_title("研究区有效像元分值分布与分位数分级线")
    histogram_axis.grid(axis="y")
    histogram_axis.spines[["top", "right"]].set_visible(False)

    figure.tight_layout()
    figure.savefig(output_path, dpi=180)
    plt.close(figure)
    return True


def generate_all_evaluation_figures(
    output_root: str | Path,
    figures_dir: str | Path | None = None,
    data_dir: str | Path | None = None,
) -> dict:
    output_root = Path(output_root)
    figures_dir = (
        Path(figures_dir)
        if figures_dir is not None
        else output_root / "figures"
    )
    figures_dir.mkdir(parents=True, exist_ok=True)

    predictions, metrics, importance, samples = _load_inputs(output_root)
    sample_metadata_path = (
        output_root / "samples" / "sample_metadata.json"
    )
    feature_labels = {}
    if sample_metadata_path.is_file():
        feature_labels = (
            json.loads(
                sample_metadata_path.read_text(encoding="utf-8")
            ).get("feature_labels")
            or {}
        )
    _set_plot_style()

    diagnostics_path = figures_dir / "01_model_diagnostics.png"
    importance_path = figures_dir / "02_feature_importance.png"
    sample_path = figures_dir / "03_sample_design.png"
    cv_path = figures_dir / "04_spatial_cv.png"
    preview_path = figures_dir / "05_susceptibility_preview.png"

    plot_model_diagnostics(predictions, diagnostics_path)
    plot_feature_importance(
        importance,
        importance_path,
        feature_labels,
    )
    plot_sample_design(samples, sample_path)

    generated = [
        str(diagnostics_path),
        str(importance_path),
        str(sample_path),
    ]
    has_cv = plot_spatial_cv(
        output_root / "cross_validation" / "spatial_cv_metrics.json",
        cv_path,
    )
    if has_cv:
        generated.append(str(cv_path))

    prediction_metadata_path = (
        output_root
        / "production"
        / "prediction_metadata.json"
    )
    has_preview = False
    elevation_path = (
        Path(data_dir) / "elevation.tif"
        if data_dir is not None
        else None
    )
    if (
        prediction_metadata_path.exists()
        and elevation_path is not None
        and elevation_path.is_file()
    ):
        prediction_metadata = json.loads(
            prediction_metadata_path.read_text(encoding="utf-8")
        )
        has_preview = plot_susceptibility_preview(
            raster_path=output_root / "production" / "susceptibility.tif",
            elevation_path=elevation_path,
            class_breaks=prediction_metadata[
                "suggested_quantile_breaks"
            ],
            output_path=preview_path,
        )
    if has_preview:
        generated.append(str(preview_path))

    summary = {
        "status": "success",
        "metrics": metrics["metrics"],
        "generated_figures": generated,
    }
    summary_path = figures_dir / "figure_summary.json"
    summary_path.write_text(
        json.dumps(summary, ensure_ascii=False, indent=2),
        encoding="utf-8",
    )
    return summary


def generate_workflow_figures(
    output_root: str | Path,
) -> dict:
    """Generate validation, calibration, and classification figures."""
    output_root = Path(output_root)
    figures_dir = output_root / "figures"
    figures_dir.mkdir(parents=True, exist_ok=True)

    calibration_path = (
        output_root
        / "cross_validation"
        / "calibration_metrics.json"
    )
    oof_path = (
        output_root
        / "cross_validation"
        / "oof_predictions.csv"
    )
    prediction_path = (
        output_root
        / "prediction"
        / "prediction_metadata.json"
    )
    importance_path = (
        output_root
        / "model"
        / "feature_importance.csv"
    )
    required = (
        calibration_path,
        oof_path,
        prediction_path,
    )
    missing = [str(path) for path in required if not path.exists()]
    if missing:
        raise FileNotFoundError(
            "缺少工作流可视化输入：\n" + "\n".join(missing)
        )

    _set_plot_style()
    calibration = json.loads(
        calibration_path.read_text(encoding="utf-8")
    )
    oof = pd.read_csv(oof_path)
    prediction = json.loads(
        prediction_path.read_text(encoding="utf-8")
    )

    summary = calibration["summary"]
    fold_rows = pd.DataFrame(calibration["per_fold"])
    fold_rows["roc_auc"] = fold_rows["discrimination"].map(
        lambda value: value["roc_auc"]
    )
    fold_rows["average_precision"] = fold_rows["discrimination"].map(
        lambda value: value["average_precision"]
    )
    fold_rows["raw_brier"] = fold_rows["uncalibrated"].map(
        lambda value: value["brier_score"]
    )
    fold_rows["calibrated_brier"] = fold_rows["calibrated"].map(
        lambda value: value["brier_score"]
    )

    figure, axes = plt.subplots(2, 2, figsize=(14, 10))
    figure.suptitle(
        "空间验证与概率校准",
        fontsize=18,
        fontweight="bold",
    )
    positions = np.arange(len(fold_rows))
    width = 0.35
    axes[0, 0].bar(
        positions - width / 2,
        fold_rows["roc_auc"],
        width,
        color=COLORS["blue"],
        label="ROC AUC",
    )
    axes[0, 0].bar(
        positions + width / 2,
        fold_rows["average_precision"],
        width,
        color=COLORS["green"],
        label="平均精度 AP",
    )
    axes[0, 0].set_xticks(
        positions,
        [f"折 {value}" for value in fold_rows["fold"]],
    )
    axes[0, 0].set_ylim(0.5, 1.0)
    axes[0, 0].set_title("各空间折的区分能力")
    axes[0, 0].legend()
    axes[0, 0].grid(axis="y")

    axes[0, 1].bar(
        positions - width / 2,
        fold_rows["raw_brier"],
        width,
        color=COLORS["orange"],
        label="校准前",
    )
    axes[0, 1].bar(
        positions + width / 2,
        fold_rows["calibrated_brier"],
        width,
        color=COLORS["green"],
        label="校准后",
    )
    axes[0, 1].set_xticks(
        positions,
        [f"折 {value}" for value in fold_rows["fold"]],
    )
    axes[0, 1].set_title("概率误差 Brier Score（越低越好）")
    axes[0, 1].legend()
    axes[0, 1].grid(axis="y")

    reliability_rows = []
    for row in calibration["per_fold"]:
        reliability_rows.extend(row["calibrated"]["reliability_bins"])
    reliability = pd.DataFrame(reliability_rows)
    if not reliability.empty:
        grouped = reliability.groupby("bin")
        mean_prediction = grouped.apply(
            lambda group: np.average(
                group["mean_probability"],
                weights=group["weight"],
            ),
            include_groups=False,
        )
        observed_frequency = grouped.apply(
            lambda group: np.average(
                group["observed_fraction"],
                weights=group["weight"],
            ),
            include_groups=False,
        )
        axes[1, 0].plot(
            [0, 1],
            [0, 1],
            "--",
            color=COLORS["gray"],
            label="理想校准",
        )
        axes[1, 0].plot(
            mean_prediction,
            observed_frequency,
            marker="o",
            linewidth=2,
            color=COLORS["blue"],
            label="校准后",
        )
        axes[1, 0].set_xlim(0, 1)
        axes[1, 0].set_ylim(0, 1)
        axes[1, 0].set_xlabel("平均预测发生概率")
        axes[1, 0].set_ylabel("加权观测发生比例")
        axes[1, 0].set_title("可靠性曲线")
        axes[1, 0].legend()
        axes[1, 0].grid(True)

    axes[1, 1].hist(
        oof["raw_probability"],
        bins=60,
        alpha=0.55,
        color=COLORS["orange"],
        label="校准前",
    )
    axes[1, 1].hist(
        oof["calibrated_probability"],
        bins=60,
        alpha=0.65,
        color=COLORS["blue"],
        label="校准后",
    )
    axes[1, 1].set_title("折外预测概率分布")
    axes[1, 1].set_xlabel("滑坡发生概率")
    axes[1, 1].set_ylabel("样本数")
    axes[1, 1].legend()
    axes[1, 1].grid(axis="y")

    text = (
        f"平均 AUC: {summary['roc_auc']['mean']:.3f}   |   "
        f"平均 AP: {summary['average_precision']['mean']:.3f}   |   "
        f"校准后 Brier: {summary['calibrated_brier_score']['mean']:.4f}   |   "
        f"校准后 ECE: {summary['calibrated_expected_calibration_error']['mean']:.4f}"
    )
    figure.text(0.5, 0.014, text, ha="center", va="bottom", fontsize=10, color=COLORS["gray"])
    figure.tight_layout(rect=(0, 0.055, 1, 0.94))
    validation_path = figures_dir / "01_validation_calibration.png"
    figure.savefig(validation_path, dpi=180)
    plt.close(figure)

    class_counts = prediction["classification"]["actual_counts"]
    class_names = [
        "极低易发性",
        "低易发性",
        "中易发性",
        "高易发性",
        "极高易发性",
    ]
    class_values = [str(value) for value in range(1, 6)]
    fractions = [
        prediction["classification"]["actual_fractions"][value]
        for value in class_values
    ]
    figure, axis = plt.subplots(figsize=(10, 5.8))
    bars = axis.bar(
        class_names,
        np.asarray(fractions) * 100,
        color=[
            "#1a9850",
            "#91cf60",
            "#ffffbf",
            "#fc8d59",
            "#d73027",
        ],
        edgecolor="#334155",
    )
    for bar, fraction, class_value in zip(
        bars,
        fractions,
        class_values,
        strict=True,
    ):
        axis.text(
            bar.get_x() + bar.get_width() / 2,
            bar.get_height() + 0.15,
            f"{fraction * 100:.2f}%\n({class_counts[class_value]:,})",
            ha="center",
            va="bottom",
            fontsize=9,
        )
    axis.set_ylim(0, max(fractions) * 100 + 5)
    axis.set_ylabel("研究区有效像元占比 / %")
    axis.set_title("五级易发性面积比例", fontsize=17)
    axis.grid(axis="y")
    axis.spines[["top", "right"]].set_visible(False)
    figure.tight_layout()
    class_path = figures_dir / "02_class_fractions.png"
    figure.savefig(class_path, dpi=180)
    plt.close(figure)

    labels = oof["label"].to_numpy()
    probabilities = oof["calibrated_probability"].to_numpy()
    fpr, tpr, _ = roc_curve(labels, probabilities)
    precision, recall, _ = precision_recall_curve(
        labels,
        probabilities,
    )
    roc_auc = roc_auc_score(labels, probabilities)
    average_precision = average_precision_score(labels, probabilities)

    figure, axes = plt.subplots(1, 2, figsize=(14, 5.8))
    axes[0].plot(
        fpr,
        tpr,
        linewidth=2.4,
        color=COLORS["blue"],
        label=f"ROC 曲线 (AUC={roc_auc:.4f})",
    )
    axes[0].plot(
        [0, 1],
        [0, 1],
        "--",
        color=COLORS["gray"],
        label="随机分类",
    )
    axes[0].set_xlim(0, 1)
    axes[0].set_ylim(0, 1.02)
    axes[0].set_xlabel("假阳性率")
    axes[0].set_ylabel("真阳性率")
    axes[0].set_title("ROC 曲线")
    axes[0].legend(loc="lower right")
    axes[0].grid(True)

    axes[1].plot(
        recall,
        precision,
        linewidth=2.4,
        color=COLORS["green"],
        label=f"PR 曲线 (AP={average_precision:.4f})",
    )
    axes[1].set_xlim(0, 1)
    axes[1].set_ylim(0, 1.02)
    axes[1].set_xlabel("召回率")
    axes[1].set_ylabel("精确率")
    axes[1].set_title("Precision-Recall 曲线")
    axes[1].legend(loc="lower left")
    axes[1].grid(True)
    figure.tight_layout()
    roc_pr_path = figures_dir / "04_roc_pr_curves.png"
    figure.savefig(roc_pr_path, dpi=180)
    plt.close(figure)

    generated = [
        str(validation_path),
        str(class_path),
        str(roc_pr_path),
    ]
    if importance_path.exists():
        importance = pd.read_csv(importance_path)
        plot_feature_importance(
            importance,
            figures_dir / "03_feature_importance.png",
            (prediction.get("feature_inputs") or {}).get(
                "feature_labels"
            )
            or {},
        )
        generated.append(
            str(figures_dir / "03_feature_importance.png")
        )

    result = {
        "status": "success",
        "generated_figures": generated,
    }
    (figures_dir / "figure_summary.json").write_text(
        json.dumps(result, ensure_ascii=False, indent=2),
        encoding="utf-8",
    )
    return result


def main() -> None:
    parser = argparse.ArgumentParser(
        description="Generate landslide susceptibility evaluation figures."
    )
    parser.add_argument(
        "--output-root",
        type=Path,
        required=True,
    )
    parser.add_argument("--data-dir", type=Path, default=None)
    arguments = parser.parse_args()

    result = generate_all_evaluation_figures(
        output_root=arguments.output_root,
        data_dir=arguments.data_dir,
    )
    for path in result["generated_figures"]:
        print(path)


if __name__ == "__main__":
    main()
