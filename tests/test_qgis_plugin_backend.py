import json
import socket
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from qgis_plugin.landslide_ai_qgis.backend import (
    admin_boundary_path,
    agent_process_environment,
    choose_geopaper_port,
    clean_venv_environment,
    configure_research_area,
    current_research_area,
    find_uvx,
    find_project_root,
    geopaper_interpreter,
    geopaper_knowledge_url,
    geopaper_service_environment,
    green_to_red_palette,
    interpreter_for_project,
    is_geopaper_service_ready,
    latest_workflow_root,
    list_completed_workflow_runs,
    output_paths,
    quantile_breaks,
    read_dotenv_value,
    register_research_area,
    register_workflow_output,
    report_process_environment,
    resolve_geopaper_root,
    river_vector,
    validate_fixed_thresholds,
)
from landslide_ai_agent import project as project_meta


def _write_manifest(output_root: Path, data_dir: Path, completed_at: str):
    output_root.mkdir(parents=True, exist_ok=True)
    (output_root / "workflow_manifest.json").write_text(
        json.dumps(
            {
                "status": "completed",
                "config": {
                    "data_dir": str(data_dir),
                    "model_name": "random_forest",
                    "classification_method": "quantile",
                },
                "completed_at_utc": completed_at,
            },
            ensure_ascii=False,
        ),
        encoding="utf-8",
    )


