from __future__ import annotations

import json
import os
import sqlite3
from contextlib import contextmanager
from datetime import datetime, timezone
from pathlib import Path

from . import project as project_meta

"""SQLite-backed research-area and workflow state.

Only metadata and file paths are stored here. Rasters, models and reports
stay on disk and are referenced by absolute path so both the QGIS plugin
process (QGIS Python) and the agent process (.venv Python) can share state.
"""

DB_FILENAME = "landslide_ai.sqlite3"
CURRENT_AREA_KEY = "current_area_id"
BOOTSTRAP_KEY = "bootstrapped_v1"
DEFAULT_AREA_NAME = "默认研究区"
UNSET = object()


def utc_now() -> str:
    return datetime.now(timezone.utc).isoformat()


def default_db_path(project_root: str | Path) -> Path:
    return project_meta.resolve_project_paths(project_root).state_db


def default_data_dir_for(project_root: str | Path) -> Path:
    return project_meta.resolve_project_paths(project_root).data_dir


def default_output_root_for(project_root: str | Path) -> Path:
    return project_meta.resolve_project_paths(project_root).output_dir


def normalize_path(value: str | Path | None) -> str | None:
    if value is None:
        return None
    text = str(value).strip()
    if not text:
        return None
    try:
        return str(Path(text).expanduser().resolve())
    except OSError:
        return str(Path(text).expanduser().absolute())


def _read_json(path: Path) -> dict:
    try:
        payload = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError):
        return {}
    return payload if isinstance(payload, dict) else {}


def derive_area_name(
    data_dir: str | Path | None,
    default_data_dir: str | Path | None = None,
) -> str:
    """Infer a stable display name for a standardized data directory."""
    normalized = normalize_path(data_dir)
    if not normalized:
        return DEFAULT_AREA_NAME
    default_normalized = normalize_path(default_data_dir)
    if (
        default_normalized
        and os.path.normcase(normalized) == os.path.normcase(default_normalized)
    ):
        return DEFAULT_AREA_NAME
    manifest = Path(normalized) / "dataset_manifest.json"
    if manifest.is_file():
        dataset_id = str(_read_json(manifest).get("dataset_id") or "").strip()
        if dataset_id:
            return dataset_id
    path = Path(normalized)
    if path.name == "formal" and path.parent.name == "standard":
        return path.parents[1].name
    return path.name or DEFAULT_AREA_NAME


def expected_output_root_for_area(
    project_root: str | Path,
    area: dict | None,
) -> Path | None:
    """Best-effort output directory used when an area has no completed run."""
    if not area:
        return None
    paths = project_meta.resolve_project_paths(project_root)
    return paths.output_dir


