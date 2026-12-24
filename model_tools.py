
import importlib.util
import json
import os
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


_OVERLAY_SCHEMA = {
    "type": "array",
    "description": (
        "制图叠加图层。每项可设置 source、name、style、opacity、"
        "z_order、show_in_legend 和 visible。style 可以是预设名，"
        "也可以是包含颜色和线宽等属性的对象。"
    ),
    "items": {
        "type": "object",
        "properties": {
            "source": {
                "type": "string",
                "description": "图层文件路径。",
            },
            "name": {
                "type": "string",
                "description": "图例和图层列表中的名称。",
            },
            "style": {
                "anyOf": [
                    {"type": "string"},
                    {"type": "object"},
                ],
                "description": (
                    "样式预设或自定义样式，例如 water、river_line、"
                    "boundary、road、landslide_point。"
                ),
            },
            "opacity": {
                "type": "number",
                "minimum": 0,
                "maximum": 1,
            },
            "z_order": {
                "type": "integer",
                "description": "数值越大，图层越靠上。",
            },
            "show_in_legend": {"type": "boolean"},
            "visible": {"type": "boolean"},
        },
        "required": ["source"],
    },
}

_GRATICULE_SCHEMA = {
    "type": "object",
    "description": (
        "版面经纬网配置。默认启用 EPSG:4326、经纬间隔 0.1 度，"
        "地图和栅格仍保持项目 CRS。"
    ),
    "properties": {
        "enabled": {
            "type": "boolean",
            "default": True,
        },
        "crs": {
            "type": "string",
            "default": "EPSG:4326",
        },
        "interval_x": {
            "type": "number",
            "default": 0.1,
            "exclusiveMinimum": 0,
        },
        "interval_y": {
            "type": "number",
            "default": 0.1,
            "exclusiveMinimum": 0,
        },
        "precision": {
            "type": "integer",
            "default": 2,
            "minimum": 0,
            "maximum": 8,
        },
        "line_color": {
            "type": "string",
            "default": "#6B7280",
        },
        "line_width": {
            "type": "number",
            "default": 0.2,
        },
        "opacity": {
            "type": "number",
            "default": 0.42,
            "minimum": 0,
            "maximum": 1,
        },
        "text_color": {
            "type": "string",
            "default": "#374151",
        },
        "font_size": {
            "type": "number",
            "default": 7,
        },
    },
    "required": [],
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
                "返回可用图层、格式、基础空间信息及可用样式预设。"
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
            "name": "run_preprocessing_workflow",
            "description": (
                "按标准文件名扫描一个研究区数据文件夹，或使用用户在"
                "数据准备界面确认的映射，将数据统一到目标网格并生成"
                "易发性工作流可直接读取的标准数据目录。核心因子为"
                "滑坡标签、高程和坡度，三者必须同时存在；标签接受"
                " landslide_locations.tif、landslide_label.tif 和"
                " landslide_locations.shp。其他标准因子可缺失。"
                "命名大小写可容错；错拼只提示疑似项，不得静默猜测；"
                "同一标准因子出现多个文件时必须由用户确认保留项。"
                "未知栅格可通过 custom_factors 命名为自定义因子，"
                "type 默认 continuous，也可为 categorical；自定义因子"
                "会进入样本、训练、预测和特征重要性。"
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
                    "export_map": {
                        "type": "boolean",
                        "description": "是否在同一次任务中生成 QGIS 专题图。",
                        "default": True,
                    },
                    "dpi": {
                        "type": "integer",
                        "description": "QGIS 地图导出分辨率，默认 300。",
                        "default": 300,
                        "minimum": 72,
                    },
                    "overlays": _OVERLAY_SCHEMA,
                    "graticule": _GRATICULE_SCHEMA,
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
            "name": "search_knowledge",
            "description": (
                "只读查询 geopaper 地质灾害知识库中的 Wiki 页面。"
                "适用于术语、方法原理、规范要求、适用条件、局限和"
                "论文结论；不用于读取当前 QGIS 工程、最新成果或项目指标。"
                "返回最多 3 个页面的摘要、适用范围、局限、相关摘录及"
                "固定原文分块引用。无结果时 results 为空，应说明当前知识库"
                "未收录该内容，之后可使用模型自身知识补充并明确标注"
                "不是知识库结论。"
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
            "name": "export_susceptibility_layout",
            "description": (
                "在 QGIS 中加载正式易发性栅格，设置五级分位配色，"
                "创建专题图布局，添加图例和比例尺，并导出 PDF 与 PNG。"
                "省略 output_root 时默认使用当前项目的最新完成成果。"
                "会创建 QGIS "
                "检查点，但不会保存 QGIS 工程；可自动执行。"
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
                    "dpi": {
                        "type": "integer",
                        "description": "地图导出分辨率，默认 300。",
                        "default": 300,
                        "minimum": 72,
                    },
                    "overlays": _OVERLAY_SCHEMA,
                    "graticule": _GRATICULE_SCHEMA,
                },
                "required": [],
            },
        },
    },
    {
        "type": "function",
        "function": {
            "name": "generate_risk_brief",
            "description": (
                "根据易发性评价成果生成 DOCX 风险简报：包含标题、分析"
                "时间范围、按乡镇/评价单元统计的风险等级数量、带图例的"
                "专题图以及发布单位。默认使用当前研究区最新完成成果和"
                "该研究区配置的乡镇/行政边界矢量；未配置边界时仅输出"
                "全区统计。可自动生成。"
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
        from landslide_ai_agent.map_styles import (
            list_style_presets,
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
        result["style_presets"] = list_style_presets()
        return result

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
        role_map = arguments.get("role_map")
        if not isinstance(role_map, dict) or not role_map:
            role_map = None
        custom_factors = arguments.get("custom_factors")
        if not isinstance(custom_factors, list):
            custom_factors = None
        return run_preprocessing_workflow(
            role_map=role_map,
            grid_reference=(
                str(arguments.get("grid_reference") or "").strip()
                or None
            ),
            output_dir=output_dir,
            source_dir=(
                str(arguments.get("source_dir") or "").strip()
                or None
            ),
            custom_factors=custom_factors,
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

    if name == "execute_qgis_python":
        raise RuntimeError(
            "execute_qgis_python 需要 Agent 的 QGIS MCP 会话，"
            "必须通过 agent.py 调度"
        )

    raise ValueError(f"未知的本地模型工具：{name}")
