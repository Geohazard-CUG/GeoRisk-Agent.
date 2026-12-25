import json
import shutil
import sys
import tempfile
import unittest
from datetime import datetime
from pathlib import Path
from unittest.mock import patch

import agent
from assistant_protocol import EventLogger
from landslide_ai_agent import project as project_meta
from landslide_ai_agent import state_db
from landslide_ai_agent.config import new_run_output_root


def _write_json(path: Path, payload: dict) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(
        json.dumps(payload, ensure_ascii=False, indent=2),
        encoding="utf-8",
    )


def _write_manifest(
    output_root: Path,
    data_dir: Path | None,
    *,
    status: str = "completed",
    completed_at: str = "2026-12-21T10:00:00+00:00",
    project_root: Path | None = None,
) -> None:
    config = {
        "model_name": "random_forest",
        "classification_method": "quantile",
    }
    if data_dir is not None:
        config["data_dir"] = str(data_dir)
    if project_root is not None:
        config["output_root"] = str(output_root)
    _write_json(
        output_root / "workflow_manifest.json",
        {
            "status": status,
            "project_root": str(project_root) if project_root else None,
            "output_root": str(output_root),
            "config": config,
            "completed_at_utc": (
                completed_at if status == "completed" else None
            ),
        },
    )


def _write_shapefile(path: Path, marker: bytes = b"shp") -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes(marker)
    for suffix in (".shx", ".dbf", ".prj"):
        path.with_suffix(suffix).write_bytes(marker + suffix.encode())