class StateStore:
    """Small convenience wrapper around a local SQLite database."""

    def __init__(
        self,
        project_root: str | Path,
        db_path: str | Path | None = None,
    ):
        self.project_root = Path(project_root)
        paths = project_meta.resolve_project_paths(self.project_root)
        self.db_path = (
            Path(db_path)
            if db_path is not None
            else paths.state_db
        )
        self.db_path.parent.mkdir(parents=True, exist_ok=True)
        self._init_schema()

    @contextmanager
    def _connect(self):
        connection = sqlite3.connect(str(self.db_path), timeout=10.0)
        connection.row_factory = sqlite3.Row
        try:
            connection.execute("PRAGMA busy_timeout = 10000")
            connection.execute("PRAGMA foreign_keys = ON")
            yield connection
            connection.commit()
        except Exception:
            connection.rollback()
            raise
        finally:
            connection.close()

    def _init_schema(self) -> None:
        with self._connect() as connection:
            connection.executescript(
                """
                CREATE TABLE IF NOT EXISTS research_areas (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    name TEXT NOT NULL,
                    data_dir TEXT NOT NULL,
                    river_path TEXT,
                    admin_boundary_path TEXT,
                    is_default INTEGER NOT NULL DEFAULT 0,
                    created_at TEXT NOT NULL,
                    updated_at TEXT NOT NULL
                );
                CREATE UNIQUE INDEX IF NOT EXISTS idx_areas_data_dir
                    ON research_areas(data_dir);

                CREATE TABLE IF NOT EXISTS workflow_runs (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    area_id INTEGER NOT NULL
                        REFERENCES research_areas(id) ON DELETE CASCADE,
                    output_root TEXT NOT NULL,
                    model_name TEXT,
                    classification_method TEXT,
                    status TEXT,
                    started_at TEXT,
                    completed_at TEXT,
                    created_at TEXT NOT NULL,
                    updated_at TEXT NOT NULL
                );
                CREATE UNIQUE INDEX IF NOT EXISTS idx_runs_output_root
                    ON workflow_runs(output_root);
                CREATE INDEX IF NOT EXISTS idx_runs_area_status_completed
                    ON workflow_runs(
                        area_id,
                        status,
                        completed_at DESC,
                        updated_at DESC,
                        id DESC
                    );

                CREATE TABLE IF NOT EXISTS app_state (
                    key TEXT PRIMARY KEY,
                    value TEXT
                );
                """
            )

    # ------------------------------------------------------------------
    # app state
    # ------------------------------------------------------------------
    def get_state(self, key: str, default=None):
        with self._connect() as connection:
            row = connection.execute(
                "SELECT value FROM app_state WHERE key = ?",
                (key,),
            ).fetchone()
        return row["value"] if row is not None else default

    def set_state(self, key: str, value) -> None:
        with self._connect() as connection:
            connection.execute(
                """
                INSERT INTO app_state (key, value) VALUES (?, ?)
                ON CONFLICT(key) DO UPDATE SET value = excluded.value
                """,
                (key, None if value is None else str(value)),
            )

    # ------------------------------------------------------------------
    # research areas
    # ------------------------------------------------------------------
    @staticmethod
    def _area_dict(row) -> dict:
        data = dict(row)
        data["is_default"] = bool(data.get("is_default"))
        return data

    @classmethod
    def _run_dict(cls, row) -> dict:
        data = dict(row)
        return data

    def register_area(
        self,
        name: str | None,
        data_dir: str | Path,
        *,
        river_path=UNSET,
        admin_boundary_path=UNSET,
        is_default: bool = False,
        refresh_name: bool = False,
    ) -> dict:
        normalized = normalize_path(data_dir)
        if not normalized:
            raise ValueError("研究区数据目录不能为空")
        paths = project_meta.resolve_project_paths(self.project_root)
        expected_data_dir = normalize_path(paths.data_dir)
        if (
            expected_data_dir is None
            or os.path.normcase(normalized)
            != os.path.normcase(expected_data_dir)
        ):
            raise ValueError(
                "研究项目只能登记项目内的标准化数据目录："
                f"{paths.data_dir}"
            )
        display_name = (name or derive_area_name(normalized)).strip()
        now = utc_now()
        with self._connect() as connection:
            row = connection.execute(
                "SELECT * FROM research_areas "
                "WHERE LOWER(data_dir) = LOWER(?)",
                (normalized,),
            ).fetchone()
            if row is None:
                river_value = (
                    None
                    if river_path is UNSET
                    else normalize_path(river_path)
                )
                admin_value = (
                    None
                    if admin_boundary_path is UNSET
                    else normalize_path(admin_boundary_path)
                )
                cursor = connection.execute(
                    """
                    INSERT INTO research_areas (
                        name, data_dir, river_path,
                        admin_boundary_path, is_default,
                        created_at, updated_at
                    ) VALUES (?, ?, ?, ?, ?, ?, ?)
                    """,
                    (
                        display_name,
                        normalized,
                        river_value,
                        admin_value,
                        1 if is_default else 0,
                        now,
                        now,
                    ),
                )
                area_id = cursor.lastrowid
            else:
                area_id = row["id"]
                updates = []
                values: list = []
                if (
                    refresh_name
                    or not str(row["name"] or "").strip()
                ):
                    updates.append("name = ?")
                    values.append(display_name)
                if is_default and not row["is_default"]:
                    updates.append("is_default = ?")
                    values.append(1)
                if river_path is not UNSET:
                    updates.append("river_path = ?")
                    values.append(normalize_path(river_path))
                if admin_boundary_path is not UNSET:
                    updates.append("admin_boundary_path = ?")
                    values.append(normalize_path(admin_boundary_path))
                if updates:
                    updates.append("updated_at = ?")
                    values.append(now)
                    values.append(area_id)
                    connection.execute(
                        "UPDATE research_areas SET "
                        + ", ".join(updates)
                        + " WHERE id = ?",
                        values,
                    )
            row = connection.execute(
                "SELECT * FROM research_areas WHERE id = ?",
                (area_id,),
            ).fetchone()
        return self._area_dict(row)

    def update_area_paths(
        self,
        area_id: int | None,
        *,
        river_path=UNSET,
        admin_boundary_path=UNSET,
    ) -> dict | None:
        updates = []
        values: list = []
        if river_path is not UNSET:
            updates.append("river_path = ?")
            values.append(normalize_path(river_path))
        if admin_boundary_path is not UNSET:
            updates.append("admin_boundary_path = ?")
            values.append(normalize_path(admin_boundary_path))
        if area_id is None or not updates:
            return self.get_area(area_id) if area_id is not None else None
        updates.append("updated_at = ?")
        values.append(utc_now())
        values.append(int(area_id))
        with self._connect() as connection:
            connection.execute(
                "UPDATE research_areas SET "
                + ", ".join(updates)
                + " WHERE id = ?",
                values,
            )
        return self.get_area(area_id)

    def get_area(self, area_id) -> dict | None:
        if area_id is None:
            return None
        try:
            numeric_id = int(area_id)
        except (TypeError, ValueError):
            return None
        with self._connect() as connection:
            row = connection.execute(
                "SELECT * FROM research_areas WHERE id = ?",
                (numeric_id,),
            ).fetchone()
        return self._area_dict(row) if row is not None else None

    def get_area_by_data_dir(self, data_dir: str | Path) -> dict | None:
        normalized = normalize_path(data_dir)
        if not normalized:
            return None
        with self._connect() as connection:
            row = connection.execute(
                "SELECT * FROM research_areas "
                "WHERE LOWER(data_dir) = LOWER(?)",
                (normalized,),
            ).fetchone()
        return self._area_dict(row) if row is not None else None

    def get_area_by_name(self, name: str) -> dict | None:
        with self._connect() as connection:
            row = connection.execute(
                "SELECT * FROM research_areas WHERE name = ? "
                "ORDER BY id LIMIT 1",
                (str(name),),
            ).fetchone()
        return self._area_dict(row) if row is not None else None

    def list_areas(self) -> list[dict]:
        with self._connect() as connection:
            rows = connection.execute(
                "SELECT * FROM research_areas "
                "ORDER BY is_default DESC, id ASC"
            ).fetchall()
        return [self._area_dict(row) for row in rows]

    def resolve_area(self, identifier) -> dict | None:
        if identifier is None:
            return None
        if isinstance(identifier, dict):
            area_id = identifier.get("id")
            return self.get_area(area_id)
        if isinstance(identifier, int):
            return self.get_area(identifier)
        text = str(identifier).strip()
        if not text:
            return None
        if text.isdigit():
            area = self.get_area(int(text))
            if area is not None:
                return area
        area = self.get_area_by_name(text)
        if area is not None:
            return area
        return self.get_area_by_data_dir(text)

    def set_current_area(self, identifier) -> dict | None:
        area = self.resolve_area(identifier)
        if area is None:
            raise ValueError(f"未找到研究区：{identifier}")
        self.set_state(CURRENT_AREA_KEY, area["id"])
        return area

    def get_current_area(self) -> dict | None:
        raw = self.get_state(CURRENT_AREA_KEY)
        if raw is not None:
            try:
                area = self.get_area(int(raw))
            except (TypeError, ValueError):
                area = None
            if area is not None:
                return area
        latest = self.latest_completed_run()
        if latest is not None:
            area = self.get_area(latest["area_id"])
            if area is not None:
                self.set_state(CURRENT_AREA_KEY, area["id"])
                return area
        areas = self.list_areas()
        if areas:
            default = next(
                (item for item in areas if item.get("is_default")),
                areas[0],
            )
            self.set_state(CURRENT_AREA_KEY, default["id"])
            return default
        return None

    # ------------------------------------------------------------------
    # workflow runs
    # ------------------------------------------------------------------
    def register_run(
        self,
        area_id: int,
        output_root: str | Path,
        *,
        model_name: str | None = None,
        classification_method: str | None = None,
        status: str | None = "completed",
        started_at: str | None = None,
        completed_at: str | None = None,
    ) -> dict:
        normalized = normalize_path(output_root)
        if not normalized:
            raise ValueError("成果目录不能为空")
        now = utc_now()
        with self._connect() as connection:
            row = connection.execute(
                "SELECT * FROM workflow_runs "
                "WHERE LOWER(output_root) = LOWER(?)",
                (normalized,),
            ).fetchone()
            if row is None:
                cursor = connection.execute(
                    """
                    INSERT INTO workflow_runs (
                        area_id, output_root, model_name,
                        classification_method, status,
                        started_at, completed_at,
                        created_at, updated_at
                    ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)
                    """,
                    (
                        int(area_id),
                        normalized,
                        model_name,
                        classification_method,
                        status,
                        started_at,
                        completed_at,
                        now,
                        now,
                    ),
                )
                run_id = cursor.lastrowid
            else:
                run_id = row["id"]
                connection.execute(
                    """
                    UPDATE workflow_runs SET
                        area_id = ?,
                        model_name = COALESCE(?, model_name),
                        classification_method = COALESCE(
                            ?, classification_method
                        ),
                        status = COALESCE(?, status),
                        started_at = COALESCE(?, started_at),
                        completed_at = COALESCE(?, completed_at),
                        updated_at = ?
                    WHERE id = ?
                    """,
                    (
                        int(area_id),
                        model_name,
                        classification_method,
                        status,
                        started_at,
                        completed_at,
                        now,
                        run_id,
                    ),
                )
            row = connection.execute(
                """
                SELECT r.*, a.name AS area_name, a.data_dir AS data_dir,
                       a.river_path AS river_path,
                       a.admin_boundary_path AS admin_boundary_path,
                       a.is_default AS is_default
                FROM workflow_runs r
                JOIN research_areas a ON a.id = r.area_id
                WHERE r.id = ?
                """,
                (run_id,),
            ).fetchone()
        return self._run_dict(row)

    def get_run_by_output_root(self, output_root: str | Path) -> dict | None:
        normalized = normalize_path(output_root)
        if not normalized:
            return None
        with self._connect() as connection:
            row = connection.execute(
                """
                SELECT r.*, a.name AS area_name, a.data_dir AS data_dir,
                       a.river_path AS river_path,
                       a.admin_boundary_path AS admin_boundary_path,
                       a.is_default AS is_default
                FROM workflow_runs r
                JOIN research_areas a ON a.id = r.area_id
                WHERE LOWER(r.output_root) = LOWER(?)
                """,
                (normalized,),
            ).fetchone()
        if row is None:
            return None
        data = self._run_dict(row)
        data["is_default"] = bool(data.get("is_default"))
        return data

    def get_area_by_output_root(self, output_root: str | Path) -> dict | None:
        run = self.get_run_by_output_root(output_root)
        if run is None:
            return None
        return self.get_area(run["area_id"])

    def latest_run_for_area(
        self,
        area_id: int,
        *,
        completed_only: bool = True,
    ) -> dict | None:
        query = [
            "SELECT r.*, a.name AS area_name, a.data_dir AS data_dir,",
            "a.river_path AS river_path,",
            "a.admin_boundary_path AS admin_boundary_path,",
            "a.is_default AS is_default",
            "FROM workflow_runs r",
            "JOIN research_areas a ON a.id = r.area_id",
            "WHERE r.area_id = ?",
        ]
        if completed_only:
            query.append("AND r.status = 'completed'")
        query.append(
            "ORDER BY COALESCE(r.completed_at, r.updated_at) DESC,"
            " r.id DESC LIMIT 1"
        )
        with self._connect() as connection:
            row = connection.execute(
                " ".join(query),
                (int(area_id),),
            ).fetchone()
        if row is None:
            return None
        data = self._run_dict(row)
        data["is_default"] = bool(data.get("is_default"))
        return data

    def list_runs_for_area(
        self,
        area_id: int,
        *,
        completed_only: bool = True,
    ) -> list[dict]:
        query = [
            "SELECT r.*, a.name AS area_name, a.data_dir AS data_dir,",
            "a.river_path AS river_path,",
            "a.admin_boundary_path AS admin_boundary_path,",
            "a.is_default AS is_default",
            "FROM workflow_runs r",
            "JOIN research_areas a ON a.id = r.area_id",
            "WHERE r.area_id = ?",
        ]
        if completed_only:
            query.append("AND r.status = 'completed'")
        query.append(
            "ORDER BY COALESCE(r.completed_at, r.updated_at) DESC,"
            " r.id DESC"
        )
        with self._connect() as connection:
            rows = connection.execute(
                " ".join(query),
                (int(area_id),),
            ).fetchall()
        results = []
        for row in rows:
            data = self._run_dict(row)
            data["is_default"] = bool(data.get("is_default"))
            results.append(data)
        return results

    def latest_completed_run(self) -> dict | None:
        with self._connect() as connection:
            row = connection.execute(
                """
                SELECT r.*, a.name AS area_name, a.data_dir AS data_dir,
                       a.river_path AS river_path,
                       a.admin_boundary_path AS admin_boundary_path,
                       a.is_default AS is_default
                FROM workflow_runs r
                JOIN research_areas a ON a.id = r.area_id
                WHERE r.status = 'completed'
                ORDER BY COALESCE(r.completed_at, r.updated_at) DESC,
                         r.id DESC
                LIMIT 1
                """
            ).fetchone()
        if row is None:
            return None
        data = self._run_dict(row)
        data["is_default"] = bool(data.get("is_default"))
        return data

    def latest_prepared_area(self) -> dict | None:
        """Return the non-default area without a completed run, if any."""
        with self._connect() as connection:
            row = connection.execute(
                """
                SELECT a.* FROM research_areas a
                WHERE a.is_default = 0
                  AND NOT EXISTS (
                      SELECT 1 FROM workflow_runs r
                      WHERE r.area_id = a.id
                        AND r.status = 'completed'
                  )
                ORDER BY a.id DESC LIMIT 1
                """
            ).fetchone()
        return self._area_dict(row) if row is not None else None

    # ------------------------------------------------------------------
    # bootstrap / sync
    # ------------------------------------------------------------------
    def _bootstrap_project(self, default_data_dir=None) -> dict:
        paths = project_meta.resolve_project_paths(self.project_root)
        project_meta.relocate_project_paths(self.project_root)
        payload = project_meta.load_project(self.project_root)
        data_dir = normalize_path(default_data_dir or paths.data_dir)
        if not data_dir:
            raise ValueError("项目标准化数据目录不能为空")
        with self._connect() as connection:
            # The manifest files are the source of truth. The SQLite rows
            # are only a disposable index and are rebuilt on every bootstrap.
            connection.execute("DELETE FROM workflow_runs")
            connection.execute(
                "DELETE FROM research_areas "
                "WHERE LOWER(data_dir) <> LOWER(?)",
                (data_dir,),
            )
        vectors = payload.get("vectors")
        if not isinstance(vectors, dict):
            vectors = {}
        river = project_meta.vector_path(
            self.project_root,
            vectors.get("river"),
        )
        admin = project_meta.vector_path(
            self.project_root,
            vectors.get("admin_boundary"),
        )
        area = self.register_area(
            str(payload.get("name") or self.project_root.name),
            data_dir,
            is_default=True,
            refresh_name=True,
            river_path=normalize_path(river) if river else None,
            admin_boundary_path=normalize_path(admin) if admin else None,
        )
        summary = {"areas": 1, "runs": 0, "bootstrapped": True}
        if paths.output_dir.is_dir():
            manifests = sorted(
                paths.output_dir.glob("*/workflow_manifest.json"),
                key=lambda path: path.stat().st_mtime,
            )
            for manifest_path in manifests:
                manifest = _read_json(manifest_path)
                manifest_status = str(
                    manifest.get("status") or "completed"
                )
                if manifest_status not in {
                    "running",
                    "completed",
                    "failed",
                    "cancelled",
                }:
                    continue
                config = manifest.get("config") or {}
                completed_at = manifest.get("completed_at_utc")
                if manifest_status == "completed" and not completed_at:
                    completed_at = datetime.fromtimestamp(
                        manifest_path.stat().st_mtime,
                        tz=timezone.utc,
                    ).isoformat()
                self.register_run(
                    area["id"],
                    manifest_path.parent,
                    model_name=config.get("model_name"),
                    classification_method=config.get(
                        "classification_method"
                    ),
                    status=manifest_status,
                    started_at=manifest.get("started_at_utc"),
                    completed_at=completed_at,
                )
                summary["runs"] += 1
        self.set_current_area(area["id"])
        self.set_state(BOOTSTRAP_KEY, "1")
        return summary

    def ensure_bootstrapped(
        self,
        *,
        default_data_dir: str | Path | None = None,
        default_output_root: str | Path | None = None,
    ) -> dict:
        # ``default_output_root`` remains accepted for callers that use the
        # shared API, but a project's output directory is fixed by project.json.
        del default_output_root
        return self._bootstrap_project(default_data_dir)

    def current_area_with_run(self) -> dict | None:
        area = self.get_current_area()
        if area is None:
            return None
        data = dict(area)
        data["latest_run"] = self.latest_run_for_area(
            area["id"],
            completed_only=True,
        )
        data["output_root"] = (
            data["latest_run"]["output_root"]
            if data["latest_run"]
            else None
        )
        return data


