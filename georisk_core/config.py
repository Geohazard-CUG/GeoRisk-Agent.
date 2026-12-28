from __future__ import annotations

import os
from dataclasses import dataclass
from pathlib import Path


@dataclass(frozen=True)
class GeoRiskSettings:
    """Central runtime configuration for georisk_core."""

    repo_root: Path
    data_root: Path
    projects_root: Path
    kb_root: Path
    kb_db_path: Path
    default_project: str
    tile_host: str
    tile_port: int
    docling_url: str | None
    vlm_api_key: str | None
    vlm_base_url: str | None
    vlm_model: str
    database_url: str | None = None

    @classmethod
    def from_env(cls, repo_root: Path | None = None) -> "GeoRiskSettings":
        root = (
            Path(repo_root).resolve()
            if repo_root is not None
            else Path(
                os.environ.get(
                    "GEORISK_REPO_ROOT",
                    Path(__file__).resolve().parent.parent,
                )
            ).resolve()
        )
        data_root = Path(
            os.environ.get("GEORISK_DATA_ROOT", root / "data")
        ).resolve()
        projects_root = Path(
            os.environ.get("GEORISK_PROJECTS_ROOT", data_root / "projects")
        ).resolve()
        kb_root = Path(
            os.environ.get("GEORISK_KB_ROOT", data_root / "kb")
        ).resolve()
        kb_db_path = Path(
            os.environ.get("GEORISK_KB_DB", data_root / "kb_index.sqlite3")
        ).resolve()
        database_url = (
            os.environ.get("GEORISK_DATABASE_URL")
            or os.environ.get("DATABASE_URL")
            or None
        )
        return cls(
            repo_root=root,
            data_root=data_root,
            projects_root=projects_root,
            kb_root=kb_root,
            kb_db_path=kb_db_path,
            default_project=os.environ.get("GEORISK_DEFAULT_PROJECT", "demo_zigui"),
            tile_host=os.environ.get("GEORISK_TILE_HOST", "127.0.0.1"),
            tile_port=int(os.environ.get("GEORISK_TILE_PORT", "18765")),
            docling_url=os.environ.get("GEORISK_DOCLING_URL") or None,
            vlm_api_key=os.environ.get("GEORISK_VLM_API_KEY") or None,
            vlm_base_url=os.environ.get("GEORISK_VLM_BASE_URL") or None,
            vlm_model=os.environ.get("GEORISK_VLM_MODEL", "qwen-vl-max"),
            database_url=database_url.strip() if database_url else None,
        )

    def ensure_dirs(self) -> None:
        self.data_root.mkdir(parents=True, exist_ok=True)
        self.projects_root.mkdir(parents=True, exist_ok=True)
        for lib in ("standards", "projects", "general"):
            (self.kb_root / lib).mkdir(parents=True, exist_ok=True)
