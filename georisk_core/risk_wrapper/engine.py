from __future__ import annotations

import json
import sys
from pathlib import Path
from typing import Any

import numpy as np
import rasterio
from PIL import Image
from rasterio.warp import transform_bounds

from ..project_store import ProjectStore

# Ensure existing src/landslide_ai_agent package is importable.
_SRC_DIR = Path(__file__).resolve().parent.parent.parent / "src"
if str(_SRC_DIR) not in sys.path:
    sys.path.insert(0, str(_SRC_DIR))

from landslide_ai_agent.config import WorkflowConfig, discover_feature_availability
from landslide_ai_agent.report_document import generate_docx_report
from landslide_ai_agent.workflow import run_analysis_workflow

# Five-level susceptibility color ramp (RGBA): very_low -> very_high
# Balanced translucency so real satellite topography remains crisp beneath overlays.
SUSCEPTIBILITY_RGBA = {
    1: (16, 185, 129, 64),    # 极低易发 - 透翡翠绿
    2: (52, 211, 153, 96),    # 低易发 - 柔青绿
    3: (250, 204, 21, 148),   # 中易发 - 琥珀黄
    4: (249, 115, 22, 188),   # 高易发 - 亮橙红
    5: (244, 63, 94, 222),    # 极高易发 - 绯红
}


