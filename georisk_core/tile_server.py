from __future__ import annotations

import asyncio
import hashlib
import json
import os
import shutil
import time
from pathlib import Path
from typing import Any

from fastapi import FastAPI, HTTPException, Query, Request
from fastapi.middleware.cors import CORSMiddleware
from fastapi.middleware.gzip import GZipMiddleware
from fastapi.responses import FileResponse, JSONResponse, Response
from pydantic import BaseModel

from .config import GeoRiskSettings
from .deliverables import DeliverablesService, FIGURE_LABELS, parse_docx_blocks
from .insar_detect import InSARLandslideEngine
from .kb import KBService
from .kb.service import PUBLIC_LIBRARIES, is_public_kb, parse_project_kb_id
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
    reviewer: str = ""


class KBUploadPayload(BaseModel):
    kb_id: str
    filename: str
    content_base64: str
    subdir: str = ""


class CreateProjectPayload(BaseModel):
    name: str
    project_id: str | None = None
    slug: str | None = None
    region: str = ""
    description: str = ""


class UpdateProjectPayload(BaseModel):
    name: str | None = None
    slug: str | None = None
    region: str | None = None
    description: str | None = None


class ActiveProjectPayload(BaseModel):
    project_id: str


class ProjectMemberPayload(BaseModel):
    username: str
    role: str = "editor"


class DeclareArtifactPayload(BaseModel):
    title: str
    kind: str | None = None
    filename: str | None = None
    content_text: str | None = None
    content_base64: str | None = None
    source_key: str | None = None
    description: str = ""
    note: str = "初稿生成"
    session_id: str | None = None
    session_title: str | None = None


class ReviseArtifactPayload(BaseModel):
    title: str | None = None
    filename: str | None = None
    content_text: str | None = None
    content_base64: str | None = None
    source_key: str | None = None
    description: str | None = None
    note: str = "内容修订"
    session_id: str | None = None


class RenameArtifactPayload(BaseModel):
    title: str | None = None
    description: str | None = None


def _actor_name(request: Request, fallback: str = "") -> str:
    val = (request.headers.get("x-georisk-user") or "").strip()
    return val or fallback


def _actor_role(request: Request) -> str:
    raw = (request.headers.get("x-georisk-role") or "").strip().lower()
    if raw in {"admin", "sys_admin", "superadmin"}:
        return "sys_admin"
    if raw:
        return "member"
    # Direct localhost/unit-test calls without proxy headers default to local sys_admin
    if request.headers.get("x-georisk-auth-enforced") != "1" and not _actor_name(request, ""):
        return "sys_admin"
    return "member"


def _actor_identity(request: Request) -> tuple[str, str]:
    uname = _actor_name(request, "")
    srole = _actor_role(request)
    if request.headers.get("x-georisk-auth-enforced") == "1" and not uname:
        raise HTTPException(status_code=401, detail="请先登录后再访问")
    return (uname or "system", srole)


class _SmartGZipMiddleware:
    """Apply GZip compression only to compressible API responses; skip already-compressed binary files."""

    _BINARY_PATH_TOKENS = (
        "/report-download",
        "/overlay/",
        "/figures/",
        "/chips/",
        "/chat-attachments/",
        "/api/kb/file/",
        "/api/kb/raw/",
    )

    def __init__(self, app: Any, minimum_size: int = 500) -> None:
        self.app = app
        self.gzip_app = GZipMiddleware(app, minimum_size=minimum_size)

    async def __call__(self, scope: Any, receive: Any, send: Any) -> None:
        if scope.get("type") == "http":
            path = str(scope.get("path") or "")
            if (
                any(tok in path for tok in self._BINARY_PATH_TOKENS)
                or path.endswith("/raw")
                or path.endswith("/download")
            ):
                await self.app(scope, receive, send)
                return
        await self.gzip_app(scope, receive, send)