# ----------------------------------------------------------------------
# high-level helpers shared by plugin and agent
# ----------------------------------------------------------------------
def register_prepared_area(
    project_root: str | Path,
    data_dir: str | Path,
    *,
    name: str | None = None,
    river_path=UNSET,
    admin_boundary_path=UNSET,
    make_current: bool = True,
) -> dict:
    project_root = Path(project_root)
    paths = project_meta.resolve_project_paths(project_root)
    normalized = normalize_path(data_dir)
    expected = normalize_path(paths.data_dir)
    if not normalized or normalized != expected:
        raise ValueError(
            "研究项目的标准化数据必须写入项目目录内的 "
            f"{paths.data_dir}，收到：{normalized}"
        )
    store = StateStore(project_root)
    store.ensure_bootstrapped(
        default_data_dir=paths.data_dir,
    )
    vector_kwargs = {}
    if river_path is not UNSET:
        vector_kwargs["river_path"] = river_path
    if admin_boundary_path is not UNSET:
        vector_kwargs["admin_boundary_path"] = admin_boundary_path
    payload = project_meta.load_project(project_root)
    if vector_kwargs:
        payload = project_meta.set_project_vectors(
            project_root,
            copy_into_input=True,
            **vector_kwargs,
        )
    vectors = payload.get("vectors")
    if not isinstance(vectors, dict):
        vectors = {}
    river = project_meta.vector_path(
        project_root,
        vectors.get("river"),
    )
    admin = project_meta.vector_path(
        project_root,
        vectors.get("admin_boundary"),
    )
    area = store.register_area(
        str(
            name
            or payload.get("name")
            or project_root.name
        ),
        expected,
        is_default=True,
        refresh_name=True,
        river_path=normalize_path(river) if river else None,
        admin_boundary_path=normalize_path(admin) if admin else None,
    )
    if make_current:
        store.set_current_area(area["id"])
    return area


