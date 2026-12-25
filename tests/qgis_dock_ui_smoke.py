import os
import json
from pathlib import Path
import shutil
import sys
import tempfile
import threading
from unittest.mock import patch


PROJECT_ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(PROJECT_ROOT))
sys.path.insert(0, str(PROJECT_ROOT / "src"))

from qgis.core import (  # noqa: E402
    QgsApplication,
    QgsProject,
    QgsVectorLayer,
)
from qgis.PyQt.QtCore import QProcess, Qt, QUrl  # noqa: E402
from qgis.PyQt.QtTest import QTest  # noqa: E402
from qgis.PyQt.QtGui import (  # noqa: E402
    QColor,
    QImage,
    QTextDocument,
)
from qgis.PyQt.QtWidgets import (  # noqa: E402
    QLabel,
    QMessageBox,
    QTextBrowser,
)

from qgis_plugin.landslide_ai_qgis.dock_widget import (  # noqa: E402
    KNOWLEDGE_BODY_COLOR,
    KNOWLEDGE_LINK_COLOR,
    LandslideAIDock,
    LayerManagerDialog,
    PreprocessingDialog,
    _qprocess_environment,
    _system_environment_dict,
)
from qgis_plugin.landslide_ai_qgis.preprocessing_dialog import (  # noqa: E402
    PreprocessingAdvancedDialog,
)
from qgis_plugin.landslide_ai_qgis.backend import (  # noqa: E402
    agent_process_environment,
    report_process_environment,
)
from qgis_plugin.landslide_ai_qgis.project_dialog import (  # noqa: E402
    ProjectManagerDialog,
)
from landslide_ai_agent import project as project_meta  # noqa: E402


def chain_texts(dock) -> list[str]:
    texts: list[str] = []
    for index in range(dock.chain_layout.count()):
        widget = dock.chain_layout.itemAt(index).widget()
        if widget is None:
            continue
        if isinstance(widget, QLabel):
            texts.append(widget.text())
        texts.extend(
            label.text() for label in widget.findChildren(QLabel)
        )
    return texts


