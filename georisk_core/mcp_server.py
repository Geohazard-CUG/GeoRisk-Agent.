from __future__ import annotations

import json
from pathlib import Path
from typing import Any

try:
    from mcp.server.mcpserver import MCPServer as _MCPServer
except ImportError:
    from mcp.server.fastmcp import FastMCP as _MCPServer

from .config import GeoRiskSettings
from .data_analysis import DataAnalysisService
from .deliverables import DeliverablesService
from .insar_detect import InSARLandslideEngine
from .kb import KBService
from .kb.service import is_public_kb, parse_project_kb_id
from .project_store import ProjectStore
from .risk_wrapper import RiskAssessmentWrapper
from .risk_wrapper.engine import convert_docx_to_pdf
from .spatial_stats import SpatialStatsEngine

_settings = GeoRiskSettings.from_env()
_settings.ensure_dirs()
_store = ProjectStore(_settings)
_kb = KBService(_settings)
_stats = SpatialStatsEngine(_store)
_risk = RiskAssessmentWrapper(_store)
_insar = InSARLandslideEngine(_settings, _store)
_deliverables = DeliverablesService(_store)
_data_analysis = DataAnalysisService(_settings, _store)

mcp = _MCPServer(
    "georisk",
    instructions=(
        "GeoRisk 地灾风险评估与数据分析专业工具集（M1 知识问答、M2 多 GIS 联合空间统计、"
        "M3 区域风险评价与 Word 报告生成、M4 InSAR+光学滑坡识别与人工复核、通用表格/监测数据实算分析、以及对齐 Syfo Artifact 的对话成果声明与版本修订）。"
        "所有面积、统计指标、模型精度、形变速率与表格数据分析均必须调用工具实算，严禁心算、估算或编造。"
        "用户上传 CSV/Excel/GeoJSON/JSON 或分析项目属性表时，必须先用 data_profile 查看字段结构，再用 data_analyze 完成分组透视、时序/双轴、相关性矩阵、回归拟合、分布或异常值实算。"
        "查知识库时请按 kb_list → kb_ls → kb_search → kb_read 多轮查证，并附原文件名与页码。"
        "当用户要求产出分析文档、简报、排查方案、治理建议书、汇总表或正式报告时，调用 artifact_declare 声明为成果（v1）；"
        "当用户要求修改已有成果时，先用 artifact_list/artifact_read 定位原 artifact_id，再调用 artifact_revise 在同一成果对象上追加新版本（v2/v3）。"
    ),
)


def _dump(payload: Any) -> str:
    return json.dumps(payload, ensure_ascii=False, indent=2)


def _mcp_context() -> tuple[str, str, str]:
    """Read active actor & project context written by the authenticated DSH bridge."""
    ctx_path = _settings.projects_root / ".active_context.json"
    if ctx_path.is_file():
        try:
            data = json.loads(ctx_path.read_text(encoding="utf-8"))
            actor = str(data.get("actor") or "").strip()
            srole = str(data.get("actor_role") or "").strip().lower()
            pid = str(data.get("project_id") or "").strip()
            if actor:
                return actor, ("sys_admin" if srole in {"admin", "sys_admin"} else "member"), pid
        except Exception:
            pass
    return "system", "sys_admin", ""


def _mcp_resolve_project(project_id: str | None, min_role: str = "viewer") -> str:
    actor, srole, ctx_pid = _mcp_context()
    ref = (project_id or "").strip() or ctx_pid
    if not ref:
        raise ValueError("未指定项目 ID/slug，请先选择或创建一个项目")
    canonical = _store.resolve_project_id(ref)
    _store.check_project_permission(canonical, actor, srole, min_role=min_role)
    return canonical


def _mcp_check_kb(kb_id: str, *, write: bool = False) -> None:
    actor, srole, _ = _mcp_context()
    pid = parse_project_kb_id(kb_id)
    if pid is not None:
        canonical = _store.resolve_project_id(pid)
        _store.check_project_permission(canonical, actor, srole, min_role="editor" if write else "viewer")
        return
    if is_public_kb(kb_id):
        if write and srole != "sys_admin":
            raise PermissionError("公共规范库与通用库仅系统管理员可写入，普通成员只读")
        return
    if srole != "sys_admin":
        raise PermissionError("无权访问该知识库分区")


