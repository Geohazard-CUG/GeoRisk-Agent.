
import asyncio
import json
import os
import re
import shutil
import sys
import time
import traceback
import unicodedata
from datetime import datetime
from pathlib import Path
from dotenv import load_dotenv
from openai import OpenAI
from mcp import ClientSession, StdioServerParameters
from mcp.client.stdio import stdio_client
from landslide_ai_agent import project as project_meta
from assistant_protocol import (
    EventLogger,
    extract_artifacts,
    install_terminal_logging,
    install_ui_logging,
    merge_knowledge_citations,
    parse_final_payload,
    resolve_knowledge_citations,
)
from mcp_result_audit import audit_processing_result
from model_tools import LOCAL_MODEL_TOOLS, call_local_tool

_APP_ROOT = Path(__file__).resolve().parent
_GEOPAPER_URL_FROM_PROCESS = os.environ.get(
    "GEOPAPER_KNOWLEDGE_URL"
)
if (_APP_ROOT / ".env").is_file():
    load_dotenv(_APP_ROOT / ".env", override=True)
else:
    load_dotenv(override=True)
if _GEOPAPER_URL_FROM_PROCESS:
    os.environ["GEOPAPER_KNOWLEDGE_URL"] = _GEOPAPER_URL_FROM_PROCESS

_LOCAL_QGIS_MCP_ARCHIVE = (
    Path(__file__).resolve().parent.parent
    / "qgis-mcp-main.zip"
)
_REMOTE_QGIS_MCP_ARCHIVE = (
    "https://github.com/nkarasiak/qgis-mcp/"
    "archive/refs/heads/main.zip"
)
UI_PROTOCOL = "--ui-protocol" in sys.argv
EVENT_LOGGER: EventLogger | None = None
TOOL_LABELS = {
    "get_model_environment": "检查模型环境",
    "list_available_models": "读取模型列表",
    "generate_risk_brief": "生成风险简报",
    "list_mappable_layers": "检查可制图图层",
    "search_knowledge": "查询知识库",
    "run_preprocessing_workflow": "准备当前项目数据",
    "run_susceptibility_workflow": "滑坡易发性分析",
    "plot_raster_distribution": "绘制栅格频率分布",
    "export_susceptibility_layout": "导出专题图",
    "render_qgis_raster": "渲染栅格",
    "execute_qgis_python": "执行 QGIS 操作",
    "execute_code": "执行 QGIS 代码",
    "get_project_info": "读取工程信息",
    "get_layers": "读取图层信息",
    "add_vector_layer": "加载矢量图层",
    "add_raster_layer": "加载栅格图层",
    "set_layer_style": "设置图层样式",
    "set_raster_style": "设置栅格样式",
    "export_layout": "导出地图布局",
    "save_project": "保存 QGIS 工程",
    "create_checkpoint": "创建工程检查点",
    "delete_features": "删除图层要素",
    "delete_field": "删除字段",
    "remove_layer": "移除图层",
    "remove_layout": "移除布局",
    "restore_checkpoint": "恢复工程检查点",
    "load_project": "打开工程",
    "create_new_project": "新建工程",
    "execute_sql": "执行工程 SQL",
    "execute_connection_sql": "执行数据库 SQL",
    "batch_commands": "批量执行操作",
}


def configure_runtime_temp(project_root: Path | None = None) -> Path:
    """可写的项目本地临时文件夹用于 uvx 和子进程."""
    root = (project_root or Path(__file__).resolve().parent)
    temp_dir = root / ".runtime" / "mcp-temp"
    temp_dir.mkdir(parents=True, exist_ok=True)
    for variable in ("TEMP", "TMP", "TMPDIR"):
        os.environ[variable] = str(temp_dir)
    return temp_dir


QGIS_MCP_REPO = os.getenv("QGIS_MCP_REPO") or str(
    _LOCAL_QGIS_MCP_ARCHIVE
    if _LOCAL_QGIS_MCP_ARCHIVE.exists()
    else _REMOTE_QGIS_MCP_ARCHIVE
)
QGIS_MCP_STARTUP_TIMEOUT = 60.0


def resolve_uvx_path() -> str:
    configured = os.getenv("UVX_PATH")
    if configured:
        if Path(configured).is_file():
            return str(Path(configured).resolve())
        raise RuntimeError(f"UVX_PATH 指向的文件不存在：{configured}")

    found = shutil.which("uvx")
    if found:
        return found
    raise RuntimeError(
        "找不到 uvx。请在 .env 中设置 UVX_PATH，"
        "或在启动 agent.py 的环境中把 uvx 所在目录加入 PATH。"
    )


def user_home_candidates() -> list[Path]:
    candidates = []
    for variable in ("USERPROFILE", "HOME"):
        value = os.getenv(variable)
        if value and value != "~":
            candidates.append(Path(value))
    drive = os.getenv("HOMEDRIVE")
    home_path = os.getenv("HOMEPATH")
    if drive and home_path:
        candidates.append(Path(f"{drive}{home_path}"))
    local_app_data = os.getenv("LOCALAPPDATA")
    if local_app_data:
        local_path = Path(local_app_data)
        if local_path.parent.name == "AppData":
            candidates.append(local_path.parent.parent)
    app_data = os.getenv("APPDATA")
    if app_data:
        app_path = Path(app_data)
        if app_path.parent.name == "AppData":
            candidates.append(app_path.parent.parent)
    try:
        candidates.append(Path.home())
    except RuntimeError:
        pass

    unique = []
    seen = set()
    for candidate in candidates:
        normalized = str(candidate).casefold()
        if normalized not in seen:
            seen.add(normalized)
            unique.append(candidate)
    return unique


def resolve_qgis_mcp_launch() -> tuple[str, list[str]]:
    """优先使用持久化本地服务，不是临时uvx环境."""
    configured = os.getenv("QGIS_MCP_SERVER_EXE")
    candidates = []
    if configured:
        candidates.append(Path(configured))
    found = shutil.which("qgis-mcp-server")
    if found:
        candidates.append(Path(found))
    for home in user_home_candidates():
        candidates.extend(
            [
                home / ".local" / "bin" / "qgis-mcp-server.exe",
                home / ".local" / "bin" / "qgis-mcp-server",
            ]
        )
    for candidate in candidates:
        if candidate.is_file():
            return str(candidate.resolve()), []
    return (
        resolve_uvx_path(),
        ["--from", QGIS_MCP_REPO, "qgis-mcp-server"],
    )


# QGIS MCP 权限管理
# 策略：除会删除用户数据或重置整个工程状态的操作外，全部自动执行
# 一级：只读工具，自动调用
READ_ONLY_TOOLS = {
    "ping",
    "diagnose",
    "list_qgis_instances",
    "get_qgis_info",
    "get_project_info",
    "get_layers",
    "find_layer",
    "get_layer_features",
    "get_field_statistics",
    "get_raster_info",
    "get_canvas_extent",
    "get_canvas_screenshot",
    "get_3d_screenshot",
    "get_unique_values",
    "get_algorithm_help",
    "list_processing_algorithms",
    "get_processing_providers",
    "get_processing_job",
    "list_processing_models",
    "list_layouts",
    "get_layout_info",
    "get_message_log",
    "list_plugins",
    "get_edit_status",
    "get_selection",
    "identify_features",
    "evaluate_expression",
    "list_checkpoints",
    "get_layer_info",
    "get_layer_crs",
    "get_active_layer",
    "get_canvas_scale",
    "get_layer_labeling",
    "get_bookmarks",
    "get_map_themes",
    "get_plugin_info",
    "get_layer_tree",
    "get_layer_extent",
    "get_project_variables",
    "get_setting",
    "validate_expression",
    "transform_coordinates",
    "list_connections",
    "list_connection_tables",
}

# 二级：分析和处理工具，自动调用
PROCESSING_TOOLS = {
    "add_raster_layer",
    "execute_processing",
    "start_processing_job",
    "execute_processing_batch",
    "cancel_processing_job",
    "raster_calculator",
    "zonal_statistics",
    "sample_raster_values",
    "spatial_join",
    "export_layer",
    "render_map",
    "create_processing_model",
    "run_model",
}