def create_app(settings: GeoRiskSettings | None = None) -> FastAPI:
    cfg = settings or GeoRiskSettings.from_env()
    cfg.ensure_dirs()
    store = ProjectStore(cfg)
    kb = KBService(cfg)
    stats = SpatialStatsEngine(store)
    risk = RiskAssessmentWrapper(store)
    insar = InSARLandslideEngine(cfg, store)
    deliverables = DeliverablesService(store)

    app = FastAPI(title="GeoRisk-Agent Spatial & KB API", version="1.0.0")
    app.add_middleware(_SmartGZipMiddleware, minimum_size=500)
    app.add_middleware(
        CORSMiddleware,
        allow_origins=["*"],
        allow_methods=["*"],
        allow_headers=["*"],
    )

    # Lightweight mtime-validated response caches for sub-millisecond reads
    _layers_cache: dict[str, tuple[str, dict[str, Any]]] = {}
    _inventory_cache: dict[str, tuple[str, dict[str, Any]]] = {}
    _report_preview_cache: dict[str, tuple[str, dict[str, Any]]] = {}
    _insar_grid_cache: dict[str, tuple[str, dict[str, Any]]] = {}
    _geojson_cache: dict[str, tuple[tuple[int, int], bytes]] = {}
    _township_shapes_cache: dict[str, tuple[tuple[int, int], list[tuple[str, Any]]]] = {}
    _kb_last_sync: dict[str, float] = {}

    def _etag_json(
        request: Request,
        payload: dict[str, Any],
        *,
        etag_seed: str,
        cache_control: str = "private, max-age=0, must-revalidate",
    ) -> Response:
        etag = f'W/"{hashlib.sha1(etag_seed.encode("utf-8")).hexdigest()[:16]}"'
        inm = (request.headers.get("if-none-match") or "").strip()
        if inm and inm == etag:
            return Response(status_code=304, headers={"ETag": etag, "Cache-Control": cache_control})
        return JSONResponse(content=payload, headers={"ETag": etag, "Cache-Control": cache_control})

    def _file_response_etag(
        request: Request,
        target: Path,
        *,
        media_type: str,
        cache_control: str = "private, max-age=86400",
        extra_headers: dict[str, str] | None = None,
    ) -> Response:
        st = target.stat()
        etag = f'W/"{hashlib.sha1(f"{target}:{st.st_mtime_ns}:{st.st_size}".encode("utf-8")).hexdigest()[:16]}"'
        hdrs = {"ETag": etag, "Cache-Control": cache_control, **(extra_headers or {})}
        inm = (request.headers.get("if-none-match") or "").strip()
        if inm and inm == etag:
            return Response(status_code=304, headers=hdrs)
        return FileResponse(target, media_type=media_type, headers=hdrs)

    def _require_project(request: Request, project_id: str, min_role: str = "viewer") -> tuple[str, str, str]:
        """Enforce two-tier RBAC on project endpoints (accepts project_id or slug)."""
        uname, srole = _actor_identity(request)
        try:
            canonical_pid = store.resolve_project_id(project_id)
            eff = store.check_project_permission(canonical_pid, uname, srole, min_role=min_role)
            return uname, srole, eff
        except FileNotFoundError as exc:
            raise HTTPException(status_code=404, detail=str(exc)) from exc
        except PermissionError as exc:
            raise HTTPException(status_code=403, detail=str(exc)) from exc
        except ValueError as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from exc

    def _require_kb_access(request: Request, kb_id: str, *, write: bool = False) -> tuple[str, str]:
        """Enforce public-vs-project KB isolation."""
        uname, srole = _actor_identity(request)
        pid = parse_project_kb_id(kb_id)
        if pid is not None:
            _require_project(request, pid, min_role="editor" if write else "viewer")
            return uname, srole
        if is_public_kb(kb_id):
            if write and srole != "sys_admin":
                raise HTTPException(status_code=403, detail="公共规范库与通用库仅系统管理员可维护，普通成员只读")
            return uname, srole
        # Legacy 'projects' global KB restricted to sys_admin
        if srole != "sys_admin":
            raise HTTPException(status_code=403, detail="无权访问该知识库分区")
        return uname, srole

    def _dir_signature(pdir: Path) -> str:
        parts: list[str] = []
        for sub in (
            "",
            "rasters",
            "vectors",
            "outputs",
            "outputs/overlays",
            "outputs/susceptibility_run/prediction",
            "outputs/risk_run",
        ):
            d = pdir / sub if sub else pdir
            if not d.is_dir():
                continue
            for fp in sorted(d.iterdir()):
                if fp.is_file() and fp.suffix in {".json", ".tif", ".geojson", ".png", ".webp"}:
                    st = fp.stat()
                    parts.append(f"{sub}/{fp.name}:{st.st_mtime_ns}:{st.st_size}")
        return "|".join(parts)

    @app.get("/api/health")
    def health() -> dict[str, Any]:
        import shutil as _shutil

        db_info = (
            store.db.health_summary()
            if store.db is not None
            else {"backend": "sqlite_json", "postgis": False}
        )
        return {
            "status": "ok",
            "version": "0.1.0",
            "default_project": cfg.default_project,
            "projects": [p["project_id"] for p in store.list_projects()],
            "database": db_info,
            "docling_enabled": bool(cfg.docling_url),
            "ocr_enabled": bool(_shutil.which("tesseract") and _shutil.which("pdftoppm")),
            "pdf_export_enabled": bool(_shutil.which("soffice") or _shutil.which("libreoffice")),
            "vlm_enabled": bool(cfg.vlm_api_key and cfg.vlm_base_url),
        }

    @app.get("/api/projects")
    def list_projects(request: Request) -> dict[str, Any]:
        uname, srole = _actor_identity(request)
        visible = store.list_projects_for_user(uname, srole)
        active = store.get_user_last_project(uname, srole)
        return {
            "default_project": active or "",
            "active_project": active or "",
            "actor": {
                "username": uname,
                "system_role": srole,
                "is_sys_admin": srole == "sys_admin",
            },
            "projects": visible,
        }

    @app.post("/api/projects")
    def create_project(body: CreateProjectPayload, request: Request) -> dict[str, Any]:
        uname, srole = _actor_identity(request)
        try:
            meta = store.create_project(
                name=body.name,
                project_id=body.project_id,
                slug=body.slug,
                region=body.region,
                description=body.description,
                created_by=uname,
            )
            store.record_audit(
                actor=uname,
                system_role=srole,
                action="project.create",
                project_id=meta["project_id"],
                target=meta.get("slug") or meta["project_id"],
                detail={"name": meta["name"], "slug": meta.get("slug")},
            )
            meta["my_role"] = "owner"
            meta["member_count"] = 1
            meta["can_edit"] = True
            meta["can_manage"] = True
            return {"ok": True, "project": meta}
        except ValueError as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from exc

    @app.patch("/api/projects/{project_id}")
    def update_project(project_id: str, body: UpdateProjectPayload, request: Request) -> dict[str, Any]:
        uname, srole, _ = _require_project(request, project_id, min_role="owner")
        try:
            canonical = store.resolve_project_id(project_id)
            meta = store.update_project(
                canonical,
                name=body.name,
                slug=body.slug,
                region=body.region,
                description=body.description,
            )
            store.record_audit(
                actor=uname,
                system_role=srole,
                action="project.update",
                project_id=canonical,
                target=meta.get("slug") or canonical,
                detail={"name": meta.get("name"), "slug": meta.get("slug")},
            )
            return {"ok": True, "project": meta}
        except ValueError as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from exc
        except FileNotFoundError as exc:
            raise HTTPException(status_code=404, detail=str(exc)) from exc

    @app.post("/api/projects/active")
    def set_active_project(body: ActiveProjectPayload, request: Request) -> dict[str, Any]:
        uname, srole = _actor_identity(request)
        try:
            canonical = store.resolve_project_id(body.project_id)
            pid = store.set_user_last_project(uname, canonical, srole)
            return {"ok": True, "active_project": pid}
        except PermissionError as exc:
            raise HTTPException(status_code=403, detail=str(exc)) from exc
        except (ValueError, FileNotFoundError) as exc:
            raise HTTPException(status_code=404, detail=str(exc)) from exc

    @app.delete("/api/projects/{project_id}")
    def delete_project(project_id: str, request: Request) -> dict[str, Any]:
        uname, srole, _ = _require_project(request, project_id, min_role="owner")
        try:
            canonical = store.resolve_project_id(project_id)
            res = store.delete_project(canonical)
            store.record_audit(
                actor=uname,
                system_role=srole,
                action="project.delete",
                project_id=canonical,
                target=canonical,
            )
            return res
        except ValueError as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from exc
        except FileNotFoundError as exc:
            raise HTTPException(status_code=404, detail=str(exc)) from exc

    @app.get("/api/projects/{project_id}/audit-logs")
    def get_project_audit_logs(project_id: str, request: Request, limit: int = Query(default=80, ge=1, le=300)) -> dict[str, Any]:
        _require_project(request, project_id, min_role="owner")
        canonical = store.resolve_project_id(project_id)
        return {"project_id": canonical, "logs": store.list_audit_logs(project_id=canonical, limit=limit)}

    @app.get("/api/audit-logs")
    def get_global_audit_logs(request: Request, limit: int = Query(default=100, ge=1, le=300)) -> dict[str, Any]:
        _, srole = _actor_identity(request)
        if srole != "sys_admin":
            raise HTTPException(status_code=403, detail="全局审计日志仅系统管理员可查看")
        return {"logs": store.list_audit_logs(project_id=None, limit=limit)}

    @app.get("/api/projects/{project_id}/members")
    def list_project_members(project_id: str, request: Request) -> dict[str, Any]:
        uname, srole, eff = _require_project(request, project_id, min_role="viewer")
        canonical = store.resolve_project_id(project_id)
        return {
            "project_id": canonical,
            "my_role": eff,
            "can_manage": srole == "sys_admin" or eff == "owner",
            "members": store.list_project_members(canonical),
        }

    @app.post("/api/projects/{project_id}/members")
    def upsert_project_member(
        project_id: str,
        body: ProjectMemberPayload,
        request: Request,
    ) -> dict[str, Any]:
        uname, srole, _ = _require_project(request, project_id, min_role="owner")
        try:
            canonical = store.resolve_project_id(project_id)
            rec = store.upsert_project_member(
                canonical,
                username=body.username,
                role=body.role,
                added_by=uname,
            )
            store.record_audit(
                actor=uname,
                system_role=srole,
                action="member.upsert",
                project_id=canonical,
                target=rec["username"],
                detail={"role": rec["role"]},
            )
            return {"ok": True, "member": rec, "members": store.list_project_members(canonical)}
        except ValueError as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from exc
        except FileNotFoundError as exc:
            raise HTTPException(status_code=404, detail=str(exc)) from exc

    @app.delete("/api/projects/{project_id}/members/{username}")
    def remove_project_member(
        project_id: str,
        username: str,
        request: Request,
    ) -> dict[str, Any]:
        uname, srole, _ = _require_project(request, project_id, min_role="owner")
        try:
            canonical = store.resolve_project_id(project_id)
            res = store.remove_project_member(
                canonical,
                username,
                allow_remove_last_owner=(srole == "sys_admin"),
            )
            store.record_audit(
                actor=uname,
                system_role=srole,
                action="member.remove",
                project_id=canonical,
                target=username,
            )
            return {**res, "members": store.list_project_members(canonical)}
        except ValueError as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from exc
        except FileNotFoundError as exc:
            raise HTTPException(status_code=404, detail=str(exc)) from exc

    @app.get("/api/projects/{project_id}/inventory")
    def project_inventory(project_id: str, request: Request) -> Response:
        _require_project(request, project_id, min_role="viewer")
        try:
            pdir = store.project_dir(project_id)
            sig = _dir_signature(pdir)
            hit = _inventory_cache.get(project_id)
            if hit and hit[0] == sig:
                return _etag_json(request, hit[1], etag_seed=f"inv:{project_id}:{sig}")
            data = store.data_inventory(project_id)
            _inventory_cache[project_id] = (sig, data)
            return _etag_json(request, data, etag_seed=f"inv:{project_id}:{sig}")
        except FileNotFoundError as exc:
            raise HTTPException(status_code=404, detail=str(exc)) from exc

    @app.post("/api/projects/{project_id}/upload-layer")
    async def upload_project_layer(
        project_id: str,
        request: Request,
        category: str = Query(...),
        layer_id: str = Query(...),
        filename: str = Query(default=""),
    ) -> dict[str, Any]:
        uname, srole, _ = _require_project(request, project_id, min_role="editor")
        raw_bytes = await request.body()
        try:
            canonical = store.resolve_project_id(project_id)
            res = await asyncio.to_thread(
                store.save_uploaded_layer,
                canonical,
                category=category,
                layer_id=layer_id,
                raw_bytes=raw_bytes,
                filename=filename,
            )
            store.record_audit(
                actor=uname,
                system_role=srole,
                action="layer.upload",
                project_id=canonical,
                target=f"{category}:{layer_id}",
                detail={"filename": filename},
            )
            store.push_map_event(
                canonical,
                event_type="layer_uploaded",
                message=f"已导入{('栅格' if category == 'raster' else '矢量')}图层 {layer_id}",
            )
            return res
        except FileNotFoundError as exc:
            raise HTTPException(status_code=404, detail=str(exc)) from exc
        except ValueError as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from exc

    @app.post("/api/projects/{project_id}/upload-zip")
    async def upload_project_zip(
        project_id: str,
        request: Request,
        filename: str = Query(default="bundle.zip"),
        auto_align: bool = Query(default=True),
    ) -> dict[str, Any]:
        uname, srole, _ = _require_project(request, project_id, min_role="editor")
        raw_bytes = await request.body()
        try:
            canonical = store.resolve_project_id(project_id)
            res = await asyncio.to_thread(
                store.import_zip_bundle,
                canonical,
                raw_bytes=raw_bytes,
                filename=filename,
                auto_align=auto_align,
            )
            n_r = len(res.get("imported_rasters") or [])
            n_v = len(res.get("imported_vectors") or [])
            store.record_audit(
                actor=uname,
                system_role=srole,
                action="layer.zip_import",
                project_id=canonical,
                target=filename,
                detail={"rasters": n_r, "vectors": n_v, "auto_align": auto_align},
            )
            store.push_map_event(
                canonical,
                event_type="layer_uploaded",
                message=f"ZIP 批量导入完成：栅格 {n_r} 个、矢量 {n_v} 个",
            )
            return res
        except FileNotFoundError as exc:
            raise HTTPException(status_code=404, detail=str(exc)) from exc
        except ValueError as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from exc

    @app.delete("/api/projects/{project_id}/layers/{category}/{layer_id}")
    def delete_project_layer(project_id: str, category: str, layer_id: str, request: Request) -> dict[str, Any]:
        uname, srole, _ = _require_project(request, project_id, min_role="editor")
        try:
            canonical = store.resolve_project_id(project_id)
            res = store.delete_layer(canonical, category, layer_id)
            store.record_audit(
                actor=uname,
                system_role=srole,
                action="layer.delete",
                project_id=canonical,
                target=f"{category}:{layer_id}",
            )
            return res
        except FileNotFoundError as exc:
            raise HTTPException(status_code=404, detail=str(exc)) from exc
        except ValueError as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from exc

    @app.get("/api/projects/{project_id}/layers")
    def list_layers(project_id: str, request: Request) -> Response:
        _, _, eff = _require_project(request, project_id, min_role="viewer")
        try:
            pdir = store.project_dir(project_id)
            sig = _dir_signature(pdir)
            hit = _layers_cache.get(project_id)
            if hit and hit[0] == sig:
                return _etag_json(request, {**hit[1], "my_role": eff}, etag_seed=f"layers:{project_id}:{eff}:{sig}")
            meta = store.get_project_meta(project_id)
            layers = stats.list_layers(project_id)
            layers["project"] = meta
            _layers_cache[project_id] = (sig, layers)
            return _etag_json(request, {**layers, "my_role": eff}, etag_seed=f"layers:{project_id}:{eff}:{sig}")
        except FileNotFoundError as exc:
            raise HTTPException(status_code=404, detail=str(exc)) from exc

    @app.get("/api/projects/{project_id}/geojson/{layer_id:path}")
    def get_geojson(project_id: str, layer_id: str, request: Request) -> Response:
        _require_project(request, project_id, min_role="viewer")
        pdir = store.project_dir(project_id)
        if layer_id.startswith("output:"):
            name = layer_id.split(":", 1)[1]
            target = pdir / "outputs" / f"{name}.geojson"
        else:
            target = pdir / "vectors" / f"{layer_id}.geojson"
        if not target.is_file():
            raise HTTPException(status_code=404, detail=f"矢量图层不存在：{layer_id}")
        st = target.stat()
        stamp = (st.st_mtime_ns, st.st_size)
        etag = f'W/"{hashlib.sha1(f"{target}:{st.st_mtime_ns}:{st.st_size}".encode("utf-8")).hexdigest()[:16]}"'
        hdrs = {"ETag": etag, "Cache-Control": "private, max-age=0, must-revalidate"}
        if (request.headers.get("if-none-match") or "").strip() == etag:
            return Response(status_code=304, headers=hdrs)
        cache_key = str(target)
        hit = _geojson_cache.get(cache_key)
        if hit and hit[0] == stamp:
            raw = hit[1]
        else:
            raw = target.read_bytes()
            if len(_geojson_cache) > 64:
                _geojson_cache.pop(next(iter(_geojson_cache)), None)
            _geojson_cache[cache_key] = (stamp, raw)
        return Response(content=raw, media_type="application/json; charset=utf-8", headers=hdrs)

    def _infer_overlay_mode(clean: str, src: Path) -> str:
        from .spatial_stats.engine import describe_raster_layer

        dmeta = describe_raster_layer(clean)
        mode = str(dmeta.get("mode") or "terrain")
        low = clean.lower()
        if mode != "terrain":
            return mode
        if "coher" in low:
            return "coherence"
        if "insar" in low:
            return "insar"
        if "rgb" in low or "optical" in low:
            return "rgb"
        if "prob" in low:
            return "probability"
        if "curv" in low or "aspect" in low:
            return "diverging"
        if "ndvi" in low:
            return "ndvi"
        if "twi" in low or "river" in low or "rain" in low:
            return "hydrology"
        if "dist_" in low or "fault" in low or "road" in low:
            return "distance"
        return "terrain"

    def _ensure_overlay(project_id: str, layer_id: str) -> tuple[dict[str, Any], Path, Path | None]:
        pdir = store.project_dir(project_id)
        clean = layer_id.split(":", 1)[1] if layer_id.startswith("overlay:") else layer_id
        ov_dir = pdir / "outputs" / "overlays"
        meta_path = ov_dir / f"{clean}.json"
        png_path = ov_dir / f"{clean}.png"
        webp_path = ov_dir / f"{clean}.webp"
        candidates = [
            pdir / "outputs" / "susceptibility_run" / "prediction" / f"{clean}.tif",
            pdir / "outputs" / "risk_run" / f"{clean}.tif",
            pdir / "outputs" / "susceptibility_run" / "rasters" / f"{clean}.tif",
            pdir / "rasters" / f"{clean}.tif",
        ]
        src = next((c for c in candidates if c.is_file()), None)
        need_render = not (meta_path.is_file() and png_path.is_file() and webp_path.is_file())
        meta: dict[str, Any] | None = None
        if not need_render:
            try:
                meta = json.loads(meta_path.read_text(encoding="utf-8"))
                # Auto-upgrade older overlays (<v3) or stale caches when source raster is available
                if src is not None and (
                    int(meta.get("overlay_v") or 1) < 3
                    or src.stat().st_mtime_ns > png_path.stat().st_mtime_ns
                ):
                    need_render = True
            except Exception:
                need_render = True
        if need_render:
            if src is None:
                if meta is not None and png_path.is_file():
                    pass
                else:
                    raise HTTPException(status_code=404, detail=f"栅格图层不存在：{clean}")
            else:
                mode = _infer_overlay_mode(clean, src)
                meta = render_raster_to_overlay_png(src, png_path, mode=mode, layer_id=clean)
        assert meta is not None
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
    def get_overlay_webp(project_id: str, layer_id: str, request: Request) -> Response:
        _require_project(request, project_id, min_role="viewer")
        _, png_path, webp_path = _ensure_overlay(project_id, layer_id)
        target = webp_path if webp_path and webp_path.is_file() else png_path
        mt = "image/webp" if target.suffix == ".webp" else "image/png"
        return _file_response_etag(request, target, media_type=mt, cache_control="private, max-age=86400")

    @app.get("/api/projects/{project_id}/overlay/{layer_id}.png")
    def get_overlay_png(project_id: str, layer_id: str, request: Request) -> Response:
        _require_project(request, project_id, min_role="viewer")
        _, png_path, webp_path = _ensure_overlay(project_id, layer_id)
        accept = (request.headers.get("accept") or "").lower()
        if "image/webp" in accept and webp_path and webp_path.is_file():
            return _file_response_etag(
                request,
                webp_path,
                media_type="image/webp",
                cache_control="private, max-age=86400",
                extra_headers={"Vary": "Accept"},
            )
        return _file_response_etag(
            request,
            png_path,
            media_type="image/png",
            cache_control="private, max-age=86400",
            extra_headers={"Vary": "Accept"},
        )

    @app.get("/api/projects/{project_id}/sample")
    def sample_point(
        project_id: str,
        request: Request,
        lon: float = Query(...),
        lat: float = Query(...),
    ) -> dict[str, Any]:
        """Ultra-fast windowed multi-raster pixel probe across all project rasters at a WGS84 point."""
        _require_project(request, project_id, min_role="viewer")
        import math
        import rasterio
        from rasterio.warp import transform as warp_transform
        from rasterio.windows import Window
        from .spatial_stats.engine import CLASS_LABEL_MAPS, describe_raster_layer

        pdir = store.project_dir(project_id)
        file_by_id: dict[str, Path] = {}
        for scan_dir in (
            pdir / "rasters",
            pdir / "outputs" / "risk_run",
            pdir / "outputs" / "susceptibility_run" / "prediction",
        ):
            if not scan_dir.is_dir():
                continue
            for tif in sorted(scan_dir.glob("*.tif")):
                if tif.stem == "optical_rgb":
                    continue
                file_by_id[tif.stem] = tif

        ordered_ids = sorted(
            file_by_id.keys(),
            key=lambda lid: (int(describe_raster_layer(lid).get("priority", 99)), lid),
        )
        susc_labels = CLASS_LABEL_MAPS["susceptibility_class"]
        risk_labels = CLASS_LABEL_MAPS["risk_class"]
        lith_labels = CLASS_LABEL_MAPS["lithology"]
        lu_labels = CLASS_LABEL_MAPS["land_use"]
        samples: list[dict[str, Any]] = []
        crs_pt_cache: dict[str, tuple[float, float]] = {}

        with rasterio.Env(GDAL_DISABLE_READDIR_ON_OPEN="EMPTY_DIR"):
            for lid in ordered_ids:
                fp = file_by_id[lid]
                dmeta = describe_raster_layer(lid)
                label = str(dmeta.get("short_label") or dmeta.get("label") or lid)
                unit = str(dmeta.get("unit") or "")
                try:
                    with rasterio.open(fp) as src:
                        crs_obj = src.crs
                        crs_key = crs_obj.wkt if crs_obj else "EPSG:4326"
                        if crs_key in crs_pt_cache:
                            px, py = crs_pt_cache[crs_key]
                        elif crs_obj and not crs_obj.is_geographic:
                            xs, ys = warp_transform("EPSG:4326", crs_obj, [lon], [lat])
                            px, py = float(xs[0]), float(ys[0])
                            crs_pt_cache[crs_key] = (px, py)
                        else:
                            px, py = lon, lat
                            crs_pt_cache[crs_key] = (px, py)
                        row, col = src.index(px, py)
                        if row < 0 or col < 0 or row >= src.height or col >= src.width:
                            continue
                        arr = src.read(1, window=Window(col, row, 1, 1))
                        val = float(arr[0, 0])
                        if not math.isfinite(val):
                            continue
                        if src.nodata is not None and not (isinstance(src.nodata, float) and math.isnan(src.nodata)):
                            if abs(val - float(src.nodata)) < 1e-6:
                                continue
                        display: str
                        if unit == "class":
                            code = int(round(val))
                            display = susc_labels.get(code, f"等级 {code}")
                        elif unit == "risk":
                            code = int(round(val))
                            display = risk_labels.get(code, f"等级 {code}")
                        elif unit == "prob":
                            display = f"{val * 100:.1f}%" if 0.0 <= val <= 1.0 else f"{val:.3f}"
                        elif unit == "mask":
                            display = "历史滑坡样本" if val > 0.5 else "非滑坡区"
                        elif unit == "lithology":
                            code = int(round(val))
                            raw_l = lith_labels.get(code, f"岩组 {code}")
                            display = raw_l.split("（", 1)[0]
                        elif unit == "land_use":
                            code = int(round(val))
                            display = lu_labels.get(code, f"类型 {code}")
                        elif unit == "aspect":
                            display = f"{val:.1f}°" if abs(val) > 1.5 else f"{val:.3f}"
                        elif unit:
                            display = f"{val:.0f} {unit}" if unit == "m" and abs(val) >= 100 else f"{val:.1f} {unit}"
                        else:
                            display = f"{val:.3f}"
                        samples.append({
                            "id": lid,
                            "label": label,
                            "value": round(val, 4),
                            "unit": unit,
                            "display": display,
                        })
                except Exception:
                    continue
        township_name: str | None = None
        tw_path = pdir / "vectors" / "townships.geojson"
        if tw_path.is_file():
            try:
                from shapely.geometry import Point, shape as _shape

                tw_st = tw_path.stat()
                tw_stamp = (tw_st.st_mtime_ns, tw_st.st_size)
                tw_key = str(tw_path)
                tw_hit = _township_shapes_cache.get(tw_key)
                if tw_hit and tw_hit[0] == tw_stamp:
                    tw_items = tw_hit[1]
                else:
                    tw_fc = json.loads(tw_path.read_text(encoding="utf-8"))
                    tw_items = []
                    for feat in tw_fc.get("features") or []:
                        g = feat.get("geometry")
                        if not g:
                            continue
                        nm = str((feat.get("properties") or {}).get("name") or "").strip()
                        if nm:
                            tw_items.append((nm, _shape(g)))
                    _township_shapes_cache[tw_key] = (tw_stamp, tw_items)
                pt = Point(lon, lat)
                for nm, geom in tw_items:
                    if geom.contains(pt) or geom.touches(pt):
                        township_name = nm
                        break
            except Exception:
                township_name = None
        return {
            "lon": round(lon, 6),
            "lat": round(lat, 6),
            "township": township_name,
            "samples": samples,
        }

    @app.get("/api/projects/{project_id}/overlay/{layer_id}")
    def get_overlay_meta(project_id: str, layer_id: str, request: Request) -> dict[str, Any]:
        _require_project(request, project_id, min_role="viewer")
        meta, _, _ = _ensure_overlay(project_id, layer_id)
        return meta

    @app.get("/api/projects/{project_id}/insar-grid")
    def get_insar_grid(project_id: str, request: Request) -> JSONResponse:
        """Lightweight quantized InSAR LOS velocity grid (0.1 mm/yr units, capped <=360px) for 60fps cursor readout."""
        _require_project(request, project_id, min_role="viewer")
        import numpy as np
        import rasterio
        from rasterio.enums import Resampling
        from rasterio.warp import transform_bounds

        pdir = store.project_dir(project_id)
        src_path = pdir / "rasters" / "insar_los_vel.tif"
        if not src_path.is_file():
            raise HTTPException(status_code=404, detail="InSAR 栅格不存在")
        st = src_path.stat()
        sig = f"v2:{st.st_mtime_ns}:{st.st_size}"
        hit = _insar_grid_cache.get(project_id)
        if hit and hit[0] == sig:
            return JSONResponse(content=hit[1], headers={"Cache-Control": "private, max-age=3600"})
        with rasterio.Env(GDAL_DISABLE_READDIR_ON_OPEN="EMPTY_DIR"):
            with rasterio.open(src_path) as src:
                oh, ow = src.height, src.width
                max_dim = max(oh, ow)
                if max_dim > 360:
                    ratio = 360.0 / float(max_dim)
                    th = max(1, int(round(oh * ratio)))
                    tw = max(1, int(round(ow * ratio)))
                    arr = src.read(1, out_shape=(th, tw), resampling=Resampling.nearest).astype(np.float64)
                else:
                    arr = src.read(1).astype(np.float64)
                if src.nodata is not None and not np.isnan(src.nodata):
                    arr[arr == src.nodata] = np.nan
                h, w = arr.shape
                b = src.bounds
                wgs = (
                    transform_bounds(src.crs, "EPSG:4326", b.left, b.bottom, b.right, b.top)
                    if src.crs
                    else (b.left, b.bottom, b.right, b.top)
                )
                vals = np.where(np.isfinite(arr), np.round(arr * 10.0), -32768).astype(np.int16).ravel().tolist()
        payload = {
            "bounds_wgs84": [round(float(x), 6) for x in wgs],
            "width": w,
            "height": h,
            "scale": 0.1,
            "nodata": -32768,
            "values": vals,
        }
        _insar_grid_cache[project_id] = (sig, payload)
        return JSONResponse(content=payload, headers={"Cache-Control": "private, max-age=3600"})

    @app.get("/api/projects/{project_id}/chips/{filename}")
    def get_candidate_chip(project_id: str, filename: str, request: Request) -> FileResponse:
        _require_project(request, project_id, min_role="viewer")
        pdir = store.project_dir(project_id)
        if "/" in filename or "\\" in filename or ".." in filename:
            raise HTTPException(status_code=400, detail="非法文件名")
        chip_path = pdir / "outputs" / "chips" / filename
        if not chip_path.is_file():
            raise HTTPException(status_code=404, detail="切片图像不存在")
        return FileResponse(chip_path, media_type="image/png")

    @app.get("/api/projects/{project_id}/candidates")
    def get_candidates(project_id: str, request: Request) -> dict[str, Any]:
        _require_project(request, project_id, min_role="viewer")
        pdir = store.project_dir(project_id)
        cand_path = pdir / "outputs" / "insar_candidates.geojson"
        if not cand_path.is_file():
            return {"type": "FeatureCollection", "features": []}
        return json.loads(cand_path.read_text(encoding="utf-8"))

    @app.get("/api/projects/{project_id}/candidates/{candidate_id}/timeseries")
    def get_candidate_timeseries(project_id: str, candidate_id: str, request: Request) -> dict[str, Any]:
        _require_project(request, project_id, min_role="viewer")
        try:
            return insar.get_candidate_timeseries(project_id, candidate_id=candidate_id)
        except (FileNotFoundError, ValueError) as exc:
            raise HTTPException(status_code=404, detail=str(exc)) from exc

    @app.post("/api/projects/{project_id}/review")
    def post_review(project_id: str, body: ReviewPayload, request: Request) -> dict[str, Any]:
        uname, _, _ = _require_project(request, project_id, min_role="editor")
        try:
            reviewer = body.reviewer.strip() or uname or "专家复核"
            return insar.submit_review(
                project_id,
                candidate_id=body.candidate_id,
                decision=body.decision,
                notes=body.notes,
                reviewer=reviewer,
            )
        except (FileNotFoundError, ValueError) as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from exc

    @app.get("/api/projects/{project_id}/roi")
    def get_roi(project_id: str, request: Request) -> dict[str, Any]:
        _require_project(request, project_id, min_role="viewer")
        saved = store.get_roi(project_id)
        return saved or {"saved_at": None, "geojson": None}

    @app.post("/api/projects/{project_id}/roi")
    def post_roi(project_id: str, body: ROIPayload, request: Request) -> dict[str, Any]:
        _require_project(request, project_id, min_role="editor")
        return store.save_roi(project_id, body.geojson)

    @app.delete("/api/projects/{project_id}/roi")
    def delete_roi(project_id: str, request: Request) -> dict[str, Any]:
        _require_project(request, project_id, min_role="editor")
        store.clear_roi(project_id)
        return {"ok": True}

    @app.post("/api/projects/{project_id}/quick-stats")
    def quick_stats(project_id: str, request: Request, body: QuickStatsPayload | None = None) -> dict[str, Any]:
        _require_project(request, project_id, min_role="viewer")
        roi_geojson = body.geojson if body else None
        use_saved = bool(body.use_saved_roi) if body else False
        try:
            return stats.joint_stats(
                project_id,
                roi_geojson=roi_geojson,
                use_saved_map_roi=(use_saved and roi_geojson is None),
                emit_map_event=False,
            )
        except Exception as exc:
            msg = str(exc)
            if "do not overlap raster" in msg:
                if roi_geojson is None and use_saved:
                    return stats.joint_stats(
                        project_id,
                        roi_geojson=None,
                        use_saved_map_roi=False,
                        emit_map_event=False,
                    )
                raise HTTPException(
                    status_code=400,
                    detail="框选区域未与项目栅格重叠，请在研究区边界内重新框选。",
                ) from exc
            raise HTTPException(status_code=400, detail=msg) from exc

    @app.get("/api/projects/{project_id}/events")
    def get_events(project_id: str, request: Request, since: int = Query(default=0)) -> dict[str, Any]:
        _require_project(request, project_id, min_role="viewer")
        return {"events": store.get_map_events(project_id, since_seq=since)}

    @app.get("/api/kb/libraries")
    def kb_libraries(request: Request, project_id: str | None = None) -> dict[str, Any]:
        uname, srole = _actor_identity(request)
        can_write_proj = False
        pid_clean = (project_id or "").strip() or None
        if pid_clean:
            _, _, eff = _require_project(request, pid_clean, min_role="viewer")
            can_write_proj = store._role_rank(eff) >= 2
        return kb.kb_list(
            project_id=pid_clean,
            is_sys_admin=(srole == "sys_admin"),
            can_write_project=can_write_proj,
        )

    @app.get("/api/kb/documents")
    def kb_documents(
        request: Request,
        kb_id: str | None = None,
        project_id: str | None = None,
    ) -> dict[str, Any]:
        _, srole = _actor_identity(request)
        pid_clean = (project_id or "").strip() or None
        if kb_id:
            _require_kb_access(request, kb_id, write=False)
            libs = [kb_id]
        else:
            libs = list(PUBLIC_LIBRARIES)
            if pid_clean:
                _require_project(request, pid_clean, min_role="viewer")
                libs.insert(0, f"project:{pid_clean}")

        now = time.monotonic()
        docs: list[dict[str, Any]] = []
        for lib in libs:
            if now - _kb_last_sync.get(lib, 0.0) > 60.0:
                try:
                    kb.sync(lib)
                    _kb_last_sync[lib] = now
                except Exception:
                    continue
            try:
                lib_pid = parse_project_kb_id(lib)
                can_del = (srole == "sys_admin")
                if lib_pid is not None and not can_del:
                    uname, _ = _actor_identity(request)
                    eff = store.get_user_project_role(lib_pid, uname, srole)
                    can_del = store._role_rank(eff) >= 2
                for d in kb.store.list_documents_in_kb(lib):
                    docs.append({
                        **d,
                        "kb_id": lib,
                        "scope": "project" if lib_pid else "public",
                        "project_id": lib_pid,
                        "can_delete": can_del,
                    })
            except Exception:
                continue
        return {"documents": docs}

    @app.get("/api/kb/documents/{doc_id}")
    def kb_read_document(doc_id: str, request: Request, start_page: int | None = None) -> dict[str, Any]:
        meta = kb.store.get_document_by_id(doc_id)
        if not meta:
            raise HTTPException(status_code=404, detail="文档不存在")
        _require_kb_access(request, meta["kb_id"], write=False)
        try:
            return kb.kb_read(doc_id, start_page=start_page, max_chars=30_000)
        except Exception as exc:
            raise HTTPException(status_code=404, detail=str(exc)) from exc

    @app.post("/api/kb/upload")
    def kb_upload(body: KBUploadPayload, request: Request) -> dict[str, Any]:
        import base64
        uname, srole = _require_kb_access(request, body.kb_id, write=True)
        clean_name = Path(body.filename).name.strip()
        if not clean_name or clean_name in {".", ".."} or "/" in clean_name or "\\" in clean_name:
            raise HTTPException(status_code=400, detail="文件名非法")
        raw_bytes = base64.b64decode(body.content_base64, validate=False)
        if len(raw_bytes) > 25 * 1024 * 1024:
            raise HTTPException(status_code=400, detail="单文件不能超过 25 MB")
        try:
            root = kb._lib_root(body.kb_id)
        except (ValueError, FileNotFoundError) as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from exc
        sub = body.subdir.strip().strip("/")
        dest_dir = (root / sub).resolve() if sub else root
        if not str(dest_dir).startswith(str(root)):
            raise HTTPException(status_code=400, detail="非法目录")
        dest_dir.mkdir(parents=True, exist_ok=True)
        dest_file = dest_dir / clean_name
        dest_file.write_bytes(raw_bytes)
        sync_res = kb.sync(body.kb_id)
        _kb_last_sync[body.kb_id] = time.monotonic()
        rel = dest_file.relative_to(root).as_posix()
        meta = kb.store.get_document_meta(body.kb_id, rel)
        store.record_audit(
            actor=uname,
            system_role=srole,
            action="kb.upload",
            project_id=parse_project_kb_id(body.kb_id),
            target=f"{body.kb_id}/{clean_name}",
        )
        return {"ok": True, "document": meta, "sync": sync_res.get(body.kb_id, {})}

    @app.delete("/api/kb/documents/{doc_id}")
    def kb_delete_document(doc_id: str, request: Request) -> dict[str, Any]:
        meta = kb.store.get_document_by_id(doc_id)
        if not meta:
            raise HTTPException(status_code=404, detail="文档不存在")
        uname, srole = _require_kb_access(request, meta["kb_id"], write=True)
        root = kb._lib_root(meta["kb_id"])
        target = (root / meta["rel_path"]).resolve()
        if not str(target).startswith(str(root)):
            raise HTTPException(status_code=400, detail="非法文档路径")
        if target.is_file():
            target.unlink()
        kb.store.delete_document_by_id(doc_id)
        kb.sync(meta["kb_id"])
        store.record_audit(
            actor=uname,
            system_role=srole,
            action="kb.delete",
            project_id=parse_project_kb_id(meta["kb_id"]),
            target=f"{meta['kb_id']}/{meta['filename']}",
        )
        return {"ok": True, "deleted_doc_id": doc_id, "filename": meta["filename"]}

    @app.post("/api/kb/sync")
    def kb_sync_endpoint(request: Request, kb_id: str | None = None, project_id: str | None = None) -> dict[str, Any]:
        if kb_id:
            _require_kb_access(request, kb_id, write=True)
            res = kb.sync(kb_id)
        elif project_id:
            _require_project(request, project_id, min_role="editor")
            res = kb.sync(f"project:{project_id}")
        else:
            _, srole = _actor_identity(request)
            if srole != "sys_admin":
                raise HTTPException(status_code=403, detail="全局重建公共知识库索引仅系统管理员可执行")
            res = kb.sync(None)
        _kb_last_sync.clear()
        return {"ok": True, "sync": res}

    @app.get("/api/kb/search")
    def kb_search(
        request: Request,
        q: str,
        kb_id: str | None = None,
        project_id: str | None = None,
        limit: int = 10,
    ) -> dict[str, Any]:
        if kb_id:
            _require_kb_access(request, kb_id, write=False)
        elif project_id:
            _require_project(request, project_id, min_role="viewer")
        else:
            _actor_identity(request)
        try:
            return kb.kb_search_scoped(q, kb_id=kb_id, project_id=project_id, limit=limit)
        except Exception as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from exc

    @app.get("/api/kb/file/{doc_id}")
    def kb_file(doc_id: str, request: Request) -> FileResponse:
        meta = kb.store.get_document_by_id(doc_id)
        if not meta:
            raise HTTPException(status_code=404, detail="文档不存在")
        _require_kb_access(request, meta["kb_id"], write=False)
        path = (kb._lib_root(meta["kb_id"]) / meta["rel_path"]).resolve()
        if not path.is_file():
            raise HTTPException(status_code=404, detail="原文件不存在")
        return FileResponse(path, filename=meta["filename"])

    @app.get("/api/kb/raw/{doc_id}")
    def kb_raw_file(doc_id: str, request: Request) -> FileResponse:
        import mimetypes
        meta = kb.store.get_document_by_id(doc_id)
        if not meta:
            raise HTTPException(status_code=404, detail="文档不存在")
        _require_kb_access(request, meta["kb_id"], write=False)
        path = (kb._lib_root(meta["kb_id"]) / meta["rel_path"]).resolve()
        if not path.is_file():
            raise HTTPException(status_code=404, detail="原文件不存在")
        ext = path.suffix.lower()
        custom = {
            ".pdf": "application/pdf",
            ".docx": "application/vnd.openxmlformats-officedocument.wordprocessingml.document",
            ".md": "text/markdown; charset=utf-8",
            ".markdown": "text/markdown; charset=utf-8",
            ".txt": "text/plain; charset=utf-8",
            ".csv": "text/csv; charset=utf-8",
            ".json": "application/json; charset=utf-8",
            ".geojson": "application/geo+json; charset=utf-8",
        }
        mt = custom.get(ext) or mimetypes.guess_type(path.name)[0] or "application/octet-stream"
        return FileResponse(path, media_type=mt, headers={"Cache-Control": "private, max-age=3600"})

    @app.get("/api/kb/preview/{doc_id}")
    def kb_preview_document(doc_id: str, request: Request) -> dict[str, Any]:
        import csv as _csv
        import io as _io
        meta = kb.store.get_document_by_id(doc_id)
        if not meta:
            raise HTTPException(status_code=404, detail="文档不存在")
        _require_kb_access(request, meta["kb_id"], write=False)
        path = (kb._lib_root(meta["kb_id"]) / meta["rel_path"]).resolve()
        if not path.is_file():
            raise HTTPException(status_code=404, detail="原文件不存在")
        ext = path.suffix.lower()
        base: dict[str, Any] = {
            "doc_id": doc_id,
            "kb_id": meta["kb_id"],
            "filename": meta["filename"],
            "rel_path": meta["rel_path"],
            "ext": ext,
            "page_count": meta.get("page_count") or 1,
            "size_bytes": int(path.stat().st_size),
            "raw_url": f"/georisk/api/kb/raw/{doc_id}",
            "download_url": f"/georisk/api/kb/file/{doc_id}",
        }
        if ext == ".pdf":
            return {**base, "preview_type": "pdf"}
        if ext == ".docx":
            return {**base, "preview_type": "docx"}
        if ext in {".md", ".markdown", ".txt"}:
            txt = path.read_text(encoding="utf-8", errors="replace")
            return {**base, "preview_type": "markdown", "content": txt[:200_000], "truncated": len(txt) > 200_000}
        if ext == ".csv":
            txt = path.read_text(encoding="utf-8", errors="replace")
            rows = [r for _, r in zip(range(200), _csv.reader(_io.StringIO(txt)))]
            return {**base, "preview_type": "table", "rows": rows}
        if ext in {".xlsx", ".xls"}:
            try:
                import openpyxl
                wb = openpyxl.load_workbook(path, read_only=True, data_only=True)
                sheets = []
                for sname in wb.sheetnames[:8]:
                    ws = wb[sname]
                    srows = []
                    for idx, row in enumerate(ws.iter_rows(values_only=True)):
                        srows.append(["" if v is None else str(v) for v in row])
                        if idx >= 150:
                            break
                    sheets.append({"name": sname, "rows": srows})
                wb.close()
                return {**base, "preview_type": "xlsx", "sheets": sheets}
            except Exception:
                return {**base, "preview_type": "binary"}
        if ext in {".png", ".jpg", ".jpeg", ".webp", ".gif"}:
            return {**base, "preview_type": "image"}
        if ext in {".json", ".geojson"}:
            txt = path.read_text(encoding="utf-8", errors="replace")
            try:
                pretty = json.dumps(json.loads(txt), ensure_ascii=False, indent=2)
            except Exception:
                pretty = txt
            return {**base, "preview_type": "json", "content": pretty[:120_000]}
        return {**base, "preview_type": "binary"}

    def _find_latest_report(project_id: str) -> Path | None:
        return deliverables.find_latest_report(project_id)

    @app.get("/api/projects/{project_id}/figures/{filename}")
    def get_project_figure(project_id: str, filename: str, request: Request) -> FileResponse:
        _require_project(request, project_id, min_role="viewer")
        if "/" in filename or "\\" in filename or ".." in filename:
            raise HTTPException(status_code=400, detail="非法文件名")
        pdir = store.project_dir(project_id)
        fig = pdir / "outputs" / "susceptibility_run" / "figures" / filename
        if not fig.is_file():
            raise HTTPException(status_code=404, detail="图表不存在")
        return FileResponse(fig, media_type="image/png", headers={"Cache-Control": "private, max-age=3600"})

    @app.get("/api/projects/{project_id}/report-preview")
    def report_preview(project_id: str, request: Request) -> dict[str, Any]:
        _require_project(request, project_id, min_role="viewer")
        pdir = store.project_dir(project_id)
        report_docx = _find_latest_report(project_id)
        eval_path = pdir / "outputs" / "susceptibility_run" / "reports" / "evaluation_summary.json"
        fig_dir = pdir / "outputs" / "susceptibility_run" / "figures"

        report_st = report_docx.stat() if report_docx else None
        docx_sig = f"{report_st.st_mtime_ns}:{report_st.st_size}" if report_st else None
        sig_parts = [
            f"docx:{docx_sig}" if docx_sig else "docx:none",
            f"eval:{eval_path.stat().st_mtime_ns}" if eval_path.is_file() else "eval:none",
        ]
        if fig_dir.is_dir():
            for fn in FIGURE_LABELS:
                fp = fig_dir / fn
                if fp.is_file():
                    sig_parts.append(f"{fn}:{fp.stat().st_mtime_ns}")
        sig = "|".join(sig_parts)
        hit = _report_preview_cache.get(project_id)
        if hit and hit[0] == sig:
            return hit[1]

        blocks = parse_docx_blocks(report_docx) if report_docx is not None else []
        evaluation = json.loads(eval_path.read_text(encoding="utf-8")) if eval_path.is_file() else None
        figures = []
        if fig_dir.is_dir():
            for fn, label in FIGURE_LABELS.items():
                fp = fig_dir / fn
                if fp.is_file():
                    figures.append({
                        "filename": fn,
                        "label": label,
                        "url": f"/georisk/api/projects/{project_id}/figures/{fn}?v={int(fp.stat().st_mtime)}",
                    })

        payload = {
            "exists": report_docx is not None,
            "is_adopted": False,
            "filename": report_docx.name if report_docx else None,
            "updated_at": int(report_st.st_mtime) if report_st else None,
            "docx_sig": docx_sig,
            "version_sig": sig,
            "download_url": f"/georisk/api/projects/{project_id}/report-download" if report_docx else None,
            "raw_url": (
                f"/georisk/api/projects/{project_id}/report-download?v={report_st.st_mtime_ns}"
                if report_docx and report_st
                else None
            ),
            "blocks": blocks,
            "evaluation": evaluation,
            "figures": figures,
        }
        _report_preview_cache[project_id] = (sig, payload)
        return payload

    @app.get("/api/projects/{project_id}/artifacts")
    @app.get("/api/projects/{project_id}/deliverables")
    def list_project_artifacts(
        project_id: str,
        request: Request,
        q: str = Query(default=""),
        kind: str = Query(default="all"),
        created_by: str = Query(default="all"),
        session_id: str = Query(default=""),
        sort: str = Query(default="updated_desc"),
        page: int = Query(default=1, ge=1),
        page_size: int = Query(default=20, ge=1, le=100),
    ) -> dict[str, Any]:
        _require_project(request, project_id, min_role="viewer")
        try:
            return deliverables.list_artifacts(
                project_id,
                q=q,
                kind=kind,
                created_by=created_by,
                session_id=session_id,
                sort=sort,
                page=page,
                page_size=page_size,
            )
        except FileNotFoundError as exc:
            raise HTTPException(status_code=404, detail=str(exc)) from exc

    @app.post("/api/projects/{project_id}/artifacts")
    def declare_project_artifact(
        project_id: str,
        body: DeclareArtifactPayload,
        request: Request,
    ) -> dict[str, Any]:
        import base64
        actor, _, _ = _require_project(request, project_id, min_role="editor")
        try:
            if body.source_key:
                return deliverables.declare_from_output_snapshot(
                    project_id,
                    source_key=body.source_key,
                    title=body.title,
                    description=body.description,
                    note=body.note,
                    created_by=actor,
                    session_id=body.session_id,
                    session_title=body.session_title,
                )
            raw_bytes: bytes | None = None
            if body.content_base64 is not None:
                raw_bytes = base64.b64decode(body.content_base64, validate=False)
                if len(raw_bytes) > 25 * 1024 * 1024:
                    raise ValueError("单个成果文件不能超过 25 MB")
            return deliverables.declare_artifact(
                project_id,
                title=body.title,
                kind=body.kind,
                filename=body.filename,
                content_text=body.content_text,
                content_bytes=raw_bytes,
                description=body.description,
                note=body.note,
                created_by=actor,
                session_id=body.session_id,
                session_title=body.session_title,
            )
        except FileNotFoundError as exc:
            raise HTTPException(status_code=404, detail=str(exc)) from exc
        except ValueError as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from exc

    @app.post("/api/projects/{project_id}/artifacts/{artifact_id}/revise")
    def revise_project_artifact(
        project_id: str,
        artifact_id: str,
        body: ReviseArtifactPayload,
        request: Request,
    ) -> dict[str, Any]:
        import base64
        actor, _, _ = _require_project(request, project_id, min_role="editor")
        try:
            if body.source_key:
                return deliverables.declare_from_output_snapshot(
                    project_id,
                    source_key=body.source_key,
                    title=body.title,
                    description=body.description or "",
                    note=body.note,
                    created_by=actor,
                    session_id=body.session_id,
                    revise_artifact_id=artifact_id,
                )
            raw_bytes: bytes | None = None
            if body.content_base64 is not None:
                raw_bytes = base64.b64decode(body.content_base64, validate=False)
                if len(raw_bytes) > 25 * 1024 * 1024:
                    raise ValueError("单个成果文件不能超过 25 MB")
            return deliverables.revise_artifact(
                project_id,
                artifact_id,
                filename=body.filename,
                content_text=body.content_text,
                content_bytes=raw_bytes,
                title=body.title,
                description=body.description,
                note=body.note,
                created_by=actor,
                session_id=body.session_id,
            )
        except FileNotFoundError as exc:
            raise HTTPException(status_code=404, detail=str(exc)) from exc
        except ValueError as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from exc

    @app.get("/api/projects/{project_id}/artifacts/{artifact_id}")
    def get_project_artifact(project_id: str, artifact_id: str, request: Request) -> dict[str, Any]:
        _require_project(request, project_id, min_role="viewer")
        try:
            return {"artifact": deliverables.get_artifact(project_id, artifact_id)}
        except FileNotFoundError as exc:
            raise HTTPException(status_code=404, detail=str(exc)) from exc

    @app.patch("/api/projects/{project_id}/artifacts/{artifact_id}")
    def rename_project_artifact(
        project_id: str,
        artifact_id: str,
        body: RenameArtifactPayload,
        request: Request,
    ) -> dict[str, Any]:
        _require_project(request, project_id, min_role="editor")
        try:
            return deliverables.rename_artifact(
                project_id,
                artifact_id,
                title=body.title,
                description=body.description,
            )
        except FileNotFoundError as exc:
            raise HTTPException(status_code=404, detail=str(exc)) from exc
        except ValueError as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from exc

    @app.get("/api/projects/{project_id}/artifacts/{artifact_id}/v{version}/preview")
    def preview_project_artifact(project_id: str, artifact_id: str, version: int, request: Request) -> dict[str, Any]:
        _require_project(request, project_id, min_role="viewer")
        try:
            return deliverables.preview_artifact(project_id, artifact_id, version)
        except FileNotFoundError as exc:
            raise HTTPException(status_code=404, detail=str(exc)) from exc

    @app.get("/api/projects/{project_id}/artifacts/{artifact_id}/v{version}/download")
    def download_project_artifact(
        project_id: str,
        artifact_id: str,
        version: int,
        request: Request,
        format: str = Query(default=""),
    ) -> FileResponse:
        from .risk_wrapper.engine import convert_docx_to_pdf

        _require_project(request, project_id, min_role="viewer")
        try:
            fp, dl_name, mt = deliverables.get_version_file(project_id, artifact_id, version)
            if format.strip().lower() == "pdf" and fp.suffix.lower() == ".docx":
                pdf_fp = convert_docx_to_pdf(fp)
                return FileResponse(pdf_fp, filename=f"{Path(dl_name).stem}.pdf", media_type="application/pdf")
            return FileResponse(fp, filename=dl_name, media_type=mt)
        except FileNotFoundError as exc:
            raise HTTPException(status_code=404, detail=str(exc)) from exc
        except RuntimeError as exc:
            raise HTTPException(status_code=500, detail=str(exc)) from exc

    @app.get("/api/projects/{project_id}/artifacts/{artifact_id}/v{version}/raw")
    def raw_project_artifact(project_id: str, artifact_id: str, version: int, request: Request) -> FileResponse:
        _require_project(request, project_id, min_role="viewer")
        try:
            fp, _, mt = deliverables.get_version_file(project_id, artifact_id, version)
            return FileResponse(fp, media_type=mt, headers={"Cache-Control": "private, max-age=3600"})
        except FileNotFoundError as exc:
            raise HTTPException(status_code=404, detail=str(exc)) from exc

    @app.get("/api/projects/{project_id}/artifacts/{artifact_id}/v{version}/figures/{filename}")
    def get_artifact_figure(project_id: str, artifact_id: str, version: int, filename: str, request: Request) -> FileResponse:
        _require_project(request, project_id, min_role="viewer")
        try:
            fp = deliverables.get_version_figure(project_id, artifact_id, version, filename)
            return FileResponse(fp, media_type="image/png", headers={"Cache-Control": "private, max-age=86400"})
        except (FileNotFoundError, ValueError) as exc:
            raise HTTPException(status_code=404, detail=str(exc)) from exc

    @app.delete("/api/projects/{project_id}/artifacts/{artifact_id}")
    def delete_project_artifact_all(project_id: str, artifact_id: str, request: Request) -> dict[str, Any]:
        _require_project(request, project_id, min_role="editor")
        try:
            return deliverables.delete_artifact(project_id, artifact_id, version=None)
        except FileNotFoundError as exc:
            raise HTTPException(status_code=404, detail=str(exc)) from exc

    @app.delete("/api/projects/{project_id}/artifacts/{artifact_id}/v{version}")
    def delete_project_artifact_version(project_id: str, artifact_id: str, version: int, request: Request) -> dict[str, Any]:
        _require_project(request, project_id, min_role="editor")
        try:
            return deliverables.delete_artifact(project_id, artifact_id, version=version)
        except FileNotFoundError as exc:
            raise HTTPException(status_code=404, detail=str(exc)) from exc

    @app.get("/api/projects/{project_id}/report-status")
    def report_status(project_id: str, request: Request) -> dict[str, Any]:
        _require_project(request, project_id, min_role="viewer")
        report_docx = _find_latest_report(project_id)
        report_st = report_docx.stat() if report_docx else None
        return {
            "exists": report_docx is not None,
            "filename": report_docx.name if report_docx else None,
            "path": str(report_docx) if report_docx else None,
            "updated_at": int(report_st.st_mtime) if report_st else None,
            "docx_sig": f"{report_st.st_mtime_ns}:{report_st.st_size}" if report_st else None,
            "download_url": (
                f"/georisk/api/projects/{project_id}/report-download"
                if report_docx
                else None
            ),
        }

    @app.get("/api/projects/{project_id}/report-download")
    def report_download(
        project_id: str,
        request: Request,
        format: str = Query(default=""),
        v: str = Query(default=""),
    ) -> FileResponse:
        from .risk_wrapper.engine import convert_docx_to_pdf

        _require_project(request, project_id, min_role="viewer")
        report_docx = _find_latest_report(project_id)
        if report_docx is None:
            raise HTTPException(status_code=404, detail="尚未生成评估报告")
        if format.strip().lower() == "pdf":
            try:
                pdf_fp = convert_docx_to_pdf(report_docx)
                return FileResponse(
                    pdf_fp,
                    filename=f"{report_docx.stem}.pdf",
                    media_type="application/pdf",
                    headers={"Cache-Control": "private, no-cache"},
                )
            except RuntimeError as exc:
                raise HTTPException(status_code=500, detail=str(exc)) from exc
        cache_hdr = "private, max-age=3600" if v.strip() else "private, no-cache"
        return FileResponse(
            report_docx,
            filename=report_docx.name,
            media_type="application/vnd.openxmlformats-officedocument.wordprocessingml.document",
            headers={"Cache-Control": cache_hdr},
        )

    @app.post("/api/projects/{project_id}/chat-attachments")
    async def upload_chat_attachment(
        project_id: str,
        request: Request,
        filename: str = Query(..., min_length=1),
        mime_type: str = Query(default=""),
    ) -> dict[str, Any]:
        _require_project(request, project_id, min_role="editor")
        import csv as _csv
        import io as _io
        import mimetypes
        import re as _re
        import subprocess
        import uuid as _uuid

        raw = await request.body()
        if not raw:
            raise HTTPException(status_code=400, detail="上传文件为空")
        if len(raw) > 50 * 1024 * 1024:
            raise HTTPException(status_code=400, detail="单个附件不能超过 50 MB")

        pdir = store.project_dir(project_id)
        up_dir = pdir / "outputs" / "chat_uploads"
        up_dir.mkdir(parents=True, exist_ok=True)

        orig_name = Path(filename).name.strip()
        clean_name = _re.sub(r'[\\/:*?"<>|\x00-\x1f]+', "_", orig_name).strip(" .") or "attachment.bin"
        ext = Path(clean_name).suffix.lower()
        att_id = f"att_{_uuid.uuid4().hex[:10]}"
        stored_name = f"{att_id}_{clean_name}"
        dest = up_dir / stored_name
        dest.write_bytes(raw)

        mt = (mime_type or "").strip() or (mimetypes.guess_type(clean_name)[0] or "application/octet-stream")
        kind = "file"
        if ext in {".png", ".jpg", ".jpeg", ".webp", ".gif", ".bmp"} or mt.startswith("image/"):
            kind = "image"
        elif ext in {".mp4", ".mov", ".webm", ".mkv", ".m4v"} or mt.startswith("video/"):
            kind = "video"

        url = f"/georisk/api/projects/{project_id}/chat-attachments/{stored_name}"
        meta: dict[str, Any] = {
            "attachment_id": att_id,
            "filename": orig_name,
            "stored_name": stored_name,
            "kind": kind,
            "mime_type": mt,
            "size_bytes": len(raw),
            "url": url,
            "local_path": str(dest),
            "extracted_text": "",
            "keyframes": [],
        }

        if kind == "image":
            try:
                from PIL import Image
                with Image.open(dest) as im:
                    meta["width"], meta["height"] = im.size
            except Exception:
                pass
        elif kind == "video":
            ffmpeg_bin = shutil.which("ffmpeg")
            if ffmpeg_bin:
                kf_pattern = up_dir / f"{att_id}_frame_%02d.jpg"
                try:
                    subprocess.run(
                        [
                            ffmpeg_bin, "-y", "-i", str(dest),
                            "-vf", "fps=1/5,scale='min(960,iw)':-2",
                            "-frames:v", "3", "-q:v", "4", str(kf_pattern),
                        ],
                        stdout=subprocess.DEVNULL,
                        stderr=subprocess.DEVNULL,
                        timeout=12,
                        check=False,
                    )
                    frames = sorted(up_dir.glob(f"{att_id}_frame_*.jpg"))
                    if not frames:
                        single_kf = up_dir / f"{att_id}_frame_01.jpg"
                        subprocess.run(
                            [ffmpeg_bin, "-y", "-i", str(dest), "-frames:v", "1", "-q:v", "4", str(single_kf)],
                            stdout=subprocess.DEVNULL,
                            stderr=subprocess.DEVNULL,
                            timeout=10,
                            check=False,
                        )
                        frames = [single_kf] if single_kf.is_file() else []
                    meta["keyframes"] = [
                        {
                            "filename": f.name,
                            "local_path": str(f),
                            "url": f"/georisk/api/projects/{project_id}/chat-attachments/{f.name}",
                        }
                        for f in frames
                    ]
                    if frames:
                        meta["poster_url"] = meta["keyframes"][0]["url"]
                except Exception:
                    pass
        else:
            # Extract concise text/summary for document files so LLM can inspect immediately
            try:
                if ext in {".md", ".markdown", ".txt", ".json", ".geojson"}:
                    meta["extracted_text"] = dest.read_text(encoding="utf-8", errors="replace")[:12000]
                elif ext == ".csv":
                    txt = dest.read_text(encoding="utf-8", errors="replace")
                    rows = [", ".join(r) for _, r in zip(range(80), _csv.reader(_io.StringIO(txt)))]
                    meta["extracted_text"] = "\n".join(rows)[:12000]
                elif ext == ".docx":
                    blocks = parse_docx_blocks(dest)
                    lines = []
                    for b in blocks[:80]:
                        if b.get("type") == "table":
                            lines.extend(" | ".join(r) for r in (b.get("rows") or [])[:25])
                        elif b.get("text"):
                            lines.append(b["text"])
                    meta["extracted_text"] = "\n".join(lines)[:12000]
                elif ext == ".pdf":
                    from pypdf import PdfReader
                    reader = PdfReader(str(dest))
                    pages_txt = []
                    for idx, pg in enumerate(reader.pages[:15]):
                        t = (pg.extract_text() or "").strip()
                        if t:
                            pages_txt.append(f"[第 {idx + 1} 页]\n{t}")
                    meta["page_count"] = len(reader.pages)
                    meta["extracted_text"] = "\n\n".join(pages_txt)[:12000]
                elif ext in {".xlsx", ".xls"}:
                    import openpyxl
                    wb = openpyxl.load_workbook(dest, read_only=True, data_only=True)
                    parts = []
                    for sname in wb.sheetnames[:4]:
                        ws = wb[sname]
                        parts.append(f"[工作表: {sname}]")
                        for idx, row in enumerate(ws.iter_rows(values_only=True)):
                            parts.append(" | ".join("" if v is None else str(v) for v in row))
                            if idx >= 40:
                                break
                    wb.close()
                    meta["extracted_text"] = "\n".join(parts)[:12000]
            except Exception:
                pass

        return {"ok": True, "attachment": meta}

    @app.get("/api/projects/{project_id}/chat-attachments/{filename}")
    def get_chat_attachment(project_id: str, filename: str, request: Request) -> FileResponse:
        import mimetypes
        _require_project(request, project_id, min_role="viewer")
        if "/" in filename or "\\" in filename or ".." in filename:
            raise HTTPException(status_code=400, detail="非法文件名")
        pdir = store.project_dir(project_id)
        fp = (pdir / "outputs" / "chat_uploads" / filename).resolve()
        root = (pdir / "outputs" / "chat_uploads").resolve()
        if not str(fp).startswith(str(root)) or not fp.is_file():
            raise HTTPException(status_code=404, detail="附件不存在")
        mt = mimetypes.guess_type(fp.name)[0] or "application/octet-stream"
        return FileResponse(fp, media_type=mt, headers={"Cache-Control": "private, max-age=86400"})

    return app


def main() -> None:
    import uvicorn

    cfg = GeoRiskSettings.from_env()
    host = os.environ.get("GEORISK_TILE_HOST", cfg.tile_host)
    port = int(os.environ.get("GEORISK_TILE_PORT", str(cfg.tile_port)))
    uvicorn.run(create_app(cfg), host=host, port=port, log_level="warning")


if __name__ == "__main__":
    main()