# ---------- M1: Syfo-style No-RAG Knowledge Base ----------

@mcp.tool()
def kb_list(project_id: str | None = None) -> str:
    """列出当前项目可见的知识库（当前项目私有库 + 公共规范标准库 + 地灾通用知识库）及解析统计。"""
    actor, srole, ctx_pid = _mcp_context()
    ref = (project_id or "").strip() or ctx_pid
    pid = None
    can_write_proj = False
    if ref:
        pid = _store.resolve_project_id(ref)
        eff = _store.check_project_permission(pid, actor, srole, min_role="viewer")
        can_write_proj = _store._role_rank(eff) >= 2
    return _dump(_kb.kb_list(project_id=pid, is_sys_admin=(srole == "sys_admin"), can_write_project=can_write_proj))


@mcp.tool()
def kb_ls(kb_id: str, dir_path: str = "") -> str:
    """查看指定知识库某一层的目录结构与各文件文字提取状态。"""
    _mcp_check_kb(kb_id, write=False)
    return _dump(_kb.kb_ls(kb_id, dir_path=dir_path))


@mcp.tool()
def kb_search(query: str, kb_id: str | None = None, project_id: str | None = None, limit: int = 10) -> str:
    """在当前项目私有库与公共规范库中检索关键词（按项目隔离，自动过滤其他项目私有资料）。"""
    if kb_id:
        _mcp_check_kb(kb_id, write=False)
        return _dump(_kb.kb_search(kb_id, query, limit=limit))
    actor, srole, ctx_pid = _mcp_context()
    ref = (project_id or "").strip() or ctx_pid
    pid = _mcp_resolve_project(ref, min_role="viewer") if ref else None
    return _dump(_kb.kb_search_scoped(query, project_id=pid, limit=limit))


@mcp.tool()
def kb_read(
    doc_id: str,
    start_page: int | None = None,
    offset: int = 0,
    max_chars: int = 20000,
) -> str:
    """精读知识库文档原文（支持指定起始页码，单次 2 万~5 万字），回答专业问题前应先读完整章节与表格上下文。"""
    meta = _kb.store.get_document_by_id(doc_id)
    if meta:
        _mcp_check_kb(meta["kb_id"], write=False)
    return _dump(
        _kb.kb_read(doc_id, start_page=start_page, offset=offset, max_chars=max_chars)
    )


@mcp.tool()
def kb_ingest(kb_id: str, source_path: str, target_subdir: str = "") -> str:
    """将本地文件导入指定知识库（公共库仅 sys_admin 可写入，项目私有库 project:<id> 需 editor 及以上权限）。"""
    _mcp_check_kb(kb_id, write=True)
    return _dump(_kb.ingest_path(kb_id, source_path, target_subdir=target_subdir))


# ---------- M2: Multi-GIS Joint Spatial Statistics ----------

@mcp.tool()
def gis_list_projects() -> str:
    """列出当前用户有权限访问的地灾项目元数据及项目角色。"""
    actor, srole, _ = _mcp_context()
    visible = _store.list_projects_for_user(actor, srole)
    return _dump({"actor": actor, "system_role": srole, "projects": visible})


@mcp.tool()
def gis_list_layers(project_id: str | None = None) -> str:
    """列出指定地灾项目已注册的所有栅格图层、矢量图层及输出成果图层（含坐标系、范围与字段）。"""
    pid = _mcp_resolve_project(project_id, min_role="viewer")
    return _dump(_stats.list_layers(pid))


