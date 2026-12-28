from __future__ import annotations

import hashlib
import logging
import re
import sqlite3
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

import jieba

from .parser import ParseResult

# Silence noisy jieba initialization logs on MCP stdio transport.
jieba.setLogLevel(logging.WARNING)

_CODE_TOKEN_RE = re.compile(r"[A-Za-z0-9]+(?:[/._-][A-Za-z0-9]+)+")


def tokenize_text(text: str) -> str:
    """Combine jieba search-mode Chinese tokens with preserved literal codes."""
    if not text:
        return ""
    codes = _CODE_TOKEN_RE.findall(text)
    words = [w.strip() for w in jieba.cut_for_search(text) if w.strip()]
    return " ".join(words + codes)


def make_doc_id(kb_id: str, rel_path: str) -> str:
    digest = hashlib.sha1(f"{kb_id}:{rel_path}".encode("utf-8")).hexdigest()
    return f"doc_{digest[:14]}"


def _build_snippet(text: str, terms: list[str], window: int = 160) -> str:
    if not text:
        return ""
    lower = text.lower()
    hit_pos = -1
    for term in terms:
        if not term:
            continue
        pos = lower.find(term.lower())
        if pos != -1 and (hit_pos == -1 or pos < hit_pos):
            hit_pos = pos
    if hit_pos == -1:
        snippet = text[: window * 2].replace("\n", " ")
        return snippet + ("…" if len(text) > window * 2 else "")
    start = max(0, hit_pos - window // 2)
    end = min(len(text), hit_pos + window)
    snippet = text[start:end].replace("\n", " ")
    prefix = "…" if start > 0 else ""
    suffix = "…" if end < len(text) else ""
    return f"{prefix}{snippet}{suffix}"


class KBStore:
    """SQLite FTS5 + literal fallback index for Syfo-style No-RAG KB."""

    def __init__(self, db_path: Path) -> None:
        self.db_path = Path(db_path)
        self.db_path.parent.mkdir(parents=True, exist_ok=True)
        self._init_schema()

    def _connect(self) -> sqlite3.Connection:
        conn = sqlite3.connect(str(self.db_path), timeout=30.0)
        conn.row_factory = sqlite3.Row
        conn.execute("PRAGMA journal_mode=WAL;")
        conn.execute("PRAGMA foreign_keys=ON;")
        return conn

    def _init_schema(self) -> None:
        with self._connect() as conn:
            conn.executescript(
                """
                CREATE TABLE IF NOT EXISTS kb_documents (
                    doc_id TEXT PRIMARY KEY,
                    kb_id TEXT NOT NULL,
                    rel_path TEXT NOT NULL,
                    filename TEXT NOT NULL,
                    ext TEXT NOT NULL,
                    size_bytes INTEGER NOT NULL,
                    mtime_ns INTEGER NOT NULL,
                    status TEXT NOT NULL,
                    parser_used TEXT,
                    error_msg TEXT,
                    page_count INTEGER NOT NULL DEFAULT 0,
                    total_chars INTEGER NOT NULL DEFAULT 0,
                    truncated INTEGER NOT NULL DEFAULT 0,
                    updated_at TEXT NOT NULL,
                    UNIQUE(kb_id, rel_path)
                );

                CREATE TABLE IF NOT EXISTS kb_chunks (
                    chunk_id INTEGER PRIMARY KEY AUTOINCREMENT,
                    doc_id TEXT NOT NULL REFERENCES kb_documents(doc_id) ON DELETE CASCADE,
                    kb_id TEXT NOT NULL,
                    page_no INTEGER,
                    chunk_index INTEGER NOT NULL,
                    heading TEXT NOT NULL DEFAULT '',
                    raw_text TEXT NOT NULL,
                    tokenized_text TEXT NOT NULL
                );

                CREATE INDEX IF NOT EXISTS idx_kb_chunks_doc ON kb_chunks(doc_id, chunk_index);
                CREATE INDEX IF NOT EXISTS idx_kb_docs_kb ON kb_documents(kb_id, rel_path);

                CREATE VIRTUAL TABLE IF NOT EXISTS kb_chunks_fts USING fts5(
                    doc_id UNINDEXED,
                    kb_id UNINDEXED,
                    chunk_id UNINDEXED,
                    filename,
                    rel_path,
                    heading,
                    tokenized_text,
                    tokenize='unicode61'
                );
                """
            )

    def get_document_meta(self, kb_id: str, rel_path: str) -> dict[str, Any] | None:
        with self._connect() as conn:
            row = conn.execute(
                "SELECT * FROM kb_documents WHERE kb_id=? AND rel_path=?",
                (kb_id, rel_path),
            ).fetchone()
            return dict(row) if row else None

    def get_document_by_id(self, doc_id: str) -> dict[str, Any] | None:
        with self._connect() as conn:
            row = conn.execute(
                "SELECT * FROM kb_documents WHERE doc_id=?",
                (doc_id,),
            ).fetchone()
            return dict(row) if row else None

    def mark_status(
        self,
        *,
        kb_id: str,
        rel_path: str,
        filename: str,
        ext: str,
        size_bytes: int,
        mtime_ns: int,
        status: str,
        error_msg: str | None = None,
    ) -> str:
        doc_id = make_doc_id(kb_id, rel_path)
        now = datetime.now(timezone.utc).isoformat()
        with self._connect() as conn:
            conn.execute(
                """
                INSERT INTO kb_documents
                    (doc_id, kb_id, rel_path, filename, ext, size_bytes, mtime_ns, status, error_msg, updated_at)
                VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                ON CONFLICT(doc_id) DO UPDATE SET
                    size_bytes=excluded.size_bytes,
                    mtime_ns=excluded.mtime_ns,
                    status=excluded.status,
                    error_msg=excluded.error_msg,
                    updated_at=excluded.updated_at
                """,
                (doc_id, kb_id, rel_path, filename, ext, size_bytes, mtime_ns, status, error_msg, now),
            )
        return doc_id

    def upsert_parsed_document(
        self,
        *,
        kb_id: str,
        rel_path: str,
        filename: str,
        ext: str,
        size_bytes: int,
        mtime_ns: int,
        result: ParseResult,
    ) -> str:
        doc_id = make_doc_id(kb_id, rel_path)
        now = datetime.now(timezone.utc).isoformat()
        with self._connect() as conn:
            conn.execute("DELETE FROM kb_chunks WHERE doc_id=?", (doc_id,))
            conn.execute("DELETE FROM kb_chunks_fts WHERE doc_id=?", (doc_id,))
            conn.execute(
                """
                INSERT INTO kb_documents
                    (doc_id, kb_id, rel_path, filename, ext, size_bytes, mtime_ns,
                     status, parser_used, error_msg, page_count, total_chars, truncated, updated_at)
                VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                ON CONFLICT(doc_id) DO UPDATE SET
                    filename=excluded.filename,
                    ext=excluded.ext,
                    size_bytes=excluded.size_bytes,
                    mtime_ns=excluded.mtime_ns,
                    status=excluded.status,
                    parser_used=excluded.parser_used,
                    error_msg=excluded.error_msg,
                    page_count=excluded.page_count,
                    total_chars=excluded.total_chars,
                    truncated=excluded.truncated,
                    updated_at=excluded.updated_at
                """,
                (
                    doc_id,
                    kb_id,
                    rel_path,
                    filename,
                    ext,
                    size_bytes,
                    mtime_ns,
                    result.status,
                    result.parser_used,
                    result.error_msg,
                    result.page_count,
                    result.total_chars,
                    1 if result.truncated else 0,
                    now,
                ),
            )

            fn_tok = tokenize_text(filename)
            path_tok = tokenize_text(rel_path)
            for chunk in result.chunks:
                tok = tokenize_text(chunk.text)
                cur = conn.execute(
                    """
                    INSERT INTO kb_chunks (doc_id, kb_id, page_no, chunk_index, heading, raw_text, tokenized_text)
                    VALUES (?, ?, ?, ?, ?, ?, ?)
                    """,
                    (doc_id, kb_id, chunk.page_no, chunk.chunk_index, chunk.heading, chunk.text, tok),
                )
                chunk_id = cur.lastrowid
                conn.execute(
                    """
                    INSERT INTO kb_chunks_fts (doc_id, kb_id, chunk_id, filename, rel_path, heading, tokenized_text)
                    VALUES (?, ?, ?, ?, ?, ?, ?)
                    """,
                    (doc_id, kb_id, chunk_id, fn_tok, path_tok, tokenize_text(chunk.heading), tok),
                )
        return doc_id

    def delete_document_by_id(self, doc_id: str) -> bool:
        with self._connect() as conn:
            conn.execute("DELETE FROM kb_chunks_fts WHERE doc_id=?", (doc_id,))
            conn.execute("DELETE FROM kb_chunks WHERE doc_id=?", (doc_id,))
            cur = conn.execute("DELETE FROM kb_documents WHERE doc_id=?", (doc_id,))
            return cur.rowcount > 0

    def delete_missing_documents(self, kb_id: str, valid_rel_paths: set[str]) -> int:
        removed = 0
        with self._connect() as conn:
            rows = conn.execute(
                "SELECT doc_id, rel_path FROM kb_documents WHERE kb_id=?",
                (kb_id,),
            ).fetchall()
            for row in rows:
                if row["rel_path"] not in valid_rel_paths:
                    conn.execute("DELETE FROM kb_chunks_fts WHERE doc_id=?", (row["doc_id"],))
                    conn.execute("DELETE FROM kb_documents WHERE doc_id=?", (row["doc_id"],))
                    removed += 1
        return removed

    def library_stats(self, kb_id: str) -> dict[str, int]:
        with self._connect() as conn:
            rows = conn.execute(
                "SELECT status, COUNT(*) AS cnt FROM kb_documents WHERE kb_id=? GROUP BY status",
                (kb_id,),
            ).fetchall()
        counts = {r["status"]: int(r["cnt"]) for r in rows}
        return {
            "total_docs": sum(counts.values()),
            "ready_docs": counts.get("ready", 0),
            "indexing_docs": counts.get("indexing", 0),
            "filename_only_docs": counts.get("filename_only", 0),
            "failed_docs": counts.get("failed", 0),
        }

    def list_documents_in_kb(self, kb_id: str) -> list[dict[str, Any]]:
        with self._connect() as conn:
            rows = conn.execute(
                "SELECT * FROM kb_documents WHERE kb_id=? ORDER BY rel_path",
                (kb_id,),
            ).fetchall()
            return [dict(r) for r in rows]

    def search(self, kb_id: str, query: str, limit: int = 10) -> dict[str, Any]:
        limit = max(1, min(int(limit), 20))
        q = query.strip()
        raw_terms = [t for t in re.split(r"\s+", q) if t]
        jieba_terms = [w.strip() for w in jieba.cut_for_search(q) if len(w.strip()) >= 1]
        all_terms = list(dict.fromkeys(raw_terms + jieba_terms))

        hits_by_doc: dict[str, dict[str, Any]] = {}

        with self._connect() as conn:
            # 1) Filename literal hit first (highest priority, per Syfo KB design)
            if raw_terms:
                like_clauses = " AND ".join(["LOWER(filename) LIKE ?" for _ in raw_terms])
                params = [kb_id] + [f"%{t.lower()}%" for t in raw_terms]
                fn_rows = conn.execute(
                    f"SELECT * FROM kb_documents WHERE kb_id=? AND ({like_clauses}) ORDER BY rel_path LIMIT 30",
                    params,
                ).fetchall()
                for doc in fn_rows:
                    doc_id = doc["doc_id"]
                    hits_by_doc[doc_id] = {
                        "doc_id": doc_id,
                        "kb_id": kb_id,
                        "filename": doc["filename"],
                        "rel_path": doc["rel_path"],
                        "status": doc["status"],
                        "page_no": 1 if doc["page_count"] > 0 else None,
                        "heading": "",
                        "snippet": f"文件名命中：{doc['filename']}",
                        "match_type": "filename",
                        "score": 100.0,
                    }

            # 2) Exact literal substring match in raw_text (guarantees standard codes / numbers hit)
            if raw_terms:
                like_clauses = " AND ".join(["LOWER(c.raw_text) LIKE ?" for _ in raw_terms])
                params = [kb_id] + [f"%{t.lower()}%" for t in raw_terms]
                lit_rows = conn.execute(
                    f"""
                    SELECT c.doc_id, c.page_no, c.heading, c.raw_text,
                           d.filename, d.rel_path, d.status
                    FROM kb_chunks c
                    JOIN kb_documents d ON d.doc_id = c.doc_id
                    WHERE c.kb_id=? AND ({like_clauses})
                    ORDER BY c.chunk_index ASC
                    LIMIT 60
                    """,
                    params,
                ).fetchall()
                for row in lit_rows:
                    doc_id = row["doc_id"]
                    if doc_id not in hits_by_doc:
                        hits_by_doc[doc_id] = {
                            "doc_id": doc_id,
                            "kb_id": kb_id,
                            "filename": row["filename"],
                            "rel_path": row["rel_path"],
                            "status": row["status"],
                            "page_no": row["page_no"],
                            "heading": row["heading"],
                            "snippet": _build_snippet(row["raw_text"], raw_terms),
                            "match_type": "literal",
                            "score": 80.0,
                        }

            # 3) FTS5 tokenized full-text search (AND first, then OR fallback)
            safe_tokens = [
                re.sub(r'["\'*():^]', "", tok)
                for tok in all_terms
                if re.sub(r'["\'*():^]', "", tok)
            ]
            if safe_tokens:
                queries_to_try = [
                    " AND ".join(f'"{t}"' for t in safe_tokens[:8]),
                    " OR ".join(f'"{t}"' for t in safe_tokens[:10]),
                ]
                for idx_q, fts_expr in enumerate(queries_to_try):
                    try:
                        fts_rows = conn.execute(
                            """
                            SELECT f.doc_id, f.chunk_id, bm25(kb_chunks_fts) AS rank,
                                   c.page_no, c.heading, c.raw_text,
                                   d.filename, d.rel_path, d.status
                            FROM kb_chunks_fts f
                            JOIN kb_chunks c ON c.chunk_id = f.chunk_id
                            JOIN kb_documents d ON d.doc_id = f.doc_id
                            WHERE f.kb_id=? AND kb_chunks_fts MATCH ?
                            ORDER BY rank ASC
                            LIMIT 60
                            """,
                            (kb_id, fts_expr),
                        ).fetchall()
                    except sqlite3.OperationalError:
                        fts_rows = []
                    for row in fts_rows:
                        doc_id = row["doc_id"]
                        if doc_id not in hits_by_doc:
                            base = 60.0 if idx_q == 0 else 40.0
                            hits_by_doc[doc_id] = {
                                "doc_id": doc_id,
                                "kb_id": kb_id,
                                "filename": row["filename"],
                                "rel_path": row["rel_path"],
                                "status": row["status"],
                                "page_no": row["page_no"],
                                "heading": row["heading"],
                                "snippet": _build_snippet(row["raw_text"], all_terms),
                                "match_type": "fts_and" if idx_q == 0 else "fts_or",
                                "score": base - float(row["rank"] or 0.0),
                            }

        stats = self.library_stats(kb_id)
        ordered = sorted(hits_by_doc.values(), key=lambda x: x["score"], reverse=True)
        has_more = len(ordered) > limit
        return {
            "kb_id": kb_id,
            "query": query,
            "hits": ordered[:limit],
            "returned_count": min(len(ordered), limit),
            "total_matched_docs": len(ordered),
            "has_more": has_more,
            "pending_indexing_docs": stats["indexing_docs"],
            "failed_docs": stats["failed_docs"],
            "notice": (
                f"还有 {stats['indexing_docs']} 个文件正在提取文字，暂时只能按文件名搜到。"
                if stats["indexing_docs"] > 0
                else None
            ),
        }

    def read_document(
        self,
        doc_id: str,
        *,
        start_page: int | None = None,
        offset: int = 0,
        max_chars: int = 20_000,
    ) -> dict[str, Any]:
        doc = self.get_document_by_id(doc_id)
        if doc is None:
            raise FileNotFoundError(f"未找到知识库文档：{doc_id}")
        max_chars = max(500, min(int(max_chars), 50_000))
        with self._connect() as conn:
            if start_page is not None:
                rows = conn.execute(
                    """
                    SELECT page_no, chunk_index, heading, raw_text
                    FROM kb_chunks
                    WHERE doc_id=? AND (page_no IS NULL OR page_no >= ?)
                    ORDER BY chunk_index ASC
                    """,
                    (doc_id, int(start_page)),
                ).fetchall()
            else:
                rows = conn.execute(
                    """
                    SELECT page_no, chunk_index, heading, raw_text
                    FROM kb_chunks
                    WHERE doc_id=?
                    ORDER BY chunk_index ASC
                    """,
                    (doc_id,),
                ).fetchall()

        parts: list[str] = []
        for r in rows:
            tag = f"[第 {r['page_no']} 页]" if r["page_no"] is not None else f"[片段 {r['chunk_index'] + 1}]"
            parts.append(f"{tag}\n{r['raw_text']}")
        assembled = "\n\n".join(parts)
        start = max(0, int(offset))
        end = min(len(assembled), start + max_chars)
        content = assembled[start:end]
        return {
            "doc_id": doc_id,
            "kb_id": doc["kb_id"],
            "filename": doc["filename"],
            "rel_path": doc["rel_path"],
            "status": doc["status"],
            "page_count": doc["page_count"],
            "total_chars": len(assembled),
            "offset": start,
            "returned_chars": len(content),
            "next_offset": end if end < len(assembled) else None,
            "has_more": end < len(assembled),
            "content": content,
        }


class PostgresKBStore:
    """PostgreSQL GIN tsvector + literal fallback index for Syfo-style No-RAG KB."""

    def __init__(self, db: Any) -> None:
        self.db = db

    def get_document_meta(self, kb_id: str, rel_path: str) -> dict[str, Any] | None:
        with self.db.connection() as conn:
            row = conn.execute(
                "SELECT * FROM kb_documents WHERE kb_id=%s AND rel_path=%s",
                (kb_id, rel_path),
            ).fetchone()
            return dict(row) if row else None

    def get_document_by_id(self, doc_id: str) -> dict[str, Any] | None:
        with self.db.connection() as conn:
            row = conn.execute(
                "SELECT * FROM kb_documents WHERE doc_id=%s",
                (doc_id,),
            ).fetchone()
            return dict(row) if row else None

    def mark_status(
        self,
        *,
        kb_id: str,
        rel_path: str,
        filename: str,
        ext: str,
        size_bytes: int,
        mtime_ns: int,
        status: str,
        error_msg: str | None = None,
    ) -> str:
        doc_id = make_doc_id(kb_id, rel_path)
        now = datetime.now(timezone.utc).isoformat()
        with self.db.connection() as conn:
            conn.execute(
                """
                INSERT INTO kb_documents
                    (doc_id, kb_id, rel_path, filename, ext, size_bytes, mtime_ns, status, error_msg, updated_at)
                VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s, %s)
                ON CONFLICT(doc_id) DO UPDATE SET
                    size_bytes=EXCLUDED.size_bytes,
                    mtime_ns=EXCLUDED.mtime_ns,
                    status=EXCLUDED.status,
                    error_msg=EXCLUDED.error_msg,
                    updated_at=EXCLUDED.updated_at
                """,
                (doc_id, kb_id, rel_path, filename, ext, size_bytes, mtime_ns, status, error_msg, now),
            )
        return doc_id

    def upsert_parsed_document(
        self,
        *,
        kb_id: str,
        rel_path: str,
        filename: str,
        ext: str,
        size_bytes: int,
        mtime_ns: int,
        result: ParseResult,
    ) -> str:
        doc_id = make_doc_id(kb_id, rel_path)
        now = datetime.now(timezone.utc).isoformat()
        with self.db.connection() as conn:
            conn.execute("DELETE FROM kb_chunks WHERE doc_id=%s", (doc_id,))
            conn.execute(
                """
                INSERT INTO kb_documents
                    (doc_id, kb_id, rel_path, filename, ext, size_bytes, mtime_ns,
                     status, parser_used, error_msg, page_count, total_chars, truncated, updated_at)
                VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s)
                ON CONFLICT(doc_id) DO UPDATE SET
                    filename=EXCLUDED.filename,
                    ext=EXCLUDED.ext,
                    size_bytes=EXCLUDED.size_bytes,
                    mtime_ns=EXCLUDED.mtime_ns,
                    status=EXCLUDED.status,
                    parser_used=EXCLUDED.parser_used,
                    error_msg=EXCLUDED.error_msg,
                    page_count=EXCLUDED.page_count,
                    total_chars=EXCLUDED.total_chars,
                    truncated=EXCLUDED.truncated,
                    updated_at=EXCLUDED.updated_at
                """,
                (
                    doc_id,
                    kb_id,
                    rel_path,
                    filename,
                    ext,
                    size_bytes,
                    mtime_ns,
                    result.status,
                    result.parser_used,
                    result.error_msg,
                    result.page_count,
                    result.total_chars,
                    bool(result.truncated),
                    now,
                ),
            )

            fn_tok = tokenize_text(filename)
            path_tok = tokenize_text(rel_path)
            for chunk in result.chunks:
                tok = tokenize_text(chunk.text)
                head_tok = tokenize_text(chunk.heading)
                tsv_source = f"{fn_tok} {path_tok} {head_tok} {tok}"
                conn.execute(
                    """
                    INSERT INTO kb_chunks
                        (doc_id, kb_id, page_no, chunk_index, heading, raw_text, tokenized_text, search_tsv)
                    VALUES (%s, %s, %s, %s, %s, %s, %s, to_tsvector('simple', %s))
                    """,
                    (doc_id, kb_id, chunk.page_no, chunk.chunk_index, chunk.heading, chunk.text, tok, tsv_source),
                )
        return doc_id

    def delete_document_by_id(self, doc_id: str) -> bool:
        with self.db.connection() as conn:
            cur = conn.execute("DELETE FROM kb_documents WHERE doc_id=%s", (doc_id,))
            return (cur.rowcount or 0) > 0

    def delete_missing_documents(self, kb_id: str, valid_rel_paths: set[str]) -> int:
        removed = 0
        with self.db.connection() as conn:
            rows = conn.execute(
                "SELECT doc_id, rel_path FROM kb_documents WHERE kb_id=%s",
                (kb_id,),
            ).fetchall()
            for row in rows:
                if row["rel_path"] not in valid_rel_paths:
                    conn.execute("DELETE FROM kb_documents WHERE doc_id=%s", (row["doc_id"],))
                    removed += 1
        return removed

    def library_stats(self, kb_id: str) -> dict[str, int]:
        with self.db.connection() as conn:
            rows = conn.execute(
                "SELECT status, COUNT(*) AS cnt FROM kb_documents WHERE kb_id=%s GROUP BY status",
                (kb_id,),
            ).fetchall()
        counts = {r["status"]: int(r["cnt"]) for r in rows}
        return {
            "total_docs": sum(counts.values()),
            "ready_docs": counts.get("ready", 0),
            "indexing_docs": counts.get("indexing", 0),
            "filename_only_docs": counts.get("filename_only", 0),
            "failed_docs": counts.get("failed", 0),
        }

    def list_documents_in_kb(self, kb_id: str) -> list[dict[str, Any]]:
        with self.db.connection() as conn:
            rows = conn.execute(
                "SELECT * FROM kb_documents WHERE kb_id=%s ORDER BY rel_path",
                (kb_id,),
            ).fetchall()
            return [dict(r) for r in rows]

    def search(self, kb_id: str, query: str, limit: int = 10) -> dict[str, Any]:
        limit = max(1, min(int(limit), 20))
        q = query.strip()
        raw_terms = [t for t in re.split(r"\s+", q) if t]
        jieba_terms = [w.strip() for w in jieba.cut_for_search(q) if len(w.strip()) >= 1]
        all_terms = list(dict.fromkeys(raw_terms + jieba_terms))

        hits_by_doc: dict[str, dict[str, Any]] = {}

        with self.db.connection() as conn:
            # 1) Filename literal hit first
            if raw_terms:
                like_clauses = " AND ".join(["LOWER(filename) LIKE %s" for _ in raw_terms])
                params: list[Any] = [kb_id] + [f"%{t.lower()}%" for t in raw_terms]
                fn_rows = conn.execute(
                    f"SELECT * FROM kb_documents WHERE kb_id=%s AND ({like_clauses}) ORDER BY rel_path LIMIT 30",
                    params,
                ).fetchall()
                for doc in fn_rows:
                    doc_id = doc["doc_id"]
                    hits_by_doc[doc_id] = {
                        "doc_id": doc_id,
                        "kb_id": kb_id,
                        "filename": doc["filename"],
                        "rel_path": doc["rel_path"],
                        "status": doc["status"],
                        "page_no": 1 if doc["page_count"] > 0 else None,
                        "heading": "",
                        "snippet": f"文件名命中：{doc['filename']}",
                        "match_type": "filename",
                        "score": 100.0,
                    }

            # 2) Exact literal substring match in raw_text
            if raw_terms:
                like_clauses = " AND ".join(["LOWER(c.raw_text) LIKE %s" for _ in raw_terms])
                params = [kb_id] + [f"%{t.lower()}%" for t in raw_terms]
                lit_rows = conn.execute(
                    f"""
                    SELECT c.doc_id, c.page_no, c.heading, c.raw_text,
                           d.filename, d.rel_path, d.status
                    FROM kb_chunks c
                    JOIN kb_documents d ON d.doc_id = c.doc_id
                    WHERE c.kb_id=%s AND ({like_clauses})
                    ORDER BY c.chunk_index ASC
                    LIMIT 60
                    """,
                    params,
                ).fetchall()
                for row in lit_rows:
                    doc_id = row["doc_id"]
                    if doc_id not in hits_by_doc:
                        hits_by_doc[doc_id] = {
                            "doc_id": doc_id,
                            "kb_id": kb_id,
                            "filename": row["filename"],
                            "rel_path": row["rel_path"],
                            "status": row["status"],
                            "page_no": row["page_no"],
                            "heading": row["heading"],
                            "snippet": _build_snippet(row["raw_text"], raw_terms),
                            "match_type": "literal",
                            "score": 80.0,
                        }

            # 3) PostgreSQL GIN tsvector search (AND first, then OR fallback)
            safe_tokens = [
                re.sub(r"['\"&|!():*\\<>]", "", tok).strip()
                for tok in all_terms
                if re.sub(r"['\"&|!():*\\<>]", "", tok).strip()
            ]
            if safe_tokens:
                queries_to_try = [
                    " & ".join(safe_tokens[:8]),
                    " | ".join(safe_tokens[:10]),
                ]
                for idx_q, ts_expr in enumerate(queries_to_try):
                    try:
                        with conn.transaction():
                            fts_rows = conn.execute(
                                """
                                SELECT c.doc_id, c.chunk_id,
                                       ts_rank_cd(c.search_tsv, to_tsquery('simple', %s)) AS rank,
                                       c.page_no, c.heading, c.raw_text,
                                       d.filename, d.rel_path, d.status
                                FROM kb_chunks c
                                JOIN kb_documents d ON d.doc_id = c.doc_id
                                WHERE c.kb_id=%s AND c.search_tsv @@ to_tsquery('simple', %s)
                                ORDER BY rank DESC, c.chunk_index ASC
                                LIMIT 60
                                """,
                                (ts_expr, kb_id, ts_expr),
                            ).fetchall()
                    except Exception:
                        fts_rows = []
                    for row in fts_rows:
                        doc_id = row["doc_id"]
                        if doc_id not in hits_by_doc:
                            base = 60.0 if idx_q == 0 else 40.0
                            hits_by_doc[doc_id] = {
                                "doc_id": doc_id,
                                "kb_id": kb_id,
                                "filename": row["filename"],
                                "rel_path": row["rel_path"],
                                "status": row["status"],
                                "page_no": row["page_no"],
                                "heading": row["heading"],
                                "snippet": _build_snippet(row["raw_text"], all_terms),
                                "match_type": "fts_and" if idx_q == 0 else "fts_or",
                                "score": base + float(row["rank"] or 0.0),
                            }

        stats = self.library_stats(kb_id)
        ordered = sorted(hits_by_doc.values(), key=lambda x: x["score"], reverse=True)
        has_more = len(ordered) > limit
        return {
            "kb_id": kb_id,
            "query": query,
            "hits": ordered[:limit],
            "returned_count": min(len(ordered), limit),
            "total_matched_docs": len(ordered),
            "has_more": has_more,
            "pending_indexing_docs": stats["indexing_docs"],
            "failed_docs": stats["failed_docs"],
            "notice": (
                f"还有 {stats['indexing_docs']} 个文件正在提取文字，暂时只能按文件名搜到。"
                if stats["indexing_docs"] > 0
                else None
            ),
        }

    def read_document(
        self,
        doc_id: str,
        *,
        start_page: int | None = None,
        offset: int = 0,
        max_chars: int = 20_000,
    ) -> dict[str, Any]:
        doc = self.get_document_by_id(doc_id)
        if doc is None:
            raise FileNotFoundError(f"未找到知识库文档：{doc_id}")
        max_chars = max(500, min(int(max_chars), 50_000))
        with self.db.connection() as conn:
            if start_page is not None:
                rows = conn.execute(
                    """
                    SELECT page_no, chunk_index, heading, raw_text
                    FROM kb_chunks
                    WHERE doc_id=%s AND (page_no IS NULL OR page_no >= %s)
                    ORDER BY chunk_index ASC
                    """,
                    (doc_id, int(start_page)),
                ).fetchall()
            else:
                rows = conn.execute(
                    """
                    SELECT page_no, chunk_index, heading, raw_text
                    FROM kb_chunks
                    WHERE doc_id=%s
                    ORDER BY chunk_index ASC
                    """,
                    (doc_id,),
                ).fetchall()

        parts: list[str] = []
        for r in rows:
            tag = f"[第 {r['page_no']} 页]" if r["page_no"] is not None else f"[片段 {r['chunk_index'] + 1}]"
            parts.append(f"{tag}\n{r['raw_text']}")
        assembled = "\n\n".join(parts)
        start = max(0, int(offset))
        end = min(len(assembled), start + max_chars)
        content = assembled[start:end]
        return {
            "doc_id": doc_id,
            "kb_id": doc["kb_id"],
            "filename": doc["filename"],
            "rel_path": doc["rel_path"],
            "status": doc["status"],
            "page_count": doc["page_count"],
            "total_chars": len(assembled),
            "offset": start,
            "returned_chars": len(content),
            "next_offset": end if end < len(assembled) else None,
            "has_more": end < len(assembled),
            "content": content,
        }
