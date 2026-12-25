
import importlib.util
import json
import os
import re
import sys
from pathlib import Path
from urllib.error import HTTPError, URLError
from urllib.parse import urlparse
from urllib.request import Request, urlopen


def _project_root():
    from landslide_ai_agent import project as project_meta

    return project_meta.active_project_root()


def _state_db_module():
    try:
        from landslide_ai_agent import state_db

        return state_db
    except Exception:
        return None


def _current_area_record():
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
    except Exception:
        return None


_LOOPBACK_HOSTS = {"127.0.0.1", "localhost", "::1"}


def _geopaper_knowledge_base_url() -> str:
    value = (
        os.getenv("GEOPAPER_KNOWLEDGE_URL")
        or "http://127.0.0.1:5000"
    ).strip().rstrip("/")
    parsed = urlparse(value)
    if (
        parsed.scheme not in {"http", "https"}
        or not parsed.hostname
        or parsed.hostname.casefold() not in _LOOPBACK_HOSTS
    ):
        raise ValueError(
            "GEOPAPER_KNOWLEDGE_URL 必须指向本机地址，"
            f"收到：{value}"
        )
    return value


def _knowledge_string_list(value, limit: int = 8) -> list[str]:
    if value is None:
        return []
    if isinstance(value, str):
        values = value.replace("，", ",").replace("；", ",").split(",")
    elif isinstance(value, (list, tuple, set)):
        values = value
    else:
        return []
    output = []
    for item in values:
        text = " ".join(str(item or "").split()).strip()
        if text and text not in output:
            output.append(text[:40])
        if len(output) >= limit:
            break
    return output


def search_geopaper_knowledge(arguments=None) -> dict:
    """调用 geopaper 的只读知识服务；不在助手进程中读取 Wiki 文件。"""

    arguments = arguments or {}
    query = " ".join(
        str(arguments.get("query") or "").split()
    ).strip()
    if not query:
        return {
            "status": "failed",
            "query": "",
            "results": [],
            "message": "知识查询问题不能为空。",
        }
    try:
        limit = int(arguments.get("limit", 3))
    except (TypeError, ValueError):
        limit = 3
    limit = max(1, min(5, limit))
    payload = {
        "query": query[:500],
        "hazards": _knowledge_string_list(
            arguments.get("hazards")
        ),
        "regions": _knowledge_string_list(
            arguments.get("regions")
        ),
        "limit": limit,
    }
    try:
        base_url = _geopaper_knowledge_base_url()
    except ValueError as exc:
        return {
            "status": "failed",
            "query": query,
            "results": [],
            "message": str(exc),
        }
    try:
        timeout = max(
            1.0,
            min(
                30.0,
                float(os.getenv("GEOPAPER_KNOWLEDGE_TIMEOUT", "10")),
            ),
        )
    except ValueError:
        timeout = 10.0
    request = Request(
        f"{base_url}/api/knowledge/search",
        data=json.dumps(payload, ensure_ascii=False).encode("utf-8"),
        headers={
            "Content-Type": "application/json",
            "Accept": "application/json",
        },
        method="POST",
    )
    try:
        with urlopen(request, timeout=timeout) as response:
            body = response.read().decode("utf-8", errors="replace")
    except HTTPError as exc:
        message = ""
        try:
            error_payload = json.loads(
                exc.read().decode("utf-8", errors="replace")
            )
            if isinstance(error_payload, dict):
                message = str(error_payload.get("message") or "")
        except (OSError, json.JSONDecodeError):
            message = ""
        return {
            "status": "failed",
            "query": query,
            "results": [],
            "message": (
                f"geopaper 知识服务返回 HTTP {exc.code}"
                + (f"：{message}" if message else "")
            ),
        }
    except (URLError, TimeoutError, OSError):
        return {
            "status": "failed",
            "query": query,
            "results": [],
            "message": (
                "无法连接 geopaper 知识服务。请先启动 geopaper Web 服务"
                    f"（{base_url}）；本次未取得知识库内容。"
            ),
        }
    try:
        result = json.loads(body)
    except json.JSONDecodeError:
        return {
            "status": "failed",
            "query": query,
            "results": [],
            "message": "geopaper 知识服务返回了无法解析的 JSON。",
        }
    if not isinstance(result, dict):
        return {
            "status": "failed",
            "query": query,
            "results": [],
            "message": "geopaper 知识服务返回格式错误。",
        }
    if str(result.get("status") or "").casefold() != "success":
        result.setdefault("results", [])
        result.setdefault("query", query)
        result["status"] = "failed"
        return result
    if not isinstance(result.get("results"), list):
        result["results"] = []
    result.setdefault("query", query)
    result["service"] = base_url
    return result


