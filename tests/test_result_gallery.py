import json
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from agent import (
    ALLOWED_TOOLS,
    LOCAL_READ_ONLY_TOOLS,
    is_read_only_consultation_tool,
)
from assistant_protocol import extract_artifacts
from landslide_ai_agent import project as project_meta
from landslide_ai_agent import state_db
from landslide_ai_agent.result_gallery import get_latest_result_figures
from model_tools import LOCAL_MODEL_TOOLS, call_local_tool


def _write_manifest(
    output_root: Path,
    *,
    data_dir: Path,
    completed_at: str,
    model_name: str = "random_forest",
) -> None:
    output_root.mkdir(parents=True, exist_ok=True)
    (output_root / "workflow_manifest.json").write_text(
        json.dumps(
            {
                "status": "completed",
                "config": {
                    "data_dir": str(data_dir),
                    "model_name": model_name,
                    "classification_method": "quantile",
                },
                "completed_at_utc": completed_at,
            },
            ensure_ascii=False,
        ),
        encoding="utf-8",
    )


def _write_image(path: Path) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes(b"\x89PNG\r\n\x1a\n")


class ResultGalleryTests(unittest.TestCase):
    def test_tool_is_registered_as_read_only(self):
        names = {
            item["function"]["name"] for item in LOCAL_MODEL_TOOLS
        }
        self.assertIn("get_latest_result_figures", names)
        self.assertIn("get_latest_result_figures", ALLOWED_TOOLS)
        self.assertIn(
            "get_latest_result_figures",
            LOCAL_READ_ONLY_TOOLS,
        )
        self.assertTrue(
            is_read_only_consultation_tool("get_latest_result_figures")
        )

    def test_returns_latest_completed_map_and_charts_in_order(self):
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary) / "项目"
            project_meta.create_project(root, "图件测试")
            paths = project_meta.resolve_project_paths(root)
            older = paths.output_dir / "20261224_100000"
            latest = paths.output_dir / "20261225_100000"
            _write_manifest(
                older,
                data_dir=paths.data_dir,
                completed_at="2026-12-24T02:00:00+00:00",
            )
            _write_manifest(
                latest,
                data_dir=paths.data_dir,
                completed_at="2026-12-25T02:00:00+00:00",
            )
            state_db.register_workflow_output(root, older)
            state_db.register_workflow_output(root, latest)

            first = latest / "figures" / "01_validation.png"
            second = latest / "figures" / "02_classes.png"
            third = latest / "figures" / "03_extra.png"
            for path in (first, second, third):
                _write_image(path)
            outside = root / "outside.png"
            _write_image(outside)
            (latest / "figures" / "figure_summary.json").write_text(
                json.dumps(
                    {
                        "generated_figures": [
                            str(first),
                            str(second),
                            str(outside),
                        ]
                    },
                    ensure_ascii=False,
                ),
                encoding="utf-8",
            )
            map_image = latest / "reports" / "report_layout.png"
            _write_image(map_image)
            _write_image(older / "reports" / "report_layout.png")

            with patch("model_tools._project_root", return_value=root):
                result = call_local_tool(
                    "get_latest_result_figures",
                    {},
                )

            self.assertEqual(result["status"], "success")
            self.assertEqual(result["reason"], None)
            self.assertEqual(result["area_name"], "图件测试")
            self.assertEqual(result["model_name"], "random_forest")
            self.assertEqual(
                Path(result["output_root"]),
                latest.resolve(),
            )
            self.assertEqual(
                Path(result["map_image"]),
                map_image.resolve(),
            )
            self.assertEqual(
                [Path(path) for path in result["generated_figures"]],
                [first.resolve(), second.resolve(), third.resolve()],
            )
            self.assertEqual(result["chart_count"], 3)

            artifacts = extract_artifacts(
                json.dumps(result, ensure_ascii=False)
            )
            kinds = {
                Path(item["path"]).name: (
                    item["kind"],
                    item["label"],
                )
                for item in artifacts
            }
            self.assertEqual(
                kinds["report_layout.png"],
                ("map", "专题图"),
            )
            for name in (
                "01_validation.png",
                "02_classes.png",
                "03_extra.png",
            ):
                self.assertEqual(kinds[name], ("chart", name))
            self.assertNotIn("outside.png", kinds)

    def test_missing_map_still_returns_charts_with_warning(self):
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary) / "项目"
            project_meta.create_project(root, "缺图测试")
            paths = project_meta.resolve_project_paths(root)
            output_root = paths.output_dir / "20261225_110000"
            _write_manifest(
                output_root,
                data_dir=paths.data_dir,
                completed_at="2026-12-25T03:00:00+00:00",
            )
            state_db.register_workflow_output(root, output_root)
            chart = output_root / "figures" / "01_validation.png"
            _write_image(chart)

            result = get_latest_result_figures(root)

            self.assertEqual(result["status"], "success")
            self.assertIsNone(result["map_image"])
            self.assertEqual(
                [Path(path) for path in result["generated_figures"]],
                [chart.resolve()],
            )
            self.assertTrue(
                any("布局预览" in item for item in result["warnings"])
            )
            artifacts = extract_artifacts(
                json.dumps(result, ensure_ascii=False)
            )
            self.assertEqual(
                [item["kind"] for item in artifacts],
                ["chart"],
            )

    def test_missing_results_returns_failed_without_artifacts(self):
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary) / "项目"
            project_meta.create_project(root, "空项目")

            result = get_latest_result_figures(root)

            self.assertEqual(result["status"], "failed")
            self.assertEqual(result["reason"], "missing_results")
            self.assertEqual(result["generated_figures"], [])
            self.assertIsNone(result["map_image"])
            artifacts = extract_artifacts(
                json.dumps(result, ensure_ascii=False)
            )
            self.assertEqual(artifacts, [])


if __name__ == "__main__":
    unittest.main()
