from __future__ import annotations

import json
import math
import shutil
import subprocess
import sys
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

import numpy as np
import rasterio
from PIL import Image
from rasterio.features import rasterize
from rasterio.warp import transform_bounds, transform_geom
from shapely.geometry import shape

from ..project_store import ProjectStore

# Ensure existing src/landslide_ai_agent package is importable.
_SRC_DIR = Path(__file__).resolve().parent.parent.parent / "src"
if str(_SRC_DIR) not in sys.path:
    sys.path.insert(0, str(_SRC_DIR))

from landslide_ai_agent.config import WorkflowConfig, discover_feature_availability
from landslide_ai_agent.report_document import generate_docx_report
from landslide_ai_agent.risk_brief import generate_brief_report
from landslide_ai_agent.workflow import run_analysis_workflow

# Five-level susceptibility color ramp (RGBA): very_low -> very_high
# Crisp uniform high alpha so the Web opacity slider linearly controls transparency without hiding low classes.
SUSCEPTIBILITY_RGBA = {
    1: (16, 185, 129, 218),   # 极低易发 - 翡翠绿
    2: (52, 211, 153, 224),   # 低易发 - 青绿
    3: (250, 204, 21, 232),   # 中易发 - 琥珀黄
    4: (249, 115, 22, 238),   # 高易发 - 亮橙红
    5: (244, 63, 94, 244),    # 极高易发 - 绯红
}

# Five-level regional risk (Hazard x Vulnerability) color ramp (RGBA)
RISK_RGBA = {
    1: (14, 165, 233, 218),   # 极低风险 - 天蓝
    2: (34, 197, 94, 224),    # 低风险 - 柔绿
    3: (250, 204, 21, 232),   # 中风险 - 琥珀黄
    4: (234, 88, 12, 238),    # 高风险 - 深橙
    5: (190, 18, 60, 244),    # 极高风险 - 警示深红
}

# Distinct qualitative palette for categorical factors (lithology, land_use, etc.)
CATEGORICAL_RGBA_PALETTE = [
    (100, 116, 139, 224),  # 0 - slate
    (16, 185, 129, 228),   # 1 - emerald
    (245, 158, 11, 228),   # 2 - amber
    (239, 68, 68, 228),    # 3 - coral/red
    (14, 165, 233, 228),   # 4 - sky
    (139, 92, 246, 228),   # 5 - violet
    (236, 72, 153, 228),   # 6 - pink
    (20, 184, 166, 228),   # 7 - teal
    (132, 204, 22, 228),   # 8 - lime
    (249, 115, 22, 228),   # 9 - orange
]


def _apply_color_ramp(
    rgba: np.ndarray,
    valid: np.ndarray,
    norm: np.ndarray,
    stops: list[tuple[float, tuple[int, int, int]]],
    *,
    alpha: int = 224,
) -> None:
    """Vectorized piecewise-linear RGB ramp applied across valid pixels."""
    if not np.any(valid):
        return
    t = np.clip(norm[valid], 0.0, 1.0)
    xs = np.array([s[0] for s in stops], dtype=np.float64)
    rs = np.array([s[1][0] for s in stops], dtype=np.float64)
    gs = np.array([s[1][1] for s in stops], dtype=np.float64)
    bs = np.array([s[1][2] for s in stops], dtype=np.float64)
    rgba[valid, 0] = np.interp(t, xs, rs).astype(np.uint8)
    rgba[valid, 1] = np.interp(t, xs, gs).astype(np.uint8)
    rgba[valid, 2] = np.interp(t, xs, bs).astype(np.uint8)
    rgba[valid, 3] = np.uint8(alpha)


def _rgb_hex(rgb: tuple[int, int, int]) -> str:
    return f"#{rgb[0]:02x}{rgb[1]:02x}{rgb[2]:02x}"

RISK_SCENARIOS: dict[str, dict[str, Any]] = {
    "normal": {"label": "常规工况（多年平均降雨）", "factor": 0.80, "desc": "基于多年平均降雨与常态地下水位条件"},
    "rain_20yr": {"label": "20年一遇强降雨工况", "factor": 0.94, "desc": "对应日降雨强度显著抬升的较强诱发情景"},
    "rain_50yr": {"label": "50年一遇暴雨工况", "factor": 1.08, "desc": "对应区域强暴雨诱发群发性滑坡的典型设防情景"},
    "rain_100yr": {"label": "100年一遇极端暴雨工况", "factor": 1.24, "desc": "对应极端特大暴雨与库水位耦合的不利工况"},
    "earthquake": {"label": "地震动叠加工况（VII–VIII度）", "factor": 1.15, "desc": "对应强震动加速度触发高陡斜坡失稳情景"},
}

RISK_CLASS_LABELS = {
    1: "极低风险",
    2: "低风险",
    3: "中风险",
    4: "高风险",
    5: "极高风险",
}


def convert_docx_to_pdf(docx_path: Path, out_dir: Path | None = None) -> Path:
    """Convert a DOCX file to PDF via headless LibreOffice (soffice) with mtime caching."""
    src = Path(docx_path).resolve()
    if not src.is_file():
        raise FileNotFoundError(f"DOCX 文件不存在：{src}")
    target_dir = (out_dir or src.parent).resolve()
    target_dir.mkdir(parents=True, exist_ok=True)
    pdf_path = target_dir / f"{src.stem}.pdf"
    if pdf_path.is_file() and pdf_path.stat().st_mtime >= src.stat().st_mtime and pdf_path.stat().st_size > 100:
        return pdf_path
    soffice = shutil.which("soffice") or shutil.which("libreoffice")
    if not soffice:
        raise RuntimeError("本机未安装 LibreOffice (soffice)，无法将 Word 转换为 PDF")
    res = subprocess.run(
        [soffice, "--headless", "--convert-to", "pdf", "--outdir", str(target_dir), str(src)],
        capture_output=True,
        text=True,
        timeout=120,
    )
    if res.returncode != 0 or not pdf_path.is_file():
        err = (res.stderr or res.stdout or "").strip()
        raise RuntimeError(f"LibreOffice 导出 PDF 失败：{err[:300]}")
    return pdf_path