_PRIVATE_WEB_QUERY_PATH = re.compile(
    r"(?i)(?:\b[a-z]:[\\/][^\s\"'<>|]+"
    r"|\\\\[^\s\"'<>|]+|file://)"
)
_WEB_URL = re.compile(r"^https?://", re.IGNORECASE)


def _safe_web_error(value: str, api_key: str) -> str:
    text = " ".join(str(value or "").split())
    if api_key:
        text = text.replace(api_key, "***")
    return text[:400]


def search_web(arguments=None) -> dict:
    """Search public web pages through Tavily after local sources miss."""

    arguments = arguments or {}
    query = " ".join(
        str(arguments.get("query") or "").split()
    ).strip()
    if not query:
        return {
            "status": "failed",
            "query": "",
            "provider": "Tavily",
            "results": [],
            "message": "联网检索问题不能为空。",
        }
    if _PRIVATE_WEB_QUERY_PATH.search(query):
        return {
            "status": "failed",
            "query": query,
            "provider": "Tavily",
            "results": [],
            "message": (
                "联网检索问题包含本地文件路径，为避免把项目信息发送到"
                "外部服务，本次未执行检索。请改写为不包含本地路径的问题。"
            ),
        }
    api_key = str(os.getenv("TAVILY_API_KEY") or "").strip()
    if not api_key:
        return {
            "status": "failed",
            "query": query,
            "provider": "Tavily",
            "results": [],
            "message": (
                "尚未配置 TAVILY_API_KEY，无法执行联网检索。"
                "请在程序目录的本地 .env 文件中配置后重启智能体。"
            ),
        }
    try:
        max_results = int(arguments.get("max_results", 4))
    except (TypeError, ValueError):
        max_results = 4
    max_results = max(1, min(5, max_results))
    try:
        timeout = max(
            3.0,
            min(
                30.0,
                float(os.getenv("TAVILY_TIMEOUT", "15")),
            ),
        )
    except ValueError:
        timeout = 15.0
    payload = {
        "query": query[:500],
        "max_results": max_results,
        "search_depth": "basic",
        "include_answer": False,
        "include_raw_content": False,
    }
    request = Request(
        "https://api.tavily.com/search",
        data=json.dumps(payload, ensure_ascii=False).encode("utf-8"),
        headers={
            "Authorization": f"Bearer {api_key}",
            "Content-Type": "application/json",
            "Accept": "application/json",
        },
        method="POST",
    )
    try:
        with urlopen(request, timeout=timeout) as response:
            body = response.read().decode("utf-8", errors="replace")
    except HTTPError as exc:
        detail = ""
        try:
            error_payload = json.loads(
                exc.read().decode("utf-8", errors="replace")
            )
            if isinstance(error_payload, dict):
                detail = str(
                    error_payload.get("detail")
                    or error_payload.get("message")
                    or ""
                )
        except (OSError, json.JSONDecodeError):
            detail = ""
        detail = _safe_web_error(detail, api_key)
        return {
            "status": "failed",
            "query": query,
            "provider": "Tavily",
            "results": [],
            "message": (
                f"Tavily 联网检索返回 HTTP {exc.code}"
                + (f"：{detail}" if detail else "")
            ),
        }
    except (URLError, TimeoutError, OSError):
        return {
            "status": "failed",
            "query": query,
            "provider": "Tavily",
            "results": [],
            "message": "无法连接 Tavily 联网检索服务，本次没有外部检索结果。",
        }
    try:
        payload = json.loads(body)
    except json.JSONDecodeError:
        return {
            "status": "failed",
            "query": query,
            "provider": "Tavily",
            "results": [],
            "message": "Tavily 返回了无法解析的 JSON。",
        }
    if not isinstance(payload, dict):
        return {
            "status": "failed",
            "query": query,
            "provider": "Tavily",
            "results": [],
            "message": "Tavily 返回格式错误。",
        }
    results = []
    for item in payload.get("results") or []:
        if not isinstance(item, dict):
            continue
        url = str(item.get("url") or "").strip()
        if not _WEB_URL.match(url):
            continue
        title = " ".join(str(item.get("title") or url).split()).strip()
        content = " ".join(
            str(item.get("content") or "").split()
        ).strip()
        result = {
            "title": title[:240],
            "url": url[:1000],
            "content": content[:1600],
        }
        published_date = str(
            item.get("published_date") or ""
        ).strip()
        if published_date:
            result["published_date"] = published_date[:80]
        results.append(result)
        if len(results) >= max_results:
            break
    if not results:
        return {
            "status": "empty",
            "query": query[:500],
            "provider": "Tavily",
            "results": [],
            "message": "联网检索没有返回可用网页结果。",
        }
    return {
        "status": "success",
        "query": query[:500],
        "provider": "Tavily",
        "results": results,
    }


