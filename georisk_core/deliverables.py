from __future__ import annotations

import csv
import io
import json
import mimetypes
import re
import shutil
import time
import uuid
from pathlib import Path
from typing import Any

from .project_store import ProjectStore


KIND_LABELS: dict[str, str] = {
    "report": "评估报告",
    "document": "分析文档",
    "inventory": "隐患台账",
    "stats": "空间统计",
}

FIGURE_LABELS: dict[str, str] = {
    "04_roc_pr_curves.png": "ROC / PR 验证曲线",
    "03_feature_importance.png": "致灾因子重要性排序",
    "02_class_fractions.png": "五级易发性面积占比",
    "01_validation_calibration.png": "概率校准与验证诊断",
}


def parse_docx_blocks(docx_path: Path) -> list[dict[str, Any]]:
    """Extract headings, paragraphs, and tables from a Word .docx file."""
    blocks: list[dict[str, Any]] = []
    try:
        from docx import Document
        from docx.oxml.table import CT_Tbl
        from docx.oxml.text.paragraph import CT_P
        from docx.table import Table
        from docx.text.paragraph import Paragraph

        doc = Document(str(docx_path))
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
                rows = [[cell.text.strip() for cell in row.cells] for row in tbl.rows]
                if rows:
                    blocks.append({"type": "table", "rows": rows[:60]})
            if len(blocks) >= 160:
                break
    except Exception as exc:
        blocks = [{"type": "p", "text": f"报告在线解析失败（可直接下载原文件查看）：{exc}"}]
    return blocks


def _sanitize_filename(name: str, default_ext: str = ".md") -> str:
    base = Path(name or "").name.strip()
    base = re.sub(r'[\\/:*?"<>|\x00-\x1f]+', "_", base).strip(" .")
    if not base:
        base = f"deliverable{default_ext}"
    if "." not in base:
        base = f"{base}{default_ext}"
    return base[:140]


def _infer_kind(kind: str | None, filename: str) -> str:
    k = (kind or "").strip().lower()
    if k in KIND_LABELS:
        return k
    ext = Path(filename).suffix.lower()
    if ext in {".docx", ".doc", ".pdf"}:
        return "report"
    if ext in {".geojson", ".gpkg", ".shp", ".kml"}:
        return "inventory"
    if ext in {".csv", ".xlsx", ".xls", ".json"}:
        return "stats"
    return "document"


def _guess_mime(filename: str) -> str:
    ext = Path(filename).suffix.lower()
    custom = {
        ".md": "text/markdown; charset=utf-8",
        ".markdown": "text/markdown; charset=utf-8",
        ".geojson": "application/geo+json; charset=utf-8",
        ".docx": "application/vnd.openxmlformats-officedocument.wordprocessingml.document",
        ".csv": "text/csv; charset=utf-8",
        ".json": "application/json; charset=utf-8",
        ".pdf": "application/pdf",
    }
    if ext in custom:
        return custom[ext]
    mt, _ = mimetypes.guess_type(filename)
    return mt or "application/octet-stream"


def read_active_context(projects_root: Path) -> dict[str, Any]:
    """Read best-effort live chat session context written by the web gateway."""
    ctx_file = projects_root / ".active_context.json"
    if not ctx_file.is_file():
        return {}
    try:
        data = json.loads(ctx_file.read_text(encoding="utf-8"))
        return data if isinstance(data, dict) else {}
    except Exception:
        return {}


