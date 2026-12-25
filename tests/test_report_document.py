import json
import tempfile
import unittest
from pathlib import Path

from landslide_ai_agent.report_document import (
    REPORT_FILENAME,
    REPORT_PAYLOAD_FILENAME,
    REPORT_TEMPLATE_PATH,
    _short_crs,
    build_report_payload,
    generate_docx_report,
)
from docx import Document
from landslide_ai_agent import project as project_meta


def _write_json(path: Path, payload: dict) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(
        json.dumps(payload, ensure_ascii=False, indent=2),
        encoding="utf-8",
    )


def _create_run_fixture(base: Path) -> Path:
    project_root = base / "报告项目"
    project_meta.create_project(project_root, "报告项目")
    paths = project_meta.resolve_project_paths(project_root)
    output_root = paths.output_dir / "20261221_100000"
    _write_json(
        output_root / "workflow_manifest.json",
        {
            "status": "completed",
            "config": {
                "data_dir": str(paths.data_dir),
                "output_root": str(output_root),
                "model_name": "random_forest",
                "classification_method": "quantile",
                "seed": 42,
                "n_folds": 5,
                "block_rows": 5,
                "block_cols": 5,
                "model_parameters": {"n_estimators": 500},
            },
            "outputs": {},
        },
    )
    _write_json(
        output_root / "prediction" / "prediction_metadata.json",
        {
            "status": "success",
            "valid_pixels": 100,
            "classification": {
                "method": "quantile",
                "area_km2": {
                    str(index): 1.0 for index in range(1, 6)
                },
                "actual_fractions": {
                    str(index): 0.2 for index in range(1, 6)
                },
                "actual_counts": {
                    str(index): 20 for index in range(1, 6)
                },
                "score_boundaries": {
                    str(index): {
                        "minimum": index / 10,
                        "maximum": (index + 1) / 10,
                    }
                    for index in range(1, 6)
                },
            },
            "feature_inputs": {
                "feature_columns": ["elevation", "slope"],
                "unavailable_feature_columns": [],
            },
        },
    )
    _write_json(
        output_root / "cross_validation" / "calibration_metrics.json",
        {
            "model_id": "random_forest",
            "feature_columns": ["elevation", "slope"],
            "summary": {"roc_auc": {"mean": 0.9, "std": 0.02}},
            "final_calibrator": {"a": 1.0, "b": 0.0},
        },
    )
    _write_json(
        output_root / "samples" / "sample_metadata.json",
        {
            "grid": {
                "crs": "EPSG:4547",
                "width": 10,
                "height": 10,
                "transform": [30.0, 0.0, 0.0, 0.0, -30.0, 0.0],
            },
            "sampled_positive": 12,
            "sampled_negative": 24,
            "sample_total": 36,
            "domain_prevalence": 0.01,
            "feature_columns": ["elevation", "slope"],
            "source_files": {},
        },
    )
    _write_json(
        output_root / "model" / "training_report.json",
        {"status": "success"},
    )
    _write_json(
        output_root / "reports" / "evaluation_summary.json",
        {"models": []},
    )
    return output_root


