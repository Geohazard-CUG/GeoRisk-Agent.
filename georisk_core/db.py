from __future__ import annotations

import json
import threading
from contextlib import contextmanager
from typing import Any, Iterator
from urllib.parse import urlparse

import psycopg
from psycopg.rows import dict_row
from psycopg_pool import ConnectionPool


_SCHEMA_SQL = """
CREATE TABLE IF NOT EXISTS kb_documents (
    doc_id TEXT PRIMARY KEY,
    kb_id TEXT NOT NULL,
    rel_path TEXT NOT NULL,
    filename TEXT NOT NULL,
    ext TEXT NOT NULL,
    size_bytes BIGINT NOT NULL,
    mtime_ns BIGINT NOT NULL,
    status TEXT NOT NULL,
    parser_used TEXT,
    error_msg TEXT,
    page_count INTEGER NOT NULL DEFAULT 0,
    total_chars INTEGER NOT NULL DEFAULT 0,
    truncated BOOLEAN NOT NULL DEFAULT FALSE,
    updated_at TEXT NOT NULL,
    UNIQUE (kb_id, rel_path)
);

CREATE INDEX IF NOT EXISTS idx_kb_docs_kb_rel ON kb_documents (kb_id, rel_path);

CREATE TABLE IF NOT EXISTS kb_chunks (
    chunk_id BIGSERIAL PRIMARY KEY,
    doc_id TEXT NOT NULL REFERENCES kb_documents(doc_id) ON DELETE CASCADE,
    kb_id TEXT NOT NULL,
    page_no INTEGER,
    chunk_index INTEGER NOT NULL,
    heading TEXT NOT NULL DEFAULT '',
    raw_text TEXT NOT NULL,
    tokenized_text TEXT NOT NULL,
    search_tsv TSVECTOR
);

CREATE INDEX IF NOT EXISTS idx_kb_chunks_doc_idx ON kb_chunks (doc_id, chunk_index);
CREATE INDEX IF NOT EXISTS idx_kb_chunks_kb ON kb_chunks (kb_id);
CREATE INDEX IF NOT EXISTS idx_kb_chunks_tsv ON kb_chunks USING GIN (search_tsv);

CREATE TABLE IF NOT EXISTS projects (
    project_id TEXT PRIMARY KEY,
    name TEXT NOT NULL,
    region TEXT NOT NULL DEFAULT '',
    description TEXT NOT NULL DEFAULT '',
    crs TEXT NOT NULL DEFAULT 'EPSG:4326',
    bounds JSONB,
    center JSONB,
    created_by TEXT NOT NULL DEFAULT 'admin',
    created_at TEXT NOT NULL,
    synthetic BOOLEAN NOT NULL DEFAULT FALSE,
    meta JSONB NOT NULL DEFAULT '{}'::jsonb,
    is_active BOOLEAN NOT NULL DEFAULT FALSE
);

CREATE TABLE IF NOT EXISTS project_rois (
    project_id TEXT PRIMARY KEY,
    saved_at TEXT NOT NULL,
    geojson JSONB NOT NULL
);

CREATE TABLE IF NOT EXISTS map_events (
    seq BIGSERIAL PRIMARY KEY,
    project_id TEXT NOT NULL,
    event_type TEXT NOT NULL,
    bbox JSONB,
    active_layers JSONB,
    highlight_id TEXT,
    message TEXT,
    created_at TEXT NOT NULL
);

CREATE INDEX IF NOT EXISTS idx_map_events_proj_seq ON map_events (project_id, seq DESC);

CREATE TABLE IF NOT EXISTS artifacts (
    artifact_id TEXT PRIMARY KEY,
    project_id TEXT NOT NULL,
    title TEXT NOT NULL,
    kind TEXT NOT NULL DEFAULT 'document',
    description TEXT NOT NULL DEFAULT '',
    session_id TEXT NOT NULL DEFAULT '',
    session_title TEXT NOT NULL DEFAULT '',
    created_by TEXT NOT NULL DEFAULT 'Agent',
    created_at BIGINT NOT NULL,
    updated_at BIGINT NOT NULL,
    current_version INTEGER NOT NULL DEFAULT 1
);

CREATE INDEX IF NOT EXISTS idx_artifacts_proj_updated ON artifacts (project_id, updated_at DESC);

CREATE TABLE IF NOT EXISTS artifact_versions (
    id BIGSERIAL PRIMARY KEY,
    artifact_id TEXT NOT NULL REFERENCES artifacts(artifact_id) ON DELETE CASCADE,
    version INTEGER NOT NULL,
    version_label TEXT NOT NULL,
    filename TEXT NOT NULL,
    mime_type TEXT NOT NULL DEFAULT '',
    size_bytes BIGINT NOT NULL DEFAULT 0,
    note TEXT NOT NULL DEFAULT '',
    created_by TEXT NOT NULL DEFAULT 'Agent',
    created_at BIGINT NOT NULL,
    session_id TEXT NOT NULL DEFAULT '',
    extra_files JSONB NOT NULL DEFAULT '[]'::jsonb,
    UNIQUE (artifact_id, version)
);

CREATE INDEX IF NOT EXISTS idx_artifact_versions_art ON artifact_versions (artifact_id, version DESC);

CREATE TABLE IF NOT EXISTS landslide_reviews (
    project_id TEXT NOT NULL,
    candidate_id TEXT NOT NULL,
    decision TEXT NOT NULL,
    notes TEXT NOT NULL DEFAULT '',
    reviewer TEXT NOT NULL DEFAULT '专家复核',
    reviewed_at TEXT NOT NULL,
    centroid_text TEXT,
    peak_vel_mm_yr DOUBLE PRECISION,
    area_km2 DOUBLE PRECISION,
    meta JSONB NOT NULL DEFAULT '{}'::jsonb,
    PRIMARY KEY (project_id, candidate_id)
);

CREATE INDEX IF NOT EXISTS idx_landslide_reviews_proj ON landslide_reviews (project_id);

CREATE TABLE IF NOT EXISTS project_members (
    project_id TEXT NOT NULL REFERENCES projects(project_id) ON DELETE CASCADE,
    username TEXT NOT NULL,
    role TEXT NOT NULL CHECK (role IN ('owner', 'editor', 'viewer')),
    added_by TEXT NOT NULL DEFAULT 'system',
    created_at TEXT NOT NULL,
    PRIMARY KEY (project_id, username)
);

CREATE INDEX IF NOT EXISTS idx_project_members_user ON project_members (username);

CREATE TABLE IF NOT EXISTS user_project_prefs (
    username TEXT PRIMARY KEY,
    last_project_id TEXT,
    updated_at TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS audit_logs (
    id BIGSERIAL PRIMARY KEY,
    ts TEXT NOT NULL,
    actor TEXT NOT NULL,
    system_role TEXT NOT NULL DEFAULT 'member',
    project_id TEXT,
    action TEXT NOT NULL,
    target TEXT NOT NULL DEFAULT '',
    detail JSONB NOT NULL DEFAULT '{}'::jsonb
);

CREATE INDEX IF NOT EXISTS idx_audit_logs_proj_id ON audit_logs (project_id, id DESC);
CREATE INDEX IF NOT EXISTS idx_audit_logs_id ON audit_logs (id DESC);
"""


