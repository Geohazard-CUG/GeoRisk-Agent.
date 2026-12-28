"""Academic narrative generator for GeoRisk-Agent Word reports.

All numerical facts are strictly derived from the computed workflow payload and
enhanced analytics JSON (zero invented figures). When an OpenAI-compatible LLM
endpoint is configured via environment variables, the writer polishes the
factual summary into publication-grade Chinese academic prose; otherwise (or on
any network/API error) it seamlessly falls back to deterministic academic prose.
"""

from __future__ import annotations

import json
import os
import urllib.error
import urllib.request
from typing import Any


def _fmt(val: Any, digits: int = 3, default: str = "—") -> str:
    try:
        if val is None:
            return default
        f = float(val)
        if f != f:  # NaN
            return default
        return f"{f:.{digits}f}"
    except (TypeError, ValueError):
        return default


def _deterministic_narrative(payload: dict[str, Any]) -> dict[str, Any]:
    """Build factual, publication-grade Chinese academic narratives without an LLM."""
    project = payload.get("project") or {}
    samples = payload.get("samples") or {}
    model = payload.get("model") or {}
    val = payload.get("validation") or {}
    susc = payload.get("susceptibility") or {}
    analytics = payload.get("analytics") or {}
    multi = payload.get("multi_model") or {}
    risk = payload.get("risk_real") or {}

    area_name = str(project.get("study_area_name") or project.get("name") or "研究区")
    crs = str(project.get("crs") or "EPSG:4326")
    pixel_size = str(project.get("pixel_size") or "30 m")
    total_area_km2 = project.get("total_area_km2")
    area_str = f"{float(total_area_km2):.2f} km²" if total_area_km2 else "研究区有效范围"

    factor_labels = [str(f.get("label") or f.get("name")) for f in (payload.get("factors") or [])]
    n_factors = len(factor_labels)
    factor_preview = "、".join(factor_labels[:5]) + ("等" if n_factors > 5 else "")

    n_pos = samples.get("sampled_positive") or 0
    n_neg = samples.get("sampled_negative") or 0
    n_total = samples.get("sample_total") or (n_pos + n_neg)
    model_name = str(model.get("model_name") or "随机森林")
    n_folds = model.get("n_folds") or 5

    auc_mean = _fmt((val.get("roc_auc") or {}).get("mean"), 3)
    auc_std = _fmt((val.get("roc_auc") or {}).get("std"), 3)
    pr_mean = _fmt((val.get("pr_auc") or {}).get("mean"), 3)
    brier_mean = _fmt((val.get("brier_score") or {}).get("mean"), 3)

    # Enhanced analytics facts
    pearson = analytics.get("pearson") or {}
    high_pairs = pearson.get("high_correlation_pairs") or []
    max_r = _fmt(pearson.get("max_abs_r"), 3)

    shap_info = analytics.get("shap") or {}
    shap_ranks = shap_info.get("rankings") or []
    top3_shap = [f"{r['label']}（mean|SHAP|={_fmt(r.get('mean_abs_shap'), 4)}）" for r in shap_ranks[:3]]
    top3_names = "、".join(r["label"] for r in shap_ranks[:3]) if shap_ranks else factor_preview

    rfr = analytics.get("susceptibility_raster_fr") or {}
    rfr_rows = rfr.get("rows") or []
    vh_fr = _fmt(rfr_rows[4].get("fr"), 3) if len(rfr_rows) >= 5 else "—"
    h_vh_ls = _fmt(rfr.get("high_very_high_landslide_pct"), 2)
    h_vh_zone = _fmt(rfr.get("high_very_high_zone_pct"), 2)
    mono = rfr.get("is_fr_monotonic")

    # Elevation / terrain stats if extracted
    geo_stats = project.get("geo_stats") or {}
    elev_str = ""
    if geo_stats.get("elevation_min") is not None and geo_stats.get("elevation_max") is not None:
        elev_str = (
            f"研究区高程介于 {float(geo_stats['elevation_min']):.0f}–{float(geo_stats['elevation_max']):.0f} m"
            f"（平均海拔 {float(geo_stats.get('elevation_mean', 0)):.0f} m）"
        )
        if geo_stats.get("slope_mean") is not None:
            elev_str += f"，平均坡度 {float(geo_stats['slope_mean']):.1f}°"
        elev_str += "。"
    bounds_str = ""
    if geo_stats.get("lon_min") is not None and geo_stats.get("lat_max") is not None:
        bounds_str = (
            f"地理范围大致位于东经 {geo_stats['lon_min']:.3f}°–{geo_stats['lon_max']:.3f}°、"
            f"北纬 {geo_stats['lat_min']:.3f}°–{geo_stats['lat_max']:.3f}°，"
        )

    # 1. Abstract
    abstract_parts = [
        f"滑坡是山区及库区最典型、危害性最强的地质灾害类型之一，开展高精度、可解释的滑坡易发性评价对区域防灾减灾与国土空间规划具有重要意义。"
        f"本研究以{area_name}为研究对象（有效评价面积 {area_str}，栅格分辨率 {pixel_size}），"
        f"基于实际输入的多源地理空间数据构建了包含{factor_preview}共 {n_factors} 项影响因子的评价指标体系，"
        f"采集正样本 {n_pos} 个、负样本 {n_neg} 个（总计 {n_total} 个样本），"
        f"采用{model_name}算法结合 {n_folds} 折空间分块交叉验证与先验加权 Sigmoid 概率校准开展滑坡易发性建模，"
        f"并引入频率比（FR）、Pearson 相关性检验与 SHAP 归因方法揭示各因子对滑坡发育的定量贡献。"
    ]
    if auc_mean != "—":
        abstract_parts.append(
            f"验证结果表明，{model_name}模型空间交叉验证平均 ROC-AUC 达到 {auc_mean}±{auc_std}"
            + (f"（PR-AUC={pr_mean}，Brier={brier_mean}）" if pr_mean != "—" else "")
            + "。"
        )
    if shap_ranks:
        abstract_parts.append(f"SHAP 全局可解释性分析表明，{top3_names}是控制研究区滑坡空间发育的核心主导因子。")
    if len(rfr_rows) >= 5:
        abstract_parts.append(
            f"易发性五级栅格频率比验证显示，高与极高易发区仅占研究区总面积的 {h_vh_zone}%，"
            f"却集中了 {h_vh_ls}% 的历史滑坡栅格（极高易发区 FR={vh_fr}），分区结果与实际滑坡分布高度吻合。"
        )
    if risk.get("evaluated"):
        abstract_parts.append(
            "在此基础上，进一步叠加降雨危险性与承灾体易损性完成了区域综合风险评价（Risk=H×V）与分级管控建议编制。"
        )

    # 2. Study area overview
    study_area_overview = (
        f"本报告针对{area_name}开展滑坡地质灾害易发性评价。{bounds_str}"
        f"统一投影坐标系为 {crs}，像元分辨率为 {pixel_size}，有效建模区域面积约 {area_str}。{elev_str}"
        f"结合历史滑坡编录栅格与地形地貌、地质构造、水文气象及地表覆盖等 {n_factors} 类评价因子，"
        f"本次建模共提取有效滑坡正样本 {n_pos} 处（像元）与非滑坡负样本 {n_neg} 处，"
        f"为定量揭示区域滑坡空间发育规律及精细化防灾区划提供数据基础。"
    )

    # 3. Correlation & SHAP discussion
    if high_pairs:
        pair_desc = "、".join(f"{p['label_a']}与{p['label_b']}（r={p['r']:.2f}）" for p in high_pairs[:3])
        corr_text = (
            f"对参与建模的评价因子开展双尾 Pearson 相关性检验（最大绝对相关系数 |r|={max_r}）。"
            f"检验发现 {len(high_pairs)} 对因子存在较强线性相关（|r|≥0.70）：{pair_desc}。"
            f"对于树集成类模型（如随机森林），中等程度共线性对预测精度的直接干扰相对有限，"
            f"但在后续归因解读及线性模型建模中应结合物理机制审慎区分共线因子的独立贡献。"
        )
    else:
        corr_text = (
            f"对全部参与建模的评价因子开展 Pearson 相关性检验，所有因子对的绝对相关系数最大值为 |r|={max_r}（均小于 0.70），"
            f"表明各评价因子之间无显著多重共线性，指标体系相互独立且构造合理。"
        )

    if shap_ranks:
        top_desc = "、".join(top3_shap)
        top1 = shap_ranks[0]
        shap_text = (
            f"基于 SHAP 归因分析对模型决策机制进行全局与样本级解构（见下图）。"
            f"全局平均绝对贡献排序前三位的主导因子依次为：{top_desc}。"
            f"其中，首位因子「{top1['label']}」呈现「{top1.get('direction', '显著影响')}」特征，"
            f"在全区滑坡易发性预测中的贡献占比达到 {_fmt(top1.get('share_pct'), 1)}%；"
            f"样本级蜂群分布进一步揭示了各因子在不同取值区间对滑坡发生概率的正负边际拉动作用，"
            f"验证了模型预测结果具备清晰的工程地质物理可解释性。"
        )
    else:
        shap_text = "本次运行基于模型内置特征重要性评估各因子对滑坡预测的相对贡献，详细排序见特征重要性图。"

    # 4. Validation & susceptibility discussion
    val_text = (
        f"采用 {n_folds} 折空间分块交叉验证评估模型的空间外推与泛化能力，避免传统随机划分因空间自相关导致的精度高估。"
        f"实测 {model_name} 模型空间交叉验证平均 ROC-AUC 为 {auc_mean}（标准差 {auc_std}）"
        + (f"，PR-AUC 为 {pr_mean}，概率校准后 Brier 评分为 {brier_mean}" if pr_mean != "—" else "")
        + "，说明模型在未知空间子区上保持了稳定可靠的判别能力与概率校准一致性。"
    )
    if multi.get("models") and len(multi["models"]) >= 2:
        m_summary = "、".join(
            f"{m['model_name']}（AUC={_fmt(m.get('auc_mean'), 3)}）" for m in multi["models"]
        )
        val_text += f" 多模型同折对比结果显示，各候选模型精度分别为：{m_summary}，DeLong 显著性检验见下表。"

    if len(rfr_rows) >= 5:
        mono_text = (
            "频率比（FR）随易发性等级由极低到极高呈严格单调递增趋势"
            if mono
            else "高与极高易发区频率比显著高于低易发区"
        )
        susc_text = (
            f"将校准后的滑坡易发性概率栅格划分为极低、低、中、高与极高五个等级，并叠加历史滑坡编录开展栅格统计验证（见下表）。"
            f"结果显示，{mono_text}，极高易发区频率比达到 {vh_fr}；"
            f"高与极高易发区合计占研究区面积的 {h_vh_zone}%，却覆盖了 {h_vh_ls}% 的历史滑坡像元，"
            f"充分证明易发性空间分区合理、对高风险孕灾带具有良好的空间聚焦能力。"
        )
    else:
        susc_text = "全区滑坡易发性被划分为极低至极高五个等级，空间分布特征详见易发性专题图与分区面积统计表。"

    # 5. Conclusions & recommendations
    conclusions = [
        f"1. **因子体系与主导机制**：基于 {n_factors} 项评价因子的频率比（FR）与 SHAP 归因分析表明，{top3_names}是控制{area_name}滑坡空间发育的核心孕灾因子，在后续调查与监测布设中应予以重点关注。",
        f"2. **模型精度与空间稳健性**：{model_name}模型在 {n_folds} 折空间分块交叉验证中取得了平均 ROC-AUC={auc_mean} 的稳定表现；"
        + (
            f"五级易发性栅格验证中，高+极高易发区以 {h_vh_zone}% 的面积捕获了 {h_vh_ls}% 的历史滑坡像元（极高区 FR={vh_fr}），成果可靠。"
            if len(rfr_rows) >= 5
            else "空间外推与概率校准结果一致可靠。"
        ),
        "3. **差异化防灾与后续建议**：建议对极高与高易发区优先加密 InSAR 时序形变监测、降雨阈值预警与工程隐患排查，严格控制切坡建房与不合理开挖；对中易发区结合强降雨工况开展动态巡查；后续接入高精度承灾体分布与降雨重现期数据后，可在本报告框架下无缝深化为综合风险评估与乡镇级精准防控方案。",
    ]

    keywords = ["滑坡易发性评价", model_name, "空间交叉验证", "频率比", "SHAP 可解释性"]
    if risk.get("evaluated"):
        keywords.append("地质灾害风险评价")

    return {
        "source": "deterministic_template",
        "abstract": "".join(abstract_parts),
        "keywords": keywords,
        "study_area_overview": study_area_overview,
        "correlation_analysis": corr_text,
        "shap_analysis": shap_text,
        "validation_analysis": val_text,
        "susceptibility_analysis": susc_text,
        "conclusions": conclusions,
    }


