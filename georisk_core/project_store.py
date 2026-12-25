from __future__ import annotations

import json
import time
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

from .config import GeoRiskSettings


class ProjectStore:
    """Manages per-project spatial files, ROI state, map sync events, and overlays."""

    def __init__(self, settings: GeoRiskSettings) -> None:
        self.settings = settings
        self.settings.ensure_dirs()

    def project_dir(self, project_id: str | None = None) -> Path:
        pid = (project_id or self.settings.default_project).strip()
        if not pid or "/" in pid or "\\" in pid or ".." in pid:
            raise ValueError(f"非法项目 ID：{pid}")
        return (self.settings.projects_root / pid).resolve()

    def list_projects(self) -> list[dict[str, Any]]:
        out = []
        if not self.settings.projects_root.exists():
            return out
        for d in sorted(self.settings.projects_root.iterdir()):
            if not d.is_dir() or d.name.startswith("."):
                continue
            meta_file = d / "project.json"
            if meta_file.is_file():
                try:
                    meta = json.loads(meta_file.read_text(encoding="utf-8"))
                except json.JSONDecodeError:
                    meta = {"project_id": d.name, "name": d.name}
            else:
                meta = {"project_id": d.name, "name": d.name}
            meta.setdefault("project_id", d.name)
            out.append(meta)
        return out

    def get_project_meta(self, project_id: str | None = None) -> dict[str, Any]:
        pdir = self.project_dir(project_id)
        if not pdir.exists():
            raise FileNotFoundError(f"项目不存在：{pdir.name}")
        meta_file = pdir / "project.json"
        if meta_file.is_file():
            return json.loads(meta_file.read_text(encoding="utf-8"))
        return {"project_id": pdir.name, "name": pdir.name}

    def save_roi(self, project_id: str | None, roi_geojson: dict[str, Any]) -> dict[str, Any]:
        pdir = self.project_dir(project_id)
        out_dir = pdir / "outputs"
        out_dir.mkdir(parents=True, exist_ok=True)
        payload = {
            "saved_at": datetime.now(timezone.utc).isoformat(),
            "geojson": roi_geojson,
        }
        (out_dir / "current_roi.geojson").write_text(
            json.dumps(payload, ensure_ascii=False, indent=2),
            encoding="utf-8",
        )
        return payload

    def get_roi(self, project_id: str | None = None) -> dict[str, Any] | None:
        path = self.project_dir(project_id) / "outputs" / "current_roi.geojson"
        if not path.is_file():
            return None
        return json.loads(path.read_text(encoding="utf-8"))

    def push_map_event(
        self,
        project_id: str | None,
        *,
        event_type: str,
        bbox: list[float] | None = None,
        active_layers: list[str] | None = None,
        highlight_id: str | None = None,
        message: str | None = None,
    ) -> dict[str, Any]:
        pdir = self.project_dir(project_id)
        out_dir = pdir / "outputs"
        out_dir.mkdir(parents=True, exist_ok=True)
        events_file = out_dir / "map_events.json"
        events: list[dict[str, Any]] = []
        if events_file.is_file():
            try:
                events = json.loads(events_file.read_text(encoding="utf-8"))
            except json.JSONDecodeError:
                events = []
        event = {
            "seq": int(time.time() * 1000),
            "timestamp": datetime.now(timezone.utc).isoformat(),
            "type": event_type,
            "bbox": bbox,
            "active_layers": active_layers,
            "highlight_id": highlight_id,
            "message": message,
        }
        events.append(event)
        events = events[-30:]
        events_file.write_text(
            json.dumps(events, ensure_ascii=False, indent=2),
            encoding="utf-8",
        )
        return event

    def get_map_events(self, project_id: str | None = None, since_seq: int = 0) -> list[dict[str, Any]]:
        events_file = self.project_dir(project_id) / "outputs" / "map_events.json"
        if not events_file.is_file():
            return []
        try:
            events = json.loads(events_file.read_text(encoding="utf-8"))
        except json.JSONDecodeError:
            return []
        return [e for e in events if int(e.get("seq", 0)) > since_seq]
