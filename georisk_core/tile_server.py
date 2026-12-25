from __future__ import annotations

import json
import os
from pathlib import Path
from typing import Any

from fastapi import FastAPI, HTTPException, Query
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import FileResponse, JSONResponse
from pydantic import BaseModel

from .config import GeoRiskSettings
from .insar_detect import InSARLandslideEngine
from .kb import KBService
from .project_store import ProjectStore
from .risk_wrapper import RiskAssessmentWrapper
from .risk_wrapper.engine import render_raster_to_overlay_png
from .spatial_stats import SpatialStatsEngine


class ROIPayload(BaseModel):
    geojson: dict[str, Any]


class QuickStatsPayload(BaseModel):
    geojson: dict[str, Any] | None = None
    use_saved_roi: bool = False


class ReviewPayload(BaseModel):
    candidate_id: str
    decision: str
    notes: str = ""
    reviewer: str = "专家复核"


def create_app(settings: GeoRiskSettings | None = None) -> FastAPI:
    cfg = settings or GeoRiskSettings.from_env()
    cfg.ensure_dirs()
    store = ProjectStore(cfg)
    kb = KBService(cfg)
    stats = SpatialStatsEngine(store)
    risk = RiskAssessmentWrapper(store)
    insar = InSARLandslideEngine(cfg, store)

    app = FastAPI(title="GeoRisk-Agent Spatial & KB API", version="0.1.0")
    app.add_middleware(
        CORSMiddleware,
        allow_origins=["*"],
        allow_methods=["*"],
        allow_headers=["*"],
    )

    @app.get("/api/health")
    def health() -> dict[str, Any]:
        return {
            "status": "ok",
            "version": "0.1.0",
            "default_project": cfg.default_project,
            "projects": [p["project_id"] for p in store.list_projects()],
            "docling_enabled": bool(cfg.docling_url),
            "vlm_enabled": bool(cfg.vlm_api_key and cfg.vlm_base_url),
        }

    @app.get("/api/projects")
    def list_projects() -> dict[str, Any]:
        return {"default_project": cfg.default_project, "projects": store.list_projects()}

    @app.get("/api/projects/{project_id}/layers")
    def list_layers(project_id: str) -> dict[str, Any]:
        try:
            meta = store.get_project_meta(project_id)
            layers = stats.list_layers(project_id)
            layers["project"] = meta
            return layers
        except FileNotFoundError as exc:
            raise HTTPException(status_code=404, detail=str(exc)) from exc

    @app.get("/api/projects/{project_id}/geojson/{layer_id:path}")
    def get_geojson(project_id: str, layer_id: str) -> JSONResponse:
        pdir = store.project_dir(project_id)
        if layer_id.startswith("output:"):
            name = layer_id.split(":", 1)[1]
            target = pdir / "outputs" / f"{name}.geojson"
        else:
            target = pdir / "vectors" / f"{layer_id}.geojson"
        if not target.is_file():
            raise HTTPException(status_code=404, detail=f"矢量图层不存在：{layer_id}")
        data = json.loads(target.read_text(encoding="utf-8"))
        return JSONResponse(content=data)

    def _ensure_overlay(project_id: str, layer_id: str) -> tuple[dict[str, Any], Path, Path | None]:
        pdir = store.project_dir(project_id)
        clean = layer_id.split(":", 1)[1] if layer_id.startswith("overlay:") else layer_id
        ov_dir = pdir / "outputs" / "overlays"
        meta_path = ov_dir / f"{clean}.json"
        png_path = ov_dir / f"{clean}.png"
        webp_path = ov_dir / f"{clean}.webp"
        if not meta_path.is_file() or not png_path.is_file() or not webp_path.is_file():
            candidates = [
                pdir / "outputs" / "susceptibility_run" / "prediction" / f"{clean}.tif",
                pdir / "outputs" / "susceptibility_run" / "rasters" / f"{clean}.tif",
                pdir / "rasters" / f"{clean}.tif",
            ]
            src = next((c for c in candidates if c.is_file()), None)
            if src is None:
                raise HTTPException(status_code=404, detail=f"栅格图层不存在：{clean}")
            mode = (
                "susceptibility"
                if "susceptibility" in clean
                else "insar"
                if "insar" in clean
                else "terrain"
            )
            meta = render_raster_to_overlay_png(src, png_path, mode=mode)
        else:
            meta = json.loads(meta_path.read_text(encoding="utf-8"))
        ver = meta.get("version") or int(png_path.stat().st_mtime)
        meta["version"] = ver
        meta["png_url"] = f"/georisk/api/projects/{project_id}/overlay/{clean}.png?v={ver}"
        meta["webp_url"] = (
            f"/georisk/api/projects/{project_id}/overlay/{clean}.webp?v={ver}"
            if webp_path.is_file()
            else meta["png_url"]
        )
        return meta, png_path, (webp_path if webp_path.is_file() else None)

    @app.get("/api/projects/{project_id}/overlay/{layer_id}.webp")
    def get_overlay_webp(project_id: str, layer_id: str) -> FileResponse:
        _, png_path, webp_path = _ensure_overlay(project_id, layer_id)
        target = webp_path if webp_path and webp_path.is_file() else png_path
        mt = "image/webp" if target.suffix == ".webp" else "image/png"
        return FileResponse(
            target,
            media_type=mt,
            headers={"Cache-Control": "private, max-age=3600"},
        )

    @app.get("/api/projects/{project_id}/overlay/{layer_id}.png")
    def get_overlay_png(project_id: str, layer_id: str) -> FileResponse:
        _, png_path, _ = _ensure_overlay(project_id, layer_id)
        return FileResponse(
            png_path,
            media_type="image/png",
            headers={"Cache-Control": "private, max-age=3600"},
        )

    @app.get("/api/projects/{project_id}/overlay/{layer_id}")
    def get_overlay_meta(project_id: str, layer_id: str) -> dict[str, Any]:
        meta, _, _ = _ensure_overlay(project_id, layer_id)
        return meta

    @app.get("/api/projects/{project_id}/insar-grid")
    def get_insar_grid(project_id: str) -> JSONResponse:
        """Lightweight quantized InSAR LOS velocity grid (0.1 mm/yr units) for 60fps cursor readout."""
        import numpy as np
        import rasterio
        from rasterio.warp import transform_bounds

        pdir = store.project_dir(project_id)
        src_path = pdir / "rasters" / "insar_los_vel.tif"
        if not src_path.is_file():
            raise HTTPException(status_code=404, detail="InSAR 栅格不存在")
        with rasterio.open(src_path) as src:
            arr = src.read(1).astype(np.float64)
            h, w = arr.shape
            b = src.bounds
            wgs = (
                transform_bounds(src.crs, "EPSG:4326", b.left, b.bottom, b.right, b.top)
                if src.crs
                else (b.left, b.bottom, b.right, b.top)
            )
            vals = np.where(np.isfinite(arr), np.round(arr * 10.0), -32768).astype(np.int16).ravel().tolist()
        return JSONResponse(
            content={
                "bounds_wgs84": [round(float(x), 6) for x in wgs],
                "width": w,
                "height": h,
                "scale": 0.1,
                "nodata": -32768,
                "values": vals,
            },
            headers={"Cache-Control": "private, max-age=3600"},
        )

    @app.get("/api/projects/{project_id}/chips/{filename}")
    def get_candidate_chip(project_id: str, filename: str) -> FileResponse:
        pdir = store.project_dir(project_id)
        if "/" in filename or "\\" in filename or ".." in filename:
            raise HTTPException(status_code=400, detail="非法文件名")
        chip_path = pdir / "outputs" / "chips" / filename
        if not chip_path.is_file():
            raise HTTPException(status_code=404, detail="切片图像不存在")
        return FileResponse(chip_path, media_type="image/png")

    @app.get("/api/projects/{project_id}/candidates")
    def get_candidates(project_id: str) -> dict[str, Any]:
        pdir = store.project_dir(project_id)
        cand_path = pdir / "outputs" / "insar_candidates.geojson"
        if not cand_path.is_file():
            return {"type": "FeatureCollection", "features": []}
        return json.loads(cand_path.read_text(encoding="utf-8"))

    @app.post("/api/projects/{project_id}/review")
    def post_review(project_id: str, body: ReviewPayload) -> dict[str, Any]:
        try:
            return insar.submit_review(
                project_id,
                candidate_id=body.candidate_id,
                decision=body.decision,
                notes=body.notes,
                reviewer=body.reviewer,
            )
        except (FileNotFoundError, ValueError) as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from exc

    @app.get("/api/projects/{project_id}/roi")
    def get_roi(project_id: str) -> dict[str, Any]:
        saved = store.get_roi(project_id)
        return saved or {"saved_at": None, "geojson": None}

    @app.post("/api/projects/{project_id}/roi")
    def post_roi(project_id: str, body: ROIPayload) -> dict[str, Any]:
        return store.save_roi(project_id, body.geojson)

    @app.delete("/api/projects/{project_id}/roi")
    def delete_roi(project_id: str) -> dict[str, Any]:
        pdir = store.project_dir(project_id)
        roi_file = pdir / "outputs" / "current_roi.geojson"
        if roi_file.is_file():
            roi_file.unlink()
        return {"ok": True}

    @app.post("/api/projects/{project_id}/quick-stats")
    def quick_stats(project_id: str, body: QuickStatsPayload | None = None) -> dict[str, Any]:
        roi_geojson = body.geojson if body else None
        use_saved = bool(body.use_saved_roi) if body else False
        try:
            return stats.joint_stats(
                project_id,
                roi_geojson=roi_geojson,
                use_saved_map_roi=(use_saved and roi_geojson is None),
            )
        except Exception as exc:
            msg = str(exc)
            if "do not overlap raster" in msg:
                if roi_geojson is None and use_saved:
                    return stats.joint_stats(project_id, roi_geojson=None, use_saved_map_roi=False)
                raise HTTPException(
                    status_code=400,
                    detail="框选区域未与示范区栅格重叠，请在虚线研究区边界内重新框选。",
                ) from exc
            raise HTTPException(status_code=400, detail=msg) from exc

    @app.get("/api/projects/{project_id}/events")
    def get_events(project_id: str, since: int = Query(default=0)) -> dict[str, Any]:
        return {"events": store.get_map_events(project_id, since_seq=since)}

    @app.get("/api/kb/libraries")
    def kb_libraries() -> dict[str, Any]:
        return kb.kb_list()

    @app.get("/api/kb/search")
    def kb_search(kb_id: str, q: str, limit: int = 10) -> dict[str, Any]:
        try:
            return kb.kb_search(kb_id, q, limit=limit)
        except Exception as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from exc

    @app.get("/api/kb/file/{doc_id}")
    def kb_file(doc_id: str) -> FileResponse:
        meta = kb.store.get_document_by_id(doc_id)
        if not meta:
            raise HTTPException(status_code=404, detail="文档不存在")
        path = (cfg.kb_root / meta["kb_id"] / meta["rel_path"]).resolve()
        if not path.is_file():
            raise HTTPException(status_code=404, detail="原文件不存在")
        return FileResponse(path, filename=meta["filename"])

    def _find_latest_report(project_id: str) -> Path | None:
        pdir = store.project_dir(project_id)
        reports_dir = pdir / "outputs" / "susceptibility_run" / "reports"
        if not reports_dir.is_dir():
            return None
        preferred = reports_dir / "地质灾害评价报告.docx"
        if preferred.is_file():
            return preferred
        docx_files = sorted(reports_dir.glob("*.docx"), key=lambda p: p.stat().st_mtime, reverse=True)
        return docx_files[0] if docx_files else None

    @app.get("/api/projects/{project_id}/report-status")
    def report_status(project_id: str) -> dict[str, Any]:
        report_docx = _find_latest_report(project_id)
        return {
            "exists": report_docx is not None,
            "filename": report_docx.name if report_docx else None,
            "path": str(report_docx) if report_docx else None,
            "download_url": (
                f"/georisk/api/projects/{project_id}/report-download"
                if report_docx
                else None
            ),
        }

    @app.get("/api/projects/{project_id}/report-download")
    def report_download(project_id: str) -> FileResponse:
        report_docx = _find_latest_report(project_id)
        if report_docx is None:
            raise HTTPException(status_code=404, detail="尚未生成评估报告")
        return FileResponse(
            report_docx,
            filename=report_docx.name,
            media_type="application/vnd.openxmlformats-officedocument.wordprocessingml.document",
        )

    return app


def main() -> None:
    import uvicorn

    cfg = GeoRiskSettings.from_env()
    host = os.environ.get("GEORISK_TILE_HOST", cfg.tile_host)
    port = int(os.environ.get("GEORISK_TILE_PORT", str(cfg.tile_port)))
    uvicorn.run(create_app(cfg), host=host, port=port, log_level="warning")


if __name__ == "__main__":
    main()