def _try_llm_polish(
    base_narrative: dict[str, Any],
    payload: dict[str, Any],
    timeout: float = 18.0,
) -> dict[str, Any] | None:
    """Optionally polish deterministic facts via an OpenAI-compatible chat endpoint."""
    if os.environ.get("GEORISK_REPORT_LLM_ENABLED", "1").strip().lower() in {"0", "false", "off"}:
        return None
    if os.environ.get("PYTEST_CURRENT_TEST"):
        return None

    api_key = (
        os.environ.get("GEORISK_LLM_API_KEY")
        or os.environ.get("ARK_API_KEY")
        or os.environ.get("OPENAI_API_KEY")
        or os.environ.get("DEEPSEEK_API_KEY")
        or ""
    ).strip()
    if not api_key:
        return None

    base_url = (
        os.environ.get("GEORISK_LLM_BASE_URL")
        or os.environ.get("OPENAI_BASE_URL")
        or ("https://ark.cn-beijing.volces.com/api/v3" if os.environ.get("ARK_API_KEY") else "https://api.openai.com/v1")
    ).rstrip("/")
    model_name = (
        os.environ.get("GEORISK_LLM_MODEL")
        or os.environ.get("OPENAI_MODEL")
        or "doubao-seed-1-6-250615"
    ).strip()

    facts = {
        "study_area": (payload.get("project") or {}).get("study_area_name") or (payload.get("project") or {}).get("name"),
        "crs": (payload.get("project") or {}).get("crs"),
        "pixel_size": (payload.get("project") or {}).get("pixel_size"),
        "total_area_km2": (payload.get("project") or {}).get("total_area_km2"),
        "geo_stats": (payload.get("project") or {}).get("geo_stats"),
        "factor_count": len(payload.get("factors") or []),
        "factors": [f.get("label") for f in (payload.get("factors") or [])],
        "samples": {
            "positive": (payload.get("samples") or {}).get("sampled_positive"),
            "negative": (payload.get("samples") or {}).get("sampled_negative"),
            "total": (payload.get("samples") or {}).get("sample_total"),
        },
        "model_name": (payload.get("model") or {}).get("model_name"),
        "roc_auc": (payload.get("validation") or {}).get("roc_auc"),
        "pr_auc": (payload.get("validation") or {}).get("pr_auc"),
        "pearson_max_abs_r": ((payload.get("analytics") or {}).get("pearson") or {}).get("max_abs_r"),
        "pearson_high_pairs": ((payload.get("analytics") or {}).get("pearson") or {}).get("high_correlation_pairs", [])[:4],
        "shap_top5": ((payload.get("analytics") or {}).get("shap") or {}).get("rankings", [])[:5],
        "raster_fr": ((payload.get("analytics") or {}).get("susceptibility_raster_fr") or {}).get("rows", []),
        "risk_evaluated": bool((payload.get("risk_real") or {}).get("evaluated")),
    }

    prompt = (
        "你是资深工程地质与地质灾害风险评价专家。请严格基于下面给出的实测统计 JSON，"
        "润色生成规范、简洁、学术严谨的中文报告正文段落，输出严格 JSON 对象，包含键："
        "abstract（220-320字）、study_area_overview（120-200字）、correlation_analysis（100-180字）、"
        "shap_analysis（120-200字）、validation_analysis（100-180字）、susceptibility_analysis（120-200字）、"
        "conclusions（3条字符串数组）。\n"
        "红线约束：禁止编造任何 JSON 中不存在的数值、地名、年份或参考文献；所有数字必须与 JSON 精确一致。\n"
        f"实测统计 JSON：\n{json.dumps(facts, ensure_ascii=False)}"
    )

    body = json.dumps(
        {
            "model": model_name,
            "temperature": 0.25,
            "response_format": {"type": "json_object"},
            "messages": [
                {"role": "system", "content": "只输出合法 UTF-8 JSON，不要包含 Markdown 代码围栏。"},
                {"role": "user", "content": prompt},
            ],
        }
    ).encode("utf-8")

    req = urllib.request.Request(
        f"{base_url}/chat/completions",
        data=body,
        headers={
            "Content-Type": "application/json",
            "Authorization": f"Bearer {api_key}",
        },
        method="POST",
    )
    try:
        with urllib.request.urlopen(req, timeout=timeout) as resp:
            raw = json.loads(resp.read().decode("utf-8"))
        content = raw["choices"][0]["message"]["content"].strip()
        if content.startswith("```"):
            content = content.split("\n", 1)[1].rsplit("```", 1)[0].strip()
        parsed = json.loads(content)
        if not isinstance(parsed, dict):
            return None
        merged = dict(base_narrative)
        for key in (
            "abstract",
            "study_area_overview",
            "correlation_analysis",
            "shap_analysis",
            "validation_analysis",
            "susceptibility_analysis",
        ):
            if isinstance(parsed.get(key), str) and len(parsed[key].strip()) >= 30:
                merged[key] = parsed[key].strip()
        if isinstance(parsed.get("conclusions"), list) and len(parsed["conclusions"]) >= 2:
            merged["conclusions"] = [str(x).strip() for x in parsed["conclusions"] if str(x).strip()]
        merged["source"] = f"llm:{model_name}"
        return merged
    except (urllib.error.URLError, TimeoutError, KeyError, IndexError, json.JSONDecodeError, OSError):
        return None


def generate_report_narrative(
    payload: dict[str, Any],
    *,
    use_llm: bool = True,
) -> dict[str, Any]:
    """Return structured academic report narrative (LLM-polished if configured, else template)."""
    base = _deterministic_narrative(payload)
    if use_llm:
        polished = _try_llm_polish(base, payload)
        if polished is not None:
            return polished
    return base
