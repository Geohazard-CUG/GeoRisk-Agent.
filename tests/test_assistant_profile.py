import json
import tempfile
import unittest
from pathlib import Path

from qgis_plugin.landslide_ai_qgis.assistant_profile import (
    DEFAULT_TASKS,
    build_recommendations,
    load_profile,
    record_task,
    save_profile,
)
from landslide_ai_agent.project import create_project


class AssistantProfileTests(unittest.TestCase):
    def test_default_tasks_do_not_reference_removed_map_generator(self):
        self.assertNotIn("export_map", DEFAULT_TASKS)
        for task in DEFAULT_TASKS.values():
            self.assertNotIn(
                "export_susceptibility_layout",
                task.get("prompt", ""),
            )

    def test_startup_recommends_susceptibility_first(self):
        recommendations = build_recommendations(
            {"custom_tasks": [], "history": []},
            None,
            False,
        )
        self.assertEqual(
            recommendations[0]["title"],
            "滑坡易发性制图",
        )
        self.assertEqual(
            recommendations[1]["title"],
            "准备工程数据集",
        )
        self.assertLessEqual(len(recommendations), 4)

    def test_completed_workflow_recommends_results_not_rerun(self):
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary) / "项目"
            create_project(root, "推荐项目")
            output = root / "output" / "20261221_100000"
            output.mkdir(parents=True)
            (output / "workflow_manifest.json").write_text(
                json.dumps({"status": "completed", "stages": {}}),
                encoding="utf-8",
            )
            recommendations = build_recommendations(
                {"custom_tasks": [], "history": []},
                root,
                True,
            )
            titles = [item["title"] for item in recommendations]
            self.assertEqual(titles[0], "滑坡易发性制图")
            self.assertNotIn("查看最新成果", titles)
            self.assertNotIn(
                "open_output",
                {item["id"] for item in recommendations},
            )
            self.assertIn("生成风险简报", titles)
            brief = next(
                item for item in recommendations if item["id"] == "view_brief"
            )
            self.assertEqual(brief["action"], "view_brief")

    def test_recommendations_follow_current_project_workflow_state(self):
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary) / "项目"
            create_project(root, "状态项目")
            pending = build_recommendations(
                {"custom_tasks": [], "history": []},
                root,
                False,
            )
            pending_titles = [item["title"] for item in pending]
            self.assertNotIn("查看最新成果", pending_titles)
            self.assertNotIn("生成风险简报", pending_titles)

            output = root / "output" / "20261221_100000"
            output.mkdir(parents=True)
            (output / "workflow_manifest.json").write_text(
                json.dumps({"status": "completed", "stages": {}}),
                encoding="utf-8",
            )
            complete = build_recommendations(
                {"custom_tasks": [], "history": []},
                root,
                False,
            )
            complete_titles = [item["title"] for item in complete]
            self.assertNotIn("查看最新成果", complete_titles)
            self.assertIn("生成风险简报", complete_titles)
            self.assertLessEqual(len(complete), 4)

    def test_profile_round_trip_keeps_custom_tasks_and_history(self):
        with tempfile.TemporaryDirectory() as temporary:
            path = Path(temporary) / "profile.json"
            profile = {
                "custom_tasks": [
                    {
                        "id": "abc",
                        "title": "自定义检查",
                        "prompt": "请检查工程",
                    }
                ],
                "history": [],
            }
            record_task(
                profile,
                task_id="T1",
                title="自定义检查",
                request="请检查工程",
                status="success",
                artifacts=[],
            )
            save_profile(path, profile)
            loaded = load_profile(path)
            self.assertEqual(
                loaded["custom_tasks"][0]["title"],
                "自定义检查",
            )
            self.assertEqual(loaded["history"][0]["status"], "success")


if __name__ == "__main__":
    unittest.main()
