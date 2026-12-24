import json
import tempfile
import unittest
from pathlib import Path

import pandas as pd

from landslide_ai_agent.reporting import write_evaluation_report


def _write_json(path: Path, payload: dict) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(
        json.dumps(payload, ensure_ascii=False),
        encoding="utf-8",
    )


def _write_run(
    output_root: Path,
    *,
    model_id: str,
    roc_auc: float,
    data_dir: str,
    completed_at: str,
) -> None:
    counts = {"1": 100, "2": 200, "3": 300, "4": 250, "5": 150}
    fractions = {
        key: value / 1000 for key, value in counts.items()
    }
    _write_json(
        output_root / "prediction" / "prediction_metadata.json",
        {
            "model_id": model_id,
            "classification": {
                "method": "quantile",
                "actual_counts": counts,
                "actual_fractions": fractions,
                "pixel_area_m2": 900,
                "area_km2": {
                    key: value * 900 / 1_000_000
                    for key, value in counts.items()
                },
                "score_boundaries": {},
            },
        },
    )
    _write_json(
        output_root
        / "cross_validation"
        / "calibration_metrics.json",
        {
            "model_id": model_id,
            "summary": {
                "roc_auc": {"mean": roc_auc, "std": 0.02},
                "average_precision": {"mean": 0.72},
                "calibrated_brier_score": {"mean": 0.03},
                "calibrated_log_loss": {"mean": 0.12},
                "calibrated_expected_calibration_error": {
                    "mean": 0.015
                },
            },
        },
    )
    _write_json(
        output_root / "workflow_manifest.json",
        {
            "status": "completed",
            "completed_at_utc": completed_at,
            "config": {
                "data_dir": data_dir,
                "model_name": model_id,
                "classification_method": "quantile",
            },
        },
    )


class EvaluationReportingTests(unittest.TestCase):
    def test_writes_two_decimal_area_table_and_model_metrics(self):
        with tempfile.TemporaryDirectory() as temporary:
            output_root = (
                Path(temporary)
                / "output"
                / "susceptibility_v3"
            )
            counts = {"1": 100, "2": 200, "3": 300, "4": 250, "5": 150}
            fractions = {
                key: value / 1000 for key, value in counts.items()
            }
            _write_json(
                output_root
                / "prediction"
                / "prediction_metadata.json",
                {
                    "model_id": "logistic_regression",
                    "classification": {
                        "method": "quantile",
                        "actual_counts": counts,
                        "actual_fractions": fractions,
                        "pixel_area_m2": 900,
                        "area_km2": {
                            key: value * 900 / 1_000_000
                            for key, value in counts.items()
                        },
                        "score_boundaries": {},
                    },
                },
            )
            _write_json(
                output_root
                / "cross_validation"
                / "calibration_metrics.json",
                {
                    "model_id": "logistic_regression",
                    "summary": {
                        "roc_auc": {"mean": 0.88, "std": 0.02},
                        "average_precision": {"mean": 0.72},
                        "calibrated_brier_score": {"mean": 0.03},
                        "calibrated_log_loss": {"mean": 0.12},
                        "calibrated_expected_calibration_error": {
                            "mean": 0.015
                        },
                    },
                },
            )
            _write_json(
                output_root / "workflow_manifest.json",
                {
                    "config": {
                        "model_name": "logistic_regression",
                        "classification_method": "quantile",
                    }
                },
            )

            result = write_evaluation_report(output_root)
            area = pd.read_csv(
                result["classification_area_csv"][0],
                encoding="utf-8-sig",
            )
            self.assertEqual(area.loc[0, "面积占比_显示"], "10.00%")
            self.assertEqual(area.loc[4, "面积占比_显示"], "15.00%")
            self.assertEqual(area["像元数"].sum(), 1000)

            metrics = pd.read_csv(
                result["metrics_csv"],
                encoding="utf-8-sig",
            )
            self.assertEqual(metrics.loc[0, "ROC_AUC"], 0.88)
            self.assertEqual(
                metrics.loc[0, "分类方法"],
                "分位数比例",
            )
            self.assertTrue(
                Path(result["comparison_html"]).is_file()
            )

    def test_latest_per_model_same_area_and_timestamp_runs(self):
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            output_root = root / "output"
            current = (
                output_root
                / "susceptibility_study_v3_20261221_100000"
            )
            older_rf = (
                output_root
                / "susceptibility_study_v3_20261220_100000"
            )
            latest_lr = (
                output_root
                / "20261221_110000"
            )
            other_area = (
                output_root
                / "susceptibility_other_v3_20261221_120000"
            )
            data_dir = str(root / "data" / "study")
            _write_run(
                current,
                model_id="random_forest",
                roc_auc=0.88,
                data_dir=data_dir,
                completed_at="2026-12-21T10:00:00+00:00",
            )
            _write_run(
                older_rf,
                model_id="random_forest",
                roc_auc=0.70,
                data_dir=data_dir,
                completed_at="2026-12-20T10:00:00+00:00",
            )
            _write_run(
                latest_lr,
                model_id="logistic_regression",
                roc_auc=0.91,
                data_dir=data_dir,
                completed_at="2026-12-21T11:00:00+00:00",
            )
            _write_run(
                other_area,
                model_id="xgboost",
                roc_auc=0.99,
                data_dir=str(root / "data" / "other"),
                completed_at="2026-12-21T12:00:00+00:00",
            )

            result = write_evaluation_report(current)

            metrics = pd.read_csv(
                result["metrics_csv"],
                encoding="utf-8-sig",
            ).set_index("模型ID")
            self.assertEqual(
                set(metrics.index),
                {"random_forest", "logistic_regression"},
            )
            self.assertEqual(metrics.loc["random_forest", "ROC_AUC"], 0.88)
            self.assertEqual(
                metrics.loc["logistic_regression", "ROC_AUC"],
                0.91,
            )
            self.assertNotIn("xgboost", metrics.index)
            self.assertEqual(result["model_count"], 2)


if __name__ == "__main__":
    unittest.main()