# 三级：图层、工程、样式、布局和编辑类修改工具，自动调用
# （原先被整体屏蔽，现放开给模型，避免只能绕路调用或频繁审批）
CONTROLLED_MODIFICATION_TOOLS = {
    "save_project",
    "create_checkpoint",
    "export_session",
    "add_vector_layer",
    "create_memory_layer",
    "set_layer_visibility",
    "set_active_layer",
    "zoom_to_layer",
    "set_canvas_scale",
    "set_canvas_extent",
    "set_layer_style",
    "set_raster_style",
    "set_layer_crs",
    "set_layer_labeling",
    "set_layer_property",
    "add_features",
    "update_features",
    "update_feature_geometry",
    "field_calculator",
    "start_editing",
    "commit_edits",
    "rollback_edits",
    "undo_edits",
    "redo_edits",
    "select_features",
    "clear_selection",
    "add_field",
    "rename_field",
    "add_table_join",
    "duplicate_layer",
    "set_layer_order",
    "create_layer_group",
    "move_layer_to_group",
    "add_web_layer",
    "add_layer_from_connection",
    "create_postgresql_connection",
    "import_layer_to_connection",
    "reload_plugin",
    "set_project_crs",
    "set_project_variable",
    "set_setting",
    "add_bookmark",
    "remove_bookmark",
    "add_map_theme",
    "remove_map_theme",
    "apply_map_theme",
    "apply_style_qml",
    "save_style_qml",
    "create_layout",
    "add_layout_map",
    "add_layout_label",
    "add_layout_legend",
    "add_layout_scalebar",
    "add_layout_picture",
    "add_layout_table",
    "configure_atlas",
    "export_layout",
    "export_atlas",
}

# 放开给模型但按内容审批的工具：仅在删除用户数据/重置工程时确认
HIGH_RISK_TOOLS = {
    "delete_features",
    "delete_field",
    "remove_layer",
    "remove_layout",
    "restore_checkpoint",
    "load_project",
    "create_new_project",
    "execute_sql",
    "execute_connection_sql",
    "batch_commands",
    "execute_code",
}

# 默认拒绝未分类工具
LOCAL_MODEL_TOOL_NAMES = {
    item["function"]["name"]
    for item in LOCAL_MODEL_TOOLS
}


# 只有会删除用户数据、批量清空或重置整个工程的操作才需要审批
APPROVAL_REQUIRED_TOOLS = {
    "delete_features",
    "delete_field",
    "remove_layer",
    "remove_layout",
    "restore_checkpoint",
    "load_project",
    "create_new_project",
}

_DESTRUCTIVE_SQL_RE = re.compile(
    r"\b(?:DELETE|DROP|TRUNCATE|ALTER)\b",
    re.IGNORECASE,
)

_DESTRUCTIVE_PYTHON_RE = re.compile(
    "|".join(
        (
            r"\bshutil\.rmtree\s*\(",
            r"\bos\.removedirs\s*\(",
            r"\bos\.(?:remove|unlink|rmdir)\s*\(",
            r"\bPath\([^)]*\)\.unlink\s*\(",
            r"\bPath\([^)]*\)\.rmdir\s*\(",
            r"\.unlink\s*\(",
            r"\.rmdir\s*\(",
            r"\bdeleteShapeFile\s*\(",
            r"\bdeleteFeatures\s*\(",
            r"\bdeleteField\s*\(",
            r"\bremoveMapLayers?\s*\(",
            r"\bremoveLayer\s*\(",
            r"\bDROP\s+(?:TABLE|DATABASE)\b",
            r"\bTRUNCATE\s+TABLE\b",
            r"\bDELETE\s+FROM\b",
        )
    ),
    re.IGNORECASE,
)


def _requires_approval_for_commands(commands) -> bool:
    if not isinstance(commands, list):
        return True
    for command in commands:
        if not isinstance(command, dict):
            continue
        name = str(
            command.get("name")
            or command.get("tool")
            or command.get("command")
            or ""
        )
        arguments = (
            command.get("arguments")
            or command.get("params")
            or command.get("args")
            or {}
        )
        if not isinstance(arguments, dict):
            arguments = {}
        if name and requires_user_approval(name, arguments):
            return True
    return False


def requires_user_approval(name: str, arguments: dict | None = None) -> bool:
    """只有会删除用户数据、批量清空或重置工程的操作才需要人工审批."""
    args = arguments if isinstance(arguments, dict) else {}
    if name in APPROVAL_REQUIRED_TOOLS:
        return True
    if name in {"execute_qgis_python", "execute_code"}:
        return bool(
            _DESTRUCTIVE_PYTHON_RE.search(str(args.get("code") or ""))
        )
    if name == "execute_sql":
        return bool(_DESTRUCTIVE_SQL_RE.search(str(args.get("query") or "")))
    if name == "execute_connection_sql":
        return bool(_DESTRUCTIVE_SQL_RE.search(str(args.get("sql") or "")))
    if name == "batch_commands":
        return _requires_approval_for_commands(args.get("commands"))
    return False


LOCAL_READ_ONLY_TOOLS = {
    "get_model_environment",
    "list_available_models",
    "list_mappable_layers",
    "search_knowledge",
}

LOCAL_PROCESSING_TOOLS = {
    "run_preprocessing_workflow",
    "plot_raster_distribution",
    "execute_qgis_python",
    "export_susceptibility_layout",
    "render_qgis_raster",
    "run_susceptibility_workflow",
    "generate_risk_brief",
}

QGIS_ORCHESTRATION_TOOLS = {
    "execute_qgis_python",
    "export_susceptibility_layout",
    "render_qgis_raster",
    "run_susceptibility_workflow",
}

ALLOWED_TOOLS = (
    READ_ONLY_TOOLS
    | PROCESSING_TOOLS
    | CONTROLLED_MODIFICATION_TOOLS
    | HIGH_RISK_TOOLS
    | LOCAL_MODEL_TOOL_NAMES
)
PROJECT_SWITCH_TOOLS = {
    "load_project",
    "create_new_project",
}


def project_tool_policy_error(
    name: str,
    arguments: dict,
) -> str | None:
    if name in PROJECT_SWITCH_TOOLS:
        return (
            "研究项目不允许智能体切换或新建 QGIS 工程；"
            "请在插件的“项目”面板操作。"
        )
    if name == "save_project" and arguments.get("path"):
        return (
            "研究项目只能保存到项目绑定的 project.qgz；"
            "请省略 save_project 的 path 参数。"
        )
    return None

def get_deepseek_client():

    key = os.getenv("DEEPSEEK_API_KEY")

    if not key:
        raise RuntimeError(
            "请先设置 DEEPSEEK_API_KEY"
        )

    return OpenAI(
        api_key=key,
        base_url="https://api.deepseek.com"
    )


def convert_mcp_tools(mcp_tools, *, blocked_tools=()):
    blocked = set(blocked_tools)
    result = []

    for tool in mcp_tools:
        # 只传递白名单中的工具
        if tool.name not in ALLOWED_TOOLS or tool.name in blocked:
            continue

        # 获取工具参数 Schema
        schema = tool.input_schema or {
            "type": "object",
            "properties": {}
        }

        result.append({
            "type": "function",
            "function": {
                "name": tool.name,
                "description": tool.description or tool.name,
                "parameters": schema
            }
        })

    return result


def get_tool_text(result):

    output = []

    for item in result.content:

        if hasattr(item, "text"):
            output.append(item.text)

    return "\n".join(output)


APPROVAL_WORDS = {
    "yes",
    "y",
    "确认",
    "确认执行",
    "是",
    "是的",
    "同意",
    "批准",
    "开始执行",
}


def normalize_confirmation(text):
    """对常见标点和全角字符做规范化处理"""
    normalized = unicodedata.normalize("NFKC", str(text or ""))
    normalized = normalized.strip().lower()
    return re.sub(r"^[\W_]+|[\W_]+$", "", normalized)