class ProjectStructureTests(unittest.TestCase):
    def tearDown(self):
        project_meta.set_active_project_root(None)

    def test_external_dataset_binding_is_explicit_to_one_project(self):
        with tempfile.TemporaryDirectory() as temporary:
            base = Path(temporary)
            source = base / "外部工程数据"
            source.mkdir()
            bound_root = base / "Projects" / "已绑定项目"
            wait_root = base / "Projects" / "未绑定项目"
            project_meta.create_project(
                bound_root,
                "已绑定项目",
                source_dataset_dir=source,
            )
            project_meta.create_project(wait_root, "未绑定项目")

            self.assertEqual(
                project_meta.authorized_source_dataset(bound_root),
                source.resolve(),
            )
            self.assertIsNone(
                project_meta.authorized_source_dataset(wait_root)
            )

    def test_preprocessing_tool_refuses_unbound_external_folder(self):
        import model_tools

        with tempfile.TemporaryDirectory() as temporary:
            base = Path(temporary)
            source = base / "桌面工程数据"
            source.mkdir()
            root = base / "Projects" / "当前项目"
            project_meta.create_project(root)
            with patch.object(model_tools, "_project_root", return_value=root):
                result = model_tools.call_local_tool(
                    "run_preprocessing_workflow",
                    {"source_dir": str(source)},
                )
            self.assertEqual(result["status"], "failed")
            self.assertIn("不能直接绑定外部数据文件夹", result["message"])

    def test_create_project_copies_data_and_vector_sidecars(self):
        with tempfile.TemporaryDirectory() as temporary:
            base = Path(temporary)
            source_data = (
                base
                / "legacy"
                / "data"
                / "research_areas"
                / "旧县"
                / "standard"
                / "formal"
            )
            source_data.mkdir(parents=True)
            (source_data / "slope.tif").write_bytes(b"raster")
            source_vector = base / "external" / "river.shp"
            _write_shapefile(source_vector)

            root = base / "Projects" / "新县"
            project_meta.create_project(
                root,
                "新县",
                copy_from_data_dir=source_data,
            )
            payload = project_meta.set_project_vectors(
                root,
                river_path=source_vector,
                copy_into_input=True,
            )
            paths = project_meta.resolve_project_paths(root)

            self.assertTrue((root / "project.json").is_file())
            self.assertTrue((paths.data_dir / "slope.tif").is_file())
            for relative in (
                "input",
                "output",
                "reports",
                "maps",
                "logs",
                ".state",
            ):
                self.assertTrue((root / relative).is_dir(), relative)
            self.assertEqual(
                payload["vectors"]["river"],
                "input/river.shp",
            )
            for suffix in (".shp", ".shx", ".dbf", ".prj"):
                self.assertTrue(
                    (paths.input_dir / f"river{suffix}").is_file()
                )

            copied_again = project_meta.set_project_vectors(
                root,
                river_path=source_vector,
                copy_into_input=True,
            )
            self.assertEqual(
                copied_again["vectors"]["river"],
                "input/river.shp",
            )
            self.assertFalse((paths.input_dir / "river_river.shp").exists())

    def test_project_state_rebuilds_from_manifests_and_is_isolated(self):
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary) / "Projects" / "秭归"
            project_meta.create_project(root, "秭归")
            paths = project_meta.resolve_project_paths(root)
            store = state_db.StateStore(root)
            summary = store.ensure_bootstrapped()
            self.assertEqual(summary["areas"], 1)
            areas = store.list_areas()
            self.assertEqual(len(areas), 1)
            self.assertEqual(areas[0]["name"], "秭归")
            self.assertEqual(
                Path(areas[0]["data_dir"]),
                paths.data_dir.resolve(),
            )

            first = paths.output_dir / "20261221_100000"
            second = paths.output_dir / "20261221_110000"
            _write_manifest(
                first,
                paths.data_dir,
                completed_at="2026-12-21T10:00:00+00:00",
                project_root=root,
            )
            _write_manifest(
                second,
                paths.data_dir,
                completed_at="2026-12-21T11:00:00+00:00",
                project_root=root,
            )
            store.ensure_bootstrapped()
            runs = store.list_runs_for_area(areas[0]["id"])
            self.assertEqual(len(runs), 2)
            self.assertEqual(
                Path(store.latest_completed_run()["output_root"]),
                second.resolve(),
            )

            shutil.rmtree(paths.state_dir)
            rebuilt = state_db.StateStore(root)
            rebuilt.ensure_bootstrapped()
            self.assertEqual(len(rebuilt.list_runs_for_area(areas[0]["id"])), 2)
            self.assertEqual(
                Path(rebuilt.latest_completed_run()["output_root"]),
                second.resolve(),
            )

            outside = Path(temporary) / "outside"
            outside.mkdir()
            with self.assertRaises(ValueError):
                rebuilt.register_area("外部", outside)
            with self.assertRaises(ValueError):
                state_db.register_workflow_output(
                    root,
                    Path(temporary) / "outside_output",
                )

    def test_copying_project_folder_relocates_manifests(self):
        with tempfile.TemporaryDirectory() as temporary:
            base = Path(temporary)
            original = base / "Projects" / "原项目"
            project_meta.create_project(original, "原项目")
            original_paths = project_meta.resolve_project_paths(original)
            run = original_paths.output_dir / "20261221_100000"
            _write_manifest(
                run,
                original_paths.data_dir,
                project_root=original,
            )
            _write_json(
                run / "reports" / "source.json",
                {
                    "data": str(original_paths.data_dir),
                    "report": str(run / "reports" / "评价.docx"),
                },
            )
            _write_json(
                original_paths.data_dir / "dataset_manifest.json",
                {"output_dir": str(original_paths.data_dir)},
            )

            copied = base / "Moved" / "原项目"
            shutil.copytree(original, copied)
            project_meta.open_project(copied)
            copied_paths = project_meta.resolve_project_paths(copied)
            copied_run = copied_paths.output_dir / run.name
            manifest = json.loads(
                (copied_run / "workflow_manifest.json").read_text(
                    encoding="utf-8"
                )
            )
            nested = json.loads(
                (copied_run / "reports" / "source.json").read_text(
                    encoding="utf-8"
                )
            )
            dataset = json.loads(
                (
                    copied_paths.data_dir / "dataset_manifest.json"
                ).read_text(encoding="utf-8")
            )

            self.assertEqual(manifest["project_root"], str(copied.resolve()))
            self.assertEqual(manifest["output_root"], str(copied_run.resolve()))
            self.assertEqual(
                manifest["config"]["data_dir"],
                str(copied_paths.data_dir),
            )
            self.assertEqual(
                nested["data"],
                str(copied_paths.data_dir),
            )
            self.assertEqual(
                nested["report"],
                str(copied_run / "reports" / "评价.docx"),
            )
            self.assertEqual(
                dataset["output_dir"],
                str(copied_paths.data_dir),
            )
            original_manifest = json.loads(
                (run / "workflow_manifest.json").read_text(
                    encoding="utf-8"
                )
            )
            self.assertEqual(
                original_manifest["project_root"],
                str(original.resolve()),
            )

    def test_legacy_migration_api_is_removed(self):
        from qgis_plugin.landslide_ai_qgis import backend

        self.assertFalse(hasattr(project_meta, "migrate_legacy_area"))
        self.assertFalse(hasattr(backend, "available_legacy_areas"))
        self.assertFalse(hasattr(backend, "migrate_legacy_research_area"))

    def test_project_workflow_outputs_are_timestamped_children(self):
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary) / "Projects" / "研究区"
            project_meta.create_project(root, "研究区")
            paths = project_meta.resolve_project_paths(root)
            data_dir = paths.data_dir
            project_meta.set_active_project_root(root)
            output = agent.resolve_workflow_output_root(
                data_dir=data_dir,
                model_name="random_forest",
                classification_method="quantile",
                requested_output_root=None,
                result_policy="replace",
                using_current_area=True,
                current_area={"is_default": True},
                requested_data_dir=None,
                project_root=root,
            )
            self.assertEqual(output.parent, paths.output_dir.resolve())
            self.assertRegex(output.name, r"^\d{8}_\d{6}(?:_\d+)?$")
            outside_data = Path(temporary) / "other_project_data"
            outside_data.mkdir()
            with self.assertRaises(ValueError):
                agent.resolve_workflow_output_root(
                    data_dir=outside_data,
                    model_name="random_forest",
                    classification_method="quantile",
                    requested_output_root=None,
                    result_policy="replace",
                    using_current_area=False,
                    current_area=None,
                    requested_data_dir=str(outside_data),
                    project_root=root,
                )

            fixed = agent.resolve_workflow_output_root(
                data_dir=data_dir,
                model_name="random_forest",
                classification_method="fixed",
                requested_output_root=None,
                result_policy="replace",
                using_current_area=True,
                current_area={"is_default": True},
                requested_data_dir=None,
                project_root=root,
            )
            self.assertEqual(fixed.parent, paths.output_dir.resolve())
            self.assertNotIn("_fixed", fixed.name)

            relative = agent.resolve_workflow_output_root(
                data_dir=data_dir,
                model_name="random_forest",
                classification_method="quantile",
                requested_output_root="output/custom",
                result_policy="replace",
                using_current_area=True,
                current_area={"is_default": True},
                requested_data_dir=None,
                project_root=root,
            )
            self.assertEqual(relative, (paths.output_dir / "custom").resolve())

            existing = paths.output_dir / "20261221_120000"
            _write_manifest(
                existing,
                data_dir,
                completed_at="2026-12-21T12:00:00+00:00",
                project_root=root,
            )
            state_db.register_workflow_output(
                root,
                existing,
                data_dir=data_dir,
                model_name="random_forest",
                classification_method="quantile",
                status="completed",
            )
            reused = agent.resolve_workflow_output_root(
                data_dir=data_dir,
                model_name="random_forest",
                classification_method="quantile",
                requested_output_root=None,
                result_policy="reuse",
                using_current_area=True,
                current_area={"is_default": True},
                requested_data_dir=None,
                project_root=root,
            )
            self.assertEqual(reused, existing.resolve())

    def test_agent_binds_explicit_project_and_keeps_app_env_root(self):
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary) / "Projects" / "绑定项目"
            project_meta.create_project(root, "绑定项目")
            project_meta.set_active_project_root(None)
            with patch.object(
                sys,
                "argv",
                ["agent.py", "--ui-protocol", "--project", str(root)],
            ):
                self.assertEqual(agent._project_root(), root.resolve())
            self.assertEqual(
                agent._APP_ROOT.resolve(),
                project_meta.app_root().resolve(),
            )
            missing = Path(temporary) / "not-a-project"
            project_meta.set_active_project_root(None)
            with patch.object(
                sys,
                "argv",
                ["agent.py", "--project", str(missing)],
            ):
                with self.assertRaises(FileNotFoundError):
                    agent._project_root()

    def test_agent_requires_explicit_project_binding(self):
        project_meta.set_active_project_root(None)
        with patch.object(sys, "argv", ["agent.py"]), patch.dict(
            "os.environ",
            {},
            clear=True,
        ):
            with self.assertRaises(RuntimeError):
                agent._project_root()

    def test_project_mode_hides_agent_project_switch_tools(self):
        class Tool:
            def __init__(self, name):
                self.name = name
                self.description = name
                self.input_schema = {
                    "type": "object",
                    "properties": {},
                }

        converted = agent.convert_mcp_tools(
            [
                Tool("load_project"),
                Tool("create_new_project"),
                Tool("get_project_info"),
            ],
            blocked_tools=agent.PROJECT_SWITCH_TOOLS,
        )
        self.assertEqual(
            [item["function"]["name"] for item in converted],
            ["get_project_info"],
        )
        self.assertIsNotNone(
            agent.project_tool_policy_error(
                "load_project",
                {},
            )
        )
        self.assertIsNotNone(
            agent.project_tool_policy_error(
                "save_project",
                {"path": "D:/outside.qgz"},
            )
        )
        self.assertIsNone(
            agent.project_tool_policy_error(
                "save_project",
                {},
            )
        )

    def test_timestamp_child_collision_and_project_log_profile_paths(self):
        with tempfile.TemporaryDirectory() as temporary:
            base = Path(temporary)
            stamp = datetime(2026, 12, 21, 10, 15, 0)
            output = base / "output"
            first = new_run_output_root(
                output,
                timestamp=stamp,
                as_child=True,
            )
            first.mkdir(parents=True)
            second = new_run_output_root(
                output,
                timestamp=stamp,
                as_child=True,
            )
            self.assertEqual(first.name, "20261221_101500")
            self.assertEqual(second.name, "20261221_101500_2")

            root = base / "Projects" / "日志项目"
            project_meta.create_project(root, "日志项目")
            logger = EventLogger(root)
            self.assertEqual(
                logger.log_path,
                (root / "logs" / "log.txt").resolve(),
            )

            from qgis_plugin.landslide_ai_qgis.assistant_profile import (
                profile_path,
            )

            self.assertEqual(
                profile_path(root),
                root / ".state" / "assistant" / "profile.json",
            )
            legacy = base / "legacy"
            legacy.mkdir()
            with self.assertRaises(FileNotFoundError):
                profile_path(legacy)

    def test_backend_project_api_and_recent_registry(self):
        from qgis_plugin.landslide_ai_qgis import backend

        with tempfile.TemporaryDirectory() as temporary:
            base = Path(temporary)
            registry = base / "runtime" / "recent_projects.json"
            with patch.object(
                project_meta,
                "recent_projects_file",
                return_value=registry,
            ):
                created = backend.create_research_project(
                    base / "Projects",
                    "项目甲",
                )
                self.assertTrue(created["created"])
                self.assertTrue(Path(created["root"]).is_dir())
                opened = backend.open_research_project(created["root"])
                self.assertEqual(opened["name"], "项目甲")
                listed = backend.list_research_projects(
                    base / "Projects"
                )
                self.assertEqual([item["name"] for item in listed], ["项目甲"])
                recent = backend.recent_research_projects()
                self.assertEqual(recent[0]["root"], created["root"])
                self.assertTrue(recent[0]["exists"])
                backend.remove_research_project(created["root"])
                self.assertTrue(Path(created["root"]).is_dir())
                self.assertEqual(backend.recent_research_projects(), [])
                self.assertEqual(
                    backend.list_research_projects(base / "Projects"),
                    [],
                )
                self.assertEqual(
                    len(
                        backend.list_research_projects(
                            base / "Projects",
                            include_removed=True,
                        )
                    ),
                    1,
                )
                reopened = backend.open_research_project(created["root"])
                self.assertEqual(reopened["name"], "项目甲")
                self.assertEqual(
                    backend.recent_research_projects()[0]["root"],
                    created["root"],
                )
                self.assertEqual(
                    [
                        item["name"]
                        for item in backend.list_research_projects(
                            base / "Projects"
                        )
                    ],
                    ["项目甲"],
                )
                saved = backend.mark_qgis_project_saved(created["root"])
                self.assertIsNotNone(saved["qgis_project_saved_at"])


if __name__ == "__main__":
    unittest.main()
