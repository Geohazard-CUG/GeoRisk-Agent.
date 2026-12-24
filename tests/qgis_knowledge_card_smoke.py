import os
import sys
from pathlib import Path
from unittest.mock import patch

PROJECT_ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(PROJECT_ROOT))
sys.path.insert(0, str(PROJECT_ROOT / "src"))

from qgis.core import QgsApplication  # noqa: E402
from qgis.PyQt.QtCore import QUrl  # noqa: E402

from qgis_plugin.landslide_ai_qgis.dock_widget import (  # noqa: E402
    KNOWLEDGE_BODY_COLOR,
    KNOWLEDGE_LINK_COLOR,
    LandslideAIDock,
)


class FakeIface:
    @staticmethod
    def mainWindow():
        return None


def main() -> None:
    app = QgsApplication([], False)
    app.initQgis()
    dock = LandslideAIDock(
        FakeIface(),
        None,
        PROJECT_ROOT / "qgis_plugin" / "landslide_ai_qgis",
    )
    evidence_url = (
        "http://127.0.0.1:5000/knowledge/evidence/doc-demo/c001"
    )
    evidence_api_url = (
        "http://127.0.0.1:5000/api/knowledge/evidence/doc-demo/c001"
    )
    dock._handle_event(
        {
            "event": "request",
            "status": "running",
            "name": "user_request",
            "task_id": "T-knowledge-card",
            "message": "信息量法的适用条件是什么",
        }
    )
    dock._handle_event(
        {
            "event": "tool_start",
            "status": "running",
            "name": "search_knowledge",
            "message": "正在查询知识库",
            "data": {
                "arguments": {
                    "query": "信息量法适用条件",
                    "hazards": ["滑坡"],
                    "limit": 3,
                }
            },
        }
    )
    dock._handle_event(
        {
            "event": "tool_end",
            "status": "success",
            "name": "search_knowledge",
            "message": "查询知识库完成",
        }
    )
    dock._handle_event(
        {
            "event": "task_end",
            "status": "success",
            "name": "assistant",
            "message": "信息量法用于评价各因子的贡献",
            "duration_ms": 1200,
            "data": {
                "mode": "knowledge",
                "notes": [],
                "body": [
                    "信息量法用于评价各因子对滑坡发生的贡献。",
                    "它依赖稳定的训练样本，结论不宜直接外推到其他研究区。",
                ],
                "citations": [
                    {
                        "citation_id": "doc-demo#c001",
                        "page_id": "methods/information-value",
                        "page_title": "信息量法",
                        "page_version": 2,
                        "doc_id": "doc-demo",
                        "doc_title": "地质灾害易发性评价示例",
                        "section": "方法",
                        "chunk_ref": "c001",
                        "snippet": "固定原文片段。",
                        "evidence_url": evidence_url,
                        "evidence_api_url": evidence_api_url,
                        "node_type": "table",
                        "table": {
                            "caption": "表 F.1 滑坡分类",
                            "row_count": 2,
                            "column_count": 2,
                        },
                    }
                ],
            },
            "artifacts": [],
        }
    )

    text = dock.log.toPlainText()
    rendered = dock.log.toHtml()
    assert "信息量法用于评价" in text
    assert "依据 1 条 ⌄" in text
    assert "知识库 · 已审核" not in text
    assert "注意：" not in text
    assert "✓ 成功" not in text
    assert "查看原文" not in text
    assert dock.status_detail.text() == ""
    assert KNOWLEDGE_BODY_COLOR in rendered
    assert KNOWLEDGE_LINK_COLOR in rendered

    body_indent = None
    block = dock.log.document().findBlockByNumber(0)
    while block.isValid():
        if block.text().strip() == "信息量法用于评价各因子对滑坡发生的贡献。":
            body_indent = block.blockFormat().textIndent()
            break
        block = block.next()
    assert body_indent is not None and body_indent >= 29.0, body_indent
    screenshot_path = os.getenv("QGIS_KNOWLEDGE_SCREENSHOT")
    if screenshot_path:
        dock.resize(620, 760)
        dock.show()
        app.processEvents()
        dock.grab().save(f"{screenshot_path}-collapsed.png")

    dock._handle_result_link(QUrl("landslide-knowledge://toggle"))
    expanded = dock.log.toPlainText()
    assert "收起依据 ⌃" in expanded
    assert "信息量法 · v2" in expanded
    assert "固定原文片段。" in expanded
    assert "doc-demo#c001" in expanded
    assert "查看原文 ↗" in expanded
    assert "预览表格 ⌄" in expanded
    if screenshot_path:
        app.processEvents()
        dock.grab().save(f"{screenshot_path}-expanded.png")

    table_preview = {
        "caption": "表 F.1 滑坡分类",
        "headers": ["划分依据", "名称类别"],
        "row_count": 3,
        "column_count": 2,
        "rows": [
            [
                {"text": "划分依据", "header": True},
                {"text": "名称类别", "header": True},
            ],
            [
                {"text": "物质组成", "rowspan": 2},
                {"text": "土质滑坡"},
            ],
            [
                {"text": "岩质滑坡"},
            ],
        ],
    }
    with patch.object(
        dock,
        "_fetch_evidence_table",
        return_value=table_preview,
    ) as fetch_table:
        dock._handle_result_link(QUrl("landslide-knowledge://table/0"))
    fetch_table.assert_called_once_with(evidence_api_url)
    table_text = dock.log.toPlainText()
    assert "收起表格 ⌃" in table_text
    assert "表 F.1 滑坡分类" in table_text
    assert "物质组成" in table_text
    assert "土质滑坡" in table_text
    assert "岩质滑坡" in table_text
    assert "3 行 · 2 列" in table_text
    assert "0" in dock._knowledge_tables_expanded
    if screenshot_path:
        app.processEvents()
        dock.grab().save(f"{screenshot_path}-table.png")

    dock._handle_result_link(QUrl("landslide-knowledge://table/0"))
    collapsed_table = dock.log.toPlainText()
    assert "预览表格 ⌄" in collapsed_table
    assert "土质滑坡" not in collapsed_table

    with patch(
        "qgis_plugin.landslide_ai_qgis.dock_widget."
        "QDesktopServices.openUrl"
    ) as open_url:
        dock._handle_result_link(
            QUrl("landslide-knowledge://evidence/0")
        )
    assert open_url.call_args.args[0].toString() == evidence_url

    dock._handle_result_link(QUrl("landslide-knowledge://toggle"))
    collapsed = dock.log.toPlainText()
    assert "依据 1 条 ⌄" in collapsed
    assert "查看原文" not in collapsed
    dock.close()
    print("knowledge card smoke: ok")


if __name__ == "__main__":
    main()