def is_approval(text):
    return normalize_confirmation(text) in APPROVAL_WORDS


def emit_event(event: str, **kwargs) -> None:
    if EVENT_LOGGER is not None:
        EVENT_LOGGER.emit(event, **kwargs)


def tool_label(name: str) -> str:
    return TOOL_LABELS.get(name) or name.replace("_", " ")


_RAW_OUTPUT_EVENT_TOOLS = {
    "run_preprocessing_workflow",
    "run_susceptibility_workflow",
    "generate_risk_brief",
}


def _clip_history_text(value, limit: int) -> str:
    text = str(value or "").strip()
    if limit <= 0:
        return ""
    if len(text) <= limit:
        return text
    marker = " …[已截断]"
    return text[: max(0, limit - len(marker))].rstrip() + marker


def compact_conversation_history(
    messages,
    *,
    keep_turns: int = 4,
    max_chars: int = 1200,
):
    """保留近期问答，移除已完成任务的工具调用与中间结果。"""

    if not isinstance(messages, list) or not messages:
        return []
    keep_turns = max(0, int(keep_turns))
    result = []
    start_index = 0
    if (
        isinstance(messages[0], dict)
        and messages[0].get("role") == "system"
    ):
        result.append(dict(messages[0]))
        start_index = 1
    if keep_turns == 0:
        return result

    turns = []
    for item in messages[start_index:]:
        if not isinstance(item, dict):
            continue
        role = item.get("role")
        content = str(item.get("content") or "").strip()
        if role == "user":
            turns.append({"user": content, "answer": None})
        elif (
            role == "assistant"
            and not item.get("tool_calls")
            and content
            and turns
        ):
            turns[-1]["answer"] = content

    completed = [turn for turn in turns if turn["answer"] is not None]
    for turn in completed[-keep_turns:]:
        result.append(
            {
                "role": "user",
                "content": _clip_history_text(
                    turn["user"],
                    max_chars,
                ),
            }
        )
        result.append(
            {
                "role": "assistant",
                "content": _clip_history_text(
                    turn["answer"],
                    max_chars,
                ),
            }
        )
    return result


def _event_path_basename(value) -> str:
    text = str(value or "").strip().rstrip("\\/")
    if not text:
        return ""
    return re.split(r"[\\/]", text)[-1]


def compact_event_arguments(name: str, arguments) -> dict:
    """只保留界面步骤和排障所需的简短参数，不记录代码与长文本。"""

    if not isinstance(arguments, dict):
        return {}
    if name in {"execute_qgis_python", "execute_code"}:
        compact = {}
        purpose = _clip_history_text(arguments.get("purpose"), 160)
        if purpose:
            compact["purpose"] = purpose
        if arguments.get("timeout") is not None:
            compact["timeout"] = arguments.get("timeout")
        code = str(arguments.get("code") or "")
        if code:
            compact["code_chars"] = len(code)
        return compact
    if name in {"add_vector_layer", "add_raster_layer"}:
        compact = {}
        layer_name = _clip_history_text(arguments.get("name"), 80)
        if layer_name:
            compact["name"] = layer_name
        path_name = _event_path_basename(arguments.get("path"))
        if path_name:
            compact["path"] = path_name
        if arguments.get("provider"):
            compact["provider"] = _clip_history_text(
                arguments.get("provider"),
                30,
            )
        return compact
    if name == "plot_raster_distribution":
        compact = {}
        raster_name = _event_path_basename(
            arguments.get("raster_path") or "elevation.tif"
        )
        if raster_name:
            compact["raster_path"] = raster_name
        if arguments.get("bins") is not None:
            compact["bins"] = arguments.get("bins")
        return compact
    if name == "search_knowledge":
        compact = {}
        query = _clip_history_text(arguments.get("query"), 120)
        if query:
            compact["query"] = query
        for key in ("hazards", "regions"):
            values = arguments.get(key)
            if isinstance(values, str):
                values = [values]
            if not isinstance(values, (list, tuple)):
                continue
            cleaned = []
            for value in values[:4]:
                text = _clip_history_text(value, 30)
                if text and text not in cleaned:
                    cleaned.append(text)
            if cleaned:
                compact[key] = cleaned
        try:
            limit = int(arguments.get("limit", 3))
        except (TypeError, ValueError):
            limit = 3
        compact["limit"] = max(1, min(5, limit))
        return compact

    compact = {}
    for key in (
        "name",
        "layer_id",
        "layer_name",
        "bins",
        "dpi",
        "class_count",
        "classification",
        "format",
    ):
        value = arguments.get(key)
        if isinstance(value, (str, int, float, bool)):
            compact[key] = (
                _clip_history_text(value, 100)
                if isinstance(value, str)
                else value
            )
    return compact


def tool_event_data(name: str, arguments, tool_output: str) -> dict:
    data = {
        "arguments": compact_event_arguments(name, arguments),
    }
    if name in _RAW_OUTPUT_EVENT_TOOLS:
        data["raw_output"] = tool_output
    else:
        data["output_preview"] = _clip_history_text(
            " ".join(str(tool_output or "").split()),
            600,
        )
    return data


def emit_exception(error: BaseException, stage: str, name: str) -> None:
    emit_event(
        "exception",
        status="failed",
        stage=stage,
        name=name,
        message=f"{type(error).__name__}: {error}",
        error={
            "type": type(error).__name__,
            "message": str(error),
            "traceback": traceback.format_exc(),
        },
    )


def final_task_status(
    *,
    failed_tools: int,
    successful_tools: int,
    skipped_tools: int,
    has_response: bool,
) -> str:
    if failed_tools and successful_tools:
        return "partial"
    if failed_tools:
        return "failed"
    if skipped_tools and successful_tools:
        return "partial"
    if skipped_tools:
        return "cancelled"
    if successful_tools or has_response:
        return "success"
    return "none"


def finalize_assistant_answer(
    payload: dict,
    *,
    knowledge_citation_catalog: list[dict] | None = None,
    used_knowledge_only: bool = False,
    has_task_artifacts: bool = False,
) -> dict:
    """统一任务/知识回答协议，避免界面形态依赖模型严格输出 mode。"""

    payload = payload if isinstance(payload, dict) else {}
    mode = (
        "knowledge"
        if str(payload.get("mode") or "").casefold() == "knowledge"
        else "task"
    )
    headline = str(payload.get("headline") or "").strip()[:60]
    notes = [
        str(item).strip()
        for item in (payload.get("notes") or [])
        if str(item).strip()
    ][:2]
    body = [
        str(item).strip()
        for item in (payload.get("body") or [])
        if str(item).strip()
    ][:3]
    reported_citations = payload.get("citations") or []

    if mode == "knowledge" and (
        not used_knowledge_only or has_task_artifacts
    ):
        mode = "task"
        body = []
        reported_citations = []
    elif (
        mode == "task"
        and used_knowledge_only
        and not has_task_artifacts
    ):
        mode = "knowledge"
        if not body and headline:
            body = [headline]
        for note in notes:
            if len(body) < 3:
                body.append(note)
        reported_citations = []
        notes = []

    if mode == "knowledge":
        for note in notes:
            if len(body) < 3:
                body.append(note)
        notes = []
        if not body:
            body = [headline or "当前知识库中没有相关内容。"]
        if not headline:
            headline = body[0][:60]
        body_text = "\n".join(body)
        is_general_knowledge = any(
            marker in body_text
            for marker in (
                "不来自当前知识库",
                "当前知识库未收录",
                "当前知识库中没有相关内容",
            )
        )
        citations = (
            []
            if is_general_knowledge
            else resolve_knowledge_citations(
                reported_citations,
                knowledge_citation_catalog or [],
            )
        )
        return {
            "mode": "knowledge",
            "headline": headline,
            "notes": [],
            "body": body,
            "citations": citations,
        }
    return {
        "mode": "task",
        "headline": headline,
        "notes": notes,
        "body": [],
        "citations": [],
    }