class GeoRiskDB:
    """Pooled PostgreSQL (+ optional PostGIS) database manager for georisk_core."""

    def __init__(self, database_url: str, *, min_size: int = 1, max_size: int = 10) -> None:
        self.database_url = database_url
        self._pool = ConnectionPool(
            conninfo=database_url,
            min_size=min_size,
            max_size=max_size,
            kwargs={"row_factory": dict_row, "autocommit": False},
            open=True,
        )
        self.postgis_enabled: bool = False
        self.pg_version: str = ""
        self._init_schema()

    @contextmanager
    def connection(self) -> Iterator[psycopg.Connection[dict[str, Any]]]:
        with self._pool.connection() as conn:
            try:
                yield conn
                conn.commit()
            except Exception:
                conn.rollback()
                raise

    def close(self) -> None:
        self._pool.close()

    def _init_schema(self) -> None:
        with self.connection() as conn:
            row = conn.execute("SHOW server_version").fetchone()
            self.pg_version = str(row["server_version"]) if row else ""
            conn.execute(_SCHEMA_SQL)
            conn.execute("ALTER TABLE projects ADD COLUMN IF NOT EXISTS slug TEXT")
            conn.execute(
                "CREATE UNIQUE INDEX IF NOT EXISTS idx_projects_slug_unique "
                "ON projects (slug) WHERE slug IS NOT NULL AND slug <> ''"
            )

            # Auto-enable PostGIS when extension is installed on the PostgreSQL server
            try:
                with conn.transaction():
                    conn.execute("CREATE EXTENSION IF NOT EXISTS postgis")
                    conn.execute(
                        "ALTER TABLE projects ADD COLUMN IF NOT EXISTS geom geometry(Geometry, 4326)"
                    )
                    conn.execute(
                        "ALTER TABLE project_rois ADD COLUMN IF NOT EXISTS geom geometry(Geometry, 4326)"
                    )
                    conn.execute(
                        "CREATE INDEX IF NOT EXISTS idx_projects_geom ON projects USING GIST (geom)"
                    )
                    conn.execute(
                        "CREATE INDEX IF NOT EXISTS idx_project_rois_geom ON project_rois USING GIST (geom)"
                    )
                self.postgis_enabled = True
            except Exception:
                self.postgis_enabled = False

    def health_summary(self) -> dict[str, Any]:
        parsed = urlparse(self.database_url)
        counts: dict[str, int] = {}
        with self.connection() as conn:
            for tbl in ("kb_documents", "kb_chunks", "projects", "project_members", "artifacts", "landslide_reviews", "audit_logs"):
                r = conn.execute(f"SELECT COUNT(*) AS cnt FROM {tbl}").fetchone()
                counts[tbl] = int(r["cnt"]) if r else 0
        return {
            "backend": "postgresql",
            "version": self.pg_version,
            "postgis": self.postgis_enabled,
            "host": parsed.hostname or "127.0.0.1",
            "port": parsed.port or 5432,
            "database": (parsed.path or "").lstrip("/") or "georisk",
            "tables": counts,
        }

    def sync_project_geom(
        self,
        conn: psycopg.Connection[dict[str, Any]],
        project_id: str,
        bounds: list[float] | None,
    ) -> None:
        if not self.postgis_enabled or not bounds or len(bounds) != 4:
            return
        try:
            minx, miny, maxx, maxy = [float(x) for x in bounds]
            with conn.transaction():
                conn.execute(
                    "UPDATE projects SET geom = ST_MakeEnvelope(%s, %s, %s, %s, 4326) WHERE project_id = %s",
                    (minx, miny, maxx, maxy, project_id),
                )
        except Exception:
            pass

    def sync_roi_geom(
        self,
        conn: psycopg.Connection[dict[str, Any]],
        project_id: str,
        geojson: dict[str, Any],
    ) -> None:
        if not self.postgis_enabled:
            return
        geom_obj = geojson
        if geojson.get("type") == "Feature":
            geom_obj = geojson.get("geometry") or {}
        elif geojson.get("type") == "FeatureCollection":
            feats = geojson.get("features") or []
            geom_obj = (feats[0] or {}).get("geometry") if feats else None
        if not isinstance(geom_obj, dict) or not geom_obj.get("type"):
            return
        try:
            with conn.transaction():
                conn.execute(
                    """
                    UPDATE project_rois
                    SET geom = ST_SetSRID(ST_GeomFromGeoJSON(%s), 4326)
                    WHERE project_id = %s
                    """,
                    (json.dumps(geom_obj, ensure_ascii=False), project_id),
                )
        except Exception:
            pass


_DB_LOCK = threading.Lock()
_DB_CACHE: dict[str, GeoRiskDB] = {}


def get_db(database_url: str | None) -> GeoRiskDB | None:
    if not database_url:
        return None
    url = database_url.strip()
    if not url:
        return None
    with _DB_LOCK:
        db = _DB_CACHE.get(url)
        if db is None:
            db = GeoRiskDB(url)
            _DB_CACHE[url] = db
        return db


def reset_db_cache() -> None:
    with _DB_LOCK:
        for db in _DB_CACHE.values():
            try:
                db.close()
            except Exception:
                pass
        _DB_CACHE.clear()
