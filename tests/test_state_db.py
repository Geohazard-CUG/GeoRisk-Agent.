import json
import shutil
import tempfile
import unittest
from pathlib import Path

from landslide_ai_agent import project as project_meta
from landslide_ai_agent import state_db


def write_manifest(
    output_root: Path,
    *,
    data_dir: Path | None,
    status: str = "completed",
    completed_at: str | None = None,
    started_at: str | None = None,
) -> None:
    output_root.mkdir(parents=True, exist_ok=True)
    payload = {
        "status": status,
        "config": {
            "data_dir": str(data_dir) if data_dir else None,
            "model_name": "random_forest",
            "classification_method": "quantile",
        },
        "started_at_utc": started_at,
        "completed_at_utc": completed_at,
    }
    (output_root / "workflow_manifest.json").write_text(
        json.dumps(payload, ensure_ascii=False),
        encoding="utf-8",
    )


def create_test_project(root: Path, name: str = "测试项目") -> Path:
    project_meta.create_project(root, name)
    return root


class StateDbTests(unittest.TestCase):
    def test_bootstrap_rebuilds_one_area_and_imports_project_runs(self):
        with tempfile.TemporaryDirectory() as temporary:
            root = create_test_project(Path(temporary) / "项目")
            paths = project_meta.resolve_project_paths(root)
            first = paths.output_dir / "20261220_100000"
            second = paths.output_dir / "20261221_100000"
            running = paths.output_dir / "20261222_100000"
            write_manifest(
                first,
                data_dir=paths.data_dir,
                completed_at="2026-12-20T02:00:00+00:00",
            )
            write_manifest(
                second,
                data_dir=paths.data_dir,
                completed_at="2026-12-21T02:00:00+00:00",
            )
            write_manifest(
                running,
                data_dir=paths.data_dir,
                status="running",
            )

            store = state_db.StateStore(root)
            summary = store.ensure_bootstrapped()
            self.assertTrue(summary["bootstrapped"])
            self.assertEqual(summary["areas"], 1)
            self.assertEqual(summary["runs"], 3)
            areas = store.list_areas()
            self.assertEqual(len(areas), 1)
            self.assertEqual(areas[0]["name"], "测试项目")
            self.assertEqual(
                Path(areas[0]["data_dir"]),
                paths.data_dir.resolve(),
            )
            latest = store.latest_run_for_area(areas[0]["id"])
            self.assertEqual(Path(latest["output_root"]), second.resolve())

            shutil.rmtree(paths.state_dir)
            rebuilt = state_db.StateStore(root)
            rebuilt.ensure_bootstrapped()
            self.assertEqual(len(rebuilt.list_areas()), 1)
            self.assertEqual(
                len(rebuilt.list_runs_for_area(1, completed_only=False)),
                3,
            )
            self.assertEqual(
                Path(rebuilt.latest_completed_run()["output_root"]),
                second.resolve(),
            )

    def test_register_prepared_area_and_workflow_output_stay_inside_project(self):
        with tempfile.TemporaryDirectory() as temporary:
            root = create_test_project(Path(temporary) / "项目", "新县")
            paths = project_meta.resolve_project_paths(root)
            river = paths.input_dir / "river.shp"
            admin = paths.input_dir / "townships.shp"
            river.write_text("", encoding="utf-8")
            admin.write_text("", encoding="utf-8")

            area = state_db.register_prepared_area(
                root,
                paths.data_dir,
                name="新县",
                river_path=river,
                admin_boundary_path=admin,
            )
            self.assertEqual(area["name"], "新县")
            self.assertEqual(Path(area["river_path"]), river.resolve())
            self.assertEqual(Path(area["admin_boundary_path"]), admin.resolve())

            outside = Path(temporary) / "outside"
            outside.mkdir()
            with self.assertRaises(ValueError):
                state_db.register_prepared_area(root, outside)

            output_root = paths.output_dir / "20261221_100000"
            write_manifest(output_root, data_dir=paths.data_dir)
            record = state_db.register_workflow_output(root, output_root)
            self.assertEqual(record["area"]["id"], area["id"])
            self.assertEqual(record["run"]["status"], "completed")
            current = state_db.StateStore(root).current_area_with_run()
            self.assertEqual(Path(current["output_root"]), output_root.resolve())

            with self.assertRaises(ValueError):
                state_db.register_workflow_output(
                    root,
                    Path(temporary) / "outside_output",
                )

            updated = state_db.StateStore(root).update_area_paths(
                area["id"],
                river_path=None,
                admin_boundary_path=admin,
            )
            self.assertIsNone(updated["river_path"])
            self.assertEqual(
                Path(updated["admin_boundary_path"]),
                admin.resolve(),
            )

    def test_river_resolution_uses_only_project_configuration_or_input(self):
        with tempfile.TemporaryDirectory() as temporary:
            root = create_test_project(Path(temporary) / "项目")
            paths = project_meta.resolve_project_paths(root)
            store = state_db.StateStore(root)
            store.ensure_bootstrapped()
            area = store.get_current_area()
            self.assertIsNone(state_db.resolve_river_path(root, area, store=store)[0])

            # Files under the old program-style data tree are ordinary files
            # and are never chosen as a fallback.
            legacy = (
                root
                / "data"
                / "research_areas"
                / "旧县"
                / "river.shp"
            )
            legacy.parent.mkdir(parents=True)
            legacy.write_text("", encoding="utf-8")
            self.assertIsNone(state_db.resolve_river_path(root, area, store=store)[0])

            discovered = paths.input_dir / "水系" / "river.shp"
            discovered.parent.mkdir(parents=True)
            discovered.write_text("", encoding="utf-8")
            path, message = state_db.resolve_river_path(root, area, store=store)
            self.assertEqual(path, discovered)
            self.assertIn("当前项目", message)

            configured = paths.input_dir / "custom.shp"
            configured.write_text("", encoding="utf-8")
            store.update_area_paths(area["id"], river_path=configured)
            area = store.get_area(area["id"])
            path, _message = state_db.resolve_river_path(root, area, store=store)
            self.assertEqual(path, configured.resolve())

    def test_admin_boundary_resolution_uses_project_input_and_config(self):
        with tempfile.TemporaryDirectory() as temporary:
            root = create_test_project(Path(temporary) / "项目")
            paths = project_meta.resolve_project_paths(root)
            area = state_db.register_prepared_area(root, paths.data_dir)
            self.assertIsNone(state_db.resolved_admin_boundary(root, area))

            discovered = paths.input_dir / "斜坡单元" / "ZGxiepodanyuan.shp"
            discovered.parent.mkdir(parents=True)
            discovered.write_text("", encoding="utf-8")
            self.assertEqual(
                state_db.resolved_admin_boundary(root, area),
                discovered,
            )

            configured = paths.input_dir / "townships.shp"
            configured.write_text("", encoding="utf-8")
            store = state_db.StateStore(root)
            store.update_area_paths(
                area["id"],
                admin_boundary_path=configured,
            )
            area = store.get_area(area["id"])
            self.assertEqual(
                state_db.resolved_admin_boundary(root, area),
                configured.resolve(),
            )

    def test_versioned_runs_preserve_history_and_latest_is_newest(self):
        with tempfile.TemporaryDirectory() as temporary:
            root = create_test_project(Path(temporary) / "项目")
            paths = project_meta.resolve_project_paths(root)
            area = state_db.register_prepared_area(root, paths.data_dir)
            old_root = paths.output_dir / "20261220_100000"
            new_root = paths.output_dir / "20261221_100000"
            write_manifest(
                old_root,
                data_dir=paths.data_dir,
                completed_at="2026-12-20T02:00:00+00:00",
            )
            write_manifest(
                new_root,
                data_dir=paths.data_dir,
                completed_at="2026-12-21T02:00:00+00:00",
            )
            state_db.register_workflow_output(root, old_root)
            state_db.register_workflow_output(root, new_root)

            store = state_db.StateStore(root)
            runs = store.list_runs_for_area(area["id"])
            self.assertEqual(
                [Path(run["output_root"]).name for run in runs],
                [new_root.name, old_root.name],
            )
            self.assertEqual(
                Path(store.current_area_with_run()["output_root"]),
                new_root.resolve(),
            )
            self.assertTrue(old_root.is_dir())

    def test_non_project_directories_are_rejected(self):
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            with self.assertRaises(FileNotFoundError):
                state_db.StateStore(root)
            with self.assertRaises(FileNotFoundError):
                state_db.default_data_dir_for(root)
            with self.assertRaises(FileNotFoundError):
                state_db.register_prepared_area(root, root / "data")


if __name__ == "__main__":
    unittest.main()