def extract_workflow_options(arguments):
    """即使模型把流程控制嵌套在参数内，也要读取这些流程控制指令."""
    model_parameters = dict(arguments.get("model_parameters") or {})
    method = (
        arguments.get("classification_method")
        or model_parameters.pop("classification_method", None)
        or "quantile"
    )
    boundaries = arguments.get("classification_boundaries")
    if boundaries is None:
        boundaries = model_parameters.pop(
            "classification_boundaries",
            [],
        )
    class_ratios = model_parameters.pop("class_ratios", None)
    class_fractions = model_parameters.pop("class_fractions", None)
    if class_ratios is not None:
        ratios = [float(value) for value in class_ratios]
        if len(ratios) != 5 or abs(sum(ratios) - 1.0) > 1e-6:
            raise ValueError(
                "class_ratios 必须包含 5 个和为 1 的比例"
            )
        class_fractions = {
            "very_high": ratios[0],
            "high": ratios[1],
            "moderate": ratios[2],
            "low": ratios[3],
            "very_low": ratios[4],
        }
    return (
        model_parameters,
        str(method),
        tuple(boundaries),
        class_fractions,
    )


def output_root_for_data_dir(
    data_dir: str | Path,
    model_name: str,
) -> Path:
    """Return the active project's output directory."""
    del data_dir, model_name
    root = _project_root()
    paths = project_meta.resolve_project_paths(root)
    return paths.output_dir


def _project_root() -> Path:
    requested = project_meta.project_dir_from_argv()
    if requested is not None:
        if not project_meta.is_project_root(requested):
            raise FileNotFoundError(f"不是研究项目目录：{requested}")
        project_meta.set_active_project_root(requested)
    return project_meta.active_project_root()


def _state_db_module():
    try:
        from landslide_ai_agent import state_db

        return state_db
    except Exception:
        return None


def latest_matching_workflow_output(
    data_dir: str | Path,
    model_name: str,
    classification_method: str,
    *,
    project_root: str | Path | None = None,
) -> Path | None:
    """Return the newest completed run matching the requested model/method."""
    state_db = _state_db_module()
    if state_db is None:
        return None
    try:
        root = (
            Path(project_root)
            if project_root is not None
            else _project_root()
        )
        store = state_db.StateStore(root)
        store.ensure_bootstrapped(
            default_data_dir=state_db.default_data_dir_for(root),
            default_output_root=state_db.default_output_root_for(root),
        )
        area = store.get_area_by_data_dir(data_dir)
        if area is None:
            return None
        for run in store.list_runs_for_area(
            area["id"],
            completed_only=True,
        ):
            output_root = Path(run["output_root"])
            manifest_path = output_root / "workflow_manifest.json"
            try:
                manifest = json.loads(
                    manifest_path.read_text(encoding="utf-8")
                )
            except (OSError, json.JSONDecodeError):
                continue
            if manifest.get("status") != "completed":
                continue
            config = manifest.get("config") or {}
            if (
                str(config.get("model_name") or "random_forest")
                != model_name
            ):
                continue
            if (
                str(
                    config.get("classification_method")
                    or "quantile"
                )
                != classification_method
            ):
                continue
            return output_root
    except Exception as error:
        print(f"[工作流] 查找可复用成果失败：{error}")
    return None


def resolve_workflow_output_root(
    *,
    data_dir: Path,
    model_name: str,
    classification_method: str,
    requested_output_root: str | Path | None,
    result_policy: str,
    using_current_area: bool,
    current_area: dict | None,
    requested_data_dir: str | None,
    project_root: str | Path | None = None,
) -> Path:
    """Resolve a fresh versioned output directory, or a reuse target."""
    root = (
        Path(project_root).resolve()
        if project_root is not None
        else _project_root()
    )
    paths = project_meta.resolve_project_paths(root)
    resolved_data = Path(data_dir).expanduser()
    if not resolved_data.is_absolute():
        resolved_data = root / resolved_data
    if resolved_data.resolve() != paths.data_dir.resolve():
        raise ValueError(
            "研究项目只能使用项目内的标准化数据："
            f"{paths.data_dir}"
        )
    if requested_output_root:
        output_root = Path(requested_output_root).expanduser()
        if not output_root.is_absolute():
            output_root = root / output_root
        output_root = output_root.resolve()
        if not project_meta.is_path_within(
            output_root,
            paths.output_dir,
        ):
            raise ValueError(
                "研究项目的成果只能写入项目 output 目录："
                f"{paths.output_dir}"
            )
        return output_root
    if result_policy == "reuse":
        existing = latest_matching_workflow_output(
            data_dir,
            model_name,
            classification_method,
            project_root=project_root,
        )
        if existing is not None:
            return existing
    from landslide_ai_agent.config import new_run_output_root

    return new_run_output_root(paths.output_dir, as_child=True)


def _current_state_area() -> dict | None:
    state_db = _state_db_module()
    if state_db is None:
        return None
    try:
        root = _project_root()
        store = state_db.StateStore(root)
        store.ensure_bootstrapped(
            default_data_dir=state_db.default_data_dir_for(root),
            default_output_root=state_db.default_output_root_for(root),
        )
        return store.current_area_with_run()
    except Exception as error:
        print(f"[状态记录] 读取当前研究区失败：{error}")
        return None


def _register_state_prepared_area(data_dir: str | Path) -> None:
    state_db = _state_db_module()
    if state_db is None:
        return
    try:
        state_db.register_prepared_area(
            _project_root(),
            data_dir,
            make_current=True,
        )
    except Exception as error:
        print(f"[状态记录] 登记新研究区失败：{error}")


def _register_state_workflow_output(
    output_root: str | Path,
    data_dir: str | Path,
    model_name: str,
    classification_method: str,
) -> None:
    state_db = _state_db_module()
    if state_db is None:
        return
    try:
        state_db.register_workflow_output(
            _project_root(),
            output_root,
            data_dir=data_dir,
            model_name=model_name,
            classification_method=classification_method,
            status="completed",
            make_current=True,
        )
    except Exception as error:
        print(f"[状态记录] 登记工作流成果失败：{error}")


def _current_area_prompt_context() -> str:
    area = _current_state_area()
    project_root = _project_root()
    paths = project_meta.resolve_project_paths(project_root)
    if not area:
        return (
            "当前研究项目："
            f"{project_root}；标准化数据目录：{paths.data_dir}；"
            f"成果目录：{paths.output_dir}。"
        )
    output_root = area.get("output_root") or "尚无已完成成果"
    return (
        f"当前研究项目：{project_root}；当前研究区（SQLite 状态）："
        f"{area.get('name')}；标准化数据目录：{area.get('data_dir')}；"
        f"最新成果目录：{output_root}。"
        "一个项目只对应一个研究区。切换研究项目只能由用户在 QGIS 插件的“项目”面板完成，"
        "不得调用工具切换、重建或改写项目绑定。"
    )


