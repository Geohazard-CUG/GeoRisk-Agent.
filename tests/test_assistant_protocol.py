import io
import json
import tempfile
import unittest
from pathlib import Path

from assistant_protocol import (
    EVENT_PREFIX,
    EventLogger,
    TeeCapturedTextStream,
    extract_artifacts,
    knowledge_citations_from_tool_output,
    merge_knowledge_citations,
    merge_web_citations,
    parse_final_message,
    parse_final_payload,
    resolve_knowledge_citations,
)
from landslide_ai_agent.project import create_project


class AssistantProtocolTests(unittest.TestCase):
    def test_log_is_one_json_record_per_line(self):
        with tempfile.TemporaryDirectory() as temporary:
            project_root = Path(temporary) / "项目"
            create_project(project_root, "日志项目")
            stream = io.StringIO()
            logger = EventLogger(
                project_root,
                event_stream=stream,
            )
            logger.emit(
                "tool_end",
                status="success",
                stage="execution",
                name="demo_tool",
                duration_ms=12,
                message="完成",
                data={
                    "api_key": "secret",
                    "rows": 3,
                    "note": "Authorization: Bearer abc123",
                },
            )
            lines = (
                project_root / "logs" / "log.txt"
            ).read_text(encoding="utf-8").splitlines()
            self.assertEqual(len(lines), 1)
            record = json.loads(lines[0])
            self.assertEqual(record["event"], "tool_end")
            self.assertEqual(record["status"], "success")
            self.assertEqual(record["data"]["api_key"], "***")
            self.assertNotIn(
                "abc123",
                record["data"]["note"],
            )
            self.assertTrue(
                stream.getvalue().startswith(EVENT_PREFIX)
            )

    def test_large_payload_is_externalized_without_breaking_log(self):
        with tempfile.TemporaryDirectory() as temporary:
            project_root = Path(temporary) / "项目"
            create_project(project_root, "日志项目")
            logger = EventLogger(project_root)
            logger.emit(
                "stdout",
                status="running",
                name="stdout",
                message="大输出",
                data={"raw": "x" * 20000},
            )
            log_line = (
                project_root / "logs" / "log.txt"
            ).read_text(encoding="utf-8").strip()
            record = json.loads(log_line)
            payload_ref = Path(record["data"]["payload_ref"])
            self.assertTrue(payload_ref.is_file())
            self.assertEqual(
                record["data"]["payload_sha256"],
                __import__("hashlib").sha256(
                    payload_ref.read_bytes()
                ).hexdigest(),
            )

    def test_final_message_is_limited_to_headline_and_two_notes(self):
        headline, notes = parse_final_message(
            json.dumps(
                {
                    "headline": "制图完成",
                    "notes": ["一", "二", "三"],
                },
                ensure_ascii=False,
            )
        )
        self.assertEqual(headline, "制图完成")
        self.assertEqual(notes, ["一", "二"])

    def test_final_payload_preserves_legacy_task_contract(self):
        payload = parse_final_payload(
            json.dumps(
                {
                    "headline": "分析完成",
                    "notes": ["缺少降雨因子", "仅使用可用因子"],
                    "body": ["不应进入任务回答"],
                    "citations": [{"citation_id": "doc-a#c001"}],
                },
                ensure_ascii=False,
            )
        )
        self.assertEqual(payload["mode"], "task")
        self.assertEqual(payload["headline"], "分析完成")
        self.assertEqual(payload["notes"], ["缺少降雨因子", "仅使用可用因子"])
        self.assertEqual(payload["body"], [])
        self.assertEqual(payload["citations"], [])

    def test_knowledge_payload_limits_body_and_drops_untrusted_fields(self):
        payload = parse_final_payload(
            json.dumps(
                {
                    "mode": "knowledge",
                    "headline": "信息量法用于评价因子贡献",
                    "body": [
                        "第一段\n\n继续第一段",
                        "第二段",
                        "第三段",
                        "第四段应被截断",
                    ],
                    "citations": [
                        {
                            "citation_id": "doc-a#c001",
                            "page_id": "methods/information-value",
                            "page_version": 2,
                            "evidence_url": "http://evil.example/a",
                            "snippet": "模型不应自行提供片段",
                        }
                    ],
                },
                ensure_ascii=False,
            )
        )
        self.assertEqual(payload["mode"], "knowledge")
        self.assertEqual(
            payload["body"],
            ["第一段", "继续第一段", "第二段"],
        )
        self.assertEqual(
            payload["citations"],
            [
                {
                    "citation_id": "doc-a#c001",
                    "page_id": "methods/information-value",
                    "page_version": 2,
                }
            ],
        )

    def test_resolved_citations_only_use_authoritative_tool_catalog(self):
        tool_output = json.dumps(
            {
                "status": "success",
                "query": "信息量法",
                "results": [
                    {
                        "page_id": "methods/information-value",
                        "title": "信息量法",
                        "version": 2,
                        "citations": [
                            {
                                "citation_id": "doc-a#c001",
                                "page_id": "methods/information-value",
                                "page_title": "信息量法",
                                "page_version": 2,
                                "doc_id": "doc-a",
                                "doc_title": "地质灾害易发性评价",
                                "section": "方法",
                                "chunk_ref": "c001",
                                "snippet": "固定原文片段",
                                "evidence_url": (
                                    "http://127.0.0.1:5000/knowledge/"
                                    "evidence/doc-a/c001"
                                ),
                            }
                        ],
                    }
                ],
            },
            ensure_ascii=False,
        )
        extracted = knowledge_citations_from_tool_output(tool_output)
        self.assertEqual(len(extracted), 1)
        self.assertEqual(extracted[0]["citation_id"], "doc-a#c001")
        self.assertEqual(extracted[0]["page_title"], "信息量法")
        catalog: list[dict] = []
        merge_knowledge_citations(catalog, tool_output)
        merge_knowledge_citations(catalog, tool_output)
        self.assertEqual(len(catalog), 1)

        resolved = resolve_knowledge_citations(
            [
                {
                    "citation_id": "doc-fake#c999",
                    "evidence_url": "http://evil.example/a",
                }
            ],
            catalog,
        )
        self.assertEqual(len(resolved), 1)
        self.assertEqual(resolved[0]["citation_id"], "doc-a#c001")
        self.assertEqual(
            resolved[0]["evidence_url"],
            "http://127.0.0.1:5000/knowledge/evidence/doc-a/c001",
        )
        self.assertNotIn("evil.example", json.dumps(resolved))

    def test_table_citation_gets_loopback_links_and_preview_metadata(self):
        service = "http://127.0.0.1:5000"
        tool_output = json.dumps(
            {
                "status": "success",
                "query": "滑坡分类有哪些",
                "service": service,
                "results": [
                    {
                        "page_id": "document/doc-demo/n0400",
                        "title": "表 F.1 滑坡分类",
                        "version": 1,
                        "node_type": "table",
                        "table": {
                            "caption": "表 F.1 滑坡分类",
                            "headers": ["划分依据", "名称类别", "特征说明"],
                            "row_count": 23,
                            "column_count": 3,
                            "rows": [
                                [
                                    {
                                        "text": "物质组成",
                                        "rowspan": 2,
                                        "colspan": 1,
                                    }
                                ]
                            ],
                        },
                        "citations": [
                            {
                                "citation_id": "doc-demo#c122#n0400",
                                "page_id": "document/doc-demo/n0400",
                                "page_title": "表 F.1 滑坡分类",
                                "page_version": 1,
                                "doc_id": "doc-demo",
                                "doc_title": "地灾评价规范",
                                "doc_type": "paper",
                                "section": "F.2 滑坡分类",
                                "chunk_ref": "c122",
                                "label": "表 F.1 滑坡分类",
                                "snippet": "滑坡分类表",
                                "evidence_url": (
                                    "/knowledge/evidence/doc-demo/c122"
                                    "?section=F.2%20%E6%BB%91%E5%9D%A1"
                                    "%E5%88%86%E7%B1%BB"
                                ),
                                "evidence_path": (
                                    "/api/knowledge/evidence/doc-demo/c122"
                                    "?section=F.2%20%E6%BB%91%E5%9D%A1"
                                    "%E5%88%86%E7%B1%BB"
                                ),
                            }
                        ],
                    }
                ],
            },
            ensure_ascii=False,
        )

        catalog: list[dict] = []
        merge_knowledge_citations(catalog, tool_output)
        resolved = resolve_knowledge_citations(
            [{"citation_id": "doc-demo#c122#n0400"}],
            catalog,
        )

        self.assertEqual(len(resolved), 1)
        citation = resolved[0]
        self.assertEqual(
            citation["evidence_url"],
            f"{service}/knowledge/evidence/doc-demo/c122"
            "?section=F.2%20%E6%BB%91%E5%9D%A1%E5%88%86%E7%B1%BB",
        )
        self.assertEqual(
            citation["evidence_api_url"],
            f"{service}/api/knowledge/evidence/doc-demo/c122"
            "?section=F.2%20%E6%BB%91%E5%9D%A1%E5%88%86%E7%B1%BB",
        )
        self.assertEqual(citation["node_type"], "table")
        self.assertEqual(
            citation["table"],
            {
                "caption": "表 F.1 滑坡分类",
                "row_count": 23,
                "column_count": 3,
            },
        )
        self.assertNotIn("rows", citation["table"])

    def test_artifact_path_truth_is_extracted(self):
        with tempfile.TemporaryDirectory() as temporary:
            raster = Path(temporary) / "result.tif"
            raster.write_bytes(b"x")
            output = json.dumps(
                {
                    "outputs": {
                        "class_raster": str(raster),
                        "missing_model": str(
                            Path(temporary) / "missing.joblib"
                        ),
                    }
                }
            )
            artifacts = extract_artifacts(output)
            self.assertTrue(artifacts)
            self.assertTrue(artifacts[0]["exists"])

    def test_workflow_and_report_artifacts_use_unified_fields(self):
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary) / "run"
            figures = root / "figures"
            reports = root / "reports"
            figures.mkdir(parents=True)
            reports.mkdir(parents=True)
            figure = figures / "roc_curve.png"
            summary = reports / "evaluation_summary.json"
            class_raster = root / "class.tif"
            report_docx = reports / "地质灾害风险简报.docx"
            python_executable = Path(temporary) / "python.exe"
            for path in (
                figure,
                summary,
                class_raster,
                report_docx,
                python_executable,
            ):
                path.write_bytes(b"result")
            output = json.dumps(
                {
                    "output_root": str(root),
                    "prediction": {
                        "class_raster": str(class_raster),
                    },
                    "figures": [str(figure)],
                    "report": {
                        "summary_json": str(summary),
                    },
                    "report_path": str(report_docx),
                    "payload_path": str(summary),
                    "python_executable": str(python_executable),
                },
                ensure_ascii=False,
            )
            artifacts = extract_artifacts(output)
            by_path = {
                Path(item["path"]).name: item for item in artifacts
            }
            self.assertEqual(
                set(by_path),
                {
                    "roc_curve.png",
                    "evaluation_summary.json",
                    "class.tif",
                    "地质灾害风险简报.docx",
                },
            )
            for item in artifacts:
                self.assertTrue(item["label"])
                self.assertTrue(item["kind"])
                self.assertTrue(item["exists"])
            self.assertEqual(by_path["roc_curve.png"]["kind"], "chart")
            self.assertEqual(by_path["class.tif"]["kind"], "raster")
            self.assertEqual(
                by_path["地质灾害风险简报.docx"]["kind"],
                "report",
            )
            self.assertNotIn(str(root), {
                item["path"] for item in artifacts
            })
            self.assertNotIn(
                str(python_executable.resolve()),
                {item["path"] for item in artifacts},
            )

    def test_terminal_tee_preserves_output_and_writes_log(self):
        with tempfile.TemporaryDirectory() as temporary:
            project_root = Path(temporary) / "项目"
            create_project(project_root, "日志项目")
            logger = EventLogger(project_root)
            forwarded = io.StringIO()
            stream = TeeCapturedTextStream(
                logger,
                "stdout",
                forwarded,
            )
            stream.write("普通输出\n")
            self.assertEqual(forwarded.getvalue(), "普通输出\n")
            log_line = (
                project_root / "logs" / "log.txt"
            ).read_text(encoding="utf-8").strip()
            self.assertEqual(json.loads(log_line)["message"], "普通输出")

    def test_web_citations_keep_public_source_url_and_trusted_snippet(self):
        tool_output = json.dumps(
            {
                "status": "success",
                "provider": "Tavily",
                "results": [
                    {
                        "title": "公开研究",
                        "url": "https://example.org/research",
                        "content": "检索工具返回的摘要",
                    }
                ],
            },
            ensure_ascii=False,
        )
        catalog: list[dict] = []
        merge_web_citations(catalog, tool_output)
        self.assertEqual(len(catalog), 1)
        resolved = resolve_knowledge_citations(
            [
                {
                    "citation_id": catalog[0]["citation_id"],
                    "evidence_url": "https://evil.example/fake",
                }
            ],
            catalog,
        )
        self.assertEqual(len(resolved), 1)
        self.assertEqual(resolved[0]["source_type"], "web")
        self.assertEqual(
            resolved[0]["evidence_url"],
            "https://example.org/research",
        )
        self.assertEqual(
            resolved[0]["snippet"],
            "检索工具返回的摘要",
        )
        self.assertNotIn("evil.example", json.dumps(resolved))


if __name__ == "__main__":
    unittest.main()