@mcp.tool()
def gis_joint_stats(
    project_id: str | None = None,
    admin_name: str | None = None,
    roi_geojson_str: str | None = None,
    use_saved_map_roi: bool = False,
    slope_threshold_deg: float = 25.0,
    fault_buffer_m: float = 500.0,
    raster_layers: list[str] | None = None,
    vector_layers: list[str] | None = None,
    conditions_json: str | None = None,
    cross_tab_layers: list[str] | None = None,
    buffer_vector_layer: str | None = None,
    buffer_m: float = 500.0,
    categorical_layers: list[str] | None = None,
) -> str:
    """执行多 GIS 图层联合空间统计，支持：
    - 标准 6 因子（坡度/高程/岩性/断层距离/降雨/InSAR）+ 任意自定义已上传栅格（raster_layers）与矢量（vector_layers）叠加；
    - 任意多栅格复合条件筛选（conditions_json，如 '[{"layer":"slope","op":">=","value":25},{"layer":"land_use","op":"in","value":[2,3]}]'）；
    - 任意双分类栅格交叉面积矩阵（cross_tab_layers，如 ["land_use","lithology"]）；
    - 任意矢量图层缓冲区分析（buffer_vector_layer 如 "faults"/"roads" + buffer_m）；
    - 按行政区名、自定义 GeoJSON 或用户在 GIS 地图面板框选的 ROI 统计。"""
    pid = _mcp_resolve_project(project_id, min_role="viewer")
    roi_obj = json.loads(roi_geojson_str) if roi_geojson_str else None
    cond_obj = json.loads(conditions_json) if conditions_json else None
    return _dump(
        _stats.joint_stats(
            pid,
            roi_geojson=roi_obj,
            admin_name=admin_name,
            use_saved_map_roi=use_saved_map_roi,
            slope_threshold_deg=slope_threshold_deg,
            fault_buffer_m=fault_buffer_m,
            raster_layers=raster_layers,
            vector_layers=vector_layers,
            conditions=cond_obj,
            cross_tab_layers=cross_tab_layers,
            buffer_vector_layer=buffer_vector_layer,
            buffer_m=buffer_m,
            categorical_layers=categorical_layers,
        )
    )


# ---------- M3: Regional Geohazard Risk Assessment & Word Report ----------

@mcp.tool()
def risk_prepare_dataset(project_id: str | None = None) -> str:
    """检查指定项目的易发性建模数据就绪度（滑坡标签、高程、坡度及各类环境因子）。"""
    pid = _mcp_resolve_project(project_id, min_role="viewer")
    return _dump(_risk.prepare_dataset(pid))


@mcp.tool()
def risk_run_susceptibility(
    project_id: str | None = None,
    model_name: str = "random_forest",
    n_estimators: int = 120,
    block_rows: int = 5,
    block_cols: int = 5,
    n_folds: int = 5,
    negative_buffer_m: float = 0.0,
    oversampling_method: str = "none",
    compare_models: list[str] | None = None,
) -> str:
    """运行区域滑坡易发性评价全流程（5×5 空间交叉验证 + Platt 概率校准 + 五级区划 + 地图叠加图发布），支持可选负样本缓冲距离（negative_buffer_m）、过采样（smote/borderline_smote/adasyn）与多模型对比+DeLong 检验（compare_models 如 ["random_forest","logistic_regression","mlp"]）。"""
    pid = _mcp_resolve_project(project_id, min_role="editor")
    return _dump(
        _risk.run_susceptibility(
            pid,
            model_name=model_name,
            n_estimators=n_estimators,
            block_rows=block_rows,
            block_cols=block_cols,
            n_folds=n_folds,
            negative_buffer_m=negative_buffer_m,
            oversampling_method=oversampling_method,
            compare_models=compare_models,
        )
    )


@mcp.tool()
def risk_publish_map_layer(
    project_id: str | None = None,
    raster_name: str = "susceptibility_class",
    mode: str = "susceptibility",
) -> str:
    """将指定栅格（如 susceptibility_class / insar_los_vel / slope）渲染为带图例的 Web 透明叠加层并推送到 GIS 地图面板。"""
    pid = _mcp_resolve_project(project_id, min_role="editor")
    return _dump(
        _risk.publish_map_layer(pid, raster_name=raster_name, mode=mode)
    )


