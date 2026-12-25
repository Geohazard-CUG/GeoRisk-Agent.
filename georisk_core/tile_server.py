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


class KBUploadPayload(BaseModel):
    kb_id: str
    filename: str
    content_base64: str
    subdir: str = ""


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

    @app.get("/api/kb/documents")
    def kb_documents(kb_id: str | None = None) -> dict[str, Any]:
        kb.sync(kb_id)
        libs = [kb_id] if kb_id else ["standards", "projects", "general"]
        docs: list[dict[str, Any]] = []
        for lib in libs:
            try:
                for d in kb.store.list_documents_in_kb(lib):
                    docs.append({**d, "kb_id": lib})
            except Exception:
                continue
        return {"documents": docs}

    @app.get("/api/kb/documents/{doc_id}")
    def kb_read_document(doc_id: str, start_page: int | None = None) -> dict[str, Any]:
        try:
            return kb.kb_read(doc_id, start_page=start_page, max_chars=30_000)
        except Exception as exc:
            raise HTTPException(status_code=404, detail=str(exc)) from exc

    @app.post("/api/kb/upload")
    def kb_upload(body: KBUploadPayload) -> dict[str, Any]:
        import base64
        if body.kb_id not in {"standards", "projects", "general"}:
            raise HTTPException(status_code=400, detail="未知知识库分区")
        clean_name = Path(body.filename).name.strip()
        if not clean_name or clean_name in {".", ".."} or "/" in clean_name or "\\" in clean_name:
            raise HTTPException(status_code=400, detail="文件名非法")
        raw_bytes = base64.b64decode(body.content_base64, validate=False)
        if len(raw_bytes) > 25 * 1024 * 1024:
            raise HTTPException(status_code=400, detail="单文件不能超过 25 MB")
        root = (cfg.kb_root / body.kb_id).resolve()
        sub = body.subdir.strip().strip("/")
        dest_dir = (root / sub).resolve() if sub else root
        if not str(dest_dir).startswith(str(root)):
            raise HTTPException(status_code=400, detail="非法目录")
        dest_dir.mkdir(parents=True, exist_ok=True)
        dest_file = dest_dir / clean_name
        dest_file.write_bytes(raw_bytes)
        sync_res = kb.sync(body.kb_id)
        rel = dest_file.relative_to(root).as_posix()
        meta = kb.store.get_document_meta(body.kb_id, rel)
        return {"ok": True, "document": meta, "sync": sync_res.get(body.kb_id, {})}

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

    @app.get("/api/projects/{project_id}/figures/{filename}")
    def get_project_figure(project_id: str, filename: str) -> FileResponse:
        if "/" in filename or "\\" in filename or ".." in filename:
            raise HTTPException(status_code=400, detail="非法文件名")
        pdir = store.project_dir(project_id)
        fig = pdir / "outputs" / "susceptibility_run" / "figures" / filename
        if not fig.is_file():
            raise HTTPException(status_code=404, detail="图表不存在")
        return FileResponse(fig, media_type="image/png", headers={"Cache-Control": "private, max-age=3600"})

    @app.get("/api/projects/{project_id}/report-preview")
    def report_preview(project_id: str) -> dict[str, Any]:
        pdir = store.project_dir(project_id)
        report_docx = _find_latest_report(project_id)
        blocks: list[dict[str, Any]] = []
        if report_docx is not None:
            try:
                from docx import Document
                from docx.oxml.table import CT_Tbl
                from docx.oxml.text.paragraph import CT_P
                from docx.table import Table
                from docx.text.paragraph import Paragraph

                doc = Document(str(report_docx))
                for child in doc.element.body.iterchildren():
                    if isinstance(child, CT_P):
                        para = Paragraph(child, doc)
                        txt = para.text.strip()
                        if not txt:
                            continue
                        style_name = (para.style.name or "").lower() if para.style else ""
                        if "heading 1" in style_name or "title" in style_name:
                            blocks.append({"type": "h1", "text": txt})
                        elif "heading 2" in style_name or "heading 3" in style_name:
                            blocks.append({"type": "h2", "text": txt})
                        else:
                            blocks.append({"type": "p", "text": txt})
                    elif isinstance(child, CT_Tbl):
                        tbl = Table(child, doc)
                        rows = []
                        for row in tbl.rows:
                            rows.append([cell.text.strip() for cell in row.cells])
                        if rows:
                            blocks.append({"type": "table", "rows": rows[:40]})
                    if len(blocks) >= 120:
                        break
            except Exception as exc:
                blocks = [{"type": "p", "text": f"报告在线解析失败（可直接下载原文件查看）：{exc}"}]

        eval_path = pdir / "outputs" / "susceptibility_run" / "reports" / "evaluation_summary.json"
        evaluation = json.loads(eval_path.read_text(encoding="utf-8")) if eval_path.is_file() else None

        fig_dir = pdir / "outputs" / "susceptibility_run" / "figures"
        figures = []
        if fig_dir.is_dir():
            label_map = {
                "04_roc_pr_curves.png": "ROC / PR 验证曲线",
                "03_feature_importance.png": "致灾因子重要性排序",
                "02_class_fractions.png": "五级易发性面积占比",
                "01_validation_calibration.png": "概率校准与验证诊断",
            }
            for fn in ("04_roc_pr_curves.png", "03_feature_importance.png", "02_class_fractions.png", "01_validation_calibration.png"):
                fp = fig_dir / fn
                if fp.is_file():
                    figures.append({
                        "filename": fn,
                        "label": label_map.get(fn, fn),
                        "url": f"/georisk/api/projects/{project_id}/figures/{fn}?v={int(fp.stat().st_mtime)}",
                    })

        return {
            "exists": report_docx is not None,
            "filename": report_docx.name if report_docx else None,
            "updated_at": int(report_docx.stat().st_mtime) if report_docx else None,
            "download_url": f"/georisk/api/projects/{project_id}/report-download" if report_docx else None,
            "blocks": blocks,
            "evaluation": evaluation,
            "figures": figures,
        }

    @app.get("/api/projects/{project_id}/deliverables")
    def project_deliverables(project_id: str) -> dict[str, Any]:
        pdir = store.project_dir(project_id)
        items: list[dict[str, Any]] = []
        report_docx = _find_latest_report(project_id)
        if report_docx is not None:
            items.append({
                "id": "report_docx",
                "name": report_docx.name,
                "kind": "report",
                "kind_label": "评估报告",
                "summary": f"Word 评价报告（{round(report_docx.stat().st_size / 1024)} KB）",
                "updated_at": int(report_docx.stat().st_mtime),
                "download_url": f"/georisk/api/projects/{project_id}/report-download",
                "action": "report",
            })
        cand_path = pdir / "outputs" / "insar_candidates.geojson"
        if cand_path.is_file():
            fc = json.loads(cand_path.read_text(encoding="utf-8"))
            feats = fc.get("features", [])
            conf = sum(1 for f in feats if (f.get("properties") or {}).get("review_status") == "confirmed")
            pend = sum(1 for f in feats if (f.get("properties") or {}).get("review_status", "pending") == "pending")
            items.append({
                "id": "insar_candidates",
                "name": "InSAR 活动滑坡复核台账.geojson",
                "kind": "inventory",
                "kind_label": "隐患台账",
                "summary": f"共 {len(feats)} 处候选靶区（已确认 {conf} 处 · 待复核 {pend} 处）",
                "updated_at": int(cand_path.stat().st_mtime),
                "download_url": f"/georisk/api/projects/{project_id}/geojson/output%3Ainsar_candidates",
                "action": "dossier",
            })
        stats_path = pdir / "outputs" / "last_stats_roi.geojson"
        if stats_path.is_file():
            items.append({
                "id": "last_stats_roi",
                "name": "多 GIS 联合空间统计区.geojson",
                "kind": "inventory",
                "kind_label": "空间统计",
                "summary": "最近一次多图层联合空间统计边界与汇总结果",
                "updated_at": int(stats_path.stat().st_mtime),
                "download_url": f"/georisk/api/projects/{project_id}/geojson/output%3Alast_stats_roi",
                "action": "stats",
            })
        ov_dir = pdir / "outputs" / "overlays"
        if ov_dir.is_dir():
            ov_names = sorted(p.stem for p in ov_dir.glob("*.png"))
            if ov_names:
                latest_ts = max(int(p.stat().st_mtime) for p in ov_dir.glob("*.png"))
                items.append({
                    "id": "spatial_overlays",
                    "name": "专题空间栅格图层组",
                    "kind": "layer",
                    "kind_label": "专题图层",
                    "summary": "已发布图层：" + " / ".join(ov_names),
                    "updated_at": latest_ts,
                    "download_url": None,
                    "action": "map",
                })
        return {"project_id": project_id, "deliverables": items}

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
