import json
import os
import unittest
from unittest.mock import patch
from urllib.error import URLError

from model_tools import search_geopaper_knowledge


class _FakeResponse:
    def __init__(self, payload: dict):
        self.body = json.dumps(payload, ensure_ascii=False).encode("utf-8")

    def __enter__(self):
        return self

    def __exit__(self, exc_type, exc, traceback):
        return False

    def read(self):
        return self.body


class KnowledgeServiceTests(unittest.TestCase):
    def test_search_posts_compact_query_to_loopback_service(self):
        response = {
            "status": "success",
            "query": "信息量法 适用条件",
            "result_count": 1,
            "results": [
                {
                    "page_id": "methods/information-value",
                    "title": "信息量法",
                    "version": 1,
                    "citations": [],
                }
            ],
        }
        with patch.dict(
            os.environ,
            {"GEOPAPER_KNOWLEDGE_URL": "http://127.0.0.1:5000/"},
            clear=False,
        ):
            with patch(
                "model_tools.urlopen",
                return_value=_FakeResponse(response),
            ) as mocked:
                result = search_geopaper_knowledge(
                    {
                        "query": "  信息量法   适用条件 ",
                        "hazards": ["滑坡", "滑坡", "崩塌"],
                        "regions": "秭归，三峡库区",
                        "limit": 99,
                    }
                )
        self.assertEqual(result["status"], "success")
        self.assertEqual(result["service"], "http://127.0.0.1:5000")
        self.assertEqual(len(result["results"]), 1)
        request = mocked.call_args.args[0]
        self.assertEqual(
            request.full_url,
            "http://127.0.0.1:5000/api/knowledge/search",
        )
        sent = json.loads(request.data.decode("utf-8"))
        self.assertEqual(sent["query"], "信息量法 适用条件")
        self.assertEqual(sent["hazards"], ["滑坡", "崩塌"])
        self.assertEqual(sent["regions"], ["秭归", "三峡库区"])
        self.assertEqual(sent["limit"], 5)

    def test_non_loopback_service_is_rejected(self):
        with patch.dict(
            os.environ,
            {"GEOPAPER_KNOWLEDGE_URL": "http://example.com:5000"},
            clear=False,
        ):
            with patch("model_tools.urlopen") as mocked:
                result = search_geopaper_knowledge(
                    {"query": "概率校准"}
                )
        self.assertEqual(result["status"], "failed")
        self.assertEqual(result["results"], [])
        self.assertIn("本机地址", result["message"])
        mocked.assert_not_called()

    def test_unavailable_service_returns_clean_failure(self):
        with patch.dict(
            os.environ,
            {"GEOPAPER_KNOWLEDGE_URL": "http://127.0.0.1:5000"},
            clear=False,
        ):
            with patch(
                "model_tools.urlopen",
                side_effect=URLError("connection refused"),
            ):
                result = search_geopaper_knowledge(
                    {"query": "滑坡易发性"}
                )
        self.assertEqual(result["status"], "failed")
        self.assertEqual(result["results"], [])
        self.assertIn("无法连接 geopaper 知识服务", result["message"])
        self.assertIn("未取得知识库内容", result["message"])

    def test_empty_query_is_rejected_without_request(self):
        with patch("model_tools.urlopen") as mocked:
            result = search_geopaper_knowledge({"query": "   "})
        self.assertEqual(result["status"], "failed")
        self.assertEqual(result["results"], [])
        self.assertIn("不能为空", result["message"])
        mocked.assert_not_called()


if __name__ == "__main__":
    unittest.main()
