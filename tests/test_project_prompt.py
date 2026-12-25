import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from qgis_plugin.landslide_ai_qgis.project_prompt import (
    parse_new_project_source_request,
)


class NewProjectSourcePromptTests(unittest.TestCase):
    def test_quoted_windows_path_requires_new_project_binding(self):
        with tempfile.TemporaryDirectory() as temporary:
            source = Path(temporary) / "工程 数据"
            source.mkdir()
            parsed = parse_new_project_source_request(
                f'把 "{source}" 作为新研究区数据输入，项目命名为 三峡新测区'
            )
            self.assertIsNotNone(parsed)
            self.assertEqual(
                Path(parsed["source_dir"]).resolve(),
                source.resolve(),
            )
            self.assertEqual(parsed["suggested_name"], "三峡新测区")

    def test_generic_request_is_not_hijacked(self):
        self.assertIsNone(
            parse_new_project_source_request("请检查当前研究项目的工程数据")
        )
        self.assertIsNone(
            parse_new_project_source_request("加载 landslide_point.shp")
        )
        self.assertIsNone(
            parse_new_project_source_request(
                r"把 D:\外部数据 作为当前项目数据源"
            )
        )

    def test_desktop_folder_before_comma_creates_new_project_intent(self):
        with tempfile.TemporaryDirectory() as temporary:
            desktop = Path(temporary)
            source = desktop / "三峡库区工程数据"
            source.mkdir()
            with patch(
                "qgis_plugin.landslide_ai_qgis.project_prompt._desktop_directories",
                return_value=[desktop],
            ):
                parsed = parse_new_project_source_request(
                    "把桌面上的三峡库区工程数据文件夹，作为新研究区数据输入，"
                    "项目命名为 三峡测试区"
                )
            self.assertIsNotNone(parsed)
            self.assertEqual(Path(parsed["source_dir"]), source.resolve())
            self.assertEqual(parsed["suggested_name"], "三峡测试区")

    def test_missing_folder_returns_actionable_error(self):
        parsed = parse_new_project_source_request(
            r"把 D:\不存在的目录\GeoData 作为新研究区数据输入"
        )
        self.assertIsNotNone(parsed)
        self.assertIsNone(parsed["source_dir"])
        self.assertIn("完整路径", parsed["error"])


if __name__ == "__main__":
    unittest.main()