def get_model_environment():
    """检查本地模型分析环境，不执行任何数据处理。"""

    required_packages = [
        "numpy",
        "pandas",
        "sklearn",
        "rasterio",
        "scipy",
        "matplotlib",
        "tqdm",
        "joblib",
    ]

    package_status = {}

    for package in required_packages:
        package_status[package] = (
            importlib.util.find_spec(package) is not None
        )

    return {
        "status": "success",
        "python_executable": sys.executable,
        "python_version": sys.version.split()[0],
        "packages": package_status,
        "all_packages_available": all(package_status.values()),
        "message": "本地模型工具模块运行正常，尚未执行任何模型分析。",
    }


# 本地模型工具定义，格式与 DeepSeek function calling 兼容
LOCAL_MODEL_TOOLS = [
    {
        "type": "function",
        "function": {
            "name": "get_model_environment",
            "description": (
                "检查本地滑坡易发性模型分析环境及依赖库。"
                "只进行环境检查，不读取栅格、不训练模型、不修改文件。"
            ),
            "parameters": {
                "type": "object",
                "properties": {},
                "required": [],
            },
        },
    },
    {
        "type": "function",
        "function": {
            "name": "list_available_models",
            "description": (
                "列出滑坡分析工作流支持或预留的模型、任务类型、"
                "输入输出形态、依赖库和当前可用状态。"
            ),
            "parameters": {
                "type": "object",
                "properties": {
                    "task_type": {
                        "type": "string",
                        "description": (
                            "可选任务类型：tabular_classification "
                            "或 raster_instance_segmentation。"
                        ),
                    }
                },
                "required": [],
            },
        },
    },
    {
        "type": "function",
        "function": {
            "name": "list_mappable_layers",
            "description": (
                "扫描目录中的 Shapefile、GeoPackage、GeoJSON 和 GeoTIFF，"
                "返回可用图层、格式和基础空间信息。"
                "省略 root 时扫描当前项目的标准化数据目录；"
                "项目尚无标准化数据时扫描项目 input 目录。"
            ),
            "parameters": {
                "type": "object",
                "properties": {
                    "root": {
                        "type": "string",
                        "description": (
                            "要扫描的目录或文件路径；省略时使用"
                            "当前项目数据目录（尚无标准数据时使用项目 input）。"
                        ),
                    },
                    "recursive": {
                        "type": "boolean",
                        "default": True,
                    },
                },
                "required": [],
            },
        },
    },
    {
        "type": "function",
        "function": {
            "name": "get_latest_result_figures",
            "description": (
                "只读返回当前研究区最近一次已完成易发性成果的专题图和"
                "评价统计图路径，用于在回复成果区直接展示图片链接与缩略图。"
                "用户要求查看易发性结果图、专题图、评价图表或最新成果图件时"
                "调用本工具，不要为此重新运行分析流程。"
                "只返回已存在且位于当前项目成果目录内的图片；"
                "没有完成成果时会明确说明。"
            ),
            "parameters": {
                "type": "object",
                "properties": {},
                "required": [],
            },
        },
    },
    {
        "type": "function",
        "function": {
            "name": "run_preprocessing_workflow",
            "description": (
                "扫描一个研究区数据文件夹：优先采用项目 input/因子映射.xlsx"
                "或指定 Excel 映射表，无映射时按标准文件名识别；也可使用用户"
                "在数据准备界面确认的映射，将数据统一到目标网格并生成"
                "易发性工作流可直接读取的标准数据目录。核心因子为"
                "滑坡标签、高程和坡度，三者必须同时存在；标签接受"
                " landslide_locations.tif、landslide_label.tif 和"
                " landslide_locations.shp。其他标准因子可缺失。"
                "命名大小写可容错；错拼只提示疑似项，不得静默猜测；"
                "同一标准因子出现多个文件时必须由用户确认保留项。"
                "Excel 可把未知栅格标为 custom 自定义因子或 ignore 忽略；"
                "也可通过 custom_factors 命名为自定义因子，"
                "type 默认 continuous，也可为 categorical；自定义因子"
                "会进入样本、训练、预测和特征重要性。Excel 只说明源文件"
                "对应哪个标准因子，不会把表格数值当作因子。"
            ),
            "parameters": {
                "type": "object",
                "properties": {
                    "source_dir": {
                        "type": "string",
                        "description": (
                            "用户选择的研究区原始数据文件夹。只扫描该层的"
                            "标准命名栅格和滑坡标签 Shapefile，不递归子目录。"
                        ),
                    },
                    "mapping_path": {
                        "type": "string",
                        "description": (
                            "可选 Excel 因子映射表路径（.xls/.xlsx）。"
                            "省略时优先使用项目 input/因子映射.xlsx，"
                            "否则使用数据文件夹内唯一有效映射表或标准文件名识别。"
                        ),
                    },
                    "role_map": {
                        "type": "object",
                        "description": (
                            "用户在界面确认后的标准角色到数据文件路径映射。"
                            "必须包含 landslide_label、elevation、slope；"
                            "可选角色包括 aspect、rainfall、ndvi、land_use、"
                            "lithology、dist_to_fault、dist_to_river、"
                            "curvature、plan_curvature、profile_curvature、"
                            "surface_roughness、topographic_relief、twi。"
                        ),
                        "additionalProperties": {
                            "type": "string",
                        },
                    },
                    "custom_factors": {
                        "type": "array",
                        "description": (
                            "用户为多余或未定义栅格命名的自定义因子。"
                            "role 由系统安全生成，用户名称只作为显示名称。"
                        ),
                        "items": {
                            "type": "object",
                            "properties": {
                                "path": {"type": "string"},
                                "label": {"type": "string"},
                                "type": {
                                    "type": "string",
                                    "enum": [
                                        "continuous",
                                        "categorical",
                                    ],
                                    "default": "continuous",
                                },
                            },
                            "required": ["path", "label"],
                        },
                    },
                    "grid_reference": {
                        "type": "string",
                        "description": (
                            "可选的网格参考角色。省略时优先使用高程，"
                            "其次坡度，再选择其他已确认栅格。"
                        ),
                    },
                    "landslide_point_path": {
                        "type": "string",
                        "description": (
                            "可选滑坡灾害点 Shapefile（.shp）路径。预处理"
                            "成功后会连同同名附属文件复制到当前项目 input/"
                            "landslide_point.shp，供用户之后明确要求查看灾害点"
                            "统计时使用；本工具不会自动统计灾害点。"
                        ),
                    },
                    "output_dir": {
                        "type": "string",
                        "description": (
                            "标准数据输出目录，固定为当前项目根下的 "
                            "data/standard/formal。"
                            "目录已存在时工具会停止，不执行覆盖。"
                        ),
                    },
                },
                "required": [
                    "output_dir",
                ],
            },
        },
    },
    {
        "type": "function",
        "function": {
            "name": "run_susceptibility_workflow",
            "description": (
                "启动完整滑坡易发性工作流：检查并构建样本、5 折空间验证、"
                "发生概率校准、全量训练、整区概率预测、五级面积分类、"
                "评价图表，并可在同一次授权中调用 QGIS 制图。"
                "逻辑回归会自动对 lithology 和 land_use 进行 one-hot 编码，"
                "角度坡向使用 sin、cos 和 flat 编码，连续坡向直接使用数值。"
                "自动排除缺失或网格不一致的因子；预测阶段已训练因子若缺失，"
                "使用训练样本中位数兜底，并将质量警告写入元数据。"
                "五级分类默认使用原有分位数比例："
                "极低 15%、低 40%、中 25%、高 15%、极高 5%。"
                "制图完成时只加载一个经过五级配色的"
                "“滑坡易发性_模型”图层，不额外加载原始概率或分类栅格。"
                "省略 output_root 时每次写入新的带时间戳成果目录，"
                "不覆盖旧成果；显式指定相同 output_root 时才按 "
                "result_policy 处理（replace 先备份再替换，reuse 直接"
                "使用已有成果）。"
            ),
            "parameters": {
                "type": "object",
                "properties": {
                    "model_name": {
                        "type": "string",
                        "description": (
                            "注册模型名称，例如 random_forest、"
                            "logistic_regression、xgboost。"
                        ),
                        "default": "random_forest",
                    },
                    "model_parameters": {
                        "type": "object",
                        "description": (
                            "模型参数。随机森林默认 n_estimators=500、"
                            "min_samples_leaf=2。"
                        ),
                    },
                    "classification_method": {
                        "type": "string",
                        "enum": ["quantile", "fixed"],
                        "default": "quantile",
                        "description": (
                            "五级分类方法。quantile 使用原有面积比例；"
                            "fixed 使用 classification_boundaries 手动阈值。"
                        ),
                    },
                    "classification_boundaries": {
                        "type": "array",
                        "items": {
                            "type": "number",
                            "minimum": 0,
                            "maximum": 1,
                        },
                        "minItems": 4,
                        "maxItems": 4,
                        "description": (
                            "fixed 模式使用的 4 个严格递增概率阈值。"
                        ),
                    },
                    "seed": {
                        "type": "integer",
                        "description": "随机种子，默认 42。",
                        "default": 42,
                    },
                    "data_dir": {
                        "type": "string",
                        "description": (
                            "可选标准化数据目录，必须等于当前项目的 "
                            "data/standard/formal；省略时使用该项目数据目录。"
                        ),
                    },
                    "output_root": {
                        "type": "string",
                        "description": (
                            "可选成果目录，必须位于当前项目的 output 目录内。"
                            "省略时自动新建带时间戳的成果目录，不会覆盖旧成果；"
                            "显式传入时写入指定目录。"
                        ),
                    },
                    "result_policy": {
                        "type": "string",
                        "enum": ["replace", "reuse"],
                        "default": "replace",
                        "description": (
                            "显式指定已存在的 output_root 时的处理方式："
                            "replace 将已有成果移动到备份目录后重新计算；"
                            "reuse 直接使用现有成果。省略 output_root 且"
                            " result_policy=reuse 时，会复用同一研究区、"
                            "模型和分类方法的最新完成成果。"
                        ),
                    },
                },
                "required": [],
            },
        },
    },
    {
        "type": "function",
        "function": {
            "name": "render_qgis_raster",
            "description": (
                "修改指定或当前 QGIS 栅格图层的渲染，默认使用分位数"
                "生成绿→红五级离散分级。也可选择等间距，或直接按 1–5 "
                "分类值渲染。可自动修改渲染。"
            ),
            "parameters": {
                "type": "object",
                "properties": {
                    "layer_id": {
                        "type": "string",
                        "description": (
                            "目标栅格图层 ID；省略时使用当前活动图层。"
                        ),
                    },
                    "class_count": {
                        "type": "integer",
                        "description": "分级数量，默认 5。",
                        "default": 5,
                        "minimum": 2,
                        "maximum": 20,
                    },
                    "classification": {
                        "type": "string",
                        "enum": [
                            "quantile",
                            "equal_interval",
                            "class",
                        ],
                        "description": (
                            "quantile 在五级时使用原面积比例的累计分位"
                            "断点 15%、55%、80%、95%；"
                            "equal_interval 为等间距，"
                            "class 用于值域为 1–5 的易发性分类栅格。"
                        ),
                        "default": "quantile",
                    },
                },
                "required": [],
            },
        },
    },
    {
        "type": "function",
        "function": {
            "name": "search_web",
            "description": (
                "使用 Tavily 检索公开网页。仅在当前项目/成果文件不能回答、"
                "且 geopaper 本地知识库也没有足够内容时调用。不要把本地"
                "文件路径、项目数据、密钥或未公开资料写入 query。"
                "联网检索仍无可靠结果时，应如实说明无法可靠回答。"
            ),
            "parameters": {
                "type": "object",
                "properties": {
                    "query": {
                        "type": "string",
                        "description": "不含本地文件路径的公开检索问题。",
                    },
                    "max_results": {
                        "type": "integer",
                        "default": 4,
                        "minimum": 1,
                        "maximum": 5,
                        "description": "最多返回的网页结果数。",
                    },
                },
                "required": ["query"],
            },
        },
    },
    {
        "type": "function",
        "function": {
            "name": "search_knowledge",
            "description": (
                "只读查询 geopaper 地质灾害知识库中的 Wiki 页面。"
                "适用于术语、方法原理、规范要求、适用条件、局限和"
                "论文结论；不用于读取当前 QGIS 工程、最新成果或项目指标。"
                "返回最多 3 个页面的摘要、适用范围、局限、相关摘录及"
                "固定原文分块引用。无结果时 results 为空，应说明当前知识库"
                "未收录该内容；若问题仍需要公开资料，再调用 search_web。"
                "不得用模型自身知识冒充系统成果、知识库结论或联网结果；"
                "全部来源均无可靠答案时如实说明。"
            ),
            "parameters": {
                "type": "object",
                "properties": {
                    "query": {
                        "type": "string",
                        "description": "要查询的地质灾害知识问题。",
                    },
                    "hazards": {
                        "type": "array",
                        "items": {"type": "string"},
                        "description": (
                            "可选灾害类型过滤，例如滑坡、崩塌、泥石流。"
                        ),
                    },
                    "regions": {
                        "type": "array",
                        "items": {"type": "string"},
                        "description": (
                            "可选研究区过滤。不要用静态知识库替代"
                            "当前项目状态。"
                        ),
                    },
                    "limit": {
                        "type": "integer",
                        "default": 3,
                        "minimum": 1,
                        "maximum": 5,
                        "description": "最多返回的页面数，默认 3。",
                    },
                },
                "required": ["query"],
            },
        },
    },
    {
        "type": "function",
        "function": {
            "name": "analyze_landslide_point_statistics",
            "description": (
                "仅在用户完成易发性制图后、又明确要求“查看灾害点统计"
                "情况”或同类操作时调用。读取当前项目 input/"
                "landslide_point.shp（或用户明确给出的 Shapefile 路径），"
                "按当前项目最新完成成果的五级分类栅格统计各等级灾害点"
                "数量和占比，并输出统计 CSV、JSON、柱状图和叠加专题图。"
                "没有灾害点时不得生成零统计，必须提示尚未输入灾害点。"
                "完成制图本身不得自动调用本工具。"
            ),
            "parameters": {
                "type": "object",
                "properties": {
                    "point_path": {
                        "type": "string",
                        "description": (
                            "可选：用户在本次请求中明确提供的点 Shapefile"
                            "路径。省略时使用当前项目 input/"
                            "landslide_point.shp。外部路径只读取并复制到"
                            "当前项目 input 作为灾害点输入，不会修改源文件。"
                        ),
                    },
                },
                "required": [],
            },
        },
    },
    {
        "type": "function",
        "function": {
            "name": "plot_raster_distribution",
            "description": (
                "读取当前研究区标准化栅格的有效像元并生成频率分布直方图、"
                "经验累积分布图和统计摘要 JSON（含均值、中位数及 P5/P15/"
                "P25/P50/P75/P85/P95/P99 分位数），自动忽略 NoData。"
                "用于高程、坡度等连续栅格的标准分布图；不要再调用 "
                "execute_qgis_python 临时编写 matplotlib/os 代码。"
                "省略 raster_path 时默认读取当前研究区的 elevation.tif；"
                "省略 output_root 时写入当前项目 output/distributions/"
                "<时间戳>，不修改输入栅格。"
            ),
            "parameters": {
                "type": "object",
                "properties": {
                    "raster_path": {
                        "type": "string",
                        "description": (
                            "可选栅格文件路径，默认 elevation.tif。"
                            "相对路径相对于当前研究区标准化数据目录解析，"
                            "路径必须位于当前研究项目内。"
                        ),
                        "default": "elevation.tif",
                    },
                    "bins": {
                        "type": "integer",
                        "description": "直方图分组数，默认 60。",
                        "default": 60,
                        "minimum": 10,
                        "maximum": 200,
                    },
                    "output_root": {
                        "type": "string",
                        "description": (
                            "可选成果目录，必须位于当前项目 output 目录内。"
                            "省略时自动新建带时间戳的 distributions 子目录。"
                        ),
                    },
                },
                "required": [],
            },
        },
    },
    {
        "type": "function",
        "function": {
            "name": "execute_qgis_python",
            "description": (
                "当现有 QGIS MCP 工具和业务工具无法完成目标时，"
                "由 DeepSeek 生成并执行最小化 PyQGIS 代码，"
                "代码运行在当前 QGIS 自带的 Python 环境中。"
                "支持 qgis、processing、numpy 等 QGIS 相关模块；"
                "禁止系统命令、网络访问、动态执行和文件删除。"
                "常规数据读取、检查、加载与制图操作会自动执行；"
                "仅当代码会批量删除或清空用户数据、文件时才要求"
                "人工确认，同时自动创建 QGIS 检查点。"
            ),
            "parameters": {
                "type": "object",
                "properties": {
                    "code": {
                        "type": "string",
                        "description": (
                            "完整、可独立运行的 PyQGIS 代码。"
                            "应优先使用 QgsProject、iface 和 processing。"
                        ),
                    },
                    "purpose": {
                        "type": "string",
                        "description": (
                            "说明为什么现有工具不足，以及代码要完成的"
                            " QGIS 操作。该说明会显示在任务步骤中。"
                        ),
                    },
                    "timeout": {
                        "type": "integer",
                        "description": "执行超时秒数，默认 30。",
                        "default": 30,
                        "minimum": 1,
                        "maximum": 120,
                    },
                },
                "required": ["code", "purpose"],
            },
        },
    },
    {
        "type": "function",
        "function": {
            "name": "generate_risk_brief",
            "description": (
                "根据易发性评价成果生成 DOCX 风险简报：包含标题、分析"
                "时间范围、按乡镇/评价单元统计的风险等级数量和发布单位。"
                "有乡镇/评价单元边界时生成单元统计图；无单元图时使用当前"
                "布局预览导出的专题图，缺少布局配图时仅输出统计文字。"
                "默认使用当前研究区最新完成成果和"
                "该研究区配置的乡镇/行政边界矢量；未配置边界时按全区统计，"
                "不生成单元统计图。可自动生成。"
            ),
            "parameters": {
                "type": "object",
                "properties": {
                    "output_root": {
                        "type": "string",
                        "description": (
                            "可选成果目录。省略时使用当前研究区最新"
                            "完成成果目录。"
                        ),
                    },
                    "admin_boundary": {
                        "type": "string",
                        "description": (
                            "可选乡镇/行政边界矢量路径。省略时使用当前"
                            "研究区在 SQLite 中配置的边界矢量。"
                        ),
                    },
                },
                "required": [],
            },
        },
    },
]


