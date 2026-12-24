import os
import json
from pathlib import Path
import shutil
import sys
import tempfile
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
from qgis.PyQt.QtGui import (  # noqa: E402
    QColor,
    QImage,
    QTextDocument,
)
from qgis.PyQt.QtWidgets import (  # noqa: E402
    QFileDialog,
    QLabel,
    QMessageBox,
    QTextBrowser,
)

from qgis_plugin.landslide_ai_qgis.dock_widget import (  # noqa: E402
    KNOWLEDGE_BODY_COLOR,
    KNOWLEDGE_LINK_COLOR,
    LandslideAIDock,
    LayerManagerDialog,
    PREPROCESSING_ROLE_OPTIONS,
    PreprocessingDialog,
    _qprocess_environment,
    _system_environment_dict,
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
    assert "准备当前项目数据..." in [
        action.text() for action in quick_menu.actions()
    ]
    preprocessing_root = Path(
        tempfile.mkdtemp(prefix="landslide-preprocess-smoke-")
    )
    try:
        project_meta.create_project(preprocessing_root, "数据准备项目")
        preprocessing = PreprocessingDialog(preprocessing_root, dock)
        assert preprocessing.table.columnCount() == 5
        assert (
            preprocessing.grid_reference_combo.itemData(0)
            is None
        )
        assert "自动" in preprocessing.grid_reference_combo.itemText(
            0
        )
        source_folder = preprocessing_root / "source"
        source_folder.mkdir()
        for name in (
            "landslide_label.tif",
            "elevation.tif",
            "slope.tif",
            "aspect.tif",
            "land_use.tif",
            "lithology.tif",
            "rainfall.tif",
            "soil_moisture.tif",
        ):
            (source_folder / name).write_bytes(b"placeholder")
        scan = preprocessing.scan_folder(source_folder)
        assert len(scan["missing_core_roles"]) == 0
        assert preprocessing.table.rowCount() == 8
        records_by_name = {
            item["name"]: item for item in preprocessing._records
        }
        assert (
            records_by_name["landslide_label.tif"][
                "mapping_combo"
            ].currentData()
            == "landslide_label"
        )
        expected_standard_types = {
            "landslide_label.tif": "滑坡标签（固定）",
            "aspect.tif": "自动识别：角度 / 连续值",
            "land_use.tif": "分类型（固定）",
            "lithology.tif": "分类型（固定）",
            "rainfall.tif": "连续型（固定）",
        }
        for filename, expected_label in expected_standard_types.items():
            type_combo = records_by_name[filename]["type_combo"]
            assert type_combo.currentText() == expected_label
            assert type_combo.isEnabled() is False
        assert (
            records_by_name["soil_moisture.tif"][
                "name_edit"
            ].isEnabled()
            is False
        )
        custom_record = records_by_name["soil_moisture.tif"]
        custom_record["mapping_combo"].setCurrentIndex(
            custom_record["mapping_combo"].findData("__custom__")
        )
        assert custom_record["name_edit"].isEnabled() is True
        assert custom_record["type_combo"].isEnabled() is True
        assert custom_record["type_combo"].currentData() == "continuous"
        assert custom_record["type_combo"].count() == 2
        custom_record["type_combo"].setCurrentIndex(
            custom_record["type_combo"].findData("categorical")
        )
        custom_record["mapping_combo"].setCurrentIndex(
            custom_record["mapping_combo"].findData("__ignore__")
        )
        assert custom_record["type_combo"].currentText() == "不参与建模"
        custom_record["mapping_combo"].setCurrentIndex(
            custom_record["mapping_combo"].findData("__custom__")
        )
        assert custom_record["type_combo"].currentData() == "categorical"
        custom_record["mapping_combo"].setCurrentIndex(
            custom_record["mapping_combo"].findData("__ignore__")
        )
        preprocessing._accept_payload()
        assert preprocessing.payload is not None
        assert set(preprocessing.payload["role_map"]) == {
            "landslide_label",
            "elevation",
            "slope",
            "aspect",
            "land_use",
            "lithology",
            "rainfall",
        }
        preprocessing.close()
    finally:
        shutil.rmtree(preprocessing_root, ignore_errors=True)
    project_dialog = ProjectManagerDialog(dock)
    assert project_dialog.tabs.count() == 2
    assert project_dialog.tabs.tabText(0) == "打开项目"
    assert project_dialog.tabs.tabText(1) == "新建项目"
    assert all(
        "迁移" not in project_dialog.tabs.tabText(index)
        for index in range(project_dialog.tabs.count())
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
    assert dock.recommendation_grid.count() >= 3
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
        assert project_preprocessing.name_edit.isReadOnly()
        assert (
            project_preprocessing.output_parent_edit.text()
            == str(private_log_root / "data" / "standard")
        )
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
