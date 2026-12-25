import unittest
from pathlib import Path

from agent import SYSTEM_PROMPT


class AgentPromptTests(unittest.TestCase):
    def test_obsolete_guidance_is_removed(self):
        compact = "".join(SYSTEM_PROMPT.split())
        for phrase in (
            "不再使用自适应断点",
            "20% 等比例",
            "不要生成或恢复旧版自动专题图",
            "成果覆盖、路径登记及工作配置修改",
        ):
            with self.subTest(phrase=phrase):
                self.assertNotIn("".join(phrase.split()), compact)

    def test_core_routes_and_boundaries_are_retained(self):
        compact = "".join(SYSTEM_PROMPT.split())
        for phrase in (
            "get_project_info",
            "get_layers",
            "极低 15%、低 40%、中 25%、高 15%、极高 5%",
            "reports/report_layout.png",
            "get_latest_result_figures",
            "search_knowledge",
            "search_web",
            '"mode":"knowledge"',
            "第 11 条任务格式",
            "只绑定一个研究项目",
            "尚未输入灾害点数据",
        ):
            with self.subTest(phrase=phrase):
                self.assertIn("".join(phrase.split()), compact)

    def test_prompt_stays_compact_and_is_loaded(self):
        self.assertLessEqual(len(SYSTEM_PROMPT), 3500)
        source = (
            Path(__file__).resolve().parents[1] / "agent.py"
        ).read_text(encoding="utf-8")
        self.assertIn('"content": SYSTEM_PROMPT,', source)


if __name__ == "__main__":
    unittest.main()