@mcp.tool()
def risk_run_assessment(
    project_id: str | None = None,
    scenario: str = "rain_50yr",
    rainfall_weight: float = 0.28,
    insar_weight: float = 0.15,
    auto_run_susceptibility: bool = True,
) -> str:
    """开展区域地质灾害综合风险评价（Risk = 危险性 Hazard × 承灾体易损性 Vulnerability）：
    - scenario 可选：normal（常规工况）/ rain_20yr（20年一遇强降雨）/ rain_50yr（50年一遇暴雨，默认）/ rain_100yr（100年一遇极端暴雨）/ earthquake（地震动叠加）；
    - 自动融合校准易发性、诱发工况降雨、InSAR 活动形变以及土地利用/乡镇人口/建筑道路承灾体暴露，输出五级风险区划栅格、乡镇暴露人口统计并推送地图叠加层 overlay:risk_class。"""
    pid = _mcp_resolve_project(project_id, min_role="editor")
    return _dump(
        _risk.run_risk_assessment(
            pid,
            scenario=scenario,
            rainfall_weight=rainfall_weight,
            insar_weight=insar_weight,
            auto_run_susceptibility=auto_run_susceptibility,
        )
    )


@mcp.tool()
def risk_generate_brief(
    project_id: str | None = None,
    area_name: str | None = None,
    title: str | None = None,
    export_pdf: bool = False,
    revise_artifact_id: str | None = None,
) -> str:
    """基于既有 risk_brief.py 内核一键生成按乡镇/行政单元统计的 Word《地质灾害风险简报.docx》（可附工况风险暴露表并可选同步导出 PDF），并自动建档为可预览/下载的成果版本。"""
    pid = _mcp_resolve_project(project_id, min_role="editor")
    res = _risk.generate_risk_brief(pid, area_name=area_name, export_pdf=export_pdf)
    try:
        art_res = _deliverables.declare_from_output_snapshot(
            pid,
            source_key="risk_brief_docx",
            title=title,
            note="按乡镇统计的地质灾害风险简报（Word" + (" + PDF" if export_pdf else "") + "）",
            revise_artifact_id=revise_artifact_id,
        )
        res["artifact"] = art_res["artifact"]
    except Exception as exc:
        res["artifact_warning"] = str(exc)
    return _dump(res)


@mcp.tool()
def risk_generate_report(
    project_id: str | None = None,
    include_confirmed_insar: bool = True,
    include_risk_assessment: bool = True,
    outline_sections: list[str] | None = None,
    custom_notes: str = "",
    title: str | None = None,
    export_pdf: bool = False,
    revise_artifact_id: str | None = None,
) -> str:
    """基于区域易发性评价与风险叠加结果自动生成 Word (.docx) 评价报告并建档为可追溯成果版本：
    - outline_sections：可选自定义章节提纲列表（如 ["研究区概况","易发性与精度验证","50年一遇暴雨风险与乡镇排序","InSAR复核隐患清单","防治对策建议"]），不传则使用标准专业模板；
    - include_risk_assessment：自动附入已计算的危险性×易损性五级风险区划与乡镇暴露人口表；
    - export_pdf：设为 True 时同步经 LibreOffice 导出可下载 PDF；
    - revise_artifact_id：传入已有成果 ID 时在同一成果对象上追加新版本。"""
    pid = _mcp_resolve_project(project_id, min_role="editor")
    res = _risk.generate_report(
        pid,
        include_confirmed_insar=include_confirmed_insar,
        include_risk_assessment=include_risk_assessment,
        outline_sections=outline_sections,
        custom_notes=custom_notes,
        title=title,
        export_pdf=export_pdf,
    )
    try:
        art_res = _deliverables.declare_from_susceptibility_report(
            pid,
            title=title,
            note=(
                "定制提纲评价报告" if outline_sections else
                "包含风险叠加与已确认 InSAR 隐患清单的评价报告" if include_confirmed_insar else "区域风险评价报告"
            ),
            revise_artifact_id=revise_artifact_id,
        )
        res["artifact"] = art_res["artifact"]
        if export_pdf and art_res.get("artifact"):
            aid = art_res["artifact"]["artifact_id"]
            ver = art_res["artifact"]["current_version"]
            res["pdf_download_url"] = f"/georisk/api/projects/{pid}/artifacts/{aid}/v{ver}/download?format=pdf"
    except Exception as exc:
        res["artifact_warning"] = str(exc)
    return _dump(res)


