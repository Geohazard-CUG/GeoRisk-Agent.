from __future__ import annotations

import json
import os
import shutil
from datetime import datetime, timezone
from pathlib import Path

from .inference import _write_class_raster


def _link_or_copy(source: Path, target: Path) -> None:
    target.parent.mkdir(parents=True, exist_ok=True)
    try:
        os.link(source, target)
    except OSError:
        shutil.copy2(source, target)


def reclassify_existing_prediction(
    source_output_root: str | Path,
    target_output_root: str | Path,
    method: str = "quantile",
    fixed_boundaries: tuple[float, ...] = (),
    class_fractions: dict[str, float] | None = None,
) -> dict:
    """Reclassify an existing probability raster without retraining."""
    import numpy as np
    import rasterio

    source_root = Path(source_output_root).resolve()
    target_root = Path(target_output_root).resolve()
    if target_root.exists():
        raise FileExistsError(f"目标目录已存在：{target_root}")

    source_prediction = source_root / "prediction"
    source_probability = (
        source_prediction / "susceptibility_probability.tif"
    )
    source_metadata_path = (
        source_prediction / "prediction_metadata.json"
    )
    if not source_probability.is_file() or not source_metadata_path.is_file():
        raise FileNotFoundError("源目录缺少概率栅格或预测元数据")

    target_prediction = target_root / "prediction"
    target_cross_validation = target_root / "cross_validation"
    target_model = target_root / "model"
    target_prediction.mkdir(parents=True)
    target_cross_validation.mkdir(parents=True)
    target_model.mkdir(parents=True)

    target_probability = (
        target_prediction / "susceptibility_probability.tif"
    )
    target_class = target_prediction / "susceptibility_class.tif"
    target_metadata = (
        target_prediction / "prediction_metadata.json"
    )
    _link_or_copy(source_probability, target_probability)

    with rasterio.open(target_probability) as source:
        scores = source.read(1, masked=True).compressed().astype(
            np.float64
        )
        width = source.width
        height = source.height

    old_metadata = json.loads(
        source_metadata_path.read_text(encoding="utf-8")
    )
    classification = _write_class_raster(
        [scores],
        target_probability,
        target_class,
        method,
        fixed_boundaries,
        class_fractions or {},
    )
    metadata = {
        **old_metadata,
        "created_at_utc": datetime.now(timezone.utc).isoformat(),
        "probability_raster": str(target_probability),
        "class_raster": str(target_class),
        "width": width,
        "height": height,
        "valid_pixels": int(scores.size),
        "classification": classification,
        "reclassified_from": str(source_root),
        "outputs": {
            "probability_tif": str(target_probability),
            "class_tif": str(target_class),
            "metadata_json": str(target_metadata),
        },
    }
    target_metadata.write_text(
        json.dumps(metadata, ensure_ascii=False, indent=2),
        encoding="utf-8",
    )

    for name in (
        "calibration_metrics.json",
        "oof_predictions.csv",
        "reliability_curve.csv",
    ):
        source_file = source_root / "cross_validation" / name
        if source_file.is_file():
            _link_or_copy(
                source_file,
                target_cross_validation / name,
            )
    importance = source_root / "model" / "feature_importance.csv"
    if importance.is_file():
        _link_or_copy(importance, target_model / importance.name)

    workflow_manifest = {
        "status": "completed",
        "reclassified_at_utc": datetime.now(timezone.utc).isoformat(),
        "source_output_root": str(source_root),
        "config": {
            "model_name": metadata.get("model_id"),
            "classification_method": method,
            "classification_boundaries": list(fixed_boundaries),
        },
        "outputs": metadata["outputs"],
    }
    (target_root / "workflow_manifest.json").write_text(
        json.dumps(workflow_manifest, ensure_ascii=False, indent=2),
        encoding="utf-8",
    )

    from .reporting import write_evaluation_report
    from .visualization import generate_workflow_figures

    figures = generate_workflow_figures(target_root)
    report = write_evaluation_report(target_root)
    return {
        "status": "success",
        "output_root": str(target_root),
        "class_raster": str(target_class),
        "classification": classification,
        "figures": figures,
        "report": report,
    }