def register_workflow_output(
    project_root: str | Path,
    output_root: str | Path,
    *,
    data_dir: str | Path | None = None,
    model_name: str | None = None,
    classification_method: str | None = None,
    status: str | None = None,
    started_at: str | None = None,
    completed_at: str | None = None,
    make_current: bool = True,
) -> dict:
    """Register or update a workflow run and its research area."""
    project_root = Path(project_root)
    output_path = Path(output_root)
    paths = project_meta.resolve_project_paths(project_root)
    store = StateStore(project_root)
    store.ensure_bootstrapped(
        default_data_dir=paths.data_dir,
    )
    resolved_output = output_path.expanduser().resolve()
    if (
        resolved_output.parent != paths.output_dir
        or not project_meta.is_path_within(
            resolved_output,
            paths.output_dir,
        )
    ):
        raise ValueError(
            "研究项目的工作流成果必须写入项目 output 目录："
            f"{paths.output_dir}"
        )
    if data_dir is not None:
        normalized_data = normalize_path(data_dir)
        if normalized_data != normalize_path(paths.data_dir):
            raise ValueError(
                "研究项目只能登记项目内的标准化数据目录："
                f"{paths.data_dir}"
            )
    manifest = _read_json(
        resolved_output / "workflow_manifest.json"
    )
    config = manifest.get("config") or {}
    resolved_model = model_name or config.get("model_name")
    resolved_method = (
        classification_method or config.get("classification_method")
    )
    resolved_status = status or manifest.get("status") or "completed"
    resolved_started = started_at or manifest.get("started_at_utc")
    resolved_completed = completed_at or manifest.get("completed_at_utc")
    if resolved_status == "completed" and not resolved_completed:
        resolved_completed = utc_now()
    area = store.get_current_area()
    if area is None:
        areas = store.list_areas()
        if not areas:
            raise RuntimeError("项目状态库中没有可用研究区")
        area = areas[0]
    run = store.register_run(
        area["id"],
        resolved_output,
        model_name=resolved_model,
        classification_method=resolved_method,
        status=resolved_status,
        started_at=resolved_started,
        completed_at=resolved_completed,
    )
    if make_current and resolved_status == "completed":
        store.set_current_area(area["id"])
    return {"area": area, "run": run}