class QgisPluginBackendTests(unittest.TestCase):
    def test_geopaper_url_only_accepts_loopback(self):
        self.assertEqual(
            geopaper_knowledge_url(
                {"GEOPAPER_KNOWLEDGE_URL": "http://127.0.0.1:5012/"}
            ),
            "http://127.0.0.1:5012",
        )
        self.assertEqual(
            geopaper_knowledge_url(
                {"GEOPAPER_KNOWLEDGE_URL": "http://example.com:5000"}
            ),
            "http://127.0.0.1:5000",
        )

    def test_read_dotenv_value_ignores_comments_and_preserves_url(self):
        with tempfile.TemporaryDirectory() as temporary:
            dotenv = Path(temporary) / ".env"
            dotenv.write_text(
                "# GEOPAPER_ROOT=D:\\ignored\n"
                "GEOPAPER_ROOT=D:\\geopaper\n"
                'GEOPAPER_KNOWLEDGE_URL="http://127.0.0.1:5012"\n',
                encoding="utf-8",
            )
            self.assertEqual(
                read_dotenv_value(dotenv, "GEOPAPER_ROOT"),
                r"D:\geopaper",
            )
            self.assertEqual(
                read_dotenv_value(dotenv, "GEOPAPER_KNOWLEDGE_URL"),
                "http://127.0.0.1:5012",
            )
            self.assertIsNone(
                read_dotenv_value(dotenv, "MISSING_KEY")
            )

    def test_resolve_geopaper_root_requires_checkout_and_venv(self):
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary) / "geopaper"
            (root / "src" / "ui").mkdir(parents=True)
            (root / "main.py").write_text("", encoding="utf-8")
            (root / "src" / "ui" / "web.py").write_text(
                "",
                encoding="utf-8",
            )
            resolver = geopaper_interpreter(root)
            resolver.parent.mkdir(parents=True)
            resolver.write_text("", encoding="utf-8")
            found = resolve_geopaper_root(
                Path(temporary) / "Landslide_AI_Agent",
                {"GEOPAPER_ROOT": str(root)},
            )
            self.assertEqual(found, root.resolve())
            self.assertIsNone(
                resolve_geopaper_root(
                    Path(temporary) / "Landslide_AI_Agent",
                    {"GEOPAPER_ROOT": str(Path(temporary) / "missing")},
                )
            )

    def test_choose_geopaper_port_falls_back_when_preferred_is_busy(self):
        with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as sock:
            sock.bind(("127.0.0.1", 0))
            sock.listen(1)
            busy_port = int(sock.getsockname()[1])
            selected = choose_geopaper_port(busy_port)
        self.assertNotEqual(selected, busy_port)
        self.assertGreater(selected, 0)

    def test_geopaper_service_health_and_environment(self):
        class _Response:
            def __enter__(self):
                return self

            def __exit__(self, *_args):
                return False

            def read(self):
                return json.dumps(
                    {"status": "ok", "service": "geopaper-knowledge"}
                ).encode("utf-8")

        with patch(
            "qgis_plugin.landslide_ai_qgis.backend.urlopen",
            return_value=_Response(),
        ):
            self.assertTrue(
                is_geopaper_service_ready("http://127.0.0.1:5000")
            )

        environment = geopaper_service_environment(
            {
                "USERPROFILE": r"C:\Users\Lenovo",
                "PYTHONHOME": r"D:\QGIS\apps\Python312",
                "PYTHONPATH": r"D:\QGIS\apps\grass\etc\python;",
            }
        )
        self.assertNotIn("PYTHONHOME", environment)
        self.assertNotIn("PYTHONPATH", environment)
        self.assertEqual(environment["PYTHONIOENCODING"], "utf-8")
        self.assertEqual(environment["PYTHONUTF8"], "1")

    def test_finds_project_root_from_plugin_directory(self):
        plugin_dir = (
            Path(__file__).resolve().parents[1]
            / "qgis_plugin"
            / "landslide_ai_qgis"
        )
        self.assertEqual(
            find_project_root(plugin_dir),
            Path(__file__).resolve().parents[1],
        )

    def test_project_interpreter_matches_platform_layout(self):
        root = Path(__file__).resolve().parents[1]
        interpreter = interpreter_for_project(root)
        self.assertEqual(interpreter.parent.name, "Scripts")
        self.assertEqual(interpreter.name, "python.exe")

    def test_prediction_paths_use_workflow_output(self):
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary) / "项目"
            project_meta.create_project(root, "项目")
            probability, classes = output_paths(root)
            self.assertEqual(
                probability.name,
                "susceptibility_probability.tif",
            )
            self.assertEqual(classes.name, "susceptibility_class.tif")
            self.assertEqual(
                probability.parent.parent,
                project_meta.resolve_project_paths(root).output_dir.resolve(),
            )

    def test_latest_workflow_root_returns_completed_result(self):
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary) / "项目"
            project_meta.create_project(root, "项目")
            paths = project_meta.resolve_project_paths(root)
            output = paths.output_dir / "20261221_100000"
            _write_manifest(
                output,
                paths.data_dir,
                "2026-12-21T10:00:00+00:00",
            )
            result = latest_workflow_root(root)
            self.assertEqual(result, output.resolve())
            self.assertTrue(
                (result / "workflow_manifest.json").is_file()
            )

    def test_uvx_resolution_returns_executable_path(self):
        uvx_path = find_uvx()
        if uvx_path is not None:
            self.assertTrue(uvx_path.is_file())
            self.assertIn(uvx_path.name, {"uvx", "uvx.exe"})

    def test_green_red_five_class_palette(self):
        self.assertEqual(
            green_to_red_palette(5),
            [
                "#1A9850",
                "#91CF60",
                "#FFFFBF",
                "#FC8D59",
                "#D73027",
            ],
        )

    def test_quantile_breaks_are_increasing(self):
        values = list(range(100))
        breaks = quantile_breaks(values, 5)
        self.assertEqual(len(breaks), 4)
        self.assertEqual(breaks, sorted(breaks))
        self.assertEqual(len(set(breaks)), 4)
        self.assertEqual(breaks, [15.0, 54.0, 79.0, 94.0])

    def test_state_aware_output_paths_follow_current_area(self):
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary) / "项目"
            project_meta.create_project(root, "新县")
            paths = project_meta.resolve_project_paths(root)
            output = paths.output_dir / "20261221_100000"
            _write_manifest(
                output,
                paths.data_dir,
                "2026-12-21T10:00:00+00:00",
            )
            prediction = output / "prediction"
            prediction.mkdir()
            (prediction / "susceptibility_probability.tif").write_bytes(b"p")
            (prediction / "susceptibility_class.tif").write_bytes(b"c")

            area = current_research_area(root)
            self.assertEqual(area["name"], "新县")
            probability, classes = output_paths(root)
            self.assertEqual(probability.parent, prediction)
            self.assertEqual(classes.parent, prediction)
            self.assertEqual(latest_workflow_root(root), output.resolve())

    def test_river_and_admin_resolution_use_current_project_only(self):
        with tempfile.TemporaryDirectory() as temporary:
            base = Path(temporary)
            not_project = base / "程序目录"
            (not_project / "input").mkdir(parents=True)
            (not_project / "input" / "river.shp").write_text(
                "",
                encoding="utf-8",
            )
            self.assertIsNone(river_vector(not_project)[0])
            self.assertIsNone(admin_boundary_path(not_project))

            root = base / "项目"
            project_meta.create_project(root, "新县")
            paths = project_meta.resolve_project_paths(root)
            area = current_research_area(root)
            self.assertEqual(current_research_area(root)["name"], "新县")

            path, message = river_vector(root)
            self.assertIsNone(path)
            self.assertIn("当前项目", message)
            self.assertIsNone(admin_boundary_path(root))

            custom_river = base / "custom_river.shp"
            custom_river.write_text("", encoding="utf-8")
            custom_admin = base / "custom_admin.shp"
            custom_admin.write_text("", encoding="utf-8")
            configured = configure_research_area(
                root,
                area["id"],
                river_path=custom_river,
                admin_boundary_path=custom_admin,
            )
            self.assertEqual(
                Path(configured["river_path"]),
                (paths.input_dir / "custom_river.shp").resolve(),
            )
            path, _message = river_vector(root)
            self.assertEqual(path, (paths.input_dir / "custom_river.shp").resolve())
            self.assertEqual(
                admin_boundary_path(root),
                (paths.input_dir / "custom_admin.shp").resolve(),
            )

    def test_register_workflow_output_switches_current_area(self):
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary) / "项目"
            project_meta.create_project(root, "新县")
            paths = project_meta.resolve_project_paths(root)
            data_dir = paths.data_dir
            output_root = paths.output_dir / "20261221_100000"
            _write_manifest(
                output_root,
                data_dir,
                "2026-12-14T11:52:41+00:00",
            )
            record = register_workflow_output(root, output_root)
            self.assertIsNotNone(record)
            current = current_research_area(root)
            self.assertEqual(current["name"], "新县")
            self.assertEqual(
                Path(current["output_root"]),
                output_root.resolve(),
            )

    def test_lists_completed_workflow_runs_newest_first(self):
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary) / "项目"
            project_meta.create_project(root, "新县")
            paths = project_meta.resolve_project_paths(root)
            older = paths.output_dir / "20261220_090000"
            newer = paths.output_dir / "20261221_100000"
            missing_prediction = paths.output_dir / "20261222_110000"
            fixtures = (
                (older, "2026-12-20T09:05:00+00:00"),
                (newer, "2026-12-21T10:15:00+00:00"),
                (
                    missing_prediction,
                    "2026-12-22T11:20:00+00:00",
                ),
            )
            for output_root, completed_at in fixtures:
                _write_manifest(
                    output_root,
                    paths.data_dir,
                    completed_at,
                )
            for output_root in (older, newer):
                prediction = output_root / "prediction"
                prediction.mkdir(parents=True)
                (
                    prediction / "susceptibility_probability.tif"
                ).write_bytes(b"probability")
                (
                    prediction / "susceptibility_class.tif"
                ).write_bytes(b"class")

            register_workflow_output(root, older)
            register_workflow_output(root, newer)
            runs = list_completed_workflow_runs(root)

            self.assertEqual(
                [Path(run["output_root"]) for run in runs],
                [newer.resolve(), older.resolve()],
            )
            self.assertTrue(runs[0]["is_latest"])
            self.assertFalse(runs[1]["is_latest"])
            self.assertTrue(
                runs[0]["display_label"].startswith(
                    f"{newer.name}（最新）"
                )
            )
            self.assertIn("随机森林", runs[0]["display_label"])
            self.assertIn("分位数", runs[0]["display_label"])
            self.assertTrue(
                Path(runs[0]["probability_path"]).is_file()
            )

    def test_manual_thresholds_are_validated(self):
        self.assertEqual(
            validate_fixed_thresholds([0.1, 0.3, 0.6, 0.8]),
            (0.1, 0.3, 0.6, 0.8),
        )
        for values in (
            [0.1, 0.3, 0.6],
            [0.1, 0.4, 0.3, 0.8],
            [-0.1, 0.3, 0.6, 0.8],
            [0.1, 0.3, 0.6, 1.1],
        ):
            with self.subTest(values=values):
                with self.assertRaises(ValueError):
                    validate_fixed_thresholds(values)


    def test_clean_venv_environment_drops_qgis_python_overrides(self):
        base = {
            "PATH": r"D:\QGIS\bin;C:\Windows\System32",
            "USERPROFILE": r"C:\Users\Lenovo",
            "PYTHONHOME": r"D:\QGIS\apps\Python312",
            "PYTHONPATH": r"D:\QGIS\apps\grass\etc\python;",
            "PYTHONEXECUTABLE": r"D:\QGIS\bin\python3.exe",
            "pythonstartup": "bootstrap.py",
            "VIRTUAL_ENV": r"D:\other-venv",
        }
        cleaned = clean_venv_environment(base)
        self.assertEqual(cleaned["PATH"], base["PATH"])
        self.assertEqual(cleaned["USERPROFILE"], base["USERPROFILE"])
        for name in (
            "PYTHONHOME",
            "PYTHONPATH",
            "PYTHONEXECUTABLE",
            "PYTHONSTARTUP",
            "VIRTUAL_ENV",
        ):
            self.assertNotIn(name, cleaned)
        self.assertIn("PYTHONHOME", base)

    def test_agent_process_environment_keeps_home_and_redirects_temp(self):
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            base = {
                "PATH": r"D:\QGIS\bin;C:\Windows\System32",
                "USERPROFILE": r"C:\Users\Lenovo",
                "APPDATA": r"C:\Users\Lenovo\AppData\Roaming",
                "PYTHONHOME": r"D:\QGIS\apps\Python312",
                "PYTHONEXECUTABLE": r"D:\QGIS\bin\python3.exe",
                "TEMP": r"C:\Users\Lenovo\AppData\Local\Temp",
            }
            env = agent_process_environment(
                base,
                root,
                r"D:\anaconda3\Scripts\uvx.exe",
                knowledge_url="http://127.0.0.1:5012/",
            )
            self.assertEqual(env["USERPROFILE"], r"C:\Users\Lenovo")
            self.assertEqual(
                env["APPDATA"],
                r"C:\Users\Lenovo\AppData\Roaming",
            )
            self.assertNotIn("PYTHONHOME", env)
            self.assertNotIn("PYTHONEXECUTABLE", env)
            temp = root / ".runtime" / "mcp-temp"
            self.assertTrue(temp.is_dir())
            for name in ("TEMP", "TMP", "TMPDIR"):
                self.assertEqual(env[name], str(temp))
            self.assertEqual(env["UVX_PATH"], r"D:\anaconda3\Scripts\uvx.exe")
            self.assertEqual(
                env["GEOPAPER_KNOWLEDGE_URL"],
                "http://127.0.0.1:5012",
            )
            self.assertEqual(env["PYTHONUNBUFFERED"], "1")
            self.assertEqual(env["PYTHONIOENCODING"], "utf-8")

    def test_report_process_environment_sets_only_project_source_path(self):
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary) / "project"
            (root / "src").mkdir(parents=True)
            base = {
                "USERPROFILE": r"C:\Users\Lenovo",
                "PYTHONHOME": r"D:\QGIS\apps\Python312",
                "PYTHONPATH": r"D:\QGIS\apps\grass\etc\python;",
                "PYTHONEXECUTABLE": r"D:\QGIS\bin\python3.exe",
            }
            env = report_process_environment(base, root)
            self.assertEqual(env["USERPROFILE"], r"C:\Users\Lenovo")
            self.assertNotIn("PYTHONHOME", env)
            self.assertNotIn("PYTHONEXECUTABLE", env)
            self.assertEqual(env["PYTHONPATH"], str(root / "src"))
            self.assertEqual(env["PYTHONUNBUFFERED"], "1")
            self.assertEqual(env["PYTHONIOENCODING"], "utf-8")


if __name__ == "__main__":
    unittest.main()
