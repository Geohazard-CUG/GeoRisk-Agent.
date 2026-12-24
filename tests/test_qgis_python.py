import unittest
from unittest.mock import AsyncMock, patch

from landslide_ai_agent.qgis_python import (
    execute_qgis_python,
    validate_qgis_python_code,
)


class QgisPythonTests(unittest.IsolatedAsyncioTestCase):
    def test_allows_normal_pyqgis_code(self):
        validate_qgis_python_code(
            """
from qgis.core import QgsProject
layers = QgsProject.instance().mapLayers()
print(len(layers))
"""
        )

    def test_rejects_host_and_dynamic_operations(self):
        invalid_snippets = (
            "import os\nos.system('whoami')",
            "from subprocess import run\nrun(['whoami'])",
            "eval('1 + 1')",
            "open('result.txt', 'w').write('x')",
            "print(object.__class__)",
            "path.unlink()",
        )
        for code in invalid_snippets:
            with self.subTest(code=code):
                with self.assertRaises(ValueError):
                    validate_qgis_python_code(code)

    async def test_execution_creates_checkpoint_first(self):
        calls = AsyncMock(
            side_effect=[
                {"name": "checkpoint"},
                {"stdout": "ok", "elapsed_seconds": 0.1},
            ]
        )
        with patch(
            "landslide_ai_agent.mapping._call_mcp_json",
            new=calls,
        ):
            result = await execute_qgis_python(
                object(),
                code="print('ok')",
                purpose="验证 QGIS Python 控制台",
                timeout=10,
            )

        self.assertEqual(result["status"], "success")
        self.assertNotIn("executed_code", result)
        self.assertEqual(result["code_chars"], len("print('ok')"))
        self.assertEqual(calls.await_count, 2)
        first_args = calls.await_args_list[0].args
        second_args = calls.await_args_list[1].args
        self.assertEqual(first_args[1], "create_checkpoint")
        self.assertEqual(second_args[1], "execute_code")
        self.assertEqual(second_args[2]["timeout"], 10)

    async def test_purpose_is_required(self):
        with self.assertRaises(ValueError):
            await execute_qgis_python(
                object(),
                code="print('ok')",
                purpose="",
            )


if __name__ == "__main__":
    unittest.main()