def call_local_tool(name, arguments=None):
    """统一调用本地模型工具。"""

    arguments = arguments or {}

    if name == "get_model_environment":
        return get_model_environment()

    if name == "search_knowledge":
        return search_geopaper_knowledge(arguments)

    if name == "search_web":
        return search_web(arguments)

    if name == "list_available_models":
        from landslide_ai_agent.models import list_models

        return {
            "status": "success",
            "models": list_models(
                arguments.get("task_type") or None
            ),
        }

    if name == "list_mappable_layers":
        from landslide_ai_agent.map_catalog import (
            list_mappable_layers,
        )

        root_value = arguments.get("root")
        if not root_value:
            current_area = _current_area_record()
            if current_area and current_area.get("data_dir"):
                root_value = str(current_area["data_dir"])
            else:
                root_value = str(_project_root() / "input")
        elif not Path(root_value).expanduser().is_absolute():
            root_value = str(
                _project_root() / Path(root_value).expanduser()
            )
        result = list_mappable_layers(
            str(root_value),
            recursive=bool(arguments.get("recursive", True)),
        )
        return result

    if name == "get_latest_result_figures":
        from landslide_ai_agent.result_gallery import (
            get_latest_result_figures,
        )

        return get_latest_result_figures(_project_root())

    if name == "run_preprocessing_workflow":
        from landslide_ai_agent.preprocessing import (
            run_preprocessing_workflow,
        )
        from landslide_ai_agent import project as project_meta

        root = _project_root()
        paths = project_meta.resolve_project_paths(root)
        output_dir = str(arguments.get("output_dir") or "").strip()
        if output_dir:
            requested = Path(output_dir).expanduser()
            if not requested.is_absolute():
                requested = root / requested
            if requested.resolve() != paths.data_dir.resolve():
                raise ValueError(
                    "研究项目的标准化数据只能写入 "
                    f"{paths.data_dir}，收到：{requested.resolve()}"
                )
        output_dir = str(paths.data_dir)
        source_value = str(
            arguments.get("source_dir") or ""
        ).strip()
        source_dir = None
        if source_value:
            requested_source = Path(source_value).expanduser()
            if not requested_source.is_absolute():
                requested_source = root / requested_source
            source_dir = requested_source.resolve()
            if not project_meta.is_path_within(source_dir, root):
                authorized = project_meta.authorized_source_dataset(root)
                if (
                    authorized is None
                    or os.path.normcase(str(authorized.resolve()))
                    != os.path.normcase(str(source_dir))
                ):
                    return {
                        "status": "failed",
                        "message": (
                            "当前研究项目不能直接绑定外部数据文件夹。"
                            "请先在对话中输入“把该文件夹作为新研究区数据"
                            "输入”，系统会要求命名并新建、切换项目后再准备"
                            "工程数据集。"
                        ),
                    }
        role_map = arguments.get("role_map")
        if not isinstance(role_map, dict) or not role_map:
            role_map = None
        custom_factors = arguments.get("custom_factors")
        if not isinstance(custom_factors, list):
            custom_factors = None
        mapping_value = str(arguments.get("mapping_path") or "").strip()
        mapping_path = None
        if mapping_value:
            requested_mapping = Path(mapping_value).expanduser()
            if not requested_mapping.is_absolute():
                requested_mapping = root / requested_mapping
            mapping_path = requested_mapping.resolve()
        else:
            project_mapping = paths.input_dir / "因子映射.xlsx"
            if project_mapping.is_file():
                mapping_path = project_mapping.resolve()
        return run_preprocessing_workflow(
            role_map=role_map,
            grid_reference=(
                str(arguments.get("grid_reference") or "").strip()
                or None
            ),
            output_dir=output_dir,
            source_dir=source_dir,
            mapping_path=mapping_path,
            custom_factors=custom_factors,
            landslide_point_path=(
                str(arguments.get("landslide_point_path") or "").strip()
                or None
            ),
        )

    if name == "generate_risk_brief":
        from landslide_ai_agent.risk_brief import generate_brief_report

        root = _project_root()
        from landslide_ai_agent import project as project_meta

        paths = project_meta.resolve_project_paths(root)
        output_root = arguments.get("output_root")
        if output_root:
            path = Path(output_root).expanduser()
            if not path.is_absolute():
                path = root / path
            resolved_output = path.resolve()
            if not project_meta.is_path_within(
                resolved_output,
                paths.output_dir,
            ):
                return {
                    "status": "failed",
                    "message": (
                        "研究项目只能在当前项目 output 目录内生成风险简报："
                        f"{paths.output_dir}"
                    ),
                }
            output_root = str(resolved_output)
        else:
            current_area = _current_area_record()
            output_root = (
                current_area.get("output_root")
                if current_area
                else None
            )
            if not output_root:
                return {
                    "status": "failed",
                    "message": (
                        "当前研究区尚无可用的已完成成果目录，"
                        "无法生成风险简报。"
                    ),
                }
        return generate_brief_report(
            output_root,
            admin_boundary=arguments.get("admin_boundary"),
            project_root=root,
        )

    if name == "run_susceptibility_workflow":
        raise RuntimeError(
            "run_susceptibility_workflow 需要 Agent 的 QGIS MCP 会话，"
            "必须通过 agent.py 调度"
        )

    if name == "plot_raster_distribution":
        from landslide_ai_agent import project as project_meta
        from landslide_ai_agent.config import new_run_output_root
        from landslide_ai_agent.raster_distribution import (
            plot_raster_distribution,
        )

        root = _project_root()
        paths = project_meta.resolve_project_paths(root)
        data_dir = paths.data_dir
        current_area = _current_area_record()
        if current_area and current_area.get("data_dir"):
            candidate = Path(str(current_area["data_dir"])).expanduser()
            if not candidate.is_absolute():
                candidate = root / candidate
            candidate = candidate.resolve()
            if project_meta.is_path_within(candidate, root):
                data_dir = candidate

        raster_text = str(
            arguments.get("raster_path") or "elevation.tif"
        ).strip()
        raster_path = Path(raster_text).expanduser()
        if not raster_path.is_absolute():
            raster_path = data_dir / raster_path
        raster_path = raster_path.resolve()
        if not project_meta.is_path_within(raster_path, root):
            raise ValueError(
                "只能读取当前研究项目内的栅格文件："
                f"{raster_path}"
            )

        requested_output = str(
            arguments.get("output_root") or ""
        ).strip()
        if requested_output:
            output_root = Path(requested_output).expanduser()
            if not output_root.is_absolute():
                output_root = root / output_root
            output_root = output_root.resolve()
            if not project_meta.is_path_within(
                output_root,
                paths.output_dir,
            ):
                raise ValueError(
                    "分布图只能写入当前研究项目的 output 目录："
                    f"{paths.output_dir}"
                )
        else:
            output_root = new_run_output_root(
                paths.output_dir / "distributions",
                as_child=True,
            )

        return plot_raster_distribution(
            raster_path,
            output_root,
            bins=int(arguments.get("bins", 60)),
        )

    if name == "analyze_landslide_point_statistics":
        from landslide_ai_agent import project as project_meta
        from landslide_ai_agent.config import new_run_output_root
        from landslide_ai_agent.landslide_points import (
            analyze_landslide_point_statistics,
            import_landslide_points,
        )

        root = _project_root()
        paths = project_meta.resolve_project_paths(root)
        point_value = str(arguments.get("point_path") or "").strip()
        imported_note = None
        if point_value:
            point_path = Path(point_value).expanduser()
            if not point_path.is_absolute():
                point_path = root / point_path
            point_path = point_path.resolve()
            if not point_path.is_file():
                return {
                    "status": "failed",
                    "reason": "missing_points",
                    "message": (
                        "找不到用户指定的灾害点 Shapefile："
                        f"{point_path}"
                    ),
                    "results": [],
                }
            if not project_meta.is_path_within(point_path, root):
                try:
                    point_path, imported_note = import_landslide_points(
                        root,
                        point_path,
                    )
                except Exception as error:
                    return {
                        "status": "failed",
                        "reason": "invalid_points",
                        "message": str(error),
                        "results": [],
                    }
        else:
            point_path = paths.input_dir / "landslide_point.shp"
        if not point_path.is_file():
            return {
                "status": "failed",
                "reason": "missing_points",
                "message": (
                    "尚未输入灾害点数据。请提供 landslide_point.shp，"
                    "或在“准备工程数据集”的“灾害点数据”中选择 Shapefile；"
                    "本次未生成统计或制图成果。"
                ),
                "results": [],
            }
        area = _current_area_record()
        run = (
            area.get("latest_run")
            if isinstance(area, dict)
            else None
        )
        if not isinstance(run, dict) or not run.get("output_root"):
            return {
                "status": "failed",
                "reason": "missing_classification",
                "message": (
                    "当前研究区还没有最新完成的易发性制图成果，"
                    "无法按易发性等级统计灾害点。"
                ),
                "results": [],
            }
        class_path = (
            Path(str(run["output_root"]))
            / "prediction"
            / "susceptibility_class.tif"
        )
        if not class_path.is_file():
            return {
                "status": "failed",
                "reason": "missing_classification",
                "message": (
                    "最新成果目录中缺少 susceptibility_class.tif，"
                    "无法进行灾害点等级统计。"
                ),
                "results": [],
            }
        output_root = new_run_output_root(
            paths.output_dir / "landslide_points",
            as_child=True,
        )
        try:
            return analyze_landslide_point_statistics(
                point_path,
                class_path,
                output_root,
                imported_note=imported_note,
            )
        except Exception as error:
            return {
                "status": "failed",
                "reason": "statistics_failed",
                "message": str(error),
                "results": [],
            }

    if name == "execute_qgis_python":
        raise RuntimeError(
            "execute_qgis_python 需要 Agent 的 QGIS MCP 会话，"
            "必须通过 agent.py 调度"
        )

    raise ValueError(f"未知的本地模型工具：{name}")