@mcp.tool()
def artifact_export_pdf(
    artifact_id: str,
    version: int | None = None,
    project_id: str | None = None,
) -> str:
    """将指定 Word (.docx) 成果转换为 PDF 并返回可直接下载的 PDF 链接（基于本机 LibreOffice 无头转换并缓存）。"""
    pid = _mcp_resolve_project(project_id, min_role="viewer")
    fp, dl_name, _ = _deliverables.get_version_file(pid, artifact_id, version)
    if fp.suffix.lower() != ".docx":
        return _dump({"ok": False, "error": f"当前成果文件为 {fp.suffix}，仅支持将 .docx 成果转换为 PDF"})
    pdf_path = convert_docx_to_pdf(fp)
    ver_num = version or _deliverables.get_artifact(pid, artifact_id)["current_version"]
    return _dump({
        "ok": True,
        "artifact_id": artifact_id,
        "version": ver_num,
        "pdf_filename": f"{Path(dl_name).stem}.pdf",
        "size_bytes": pdf_path.stat().st_size,
        "pdf_download_url": f"/georisk/api/projects/{pid}/artifacts/{artifact_id}/v{ver_num}/download?format=pdf",
    })


# ---------- M4: InSAR + Optical Landslide Identification & Human Review ----------

@mcp.tool()
def insar_detect_anomalies(
    project_id: str | None = None,
    vel_threshold_mm_yr: float = 15.0,
    min_coherence: float = 0.35,
    min_slope_deg: float = 10.0,
    min_pixels: int = 8,
) -> str:
    """基于 InSAR LOS 形变速率、相干性与坡度物理掩膜聚类提取活动性滑坡候选靶区，并自动在地图面板叠加展示。"""
    return _dump(
        _insar.detect_anomalies(
            project_id,
            vel_threshold_mm_yr=vel_threshold_mm_yr,
            min_coherence=min_coherence,
            min_slope_deg=min_slope_deg,
            min_pixels=min_pixels,
        )
    )


@mcp.tool()
def landslide_vlm_screen(
    project_id: str | None = None,
    candidate_ids: list[str] | None = None,
    max_candidates: int = 8,
) -> str:
    """对 InSAR 候选靶区裁切光学+形变对比切片，调用视觉多模态模型（未配置 VLM Key 时自动显式声明退回物理启发式初筛）输出置信度与地貌判别摘要。"""
    return _dump(
        _insar.vlm_screen_candidates(
            project_id, candidate_ids=candidate_ids, max_candidates=max_candidates
        )
    )


@mcp.tool()
def insar_get_timeseries(
    candidate_id: str,
    project_id: str | None = None,
) -> str:
    """获取指定 InSAR 滑坡候选靶区（如 INSAR-001）的多期累计形变与同期降雨时序曲线、加速比、变形阶段判别（加速变形/匀速蠕滑/趋于稳定）与降雨相关性，可直接用于绘制双 Y 轴柱折图与复核研判。"""
    return _dump(_insar.get_candidate_timeseries(project_id, candidate_id=candidate_id))


@mcp.tool()
def landslide_submit_review(
    candidate_id: str,
    decision: str,
    notes: str = "",
    project_id: str | None = None,
) -> str:
    """提交专家对单个 InSAR 候选滑坡的人工复核结论（decision: confirmed / rejected / pending），确认后的隐患体可直接写入正式评价报告。"""
    return _dump(
        _insar.submit_review(
            project_id, candidate_id=candidate_id, decision=decision, notes=notes
        )
    )


# ---------- Map Synchronization ----------

@mcp.tool()
def map_sync_viewport(
    project_id: str | None = None,
    bbox: list[float] | None = None,
    active_layers: list[str] | None = None,
    highlight_id: str | None = None,
    message: str | None = None,
) -> str:
    """向右侧 GIS 空间地图面板发送视图同步指令（定位飞行 bbox、切换叠加图层显隐或高亮指定候选体）。"""
    return _dump(
        _store.push_map_event(
            project_id,
            event_type="viewport_sync",
            bbox=bbox,
            active_layers=active_layers,
            highlight_id=highlight_id,
            message=message,
        )
    )