class DeliverablesService:
    """Syfo-style Artifact store: conversation-produced, same-object multi-version deliverables."""

    def __init__(self, store: ProjectStore) -> None:
        self.store = store

    def _artifacts_root(self, project_id: str) -> Path:
        root = self.store.project_dir(project_id) / "outputs" / "artifacts"
        root.mkdir(parents=True, exist_ok=True)
        return root

    def _registry_path(self, project_id: str) -> Path:
        return self._artifacts_root(project_id) / "registry.json"

    def _read_registry(self, project_id: str) -> dict[str, Any]:
        db = getattr(self.store, "db", None)
        if db is not None:
            with db.connection() as conn:
                art_rows = conn.execute(
                    "SELECT * FROM artifacts WHERE project_id = %s ORDER BY updated_at DESC",
                    (project_id,),
                ).fetchall()
                if art_rows:
                    ver_rows = conn.execute(
                        """
                        SELECT v.*
                        FROM artifact_versions v
                        JOIN artifacts a ON a.artifact_id = v.artifact_id
                        WHERE a.project_id = %s
                        ORDER BY v.artifact_id, v.version ASC
                        """,
                        (project_id,),
                    ).fetchall()
                    vers_by_aid: dict[str, list[dict[str, Any]]] = {}
                    for vr in ver_rows:
                        vers_by_aid.setdefault(str(vr["artifact_id"]), []).append({
                            "version": int(vr["version"]),
                            "version_label": vr["version_label"],
                            "filename": vr["filename"],
                            "mime_type": vr["mime_type"],
                            "size_bytes": int(vr["size_bytes"]),
                            "note": vr["note"],
                            "created_by": vr["created_by"],
                            "created_at": int(vr["created_at"]),
                            "session_id": vr["session_id"],
                            "extra_files": list(vr.get("extra_files") or []),
                        })
                    items = []
                    for ar in art_rows:
                        aid = str(ar["artifact_id"])
                        items.append({
                            "artifact_id": aid,
                            "project_id": str(ar["project_id"]),
                            "title": ar["title"],
                            "kind": ar["kind"],
                            "description": ar["description"],
                            "session_id": ar["session_id"],
                            "session_title": ar["session_title"],
                            "created_by": ar["created_by"],
                            "created_at": int(ar["created_at"]),
                            "updated_at": int(ar["updated_at"]),
                            "current_version": int(ar["current_version"]),
                            "versions": vers_by_aid.get(aid, []),
                        })
                    return {"artifacts": items}
            # One-time auto-migration if disk registry.json already exists
            rp = self._registry_path(project_id)
            if rp.is_file():
                try:
                    disk_data = json.loads(rp.read_text(encoding="utf-8"))
                    if isinstance(disk_data, dict) and disk_data.get("artifacts"):
                        self._write_registry(project_id, disk_data)
                        return disk_data
                except json.JSONDecodeError:
                    pass
            return {"artifacts": []}

        rp = self._registry_path(project_id)
        if not rp.is_file():
            return {"artifacts": []}
        try:
            data = json.loads(rp.read_text(encoding="utf-8"))
            if isinstance(data, dict) and isinstance(data.get("artifacts"), list):
                return data
        except json.JSONDecodeError:
            pass
        return {"artifacts": []}

    def _write_registry(self, project_id: str, data: dict[str, Any]) -> None:
        db = getattr(self.store, "db", None)
        if db is not None:
            arts = data.get("artifacts") or []
            keep_ids = {str(a["artifact_id"]) for a in arts if a.get("artifact_id")}
            with db.connection() as conn:
                existing = conn.execute(
                    "SELECT artifact_id FROM artifacts WHERE project_id = %s",
                    (project_id,),
                ).fetchall()
                for row in existing:
                    if str(row["artifact_id"]) not in keep_ids:
                        conn.execute("DELETE FROM artifacts WHERE artifact_id = %s", (row["artifact_id"],))
                for a in arts:
                    aid = str(a["artifact_id"])
                    conn.execute(
                        """
                        INSERT INTO artifacts
                            (artifact_id, project_id, title, kind, description, session_id,
                             session_title, created_by, created_at, updated_at, current_version)
                        VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s)
                        ON CONFLICT (artifact_id) DO UPDATE SET
                            title = EXCLUDED.title,
                            kind = EXCLUDED.kind,
                            description = EXCLUDED.description,
                            session_id = EXCLUDED.session_id,
                            session_title = EXCLUDED.session_title,
                            updated_at = EXCLUDED.updated_at,
                            current_version = EXCLUDED.current_version
                        """,
                        (
                            aid,
                            project_id,
                            str(a.get("title") or aid),
                            str(a.get("kind") or "document"),
                            str(a.get("description") or ""),
                            str(a.get("session_id") or ""),
                            str(a.get("session_title") or ""),
                            str(a.get("created_by") or "Agent"),
                            int(a.get("created_at") or int(time.time())),
                            int(a.get("updated_at") or int(time.time())),
                            int(a.get("current_version") or 1),
                        ),
                    )
                    conn.execute("DELETE FROM artifact_versions WHERE artifact_id = %s", (aid,))
                    for v in a.get("versions") or []:
                        conn.execute(
                            """
                            INSERT INTO artifact_versions
                                (artifact_id, version, version_label, filename, mime_type,
                                 size_bytes, note, created_by, created_at, session_id, extra_files)
                            VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s::jsonb)
                            """,
                            (
                                aid,
                                int(v["version"]),
                                str(v.get("version_label") or f"v{v['version']}"),
                                str(v.get("filename") or ""),
                                str(v.get("mime_type") or ""),
                                int(v.get("size_bytes") or 0),
                                str(v.get("note") or ""),
                                str(v.get("created_by") or "Agent"),
                                int(v.get("created_at") or int(time.time())),
                                str(v.get("session_id") or ""),
                                json.dumps(list(v.get("extra_files") or []), ensure_ascii=False),
                            ),
                        )
        rp = self._registry_path(project_id)
        tmp = rp.with_suffix(".json.tmp")
        tmp.write_text(json.dumps(data, ensure_ascii=False, indent=2), encoding="utf-8")
        tmp.replace(rp)

    def find_latest_report(self, project_id: str) -> Path | None:
        pdir = self.store.project_dir(project_id)
        reports_dir = pdir / "outputs" / "susceptibility_run" / "reports"
        if not reports_dir.is_dir():
            return None
        preferred = reports_dir / "地质灾害评价报告.docx"
        if preferred.is_file():
            return preferred
        docx_files = sorted(reports_dir.glob("*.docx"), key=lambda p: p.stat().st_mtime, reverse=True)
        return docx_files[0] if docx_files else None

    def _decorate_artifact(self, project_id: str, item: dict[str, Any]) -> dict[str, Any]:
        aid = item["artifact_id"]
        raw_versions = item.get("versions") or []
        versions_desc = sorted(raw_versions, key=lambda v: int(v.get("version", 0)), reverse=True)
        decorated_versions = []
        for v in versions_desc:
            ver = int(v["version"])
            decorated_versions.append({
                **v,
                "version": ver,
                "version_label": v.get("version_label") or f"v{ver}",
                "download_url": f"/georisk/api/projects/{project_id}/artifacts/{aid}/v{ver}/download",
                "raw_url": f"/georisk/api/projects/{project_id}/artifacts/{aid}/v{ver}/raw",
                "preview_url": f"/georisk/api/projects/{project_id}/artifacts/{aid}/v{ver}/preview",
            })
        latest = decorated_versions[0] if decorated_versions else None
        kind = item.get("kind") or "document"
        return {
            "artifact_id": aid,
            "project_id": project_id,
            "title": item.get("title") or (latest["filename"] if latest else aid),
            "kind": kind,
            "kind_label": KIND_LABELS.get(kind, "分析文档"),
            "description": item.get("description") or "",
            "session_id": item.get("session_id") or "",
            "session_title": item.get("session_title") or "",
            "created_by": item.get("created_by") or "Agent",
            "created_at": int(item.get("created_at") or (latest["created_at"] if latest else 0)),
            "updated_at": int(item.get("updated_at") or (latest["created_at"] if latest else 0)),
            "current_version": latest["version"] if latest else 0,
            "version_label": latest["version_label"] if latest else "v0",
            "version_count": len(decorated_versions),
            "filename": latest["filename"] if latest else "",
            "mime_type": latest.get("mime_type", "") if latest else "",
            "size_bytes": int(latest.get("size_bytes", 0)) if latest else 0,
            "latest_note": latest.get("note", "") if latest else "",
            "download_url": latest["download_url"] if latest else None,
            "raw_url": latest["raw_url"] if latest else None,
            "preview_url": latest["preview_url"] if latest else None,
            "versions": decorated_versions,
        }

    def _store_version_files(
        self,
        snap_dir: Path,
        *,
        filename: str,
        content_text: str | None = None,
        content_bytes: bytes | None = None,
        source_path: Path | None = None,
        extra_sources: dict[str, Path] | None = None,
    ) -> tuple[str, int, list[str]]:
        snap_dir.mkdir(parents=True, exist_ok=True)
        safe_name = _sanitize_filename(filename)
        dest = snap_dir / safe_name

        if source_path is not None:
            if not source_path.is_file():
                raise FileNotFoundError(f"源文件不存在：{source_path}")
            shutil.copy2(source_path, dest)
        elif content_bytes is not None:
            dest.write_bytes(content_bytes)
        elif content_text is not None:
            dest.write_text(content_text, encoding="utf-8")
        else:
            raise ValueError("必须提供 content_text、content_bytes 或 source_path 之一")

        extra_files: list[str] = []
        if extra_sources:
            for rel, src_fp in extra_sources.items():
                if not src_fp or not src_fp.is_file():
                    continue
                clean_rel = Path(rel).as_posix().lstrip("/")
                if ".." in clean_rel.split("/"):
                    continue
                target = (snap_dir / clean_rel).resolve()
                if not str(target).startswith(str(snap_dir.resolve())):
                    continue
                target.parent.mkdir(parents=True, exist_ok=True)
                shutil.copy2(src_fp, target)
                extra_files.append(clean_rel)

        return safe_name, int(dest.stat().st_size), extra_files

    def declare_artifact(
        self,
        project_id: str,
        *,
        title: str,
        kind: str | None = None,
        filename: str | None = None,
        content_text: str | None = None,
        content_bytes: bytes | None = None,
        source_path: Path | None = None,
        description: str = "",
        note: str = "初稿生成",
        created_by: str = "",
        session_id: str | None = None,
        session_title: str | None = None,
        extra_sources: dict[str, Path] | None = None,
    ) -> dict[str, Any]:
        clean_title = (title or "").strip()
        if not clean_title:
            raise ValueError("成果标题不能为空")

        ctx = read_active_context(self.store.settings.projects_root)
        eff_session_id = (session_id if session_id is not None else ctx.get("session_id")) or ""
        eff_session_title = (session_title if session_title is not None else ctx.get("session_title")) or ""
        eff_actor = (created_by or ctx.get("actor") or "Agent").strip()

        if filename:
            raw_fname = filename
        elif source_path is not None:
            raw_fname = source_path.name
        else:
            raw_fname = f"{clean_title}.md"
        safe_fname = _sanitize_filename(raw_fname, default_ext=".md")
        eff_kind = _infer_kind(kind, safe_fname)

        aid = f"art_{time.strftime('%Y%m%d')}_{uuid.uuid4().hex[:6]}"
        snap_dir = self._artifacts_root(project_id) / aid / "v1"
        stored_name, size_bytes, extra_files = self._store_version_files(
            snap_dir,
            filename=safe_fname,
            content_text=content_text,
            content_bytes=content_bytes,
            source_path=source_path,
            extra_sources=extra_sources,
        )

        now = int(time.time())
        ver_entry = {
            "version": 1,
            "version_label": "v1",
            "filename": stored_name,
            "mime_type": _guess_mime(stored_name),
            "size_bytes": size_bytes,
            "note": (note or "初稿生成").strip(),
            "created_by": eff_actor,
            "created_at": now,
            "session_id": eff_session_id,
            "extra_files": extra_files,
        }
        artifact_obj = {
            "artifact_id": aid,
            "project_id": project_id,
            "title": clean_title,
            "kind": eff_kind,
            "description": (description or "").strip(),
            "session_id": eff_session_id,
            "session_title": eff_session_title,
            "created_by": eff_actor,
            "created_at": now,
            "updated_at": now,
            "current_version": 1,
            "versions": [ver_entry],
        }

        reg = self._read_registry(project_id)
        reg.setdefault("artifacts", []).append(artifact_obj)
        self._write_registry(project_id, reg)

        decorated = self._decorate_artifact(project_id, artifact_obj)
        return {"ok": True, "artifact": decorated, "version": decorated["versions"][0]}

    def revise_artifact(
        self,
        project_id: str,
        artifact_id: str,
        *,
        filename: str | None = None,
        content_text: str | None = None,
        content_bytes: bytes | None = None,
        source_path: Path | None = None,
        title: str | None = None,
        description: str | None = None,
        note: str = "内容修订",
        created_by: str = "",
        session_id: str | None = None,
        extra_sources: dict[str, Path] | None = None,
    ) -> dict[str, Any]:
        reg = self._read_registry(project_id)
        target = next((a for a in reg.get("artifacts", []) if a.get("artifact_id") == artifact_id), None)
        if target is None:
            raise FileNotFoundError(f"成果不存在：{artifact_id}")

        ctx = read_active_context(self.store.settings.projects_root)
        eff_session_id = (session_id if session_id is not None else ctx.get("session_id")) or target.get("session_id") or ""
        eff_actor = (created_by or ctx.get("actor") or "Agent").strip()

        existing_versions = target.get("versions") or []
        prev_latest = max(existing_versions, key=lambda v: int(v.get("version", 0))) if existing_versions else None
        next_ver = (int(prev_latest["version"]) + 1) if prev_latest else 1

        if filename:
            raw_fname = filename
        elif source_path is not None:
            raw_fname = source_path.name
        elif prev_latest and prev_latest.get("filename"):
            raw_fname = prev_latest["filename"]
        else:
            raw_fname = f"{target.get('title', artifact_id)}.md"

        snap_dir = self._artifacts_root(project_id) / artifact_id / f"v{next_ver}"
        stored_name, size_bytes, extra_files = self._store_version_files(
            snap_dir,
            filename=raw_fname,
            content_text=content_text,
            content_bytes=content_bytes,
            source_path=source_path,
            extra_sources=extra_sources,
        )

        now = int(time.time())
        ver_entry = {
            "version": next_ver,
            "version_label": f"v{next_ver}",
            "filename": stored_name,
            "mime_type": _guess_mime(stored_name),
            "size_bytes": size_bytes,
            "note": (note or f"修订 v{next_ver}").strip(),
            "created_by": eff_actor,
            "created_at": now,
            "session_id": eff_session_id,
            "extra_files": extra_files,
        }
        target.setdefault("versions", []).append(ver_entry)
        target["current_version"] = next_ver
        target["updated_at"] = now
        if title is not None and title.strip():
            target["title"] = title.strip()
        if description is not None:
            target["description"] = description.strip()
        if not target.get("session_id") and eff_session_id:
            target["session_id"] = eff_session_id

        self._write_registry(project_id, reg)
        decorated = self._decorate_artifact(project_id, target)
        return {"ok": True, "artifact": decorated, "version": decorated["versions"][0]}

    def declare_from_susceptibility_report(
        self,
        project_id: str,
        *,
        title: str | None = None,
        description: str = "",
        note: str = "区域易发性评价报告生成",
        created_by: str = "",
        session_id: str | None = None,
        session_title: str | None = None,
        revise_artifact_id: str | None = None,
    ) -> dict[str, Any]:
        pdir = self.store.project_dir(project_id)
        report_docx = self.find_latest_report(project_id)
        if report_docx is None:
            raise FileNotFoundError("未找到最新生成的 Word 评价报告")

        extra: dict[str, Path] = {}
        eval_json = pdir / "outputs" / "susceptibility_run" / "reports" / "evaluation_summary.json"
        if eval_json.is_file():
            extra["evaluation_summary.json"] = eval_json
        fig_dir = pdir / "outputs" / "susceptibility_run" / "figures"
        if fig_dir.is_dir():
            for fn in FIGURE_LABELS:
                fp = fig_dir / fn
                if fp.is_file():
                    extra[f"figures/{fn}"] = fp

        proj_meta = self.store.get_project_meta(project_id)
        proj_name = (proj_meta or {}).get("name") or project_id
        eff_title = (title or f"{proj_name}地质灾害易发性评价报告").strip()
        eff_desc = description or "基于空间交叉验证与五级易发性区划生成的 Word 评价报告（含验证图表）"

        if revise_artifact_id:
            return self.revise_artifact(
                project_id,
                revise_artifact_id,
                filename=report_docx.name,
                source_path=report_docx,
                title=title,
                description=description or None,
                note=note,
                created_by=created_by,
                session_id=session_id,
                extra_sources=extra,
            )
        return self.declare_artifact(
            project_id,
            title=eff_title,
            kind="report",
            filename=report_docx.name,
            source_path=report_docx,
            description=eff_desc,
            note=note,
            created_by=created_by,
            session_id=session_id,
            session_title=session_title,
            extra_sources=extra,
        )

    def declare_from_output_snapshot(
        self,
        project_id: str,
        *,
        source_key: str,
        title: str | None = None,
        description: str = "",
        note: str = "对话分析成果快照",
        created_by: str = "",
        session_id: str | None = None,
        session_title: str | None = None,
        revise_artifact_id: str | None = None,
    ) -> dict[str, Any]:
        """Snapshot an existing tool output (report_docx / insar_candidates / last_stats_roi) as an artifact."""
        if source_key == "report_docx":
            return self.declare_from_susceptibility_report(
                project_id,
                title=title,
                description=description,
                note=note,
                created_by=created_by,
                session_id=session_id,
                session_title=session_title,
                revise_artifact_id=revise_artifact_id,
            )
        pdir = self.store.project_dir(project_id)
        if source_key == "risk_brief_docx":
            src = pdir / "outputs" / "susceptibility_run" / "reports" / "地质灾害风险简报.docx"
            if not src.is_file():
                raise FileNotFoundError("当前研究区尚未生成乡镇风险简报，请先调用 risk_generate_brief")
            extra: dict[str, Path] = {}
            payload_p = pdir / "outputs" / "susceptibility_run" / "reports" / "risk_brief_payload.json"
            if payload_p.is_file():
                extra["risk_brief_payload.json"] = payload_p
            map_p = pdir / "outputs" / "susceptibility_run" / "reports" / "risk_brief_map.png"
            if map_p.is_file():
                extra["figures/risk_brief_map.png"] = map_p
            eff_title = (title or f"区域地质灾害乡镇风险简报（{time.strftime('%m-%d %H:%M')}）").strip()
            if revise_artifact_id:
                return self.revise_artifact(
                    project_id,
                    revise_artifact_id,
                    filename=src.name,
                    source_path=src,
                    title=title,
                    description=description or None,
                    note=note,
                    created_by=created_by,
                    session_id=session_id,
                    extra_sources=extra,
                )
            return self.declare_artifact(
                project_id,
                title=eff_title,
                kind="report",
                filename=src.name,
                source_path=src,
                description=description or "按乡镇/行政单元统计的地质灾害风险简报（Word，支持一键导出 PDF）",
                note=note,
                created_by=created_by,
                session_id=session_id,
                session_title=session_title,
                extra_sources=extra,
            )
        if source_key == "insar_candidates":
            src = pdir / "outputs" / "insar_candidates.geojson"
            if not src.is_file():
                raise FileNotFoundError("当前研究区尚未生成 InSAR 活动滑坡复核台账")
            extra: dict[str, Path] = {}
            rev = pdir / "outputs" / "landslide_reviews.json"
            if rev.is_file():
                extra["landslide_reviews.json"] = rev
            eff_title = (title or f"InSAR 活动滑坡复核台账（{time.strftime('%m-%d %H:%M')}）").strip()
            if revise_artifact_id:
                return self.revise_artifact(
                    project_id,
                    revise_artifact_id,
                    filename="insar_candidates.geojson",
                    source_path=src,
                    title=title,
                    description=description or None,
                    note=note,
                    created_by=created_by,
                    session_id=session_id,
                    extra_sources=extra,
                )
            return self.declare_artifact(
                project_id,
                title=eff_title,
                kind="inventory",
                filename="insar_candidates.geojson",
                source_path=src,
                description=description or "InSAR 形变异常聚类与人工复核台账快照",
                note=note,
                created_by=created_by,
                session_id=session_id,
                session_title=session_title,
                extra_sources=extra,
            )
        if source_key == "last_stats_roi":
            src = pdir / "outputs" / "last_stats_roi.geojson"
            if not src.is_file():
                raise FileNotFoundError("当前研究区尚未运行多图层空间统计")
            eff_title = (title or f"多 GIS 联合空间统计区（{time.strftime('%m-%d %H:%M')}）").strip()
            if revise_artifact_id:
                return self.revise_artifact(
                    project_id,
                    revise_artifact_id,
                    filename="last_stats_roi.geojson",
                    source_path=src,
                    title=title,
                    description=description or None,
                    note=note,
                    created_by=created_by,
                    session_id=session_id,
                )
            return self.declare_artifact(
                project_id,
                title=eff_title,
                kind="stats",
                filename="last_stats_roi.geojson",
                source_path=src,
                description=description or "多图层联合空间统计边界与汇总快照",
                note=note,
                created_by=created_by,
                session_id=session_id,
                session_title=session_title,
            )
        raise ValueError(f"不支持的产出快照类型：{source_key}")

    def list_artifacts(
        self,
        project_id: str,
        *,
        q: str = "",
        kind: str = "all",
        created_by: str = "all",
        session_id: str = "",
        sort: str = "updated_desc",
        page: int = 1,
        page_size: int = 20,
    ) -> dict[str, Any]:
        reg = self._read_registry(project_id)
        all_items = [self._decorate_artifact(project_id, a) for a in reg.get("artifacts", []) if a.get("versions")]

        counts_by_kind: dict[str, int] = {"all": len(all_items), **{k: 0 for k in KIND_LABELS}}
        authors_set: set[str] = set()
        for it in all_items:
            k = it["kind"]
            counts_by_kind[k] = counts_by_kind.get(k, 0) + 1
            if it["created_by"]:
                authors_set.add(it["created_by"])

        filtered = all_items
        if kind and kind != "all":
            filtered = [it for it in filtered if it["kind"] == kind]
        if created_by and created_by != "all":
            filtered = [it for it in filtered if it["created_by"] == created_by]
        if session_id:
            filtered = [
                it for it in filtered
                if it["session_id"] == session_id
                or any(v.get("session_id") == session_id for v in it["versions"])
            ]
        q_norm = (q or "").strip().lower()
        if q_norm:
            def _matches(it: dict[str, Any]) -> bool:
                hay = " ".join([
                    it.get("title", ""),
                    it.get("description", ""),
                    it.get("filename", ""),
                    it.get("session_title", ""),
                    it.get("created_by", ""),
                    it.get("latest_note", ""),
                ]).lower()
                return all(tok in hay for tok in q_norm.split())
            filtered = [it for it in filtered if _matches(it)]

        if sort == "created_desc":
            filtered.sort(key=lambda x: (x["created_at"], x["artifact_id"]), reverse=True)
        elif sort == "title_asc":
            filtered.sort(key=lambda x: (x["title"].lower(), -x["updated_at"]))
        else:
            filtered.sort(key=lambda x: (x["updated_at"], x["artifact_id"]), reverse=True)

        total = len(filtered)
        ps = max(1, min(100, int(page_size or 20)))
        total_pages = max(1, (total + ps - 1) // ps)
        pg = max(1, min(total_pages, int(page or 1)))
        start = (pg - 1) * ps
        page_items = filtered[start : start + ps]

        return {
            "project_id": project_id,
            "total": total,
            "total_all": len(all_items),
            "page": pg,
            "page_size": ps,
            "total_pages": total_pages,
            "counts_by_kind": counts_by_kind,
            "authors": sorted(authors_set),
            "items": page_items,
        }

    def get_artifact(self, project_id: str, artifact_id: str) -> dict[str, Any]:
        reg = self._read_registry(project_id)
        target = next((a for a in reg.get("artifacts", []) if a.get("artifact_id") == artifact_id), None)
        if target is None:
            raise FileNotFoundError(f"成果不存在：{artifact_id}")
        return self._decorate_artifact(project_id, target)

    def _resolve_version(
        self, project_id: str, artifact_id: str, version: int | None = None
    ) -> tuple[dict[str, Any], dict[str, Any], Path]:
        art = self.get_artifact(project_id, artifact_id)
        if not art["versions"]:
            raise FileNotFoundError("成果暂无可用版本")
        if version is None:
            ver_obj = art["versions"][0]
        else:
            ver_obj = next((v for v in art["versions"] if v["version"] == int(version)), None)
            if ver_obj is None:
                raise FileNotFoundError(f"成果版本不存在：v{version}")
        snap_dir = self._artifacts_root(project_id) / artifact_id / f"v{ver_obj['version']}"
        return art, ver_obj, snap_dir

    def get_version_file(
        self, project_id: str, artifact_id: str, version: int | None = None
    ) -> tuple[Path, str, str]:
        _, ver_obj, snap_dir = self._resolve_version(project_id, artifact_id, version)
        fp = snap_dir / ver_obj["filename"]
        if not fp.is_file():
            raise FileNotFoundError("成果归档文件不存在")
        return fp, ver_obj["filename"], ver_obj.get("mime_type") or _guess_mime(ver_obj["filename"])

    def get_version_figure(
        self, project_id: str, artifact_id: str, version: int, filename: str
    ) -> Path:
        if "/" in filename or "\\" in filename or ".." in filename:
            raise ValueError("非法图表文件名")
        _, ver_obj, snap_dir = self._resolve_version(project_id, artifact_id, version)
        fp = snap_dir / "figures" / filename
        if not fp.is_file():
            raise FileNotFoundError("归档图表不存在")
        return fp

    def preview_artifact(
        self, project_id: str, artifact_id: str, version: int | None = None
    ) -> dict[str, Any]:
        art, ver_obj, snap_dir = self._resolve_version(project_id, artifact_id, version)
        fp = snap_dir / ver_obj["filename"]
        if not fp.is_file():
            raise FileNotFoundError("成果文件不存在")

        ext = fp.suffix.lower()
        ver_num = ver_obj["version"]
        base: dict[str, Any] = {
            "artifact": art,
            "version": ver_obj,
            "filename": ver_obj["filename"],
            "download_url": ver_obj["download_url"],
            "raw_url": ver_obj["raw_url"],
        }

        if ext in {".md", ".markdown", ".txt"}:
            txt = fp.read_text(encoding="utf-8", errors="replace")
            return {
                **base,
                "preview_type": "markdown",
                "content": txt[:200_000],
                "truncated": len(txt) > 200_000,
            }

        if ext == ".docx":
            eval_path = snap_dir / "evaluation_summary.json"
            evaluation = json.loads(eval_path.read_text(encoding="utf-8")) if eval_path.is_file() else None
            figures = []
            fig_dir = snap_dir / "figures"
            if fig_dir.is_dir():
                for fn, label in FIGURE_LABELS.items():
                    ffp = fig_dir / fn
                    if ffp.is_file():
                        figures.append({
                            "filename": fn,
                            "label": label,
                            "url": f"/georisk/api/projects/{project_id}/artifacts/{artifact_id}/v{ver_num}/figures/{fn}",
                        })
            return {
                **base,
                "preview_type": "docx",
                "blocks": parse_docx_blocks(fp),
                "evaluation": evaluation,
                "figures": figures,
            }

        if ext == ".geojson":
            try:
                fc = json.loads(fp.read_text(encoding="utf-8"))
                feats = fc.get("features") if isinstance(fc, dict) else []
                feats = feats if isinstance(feats, list) else []
                rows = []
                for idx, f in enumerate(feats[:100]):
                    props = f.get("properties") if isinstance(f, dict) else {}
                    geom = (f.get("geometry") or {}).get("type", "") if isinstance(f, dict) else ""
                    rows.append({"#": idx + 1, "几何类型": geom, **(props or {})})
                return {
                    **base,
                    "preview_type": "geojson",
                    "feature_count": len(feats),
                    "rows": rows,
                    "geojson": fc if fp.stat().st_size <= 512 * 1024 else None,
                }
            except Exception as exc:
                return {**base, "preview_type": "text", "content": f"GeoJSON 解析失败：{exc}"}

        if ext == ".csv":
            txt = fp.read_text(encoding="utf-8", errors="replace")
            reader = csv.reader(io.StringIO(txt))
            rows = []
            for idx, r in enumerate(reader):
                rows.append(r)
                if idx >= 200:
                    break
            return {**base, "preview_type": "table", "rows": rows}

        if ext in {".xlsx", ".xls"}:
            try:
                import openpyxl
                wb = openpyxl.load_workbook(fp, read_only=True, data_only=True)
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

        if ext == ".json":
            txt = fp.read_text(encoding="utf-8", errors="replace")
            try:
                pretty = json.dumps(json.loads(txt), ensure_ascii=False, indent=2)
            except Exception:
                pretty = txt
            return {**base, "preview_type": "json", "content": pretty[:120_000]}

        if ext in {".png", ".jpg", ".jpeg", ".webp", ".gif"}:
            return {**base, "preview_type": "image"}

        if ext == ".pdf":
            return {**base, "preview_type": "pdf"}

        return {**base, "preview_type": "binary"}

    def rename_artifact(
        self,
        project_id: str,
        artifact_id: str,
        *,
        title: str | None = None,
        description: str | None = None,
    ) -> dict[str, Any]:
        reg = self._read_registry(project_id)
        target = next((a for a in reg.get("artifacts", []) if a.get("artifact_id") == artifact_id), None)
        if target is None:
            raise FileNotFoundError(f"成果不存在：{artifact_id}")
        if title is not None:
            clean = title.strip()
            if not clean:
                raise ValueError("成果标题不能为空")
            target["title"] = clean
        if description is not None:
            target["description"] = description.strip()
        target["updated_at"] = int(time.time())
        self._write_registry(project_id, reg)
        return {"ok": True, "artifact": self._decorate_artifact(project_id, target)}

    def delete_artifact(
        self,
        project_id: str,
        artifact_id: str,
        version: int | None = None,
    ) -> dict[str, Any]:
        reg = self._read_registry(project_id)
        artifacts: list[dict[str, Any]] = reg.get("artifacts", [])
        target = next((a for a in artifacts if a.get("artifact_id") == artifact_id), None)
        if target is None:
            raise FileNotFoundError(f"成果不存在：{artifact_id}")

        art_dir = self._artifacts_root(project_id) / artifact_id
        if version is None:
            if art_dir.is_dir():
                shutil.rmtree(art_dir, ignore_errors=True)
            reg["artifacts"] = [a for a in artifacts if a.get("artifact_id") != artifact_id]
            self._write_registry(project_id, reg)
            return {"ok": True, "deleted_artifact_id": artifact_id, "deleted_all": True}

        ver_num = int(version)
        before = len(target.get("versions", []))
        target["versions"] = [v for v in target.get("versions", []) if int(v.get("version", 0)) != ver_num]
        if len(target["versions"]) == before:
            raise FileNotFoundError(f"成果版本不存在：v{ver_num}")

        vdir = art_dir / f"v{ver_num}"
        if vdir.is_dir():
            shutil.rmtree(vdir, ignore_errors=True)

        if not target["versions"]:
            if art_dir.is_dir():
                shutil.rmtree(art_dir, ignore_errors=True)
            reg["artifacts"] = [a for a in artifacts if a.get("artifact_id") != artifact_id]
        else:
            latest = max(target["versions"], key=lambda v: int(v.get("version", 0)))
            target["current_version"] = int(latest["version"])
            target["updated_at"] = int(latest.get("created_at", time.time()))
        self._write_registry(project_id, reg)
        return {"ok": True, "deleted_artifact_id": artifact_id, "deleted_version": ver_num}
