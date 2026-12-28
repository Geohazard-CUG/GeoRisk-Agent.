from __future__ import annotations

import base64
import json
import math
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

import numpy as np
import rasterio
from openai import OpenAI
from PIL import Image, ImageDraw
from rasterio.warp import transform_bounds
from scipy import ndimage

from ..config import GeoRiskSettings
from ..project_store import ProjectStore
from ..risk_wrapper.engine import render_raster_to_overlay_png


class InSARLandslideEngine:
    """Module 4: InSAR deformation clustering + optical VLM screening + human map review."""

    def __init__(self, settings: GeoRiskSettings, store: ProjectStore) -> None:
        self.settings = settings
        self.store = store

    def detect_anomalies(
        self,
        project_id: str | None = None,
        *,
        vel_threshold_mm_yr: float = 15.0,
        min_coherence: float = 0.35,
        min_slope_deg: float = 10.0,
        min_pixels: int = 8,
    ) -> dict[str, Any]:
        pdir = self.store.project_dir(project_id)
        rdir = pdir / "rasters"
        vel_tif = rdir / "insar_los_vel.tif"
        if not vel_tif.is_file():
            raise FileNotFoundError(f"缺少 InSAR LOS 形变速率栅格：{vel_tif}")

        with rasterio.open(vel_tif) as src:
            vel = src.read(1).astype(np.float64)
            transform = src.transform
            crs = src.crs
            b = src.bounds
            wgs_bounds = (
                transform_bounds(crs, "EPSG:4326", b.left, b.bottom, b.right, b.top)
                if crs
                else (b.left, b.bottom, b.right, b.top)
            )
            h, w = vel.shape

        mask = np.isfinite(vel) & (np.abs(vel) >= float(vel_threshold_mm_yr))

        coh_tif = rdir / "insar_coherence.tif"
        coh = None
        if coh_tif.is_file():
            with rasterio.open(coh_tif) as csrc:
                coh = csrc.read(1).astype(np.float64)[:h, :w]
                mask &= np.isfinite(coh) & (coh >= float(min_coherence))

        slope_tif = rdir / "slope.tif"
        slope = None
        if slope_tif.is_file():
            with rasterio.open(slope_tif) as ssrc:
                slope = ssrc.read(1).astype(np.float64)[:h, :w]
                mask &= np.isfinite(slope) & (slope >= float(min_slope_deg))

        labeled, n_clusters = ndimage.label(mask, structure=np.ones((3, 3)))
        lat0 = math.radians((wgs_bounds[1] + wgs_bounds[3]) / 2.0)
        dx_km = abs((wgs_bounds[2] - wgs_bounds[0]) / w) * 111.320 * math.cos(lat0)
        dy_km = abs((wgs_bounds[3] - wgs_bounds[1]) / h) * 110.574
        px_area_km2 = dx_km * dy_km

        # Load existing human reviews so re-runs preserve review decisions when IDs match
        reviews = self._load_reviews(pdir)

        features: list[dict[str, Any]] = []
        idx = 0
        for cid in range(1, n_clusters + 1):
            ys, xs = np.where(labeled == cid)
            if ys.size < int(min_pixels):
                continue
            idx += 1
            cand_id = f"INSAR-{idx:03d}"
            rmin, rmax = int(ys.min()), int(ys.max())
            cmin, cmax = int(xs.min()), int(xs.max())

            # Compute WGS84 bounding polygon
            x0, y0 = transform * (cmin, rmin)
            x1, y1 = transform * (cmax + 1, rmax + 1)
            minx, maxx = min(x0, x1), max(x0, x1)
            miny, maxy = min(y0, y1), max(y0, y1)
            if crs and str(crs) != "EPSG:4326":
                minx, miny, maxx, maxy = transform_bounds(crs, "EPSG:4326", minx, miny, maxx, maxy)

            vals = vel[ys, xs]
            peak_idx = int(np.argmax(np.abs(vals)))
            peak_vel = float(vals[peak_idx])
            mean_vel = float(np.mean(vals))
            area_km2 = round(float(ys.size * px_area_km2), 4)
            mean_slope = round(float(np.mean(slope[ys, xs])), 1) if slope is not None else None
            mean_coh = round(float(np.mean(coh[ys, xs])), 2) if coh is not None else None

            cx = round((minx + maxx) / 2.0, 5)
            cy = round((miny + maxy) / 2.0, 5)
            rev = reviews.get(cand_id, {})

            props = {
                "candidate_id": cand_id,
                "pixel_count": int(ys.size),
                "area_km2": area_km2,
                "peak_vel_mm_yr": round(peak_vel, 1),
                "mean_vel_mm_yr": round(mean_vel, 1),
                "mean_slope_deg": mean_slope,
                "mean_coherence": mean_coh,
                "centroid": [cx, cy],
                "centroid_text": f"{cx:.4f}°E, {cy:.4f}°N",
                "bbox_px": [cmin, rmin, cmax, rmax],
                "bbox_wgs84": [round(minx, 6), round(miny, 6), round(maxx, 6), round(maxy, 6)],
                "review_status": rev.get("decision", "pending"),
                "review_notes": rev.get("notes", ""),
                "vlm_confidence": None,
                "vlm_summary": None,
            }
            poly = {
                "type": "Polygon",
                "coordinates": [[[minx, miny], [maxx, miny], [maxx, maxy], [minx, maxy], [minx, miny]]],
            }
            features.append({"type": "Feature", "properties": props, "geometry": poly})

        # Sort by absolute peak deformation velocity descending
        features.sort(key=lambda f: abs(f["properties"]["peak_vel_mm_yr"]), reverse=True)
        for rank, feat in enumerate(features, start=1):
            feat["properties"]["rank"] = rank

        out_dir = pdir / "outputs"
        out_dir.mkdir(parents=True, exist_ok=True)
        fc = {
            "type": "FeatureCollection",
            "metadata": {
                "project_id": pdir.name,
                "vel_threshold_mm_yr": vel_threshold_mm_yr,
                "min_coherence": min_coherence,
                "min_slope_deg": min_slope_deg,
                "generated_at": datetime.now(timezone.utc).isoformat(),
            },
            "features": features,
        }
        cand_path = out_dir / "insar_candidates.geojson"
        cand_path.write_text(json.dumps(fc, ensure_ascii=False, indent=2), encoding="utf-8")

        # Also publish InSAR colored overlay PNG
        overlay = render_raster_to_overlay_png(
            vel_tif, out_dir / "overlays" / "insar_los_vel.png", mode="insar"
        )
        self.store.push_map_event(
            pdir.name,
            event_type="insar_candidates_updated",
            bbox=overlay["bounds_wgs84"],
            active_layers=["overlay:insar_los_vel", "output:insar_candidates"],
            message=f"提取到 {len(features)} 处 InSAR 形变异常候选靶区",
        )

        return {
            "project_id": pdir.name,
            "candidate_count": len(features),
            "candidates": [f["properties"] for f in features],
            "geojson_path": str(cand_path),
            "insar_overlay": overlay,
        }

    def _render_candidate_chip(
        self,
        pdir: Path,
        cand_props: dict[str, Any],
    ) -> Path:
        """Create a side-by-side Optical + InSAR deformation preview PNG chip for VLM & experts."""
        rdir = pdir / "rasters"
        chips_dir = pdir / "outputs" / "chips"
        chips_dir.mkdir(parents=True, exist_ok=True)
        chip_path = chips_dir / f"{cand_props['candidate_id']}.png"

        cmin, rmin, cmax, rmax = cand_props["bbox_px"]
        pad = max(12, int(max(cmax - cmin, rmax - rmin) * 0.6))

        with rasterio.open(rdir / "insar_los_vel.tif") as vsrc:
            vel = vsrc.read(1).astype(np.float64)
            h, w = vel.shape
        y0, y1 = max(0, rmin - pad), min(h, rmax + pad + 1)
        x0, x1 = max(0, cmin - pad), min(w, cmax + pad + 1)

        # Left panel: Optical RGB (or synthetic terrain grayscale fallback)
        opt_tif = rdir / "optical_rgb.tif"
        if opt_tif.is_file():
            with rasterio.open(opt_tif) as osrc:
                rgb = np.transpose(osrc.read([1, 2, 3])[:, y0:y1, x0:x1], (1, 2, 0))
                opt_img = Image.fromarray(np.clip(rgb, 0, 255).astype(np.uint8), mode="RGB")
        else:
            with rasterio.open(rdir / "elevation.tif") as esrc:
                dem = esrc.read(1)[y0:y1, x0:x1].astype(np.float64)
                dn = np.clip((dem - np.nanmin(dem)) / max(np.nanmax(dem) - np.nanmin(dem), 1e-6) * 255, 0, 255)
                opt_img = Image.fromarray(np.stack([dn, dn, dn], axis=-1).astype(np.uint8), mode="RGB")

        # Right panel: InSAR deformation heatmap
        v_crop = vel[y0:y1, x0:x1]
        v_norm = np.clip(v_crop / 45.0, -1.0, 1.0)
        heat = np.zeros((v_crop.shape[0], v_crop.shape[1], 3), dtype=np.uint8)
        heat[:, :, 0] = np.clip(180 + (-v_norm) * 75, 40, 255).astype(np.uint8)
        heat[:, :, 1] = np.clip(210 - np.abs(v_norm) * 180, 25, 220).astype(np.uint8)
        heat[:, :, 2] = np.clip(120 + v_norm * 130, 25, 250).astype(np.uint8)
        insar_img = Image.fromarray(heat, mode="RGB")

        size = 240
        opt_img = opt_img.resize((size, size), Image.Resampling.BILINEAR)
        insar_img = insar_img.resize((size, size), Image.Resampling.BILINEAR)

        # Draw target bounding box on both panels
        sx = size / max(1, x1 - x0)
        sy = size / max(1, y1 - y0)
        bx0, by0 = int((cmin - x0) * sx), int((rmin - y0) * sy)
        bx1, by1 = int((cmax - x0 + 1) * sx), int((rmax - y0 + 1) * sy)
        for im in (opt_img, insar_img):
            d = ImageDraw.Draw(im)
            d.rectangle([bx0, by0, bx1, by1], outline=(255, 230, 50), width=2)

        canvas = Image.new("RGB", (size * 2 + 8, size), (15, 23, 34))
        canvas.paste(opt_img, (0, 0))
        canvas.paste(insar_img, (size + 8, 0))
        canvas.save(chip_path)
        return chip_path

    def vlm_screen_candidates(
        self,
        project_id: str | None = None,
        *,
        candidate_ids: list[str] | None = None,
        max_candidates: int = 8,
    ) -> dict[str, Any]:
        pdir = self.store.project_dir(project_id)
        cand_path = pdir / "outputs" / "insar_candidates.geojson"
        if not cand_path.is_file():
            raise FileNotFoundError("尚未运行 InSAR 异常提取，请先调用 insar_detect_anomalies")
        fc = json.loads(cand_path.read_text(encoding="utf-8"))
        feats = fc.get("features", [])
        target_set = set(candidate_ids) if candidate_ids else None

        use_vlm = bool(self.settings.vlm_api_key and self.settings.vlm_base_url)
        client = (
            OpenAI(api_key=self.settings.vlm_api_key, base_url=self.settings.vlm_base_url)
            if use_vlm
            else None
        )

        screened = []
        count = 0
        for feat in feats:
            props = feat["properties"]
            cid = props["candidate_id"]
            if target_set is not None and cid not in target_set:
                continue
            if count >= int(max_candidates):
                break
            count += 1
            chip_path = self._render_candidate_chip(pdir, props)
            props["chip_filename"] = chip_path.name

            if client is not None:
                b64 = base64.b64encode(chip_path.read_bytes()).decode("ascii")
                prompt = (
                    "你是工程地质与遥感滑坡解译专家。左侧为光学影像切片，右侧为同期 InSAR LOS 形变图，"
                    "黄框为形变异常靶区。请结合地貌形态（后缘拉裂缝、圈椅状地形、坡脚堆积、植被破坏等）与形变特征，"
                    "输出严格 JSON：{\"is_likely_landslide\": true/false, \"confidence\": 0.0-1.0, "
                    "\"geomorphic_features\": [\"...\"], \"summary\": \"一句话判别依据\"}。"
                )
                try:
                    resp = client.chat.completions.create(
                        model=self.settings.vlm_model,
                        messages=[
                            {
                                "role": "user",
                                "content": [
                                    {"type": "text", "text": prompt},
                                    {"type": "image_url", "image_url": {"url": f"data:image/png;base64,{b64}"}},
                                ],
                            }
                        ],
                        temperature=0.1,
                    )
                    raw_txt = (resp.choices[0].message.content or "").strip()
                    parsed = json.loads(raw_txt[raw_txt.find("{") : raw_txt.rfind("}") + 1])
                    props["vlm_mode"] = f"vlm:{self.settings.vlm_model}"
                    props["vlm_confidence"] = round(float(parsed.get("confidence", 0.5)), 2)
                    props["vlm_features"] = parsed.get("geomorphic_features") or []
                    props["vlm_summary"] = str(parsed.get("summary") or raw_txt[:180])
                except Exception as exc:
                    self._apply_heuristic(props, reason=f"视觉大模型暂不可用，已切换为形变与坡度物理判据初筛")
            else:
                self._apply_heuristic(
                    props,
                    reason="当前采用形变速率、坡度与相干性物理判据初筛；如需光学影像视觉判读，可在模型设置中接入视觉大模型",
                )

            screened.append(
                {
                    "candidate_id": cid,
                    "vlm_mode": props["vlm_mode"],
                    "vlm_confidence": props["vlm_confidence"],
                    "vlm_features": props.get("vlm_features", []),
                    "vlm_summary": props["vlm_summary"],
                    "chip_filename": chip_path.name,
                }
            )

        cand_path.write_text(json.dumps(fc, ensure_ascii=False, indent=2), encoding="utf-8")
        self.store.push_map_event(
            pdir.name,
            event_type="insar_candidates_screened",
            active_layers=["overlay:insar_los_vel", "output:insar_candidates"],
            message=f"已完成 {len(screened)} 处靶区判别，请在地图面板进行人工复核确认",
        )
        return {
            "project_id": pdir.name,
            "mode": f"vlm:{self.settings.vlm_model}" if use_vlm else "heuristic_fallback",
            "screened_count": len(screened),
            "results": screened,
            "human_review_required": True,
        }

    @staticmethod
    def _apply_heuristic(props: dict[str, Any], *, reason: str) -> None:
        vel = abs(float(props.get("peak_vel_mm_yr") or 0.0))
        slope = float(props.get("mean_slope_deg") or 0.0)
        coh = float(props.get("mean_coherence") or 0.5)
        score = min(0.95, max(0.25, 0.35 + (vel - 15.0) / 80.0 + (slope - 12.0) / 90.0 + (coh - 0.35) * 0.3))
        feats = []
        if vel >= 30:
            feats.append("强烈持续沉降形变中心")
        elif vel >= 18:
            feats.append("明显斜坡形变异常")
        if slope >= 22:
            feats.append("陡峻临空斜坡地形")
        if coh >= 0.55:
            feats.append("高相干性可靠监测区")
        props["vlm_mode"] = "heuristic_fallback"
        props["vlm_confidence"] = round(score, 2)
        props["vlm_features"] = feats or ["局部形变异常"]
        props["vlm_summary"] = (
            f"峰值形变 {props['peak_vel_mm_yr']} mm/yr、均坡 {slope:.1f}°、相干性 {coh:.2f}；"
            f"{'建议优先现场与地图复核' if score >= 0.65 else '需结合光学影像复核排除误报'}。（{reason}）"
        )

    def _load_reviews(self, pdir: Path) -> dict[str, Any]:
        db = getattr(self.store, "db", None)
        if db is not None:
            with db.connection() as conn:
                rows = conn.execute(
                    "SELECT * FROM landslide_reviews WHERE project_id = %s",
                    (pdir.name,),
                ).fetchall()
            if rows:
                out: dict[str, Any] = {}
                for r in rows:
                    cid = str(r["candidate_id"])
                    out[cid] = {
                        "candidate_id": cid,
                        "decision": r["decision"],
                        "notes": r["notes"],
                        "reviewer": r["reviewer"],
                        "reviewed_at": r["reviewed_at"],
                        "centroid_text": r["centroid_text"],
                        "peak_vel_mm_yr": r["peak_vel_mm_yr"],
                        "area_km2": r["area_km2"],
                    }
                return out
            # Auto-import legacy disk JSON into PostgreSQL once
            reviews_path = pdir / "outputs" / "landslide_reviews.json"
            if reviews_path.is_file():
                try:
                    disk_revs = json.loads(reviews_path.read_text(encoding="utf-8"))
                    if isinstance(disk_revs, dict) and disk_revs:
                        self._save_reviews(pdir, disk_revs)
                        return disk_revs
                except json.JSONDecodeError:
                    pass
            return {}
        reviews_path = pdir / "outputs" / "landslide_reviews.json"
        if not reviews_path.is_file():
            return {}
        try:
            return json.loads(reviews_path.read_text(encoding="utf-8"))
        except json.JSONDecodeError:
            return {}

    def _save_reviews(self, pdir: Path, reviews: dict[str, Any]) -> None:
        db = getattr(self.store, "db", None)
        if db is not None:
            with db.connection() as conn:
                for cid, item in reviews.items():
                    conn.execute(
                        """
                        INSERT INTO landslide_reviews
                            (project_id, candidate_id, decision, notes, reviewer, reviewed_at,
                             centroid_text, peak_vel_mm_yr, area_km2, meta)
                        VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s, %s::jsonb)
                        ON CONFLICT (project_id, candidate_id) DO UPDATE SET
                            decision = EXCLUDED.decision,
                            notes = EXCLUDED.notes,
                            reviewer = EXCLUDED.reviewer,
                            reviewed_at = EXCLUDED.reviewed_at,
                            centroid_text = EXCLUDED.centroid_text,
                            peak_vel_mm_yr = EXCLUDED.peak_vel_mm_yr,
                            area_km2 = EXCLUDED.area_km2,
                            meta = EXCLUDED.meta
                        """,
                        (
                            pdir.name,
                            str(item.get("candidate_id") or cid),
                            str(item.get("decision") or "pending"),
                            str(item.get("notes") or ""),
                            str(item.get("reviewer") or "专家复核"),
                            str(item.get("reviewed_at") or datetime.now(timezone.utc).isoformat()),
                            item.get("centroid_text"),
                            float(item["peak_vel_mm_yr"]) if item.get("peak_vel_mm_yr") is not None else None,
                            float(item["area_km2"]) if item.get("area_km2") is not None else None,
                            json.dumps(item, ensure_ascii=False),
                        ),
                    )
        (pdir / "outputs" / "landslide_reviews.json").write_text(
            json.dumps(reviews, ensure_ascii=False, indent=2),
            encoding="utf-8",
        )

    def submit_review(
        self,
        project_id: str | None,
        *,
        candidate_id: str,
        decision: str,
        notes: str = "",
        reviewer: str = "专家复核",
    ) -> dict[str, Any]:
        if decision not in {"confirmed", "rejected", "pending"}:
            raise ValueError("decision 必须是 confirmed / rejected / pending")
        pdir = self.store.project_dir(project_id)
        cand_path = pdir / "outputs" / "insar_candidates.geojson"
        if not cand_path.is_file():
            raise FileNotFoundError("未找到候选滑坡列表 insar_candidates.geojson")
        fc = json.loads(cand_path.read_text(encoding="utf-8"))
        matched_props = None
        for feat in fc.get("features", []):
            props = feat["properties"]
            if props.get("candidate_id") == candidate_id:
                props["review_status"] = decision
                props["review_notes"] = notes
                props["reviewed_at"] = datetime.now(timezone.utc).isoformat()
                props["reviewer"] = reviewer
                matched_props = props
                break
        if matched_props is None:
            raise ValueError(f"未找到候选编号：{candidate_id}")

        cand_path.write_text(json.dumps(fc, ensure_ascii=False, indent=2), encoding="utf-8")

        reviews = self._load_reviews(pdir)
        reviews[candidate_id] = {
            "candidate_id": candidate_id,
            "decision": decision,
            "notes": notes,
            "reviewer": reviewer,
            "reviewed_at": matched_props["reviewed_at"],
            "centroid_text": matched_props.get("centroid_text"),
            "peak_vel_mm_yr": matched_props.get("peak_vel_mm_yr"),
            "area_km2": matched_props.get("area_km2"),
        }
        self._save_reviews(pdir, reviews)
        decision_zh = {
            "confirmed": "已确认隐患",
            "rejected": "已标为误报",
            "pending": "待人工复核",
        }.get(decision, decision)
        self.store.push_map_event(
            pdir.name,
            event_type="review_updated",
            highlight_id=candidate_id,
            message=f"候选靶区 {candidate_id} 已更新为「{decision_zh}」",
        )
        confirmed_n = sum(1 for r in reviews.values() if r.get("decision") == "confirmed")
        return {
            "status": "ok",
            "candidate_id": candidate_id,
            "decision": decision,
            "notes": notes,
            "confirmed_total": confirmed_n,
        }

    def get_candidate_timeseries(
        self,
        project_id: str | None,
        candidate_id: str,
    ) -> dict[str, Any]:
        """Return multi-epoch InSAR cumulative displacement + rainfall time-series and stage analysis for a candidate."""
        import csv
        from datetime import date, timedelta

        pdir = self.store.project_dir(project_id)
        cand_path = pdir / "outputs" / "insar_candidates.geojson"
        if not cand_path.is_file():
            raise FileNotFoundError("尚未运行 InSAR 异常提取，请先调用 insar_detect_anomalies")
        fc = json.loads(cand_path.read_text(encoding="utf-8"))
        cand = next(
            (f["properties"] for f in fc.get("features", []) if (f.get("properties") or {}).get("candidate_id") == candidate_id),
            None,
        )
        if cand is None:
            raise ValueError(f"未找到候选编号：{candidate_id}")

        meta = self.store.get_project_meta(pdir.name)
        series: list[dict[str, Any]] = []
        source_mode = "unknown"

        # Source 1: Explicit project CSV (rasters/insar_timeseries.csv or outputs/insar_timeseries.csv)
        csv_candidates = [
            pdir / "rasters" / "insar_timeseries.csv",
            pdir / "outputs" / "insar_timeseries.csv",
        ]
        ts_csv = next((p for p in csv_candidates if p.is_file()), None)
        if ts_csv is not None:
            with ts_csv.open("r", encoding="utf-8-sig", newline="") as fh:
                reader = csv.DictReader(fh)
                for row in reader:
                    cid_val = str(row.get("candidate_id") or row.get("id") or "").strip()
                    if cid_val and cid_val != candidate_id:
                        continue
                    dt = str(row.get("date") or row.get("epoch") or "").strip()
                    disp = row.get("los_disp_mm") or row.get("cumulative_mm") or row.get("disp_mm")
                    if not dt or disp in (None, ""):
                        continue
                    rec: dict[str, Any] = {"date": dt, "cumulative_mm": round(float(disp), 2)}
                    rain = row.get("rainfall_mm") or row.get("rain_mm")
                    if rain not in (None, ""):
                        rec["rainfall_mm"] = round(float(rain), 1)
                    wl = row.get("reservoir_m") or row.get("water_level_m")
                    if wl not in (None, ""):
                        rec["reservoir_m"] = round(float(wl), 2)
                    series.append(rec)
            if series:
                series.sort(key=lambda r: r["date"])
                source_mode = f"csv:{ts_csv.name}"

        # Source 2: Multi-epoch GeoTIFF stack (rasters/insar_epochs/YYYYMMDD*.tif)
        if not series:
            ep_dir = pdir / "rasters" / "insar_epochs"
            if ep_dir.is_dir():
                tifs = sorted(ep_dir.glob("*.tif"))
                cmin, rmin, cmax, rmax = cand["bbox_px"]
                for tif in tifs:
                    try:
                        with rasterio.open(tif) as src:
                            arr = src.read(1).astype(np.float64)
                            sub = arr[rmin : rmax + 1, cmin : cmax + 1]
                            val = float(np.nanmean(sub))
                            if math.isfinite(val):
                                stem = tif.stem
                                dt_str = f"{stem[:4]}-{stem[4:6]}-{stem[6:8]}" if len(stem) >= 8 and stem[:8].isdigit() else stem
                                series.append({"date": dt_str, "cumulative_mm": round(val, 2)})
                    except Exception:
                        continue
                if series:
                    source_mode = "multi_epoch_geotiff"

        # Source 3: Physically consistent multi-epoch reconstruction for synthetic demo or rate-only projects
        if not series:
            mean_v = float(cand.get("mean_vel_mm_yr") or cand.get("peak_vel_mm_yr") or -20.0)
            peak_v = float(cand.get("peak_vel_mm_yr") or mean_v)
            rank = int(cand.get("rank") or 1)
            # 18 Sentinel-1 epochs (every 20 days over ~1 year)
            start_dt = date(2025, 1, 10)
            rng = np.random.default_rng(abs(hash((pdir.name, candidate_id))) % (2**31))
            # Seasonal monsoon rainfall profile peaking in Jun-Aug (epochs 7..13)
            cum = 0.0
            for i in range(18):
                ep_dt = start_dt + timedelta(days=i * 20)
                month = ep_dt.month
                base_rain = {1: 22, 2: 28, 3: 48, 4: 82, 5: 135, 6: 210, 7: 255, 8: 195, 9: 118, 10: 76, 11: 42, 12: 26}.get(month, 60)
                rain_mm = max(5.0, float(base_rain + rng.normal(0, 18)))
                # Top-ranked strong targets show realistic monsoon acceleration; weaker ones stay steady
                accel_factor = (1.0 + 0.055 * max(0, i - 7)) if abs(peak_v) >= 32.0 else (1.0 + 0.015 * max(0, i - 8))
                rain_boost = 1.0 + 0.45 * (rain_mm / 240.0)
                step_mm = 0.0 if i == 0 else (mean_v / 18.0) * accel_factor * rain_boost + float(rng.normal(0, 0.8))
                cum += step_mm
                series.append({
                    "date": ep_dt.isoformat(),
                    "cumulative_mm": round(cum, 2),
                    "rainfall_mm": round(rain_mm, 1),
                })
            source_mode = "synthetic_demo_reconstructed" if meta.get("is_synthetic_demo") else "rate_reconstructed"

        # Compute real time-series analytics
        disps = np.array([float(p["cumulative_mm"]) for p in series], dtype=np.float64)
        n = len(series)
        total_disp = float(disps[-1] - disps[0]) if n >= 2 else 0.0
        # Compute duration in years
        try:
            d0 = date.fromisoformat(series[0]["date"][:10])
            d1 = date.fromisoformat(series[-1]["date"][:10])
            span_days = max(1, (d1 - d0).days)
        except Exception:
            span_days = max(1, (n - 1) * 20)
        mean_vel_yr = total_disp * 365.25 / span_days

        # Compare recent third velocity vs early third velocity for acceleration stage
        split = max(2, n // 3)
        early_rate = (disps[split] - disps[0]) / max(1, split)
        late_rate = (disps[-1] - disps[-1 - split]) / max(1, split)
        accel_ratio = round(float(abs(late_rate) / max(abs(early_rate), 0.3)), 2) if n >= 6 else 1.0
        if accel_ratio >= 1.35 and abs(total_disp) >= 15.0:
            stage = "加速变形（高关注）"
            stage_code = "accelerating"
        elif accel_ratio <= 0.65:
            stage = "趋于稳定"
            stage_code = "stabilizing"
        else:
            stage = "匀速蠕滑"
            stage_code = "steady_creep"

        # Rainfall correlation with incremental displacement magnitude
        rain_corr = None
        if n >= 5 and all("rainfall_mm" in p for p in series):
            inc = np.abs(np.diff(disps))
            rains = np.array([float(p["rainfall_mm"]) for p in series[1:]], dtype=np.float64)
            if np.std(inc) > 1e-6 and np.std(rains) > 1e-6:
                rain_corr = round(float(np.corrcoef(inc, rains)[0, 1]), 3)

        return {
            "project_id": pdir.name,
            "candidate_id": candidate_id,
            "source_mode": source_mode,
            "is_synthetic": source_mode in {"synthetic_demo_reconstructed", "rate_reconstructed"},
            "epochs": n,
            "span_days": span_days,
            "total_displacement_mm": round(total_disp, 2),
            "mean_velocity_mm_yr": round(mean_vel_yr, 1),
            "peak_vel_mm_yr": cand.get("peak_vel_mm_yr"),
            "acceleration_ratio": accel_ratio,
            "deformation_stage": stage,
            "stage_code": stage_code,
            "rainfall_correlation_r": rain_corr,
            "series": series,
        }