@mcp.tool()
def map_get_roi(project_id: str | None = None) -> str:
    """读取用户在右侧 GIS 地图面板中最新框选保存的 ROI 区域 GeoJSON。"""
    return _dump(_store.get_roi(project_id) or {"saved_at": None, "geojson": None})


# ---------- Conversation Artifacts (Syfo-style Declare / Revise / List / Read) ----------

@mcp.tool()
def artifact_declare(
    title: str,
    content_markdown: str | None = None,
    source_key: str | None = None,
    filename: str | None = None,
    kind: str = "document",
    description: str = "",
    note: str = "初稿生成",
    project_id: str | None = None,
) -> str:
    """声明一份新的对话成果（v1），归档到当前研究区成果库并在对话中展示成果卡片。
    - 写入 Markdown 文档/简报/方案/表格时，传入 content_markdown 与清晰的中文 title（kind="document"）。
    - 将刚生成的工具产出固化为独立成果时，传入 source_key（可选值：report_docx / insar_candidates / last_stats_roi）。
    普通闲聊问答不要调用本工具；修改已有成果请使用 artifact_revise。"""
    pid = _store.project_dir(project_id).name
    if source_key:
        res = _deliverables.declare_from_output_snapshot(
            pid,
            source_key=source_key,
            title=title,
            description=description,
            note=note,
        )
    else:
        if not content_markdown or not content_markdown.strip():
            raise ValueError("请提供 content_markdown 或 source_key")
        res = _deliverables.declare_artifact(
            pid,
            title=title,
            kind=kind,
            filename=filename,
            content_text=content_markdown,
            description=description,
            note=note,
        )
    return _dump(res)


@mcp.tool()
def artifact_revise(
    artifact_id: str,
    content_markdown: str | None = None,
    source_key: str | None = None,
    filename: str | None = None,
    title: str | None = None,
    description: str | None = None,
    note: str = "内容修订",
    project_id: str | None = None,
) -> str:
    """对已有成果对象追加新版本（v2 / v3…），保留全部历史版本且不产生重复条目。修改已有文档前请先用 artifact_list / artifact_read 确认 artifact_id 与原文。"""
    pid = _store.project_dir(project_id).name
    if source_key:
        res = _deliverables.declare_from_output_snapshot(
            pid,
            source_key=source_key,
            title=title,
            description=description or "",
            note=note,
            revise_artifact_id=artifact_id,
        )
    else:
        if not content_markdown or not content_markdown.strip():
            raise ValueError("请提供修订后的 content_markdown 或 source_key")
        res = _deliverables.revise_artifact(
            pid,
            artifact_id,
            filename=filename,
            content_text=content_markdown,
            title=title,
            description=description,
            note=note,
        )
    return _dump(res)


@mcp.tool()
def artifact_list(
    project_id: str | None = None,
    q: str = "",
    kind: str = "all",
    limit: int = 20,
) -> str:
    """列出当前研究区已有成果列表（含 artifact_id、最新版本、类型、创建人与来源会话），便于检索或定位需要修订的成果对象。"""
    pid = _store.project_dir(project_id).name
    res = _deliverables.list_artifacts(pid, q=q, kind=kind, page=1, page_size=min(max(1, limit), 50))
    slim_items = [
        {
            "artifact_id": it["artifact_id"],
            "title": it["title"],
            "kind": it["kind"],
            "kind_label": it["kind_label"],
            "version_label": it["version_label"],
            "version_count": it["version_count"],
            "created_by": it["created_by"],
            "updated_at": it["updated_at"],
            "session_title": it["session_title"],
            "description": it["description"],
        }
        for it in res["items"]
    ]
    return _dump({"project_id": pid, "total": res["total"], "items": slim_items})