def render_raster_to_overlay_png(
    raster_path: Path,
    out_png: Path,
    *,
    mode: str = "susceptibility",
    layer_id: str | None = None,
) -> dict[str, Any]:
    """Render a GeoTIFF into a crisp semantic RGBA PNG + WebP + WGS84 bounds for Web map overlay."""
    from ..spatial_stats.engine import CLASS_LABEL_MAPS

    out_png.parent.mkdir(parents=True, exist_ok=True)
    clean_id = (layer_id or out_png.stem).strip().lower()
    with rasterio.open(raster_path) as src:
        h, w = src.height, src.width
        nodata = src.nodata
        rgba = np.zeros((h, w, 4), dtype=np.uint8)

        # True-color 3+ band RGB raster (e.g., optical_rgb.tif)
        if mode == "rgb" and src.count >= 3:
            rgb_arr = src.read([1, 2, 3]).astype(np.float64)
            valid = np.all(np.isfinite(rgb_arr), axis=0)
            if nodata is not None and not np.isnan(nodata):
                valid &= np.any(rgb_arr != nodata, axis=0)
            valid &= np.any(rgb_arr > 0, axis=0)
            for ch in range(3):
                ch_vals = rgb_arr[ch][valid]
                if ch_vals.size:
                    lo = float(np.nanpercentile(ch_vals, 2))
                    hi = float(np.nanpercentile(ch_vals, 98))
                    if hi <= lo:
                        lo, hi = float(np.nanmin(ch_vals)), float(np.nanmax(ch_vals))
                    scaled = np.clip((rgb_arr[ch] - lo) / max(hi - lo, 1e-6), 0.0, 1.0) * 255.0
                    rgba[valid, ch] = scaled[valid].astype(np.uint8)
            rgba[valid, 3] = 255
            legend = [{"label": "真彩色光学影像", "color": "#0284c7"}]
        else:
            band = src.read(1).astype(np.float64)
            valid = np.isfinite(band)
            if nodata is not None and not np.isnan(nodata):
                valid &= band != nodata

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
            elif mode == "risk":
                cls_arr = np.round(band).astype(int)
                for code, color in RISK_RGBA.items():
                    mask = valid & (cls_arr == code)
                    rgba[mask] = color
                legend = [
                    {"code": 1, "label": "极低风险", "color": "#0ea5e9"},
                    {"code": 2, "label": "低风险", "color": "#22c55e"},
                    {"code": 3, "label": "中风险", "color": "#facc15"},
                    {"code": 4, "label": "高风险", "color": "#ea580c"},
                    {"code": 5, "label": "极高风险", "color": "#be123c"},
                ]
            elif mode == "landslide_mask":
                pos = valid & (band > 0.5)
                # Slight 1-px dilation on large rasters so sparse landslide patches remain crisp when downsampled
                if max(h, w) > 900 and np.any(pos):
                    dil = pos.copy()
                    dil[1:, :] |= pos[:-1, :]
                    dil[:-1, :] |= pos[1:, :]
                    dil[:, 1:] |= pos[:, :-1]
                    dil[:, :-1] |= pos[:, 1:]
                    halo = dil & ~pos
                    rgba[halo] = (255, 255, 255, 210)
                    rgba[pos] = (225, 29, 72, 248)
                else:
                    rgba[pos] = (225, 29, 72, 248)
                legend = [
                    {"code": 1, "label": "历史滑坡样本区", "color": "#e11d48"},
                ]
            elif mode == "categorical":
                cls_arr = np.round(band).astype(int)
                codes = sorted(int(c) for c in np.unique(cls_arr[valid]).tolist())[:10] if np.any(valid) else []
                lmap = CLASS_LABEL_MAPS.get(clean_id, {})
                legend = []
                for idx, code in enumerate(codes):
                    col = CATEGORICAL_RGBA_PALETTE[code % len(CATEGORICAL_RGBA_PALETTE)] if 0 <= code < len(CATEGORICAL_RGBA_PALETTE) else CATEGORICAL_RGBA_PALETTE[idx % len(CATEGORICAL_RGBA_PALETTE)]
                    rgba[valid & (cls_arr == code)] = col
                    lbl = lmap.get(code, f"类别 {code}")
                    short_lbl = lbl.split("（", 1)[0]
                    legend.append({"code": code, "label": short_lbl, "color": _rgb_hex((col[0], col[1], col[2]))})
            elif mode == "insar":
                v = band
                s_strong = valid & (v <= -22.0)
                s_mod = valid & (v > -22.0) & (v <= -8.0)
                s_mild = valid & (v > -8.0) & (v <= -3.0)
                stable = valid & (v > -3.0) & (v < 3.0)
                u_mild = valid & (v >= 3.0) & (v < 8.0)
                u_strong = valid & (v >= 8.0)

                t_st = np.clip((v[stable] + 3.0) / 6.0, 0.0, 1.0)
                rgba[stable, 0] = (20 + 18 * t_st).astype(np.uint8)
                rgba[stable, 1] = (176 + 26 * t_st).astype(np.uint8)
                rgba[stable, 2] = (158 + 30 * t_st).astype(np.uint8)
                rgba[stable, 3] = 152

                t_m = np.clip((-v[s_mild] - 3.0) / 5.0, 0.0, 1.0)
                rgba[s_mild, 0] = (120 + 125 * t_m).astype(np.uint8)
                rgba[s_mild, 1] = (212 - 22 * t_m).astype(np.uint8)
                rgba[s_mild, 2] = (72 - 44 * t_m).astype(np.uint8)
                rgba[s_mild, 3] = (182 + 34 * t_m).astype(np.uint8)

                t_md = np.clip((-v[s_mod] - 8.0) / 14.0, 0.0, 1.0)
                rgba[s_mod, 0] = (248 + 7 * t_md).astype(np.uint8)
                rgba[s_mod, 1] = (182 - 110 * t_md).astype(np.uint8)
                rgba[s_mod, 2] = (28 + 38 * t_md).astype(np.uint8)
                rgba[s_mod, 3] = (214 + 26 * t_md).astype(np.uint8)

                t_str = np.clip((-v[s_strong] - 22.0) / 25.0, 0.0, 1.0)
                rgba[s_strong, 0] = (244 + 11 * t_str).astype(np.uint8)
                rgba[s_strong, 1] = (63 - 45 * t_str).astype(np.uint8)
                rgba[s_strong, 2] = (94 + 48 * t_str).astype(np.uint8)
                rgba[s_strong, 3] = (238 + 14 * t_str).astype(np.uint8)

                t_um = np.clip((v[u_mild] - 3.0) / 5.0, 0.0, 1.0)
                rgba[u_mild, 0] = (46 + 10 * t_um).astype(np.uint8)
                rgba[u_mild, 1] = (196 - 12 * t_um).astype(np.uint8)
                rgba[u_mild, 2] = (224 + 24 * t_um).astype(np.uint8)
                rgba[u_mild, 3] = (176 + 34 * t_um).astype(np.uint8)

                t_us = np.clip((v[u_strong] - 8.0) / 12.0, 0.0, 1.0)
                rgba[u_strong, 0] = (38 - 10 * t_us).astype(np.uint8)
                rgba[u_strong, 1] = (165 - 40 * t_us).astype(np.uint8)
                rgba[u_strong, 2] = 248
                rgba[u_strong, 3] = (212 + 32 * t_us).astype(np.uint8)

                legend = [
                    {"label": "强沉降 (<-22 mm/yr)", "color": "#f43f5e"},
                    {"label": "中形变 (-8~-22)", "color": "#f97316"},
                    {"label": "基本稳定", "color": "#14b8a6"},
                    {"label": "抬升 (>+3 mm/yr)", "color": "#38bdf8"},
                ]
            elif mode == "probability":
                vmin = 0.0
                vmax = float(np.nanpercentile(band[valid], 99)) if np.any(valid) else 1.0
                vmax = max(vmax, 1.0) if vmax <= 1.05 else vmax
                norm = np.clip((band - vmin) / max(vmax - vmin, 1e-6), 0.0, 1.0)
                stops = [
                    (0.0, (16, 185, 129)),
                    (0.30, (132, 204, 22)),
                    (0.55, (250, 204, 21)),
                    (0.78, (249, 115, 22)),
                    (1.0, (225, 29, 72)),
                ]
                _apply_color_ramp(rgba, valid, norm, stops, alpha=228)
                legend = [
                    {"label": "低概率 (0.0)", "color": "#10b981"},
                    {"label": "中概率 (0.5)", "color": "#facc15"},
                    {"label": f"高概率 ({vmax:.2f})", "color": "#e11d48"},
                ]
            else:
                vmin = float(np.nanpercentile(band[valid], 2)) if np.any(valid) else 0.0
                vmax = float(np.nanpercentile(band[valid], 98)) if np.any(valid) else 1.0
                if vmax <= vmin:
                    vmin = float(np.nanmin(band[valid])) if np.any(valid) else 0.0
                    vmax = float(np.nanmax(band[valid])) if np.any(valid) else 1.0
                norm = np.clip((band - vmin) / max(vmax - vmin, 1e-6), 0.0, 1.0)
                ramps: dict[str, list[tuple[float, tuple[int, int, int]]]] = {
                    "elevation": [
                        (0.0, (21, 128, 61)),
                        (0.30, (132, 204, 22)),
                        (0.58, (234, 179, 8)),
                        (0.82, (180, 83, 9)),
                        (1.0, (245, 245, 244)),
                    ],
                    "slope": [
                        (0.0, (16, 185, 129)),
                        (0.38, (250, 204, 21)),
                        (0.72, (249, 115, 22)),
                        (1.0, (190, 18, 60)),
                    ],
                    "ndvi": [
                        (0.0, (180, 130, 70)),
                        (0.35, (190, 210, 80)),
                        (0.70, (34, 197, 94)),
                        (1.0, (6, 95, 70)),
                    ],
                    "hydrology": [
                        (0.0, (234, 218, 178)),
                        (0.38, (56, 189, 248)),
                        (0.75, (2, 132, 199)),
                        (1.0, (30, 58, 138)),
                    ],
                    "distance": [
                        (0.0, (225, 29, 72)),
                        (0.30, (249, 115, 22)),
                        (0.65, (250, 204, 21)),
                        (1.0, (71, 85, 105)),
                    ],
                    "diverging": [
                        (0.0, (37, 99, 235)),
                        (0.50, (241, 245, 249)),
                        (1.0, (225, 29, 72)),
                    ],
                    "coherence": [
                        (0.0, (30, 41, 59)),
                        (0.50, (13, 148, 136)),
                        (1.0, (153, 246, 228)),
                    ],
                }
                stops = ramps.get(
                    mode,
                    [
                        (0.0, (20, 184, 166)),
                        (0.50, (250, 204, 21)),
                        (1.0, (249, 115, 22)),
                    ],
                )
                _apply_color_ramp(rgba, valid, norm, stops, alpha=220)
                mid = (vmin + vmax) / 2.0
                fmt = (lambda x: f"{x:.2f}") if abs(vmax - vmin) < 2.0 else (lambda x: f"{x:.0f}" if abs(vmax - vmin) > 50 else f"{x:.1f}")
                legend = [
                    {"label": f"低 ({fmt(vmin)})", "color": _rgb_hex(stops[0][1])},
                    {"label": f"中 ({fmt(mid)})", "color": _rgb_hex(stops[len(stops) // 2][1])},
                    {"label": f"高 ({fmt(vmax)})", "color": _rgb_hex(stops[-1][1])},
                ]

        img = Image.fromarray(rgba, mode="RGBA")
        # Optimize web display overlay dimensions (keeps source GeoTIFF exact):
        # - Upsample coarse rasters (<480px) so previews look sharp
        # - Downsample large real rasters (>1440px) so WebP drops from ~2MB -> ~150KB with retina sharpness
        is_discrete = mode in {"susceptibility", "risk", "categorical", "landslide_mask"}
        max_dim = max(w, h)
        cap_dim = 1440 if is_discrete else 1200
        if max_dim < 480:
            scale = min(4, max(2, 560 // max_dim))
            resampler = Image.Resampling.NEAREST if is_discrete else Image.Resampling.BICUBIC
            img = img.resize((w * scale, h * scale), resample=resampler)
        elif max_dim > cap_dim:
            ratio = float(cap_dim) / float(max_dim)
            nw = max(1, int(round(w * ratio)))
            nh = max(1, int(round(h * ratio)))
            resampler = Image.Resampling.NEAREST if is_discrete else Image.Resampling.LANCZOS
            img = img.resize((nw, nh), resample=resampler)
        if is_discrete:
            img.convert("P", palette=Image.Palette.ADAPTIVE, colors=32).save(out_png, optimize=True)
        else:
            img.save(out_png, optimize=True)
        out_webp = out_png.with_suffix(".webp")
        try:
            if is_discrete:
                img.save(out_webp, format="WEBP", lossless=True, method=6)
            else:
                img.save(out_webp, format="WEBP", quality=72, method=5)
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
            "overlay_v": 3,
            "png_path": str(out_png),
            "webp_path": str(out_webp) if out_webp and out_webp.is_file() else None,
            "version": version_ts,
            "source_raster": str(raster_path),
            "bounds_wgs84": bounds_wgs84,
            "width": w,
            "height": h,
            "display_width": img.width,
            "display_height": img.height,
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
        negative_buffer_m: float = 0.0,
        oversampling_method: str = "none",
        compare_models: list[str] | None = None,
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
            negative_buffer_m=float(negative_buffer_m or 0.0),
            oversampling_method=str(oversampling_method or "none"),
            result_policy=result_policy,
        )
        result = run_analysis_workflow(cfg)
        if compare_models and len(compare_models) >= 2:
            from landslide_ai_agent.analytics import run_multi_model_comparison

            result["multi_model_comparison"] = run_multi_model_comparison(
                output_root,
                model_ids=tuple(compare_models),
                oversampling_method=str(oversampling_method or "none"),
            )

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
            pdir / "outputs" / "risk_run" / f"{raster_name}.tif",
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

    def _read_aligned_raster(self, tif_path: Path, target_shape: tuple[int, int]) -> np.ndarray | None:
        if not tif_path.is_file():
            return None
        with rasterio.open(tif_path) as src:
            arr = src.read(
                1,
                out_shape=target_shape,
                resampling=rasterio.enums.Resampling.bilinear,
            ).astype(np.float64)
            if src.nodata is not None and not np.isnan(src.nodata):
                arr[arr == src.nodata] = np.nan
            return arr

    def run_risk_assessment(
        self,
        project_id: str | None = None,
        *,
        scenario: str = "rain_50yr",
        rainfall_weight: float = 0.28,
        insar_weight: float = 0.15,
        auto_run_susceptibility: bool = True,
    ) -> dict[str, Any]:
        """Compute Regional Geohazard Risk (Risk = Hazard x Vulnerability) under a triggering scenario."""
        pdir = self.store.project_dir(project_id)
        susc_root = pdir / "outputs" / "susceptibility_run"
        prob_tif = susc_root / "prediction" / "susceptibility_prob.tif"
        if not prob_tif.is_file():
            # Fallback lookup for any probability tif in prediction dir
            pred_dir = susc_root / "prediction"
            found = next(iter(sorted(pred_dir.glob("*prob*.tif"))), None) if pred_dir.is_dir() else None
            if found:
                prob_tif = found
            elif auto_run_susceptibility:
                self.run_susceptibility(pdir.name)
                prob_tif = susc_root / "prediction" / "susceptibility_prob.tif"
                if not prob_tif.is_file() and pred_dir.is_dir():
                    prob_tif = next(iter(sorted(pred_dir.glob("*prob*.tif"))), prob_tif)
        if not prob_tif.is_file():
            # Fallback to normalized susceptibility_class.tif if prob raster not present
            cls_tif = susc_root / "prediction" / "susceptibility_class.tif"
            if not cls_tif.is_file():
                raise FileNotFoundError("尚未生成易发性评价栅格，请先运行 risk_run_susceptibility")
            prob_tif = cls_tif

        sc_key = scenario if scenario in RISK_SCENARIOS else "rain_50yr"
        sc_meta = RISK_SCENARIOS[sc_key]
        sc_factor = float(sc_meta["factor"])

        with rasterio.open(prob_tif) as src:
            susc = src.read(1).astype(np.float64)
            profile = src.profile.copy()
            transform = src.transform
            crs = src.crs
            b = src.bounds
            wgs_bounds = (
                transform_bounds(crs, "EPSG:4326", b.left, b.bottom, b.right, b.top)
                if crs
                else (b.left, b.bottom, b.right, b.top)
            )
            nodata = src.nodata

        h, w = susc.shape
        valid = np.isfinite(susc)
        if nodata is not None and not np.isnan(nodata):
            valid &= susc != nodata
        if not np.any(valid):
            raise ValueError("易发性栅格中无有效像元")

        # Normalize susceptibility to [0, 1] relative to regional p98 so calibrated low-base-rate probabilities
        # preserve full spatial contrast while keeping scenario & exposure effects physically comparable
        s_max = float(np.nanmax(susc[valid]))
        if s_max > 1.05:
            susc = np.clip((susc - 1.0) / max(s_max - 1.0, 1.0), 0.0, 1.0)
        else:
            s_p98 = float(np.nanpercentile(susc[valid], 98))
            scale_ref = max(s_p98, 0.15)
            susc = np.clip(susc / scale_ref, 0.0, 1.0)

        rdir = pdir / "rasters"
        hazard_sources = ["calibrated_susceptibility"]

        # 1. Hazard (H): Susceptibility modulated by triggering rainfall scenario + active InSAR creep
        rain_arr = self._read_aligned_raster(rdir / "rainfall.tif", (h, w))
        if rain_arr is not None and np.any(np.isfinite(rain_arr)):
            r_valid = rain_arr[np.isfinite(rain_arr)]
            r_p5, r_p95 = float(np.percentile(r_valid, 5)), float(np.percentile(r_valid, 95))
            rain_norm = np.clip((np.nan_to_num(rain_arr, nan=float(np.mean(r_valid))) - r_p5) / max(r_p95 - r_p5, 1e-6), 0.0, 1.0)
            w_r = float(np.clip(rainfall_weight, 0.0, 0.5))
            trigger_mod = (1.0 - w_r) + w_r * (0.55 + 0.45 * rain_norm)
            hazard = np.clip(susc * trigger_mod * sc_factor, 0.0, 1.0)
            hazard_sources.append(f"rainfall_scenario:{sc_key}")
        else:
            hazard = np.clip(susc * sc_factor, 0.0, 1.0)
            hazard_sources.append(f"scenario_factor:{sc_key}")

        insar_arr = self._read_aligned_raster(rdir / "insar_los_vel.tif", (h, w))
        if insar_arr is not None and np.any(np.isfinite(insar_arr)):
            creep_norm = np.clip(np.abs(np.nan_to_num(insar_arr, nan=0.0)) / 40.0, 0.0, 1.0)
            w_i = float(np.clip(insar_weight, 0.0, 0.35))
            hazard = np.clip(hazard * (1.0 - w_i) + np.maximum(hazard, creep_norm) * w_i, 0.0, 1.0)
            hazard_sources.append("insar_active_deformation")

        # 2. Vulnerability / Exposure (V): uploaded exposure/vulnerability raster OR land_use + township population + buildings/roads
        vuln_sources: list[str] = []
        custom_vuln = None
        for cname in ("vulnerability", "exposure", "population"):
            cand = self._read_aligned_raster(rdir / f"{cname}.tif", (h, w))
            if cand is not None and np.any(np.isfinite(cand)):
                cv = cand[np.isfinite(cand)]
                p5, p95 = float(np.percentile(cv, 5)), float(np.percentile(cv, 95))
                custom_vuln = np.clip((np.nan_to_num(cand, nan=p5) - p5) / max(p95 - p5, 1e-6), 0.1, 1.0)
                vuln_sources.append(f"raster:{cname}.tif")
                break

        if custom_vuln is not None:
            vuln = custom_vuln
        else:
            vuln = np.full((h, w), 0.40, dtype=np.float64)
            lu_arr = self._read_aligned_raster(rdir / "land_use.tif", (h, w))
            if lu_arr is not None and np.any(np.isfinite(lu_arr)):
                lu = np.round(np.nan_to_num(lu_arr, nan=1.0)).astype(int)
                lu_v = np.full((h, w), 0.35, dtype=np.float64)
                lu_v[lu == 1] = 0.25   # 林地
                lu_v[lu == 2] = 0.62   # 耕地/柑橘园
                lu_v[lu == 3] = 1.00   # 建设用地/居民点
                lu_v[lu == 4] = 0.15   # 水体
                vuln = lu_v
                vuln_sources.append("land_use_exposure_weights")

            # Blend township population density if townships.geojson has population attribute
            tw_path = pdir / "vectors" / "townships.geojson"
            if tw_path.is_file():
                try:
                    tw_fc = json.loads(tw_path.read_text(encoding="utf-8"))
                    feats = tw_fc.get("features") or []
                    pops = [float((f.get("properties") or {}).get("population") or 0) for f in feats]
                    max_pop = max(pops) if pops else 0.0
                    if max_pop > 0:
                        shapes = []
                        for f, pop in zip(feats, pops):
                            g = f.get("geometry")
                            if not g:
                                continue
                            g_crs = transform_geom("EPSG:4326", crs, g) if crs and str(crs) != "EPSG:4326" else g
                            norm_p = 0.30 + 0.70 * (pop / max_pop)
                            shapes.append((g_crs, float(norm_p)))
                        if shapes:
                            pop_grid = rasterize(shapes, out_shape=(h, w), transform=transform, fill=0.40, dtype="float32")
                            vuln = np.clip(0.65 * vuln + 0.35 * pop_grid, 0.10, 1.0)
                            vuln_sources.append("townships_population_exposure")
                except Exception:
                    pass

            # Boost vulnerability where custom buildings/roads vectors exist
            for vname, boost in (("buildings", 0.30), ("roads", 0.18)):
                vp = pdir / "vectors" / f"{vname}.geojson"
                if vp.is_file():
                    try:
                        vfc = json.loads(vp.read_text(encoding="utf-8"))
                        vshapes = []
                        for f in vfc.get("features") or []:
                            g = f.get("geometry")
                            if not g:
                                continue
                            g_crs = transform_geom("EPSG:4326", crs, g) if crs and str(crs) != "EPSG:4326" else g
                            vshapes.append((g_crs, 1))
                        if vshapes:
                            mask_v = rasterize(vshapes, out_shape=(h, w), transform=transform, fill=0, all_touched=True, dtype="uint8")
                            vuln = np.clip(vuln + boost * (mask_v > 0), 0.10, 1.0)
                            vuln_sources.append(f"vector:{vname}.geojson")
                    except Exception:
                        pass

        # 3. Regional Risk Index R = H * (0.30 + 0.70 * V), classified into 5 standard risk grades
        risk_idx = np.where(valid, np.clip(hazard * (0.30 + 0.70 * vuln), 0.0, 1.0), np.nan)
        risk_cls = np.zeros((h, w), dtype=np.int16)
        r_valid = risk_idx[valid]
        bins = [0.15, 0.28, 0.42, 0.58]
        cls_vals = np.digitize(r_valid, bins) + 1
        risk_cls[valid] = cls_vals.astype(np.int16)

        risk_dir = pdir / "outputs" / "risk_run"
        risk_dir.mkdir(parents=True, exist_ok=True)
        for fname, arr, dt, nd in (
            ("hazard_index.tif", np.where(valid, hazard, -9999.0).astype(np.float32), "float32", -9999.0),
            ("vulnerability_index.tif", np.where(valid, vuln, -9999.0).astype(np.float32), "float32", -9999.0),
            ("risk_index.tif", np.where(valid, risk_idx, -9999.0).astype(np.float32), "float32", -9999.0),
            ("risk_class.tif", np.where(valid, risk_cls, 0).astype(np.int16), "int16", 0),
        ):
            out_prof = profile.copy()
            out_prof.update(dtype=dt, count=1, nodata=nd)
            with rasterio.open(risk_dir / fname, "w", **out_prof) as dst:
                dst.write(arr, 1)

        # Compute pixel area in km²
        lat0 = math.radians((wgs_bounds[1] + wgs_bounds[3]) / 2.0)
        dx_km = abs((wgs_bounds[2] - wgs_bounds[0]) / w) * 111.320 * math.cos(lat0)
        dy_km = abs((wgs_bounds[3] - wgs_bounds[1]) / h) * 110.574
        px_km2 = dx_km * dy_km
        total_valid = int(np.sum(valid))
        total_area_km2 = round(total_valid * px_km2, 4)

        class_stats = []
        for code in range(1, 6):
            cnt = int(np.sum(valid & (risk_cls == code)))
            class_stats.append({
                "level": code,
                "label": RISK_CLASS_LABELS[code],
                "pixels": cnt,
                "area_km2": round(cnt * px_km2, 4),
                "ratio_pct": round(cnt * 100.0 / max(total_valid, 1), 2),
            })

        # Per-township risk & exposed population statistics
        township_stats = []
        tw_path = pdir / "vectors" / "townships.geojson"
        if tw_path.is_file():
            try:
                tw_fc = json.loads(tw_path.read_text(encoding="utf-8"))
                for feat in tw_fc.get("features") or []:
                    props = feat.get("properties") or {}
                    g = feat.get("geometry")
                    if not g:
                        continue
                    g_crs = transform_geom("EPSG:4326", crs, g) if crs and str(crs) != "EPSG:4326" else g
                    tw_mask = rasterize([(g_crs, 1)], out_shape=(h, w), transform=transform, fill=0, all_touched=True, dtype="uint8") > 0
                    m = valid & tw_mask
                    m_cnt = int(np.sum(m))
                    if m_cnt == 0:
                        continue
                    high_cnt = int(np.sum(m & (risk_cls >= 4)))
                    vhigh_cnt = int(np.sum(m & (risk_cls == 5)))
                    high_ratio = high_cnt / m_cnt
                    pop = int(props.get("population") or 0)
                    # Weight exposed population slightly toward high-vulnerability pixels
                    v_sum = float(np.sum(vuln[m]))
                    v_high_sum = float(np.sum(vuln[m & (risk_cls >= 4)]))
                    pop_ratio = (v_high_sum / v_sum) if v_sum > 0 else high_ratio
                    township_stats.append({
                        "name": str(props.get("name") or props.get("id") or "未命名单元"),
                        "area_km2": round(m_cnt * px_km2, 3),
                        "mean_hazard": round(float(np.mean(hazard[m])), 3),
                        "mean_vulnerability": round(float(np.mean(vuln[m])), 3),
                        "mean_risk_index": round(float(np.mean(risk_idx[m])), 3),
                        "high_and_very_high_area_km2": round(high_cnt * px_km2, 3),
                        "high_and_very_high_pct": round(high_ratio * 100.0, 2),
                        "very_high_pct": round(vhigh_cnt * 100.0 / m_cnt, 2),
                        "population_total": pop,
                        "estimated_high_risk_population": int(round(pop * pop_ratio)) if pop > 0 else None,
                    })
                township_stats.sort(key=lambda x: x["mean_risk_index"], reverse=True)
            except Exception:
                pass

        overlay_png = pdir / "outputs" / "overlays" / "risk_class.png"
        overlay_meta = render_raster_to_overlay_png(risk_dir / "risk_class.tif", overlay_png, mode="risk")
        overlay_meta["web_url"] = f"/georisk/api/projects/{pdir.name}/overlay/risk_class.webp?v={overlay_meta['version']}"

        high_total_pct = round(sum(c["ratio_pct"] for c in class_stats if c["level"] >= 4), 2)
        summary = {
            "status": "success",
            "project_id": pdir.name,
            "generated_at": datetime.now(timezone.utc).isoformat(),
            "scenario": sc_key,
            "scenario_label": sc_meta["label"],
            "scenario_desc": sc_meta["desc"],
            "formula": "Risk = Hazard(Susceptibility × Trigger × InSAR) × (0.30 + 0.70 × Vulnerability)",
            "hazard_sources": hazard_sources,
            "vulnerability_sources": vuln_sources,
            "total_area_km2": total_area_km2,
            "mean_hazard": round(float(np.mean(hazard[valid])), 4),
            "mean_vulnerability": round(float(np.mean(vuln[valid])), 4),
            "mean_risk_index": round(float(np.mean(risk_idx[valid])), 4),
            "high_and_very_high_risk_pct": high_total_pct,
            "class_stats": class_stats,
            "township_risk_stats": township_stats,
            "overlay": overlay_meta,
            "overlay_web_url": overlay_meta["web_url"],
            "outputs": {
                "risk_class_tif": str(risk_dir / "risk_class.tif"),
                "risk_index_tif": str(risk_dir / "risk_index.tif"),
                "hazard_index_tif": str(risk_dir / "hazard_index.tif"),
                "vulnerability_index_tif": str(risk_dir / "vulnerability_index.tif"),
            },
        }
        (risk_dir / "risk_summary.json").write_text(json.dumps(summary, ensure_ascii=False, indent=2), encoding="utf-8")

        self.store.push_map_event(
            pdir.name,
            event_type="layer_published",
            bbox=overlay_meta["bounds_wgs84"],
            active_layers=["overlay:risk_class", "landslides", "townships"],
            message=f"区域风险评价完成（{sc_meta['label']}），高/极高风险占比 {high_total_pct:.1f}%",
        )
        return summary

    def generate_risk_brief(
        self,
        project_id: str | None = None,
        *,
        area_name: str | None = None,
        issuers: list[str] | None = None,
        export_pdf: bool = False,
    ) -> dict[str, Any]:
        """Wire existing src/landslide_ai_agent/risk_brief.py to generate township-level Word risk brief."""
        pdir = self.store.project_dir(project_id)
        output_root = pdir / "outputs" / "susceptibility_run"
        if not (output_root / "workflow_manifest.json").is_file():
            self.run_susceptibility(pdir.name)
        meta = self.store.get_project_meta(pdir.name)
        admin_geojson = pdir / "vectors" / "townships.geojson"
        resolved_area = area_name or meta.get("region") or meta.get("name") or pdir.name
        res = generate_brief_report(
            output_root,
            admin_boundary=admin_geojson if admin_geojson.is_file() else None,
            project_root=pdir,
            area_name=resolved_area,
            issuers=issuers,
        )
        # If risk_summary.json exists, also enrich the brief DOCX with scenario risk table
        risk_summary_path = pdir / "outputs" / "risk_run" / "risk_summary.json"
        if risk_summary_path.is_file():
            try:
                rsum = json.loads(risk_summary_path.read_text(encoding="utf-8"))
                from docx import Document
                doc = Document(res["report_path"])
                doc.add_heading(f"附：区域风险叠加核算（{rsum.get('scenario_label', '暴雨工况')}）", level=2)
                doc.add_paragraph(
                    f"结合承灾体易损性叠加分析，全区高与极高风险面积占比 {rsum.get('high_and_very_high_risk_pct', 0):.2f}%，"
                    f"平均风险指数 {rsum.get('mean_risk_index', 0):.3f}。"
                )
                tws = rsum.get("township_risk_stats") or []
                if tws:
                    tbl = doc.add_table(rows=1, cols=5)
                    for i, htxt in enumerate(["乡镇/单元", "面积(km²)", "平均风险指数", "高/极高风险占比", "估算高风险暴露人口"]):
                        tbl.rows[0].cells[i].text = htxt
                    for tw in tws:
                        row = tbl.add_row().cells
                        row[0].text = str(tw.get("name", ""))
                        row[1].text = f"{tw.get('area_km2', 0):.2f}"
                        row[2].text = f"{tw.get('mean_risk_index', 0):.3f}"
                        row[3].text = f"{tw.get('high_and_very_high_pct', 0):.1f}%"
                        pop_e = tw.get("estimated_high_risk_population")
                        row[4].text = f"{pop_e:,} 人" if pop_e is not None else "—"
                doc.save(res["report_path"])
                res["risk_assessment_appended"] = True
            except Exception:
                res["risk_assessment_appended"] = False

        if export_pdf:
            pdf_p = convert_docx_to_pdf(Path(res["report_path"]))
            res["pdf_path"] = str(pdf_p)
        self.store.push_map_event(
            pdir.name,
            event_type="report_generated",
            message=f"已生成乡镇风险简报：{Path(res['report_path']).name}",
        )
        return res

    def _load_confirmed_reviews(self, pdir: Path) -> list[dict[str, Any]]:
        db = getattr(self.store, "db", None)
        if db is not None:
            with db.connection() as conn:
                rows = conn.execute(
                    """
                    SELECT candidate_id, decision, notes, reviewer, reviewed_at,
                           centroid_text, peak_vel_mm_yr, area_km2
                    FROM landslide_reviews
                    WHERE project_id = %s AND decision = 'confirmed'
                    ORDER BY candidate_id ASC
                    """,
                    (pdir.name,),
                ).fetchall()
            if rows:
                return [dict(r) for r in rows]
        rev_json = pdir / "outputs" / "landslide_reviews.json"
        if not rev_json.is_file():
            return []
        try:
            revs = json.loads(rev_json.read_text(encoding="utf-8"))
            return [r for r in revs.values() if r.get("decision") == "confirmed"]
        except json.JSONDecodeError:
            return []

    def _build_custom_outline_report(
        self,
        pdir: Path,
        output_root: Path,
        outline_sections: list[str],
        *,
        title: str,
        custom_notes: str = "",
        include_risk_assessment: bool = True,
        include_confirmed_insar: bool = True,
    ) -> dict[str, Any]:
        from docx import Document
        from docx.shared import Inches

        meta = self.store.get_project_meta(pdir.name)
        eval_json = output_root / "reports" / "evaluation_summary.json"
        eval_data = json.loads(eval_json.read_text(encoding="utf-8")) if eval_json.is_file() else {}
        model0 = (eval_data.get("models") or [{}])[0]
        risk_json = pdir / "outputs" / "risk_run" / "risk_summary.json"
        risk_data = json.loads(risk_json.read_text(encoding="utf-8")) if (include_risk_assessment and risk_json.is_file()) else None
        confirmed_insar = self._load_confirmed_reviews(pdir) if include_confirmed_insar else []

        doc = Document()
        doc.add_heading(title, level=0)
        doc.add_paragraph(
            f"研究区：{meta.get('name', pdir.name)}（{meta.get('region', '')}）｜"
            f"生成时间：{datetime.now().strftime('%Y-%m-%d %H:%M')}｜坐标系：{meta.get('crs', 'EPSG:4326')}"
        )
        if custom_notes:
            doc.add_paragraph(f"定制编制说明：{custom_notes}")

        inserted_susc = False
        inserted_risk = False
        inserted_insar = False

        for idx, sec_raw in enumerate(outline_sections, start=1):
            sec = str(sec_raw).strip()
            if not sec:
                continue
            doc.add_heading(f"{idx}. {sec}", level=1)
            low = sec.lower()

            if any(k in low for k in ("概况", "背景", "研究区", "数据", "方法")):
                doc.add_paragraph(
                    f"本研究区为 {meta.get('name', pdir.name)}，区域范围 {meta.get('bounds_wgs84') or meta.get('bounds') or '见附图'}。"
                    f"模型采用空间分块交叉验证（5×5 空间块）与 Platt 概率校准，避免随机划分带来的空间自相关过拟合。"
                )
            elif any(k in low for k in ("易发", "精度", "模型", "验证")):
                inserted_susc = True
                auc = model0.get("roc_auc_mean")
                pr = model0.get("average_precision_mean")
                brier = model0.get("calibrated_brier_mean")
                doc.add_paragraph(
                    f"易发性建模空间交叉验证结果：ROC-AUC = {auc:.4f}，PR-AUC = {pr:.4f}，校准后 Brier Score = {brier:.4f}。"
                    if isinstance(auc, (int, float)) and isinstance(pr, (int, float)) and isinstance(brier, (int, float))
                    else "区域滑坡易发性建模已完成，分等级统计见下表。"
                )
                crows = model0.get("class_rows") or []
                if crows:
                    tbl = doc.add_table(rows=1, cols=3)
                    for i, htxt in enumerate(["易发性等级", "像元数", "面积占比"]):
                        tbl.rows[0].cells[i].text = htxt
                    for r in crows:
                        row = tbl.add_row().cells
                        row[0].text = str(r.get("易发性等级", ""))
                        row[1].text = str(r.get("像元数", ""))
                        row[2].text = str(r.get("面积占比_显示") or f"{r.get('面积占比_pct', 0):.2f}%")
                fig = output_root / "figures" / "04_roc_pr_curves.png"
                if fig.is_file():
                    doc.add_picture(str(fig), width=Inches(5.6))
            elif any(k in low for k in ("风险", "危险", "易损", "乡镇", "承灾")):
                inserted_risk = True
                if risk_data:
                    doc.add_paragraph(
                        f"在「{risk_data.get('scenario_label')}」下，基于 R = H × V 叠加计算：全区平均危险性指数 {risk_data.get('mean_hazard'):.3f}、"
                        f"平均易损性指数 {risk_data.get('mean_vulnerability'):.3f}、平均风险指数 {risk_data.get('mean_risk_index'):.3f}，"
                        f"高与极高风险区面积占比 {risk_data.get('high_and_very_high_risk_pct'):.2f}%。"
                    )
                    tws = risk_data.get("township_risk_stats") or []
                    if tws:
                        tbl = doc.add_table(rows=1, cols=5)
                        for i, htxt in enumerate(["乡镇/单元", "面积(km²)", "平均风险指数", "高/极高风险占比", "估算高风险人口"]):
                            tbl.rows[0].cells[i].text = htxt
                        for tw in tws:
                            row = tbl.add_row().cells
                            row[0].text = str(tw.get("name", ""))
                            row[1].text = f"{tw.get('area_km2', 0):.2f}"
                            row[2].text = f"{tw.get('mean_risk_index', 0):.3f}"
                            row[3].text = f"{tw.get('high_and_very_high_pct', 0):.1f}%"
                            pe = tw.get("estimated_high_risk_population")
                            row[4].text = f"{pe:,}" if pe is not None else "—"
                else:
                    doc.add_paragraph("尚未运行工况风险叠加模型，建议先调用 risk_run_assessment 计算危险性与承灾体易损性风险。")
            elif any(k in low for k in ("insar", "形变", "识别", "隐患", "复核")):
                inserted_insar = True
                if confirmed_insar:
                    doc.add_paragraph(f"经 InSAR 形变异常聚类与专家地图复核，共确认活动性滑坡隐患体 {len(confirmed_insar)} 处：")
                    tbl = doc.add_table(rows=1, cols=5)
                    for i, htxt in enumerate(["编号", "中心坐标", "峰值形变(mm/yr)", "面积(km²)", "复核备注"]):
                        tbl.rows[0].cells[i].text = htxt
                    for item in confirmed_insar:
                        row = tbl.add_row().cells
                        row[0].text = str(item.get("candidate_id", ""))
                        row[1].text = str(item.get("centroid_text", ""))
                        row[2].text = str(item.get("peak_vel_mm_yr", ""))
                        row[3].text = str(item.get("area_km2", ""))
                        row[4].text = str(item.get("notes") or "专家地图复核确认")
                else:
                    doc.add_paragraph("当前尚无已确认的 InSAR 活动性滑坡复核记录。")
            else:
                doc.add_paragraph(
                    "结合易发性与风险区划结果，建议对高与极高风险乡镇实施汛期加密巡查、雨量阈值联动预警及重点变形体 GNSS/裂缝计布设；"
                    "对 InSAR 已确认活动性滑坡开展工程地质详勘与排水削方治理方案比选。"
                )

        if include_risk_assessment and risk_data and not inserted_risk:
            doc.add_heading("附：区域风险叠加结果（Hazard × Vulnerability）", level=1)
            doc.add_paragraph(
                f"工况：{risk_data.get('scenario_label')}，高与极高风险区面积占比 {risk_data.get('high_and_very_high_risk_pct'):.2f}%。"
            )
        if include_confirmed_insar and confirmed_insar and not inserted_insar:
            doc.add_heading("附：InSAR 人工复核确认隐患清单", level=1)
            doc.add_paragraph(f"共确认活动性滑坡候选体 {len(confirmed_insar)} 处。")

        reports_dir = output_root / "reports"
        reports_dir.mkdir(parents=True, exist_ok=True)
        out_path = reports_dir / "地质灾害评价报告.docx"
        doc.save(out_path)
        return {
            "status": "success",
            "report_path": str(out_path),
            "custom_outline": True,
            "sections": outline_sections,
            "confirmed_insar_landslides_appended": len(confirmed_insar),
            "risk_assessment_appended": bool(risk_data),
        }

    def generate_report(
        self,
        project_id: str | None = None,
        *,
        include_confirmed_insar: bool = True,
        include_risk_assessment: bool = True,
        outline_sections: list[str] | None = None,
        custom_notes: str = "",
        title: str | None = None,
        export_pdf: bool = False,
    ) -> dict[str, Any]:
        pdir = self.store.project_dir(project_id)
        output_root = pdir / "outputs" / "susceptibility_run"
        if not (output_root / "workflow_manifest.json").is_file():
            raise FileNotFoundError(
                "尚未完成区域易发性评价，请先调用 risk_run_susceptibility 生成评估结果。"
            )

        if outline_sections:
            res = self._build_custom_outline_report(
                pdir,
                output_root,
                outline_sections,
                title=title or f"{self.store.get_project_meta(pdir.name).get('name', pdir.name)}地质灾害风险评价报告",
                custom_notes=custom_notes,
                include_risk_assessment=include_risk_assessment,
                include_confirmed_insar=include_confirmed_insar,
            )
        else:
            res = generate_docx_report(output_root)
            report_path = Path(res["report_path"])

            # Append Regional Risk Assessment (Hazard x Vulnerability) only if not already embedded natively
            risk_appended = res.get("report_mode") == "dual_risk"
            risk_json = pdir / "outputs" / "risk_run" / "risk_summary.json"
            if include_risk_assessment and risk_json.is_file() and not risk_appended:
                try:
                    rsum = json.loads(risk_json.read_text(encoding="utf-8"))
                    from docx import Document
                    doc = Document(str(report_path))
                    doc.add_heading(f"附：区域地质灾害风险评价（{rsum.get('scenario_label', '暴雨工况')}）", level=1)
                    doc.add_paragraph(
                        f"基于「危险性（Hazard）× 承灾体易损性（Vulnerability）」叠加模型核算（公式：{rsum.get('formula')}）："
                        f"全区总面积 {rsum.get('total_area_km2', 0):.2f} km²，平均危险性指数 {rsum.get('mean_hazard', 0):.3f}，"
                        f"平均易损性指数 {rsum.get('mean_vulnerability', 0):.3f}，高与极高风险区面积占比 {rsum.get('high_and_very_high_risk_pct', 0):.2f}%。"
                    )
                    cstats = rsum.get("class_stats") or []
                    if cstats:
                        tbl = doc.add_table(rows=1, cols=3)
                        for i, htxt in enumerate(["风险等级", "面积(km²)", "占比(%)"]):
                            tbl.rows[0].cells[i].text = htxt
                        for c in cstats:
                            row = tbl.add_row().cells
                            row[0].text = str(c.get("label", ""))
                            row[1].text = f"{c.get('area_km2', 0):.3f}"
                            row[2].text = f"{c.get('ratio_pct', 0):.2f}%"
                    tws = rsum.get("township_risk_stats") or []
                    if tws:
                        doc.add_heading("各乡镇风险与暴露人口排序", level=2)
                        tbl2 = doc.add_table(rows=1, cols=5)
                        for i, htxt in enumerate(["乡镇/单元", "面积(km²)", "平均风险指数", "高/极高风险占比", "估算高风险人口"]):
                            tbl2.rows[0].cells[i].text = htxt
                        for tw in tws:
                            row = tbl2.add_row().cells
                            row[0].text = str(tw.get("name", ""))
                            row[1].text = f"{tw.get('area_km2', 0):.2f}"
                            row[2].text = f"{tw.get('mean_risk_index', 0):.3f}"
                            row[3].text = f"{tw.get('high_and_very_high_pct', 0):.1f}%"
                            pe = tw.get("estimated_high_risk_population")
                            row[4].text = f"{pe:,} 人" if pe is not None else "—"
                    doc.save(report_path)
                    risk_appended = True
                except Exception:
                    risk_appended = False
            res["risk_assessment_appended"] = risk_appended

            # Optionally append confirmed InSAR landslide inventory summary into the generated DOCX
            confirmed_count = 0
            if include_confirmed_insar:
                confirmed = self._load_confirmed_reviews(pdir)
                confirmed_count = len(confirmed)
                if confirmed:
                    from docx import Document

                    doc = Document(str(report_path))
                    doc.add_heading("附：InSAR 形变与光学联合识别人工复核清单", level=1)
                    doc.add_paragraph(
                        f"本次基于 InSAR 形变异常聚类与光学影像判读，经专家地图复核确认活动性滑坡候选体共 {confirmed_count} 处："
                    )
                    tbl = doc.add_table(rows=1, cols=5)
                    hdr = tbl.rows[0].cells
                    for i, htitle in enumerate(["编号", "中心坐标", "峰值形变(mm/yr)", "面积(km²)", "专家复核备注"]):
                        hdr[i].text = htitle
                    for item in confirmed:
                        row = tbl.add_row().cells
                        row[0].text = str(item.get("candidate_id", ""))
                        row[1].text = str(item.get("centroid_text", ""))
                        row[2].text = str(item.get("peak_vel_mm_yr", ""))
                        row[3].text = str(item.get("area_km2", ""))
                        row[4].text = str(item.get("notes") or "专家地图复核确认")
                    doc.save(report_path)

            res["confirmed_insar_landslides_appended"] = confirmed_count

        if export_pdf:
            pdf_p = convert_docx_to_pdf(Path(res["report_path"]))
            res["pdf_path"] = str(pdf_p)

        self.store.push_map_event(
            pdir.name,
            event_type="report_generated",
            message=f"已生成评估报告：{Path(res['report_path']).name}",
        )
        return res