def render_raster_to_overlay_png(
    raster_path: Path,
    out_png: Path,
    *,
    mode: str = "susceptibility",
) -> dict[str, Any]:
    """Render a GeoTIFF into a smooth transparent RGBA PNG + WGS84 bounds for Web map overlay."""
    out_png.parent.mkdir(parents=True, exist_ok=True)
    with rasterio.open(raster_path) as src:
        band = src.read(1).astype(np.float64)
        nodata = src.nodata
        valid = np.isfinite(band)
        if nodata is not None and not np.isnan(nodata):
            valid &= band != nodata

        h, w = band.shape
        rgba = np.zeros((h, w, 4), dtype=np.uint8)

        if mode == "susceptibility":
            cls_arr = np.round(band).astype(int)
            for code, color in SUSCEPTIBILITY_RGBA.items():
                mask = valid & (cls_arr == code)
                rgba[mask] = color
            legend = [
                {"code": 1, "label": "极低易发", "color": "#10b981"},
                {"code": 2, "label": "低易发", "color": "#34d399"},
                {"code": 3, "label": "中易发", "color": "#facc15"},
                {"code": 4, "label": "高易发", "color": "#f97316"},
                {"code": 5, "label": "极高易发", "color": "#f43f5e"},
            ]
        elif mode == "insar":
            # Continuous Sentinel-1 SBAS-InSAR diverging palette (mm/yr):
            # vivid crimson/orange subsidence -> emerald-teal stable -> sky-blue uplift
            # Ensures continuous coherent field visibility inside both full-layer & X-Ray lens.
            v = band
            s_strong = valid & (v <= -22.0)
            s_mod = valid & (v > -22.0) & (v <= -8.0)
            s_mild = valid & (v > -8.0) & (v <= -3.0)
            stable = valid & (v > -3.0) & (v < 3.0)
            u_mild = valid & (v >= 3.0) & (v < 8.0)
            u_strong = valid & (v >= 8.0)

            # Stable coherent background: crisp translucent teal-emerald
            t_st = np.clip((v[stable] + 3.0) / 6.0, 0.0, 1.0)
            rgba[stable, 0] = (20 + 18 * t_st).astype(np.uint8)
            rgba[stable, 1] = (176 + 26 * t_st).astype(np.uint8)
            rgba[stable, 2] = (158 + 30 * t_st).astype(np.uint8)
            rgba[stable, 3] = 112

            # Mild creep (-8 ~ -3 mm/yr): lime-amber
            t_m = np.clip((-v[s_mild] - 3.0) / 5.0, 0.0, 1.0)
            rgba[s_mild, 0] = (120 + 125 * t_m).astype(np.uint8)
            rgba[s_mild, 1] = (212 - 22 * t_m).astype(np.uint8)
            rgba[s_mild, 2] = (72 - 44 * t_m).astype(np.uint8)
            rgba[s_mild, 3] = (145 + 45 * t_m).astype(np.uint8)

            # Moderate subsidence (-22 ~ -8 mm/yr): bright amber -> orange-red
            t_md = np.clip((-v[s_mod] - 8.0) / 14.0, 0.0, 1.0)
            rgba[s_mod, 0] = (248 + 7 * t_md).astype(np.uint8)
            rgba[s_mod, 1] = (182 - 110 * t_md).astype(np.uint8)
            rgba[s_mod, 2] = (28 + 38 * t_md).astype(np.uint8)
            rgba[s_mod, 3] = (195 + 38 * t_md).astype(np.uint8)

            # Strong subsidence (<= -22 mm/yr): vivid crimson-magenta hotspot
            t_str = np.clip((-v[s_strong] - 22.0) / 25.0, 0.0, 1.0)
            rgba[s_strong, 0] = (244 + 11 * t_str).astype(np.uint8)
            rgba[s_strong, 1] = (63 - 45 * t_str).astype(np.uint8)
            rgba[s_strong, 2] = (94 + 48 * t_str).astype(np.uint8)
            rgba[s_strong, 3] = (232 + 20 * t_str).astype(np.uint8)

            # Uplift (+3 ~ +8 mm/yr & >= +8 mm/yr): cyan -> azure
            t_um = np.clip((v[u_mild] - 3.0) / 5.0, 0.0, 1.0)
            rgba[u_mild, 0] = (46 + 10 * t_um).astype(np.uint8)
            rgba[u_mild, 1] = (196 - 12 * t_um).astype(np.uint8)
            rgba[u_mild, 2] = (224 + 24 * t_um).astype(np.uint8)
            rgba[u_mild, 3] = (135 + 45 * t_um).astype(np.uint8)

            t_us = np.clip((v[u_strong] - 8.0) / 12.0, 0.0, 1.0)
            rgba[u_strong, 0] = (38 - 10 * t_us).astype(np.uint8)
            rgba[u_strong, 1] = (165 - 40 * t_us).astype(np.uint8)
            rgba[u_strong, 2] = 248
            rgba[u_strong, 3] = (185 + 45 * t_us).astype(np.uint8)

            legend = [
                {"label": "强沉降 (<-22 mm/yr)", "color": "#f43f5e"},
                {"label": "中形变 (-8~-22)", "color": "#f97316"},
                {"label": "基本稳定", "color": "#14b8a6"},
                {"label": "抬升 (>+3 mm/yr)", "color": "#38bdf8"},
            ]
        else:
            # Continuous terrain / slope ramp
            vmin = float(np.nanpercentile(band[valid], 2)) if np.any(valid) else 0.0
            vmax = float(np.nanpercentile(band[valid], 98)) if np.any(valid) else 1.0
            norm = np.clip((band - vmin) / max(vmax - vmin, 1e-6), 0.0, 1.0)
            rgba[valid, 0] = (20 + 228 * norm[valid]).astype(np.uint8)
            rgba[valid, 1] = (184 - 90 * np.abs(norm[valid] - 0.45) * 2.0).clip(40, 220).astype(np.uint8)
            rgba[valid, 2] = (166 - 130 * norm[valid]).clip(20, 210).astype(np.uint8)
            rgba[valid, 3] = (95 + 95 * norm[valid]).astype(np.uint8)
            legend = [
                {"label": f"低值 ({vmin:.1f})", "color": "#14b8a6"},
                {"label": f"中值 ({(vmin + vmax)/2:.1f})", "color": "#facc15"},
                {"label": f"高值 ({vmax:.1f})", "color": "#f97316"},
            ]

        img = Image.fromarray(rgba, mode="RGBA")
        # Upsample coarse visualization rasters (keeps source GeoTIFF exact)
        # Use NEAREST for discrete categorical susceptibility classes (crisp boundaries & 10x smaller WebP/PNG)
        if max(w, h) < 480:
            scale = min(4, max(2, 560 // max(w, h)))
            resampler = Image.Resampling.NEAREST if mode == "susceptibility" else Image.Resampling.BICUBIC
            img = img.resize((w * scale, h * scale), resample=resampler)
        if mode == "susceptibility":
            img.convert("P", palette=Image.Palette.ADAPTIVE, colors=16).save(out_png, optimize=True)
        else:
            img.save(out_png, optimize=True)
        out_webp = out_png.with_suffix(".webp")
        try:
            if mode == "susceptibility":
                img.save(out_webp, format="WEBP", lossless=True, method=6)
            else:
                img.save(out_webp, format="WEBP", quality=82, method=4)
        except Exception:
            out_webp = None
        b = src.bounds
        wgs = (
            transform_bounds(src.crs, "EPSG:4326", b.left, b.bottom, b.right, b.top)
            if src.crs
            else (b.left, b.bottom, b.right, b.top)
        )
        bounds_wgs84 = [round(float(x), 6) for x in wgs]
        version_ts = int(out_png.stat().st_mtime)
        meta = {
            "name": out_png.stem,
            "mode": mode,
            "png_path": str(out_png),
            "webp_path": str(out_webp) if out_webp and out_webp.is_file() else None,
            "version": version_ts,
            "source_raster": str(raster_path),
            "bounds_wgs84": bounds_wgs84,
            "width": w,
            "height": h,
            "legend": legend,
        }
        out_png.with_suffix(".json").write_text(
            json.dumps(meta, ensure_ascii=False, indent=2),
            encoding="utf-8",
        )
        return meta


class RiskAssessmentWrapper:
    """Module 3: Wraps existing src/landslide_ai_agent/ workflow and Word report generator."""

    def __init__(self, store: ProjectStore) -> None:
        self.store = store

    def prepare_dataset(self, project_id: str | None = None) -> dict[str, Any]:
        pdir = self.store.project_dir(project_id)
        data_dir = pdir / "rasters"
        if not data_dir.is_dir():
            raise FileNotFoundError(f"项目栅格目录不存在：{data_dir}")
        avail = discover_feature_availability(data_dir)
        return {
            "project_id": pdir.name,
            "data_dir": str(data_dir),
            "label_file": avail.get("label_file"),
            "available_features": list(avail.get("available_features") or []),
            "missing_features": list(avail.get("missing_features") or []),
            "categorical_features": list(avail.get("categorical_features") or []),
            "ready_for_modeling": bool(
                avail.get("label_file")
                and "elevation" in (avail.get("available_features") or [])
                and "slope" in (avail.get("available_features") or [])
            ),
        }

    def run_susceptibility(
        self,
        project_id: str | None = None,
        *,
        model_name: str = "random_forest",
        n_estimators: int = 120,
        block_rows: int = 5,
        block_cols: int = 5,
        n_folds: int = 5,
        result_policy: str = "replace",
    ) -> dict[str, Any]:
        pdir = self.store.project_dir(project_id)
        data_dir = pdir / "rasters"
        output_root = pdir / "outputs" / "susceptibility_run"
        params = (
            {"n_estimators": int(n_estimators), "min_samples_leaf": 2}
            if model_name == "random_forest"
            else {}
        )
        cfg = WorkflowConfig(
            output_root=output_root,
            data_dir=data_dir,
            model_name=model_name,
            model_parameters=params,
            block_rows=int(block_rows),
            block_cols=int(block_cols),
            n_folds=int(n_folds),
            result_policy=result_policy,
        )
        result = run_analysis_workflow(cfg)

        # Publish headless Web PNG overlay for susceptibility classification raster
        class_tif_str = (
            (result.get("prediction") or {}).get("outputs", {}).get("class_tif")
            or (result.get("outputs") or {}).get("class_raster")
        )
        class_tif = Path(class_tif_str) if class_tif_str else (output_root / "prediction" / "susceptibility_class.tif")
        overlay_meta = None
        if class_tif.is_file():
            overlay_png = pdir / "outputs" / "overlays" / "susceptibility_class.png"
            overlay_meta = render_raster_to_overlay_png(
                class_tif, overlay_png, mode="susceptibility"
            )
            overlay_meta["web_url"] = (
                f"/georisk/api/projects/{pdir.name}/overlay/susceptibility_class.webp?v={overlay_meta['version']}"
            )
            self.store.push_map_event(
                pdir.name,
                event_type="layer_published",
                bbox=overlay_meta["bounds_wgs84"],
                active_layers=["overlay:susceptibility_class", "landslides"],
                message=f"区域易发性评价完成（{model_name}），已发布五级区划图层",
            )

        # Extract real spatial-CV & calibration metrics from evaluation_summary.json
        cal = result.get("calibration_summary") or {}
        eval_json = output_root / "reports" / "evaluation_summary.json"
        eval_model: dict[str, Any] = {}
        if eval_json.is_file():
            try:
                eval_data = json.loads(eval_json.read_text(encoding="utf-8"))
                models_list = eval_data.get("models") or []
                if models_list:
                    eval_model = models_list[0] or {}
            except Exception:
                eval_model = {}

        cal_oof = cal.get("calibrated_oof_metrics") or cal.get("oof_metrics") or {}
        metrics_summary: dict[str, Any] = {
            "oof_roc_auc": eval_model.get("roc_auc_mean") if eval_model.get("roc_auc_mean") is not None else cal_oof.get("roc_auc"),
            "oof_roc_auc_std": eval_model.get("roc_auc_std"),
            "oof_pr_auc": eval_model.get("average_precision_mean") if eval_model.get("average_precision_mean") is not None else cal_oof.get("pr_auc"),
            "brier_score": eval_model.get("calibrated_brier_mean") if eval_model.get("calibrated_brier_mean") is not None else cal_oof.get("brier_score"),
            "ece": eval_model.get("calibrated_ece_mean"),
            "log_loss": eval_model.get("calibrated_log_loss_mean"),
            "class_fractions": [
                {
                    "level": r.get("等级编号"),
                    "label": r.get("易发性等级"),
                    "pct": r.get("面积占比_显示") or f"{r.get('面积占比_pct', 0):.2f}%",
                    "pixels": r.get("像元数"),
                }
                for r in (eval_model.get("class_rows") or [])
            ],
        }

        fig_dir = output_root / "figures"
        figure_urls = []
        if fig_dir.is_dir():
            for fp in sorted(fig_dir.glob("*.png")):
                figure_urls.append({
                    "filename": fp.name,
                    "web_url": f"/georisk/api/projects/{pdir.name}/figures/{fp.name}?v={int(fp.stat().st_mtime)}",
                })

        return {
            "status": result.get("status", "success"),
            "project_id": pdir.name,
            "model_name": model_name,
            "output_root": str(output_root),
            "metrics": metrics_summary,
            "overlay": overlay_meta,
            "overlay_web_url": overlay_meta.get("web_url") if overlay_meta else None,
            "figures": figure_urls,
            "outputs": result.get("outputs", {}),
        }

    def publish_map_layer(
        self,
        project_id: str | None = None,
        *,
        raster_name: str = "susceptibility_class",
        mode: str = "susceptibility",
    ) -> dict[str, Any]:
        pdir = self.store.project_dir(project_id)
        candidates = [
            pdir / "outputs" / "susceptibility_run" / "prediction" / f"{raster_name}.tif",
            pdir / "outputs" / "susceptibility_run" / "rasters" / f"{raster_name}.tif",
            pdir / "rasters" / f"{raster_name}.tif",
        ]
        src = next((c for c in candidates if c.is_file()), None)
        if src is None:
            raise FileNotFoundError(f"未找到栅格文件：{raster_name}.tif")
        out_png = pdir / "outputs" / "overlays" / f"{raster_name}.png"
        meta = render_raster_to_overlay_png(src, out_png, mode=mode)
        meta["web_url"] = f"/georisk/api/projects/{pdir.name}/overlay/{raster_name}.webp?v={meta['version']}"
        self.store.push_map_event(
            pdir.name,
            event_type="layer_published",
            bbox=meta["bounds_wgs84"],
            active_layers=[f"overlay:{raster_name}"],
            message=f"已发布图层 {raster_name}",
        )
        return meta

    def generate_report(
        self,
        project_id: str | None = None,
        *,
        include_confirmed_insar: bool = True,
    ) -> dict[str, Any]:
        pdir = self.store.project_dir(project_id)
        output_root = pdir / "outputs" / "susceptibility_run"
        if not (output_root / "workflow_manifest.json").is_file():
            raise FileNotFoundError(
                "尚未完成区域易发性评价，请先调用 risk_run_susceptibility 生成评估结果。"
            )
        res = generate_docx_report(output_root)

        # Optionally append confirmed InSAR landslide inventory summary into the generated DOCX
        confirmed_count = 0
        if include_confirmed_insar:
            reviews_path = pdir / "outputs" / "landslide_reviews.json"
            if reviews_path.is_file():
                reviews = json.loads(reviews_path.read_text(encoding="utf-8"))
                confirmed = [r for r in reviews.values() if r.get("decision") == "confirmed"]
                confirmed_count = len(confirmed)
                if confirmed:
                    from docx import Document

                    report_path = Path(res["report_path"])
                    doc = Document(str(report_path))
                    doc.add_heading("附：InSAR 形变与光学联合识别人工复核清单", level=1)
                    doc.add_paragraph(
                        f"本次基于 InSAR 形变异常聚类与光学影像判读，经专家地图复核确认活动性滑坡候选体共 {confirmed_count} 处："
                    )
                    tbl = doc.add_table(rows=1, cols=5)
                    hdr = tbl.rows[0].cells
                    for i, title in enumerate(["编号", "中心坐标", "峰值形变(mm/yr)", "面积(km²)", "专家复核备注"]):
                        hdr[i].text = title
                    for item in confirmed:
                        row = tbl.add_row().cells
                        row[0].text = str(item.get("candidate_id", ""))
                        row[1].text = str(item.get("centroid_text", ""))
                        row[2].text = str(item.get("peak_vel_mm_yr", ""))
                        row[3].text = str(item.get("area_km2", ""))
                        row[4].text = str(item.get("notes") or "专家地图复核确认")
                    doc.save(report_path)

        res["confirmed_insar_landslides_appended"] = confirmed_count
        self.store.push_map_event(
            pdir.name,
            event_type="report_generated",
            message=f"已生成评估报告：{Path(res['report_path']).name}",
        )
        return res
