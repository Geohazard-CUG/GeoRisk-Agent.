import json
import os
import tempfile
import unittest
from datetime import datetime
from pathlib import Path
from unittest.mock import patch

from landslide_ai_agent.config import (
    WorkflowConfig,
    new_run_output_root,
)
from landslide_ai_agent.workflow import (
    RENAME_RETRY_DELAYS,
    _archive_existing_output,
    _ensure_output_root,
    run_analysis_workflow,
)


class ResultPolicyTests(unittest.TestCase):
    def test_default_classification_and_result_policy(self):
        config = WorkflowConfig(
            output_root=Path("test-output"),
            data_dir=Path("test-data"),
        )
        self.assertEqual(config.classification_method, "quantile")
        self.assertEqual(config.result_policy, "replace")
        self.assertEqual(
            config.class_fractions,
            {
                "very_high": 0.05,
                "high": 0.15,
                "moderate": 0.25,
                "low": 0.40,
                "very_low": 0.15,
            },
        )

    def test_existing_output_is_moved_to_backup(self):
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            output = root / "susceptibility_test"
            output.mkdir()
            (output / "workflow_manifest.json").write_text(
                "{}",
                encoding="utf-8",
            )
            backup = _archive_existing_output(output, root / "data")
            self.assertIsNotNone(backup)
            self.assertFalse(output.exists())
            self.assertTrue(backup.is_dir())
            self.assertTrue(
                (backup / "workflow_manifest.json").is_file()
            )

    def test_new_run_output_root_uses_timestamp_and_avoids_collisions(self):
        with tempfile.TemporaryDirectory() as temporary:
            base = Path(temporary) / "output" / "susceptibility_test_v3"
            base.parent.mkdir(parents=True)
            stamp = datetime(2026, 12, 21, 10, 15, 0)
            first = new_run_output_root(base, timestamp=stamp)
            self.assertEqual(
                first.name,
                "susceptibility_test_v3_20261221_101500",
            )
            first.mkdir()
            second = new_run_output_root(base, timestamp=stamp)
            self.assertEqual(
                second.name,
                "susceptibility_test_v3_20261221_101500_2",
            )

    def test_backup_rename_retries_transient_permission_error(self):
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            output = root / "susceptibility_test"
            output.mkdir()
            (output / "workflow_manifest.json").write_text(
                "{}",
                encoding="utf-8",
            )
            original_rename = Path.rename
            attempts = {"count": 0}

            def flaky_rename(path, target):
                if attempts["count"] < 2:
                    attempts["count"] += 1
                    raise PermissionError(13, "拒绝访问", str(path))
                return original_rename(path, target)

            with (
                patch.object(Path, "rename", flaky_rename),
                patch("landslide_ai_agent.workflow.time.sleep") as sleep,
            ):
                backup = _archive_existing_output(
                    output,
                    root / "data",
                )
            self.assertIsNotNone(backup)
            self.assertTrue(backup.is_dir())
            self.assertEqual(attempts["count"], 2)
            self.assertEqual(sleep.call_count, 2)

    def test_backup_rename_failure_reports_occupied_directory(self):
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            output = root / "susceptibility_test"
            output.mkdir()
            (output / "workflow_manifest.json").write_text(
                "{}",
                encoding="utf-8",
            )

            def locked_rename(_path, _target):
                raise PermissionError(13, "拒绝访问")

            with (
                patch.object(Path, "rename", locked_rename),
                patch("landslide_ai_agent.workflow.time.sleep") as sleep,
            ):
                with self.assertRaises(PermissionError) as context:
                    _archive_existing_output(output, root / "data")
            self.assertEqual(
                sleep.call_count,
                len(RENAME_RETRY_DELAYS),
            )
            message = str(context.exception)
            self.assertIn("占用", message)
            self.assertIn(str(output.resolve()), message)
            self.assertTrue(output.is_dir())

    def test_output_directory_is_created_recursively(self):
        with tempfile.TemporaryDirectory() as temporary:
            output = Path(temporary) / "a" / "b" / "susceptibility"
            self.assertTrue(_ensure_output_root(output))
            self.assertTrue(output.is_dir())
            self.assertFalse(_ensure_output_root(output))

    def test_output_path_cannot_be_a_file(self):
        with tempfile.TemporaryDirectory() as temporary:
            output = Path(temporary) / "not_a_directory"
            output.write_text("x", encoding="utf-8")
            with self.assertRaises(ValueError):
                _ensure_output_root(output)

    def test_replacement_does_not_require_home_directory(self):
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            output = root / "susceptibility_test"
            output.mkdir()
            (output / "workflow_manifest.json").write_text(
                "{}",
                encoding="utf-8",
            )
            with patch.dict(
                os.environ,
                {"USERPROFILE": "", "HOME": ""},
            ):
                with patch.object(
                    Path,
                    "home",
                    side_effect=RuntimeError(
                        "Could not determine home directory."
                    ),
                ):
                    backup = _archive_existing_output(
                        output,
                        root / "data",
                    )
            self.assertIsNotNone(backup)
            self.assertTrue(backup.is_dir())

    def test_reuse_returns_existing_result_without_error(self):
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            data_dir = root / "data"
            data_dir.mkdir()
            (data_dir / "slope.tif").write_bytes(b"placeholder")
            output_root = root / "output"
            output_root.mkdir()
            manifest = {
                "status": "completed",
                "config": {
                    "model_name": "logistic_regression",
                    "seed": 999,
                },
                "stages": {"prediction": "completed"},
                "outputs": {
                    "class_raster": str(root / "existing_class.tif")
                },
            }
            (output_root / "workflow_manifest.json").write_text(
                json.dumps(manifest),
                encoding="utf-8",
            )
            config = WorkflowConfig(
                data_dir=data_dir,
                output_root=output_root,
                result_policy="reuse",
            )
            result = run_analysis_workflow(config)

            self.assertEqual(result["status"], "success")
            self.assertTrue(result["reused_existing_result"])
            self.assertTrue(result["requested_config_mismatches"])
            self.assertEqual(
                result["outputs"],
                manifest["outputs"],
            )


if __name__ == "__main__":
    unittest.main()