# ----------------------------------------------------------------------
# vector overlays / admin layers
# ----------------------------------------------------------------------
_VECTOR_SUFFIXES = {".shp", ".gpkg", ".geojson"}
_RIVER_TOKENS = ("river", "水系", "河流", "河道")
_ADMIN_TOKENS = (
    "斜坡单元",
    "xiepodanyuan",
    "乡镇",
    "township",
    "town",
    "行政",
    "admin",
    "boundary",
    "县界",
    "边界",
)


def _area_storage_dir(project_root: str | Path, area: dict | None) -> Path | None:
    if not area:
        return None
    paths = project_meta.resolve_project_paths(project_root)
    return paths.input_dir


def _find_vector_by_tokens(
    root: Path | None,
    tokens: tuple[str, ...],
    *,
    exclude_tokens: tuple[str, ...] = (),
) -> Path | None:
    if root is None or not root.is_dir():
        return None
    matches = []
    for path in sorted(root.rglob("*")):
        if not path.is_file() or path.suffix.lower() not in _VECTOR_SUFFIXES:
            continue
        lowered = path.name.lower()
        if any(token.lower() in lowered for token in exclude_tokens):
            continue
        if any(token.lower() in lowered for token in tokens):
            matches.append(path)
    return matches[0] if matches else None


