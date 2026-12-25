import json
import os
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from agent import (
    ALLOWED_TOOLS,
    APPROVAL_REQUIRED_TOOLS,
    CONTROLLED_MODIFICATION_TOOLS,
    HIGH_RISK_TOOLS,
    LOCAL_PROCESSING_TOOLS,
    LOCAL_READ_ONLY_TOOLS,
    PROCESSING_TOOLS,
    compact_conversation_history,
    compact_event_arguments,
    configure_runtime_temp,
    extract_workflow_options,
    finalize_assistant_answer,
    final_task_status,
    is_approval,
    is_read_only_consultation_tool,
    normalize_confirmation,
    output_root_for_data_dir,
    requires_user_approval,
    resolve_workflow_output_root,
    resolve_qgis_mcp_launch,
    tool_event_data,
)
from model_tools import LOCAL_MODEL_TOOLS
from landslide_ai_agent import project as project_meta
from landslide_ai_agent import state_db


class AgentConfirmationTests(unittest.TestCase):
    def test_read_only_checks_do_not_discard_source_citations(self):
        for name in (
            "get_project_info",
            "get_layers",
            "list_mappable_layers",
            "search_knowledge",
            "search_web",
        ):
            self.assertTrue(is_read_only_consultation_tool(name), name)
        for name in (
            "run_susceptibility_workflow",
            "add_raster_layer",
            "plot_raster_distribution",
            "execute_qgis_python",
        ):
            self.assertFalse(is_read_only_consultation_tool(name), name)

    def test_text_only_reply_is_a_successful_task(self):
        self.assertEqual(
            final_task_status(
                failed_tools=0,
                successful_tools=0,
                skipped_tools=0,
                has_response=True,
            ),
            "success",
        )
        self.assertEqual(
            final_task_status(
                failed_tools=0,
                successful_tools=0,
                skipped_tools=0,
                has_response=False,
            ),
            "none",
        )
        self.assertEqual(
            final_task_status(
                failed_tools=1,
                successful_tools=0,
                skipped_tools=0,
                has_response=True,
            ),
            "failed",
        )
        self.assertEqual(
            final_task_status(
                failed_tools=1,
                successful_tools=1,
                skipped_tools=0,
                has_response=True,
            ),
            "partial",
        )

    def test_accepts_common_explicit_approvals(self):
        for value in (
            "yes",
            "确认执行",
            "确认执行！",
            "是",
            "同意",
            "批准",
            "开始执行",
        ):
            with self.subTest(value=value):
                self.assertTrue(is_approval(value))

    def test_treats_modeling_instruction_as_supplement(self):
        value = "需要转哑向量"
        self.assertFalse(is_approval(value))
        self.assertEqual(normalize_confirmation(value), value)

    def test_rejects_ambiguous_reply(self):
        self.assertFalse(is_approval("可以但先解释一下"))
        self.assertFalse(is_approval(""))

    def test_runtime_temp_is_project_local(self):
        with tempfile.TemporaryDirectory() as temporary:
            directory = configure_runtime_temp(Path(temporary))
            self.assertTrue(directory.is_dir())
            self.assertEqual(directory.parent.name, ".runtime")
            for variable in ("TEMP", "TMP", "TMPDIR"):
                self.assertEqual(
                    Path(os.environ[variable]),
                    directory,
                )

    def test_raster_layer_loading_requires_processing_permission(self):
        self.assertIn("add_raster_layer", PROCESSING_TOOLS)
        self.assertIn("add_raster_layer", ALLOWED_TOOLS)
        self.assertNotIn(
            "add_raster_layer",
            CONTROLLED_MODIFICATION_TOOLS,
        )

    def test_raster_renderer_requires_processing_permission(self):
        self.assertIn("render_qgis_raster", ALLOWED_TOOLS)
        self.assertIn(
            "render_qgis_raster",
            LOCAL_PROCESSING_TOOLS,
        )
        self.assertNotIn(
            "render_qgis_raster",
            CONTROLLED_MODIFICATION_TOOLS,
        )

    def test_legacy_automatic_map_tool_and_parameters_are_removed(self):
        names = {
            item["function"]["name"]
            for item in LOCAL_MODEL_TOOLS
        }
        self.assertNotIn("export_susceptibility_layout", names)
        self.assertNotIn("export_susceptibility_layout", ALLOWED_TOOLS)
        workflow = next(
            item
            for item in LOCAL_MODEL_TOOLS
            if item["function"]["name"]
            == "run_susceptibility_workflow"
        )
        properties = workflow["function"]["parameters"]["properties"]
        for key in ("export_map", "dpi", "overlays", "graticule"):
            self.assertNotIn(key, properties)

    def test_raster_distribution_tool_is_available_locally(self):
        names = {
            item["function"]["name"]
            for item in LOCAL_MODEL_TOOLS
        }
        self.assertIn("plot_raster_distribution", names)
        self.assertIn("plot_raster_distribution", ALLOWED_TOOLS)
        self.assertIn(
            "plot_raster_distribution",
            LOCAL_PROCESSING_TOOLS,
        )
        self.assertFalse(
            requires_user_approval(
                "plot_raster_distribution",
                {"raster_path": "elevation.tif"},
            )
        )

    def test_knowledge_search_is_registered_read_only_and_compact(self):
        names = {
            item["function"]["name"]
            for item in LOCAL_MODEL_TOOLS
        }
        self.assertIn("search_knowledge", names)
        self.assertIn("search_knowledge", ALLOWED_TOOLS)
        self.assertIn("search_knowledge", LOCAL_READ_ONLY_TOOLS)
        self.assertIn("search_web", names)
        self.assertIn("search_web", ALLOWED_TOOLS)
        self.assertIn("search_web", LOCAL_READ_ONLY_TOOLS)
        descriptions = {
            item["function"]["name"]: item["function"]["description"]
            for item in LOCAL_MODEL_TOOLS
        }
        self.assertIn("search_web", descriptions["search_knowledge"])
        self.assertNotIn("模型自身知识补充", descriptions["search_knowledge"])
        self.assertIn("如实说明", descriptions["search_web"])
        self.assertIn(
            "analyze_landslide_point_statistics",
            names,
        )
        self.assertIn(
            "analyze_landslide_point_statistics",
            LOCAL_PROCESSING_TOOLS,
        )
        self.assertFalse(
            requires_user_approval(
                "search_knowledge",
                {"query": "信息量法适用条件"},
            )
        )
        compact = compact_event_arguments(
            "search_knowledge",
            {
                "query": "信息量法" * 80,
                "hazards": ["滑坡", "崩塌"],
                "regions": ["秭归"],
                "limit": 99,
            },
        )
        self.assertLessEqual(len(compact["query"]), 120)
        self.assertEqual(compact["hazards"], ["滑坡", "崩塌"])
        self.assertEqual(compact["regions"], ["秭归"])
        self.assertEqual(compact["limit"], 5)

    def test_finalize_answer_preserves_task_and_knowledge_modes(self):
        catalog = [
            {
                "citation_id": "doc-a#c001",
                "page_id": "methods/information-value",
                "page_title": "信息量法",
                "page_version": 1,
                "doc_id": "doc-a",
                "doc_title": "论文",
                "section": "方法",
                "chunk_ref": "c001",
                "snippet": "固定片段",
                "evidence_url": "http://127.0.0.1:5000/knowledge/evidence/doc-a/c001",
            }
        ]
        task = finalize_assistant_answer(
            {
                "mode": "task",
                "headline": "分析完成",
                "notes": ["缺少降雨因子"],
            }
        )
        self.assertEqual(task["mode"], "task")
        self.assertEqual(task["headline"], "分析完成")
        self.assertEqual(task["notes"], ["缺少降雨因子"])

        knowledge = finalize_assistant_answer(
            {
                "mode": "knowledge",
                "headline": "信息量法结论",
                "body": ["第一段"],
                "citations": [{"citation_id": "doc-a#c001"}],
            },
            knowledge_citation_catalog=catalog,
            used_knowledge_only=True,
        )
        self.assertEqual(knowledge["mode"], "knowledge")
        self.assertEqual(knowledge["body"], ["第一段"])
        self.assertEqual(
            knowledge["citations"][0]["evidence_url"],
            catalog[0]["evidence_url"],
        )

        downgraded = finalize_assistant_answer(
            {
                "mode": "knowledge",
                "headline": "分析完成",
                "body": ["不应保留知识卡片"],
            },
            knowledge_citation_catalog=catalog,
            used_knowledge_only=False,
            has_task_artifacts=True,
        )
        self.assertEqual(downgraded["mode"], "task")
        self.assertEqual(downgraded["body"], [])
        self.assertEqual(downgraded["citations"], [])

        converted = finalize_assistant_answer(
            {
                "mode": "task",
                "headline": "信息量法可用于评价因子贡献",
                "notes": ["仅适用于样本充足的情况"],
            },
            knowledge_citation_catalog=catalog,
            used_knowledge_only=True,
        )
        self.assertEqual(converted["mode"], "knowledge")
        self.assertEqual(
            converted["body"],
            ["信息量法可用于评价因子贡献", "仅适用于样本充足的情况"],
        )
        self.assertEqual(len(converted["citations"]), 1)

        general = finalize_assistant_answer(
            {
                "mode": "knowledge",
                "headline": "当前知识库未收录该内容",
                "body": [
                    "当前知识库未收录该内容，以下为通用知识，不来自当前知识库。",
                    "通用解释。",
                ],
                "citations": [],
            },
            knowledge_citation_catalog=catalog,
            used_knowledge_only=True,
        )
        self.assertEqual(general["mode"], "knowledge")
        self.assertEqual(general["citations"], [])
        self.assertIn("通用知识", general["body"][0])

        web_catalog = [
            {
                "citation_id": "web-0123456789abcdef",
                "title": "公开网页",
                "url": "https://example.com/landslide",
                "snippet": "公开摘要",
                "source_type": "web",
            }
        ]
        web_answer = finalize_assistant_answer(
            {
                "mode": "knowledge",
                "headline": "联网结论",
                "body": [
                    "当前知识库未收录该内容，以下依据联网检索结果回答。"
                ],
                "citations": [
                    {"citation_id": "web-0123456789abcdef"}
                ],
            },
            knowledge_citation_catalog=web_catalog,
            used_knowledge_only=True,
        )
        self.assertEqual(web_answer["mode"], "knowledge")
        self.assertEqual(len(web_answer["citations"]), 1)
        self.assertEqual(
            web_answer["citations"][0]["source_type"],
            "web",
        )

    def test_tool_event_arguments_exclude_generated_code(self):
        code = "import os\n" + "print('x')\n" * 200
        arguments = {
            "purpose": "读取高程并绘图",
            "code": code,
            "timeout": 90,
        }
        compact = compact_event_arguments(
            "execute_qgis_python",
            arguments,
        )
        self.assertEqual(compact["purpose"], "读取高程并绘图")
        self.assertEqual(compact["timeout"], 90)
        self.assertEqual(compact["code_chars"], len(code))
        self.assertNotIn("code", compact)
        event_data = tool_event_data(
            "execute_qgis_python",
            arguments,
            "x" * 5000,
        )
        self.assertNotIn("raw_output", event_data)
        self.assertLessEqual(
            len(event_data["output_preview"]),
            600,
        )

    def test_workflow_event_keeps_status_output_but_compacts_args(self):
        event_data = tool_event_data(
            "run_preprocessing_workflow",
            {"output_dir": "C:/project/data/standard/formal"},
            '{"status":"success","outputs":{"data_dir":"C:/data"}}',
        )
        self.assertNotIn("output_dir", event_data["arguments"])
        self.assertIn("raw_output", event_data)

    def test_history_compaction_keeps_recent_answers_without_tool_trace(self):
        system = {"role": "system", "content": "系统提示"}
        messages = [system]
        for index in range(1, 7):
            messages.extend(
                [
                    {"role": "user", "content": f"问题{index}"},
                    {
                        "role": "assistant",
                        "content": None,
                        "tool_calls": [
                            {
                                "id": f"call-{index}",
                                "type": "function",
                                "function": {
                                    "name": "demo",
                                    "arguments": "{}",
                                },
                            }
                        ],
                    },
                    {
                        "role": "tool",
                        "tool_call_id": f"call-{index}",
                        "content": "很长的工具返回",
                    },
                    {
                        "role": "assistant",
                        "content": f'{{"headline":"回答{index}"}}',
                    },
                ]
            )

        compacted = compact_conversation_history(
            messages,
            keep_turns=4,
        )

        self.assertEqual(compacted[0], system)
        self.assertEqual(len(compacted), 9)
        self.assertEqual(
            [item["role"] for item in compacted[1:]],
            ["user", "assistant"] * 4,
        )
        self.assertTrue(
            all("tool_calls" not in item for item in compacted)
        )
        self.assertTrue(
            all(item["role"] != "tool" for item in compacted)
        )
        self.assertEqual(compacted[1]["content"], "问题3")
        self.assertEqual(compacted[-2]["content"], "问题6")
        self.assertIn("回答6", compacted[-1]["content"])

    def test_history_compaction_truncates_long_messages(self):
        compacted = compact_conversation_history(
            [
                {"role": "system", "content": "系统提示"},
                {"role": "user", "content": "问" * 2000},
                {"role": "assistant", "content": "答" * 2000},
            ],
            keep_turns=1,
            max_chars=100,
        )
        self.assertEqual(len(compacted), 3)
        self.assertLessEqual(len(compacted[1]["content"]), 100)
        self.assertLessEqual(len(compacted[2]["content"]), 100)
        self.assertTrue(compacted[1]["content"].endswith("[已截断]"))

    def test_generated_qgis_python_is_auto_allowed_without_destructive_code(self):
        self.assertIn("execute_qgis_python", ALLOWED_TOOLS)
        self.assertIn(
            "execute_qgis_python",
            LOCAL_PROCESSING_TOOLS,
        )
        self.assertIn("execute_code", ALLOWED_TOOLS)
        self.assertFalse(
            requires_user_approval(
                "execute_qgis_python",
                {
                    "purpose": "检查斜坡单元坐标系",
                    "code": "layer = QgsVectorLayer(path, 'x', 'ogr')",
                },
            )
        )
        self.assertTrue(
            requires_user_approval(
                "execute_qgis_python",
                {"code": "import shutil\nshutil.rmtree(output_dir)"},
            )
        )
        self.assertTrue(
            requires_user_approval(
                "execute_code",
                {"code": "layer.deleteFeatures(ids)"},
            )
        )

    def test_qgis_editing_and_layout_tools_are_available(self):
        for name in (
            "add_vector_layer",
            "set_layer_style",
            "set_raster_style",
            "add_field",
            "update_features",
            "create_layout",
            "add_layout_map",
            "export_layout",
            "save_project",
            "set_setting",
            "execute_sql",
            "delete_features",
        ):
            with self.subTest(name=name):
                self.assertIn(name, ALLOWED_TOOLS)
        self.assertTrue(HIGH_RISK_TOOLS <= ALLOWED_TOOLS)

    def test_all_qgis_mcp_inventory_tools_are_available(self):
        inventory_path = (
            Path(__file__).resolve().parents[1]
            / "qgis_tools_inventory.json"
        )
        if not inventory_path.is_file():
            self.skipTest("未找到 qgis_tools_inventory.json")
        inventory = json.loads(
            inventory_path.read_text(encoding="utf-8")
        )
        names = {item["name"] for item in inventory}
        self.assertEqual(names - ALLOWED_TOOLS, set())

    def test_only_data_destroying_or_reset_operations_need_approval(self):
        for name in (
            "delete_features",
            "delete_field",
            "remove_layer",
            "remove_layout",
            "restore_checkpoint",
            "load_project",
            "create_new_project",
        ):
            with self.subTest(name=name):
                self.assertIn(name, APPROVAL_REQUIRED_TOOLS)
                self.assertTrue(requires_user_approval(name, {}))
        for name in (
            "add_vector_layer",
            "set_layer_style",
            "export_layout",
            "save_project",
            "set_setting",
            "run_susceptibility_workflow",
            "generate_risk_brief",
            "execute_sql",
        ):
            with self.subTest(name=name):
                self.assertFalse(requires_user_approval(name, {}))

    def test_sql_and_batch_commands_only_prompt_when_destructive(self):
        self.assertFalse(
            requires_user_approval(
                "execute_sql",
                {"query": "SELECT * FROM layer LIMIT 10"},
            )
        )
        self.assertTrue(
            requires_user_approval(
                "execute_sql",
                {"query": "DELETE FROM layer WHERE id > 0"},
            )
        )
        self.assertTrue(
            requires_user_approval(
                "execute_connection_sql",
                {"sql": "DROP TABLE parcels"},
            )
        )
        self.assertFalse(
            requires_user_approval(
                "batch_commands",
                {
                    "commands": [
                        {
                            "name": "set_layer_style",
                            "arguments": {"layer_id": "x"},
                        }
                    ]
                },
            )
        )
        self.assertTrue(
            requires_user_approval(
                "batch_commands",
                {
                    "commands": [
                        {
                            "name": "delete_features",
                            "arguments": {"layer_id": "x"},
                        }
                    ]
                },
            )
        )

    def test_preprocessing_workflow_requires_explicit_processing_permission(self):
        self.assertIn("run_preprocessing_workflow", ALLOWED_TOOLS)
        self.assertIn(
            "run_preprocessing_workflow",
            LOCAL_PROCESSING_TOOLS,
        )
        self.assertNotIn(
            "run_preprocessing_workflow",
            CONTROLLED_MODIFICATION_TOOLS,
        )
        tool = next(
            item
            for item in LOCAL_MODEL_TOOLS
            if item["function"]["name"]
            == "run_preprocessing_workflow"
        )
        self.assertEqual(
            tool["function"]["parameters"]["required"],
            ["output_dir"],
        )
        properties = tool["function"]["parameters"]["properties"]
        self.assertIn("source_dir", properties)
        self.assertIn("custom_factors", properties)
        self.assertEqual(
            properties["custom_factors"]["items"]["properties"][
                "type"
            ]["default"],
            "continuous",
        )

    def test_classification_controls_nested_in_model_parameters(self):
        (
            model_parameters,
            method,
            boundaries,
            fractions,
        ) = extract_workflow_options(
            {
                "model_name": "random_forest",
                "model_parameters": {
                    "n_estimators": 500,
                    "classification_method": "quantile",
                    "class_ratios": [0.05, 0.15, 0.25, 0.40, 0.15],
                },
            }
        )
        self.assertEqual(method, "quantile")
        self.assertEqual(model_parameters, {"n_estimators": 500})
        self.assertEqual(boundaries, ())
        self.assertAlmostEqual(fractions["very_high"], 0.05)

    def test_default_classification_uses_original_quantile_fractions(self):
        (
            model_parameters,
            method,
            boundaries,
            fractions,
        ) = extract_workflow_options({})
        self.assertEqual(model_parameters, {})
        self.assertEqual(method, "quantile")
        self.assertEqual(boundaries, ())
        self.assertIsNone(fractions)

    def test_output_root_always_follows_active_project(self):
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary) / "项目"
            project_meta.create_project(root, "测试项目")
            paths = project_meta.resolve_project_paths(root)
            project_meta.set_active_project_root(root)
            try:
                self.assertEqual(
                    output_root_for_data_dir(
                        paths.data_dir,
                        "random_forest",
                    ),
                    paths.output_dir,
                )
                self.assertEqual(
                    output_root_for_data_dir(
                        paths.data_dir,
                        "logistic_regression",
                    ),
                    paths.output_dir,
                )
            finally:
                project_meta.set_active_project_root(None)

    def test_default_workflow_creates_timestamp_child_in_project_output(self):
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary) / "项目"
            project_meta.create_project(root, "测试项目")
            paths = project_meta.resolve_project_paths(root)
            output = resolve_workflow_output_root(
                data_dir=paths.data_dir,
                model_name="random_forest",
                classification_method="quantile",
                requested_output_root=None,
                result_policy="replace",
                using_current_area=False,
                current_area=None,
                requested_data_dir=str(paths.data_dir),
                project_root=root,
            )
            self.assertEqual(output.parent, paths.output_dir.resolve())
            self.assertRegex(
                output.name,
                r"^\d{8}_\d{6}(?:_\d+)?$",
            )

    def test_reuse_uses_latest_matching_completed_run(self):
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary) / "项目"
            project_meta.create_project(root, "测试项目")
            paths = project_meta.resolve_project_paths(root)
            data_dir = paths.data_dir
            output_root = paths.output_dir / "20261221_100000"
            output_root.mkdir(parents=True)
            (output_root / "workflow_manifest.json").write_text(
                json.dumps(
                    {
                        "status": "completed",
                        "config": {
                            "data_dir": str(data_dir),
                            "model_name": "random_forest",
                            "classification_method": "quantile",
                        },
                    },
                    ensure_ascii=False,
                ),
                encoding="utf-8",
            )
            state_db.register_workflow_output(
                root,
                output_root,
                data_dir=data_dir,
            )
            resolved = resolve_workflow_output_root(
                data_dir=data_dir,
                model_name="random_forest",
                classification_method="quantile",
                requested_output_root=None,
                result_policy="reuse",
                using_current_area=False,
                current_area=None,
                requested_data_dir=str(data_dir),
                project_root=root,
            )
            self.assertEqual(resolved, output_root.resolve())
            other_model = resolve_workflow_output_root(
                data_dir=data_dir,
                model_name="logistic_regression",
                classification_method="quantile",
                requested_output_root=None,
                result_policy="reuse",
                using_current_area=False,
                current_area=None,
                requested_data_dir=str(data_dir),
                project_root=root,
            )
            self.assertNotEqual(other_model, output_root.resolve())
            self.assertEqual(other_model.parent, paths.output_dir.resolve())
            self.assertRegex(other_model.name, r"^\d{8}_\d{6}(?:_\d+)?$")

    def test_prefers_persistent_qgis_mcp_server(self):
        with tempfile.TemporaryDirectory() as temporary:
            executable = Path(temporary) / "qgis-mcp-server.exe"
            executable.write_bytes(b"placeholder")
            with patch.dict(
                os.environ,
                {"QGIS_MCP_SERVER_EXE": str(executable)},
            ):
                command, arguments = resolve_qgis_mcp_launch()
            self.assertEqual(command, str(executable.resolve()))
            self.assertEqual(arguments, [])

    def test_persistent_server_resolution_without_path_home(self):
        with tempfile.TemporaryDirectory() as temporary:
            home = Path(temporary)
            executable = (
                home / ".local" / "bin" / "qgis-mcp-server.exe"
            )
            executable.parent.mkdir(parents=True)
            executable.write_bytes(b"placeholder")
            with patch.dict(
                os.environ,
                {
                    "USERPROFILE": str(home),
                    "QGIS_MCP_SERVER_EXE": "",
                },
            ):
                with patch.object(
                    Path,
                    "home",
                    side_effect=RuntimeError(
                        "Could not determine home directory."
                    ),
                ):
                    command, arguments = resolve_qgis_mcp_launch()
            self.assertEqual(command, str(executable.resolve()))
            self.assertEqual(arguments, [])

    def test_persistent_server_resolution_from_appdata_without_userprofile(self):
        with tempfile.TemporaryDirectory() as temporary:
            home = Path(temporary)
            appdata = home / "AppData" / "Roaming"
            appdata.mkdir(parents=True)
            executable = home / ".local" / "bin" / "qgis-mcp-server.exe"
            executable.parent.mkdir(parents=True)
            executable.write_bytes(b"placeholder")
            with patch.dict(os.environ, {}, clear=True):
                os.environ["APPDATA"] = str(appdata)
                with patch.object(
                    Path,
                    "home",
                    side_effect=RuntimeError(
                        "Could not determine home directory."
                    ),
                ):
                    with patch("agent.shutil.which", return_value=None):
                        command, arguments = resolve_qgis_mcp_launch()
            self.assertEqual(command, str(executable.resolve()))
            self.assertEqual(arguments, [])


if __name__ == "__main__":
    unittest.main()