@mcp.tool()
def artifact_read(
    artifact_id: str,
    version: int | None = None,
    project_id: str | None = None,
) -> str:
    """读取指定成果（默认最新版本）的完整文本或结构化摘要，用于修订前审阅或引用。"""
    pid = _store.project_dir(project_id).name
    prev = _deliverables.preview_artifact(pid, artifact_id, version=version)
    art = prev["artifact"]
    out: dict[str, Any] = {
        "artifact_id": art["artifact_id"],
        "title": art["title"],
        "version_label": prev["version"]["version_label"],
        "filename": prev["filename"],
        "preview_type": prev["preview_type"],
    }
    if prev["preview_type"] == "markdown":
        out["content"] = prev.get("content", "")
    elif prev["preview_type"] == "docx":
        out["blocks"] = prev.get("blocks", [])[:80]
        out["evaluation"] = prev.get("evaluation")
    elif prev["preview_type"] == "geojson":
        out["feature_count"] = prev.get("feature_count", 0)
        out["rows"] = prev.get("rows", [])[:50]
    elif prev["preview_type"] in {"json", "text"}:
        out["content"] = prev.get("content", "")
    elif prev["preview_type"] == "table":
        out["rows"] = prev.get("rows", [])[:80]
    return _dump(out)


@mcp.tool()
def media_analyze_attachment(
    file_path: str,
    question: str = "请结合地质灾害与工程地质专业视角，描述并分析图像中的地形地貌、裂缝/滑塌变形迹象、威胁对象与防治建议。",
) -> str:
    """使用视觉多模态模型（VLM）分析用户在对话中上传的照片或视频关键帧。若未配置 VLM API Key，会明确返回状态提示。"""
    import base64
    import os
    import urllib.request
    from pathlib import Path

    fp = Path(file_path).expanduser().resolve()
    if not fp.is_file():
        return _dump({"ok": False, "error": f"附件文件不存在：{file_path}"})
    # Restrict reads to GeoRisk data root for safety
    data_root = _settings.data_root.resolve()
    if not str(fp).startswith(str(data_root)):
        return _dump({"ok": False, "error": "仅允许分析当前工作区上传的媒体附件"})

    vlm_key = os.environ.get("VLM_API_KEY") or _settings.vlm_api_key
    vlm_base = (os.environ.get("VLM_BASE_URL") or _settings.vlm_base_url or "https://dashscope.aliyuncs.com/compatible-mode/v1").rstrip("/")
    vlm_model = os.environ.get("VLM_MODEL") or _settings.vlm_model or "qwen-vl-max"

    dim_info: dict[str, Any] = {"filename": fp.name, "size_bytes": fp.stat().st_size}
    try:
        from PIL import Image
        with Image.open(fp) as im:
            dim_info["width"], dim_info["height"] = im.size
            dim_info["format"] = im.format
    except Exception:
        pass

    if not vlm_key:
        return _dump({
            "ok": False,
            "mode": "no_vlm_configured",
            "media": dim_info,
            "message": "当前系统未配置外部视觉多模态模型（VLM API Key），无法直接看图/看视频帧。请管理员在左下角「模型与视觉配置」中填写 VLM API Key 与接口地址后重试。",
        })

    ext = fp.suffix.lower()
    mime = "image/png" if ext == ".png" else "image/webp" if ext == ".webp" else "image/jpeg"
    b64 = base64.b64encode(fp.read_bytes()).decode("ascii")
    payload = {
        "model": vlm_model,
        "messages": [
            {
                "role": "user",
                "content": [
                    {"type": "text", "text": question},
                    {"type": "image_url", "image_url": {"url": f"data:{mime};base64,{b64}"}},
                ],
            }
        ],
        "max_tokens": 1200,
    }
    req = urllib.request.Request(
        f"{vlm_base}/chat/completions",
        data=json.dumps(payload).encode("utf-8"),
        headers={"Content-Type": "application/json", "Authorization": f"Bearer {vlm_key}"},
        method="POST",
    )
    try:
        with urllib.request.urlopen(req, timeout=45) as resp:
            body = json.loads(resp.read().decode("utf-8"))
        ans = ((body.get("choices") or [{}])[0].get("message") or {}).get("content") or ""
        return _dump({"ok": True, "mode": "vlm", "model": vlm_model, "media": dim_info, "analysis": ans})
    except Exception as exc:
        return _dump({"ok": False, "mode": "vlm_error", "media": dim_info, "error": str(exc)})