def resolve_river_path(
    project_root: str | Path,
    area: dict | None = None,
    *,
    store: StateStore | None = None,
) -> tuple[Path | None, str]:
    """Resolve the river vector stored inside the active project."""
    project_root = Path(project_root)
    paths = project_meta.resolve_project_paths(project_root)
    if area is None and store is not None:
        area = store.get_current_area()
    if area is not None:
        configured = area.get("river_path")
        if configured:
            candidate = Path(configured)
            if not candidate.is_absolute():
                candidate = project_root / candidate
            if candidate.is_file():
                return candidate, f"当前研究区水系：{candidate.name}"
            return (
                None,
                "当前项目配置的水系矢量不存在："
                f"{candidate}。请在“配置 → 当前项目设置”中重新指定。",
            )
        discovered = _find_vector_by_tokens(
            paths.input_dir,
            _RIVER_TOKENS,
        )
        if discovered is not None:
            return discovered, f"当前项目水系：{discovered.name}"
        return (
            None,
            "当前项目尚未配置水系矢量，请在“配置 → 当前项目设置”中"
            "指定项目 input 目录内的水系文件。",
        )
    discovered = _find_vector_by_tokens(
        paths.input_dir,
        _RIVER_TOKENS,
    )
    if discovered is not None:
        return discovered, f"当前项目水系：{discovered.name}"
    return (
        None,
        "当前项目尚未配置水系矢量，请在“配置 → 当前项目设置”中指定。",
    )


def resolved_admin_boundary(
    project_root: str | Path,
    area: dict | None,
) -> Path | None:
    project_root = Path(project_root)
    if area is None:
        return None
    configured = area.get("admin_boundary_path")
    if configured:
        candidate = Path(configured)
        if not candidate.is_absolute():
            candidate = project_root / candidate
        if candidate.is_file():
            return candidate
    discovered = _find_vector_by_tokens(
        _area_storage_dir(project_root, area),
        _ADMIN_TOKENS,
        exclude_tokens=_RIVER_TOKENS,
    )
    return discovered