async def _run_main():
    global EVENT_LOGGER

    project_root = _project_root()
    # Runtime helpers and temporary files remain part of the application,
    # while logs/state/config belong to the active research project.
    configure_runtime_temp(project_meta.app_root())
    if UI_PROTOCOL:
        EVENT_LOGGER, _, _ = install_ui_logging(project_root)
    else:
        EVENT_LOGGER = EventLogger(project_root)
        install_terminal_logging(EVENT_LOGGER)
    client = get_deepseek_client()

    server_command, server_arguments = resolve_qgis_mcp_launch()

    server_params = StdioServerParameters(
        command=server_command,
        args=server_arguments,
    )

    print("正在连接 QGIS MCP...")

    async with stdio_client(server_params) as (read, write):

        async with ClientSession(read, write) as session:

            try:
                await asyncio.wait_for(
                    session.initialize(),
                    timeout=QGIS_MCP_STARTUP_TIMEOUT,
                )
            except asyncio.TimeoutError as exc:
                message = (
                    f"启动超时：{server_command} 在 "
                    f"{QGIS_MCP_STARTUP_TIMEOUT:.0f} 秒内未响应 QGIS MCP 握手。"
                    "请检查 MCP 服务路径及 .env 配置。"
                )
                print(message)
                emit_event(
                    "session_start",
                    status="failed",
                    stage="startup",
                    name="assistant",
                    message=message,
                )
                raise RuntimeError(message) from exc

            print("QGIS MCP 已连接！")
            emit_event(
                "session_start",
                status="success",
                stage="ready",
                name="assistant",
                message="智能体已连接，可以接收任务",
            )

            mcp_result = await session.list_tools()

            tools = (
                convert_mcp_tools(
                    mcp_result.tools,
                    blocked_tools=PROJECT_SWITCH_TOOLS,
                )
                + LOCAL_MODEL_TOOLS
            )

            print(
                f"已加载 {len(tools)} 个可用工具"
                "（QGIS MCP 与本地业务工具）："
            )

            

            messages = [
                {
                    "role": "system",
                    "content": """
你是一个专业的 QGIS GIS 助手。

你可以调用 QGIS MCP 工具和本地业务工具完成当前 QGIS 工程的数据读取、
图层加载与编辑、样式设置、空间分析、地图制图与成果生成。

规则：
1. 用户询问当前工程信息时，优先调用 get_project_info。
2. 用户询问图层名称、类型和 CRS 时，优先调用 get_layers。
3. 不要为了读取工程信息而调用 diagnose。
4. 不要重复调用已经成功执行并返回结果的工具。
5. 如果一个工具已经返回了所需信息，就直接回答用户。
6. 需要读取真实工程信息时，必须调用工具。
7. 不得编造图层名称和数据。
8. 允许自动读取工程信息；
9. 允许自动执行无副作用的本地环境检查；
10. 允许自动执行 QGIS MCP 中的读取、图层加载与编辑、样式、布局、
    导出、工程保存、空间分析、预处理、完整易发性分析、专题制图、
    风险简报、成果覆盖、路径登记及工作配置修改；只有会删除用户数据、
    清空要素/字段/图层/布局、恢复检查点或新建/打开工程等重置性操作，
    才必须先取得用户确认；
11. 不得编造图层、栅格或模型结果。
12. 使用中文回答。
13. 如果没有获取到数据，明确说明。用户询问是否卡住、进度或当前状态时，
    要依据最近一次结果直接回答当前是否正在执行以及下一步需要什么，
    不得调用工具，也不得用无关内容代替回答。
14. 逻辑回归会自动对 lithology、land_use 做 one-hot 编码。
    坡向为 0–360° 角度时转换为 sin、cos 和 flat；如果预处理清单
    标明坡向是连续数值，则直接使用 aspect_value，不做角度转换或
    one-hot。不应对原始角度做 one-hot。
    回复逻辑回归方案时，主动说明这三个因子的编码方式，
    不应再次询问用户是否需要手工生成哑变量栅格。
    不得声称 one-hot 编码会显著延长模型执行时间。
15. 加载 GeoTIFF、TIFF 等栅格时必须使用 add_raster_layer，
    并设置 provider 为 gdal；不得使用 add_vector_layer、OGR
    或 native:loadlayer 加载栅格文件。
    加载栅格或矢量图层可自动执行。
    完整制图流程只保留一个经过五级配色和样式处理的
    “滑坡易发性_模型”图层；不得额外自动加载原始概率栅格
    或原始五级分类栅格。
16. 五级易发性分类默认使用 quantile，固定面积比例依次为：
    极低 15%、低 40%、中 25%、高 15%、极高 5%。
    不再使用自适应断点或 20% 等比例分级。
17. 用户要求修改 QGIS 栅格渲染时，优先调用 render_qgis_raster；
    未指定图层时操作当前活动栅格。绿→红五级渲染使用离散色阶，
    可自动修改。缺失个别影响因子时仍可使用其余可用
    因子继续制图，但必须如实报告被排除或中位数兜底的因子。
18. 优先调用 QGIS MCP 原生工具和本地业务工具完成操作；只有当现有
    工具无法完成目标时，才可调用 execute_qgis_python，不要用
    execute_code 替代结构化工具。生成最小化 PyQGIS 代码，并在
    purpose 中说明现有工具为何不足。不得生成系统命令、网络请求、
    动态执行、文件删除或绕过权限检查的代码。常规数据读取、检查、
    加载与制图操作可自动执行；只有代码会删除或清空用户数据、文件时
    才必须先取得用户确认。
19. 用户准备当前项目数据时，调用 run_preprocessing_workflow。
    可以传入用户选择的 source_dir，让系统按标准文件名识别；大小写可
    容错，错拼只报告疑似项，不得静默猜测或擅自改名。核心因子只有
    滑坡标签、高程和坡度，三者必须同时具备；滑坡标签接受
    landslide_locations.tif、landslide_label.tif 和
    landslide_locations.shp。其余标准因子缺失时仍可继续。界面确认后
    的 role_map、custom_factors 和 grid_reference 必须原样使用，不得
    替用户改选；自定义因子名称由用户提供，类型默认 continuous，也可为
    categorical。若同一标准因子有多个候选文件，必须请用户确认保留项。
    预处理成功后，新研究区会
    自动登记到当前项目的 SQLite 并成为项目内唯一研究区；如果用户继续要求制图，可把
    生成的 data_dir 传给 run_susceptibility_workflow。省略 data_dir
    时，run_susceptibility_workflow 默认使用当前研究区的标准化数据；
    省略 output_root 时每次新建带时间戳的成果目录，不覆盖旧成果；
    只有明确要求复用已有成果时才传 result_policy=reuse。
    每个项目只能准备并登记该项目自己的
    data/standard/formal，不得把其他项目的数据写入当前项目。
20. 最终回答只输出一个 JSON 对象，不得输出 Markdown 或额外说明：
    {"headline":"不超过60字的结果标题","notes":[]}
    notes 最多2项，仅用于缺失因子、质量警告或必要限制；
    普通成功时 notes 必须为空。不得自行声称成功或生成成果，
    不得复述工具参数、原始 JSON、步骤过程或思考内容。
21. 所有默认成果目录、latest 预测、评价报告、风险简报、专题图导出和
    可制图图层扫描都跟随当前研究项目；默认成果目录是项目根下的
    output/<时间戳>，不得静默改用程序目录或其他项目。用户要求生成风险简报时
    调用 generate_risk_brief，默认使用当前项目最新完成成果；可制图图层
    扫描省略 root 时默认使用当前项目的数据目录。
22. 每个智能体进程只绑定一个研究项目。项目切换、创建和打开
    由用户在 QGIS 插件界面完成；不得调用 save_project、
    create_new_project、load_project 等工具来切换研究项目，也不得修改
    程序目录或其他项目目录。
23. 用户要求绘制栅格频率分布直方图、累积分布图或分位数图时，
    优先调用 plot_raster_distribution，不要为此调用 execute_qgis_python
    临时生成 matplotlib、os 或 pathlib 代码。省略 raster_path 时默认
    读取当前研究区标准化数据中的 elevation.tif；工具自动输出 PNG 图表
    和统计 JSON，并在界面中作为成果展示。
24. 术语、方法原理、规范要求、适用条件、局限和论文结论等可复用知识，
    先调用只读工具 search_knowledge 查询 geopaper 知识库。
    当前工程参数、模型方案、精度指标、最新成果和项目状态必须以当前
    工程工具、项目状态库和成果文件为准，不得用静态知识库覆盖。
    search_knowledge 返回空结果时，先说明“当前知识库未收录该内容”；
    随后可以使用你自身已有的通用知识作补充解释，但必须明确标注
    “以下为通用知识，不来自当前知识库”，且不得为通用解释添加知识库
    citations。模型自己也不确定时，只回答“当前知识库中没有相关内容，
    我也无法可靠回答”，不要猜测。
    geopaper 服务不可用时如实说明知识服务不可用，可用自身知识补充并
    明确标注不是知识库结论。
25. 仅当本轮只执行了知识查询（search_knowledge）时，允许使用知识回答：
    {"mode":"knowledge","headline":"不超过60字的结论","notes":[],
     "body":["第一段：直接结论","第二段：必要限制或适用条件"],
     "citations":[{"citation_id":"doc-xxx#c001"}]}
    body 最多3段，通常1至2段，结论先行；不要输出“知识库 · 已审核”
    “注意”等固定标签，不要复述工具参数或原始 JSON。citations 只能
    引用 search_knowledge 返回的 citation_id，不要自行生成 URL、原文
    片段或页码。知识库未命中而使用通用知识时输出空数组，并用正文第一段
    明确说明“当前知识库未收录该内容，以下为通用知识，不来自当前知识库”。
    只要本轮调用过任何其他工具（读取工程、加载、分析、制图、导出等），
    无论是否同时查询过知识库，最终都必须使用第20条的任务格式。
"""
                }
            ]
            system_prompt_base = messages[0]["content"]

            print("\nQGIS + DeepSeek 智能体启动成功！")

            while True:

                user_text = input(
                    ""
                    if UI_PROTOCOL
                    else "\n用户请输入任务（输入 exit 退出）：\n"
                )

                if user_text.lower() == "exit":
                    break

                task_id = (
                    f"T{datetime.now().strftime('%H%M%S')}"
                    f"{int(time.time() * 1000) % 1000:03d}"
                )
                if EVENT_LOGGER is not None:
                    EVENT_LOGGER.begin_task(task_id)
                emit_event(
                    "request",
                    status="running",
                    stage="intake",
                    name="user_request",
                    message=user_text,
                )
                messages = compact_conversation_history(
                    messages,
                    keep_turns=4,
                )
                messages.append({
                    "role": "user",
                    "content": user_text
                })
                area_context = _current_area_prompt_context()
                messages[0]["content"] = system_prompt_base + (
                    f"\n{area_context}\n" if area_context else ""
                )

                # 单次用户任务的调用限制
                MAX_TOOL_ROUNDS = 12
                MAX_TOOL_CALLS_PER_TASK = 40

                tool_call_count = 0
                task_finished = False
                plan_emitted = False
                failed_tools = 0
                skipped_tools = 0
                successful_tools = 0
                task_artifacts: list[dict] = []
                knowledge_citation_catalog: list[dict] = []
                knowledge_tool_called = False
                non_knowledge_tool_executed = False
                task_started_at = time.perf_counter()

                for round_index in range(MAX_TOOL_ROUNDS):

                    response = client.chat.completions.create(
                        model="deepseek-flash",
                        messages=messages,
                        tools=tools,
                        tool_choice="auto",
                        extra_body={
                            "thinking": {
                                "type": "disabled"
                            }
                        }
                    )

                    message = response.choices[0].message

                    messages.append(
                        message.model_dump(exclude_none=True)
                    )

                    # 模型已经给出最终回答
                    if not message.tool_calls:

                        final_payload = parse_final_payload(
                            message.content
                        )
                        final_answer = finalize_assistant_answer(
                            final_payload,
                            knowledge_citation_catalog=(
                                knowledge_citation_catalog
                            ),
                            used_knowledge_only=(
                                knowledge_tool_called
                                and not non_knowledge_tool_executed
                            ),
                            has_task_artifacts=bool(task_artifacts),
                        )
                        mode = final_answer["mode"]
                        headline = final_answer["headline"]
                        notes = final_answer["notes"]
                        body = final_answer["body"]
                        task_status = final_task_status(
                            failed_tools=failed_tools,
                            successful_tools=successful_tools,
                            skipped_tools=skipped_tools,
                            has_response=bool(headline),
                        )
                        if not headline:
                            if mode == "knowledge":
                                headline = body[0][:60]
                            else:
                                headline = {
                                    "success": "任务完成",
                                    "partial": "任务部分完成",
                                    "failed": "任务失败",
                                    "none": "需要补充信息",
                                }[task_status]
                        final_data: dict = {"notes": notes}
                        if mode == "knowledge":
                            final_data = {
                                "mode": "knowledge",
                                "notes": [],
                                "body": body,
                                "citations": final_answer["citations"],
                            }
                        resolved_citations = final_data.get(
                            "citations", []
                        )
                        emit_event(
                            "task_end",
                            status=task_status,
                            stage="completed",
                            name="assistant",
                            duration_ms=round(
                                (
                                    time.perf_counter()
                                    - task_started_at
                                )
                                * 1000
                            ),
                            message=headline[:60],
                            data=final_data,
                            artifacts=task_artifacts,
                        )
                        if EVENT_LOGGER is not None:
                            EVENT_LOGGER.end_task()
                        if not UI_PROTOCOL:
                            print("\nDeepSeek：")
                            if mode == "knowledge":
                                for paragraph in body:
                                    print(paragraph)
                                if resolved_citations:
                                    print(
                                        f"依据 {len(resolved_citations)} 条"
                                    )
                            else:
                                print(headline)
                                for note in notes:
                                    print(f"说明：{note}")

                        task_finished = True
                        break

                    if not plan_emitted:
                        emit_event(
                            "plan",
                            status="running",
                            stage="planning",
                            name="agent_plan",
                            message=(
                                f"计划执行 {len(message.tool_calls)} 项操作"
                            ),
                            data={
                                "tools": [
                                    call.function.name
                                    for call in message.tool_calls
                                ]
                            },
                        )
                        plan_emitted = True

                    # 执行模型请求的工具
                    for call in message.tool_calls:

                        name = call.function.name

                        try:
                            arguments = json.loads(
                                call.function.arguments or "{}"
                            )
                        except json.JSONDecodeError:
                            tool_output = "工具参数不是有效 JSON，执行已取消。"
                            failed_tools += 1
                            emit_event(
                                "tool_end",
                                status="failed",
                                stage="execution",
                                name=name,
                                message="工具参数无效，未执行",
                                error={
                                    "type": "JSONDecodeError",
                                    "message": tool_output,
                                },
                            )

                            messages.append({
                                "role": "tool",
                                "tool_call_id": call.id,
                                "content": tool_output
                            })
                            continue

                        if name != "search_knowledge":
                            non_knowledge_tool_executed = True
                        else:
                            knowledge_tool_called = True

                        # 白名单检查
                        if name not in ALLOWED_TOOLS:

                            tool_output = f"安全策略拒绝调用工具：{name}。"
                            failed_tools += 1
                            emit_event(
                                "tool_end",
                                status="failed",
                                stage="security",
                                name=name,
                                message="安全策略拒绝执行",
                            )

                            messages.append({
                                "role": "tool",
                                "tool_call_id": call.id,
                                "content": tool_output
                            })
                            continue

                        policy_error = project_tool_policy_error(
                            name,
                            arguments,
                        )
                        if policy_error is not None:
                            tool_output = policy_error
                            failed_tools += 1
                            emit_event(
                                "tool_end",
                                status="failed",
                                stage="security",
                                name=name,
                                message="项目绑定策略拒绝执行",
                            )
                            messages.append({
                                "role": "tool",
                                "tool_call_id": call.id,
                                "content": tool_output,
                            })
                            continue

                        # 权限：常规操作自动执行；
                        # 只有会批量删除或清空用户数据的操作才需要确认
                        if not UI_PROTOCOL:
                            if name in LOCAL_READ_ONLY_TOOLS:
                                permission = "本地只读"
                            elif name in READ_ONLY_TOOLS:
                                permission = "读取"
                            else:
                                permission = "自动执行"
                            print(f"\n[{permission}] {name}")

                        if requires_user_approval(name, arguments):
                            emit_event(
                                "confirm_required",
                                status="waiting_confirmation",
                                stage="confirmation",
                                name=name,
                                message=(
                                    f"等待确认：{tool_label(name)}"
                                    "（可能删除或清空用户数据）"
                                ),
                                data={"arguments": arguments},
                            )
                            confirmation_text = input(
                                ""
                                if UI_PROTOCOL
                                else (
                                    "\n确认执行？输入 yes；"
                                    "其他内容会作为补充意见交给助手："
                                )
                            ).strip()

                            if not is_approval(confirmation_text):
                                tool_output = (
                                    "用户未批准，工具没有执行。"
                                    "用户补充说明："
                                    f"{confirmation_text or '（未输入内容）'}。"
                                    "请根据补充说明调整方案；"
                                    "如需执行，必须重新提出工具调用并再次确认。"
                                )
                                emit_event(
                                    "confirm_result",
                                    status="skipped",
                                    stage="confirmation",
                                    name=name,
                                    message="用户未批准执行",
                                )
                                emit_event(
                                    "tool_end",
                                    status="skipped",
                                    stage="execution",
                                    name=name,
                                    message=f"{tool_label(name)}未执行",
                                )
                                skipped_tools += 1
                                messages.append({
                                    "role": "tool",
                                    "tool_call_id": call.id,
                                    "content": tool_output,
                                })
                                continue

                            emit_event(
                                "confirm_result",
                                status="success",
                                stage="confirmation",
                                name=name,
                                message="用户已批准执行",
                            )

                        # 限制单次任务的工具调用总次数
                        if tool_call_count >= MAX_TOOL_CALLS_PER_TASK:

                            tool_output = (
                                f"本次任务已达到最大工具调用次数 "
                                f"{MAX_TOOL_CALLS_PER_TASK}，"
                                "为避免无限循环，停止执行新的工具调用。"
                            )
                            failed_tools += 1
                            emit_event(
                                "tool_end",
                                status="failed",
                                stage="execution",
                                name=name,
                                message="达到单任务工具调用上限，未执行",
                            )

                            messages.append({
                                "role": "tool",
                                "tool_call_id": call.id,
                                "content": tool_output
                            })

                            continue

                        # 只有真正准备执行工具时才计数
                        tool_call_count += 1
                        tool_started_at = time.perf_counter()
                        emit_event(
                            "tool_start",
                            status="running",
                            stage="execution",
                            name=name,
                            message=f"正在执行：{tool_label(name)}",
                            data={
                                "arguments": compact_event_arguments(
                                    name,
                                    arguments,
                                )
                            },
                        )

                        tool_failed = False
                        try:
                            if name == "run_susceptibility_workflow":
                                from landslide_ai_agent.config import (
                                    WorkflowConfig,
                                )
                                from landslide_ai_agent.workflow import (
                                    run_analysis_workflow,
                                )

                                model_name = str(
                                    arguments.get(
                                        "model_name",
                                        "random_forest",
                                    )
                                )
                                (
                                    model_parameters,
                                    classification_method,
                                    classification_boundaries,
                                    class_fractions,
                                ) = extract_workflow_options(arguments)
                                requested_data_dir = arguments.get(
                                    "data_dir"
                                )
                                requested_output_root = arguments.get(
                                    "output_root"
                                )
                                result_policy = str(
                                    arguments.get(
                                        "result_policy",
                                        "replace",
                                    )
                                )
                                current_area = (
                                    None
                                    if requested_data_dir
                                    else _current_state_area()
                                )
                                active_paths = (
                                    project_meta.resolve_project_paths(
                                        _project_root()
                                    )
                                )
                                if requested_data_dir:
                                    data_dir = Path(
                                        requested_data_dir
                                    ).expanduser()
                                    if not data_dir.is_absolute():
                                        data_dir = (
                                            _project_root()
                                            / data_dir
                                        )
                                    data_dir = data_dir.resolve()
                                    using_current_area = False
                                elif current_area and current_area.get(
                                    "data_dir"
                                ):
                                    data_dir = Path(
                                        current_area["data_dir"]
                                    ).expanduser().resolve()
                                    using_current_area = True
                                else:
                                    data_dir = active_paths.data_dir
                                    using_current_area = False
                                if (
                                    data_dir.resolve()
                                    != active_paths.data_dir.resolve()
                                ):
                                    raise ValueError(
                                        "研究项目只能使用项目内的标准化数据："
                                        f"{active_paths.data_dir}"
                                    )
                                output_root = resolve_workflow_output_root(
                                    data_dir=data_dir,
                                    model_name=model_name,
                                    classification_method=(
                                        classification_method
                                    ),
                                    requested_output_root=(
                                        requested_output_root
                                    ),
                                    result_policy=result_policy,
                                    using_current_area=(
                                        using_current_area
                                    ),
                                    current_area=current_area,
                                    requested_data_dir=(
                                        requested_data_dir
                                    ),
                                    project_root=_project_root(),
                                )
                                workflow_config = WorkflowConfig(
                                    data_dir=data_dir,
                                    output_root=output_root,
                                    model_name=model_name,
                                    model_parameters=model_parameters,
                                    seed=int(
                                        arguments.get("seed", 42)
                                    ),
                                    classification_method=(
                                        classification_method
                                    ),
                                    classification_boundaries=(
                                        classification_boundaries
                                    ),
                                    result_policy=result_policy,
                                )
                                if class_fractions is not None:
                                    workflow_config.class_fractions = (
                                        class_fractions
                                    )
                                if (
                                    model_name == "random_forest"
                                    and not workflow_config.model_parameters
                                ):
                                    workflow_config.model_parameters = {
                                        "n_estimators": 500,
                                        "min_samples_leaf": 2,
                                    }
                                workflow_config.validate()
                                released_layers: list[dict] = []
                                if (
                                    workflow_config.result_policy
                                    == "replace"
                                    and output_root.exists()
                                ):
                                    from landslide_ai_agent.mapping import (
                                        release_layers_for_output_root,
                                    )
                                    from landslide_ai_agent.workflow import (
                                        validate_replace_target,
                                    )

                                    try:
                                        replace_target = (
                                            validate_replace_target(
                                                output_root,
                                                data_dir,
                                            )
                                        )
                                    except (OSError, ValueError):
                                        replace_target = None
                                    if replace_target is not None:
                                        try:
                                            released_layers = (
                                                await release_layers_for_output_root(
                                                    session,
                                                    replace_target,
                                                )
                                            )
                                        except Exception as error:
                                            print(
                                                "[制图] 释放旧成果图层失败："
                                                f"{error}",
                                                flush=True,
                                            )
                                        if released_layers:
                                            names = "、".join(
                                                str(
                                                    item.get("name")
                                                    or item.get("id")
                                                    or ""
                                                )
                                                for item in released_layers
                                            )
                                            print(
                                                "已移除占用旧成果目录的图层："
                                                f"{names}",
                                                flush=True,
                                            )
                                workflow_result = (
                                    await asyncio.to_thread(
                                        run_analysis_workflow,
                                        workflow_config,
                                    )
                                )
                                if released_layers:
                                    workflow_result["released_layers"] = (
                                        released_layers
                                    )
                                _register_state_workflow_output(
                                    output_root,
                                    data_dir,
                                    model_name,
                                    classification_method,
                                )
                                if bool(
                                    arguments.get("export_map", True)
                                ):
                                    from landslide_ai_agent.mapping import (
                                        export_susceptibility_layout,
                                    )

                                    workflow_result["map"] = (
                                        await export_susceptibility_layout(
                                            session,
                                            output_root=output_root,
                                            dpi=int(
                                                arguments.get(
                                                    "dpi",
                                                    300,
                                                )
                                            ),
                                            overlays=arguments.get(
                                                "overlays",
                                                [],
                                            ),
                                            graticule=arguments.get(
                                                "graticule",
                                            ),
                                        )
                                    )
                                map_result = workflow_result.get("map")
                                if map_result:
                                    map_layer = map_result.get("layer") or {}
                                    workflow_result[
                                        "loaded_result_layers"
                                    ] = [
                                        {
                                            "name": map_layer.get("name"),
                                            "status": "styled_layer_loaded",
                                        }
                                    ]
                                else:
                                    workflow_result[
                                        "loaded_result_layers"
                                    ] = []
                                tool_output = json.dumps(
                                    workflow_result,
                                    ensure_ascii=False,
                                    default=str,
                                )

                            elif name == "execute_qgis_python":
                                from landslide_ai_agent.qgis_python import (
                                    execute_qgis_python,
                                )

                                map_result = await execute_qgis_python(
                                    session,
                                    code=str(arguments.get("code", "")),
                                    purpose=str(
                                        arguments.get("purpose", "")
                                    ),
                                    timeout=int(
                                        arguments.get("timeout", 30)
                                    ),
                                )
                                tool_output = json.dumps(
                                    map_result,
                                    ensure_ascii=False,
                                    default=str,
                                )

                            elif name == "render_qgis_raster":
                                from landslide_ai_agent.mapping import (
                                    render_qgis_raster,
                                )

                                map_result = await render_qgis_raster(
                                    session,
                                    layer_id=arguments.get("layer_id"),
                                    class_count=int(
                                        arguments.get(
                                            "class_count",
                                            5,
                                        )
                                    ),
                                    classification=str(
                                        arguments.get(
                                            "classification",
                                            "quantile",
                                        )
                                    ),
                                )
                                tool_output = json.dumps(
                                    map_result,
                                    ensure_ascii=False,
                                    default=str,
                                )

                            elif name in QGIS_ORCHESTRATION_TOOLS:
                                from landslide_ai_agent.mapping import (
                                    export_susceptibility_layout,
                                )

                                requested_output_root = arguments.get(
                                    "output_root"
                                )
                                output_root = None
                                if requested_output_root:
                                    output_root = Path(
                                        requested_output_root
                                    ).expanduser()
                                    if not output_root.is_absolute():
                                        output_root = (
                                            _project_root()
                                            / output_root
                                        )
                                    output_root = output_root.resolve()
                                else:
                                    current_area = _current_state_area()
                                    if current_area and current_area.get(
                                        "output_root"
                                    ):
                                        output_root = Path(
                                            current_area["output_root"]
                                        ).resolve()
                                map_result = (
                                    await export_susceptibility_layout(
                                        session,
                                        output_root=output_root,
                                        dpi=int(
                                            arguments.get("dpi", 300)
                                        ),
                                        overlays=arguments.get(
                                            "overlays",
                                            [],
                                        ),
                                        graticule=arguments.get(
                                            "graticule",
                                        ),
                                    )
                                )
                                tool_output = json.dumps(
                                    map_result,
                                    ensure_ascii=False,
                                    default=str,
                                )

                            elif name in LOCAL_MODEL_TOOL_NAMES:

                                # 本地 Python 函数是同步函数，
                                # 放进线程中执行，避免阻塞事件循环
                                local_result = await asyncio.to_thread(
                                    call_local_tool,
                                    name,
                                    arguments
                                )
                                local_status = (
                                    str(
                                        local_result.get(
                                            "status",
                                            "success",
                                        )
                                    ).lower()
                                    if isinstance(local_result, dict)
                                    else "success"
                                )
                                if local_status not in {
                                    "success",
                                    "completed",
                                    "ok",
                                }:
                                    tool_failed = True
                                elif name == "run_preprocessing_workflow":
                                    prepared_dir = (
                                        (
                                            local_result.get("outputs")
                                            or {}
                                        ).get("data_dir")
                                        if isinstance(local_result, dict)
                                        else None
                                    ) or arguments.get("output_dir")
                                    if prepared_dir:
                                        _register_state_prepared_area(
                                            prepared_dir
                                        )

                                tool_output = json.dumps(
                                    local_result,
                                    ensure_ascii=False,
                                    default=str
                                )

                            else:
                                result = await session.call_tool(
                                    name,
                                    arguments=arguments
                                )


                                tool_output = get_tool_text(result)

                                # 兼容只有 structuredContent 的 MCP 返回结果
                                if not tool_output and getattr(
                                    result, "structuredContent", None
                                ):
                                    tool_output = json.dumps(
                                        result.structuredContent,
                                        ensure_ascii=False,
                                        default=str
                                    )

                                if result.is_error:
                                    tool_output = "工具执行失败：" + tool_output
                                    tool_failed = True

                                if not tool_output:
                                    tool_output = "工具已返回，但没有可读取的文本结果。"

                                tool_output, audit_issues = (
                                    audit_processing_result(
                                        name,
                                        tool_output,
                                        reported_error=bool(
                                            result.is_error
                                        ),
                                    )
                                )
                                if audit_issues:
                                    tool_failed = True
                                    if not UI_PROTOCOL:
                                        print("\n[结果审计] 工具返回被纠正：")
                                        for issue in audit_issues:
                                            print(f"- {issue}")

                        except Exception as e:
                            tool_failed = True
                            tool_output = f"工具调用异常：{str(e)}"
                            emit_exception(e, "execution", name)

                        if name == "search_knowledge":
                            merge_knowledge_citations(
                                knowledge_citation_catalog,
                                tool_output,
                            )

                        if not UI_PROTOCOL:
                            preview = " ".join(
                                str(tool_output or "").split()
                            )
                            if len(preview) > 500:
                                preview = preview[:499] + "…"
                            print(f"\n工具返回：{preview}")
                        tool_artifacts = extract_artifacts(tool_output)
                        if any(
                            not artifact.get("exists")
                            for artifact in tool_artifacts
                        ):
                            tool_failed = True
                        known_artifact_paths = {
                            str(item.get("path") or "").casefold()
                            for item in task_artifacts
                        }
                        for artifact in tool_artifacts:
                            artifact_path = str(
                                artifact.get("path") or ""
                            ).casefold()
                            if (
                                artifact_path
                                and artifact_path
                                not in known_artifact_paths
                            ):
                                task_artifacts.append(artifact)
                                known_artifact_paths.add(artifact_path)
                        duration_ms = round(
                            (time.perf_counter() - tool_started_at) * 1000
                        )
                        if tool_failed:
                            failed_tools += 1
                        else:
                            successful_tools += 1
                        emit_event(
                            "tool_end",
                            status="failed" if tool_failed else "success",
                            stage="execution",
                            name=name,
                            duration_ms=duration_ms,
                            message=(
                                f"{tool_label(name)}失败"
                                if tool_failed
                                else f"{tool_label(name)}完成"
                            ),
                            data=tool_event_data(
                                name,
                                arguments,
                                tool_output,
                            ),
                            artifacts=tool_artifacts,
                            error=(
                                {
                                    "type": "ToolExecutionError",
                                    "message": tool_output[:500],
                                }
                                if tool_failed
                                else None
                            ),
                        )
                        for artifact in tool_artifacts:
                            emit_event(
                                "artifact",
                                status=(
                                    "success"
                                    if artifact.get("exists")
                                    else "failed"
                                ),
                                stage="result",
                                name=artifact.get("kind") or "artifact",
                                message=Path(
                                    artifact.get("path", "")
                                ).name,
                                artifacts=[artifact],
                            )

                        messages.append({
                            "role": "tool",
                            "tool_call_id": call.id,
                            "content": tool_output
                        })

                if not task_finished:

                    emit_event(
                        "task_end",
                        status="failed",
                        stage="completed",
                        name="assistant",
                        duration_ms=round(
                            (time.perf_counter() - task_started_at)
                            * 1000
                        ),
                        message="达到最大工具调用轮数，任务未完成",
                        artifacts=task_artifacts,
                    )
                    if EVENT_LOGGER is not None:
                        EVENT_LOGGER.end_task()
                    print(
                        "\n本次任务达到最大工具调用轮数，"
                        "尚未收到 DeepSeek 最终回答。"
                    )

            emit_event(
                "session_end",
                status="success",
                stage="exit",
                name="assistant",
                message="智能体已退出",
            )
            print("智能体已退出。")


async def main():
    global EVENT_LOGGER
    try:
        await _run_main()
    except Exception as error:
        if EVENT_LOGGER is None:
            try:
                log_root = _project_root()
            except Exception:
                print(f"智能体启动失败：{error}")
            else:
                EVENT_LOGGER = EventLogger(log_root)
        if EVENT_LOGGER is None:
            raise
        emit_exception(error, "session", "assistant")
        if EVENT_LOGGER.task_id:
            emit_event(
                "task_end",
                status="failed",
                stage="completed",
                name="assistant",
                message="智能体异常退出",
                artifacts=[],
            )
        raise


if __name__ == "__main__":
    asyncio.run(main())
