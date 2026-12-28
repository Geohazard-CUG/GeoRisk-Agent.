from __future__ import annotations

import shutil
from pathlib import Path
from typing import Any

from ..config import GeoRiskSettings
from ..db import get_db
from .parser import parse_document
from .store import KBStore, PostgresKBStore

PUBLIC_LIBRARIES: dict[str, tuple[str, str]] = {
    "standards": ("公共规范与标准库", "国标、行业标准、团体标准（如 DZ/T、T/CAGHP）与技术细则（系统管理员维护，全员只读）"),
    "general": ("地灾通用知识库", "地质灾害机理、易发性/风险评价方法、教材与研究论文（系统管理员维护，全员只读）"),
}

LEGACY_LIBRARIES: dict[str, tuple[str, str]] = {
    "projects": ("历史共享资料库（兼容）", "早期未绑定项目的历史资料目录（仅系统管理员可见）"),
}

LIBRARY_DESCRIPTIONS: dict[str, tuple[str, str]] = {
    **PUBLIC_LIBRARIES,
    **LEGACY_LIBRARIES,
}


def is_public_kb(kb_id: str) -> bool:
    return kb_id in PUBLIC_LIBRARIES


def parse_project_kb_id(kb_id: str) -> str | None:
    if isinstance(kb_id, str) and kb_id.startswith("project:"):
        pid = kb_id.split(":", 1)[1].strip()
        if pid and "/" not in pid and "\\" not in pid and ".." not in pid:
            return pid
    return None