class ReportDocumentTests(unittest.TestCase):
    def test_packaged_report_template_is_available(self):
        self.assertTrue(REPORT_TEMPLATE_PATH.is_file())
        template = Document(REPORT_TEMPLATE_PATH)
        self.assertEqual(len(template.sections), 1)
        self.assertAlmostEqual(
            template.sections[0].page_width.cm,
            21.0,
            places=1,
        )

    def test_payload_marks_unavailable_risk_layers_truthfully(self):
        with tempfile.TemporaryDirectory() as temporary:
            output_root = _create_run_fixture(Path(temporary))
            payload = build_report_payload(output_root)
            self.assertEqual(payload["status"]["susceptibility"], "success")
            self.assertEqual(payload["status"]["hazard"], "not_evaluated")
            self.assertEqual(
                payload["status"]["vulnerability"],
                "not_evaluated",
            )
            self.assertEqual(payload["status"]["risk"], "not_evaluated")
            self.assertEqual(payload["risk"]["matrix"][0][0], "极高")
            self.assertGreater(len(payload["susceptibility"]["classes"]), 0)
            self.assertIn("未开展", payload["hazard"]["reason"])
            self.assertRegex(payload["project"]["crs"], r"^EPSG:\d+$")

    def test_short_crs_renders_compact_epsg_codes(self):
        self.assertEqual(_short_crs("EPSG:4326"), "EPSG:4326")
        albers = (
            'PROJCS["Albers_Conic_Equal_Area",'
            'GEOGCS["WGS 84",DATUM["WGS_1984",'
            'SPHEROID["WGS 84",6378137,298.257223563,'
            'AUTHORITY["EPSG","7030"]],AUTHORITY["EPSG","6326"]],'
            'PRIMEM["Greenwich",0],'
            'UNIT["degree",0.0174532925199433,'
            'AUTHORITY["EPSG","9122"]],AUTHORITY["EPSG","4326"]],'
            'PROJECTION["Albers_Conic_Equal_Area"],'
            'UNIT["metre",1,AUTHORITY["EPSG","9001"]]]'
        )
        self.assertEqual(_short_crs(albers), "EPSG:4326")
        utm = (
            'PROJCS["WGS 84 / UTM zone 49N",'
            'GEOGCS["WGS 84",DATUM["WGS_1984",'
            'SPHEROID["WGS 84",6378137,298.257223563,'
            'AUTHORITY["EPSG","7030"]],AUTHORITY["EPSG","6326"]],'
            'PRIMEM["Greenwich",0],'
            'UNIT["degree",0.0174532925199433,'
            'AUTHORITY["EPSG","9122"]],AUTHORITY["EPSG","4326"]],'
            'PROJECTION["Transverse_Mercator"],'
            'UNIT["metre",1,AUTHORITY["EPSG","9001"]],'
            'AUTHORITY["EPSG","32649"]]'
        )
        self.assertEqual(_short_crs(utm), "EPSG:32649")

    def test_report_uses_layout_preview_image(self):
        with tempfile.TemporaryDirectory() as temporary:
            output_root = _create_run_fixture(Path(temporary))
            layout_image = (
                output_root / "reports" / "report_layout.png"
            )
            layout_image.write_bytes(b"layout-preview-map")

            payload = build_report_payload(output_root)

            self.assertEqual(
                Path(payload["map_image"]),
                layout_image.resolve(),
            )

    def test_report_does_not_fall_back_to_legacy_map(self):
        with tempfile.TemporaryDirectory() as temporary:
            output_root = _create_run_fixture(Path(temporary))
            legacy = (
                output_root
                / "qgis_maps"
                / "landslide_susceptibility_20261123_093034.png"
            )
            legacy.parent.mkdir(parents=True, exist_ok=True)
            legacy.write_bytes(b"legacy-map")

            payload = build_report_payload(output_root)

            self.assertIsNone(payload["map_image"])

    def test_generates_docx_and_report_payload(self):
        with tempfile.TemporaryDirectory() as temporary:
            target = _create_run_fixture(Path(temporary))
            result = generate_docx_report(target)
            report = Path(result["report_path"])
            payload = Path(result["payload_path"])
            self.assertEqual(report.name, REPORT_FILENAME)
            self.assertEqual(payload.name, REPORT_PAYLOAD_FILENAME)
            self.assertTrue(report.is_file())
            self.assertGreater(report.stat().st_size, 10000)
            self.assertEqual(report.read_bytes()[:2], b"PK")
            data = json.loads(payload.read_text(encoding="utf-8"))
            self.assertEqual(data["run_id"], "20261221_100000")
            self.assertEqual(
                result["template_path"],
                str(REPORT_TEMPLATE_PATH),
            )
            generated = Document(report)
            self.assertEqual(len(generated.sections), 1)
            self.assertAlmostEqual(
                generated.sections[0].page_width.cm,
                21.0,
                places=1,
            )
            paragraph_texts = [p.text for p in generated.paragraphs]
            self.assertIn(data["report_title"], paragraph_texts)
            self.assertIn(data["evaluation_type"], paragraph_texts)
            self.assertTrue(
                any(
                    text.startswith("编制单位：")
                    for text in paragraph_texts
                )
            )
            self.assertTrue(
                any(
                    text.startswith("生成时间：")
                    for text in paragraph_texts
                )
            )
            self.assertTrue(
                any(
                    text.startswith("成果内容：")
                    for text in paragraph_texts
                )
            )
            self.assertNotIn("报告属性", "\n".join(paragraph_texts))
            full_text = "\n".join(paragraph_texts)
            for table in generated.tables:
                for row in table.rows:
                    full_text += "\n" + " | ".join(
                        cell.text for cell in row.cells
                    )
            self.assertIn("EPSG:", full_text)
            self.assertNotIn("PROJCS", full_text)


if __name__ == "__main__":
    unittest.main()