def wait_for_mapping_prepare(dialog, timeout_ms: int = 3000) -> None:
    for _ in range(max(1, timeout_ms // 10)):
        if not dialog._mapping_busy:
            return
        QTest.qWait(10)
    raise AssertionError("因子映射后台准备超时")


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
    agent_actions = [
        action.text() for action in dock.agent_menu.actions()
    ]
    assert "启动智能体" in agent_actions
    assert "停止智能体" in agent_actions
    config_actions = [
        action.text() for action in dock.config_menu.actions()
    ]
    assert "研究项目管理..." in config_actions
    assert "程序目录与解释器..." in config_actions
    assert "研究区设置..." in config_actions
    assert dock.current_area_button.text() == "项目"
    tip = dock.current_area_button.toolTip()
    assert "新建、打开或切换" in tip
    assert "迁移" not in tip
    function_actions = [
        action.text() for action in dock.function_menu.actions()
    ]
    assert "手动分级阈值..." in function_actions
    assert "快速任务" in function_actions
    assert "当前栅格渲染" in function_actions
    assert "地图与成果" in function_actions
    map_menu = next(
        action.menu()
        for action in dock.function_menu.actions()
        if action.text() == "地图与成果"
    )
    assert "历史记录..." in [
        action.text() for action in map_menu.actions()
    ]
    assert "查看评价报告" in [
        action.text() for action in map_menu.actions()
    ]
    assert "图层管理（加载/移除）..." in [
        action.text() for action in map_menu.actions()
    ]
    quick_menu = next(
        action.menu()
        for action in dock.function_menu.actions()
        if action.text() == "快速任务"
    )
    assert "准备工程数据集..." in [
        action.text() for action in quick_menu.actions()
    ]
    preprocessing_root = Path(
        tempfile.mkdtemp(prefix="landslide-preprocess-smoke-")
    )
    try:
        project_meta.create_project(preprocessing_root, "数据准备项目")
        pending_state = {"pending": False}

        def fake_prepare(folder, mapping_path, *, overwrite=False):
            target = Path(mapping_path).resolve()
            existed = target.is_file()
            target.parent.mkdir(parents=True, exist_ok=True)
            target.write_bytes(b"placeholder")
            core_files = {
                "landslide_label": "landslide_label.tif",
                "elevation": "elevation.tif",
                "slope": "slope.tif",
                "rainfall": "rainfall.tif",
            }
            labels = {
                "landslide_label": "滑坡标签",
                "elevation": "高程",
                "slope": "坡度",
                "rainfall": "降雨",
            }
            source = Path(folder).resolve()
            files = [
                {
                    "name": filename,
                    "path": str(source / filename),
                    "extension": ".tif",
                    "status": "excel_mapped",
                    "role": role,
                    "role_label": labels[role],
                }
                for role, filename in core_files.items()
            ]
            custom_factors = []
            ignored_files = []
            pending_files = []
            issues = []
            pending_rows = []
            if pending_state["pending"]:
                files.append(
                    {
                        "name": "unknown_factor.tif",
                        "path": str(source / "unknown_factor.tif"),
                        "extension": ".tif",
                        "status": "unrecognized",
                        "role": None,
                        "role_label": None,
                    }
                )
                pending_files.append(
                    {
                        "name": "unknown_factor.tif",
                        "path": str(source / "unknown_factor.tif"),
                        "status": "unrecognized",
                    }
                )
                pending_rows.append(
                    {
                        "row": 6,
                        "source_file": "unknown_factor.tif",
                    }
                )
            else:
                custom_path = source / "soil_moisture.tif"
                files.append(
                    {
                        "name": custom_path.name,
                        "path": str(custom_path),
                        "extension": ".tif",
                        "status": "excel_custom",
                        "role": None,
                        "role_label": None,
                        "custom_label": "土壤湿度",
                        "custom_type": "continuous",
                    }
                )
                custom_factors.append(
                    {
                        "path": str(custom_path),
                        "label": "土壤湿度",
                        "type": "continuous",
                    }
                )
                ignored_path = source / "unused.tif"
                files.append(
                    {
                        "name": ignored_path.name,
                        "path": str(ignored_path),
                        "extension": ".tif",
                        "status": "ignored_by_mapping",
                        "role": None,
                        "role_label": None,
                    }
                )
                ignored_files.append(
                    {
                        "name": ignored_path.name,
                        "path": str(ignored_path),
                    }
                )
            return {
                "source_dir": str(source),
                "mapping_path": str(target),
                "mapping_generated": not existed,
                "files": files,
                "recognized_files": {
                    role: str(source / filename)
                    for role, filename in core_files.items()
                },
                "recognized_roles": list(core_files),
                "duplicates": [],
                "pending_files": pending_files,
                "custom_factors": custom_factors,
                "ignored_files": ignored_files,
                "missing_core_roles": [],
                "missing_core_role_labels": [],
                "default_grid_reference": "elevation",
                "excel_mapping": {
                    "file": target.name,
                    "path": str(target),
                    "sheet": "因子映射",
                    "rows": [],
                    "issues": issues,
                    "pending_rows": pending_rows,
                    "skipped_rows": [],
                    "custom_factors": custom_factors,
                    "ignored_files": ignored_files,
                },
            }

        preprocessing = PreprocessingDialog(
            preprocessing_root,
            dock,
            prepare_function=fake_prepare,
        )
        assert preprocessing.windowTitle() == "准备工程数据集"
        assert not hasattr(preprocessing, "table")
        assert preprocessing.width() <= 700
        assert preprocessing.height() <= 500
        assert preprocessing.source_dir_edit.text() == ""
        assert preprocessing.start_button.isEnabled() is False
        assert preprocessing.open_mapping_button.isEnabled() is False
        warnings = []
        with patch.object(
            QMessageBox,
            "warning",
            side_effect=lambda *args, **_kwargs: warnings.append(args),
        ):
            preprocessing._accept_payload()
        assert preprocessing.payload is None
        assert (
            warnings
            and warnings[0][1] == "尚未选择工程数据文件夹"
        )
        source_folder = preprocessing_root / "source"
        source_folder.mkdir()
        for name in (
            "landslide_label.tif",
            "elevation.tif",
            "slope.tif",
            "rainfall.tif",
            "soil_moisture.tif",
            "unused.tif",
            "landslide_point.shp",
        ):
            (source_folder / name).write_bytes(b"placeholder")
        assert preprocessing._apply_source_folder(source_folder)
        wait_for_mapping_prepare(preprocessing)
        expected_mapping = (
            preprocessing_root / "input" / "因子映射.xlsx"
        ).resolve()
        assert preprocessing.mapping_path == expected_mapping
        assert expected_mapping.is_file()
        assert Path(
            preprocessing.scan_result["source_dir"]
        ) == source_folder.resolve()
        assert "映射已就绪" in preprocessing.scan_summary_label.text()
        assert "自定义因子 1" in preprocessing.scan_summary_label.text()
        assert "忽略 1" in preprocessing.scan_summary_label.text()
        assert (
            Path(preprocessing.options["landslide_point_path"])
            == (source_folder / "landslide_point.shp").resolve()
        )
        preprocessing._accept_payload()
        wait_for_mapping_prepare(preprocessing)
        assert preprocessing.payload is not None
        assert (
            Path(preprocessing.payload["mapping_path"])
            == expected_mapping
        )
        assert set(preprocessing.payload["role_map"]) == {
            "landslide_label",
            "elevation",
            "slope",
            "rainfall",
        }
        assert preprocessing.payload["custom_factors"] == [
            {
                "path": str(
                    (source_folder / "soil_moisture.tif").resolve()
                ),
                "label": "土壤湿度",
                "type": "continuous",
            }
        ]
        preprocessing.close()

        pending_state["pending"] = True
        blocked = PreprocessingDialog(
            preprocessing_root,
            dock,
            prepare_function=fake_prepare,
        )
        assert blocked._apply_source_folder(source_folder)
        wait_for_mapping_prepare(blocked)
        assert "待处理文件" in blocked.scan_summary_label.text()
        blocked_warnings = []
        with patch.object(
            QMessageBox,
            "warning",
            side_effect=lambda *args, **_kwargs: (
                blocked_warnings.append(args)
            ),
        ):
            blocked._accept_payload()
            wait_for_mapping_prepare(blocked)
        assert blocked.payload is None
        assert (
            blocked_warnings
            and blocked_warnings[0][1] == "还不能开始数据准备"
        )
        blocked.close()
        pending_state["pending"] = False

        reused = PreprocessingDialog(
            preprocessing_root,
            dock,
            prepare_function=fake_prepare,
        )
        assert reused._apply_source_folder(source_folder)
        wait_for_mapping_prepare(reused)
        assert "已复用项目内保存的映射表" in (
            reused.scan_summary_label.text()
        )
        reused.close()

        mapping_started = threading.Event()
        mapping_release = threading.Event()

        def slow_prepare(*args, **kwargs):
            mapping_started.set()
            if not mapping_release.wait(3):
                raise TimeoutError("测试用映射准备未收到继续信号")
            return fake_prepare(*args, **kwargs)

        responsive = PreprocessingDialog(
            preprocessing_root,
            dock,
            prepare_function=slow_prepare,
            initial_source_dir=source_folder,
            request_new_project_for_external=False,
        )
        assert responsive._mapping_busy
        assert "正在后台" in responsive.scan_summary_label.text()
        assert mapping_started.wait(2)
        mapping_release.set()
        wait_for_mapping_prepare(responsive)
        assert responsive.scan_result is not None
        responsive.close()

        advanced = PreprocessingAdvancedDialog(
            preprocessing_root,
            dock,
            options={"grid_reference": None},
        )
        assert advanced.grid_reference_combo.itemData(0) is None
        assert "自动" in advanced.grid_reference_combo.itemText(0)
        assert advanced.name_edit.isReadOnly()
        assert (
            advanced.output_parent_edit.text()
            == str(preprocessing_root / "data" / "standard")
        )
        advanced.close()

        external_root = Path(
            tempfile.mkdtemp(prefix="landslide-external-smoke-")
        )
        try:
            external_source = external_root / "external_source"
            external_source.mkdir()
            external_dialog = PreprocessingDialog(
                preprocessing_root,
                dock,
                prepare_function=fake_prepare,
            )
            assert (
                external_dialog._apply_source_folder(external_source)
                is False
            )
            assert (
                external_dialog.requested_new_project_source
                == external_source.resolve()
            )
            external_dialog.close()

            bound_root = external_root / "bound_project"
            project_meta.create_project(
                bound_root,
                "绑定外部数据项目",
                source_dataset_dir=external_source,
            )
            for name in (
                "landslide_label.tif",
                "elevation.tif",
                "slope.tif",
                "rainfall.tif",
                "soil_moisture.tif",
                "unused.tif",
            ):
                (external_source / name).write_bytes(b"placeholder")
            bound_dialog = PreprocessingDialog(
                bound_root,
                dock,
                prepare_function=fake_prepare,
                initial_source_dir=external_source,
                request_new_project_for_external=False,
            )
            wait_for_mapping_prepare(bound_dialog)
            assert bound_dialog.source_dir == external_source.resolve()
            assert (
                bound_dialog.mapping_path
                == (bound_root / "input" / "因子映射.xlsx").resolve()
            )
            assert "映射已就绪" in (
                bound_dialog.scan_summary_label.text()
            )
            bound_dialog.close()
        finally:
            shutil.rmtree(external_root, ignore_errors=True)
    finally:
        shutil.rmtree(preprocessing_root, ignore_errors=True)
    removable = [
        {
            "root": str(preprocessing_root),
            "name": "待移除项目",
            "exists": True,
        }
    ]
    removed_roots = []

    def fake_remove_project(root):
        removed_roots.append(str(root))
        removable.clear()
        return [str(root)]

    with patch(
        "qgis_plugin.landslide_ai_qgis.project_dialog."
        "recent_research_projects",
        side_effect=lambda limit=12: list(removable),
    ), patch(
        "qgis_plugin.landslide_ai_qgis.project_dialog."
        "list_research_projects",
        return_value=[],
    ), patch(
        "qgis_plugin.landslide_ai_qgis.project_dialog."
        "remove_research_project",
        side_effect=fake_remove_project,
    ), patch.object(
        QMessageBox,
        "question",
        return_value=QMessageBox.Yes,
    ):
        project_dialog = ProjectManagerDialog(dock)
        assert project_dialog.tabs.count() == 2
        assert project_dialog.tabs.tabText(0) == "打开项目"
        assert project_dialog.tabs.tabText(1) == "新建项目"
        assert all(
            "迁移" not in project_dialog.tabs.tabText(index)
            for index in range(project_dialog.tabs.count())
        )
        assert project_dialog.project_list.count() == 1
        project_dialog.project_list.setCurrentRow(0)
        project_dialog._remove_selected()
        assert removed_roots == [str(preprocessing_root)]
        assert project_dialog.project_list.count() == 1
        assert (
            project_dialog.project_list.item(0).data(Qt.UserRole) is None
        )
        project_dialog.close()
    for removed in (
        "result_actions",
        "load_result_button",
        "open_result_button",
        "open_report_button",
        "open_brief_button",
        "open_log_button",
        "use_prepared_button",
    ):
        assert not hasattr(dock, removed), removed
    assert dock.log.minimumHeight() >= 300
    assert isinstance(dock.log, QTextBrowser)
    assert 3 <= dock.recommendation_grid.count() <= 4
    first_recommendation = dock.recommendation_grid.itemAt(0).widget()
    assert first_recommendation.text() == "滑坡易发性制图"
    dock._save_assistant_profile = lambda: None

    opened_logs: list[str] = []
    sent_prompts: list[str] = []
    dock.open_log_file = lambda: opened_logs.append("opened")
    dock.send_prompt = sent_prompts.append
    try:
        dock.input_edit.setText("  QYY_log  ")
        dock._send_input()
        assert opened_logs == ["opened"]
        assert sent_prompts == []
        assert dock.input_edit.text() == ""
        assert dock.process is None
    finally:
        del dock.open_log_file
        del dock.send_prompt

    previous_project = dock.current_project_dir
    dock.current_project_dir = None
    dock.input_edit.setText(" qyy_log ")
    with patch(
        "qgis_plugin.landslide_ai_qgis.dock_widget."
        "QDesktopServices.openUrl"
    ) as open_url, patch(
        "qgis_plugin.landslide_ai_qgis.dock_widget."
        "QMessageBox.information"
    ) as info_box, patch.object(
        dock,
        "send_prompt",
        side_effect=AssertionError("no project must not start agent"),
    ):
        dock._send_input()
    assert open_url.call_count == 0
    assert info_box.call_count == 1
    assert "尚未打开研究项目" in info_box.call_args.args[1]
    assert dock.process is None
    assert dock.input_edit.text() == ""
    dock.current_project_dir = previous_project

    private_log_root = Path(
        tempfile.mkdtemp(prefix="landslide-private-log-")
    )
    try:
        project_meta.create_project(
            private_log_root,
            "私密日志项目",
        )
        project_preprocessing = PreprocessingDialog(
            private_log_root,
            dock,
        )
        assert (
            project_preprocessing.mapping_path
            == (private_log_root / "input" / "因子映射.xlsx").resolve()
        )
        assert not hasattr(project_preprocessing, "table")
        project_advanced = PreprocessingAdvancedDialog(
            private_log_root,
            dock,
        )
        assert project_advanced.name_edit.isReadOnly()
        assert (
            project_advanced.output_parent_edit.text()
            == str(private_log_root / "data" / "standard")
        )
        project_advanced.close()
        project_preprocessing.close()
        log_path = private_log_root / "logs" / "log.txt"
        log_path.write_text('{"event":"test"}\n', encoding="utf-8")
        dock.current_project_dir = private_log_root
        dock.input_edit.setText(" qyy_log ")
        with patch(
            "qgis_plugin.landslide_ai_qgis.dock_widget."
            "QDesktopServices.openUrl"
        ) as open_url:
            dock._send_input()
        assert open_url.call_count == 1
        opened_path = Path(
            open_url.call_args.args[0].toLocalFile()
        ).resolve()
        assert opened_path == log_path.resolve(), opened_path
        assert dock.process is None
    finally:
        dock.current_project_dir = previous_project
        shutil.rmtree(private_log_root, ignore_errors=True)

    dock._handle_event(
        {
            "event": "request",
            "status": "running",
            "name": "user_request",
            "task_id": "T-smoke",
            "message": "测试任务",
        }
    )
    dock._handle_event(
        {
            "event": "plan",
            "status": "running",
            "name": "agent_plan",
            "message": "计划执行 1 项操作",
        }
    )
    dock._handle_event(
        {
            "event": "tool_start",
            "status": "running",
            "name": "get_project_info",
            "message": "正在读取工程",
        }
    )
    dock._handle_event(
        {
            "event": "tool_end",
            "status": "success",
            "name": "get_project_info",
            "message": "读取完成",
            "artifacts": [],
        }
    )
    dock._handle_event(
        {
            "event": "task_end",
            "status": "success",
            "name": "assistant",
            "message": "工程信息读取完成",
            "data": {"notes": []},
            "artifacts": [],
        }
    )
    assert "✓ 成功" in dock.log.toPlainText()
    assert any(
        node["name"] == "成功" and node["status"] == "success"
        for node in dock._chain_nodes
    )
    assert dock._task_expanded is False
    assert dock._task_summary == "测试任务"
    assert dock._task_status == "success"
    texts = chain_texts(dock)
    assert "测试任务" in texts, texts
    assert "2/2 已完成" in texts, texts
    assert any(
        node.get("name") == "读取当前工程信息"
        and node.get("status") == "success"
        for node in dock._chain_nodes
    ), dock._chain_nodes
    dock._toggle_chain()
    assert dock._task_expanded is True
    expanded_texts = chain_texts(dock)
    assert "读取当前工程信息" in expanded_texts, expanded_texts
    assert "理解任务" in expanded_texts, expanded_texts
    dock._toggle_chain()
    assert dock._task_expanded is False
    dock._handle_event(
        {
            "event": "request",
            "status": "running",
            "name": "user_request",
            "task_id": "T-reply",
            "message": "你现在是卡住了吗",
        }
    )
    dock._handle_event(
        {
            "event": "task_end",
            "status": "success",
            "name": "assistant",
            "message": "没有卡住，当前已停止执行并等待你的下一步指令",
            "data": {"notes": []},
            "artifacts": [],
        }
    )
    assert "✓ 已回复" in dock.log.toPlainText()
    assert "没有卡住" in dock.log.toPlainText()
    assert any(
        node["name"] == "已回复" and node["status"] == "success"
        for node in dock._chain_nodes
    )
    assert dock._task_expanded is False
    assert dock._task_summary == "查询当前任务状态"
    texts = chain_texts(dock)
    assert "查询当前任务状态" in texts, texts
    assert "1/1 已完成" in texts, texts

    evidence_url = (
        "http://127.0.0.1:5000/knowledge/evidence/doc-demo/c001"
    )
    dock._handle_event(
        {
            "event": "request",
            "status": "running",
            "name": "user_request",
            "task_id": "T-knowledge",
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
                    "regions": ["秭归"],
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
            "data": {"output_preview": '{"status":"success"}'},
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
                    }
                ],
            },
            "artifacts": [],
        }
    )
    knowledge_text = dock.log.toPlainText()
    knowledge_html = dock.log.toHtml()
    assert "信息量法用于评价" in knowledge_text
    assert "依据 1 条 ⌄" in knowledge_text
    assert "知识库 · 已审核" not in knowledge_text
    assert "注意：" not in knowledge_text
    assert "✓ 成功" not in knowledge_text
    assert "查看原文" not in knowledge_text
    assert dock._knowledge_citations_expanded is False
    assert KNOWLEDGE_BODY_COLOR in knowledge_html
    assert KNOWLEDGE_LINK_COLOR in knowledge_html
    body_indent = None
    block = dock.log.document().findBlockByNumber(0)
    while block.isValid():
        if block.text().strip() == "信息量法用于评价各因子对滑坡发生的贡献。":
            body_indent = block.blockFormat().textIndent()
            break
        block = block.next()
    assert body_indent is not None and body_indent >= 29.0, body_indent

    dock._handle_result_link(QUrl("landslide-knowledge://toggle"))
    expanded_text = dock.log.toPlainText()
    assert "收起依据 ⌃" in expanded_text
    assert "信息量法 · v2" in expanded_text
    assert "固定原文片段。" in expanded_text
    assert "doc-demo#c001" in expanded_text
    assert "查看原文 ↗" in expanded_text
    assert dock._knowledge_citations_expanded is True

    with patch(
        "qgis_plugin.landslide_ai_qgis.dock_widget."
        "QDesktopServices.openUrl"
    ) as open_url:
        dock._handle_result_link(
            QUrl("landslide-knowledge://evidence/0")
        )
    opened_url = open_url.call_args.args[0]
    assert opened_url.toString() == evidence_url

    dock._handle_result_link(QUrl("landslide-knowledge://toggle"))
    assert "依据 1 条 ⌄" in dock.log.toPlainText()
    assert "查看原文" not in dock.log.toPlainText()

    result_root = Path(
        tempfile.mkdtemp(prefix="landslide-result-links-")
    )
    try:
        project_meta.create_project(result_root, "成果展示项目")
        run_root = result_root / "output" / "run_demo"
        figures_dir = run_root / "figures"
        reports_dir = run_root / "reports"
        figures_dir.mkdir(parents=True)
        reports_dir.mkdir(parents=True)
        artifacts = []
        for index in range(7):
            image_path = figures_dir / f"chart_{index}.png"
            image = QImage(180 + index * 5, 100, QImage.Format_RGB32)
            image.fill(QColor("#dbeafe"))
            assert image.save(str(image_path))
            artifacts.append(
                {
                    "kind": "chart",
                    "path": str(image_path),
                    "label": image_path.name,
                    "exists": True,
                }
            )
        raster_path = run_root / "prediction" / "class.tif"
        raster_path.parent.mkdir(parents=True)
        raster_path.write_bytes(b"raster")
        artifacts.append(
            {
                "kind": "raster",
                "path": str(raster_path),
                "label": "五级分类栅格",
                "exists": True,
            }
        )
        long_report = (
            reports_dir
            / ("超长成果名称_" + "A" * 95 + ".docx")
        )
        long_report.write_bytes(b"report")
        artifacts.append(
            {
                "kind": "report",
                "path": str(long_report),
                "label": "评价报告",
                "exists": True,
            }
        )
        refresh_signals: list[bool] = []
        dock.map_refresh_requested.connect(refresh_signals.append)
        dock._handle_event(
            {
                "event": "request",
                "status": "running",
                "name": "user_request",
                "task_id": "T-results",
                "message": "生成统计图表与报告",
            }
        )
        dock._handle_event(
            {
                "event": "task_end",
                "status": "success",
                "name": "assistant",
                "message": "统计分析与报告已生成",
                "duration_ms": 0,
                "data": {"notes": []},
                "artifacts": artifacts,
            }
        )
        assert isinstance(dock.log, QTextBrowser)
        assert long_report.name in dock.log.toPlainText()
        assert len(dock._result_links) == len(artifacts)
        assert len(dock._result_document.image_resources) == 6
        resource_url = next(
            iter(dock._result_document.image_resources)
        )
        rendered_resource = dock.log.document().resource(
            QTextDocument.ImageResource,
            QUrl(resource_url),
        )
        assert rendered_resource is not None
        assert "查看全部成果" in dock.log.toPlainText()
        assert refresh_signals[-1] is False

        image_link_id = next(
            link_id
            for link_id, path in dock._result_links.items()
            if path.suffix == ".png"
        )
        with patch(
            "qgis_plugin.landslide_ai_qgis.dock_widget.QProcess"
        ) as qprocess:
            qprocess.startDetached.return_value = True
            dock._handle_result_link(
                QUrl(
                    "landslide-result://artifact/"
                    f"{image_link_id}"
                )
            )
        qprocess.startDetached.assert_called_once()
        program, arguments = qprocess.startDetached.call_args.args
        assert program == "explorer.exe"
        assert arguments[0] == "/select,"
        assert Path(arguments[1]) == Path(
            dock._result_links[image_link_id]
        )

        with patch(
            "qgis_plugin.landslide_ai_qgis.dock_widget."
            "QDesktopServices.openUrl"
        ) as open_url:
            dock._handle_result_link(
                QUrl("landslide-result://all")
            )
        opened_overview = Path(
            open_url.call_args.args[0].toLocalFile()
        )
        assert opened_overview.resolve() == run_root.resolve()

        dock._handle_event(
            {
                "event": "request",
                "status": "running",
                "name": "user_request",
                "task_id": "T-map-refresh",
                "message": "加载矢量图层",
            }
        )
        dock._handle_event(
            {
                "event": "tool_start",
                "status": "running",
                "name": "add_vector_layer",
                "message": "正在加载矢量图层",
            }
        )
        dock._handle_event(
            {
                "event": "tool_end",
                "status": "success",
                "name": "add_vector_layer",
                "message": "加载矢量图层完成",
                "artifacts": [],
            }
        )
        dock._handle_event(
            {
                "event": "task_end",
                "status": "success",
                "name": "assistant",
                "message": "矢量图层已加载",
                "data": {"notes": []},
                "artifacts": [],
            }
        )
        assert refresh_signals[-1] is True

        vector_path = result_root / "sample.geojson"
        vector_path.write_text(
            json.dumps(
                {
                    "type": "FeatureCollection",
                    "features": [
                        {
                            "type": "Feature",
                            "properties": {"id": 1},
                            "geometry": {
                                "type": "Point",
                                "coordinates": [110.0, 30.0],
                            },
                        }
                    ],
                }
            ),
            encoding="utf-8",
        )
        layer_dialog = LayerManagerDialog(result_root, dock)
        manager_changes: list[bool] = []
        layer_dialog.layers_changed.connect(
            lambda: manager_changes.append(True)
        )
        with patch(
            "qgis_plugin.landslide_ai_qgis.dock_widget."
            "QFileDialog.getOpenFileName",
            return_value=(str(vector_path), ""),
        ):
            layer_dialog._load_layer("vector")
        loaded_layer = next(
            layer
            for layer in QgsProject.instance().mapLayers().values()
            if Path(layer.source()).resolve()
            == vector_path.resolve()
        )
        assert isinstance(loaded_layer, QgsVectorLayer)
        assert loaded_layer.isValid()
        assert manager_changes == [True]
        loaded_layer_id = loaded_layer.id()
        for row in range(layer_dialog.layer_list.count()):
            item = layer_dialog.layer_list.item(row)
            if item.data(Qt.UserRole) == loaded_layer_id:
                layer_dialog.layer_list.setCurrentRow(row)
                break
        with patch(
            "qgis_plugin.landslide_ai_qgis.dock_widget."
            "QMessageBox.question",
            return_value=QMessageBox.Yes,
        ):
            layer_dialog._remove_selected_layer()
        assert (
            QgsProject.instance().mapLayer(loaded_layer_id)
            is None
        )
        assert vector_path.is_file()
        assert manager_changes == [True, True]
        layer_dialog.close()
    finally:
        shutil.rmtree(result_root, ignore_errors=True)

    system_env = _system_environment_dict()
    assert system_env.get("SystemRoot"), system_env.keys()
    assert system_env.get("USERPROFILE"), system_env.keys()
    runtime = _qprocess_environment(
        agent_process_environment(
            system_env,
            PROJECT_ROOT,
            PROJECT_ROOT / "uvx.exe",
        )
    )
    assert runtime.value("USERPROFILE") == system_env["USERPROFILE"]
    assert runtime.value("PATH") == (
        system_env.get("PATH") or system_env.get("Path")
    )
    assert runtime.value("PYTHONHOME") == ""
    assert runtime.value("PYTHONEXECUTABLE") == ""
    assert runtime.value("PYTHONUNBUFFERED") == "1"
    assert runtime.value("TEMP").endswith("mcp-temp")
    assert runtime.value("UVX_PATH") == str(PROJECT_ROOT / "uvx.exe")
    report_env = _qprocess_environment(
        report_process_environment(system_env, PROJECT_ROOT)
    )
    assert report_env.value("USERPROFILE") == system_env["USERPROFILE"]
    assert report_env.value("PYTHONHOME") == ""
    assert report_env.value("PYTHONPATH") == str(PROJECT_ROOT / "src")
    dock._handle_event(
        {
            "event": "session_start",
            "status": "failed",
            "name": "assistant",
            "message": "启动超时：模拟超时",
        }
    )
    assert dock.status_label.text() == "● 启动失败"
    assert "启动超时" in dock.status_detail.text()

    class FakeServiceProcess:
        def __init__(self):
            self.running = True

        def state(self):
            return (
                QProcess.Running
                if self.running
                else QProcess.NotRunning
            )

        def processId(self):
            return 43210

        def waitForFinished(self, _timeout):
            self.running = False
            return True

        def terminate(self):
            self.running = False

        def kill(self):
            self.running = False

    if os.name == "nt":
        fake_process = FakeServiceProcess()
        with patch(
            "qgis_plugin.landslide_ai_qgis.dock_widget."
            "subprocess.run"
        ) as run_command:
            LandslideAIDock._stop_qprocess_tree(fake_process)
        command = run_command.call_args.args[0]
        assert command[:5] == [
            "taskkill",
            "/PID",
            "43210",
            "/T",
            "/F",
        ]
        assert fake_process.state() == QProcess.NotRunning
    dock.close()
    print("Dropdown dock UI smoke test OK")
    sys.stdout.flush()
    os._exit(0)


if __name__ == "__main__":
    main()