class KBService:
    """High-level Syfo-style No-RAG Knowledge Base service."""

    def __init__(self, settings: GeoRiskSettings) -> None:
        self.settings = settings
        self.settings.ensure_dirs()
        db = get_db(settings.database_url)
        self.store: KBStore | PostgresKBStore = (
            PostgresKBStore(db) if db is not None else KBStore(settings.kb_db_path)
        )

    def _lib_root(self, kb_id: str) -> Path:
        pid = parse_project_kb_id(kb_id)
        if pid is not None:
            pdir = (self.settings.projects_root / pid).resolve()
            if not pdir.is_dir():
                raise FileNotFoundError(f"项目不存在：{pid}")
            path = (pdir / "kb").resolve()
            path.mkdir(parents=True, exist_ok=True)
            return path
        if kb_id not in LIBRARY_DESCRIPTIONS:
            raise ValueError(f"未知知识库 '{kb_id}'，可选值：{list(PUBLIC_LIBRARIES)} 或 project:<project_id>")
        path = (self.settings.kb_root / kb_id).resolve()
        path.mkdir(parents=True, exist_ok=True)
        return path

    def sync(self, kb_id: str | None = None, *, project_id: str | None = None) -> dict[str, Any]:
        """Scan KB folders and index new or modified files."""
        if kb_id:
            targets = [kb_id]
        else:
            targets = list(PUBLIC_LIBRARIES)
            if project_id:
                targets.append(f"project:{project_id}")
        summary: dict[str, Any] = {}
        for lib in targets:
            root = self._lib_root(lib)
            valid_paths: set[str] = set()
            indexed = 0
            skipped = 0
            failed = 0
            for file_path in sorted(root.rglob("*")):
                if not file_path.is_file() or file_path.name.startswith("."):
                    continue
                rel = file_path.relative_to(root).as_posix()
                valid_paths.add(rel)
                stat = file_path.stat()
                existing = self.store.get_document_meta(lib, rel)
                if (
                    existing is not None
                    and existing["mtime_ns"] == stat.st_mtime_ns
                    and existing["size_bytes"] == stat.st_size
                    and existing["status"] in {"ready", "filename_only"}
                ):
                    skipped += 1
                    continue

                self.store.mark_status(
                    kb_id=lib,
                    rel_path=rel,
                    filename=file_path.name,
                    ext=file_path.suffix.lower(),
                    size_bytes=stat.st_size,
                    mtime_ns=stat.st_mtime_ns,
                    status="indexing",
                )
                result = parse_document(file_path, docling_url=self.settings.docling_url)
                self.store.upsert_parsed_document(
                    kb_id=lib,
                    rel_path=rel,
                    filename=file_path.name,
                    ext=file_path.suffix.lower(),
                    size_bytes=stat.st_size,
                    mtime_ns=stat.st_mtime_ns,
                    result=result,
                )
                if result.status == "failed":
                    failed += 1
                else:
                    indexed += 1

            removed = self.store.delete_missing_documents(lib, valid_paths)
            summary[lib] = {
                "indexed": indexed,
                "skipped_unchanged": skipped,
                "failed": failed,
                "removed": removed,
            }
        return summary

    def kb_list(
        self,
        *,
        project_id: str | None = None,
        is_sys_admin: bool = False,
        can_write_project: bool = False,
    ) -> dict[str, Any]:
        self.sync(project_id=project_id)
        libraries = []
        if project_id:
            pkb = f"project:{project_id}"
            pstats = self.store.library_stats(pkb)
            libraries.append(
                {
                    "kb_id": pkb,
                    "scope": "project",
                    "project_id": project_id,
                    "title": "当前项目私有资料库",
                    "description": "仅本项目成员可见的勘查报告、监测数据说明与评价底稿（项目编辑/负责人可上传）",
                    "can_write": bool(is_sys_admin or can_write_project),
                    "root_dir": str(self._lib_root(pkb)),
                    **pstats,
                }
            )
        for kb_id, (title, desc) in PUBLIC_LIBRARIES.items():
            stats = self.store.library_stats(kb_id)
            libraries.append(
                {
                    "kb_id": kb_id,
                    "scope": "public",
                    "project_id": None,
                    "title": title,
                    "description": desc,
                    "can_write": bool(is_sys_admin),
                    "root_dir": str(self._lib_root(kb_id)),
                    **stats,
                }
            )
        return {"libraries": libraries}

    def kb_search_scoped(
        self,
        query: str,
        *,
        kb_id: str | None = None,
        project_id: str | None = None,
        limit: int = 10,
    ) -> dict[str, Any]:
        """Search within public libraries + current project's private library only."""
        if kb_id:
            return self.kb_search(kb_id, query, limit=limit)
        targets = list(PUBLIC_LIBRARIES)
        if project_id:
            targets.insert(0, f"project:{project_id}")
        merged: list[dict[str, Any]] = []
        for lib in targets:
            try:
                res = self.kb_search(lib, query, limit=limit)
                for h in (res.get("hits") or res.get("results") or []):
                    merged.append({**h, "kb_id": lib})
            except Exception:
                continue
        merged.sort(key=lambda x: float(x.get("score") or 0.0), reverse=True)
        return {
            "query": query,
            "searched_libraries": targets,
            "hits": merged[:limit],
            "total": len(merged[:limit]),
        }

    def kb_ls(self, kb_id: str, dir_path: str = "") -> dict[str, Any]:
        self.sync(kb_id)
        root = self._lib_root(kb_id)
        clean_rel = dir_path.strip().strip("/")
        target = (root / clean_rel).resolve() if clean_rel else root
        if not str(target).startswith(str(root)):
            raise ValueError("非法的目录路径")
        if not target.exists() or not target.is_dir():
            raise FileNotFoundError(f"目录不存在：{kb_id}/{clean_rel}")

        docs_by_rel = {
            d["rel_path"]: d for d in self.store.list_documents_in_kb(kb_id)
        }
        folders: list[dict[str, Any]] = []
        files: list[dict[str, Any]] = []
        for entry in sorted(target.iterdir(), key=lambda p: (p.is_file(), p.name.lower())):
            if entry.name.startswith("."):
                continue
            rel = entry.relative_to(root).as_posix()
            if entry.is_dir():
                child_count = sum(1 for p in entry.rglob("*") if p.is_file() and not p.name.startswith("."))
                folders.append({"name": entry.name, "rel_path": rel, "file_count": child_count})
            else:
                meta = docs_by_rel.get(rel, {})
                files.append(
                    {
                        "doc_id": meta.get("doc_id"),
                        "name": entry.name,
                        "rel_path": rel,
                        "size_bytes": entry.stat().st_size,
                        "status": meta.get("status", "pending"),
                        "page_count": meta.get("page_count", 0),
                        "error_msg": meta.get("error_msg"),
                    }
                )
        return {
            "kb_id": kb_id,
            "dir_path": clean_rel,
            "folders": folders,
            "files": files,
        }

    def kb_search(self, kb_id: str, query: str, limit: int = 10) -> dict[str, Any]:
        self.sync(kb_id)
        return self.store.search(kb_id, query, limit=limit)

    def kb_read(
        self,
        doc_id: str,
        *,
        start_page: int | None = None,
        offset: int = 0,
        max_chars: int = 20_000,
    ) -> dict[str, Any]:
        payload = self.store.read_document(
            doc_id,
            start_page=start_page,
            offset=offset,
            max_chars=max_chars,
        )
        root = self._lib_root(payload["kb_id"])
        payload["source_path"] = str((root / payload["rel_path"]).resolve())
        return payload

    def ingest_path(
        self,
        kb_id: str,
        source_path: str | Path,
        *,
        target_subdir: str = "",
    ) -> dict[str, Any]:
        src = Path(source_path).expanduser().resolve()
        if not src.exists():
            raise FileNotFoundError(f"源文件或目录不存在：{src}")
        root = self._lib_root(kb_id)
        dest_dir = (root / target_subdir.strip("/")).resolve() if target_subdir else root
        if not str(dest_dir).startswith(str(root)):
            raise ValueError("非法的目标子目录")
        dest_dir.mkdir(parents=True, exist_ok=True)

        copied = 0
        if src.is_file():
            shutil.copy2(src, dest_dir / src.name)
            copied = 1
        else:
            for item in src.rglob("*"):
                if item.is_file() and not item.name.startswith("."):
                    rel = item.relative_to(src)
                    out = dest_dir / rel
                    out.parent.mkdir(parents=True, exist_ok=True)
                    shutil.copy2(item, out)
                    copied += 1

        sync_res = self.sync(kb_id)
        return {
            "kb_id": kb_id,
            "copied_files": copied,
            "sync": sync_res.get(kb_id, {}),
        }
