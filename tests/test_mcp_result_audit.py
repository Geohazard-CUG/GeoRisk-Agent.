import json
import tempfile
import unittest
from pathlib import Path

from mcp_result_audit import audit_processing_result


class ProcessingResultAuditTests(unittest.TestCase):
    def test_batch_missing_output_overrides_reported_success(self):
        with tempfile.TemporaryDirectory() as temporary:
            missing = Path(temporary) / "missing" / "class2.tif"
            payload = {
                "algorithm": "gdal:rastercalculator",
                "results": [
                    {
                        "index": 0,
                        "status": "success",
                        "result": {"OUTPUT": str(missing)},
                        "warnings": ["Traceback ...", "error code 1"],
                        "warning_count": 2,
                    }
                ],
            }
            output, issues = audit_processing_result(
                "execute_processing_batch",
                json.dumps(payload),
            )
            audited = json.loads(output.split("\n", 1)[1])
            self.assertEqual(audited["status"], "error")
            self.assertEqual(audited["results"][0]["status"], "error")
            self.assertEqual(
                audited["results"][0]["reported_status"],
                "success",
            )
            self.assertTrue(any("不存在" in issue for issue in issues))

    def test_existing_output_with_failure_warning_is_error(self):
        with tempfile.TemporaryDirectory() as temporary:
            output_file = Path(temporary) / "result.tif"
            output_file.write_bytes(b"not-a-real-raster")
            payload = {
                "algorithm": "native:rastercalc",
                "result": {"OUTPUT": str(output_file)},
                "warnings": ["Traceback ..."],
                "warning_count": 1,
            }
            output, issues = audit_processing_result(
                "execute_processing",
                json.dumps(payload),
            )
            audited = json.loads(output.split("\n", 1)[1])
            self.assertEqual(audited["status"], "error")
            self.assertTrue(issues)

    def test_existing_output_without_failure_warning_is_success(self):
        with tempfile.TemporaryDirectory() as temporary:
            output_file = Path(temporary) / "result.tif"
            output_file.write_bytes(b"ok")
            payload = {
                "algorithm": "native:rastercalc",
                "result": {"OUTPUT": str(output_file)},
            }
            output, issues = audit_processing_result(
                "execute_processing",
                json.dumps(payload),
            )
            self.assertTrue(output.startswith("{"))
            self.assertEqual(issues, [])

    def test_non_processing_tool_is_untouched(self):
        text = '{"status": "success"}'
        output, issues = audit_processing_result("get_layers", text)
        self.assertEqual(output, text)
        self.assertEqual(issues, [])


if __name__ == "__main__":
    unittest.main()