# ---------- M5: General Tabular & Monitoring Data Analysis (Python Real-Compute) ----------

@mcp.tool()
def data_list_sources(project_id: str | None = None) -> str:
    """列出当前研究区可直接实算分析的数据源：包括内置项目台账（project:landslides / project:insar_candidates / project:townships / project:model_comparison）以及对话中上传的 CSV/Excel/GeoJSON 文件。"""
    return _dump(_data_analysis.list_sources(project_id=project_id))


@mcp.tool()
def data_profile(
    file_path: str,
    sheet_name: str | None = None,
    project_id: str | None = None,
) -> str:
    """对 CSV/TSV/Excel(xlsx)/GeoJSON/JSON 或项目数据集别名（如 project:landslides）执行完整数据画像：返回行列数、各字段类型（数值/时间/分类）、缺失率、分位数统计、高频分类、前 5 行示例与推荐分析视角。任何表格数据分析前必须先调用本工具。"""
    try:
        return _dump(_data_analysis.profile(file_path, sheet_name=sheet_name, project_id=project_id))
    except Exception as exc:
        return _dump({"ok": False, "error": str(exc)})


@mcp.tool()
def data_analyze(
    file_path: str,
    operation: str,
    project_id: str | None = None,
    sheet_name: str | None = None,
    filters_json: str | None = None,
    group_by: str | None = None,
    metrics: str | None = None,
    time_col: str | None = None,
    value_cols: str | None = None,
    secondary_cols: str | None = None,
    freq: str | None = None,
    agg: str = "mean",
    rolling_window: int | None = None,
    x_col: str | None = None,
    y_col: str | None = None,
    group_col: str | None = None,
    degree: int = 1,
    cols: str | None = None,
    method: str = "pearson",
    value_col: str | None = None,
    bins: int = 12,
    threshold: float | None = None,
    id_col: str | None = None,
    select_cols: str | None = None,
    sort_by: str | None = None,
    descending: bool = True,
    limit: int = 100,
    max_points: int = 120,
) -> str:
    """受控 Python（pandas/numpy/scipy）表格与监测数据实算工具，确保图表和统计零编造。
    operation 支持：
    - group_by：按 1~2 个列分组聚合（metrics 如 "slope_deg:mean,area_km2:sum"），双列分组自动返回透视多系列数据；
    - timeseries：时间序列多曲线与双 Y 轴分析（value_cols 主轴 + secondary_cols 副轴如降雨量，支持 freq 重采样、rolling_window 滑动平均、趋势斜率与极值）；
    - correlation：数值列 Pearson/Spearman 相关性矩阵与显著性 p 值（可直接画 heatmap）；
    - regression：线性/二次回归拟合（x_col, y_col, 可选 group_col 分组），返回 R²/r/p 值、方程、散点与拟合线（可直接画 scatter）；
    - distribution：直方图分箱统计，或传 group_col 输出分组箱线图四分位数（可直接画 boxplot）；
    - anomalies：IQR / MAD / Z-score 异常值检测（可选 group_col 组内检测），返回边界与异常清单；
    - query：结构化条件筛选、排序、切片与列汇总统计（filters_json 如 '[{"col":"slope_deg","op":">=","value":25}]'）。
    """
    try:
        return _dump(
            _data_analysis.analyze(
                file_path,
                operation,
                project_id=project_id,
                sheet_name=sheet_name,
                filters_json=filters_json,
                group_by=group_by,
                metrics=metrics,
                time_col=time_col,
                value_cols=value_cols,
                secondary_cols=secondary_cols,
                freq=freq,
                agg=agg,
                rolling_window=rolling_window,
                x_col=x_col,
                y_col=y_col,
                group_col=group_col,
                degree=degree,
                cols=cols,
                method=method,
                value_col=value_col,
                bins=bins,
                threshold=threshold,
                id_col=id_col,
                select_cols=select_cols,
                sort_by=sort_by,
                descending=descending,
                limit=limit,
                max_points=max_points,
            )
        )
    except Exception as exc:
        return _dump({"ok": False, "error": str(exc)})


def main() -> None:
    mcp.run(transport="stdio")


if __name__ == "__main__":
    main()
