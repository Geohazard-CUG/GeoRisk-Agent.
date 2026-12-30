from __future__ import annotations

import json
import re
import shutil
import threading
import time
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

from .config import GeoRiskSettings
from .db import get_db

_FILE_META_LOCK = threading.Lock()
_FILE_META_CACHE: dict[str, tuple[tuple[int, int], dict[str, Any]]] = {}
_FILE_META_MAX = 512


RASTER_LAYER_SPECS: list[dict[str, str]] = [
    {"id": "elevation", "label": "高程 DEM", "group": "地形因子", "required_for": "spatial_stats,susceptibility"},
    {"id": "slope", "label": "坡度 Slope", "group": "地形因子", "required_for": "spatial_stats,susceptibility"},
    {"id": "aspect", "label": "坡向 Aspect", "group": "地形因子", "required_for": "susceptibility"},
    {"id": "lithology", "label": "工程地质岩组", "group": "地质因子", "required_for": "spatial_stats,susceptibility"},
    {"id": "dist_to_fault", "label": "距断裂带距离", "group": "地质因子", "required_for": "spatial_stats,susceptibility"},
    {"id": "dist_to_river", "label": "距水系距离", "group": "水文因子", "required_for": "susceptibility"},
    {"id": "rainfall", "label": "年均降雨量", "group": "气象因子", "required_for": "susceptibility"},
    {"id": "ndvi", "label": "植被指数 NDVI", "group": "地表因子", "required_for": "susceptibility"},
    {"id": "twi", "label": "地形湿度指数 TWI", "group": "水文因子", "required_for": "susceptibility"},
    {"id": "land_use", "label": "土地利用", "group": "地表因子", "required_for": "susceptibility"},
    {"id": "landslide_locations", "label": "历史滑坡样本栅格", "group": "样本标签", "required_for": "susceptibility"},
    {"id": "insar_los_vel", "label": "InSAR LOS 形变速率", "group": "形变监测", "required_for": "insar_detect"},
    {"id": "insar_coherence", "label": "InSAR 相干系数", "group": "形变监测", "required_for": "insar_detect"},
    {"id": "optical_rgb", "label": "高分光学影像 RGB", "group": "光学解译", "required_for": "insar_detect"},
    {"id": "vulnerability", "label": "承灾体易损性/人口暴露", "group": "风险评价", "required_for": "risk_assessment"},
]

VECTOR_LAYER_SPECS: list[dict[str, str]] = [
    {"id": "landslides", "label": "历史滑坡隐患点", "group": "隐患编目", "required_for": "spatial_stats,susceptibility"},
    {"id": "faults", "label": "活动断裂带", "group": "构造矢量", "required_for": "spatial_stats"},
    {"id": "townships", "label": "乡镇行政区界", "group": "行政区划", "required_for": "spatial_stats,risk_assessment"},
    {"id": "buildings", "label": "居民点/建筑承灾体", "group": "承灾体", "required_for": "risk_assessment"},
    {"id": "roads", "label": "交通干线/道路", "group": "承灾体", "required_for": "risk_assessment"},
]

_SAFE_ID_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9_-]{1,62}$")
_SAFE_SLUG_RE = re.compile(r"^[a-z0-9][a-z0-9-]{1,47}$")

_CN_SLUG_HINTS: dict[str, str] = {
    "秭归": "zigui",
    "巴东": "badong",
    "奉节": "fengjie",
    "水布垭": "shuibuya",
    "巫山": "wushan",
    "兴山": "xingshan",
    "恩施": "enshi",
    "黄冈": "huanggang",
    "宜昌": "yichang",
    "三峡": "sanxia",
    "滑坡": "landslide",
    "崩塌": "rockfall",
}


def _generate_base_slug(name: str, project_id: str) -> str:
    lower_name = (name or "").strip().lower()
    ascii_part = re.sub(r"[^a-z0-9]+", "-", lower_name).strip("-")
    if len(ascii_part) >= 2:
        return ascii_part[:42]
    matched: list[str] = []
    for cn, en in _CN_SLUG_HINTS.items():
        if cn in (name or "") and en not in matched:
            matched.append(en)
    if matched:
        return "-".join(matched)[:42]
    fallback = re.sub(r"[^a-z0-9]+", "-", project_id.lower()).strip("-")
    return (fallback or "project")[:42]


def _geojson_bbox(obj: dict[str, Any]) -> list[float] | None:
    xs: list[float] = []
    ys: list[float] = []

    def walk(coords: Any) -> None:
        if not isinstance(coords, list) or not coords:
            return
        if isinstance(coords[0], (int, float)) and len(coords) >= 2:
            xs.append(float(coords[0]))
            ys.append(float(coords[1]))
        else:
            for item in coords:
                walk(item)

    if obj.get("type") == "FeatureCollection":
        for f in obj.get("features", []):
            geom = (f or {}).get("geometry") or {}
            walk(geom.get("coordinates"))
    elif obj.get("type") == "Feature":
        geom = obj.get("geometry") or {}
        walk(geom.get("coordinates"))
    elif obj.get("coordinates"):
        walk(obj.get("coordinates"))
    if not xs or not ys:
        return None
    return [min(xs), min(ys), max(xs), max(ys)]


class ProjectStore:
    """Manages per-project spatial files, ROI state, map sync events, and overlays."""

    def __init__(self, settings: GeoRiskSettings) -> None:
        self.settings = settings
        self.settings.ensure_dirs()
        self.db = get_db(settings.database_url)
        if self.db is not None:
            self._sync_disk_projects_to_db()

    def _sync_disk_projects_to_db(self) -> None:
        """Ensure existing disk projects (e.g. demo_zigui) are registered in PostgreSQL."""
        if self.db is None or not self.settings.projects_root.exists():
            return
        active_disk = ""
        af = self._active_project_file()
        if af.is_file():
            active_disk = af.read_text(encoding="utf-8").strip()
        with self.db.connection() as conn:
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
                meta.setdefault("name", d.name)
                slug_val = str(meta.get("slug") or "").strip().lower()
                if not slug_val or not _SAFE_SLUG_RE.match(slug_val):
                    base_slug = _generate_base_slug(str(meta.get("name") or ""), d.name)
                    slug_val = base_slug
                    suffix = 2
                    while True:
                        hit = conn.execute(
                            "SELECT project_id FROM projects WHERE slug = %s AND project_id <> %s",
                            (slug_val, d.name),
                        ).fetchone()
                        if not hit:
                            break
                        slug_val = f"{base_slug}-{suffix}"
                        suffix += 1
                    meta["slug"] = slug_val
                    try:
                        (d / "project.json").write_text(json.dumps(meta, ensure_ascii=False, indent=2), encoding="utf-8")
                    except Exception:
                        pass
                conn.execute(
                    """
                    INSERT INTO projects
                        (project_id, slug, name, region, description, crs, bounds, center,
                         created_by, created_at, synthetic, meta, is_active)
                    VALUES (%s, %s, %s, %s, %s, %s, %s::jsonb, %s::jsonb, %s, %s, %s, %s::jsonb, %s)
                    ON CONFLICT (project_id) DO UPDATE SET
                        slug = COALESCE(NULLIF(projects.slug, ''), EXCLUDED.slug)
                    """,
                    (
                        d.name,
                        slug_val,
                        str(meta.get("name") or d.name),
                        str(meta.get("region") or ""),
                        str(meta.get("description") or ""),
                        str(meta.get("crs") or "EPSG:4326"),
                        json.dumps(meta.get("bounds")) if meta.get("bounds") is not None else None,
                        json.dumps(meta.get("center")) if meta.get("center") is not None else None,
                        str(meta.get("created_by") or "admin"),
                        str(meta.get("created_at") or datetime.now(timezone.utc).isoformat()),
                        bool(meta.get("synthetic", False)),
                        json.dumps(meta, ensure_ascii=False),
                        False,
                    ),
                )
                self.db.sync_project_geom(conn, d.name, meta.get("bounds"))
                creator = str(meta.get("created_by") or "").strip()
                if creator and creator.lower() not in {"system", "agent", "系统示范"}:
                    conn.execute(
                        """
                        INSERT INTO project_members (project_id, username, role, added_by, created_at)
                        VALUES (%s, %s, 'owner', 'system_migration', %s)
                        ON CONFLICT (project_id, username) DO NOTHING
                        """,
                        (d.name, creator, str(meta.get("created_at") or datetime.now(timezone.utc).isoformat())),
                    )

    @staticmethod
    def normalize_system_role(role: str | None) -> str:
        r = (role or "").strip().lower()
        return "sys_admin" if r in {"admin", "sys_admin", "superadmin"} else "member"

    @staticmethod
    def _role_rank(role: str | None) -> int:
        return {"viewer": 1, "editor": 2, "owner": 3, "sys_admin": 4}.get((role or "").strip().lower(), 0)

    def _members_file(self, pdir: Path) -> Path:
        return pdir / "members.json"

    def _read_disk_members(self, pdir: Path) -> list[dict[str, Any]]:
        fp = self._members_file(pdir)
        if fp.is_file():
            try:
                data = json.loads(fp.read_text(encoding="utf-8"))
                if isinstance(data, list):
                    return data
            except Exception:
                pass
        meta_file = pdir / "project.json"
        if meta_file.is_file():
            try:
                meta = json.loads(meta_file.read_text(encoding="utf-8"))
                creator = str(meta.get("created_by") or "").strip()
                if creator and creator.lower() not in {"system", "agent", "系统示范"}:
                    return [{
                        "project_id": pdir.name,
                        "username": creator,
                        "role": "owner",
                        "added_by": "system",
                        "created_at": str(meta.get("created_at") or datetime.now(timezone.utc).isoformat()),
                    }]
            except Exception:
                pass
        return []

    def _write_disk_members(self, pdir: Path, rows: list[dict[str, Any]]) -> None:
        self._members_file(pdir).write_text(
            json.dumps(rows, ensure_ascii=False, indent=2),
            encoding="utf-8",
        )

    def list_project_members(self, project_id: str) -> list[dict[str, Any]]:
        pdir = self.project_dir(project_id)
        if not pdir.is_dir():
            raise FileNotFoundError(f"项目不存在：{project_id}")
        if self.db is not None:
            with self.db.connection() as conn:
                rows = conn.execute(
                    """
                    SELECT project_id, username, role, added_by, created_at
                    FROM project_members
                    WHERE project_id = %s
                    ORDER BY CASE role WHEN 'owner' THEN 1 WHEN 'editor' THEN 2 ELSE 3 END, username ASC
                    """,
                    (pdir.name,),
                ).fetchall()
            return [dict(r) for r in rows]
        rows = self._read_disk_members(pdir)
        order = {"owner": 1, "editor": 2, "viewer": 3}
        return sorted(rows, key=lambda r: (order.get(r.get("role", "viewer"), 9), r.get("username", "")))

    def upsert_project_member(
        self,
        project_id: str,
        *,
        username: str,
        role: str,
        added_by: str = "admin",
    ) -> dict[str, Any]:
        pdir = self.project_dir(project_id)
        if not pdir.is_dir():
            raise FileNotFoundError(f"项目不存在：{project_id}")
        uname = username.strip()
        clean_role = role.strip().lower()
        if not uname:
            raise ValueError("用户名不能为空")
        if clean_role not in {"owner", "editor", "viewer"}:
            raise ValueError("项目角色必须为 owner / editor / viewer")
        now_iso = datetime.now(timezone.utc).isoformat()
        if self.db is not None:
            with self.db.connection() as conn:
                conn.execute(
                    """
                    INSERT INTO project_members (project_id, username, role, added_by, created_at)
                    VALUES (%s, %s, %s, %s, %s)
                    ON CONFLICT (project_id, username) DO UPDATE SET
                        role = EXCLUDED.role,
                        added_by = EXCLUDED.added_by
                    """,
                    (pdir.name, uname, clean_role, added_by, now_iso),
                )
        else:
            rows = [r for r in self._read_disk_members(pdir) if r.get("username") != uname]
            rows.append({
                "project_id": pdir.name,
                "username": uname,
                "role": clean_role,
                "added_by": added_by,
                "created_at": now_iso,
            })
            self._write_disk_members(pdir, rows)
        return {"project_id": pdir.name, "username": uname, "role": clean_role, "added_by": added_by}

    def remove_project_member(
        self,
        project_id: str,
        username: str,
        *,
        allow_remove_last_owner: bool = False,
    ) -> dict[str, Any]:
        pdir = self.project_dir(project_id)
        if not pdir.is_dir():
            raise FileNotFoundError(f"项目不存在：{project_id}")
        uname = username.strip()
        members = self.list_project_members(pdir.name)
        target = next((m for m in members if m["username"] == uname), None)
        if target is None:
            raise FileNotFoundError(f"成员不在当前项目中：{uname}")
        owners = [m for m in members if m["role"] == "owner"]
        if target["role"] == "owner" and len(owners) <= 1 and not allow_remove_last_owner:
            raise ValueError("至少需要保留一名项目负责人（owner），请先指定新负责人后再移除")
        if self.db is not None:
            with self.db.connection() as conn:
                conn.execute(
                    "DELETE FROM project_members WHERE project_id = %s AND username = %s",
                    (pdir.name, uname),
                )
        else:
            rows = [r for r in members if r["username"] != uname]
            self._write_disk_members(pdir, rows)
        return {"ok": True, "project_id": pdir.name, "removed": uname}

    def get_user_project_role(
        self,
        project_id: str,
        username: str,
        system_role: str = "member",
    ) -> str | None:
        pdir = self.project_dir(project_id)
        if not pdir.is_dir():
            return None
        sys_role = self.normalize_system_role(system_role)
        uname = (username or "").strip()
        member_role: str | None = None
        if uname:
            if self.db is not None:
                with self.db.connection() as conn:
                    row = conn.execute(
                        "SELECT role FROM project_members WHERE project_id = %s AND username = %s",
                        (pdir.name, uname),
                    ).fetchone()
                if row:
                    member_role = str(row["role"])
            else:
                for m in self._read_disk_members(pdir):
                    if m.get("username") == uname:
                        member_role = str(m.get("role"))
                        break
        if sys_role == "sys_admin":
            return member_role or "sys_admin"
        return member_role

    def check_project_permission(
        self,
        project_id: str,
        username: str,
        system_role: str = "member",
        *,
        min_role: str = "viewer",
    ) -> str:
        pdir = self.project_dir(project_id)
        if not pdir.is_dir():
            raise FileNotFoundError(f"项目不存在：{project_id}")
        sys_role = self.normalize_system_role(system_role)
        if sys_role == "sys_admin":
            return self.get_user_project_role(pdir.name, username, sys_role) or "sys_admin"
        actual = self.get_user_project_role(pdir.name, username, sys_role)
        if self._role_rank(actual) < self._role_rank(min_role):
            role_cn = {"viewer": "只读成员", "editor": "项目编辑", "owner": "项目负责人"}.get(min_role, min_role)
            raise PermissionError(f"无权访问项目 {pdir.name}（需要「{role_cn}」及以上权限）")
        return actual or "viewer"

    def list_projects_for_user(
        self,
        username: str,
        system_role: str = "member",
    ) -> list[dict[str, Any]]:
        all_projects = self.list_projects()
        sys_role = self.normalize_system_role(system_role)
        uname = (username or "").strip()

        member_counts: dict[str, int] = {}
        user_roles: dict[str, str] = {}
        if self.db is not None:
            with self.db.connection() as conn:
                for row in conn.execute(
                    "SELECT project_id, COUNT(*) AS cnt FROM project_members GROUP BY project_id"
                ).fetchall():
                    member_counts[str(row["project_id"])] = int(row["cnt"])
                if uname:
                    for row in conn.execute(
                        "SELECT project_id, role FROM project_members WHERE username = %s",
                        (uname,),
                    ).fetchall():
                        user_roles[str(row["project_id"])] = str(row["role"])
        else:
            for p in all_projects:
                pid = str(p["project_id"])
                ms = self._read_disk_members(self.settings.projects_root / pid)
                member_counts[pid] = len(ms)
                for m in ms:
                    if m.get("username") == uname:
                        user_roles[pid] = str(m.get("role"))

        visible: list[dict[str, Any]] = []
        for p in all_projects:
            pid = str(p["project_id"])
            my_role = user_roles.get(pid)
            if sys_role == "sys_admin":
                eff_role = my_role or "sys_admin"
            else:
                if not my_role:
                    continue
                eff_role = my_role
            visible.append({
                **p,
                "my_role": eff_role,
                "member_count": member_counts.get(pid, 0),
                "can_edit": self._role_rank(eff_role) >= 2,
                "can_manage": self._role_rank(eff_role) >= 3,
            })
        return visible

    def get_user_last_project(
        self,
        username: str,
        system_role: str = "member",
    ) -> str | None:
        visible = self.list_projects_for_user(username, system_role)
        visible_ids = [str(p["project_id"]) for p in visible]
        if not visible_ids:
            return None
        uname = (username or "").strip()
        if uname and self.db is not None:
            with self.db.connection() as conn:
                row = conn.execute(
                    "SELECT last_project_id FROM user_project_prefs WHERE username = %s",
                    (uname,),
                ).fetchone()
            if row and row["last_project_id"] in visible_ids:
                return str(row["last_project_id"])
        return visible_ids[0]

    def set_user_last_project(
        self,
        username: str,
        project_id: str,
        system_role: str = "member",
    ) -> str:
        self.check_project_permission(project_id, username, system_role, min_role="viewer")
        uname = (username or "").strip()
        if uname and self.db is not None:
            now_iso = datetime.now(timezone.utc).isoformat()
            with self.db.connection() as conn:
                conn.execute(
                    """
                    INSERT INTO user_project_prefs (username, last_project_id, updated_at)
                    VALUES (%s, %s, %s)
                    ON CONFLICT (username) DO UPDATE SET
                        last_project_id = EXCLUDED.last_project_id,
                        updated_at = EXCLUDED.updated_at
                    """,
                    (uname, project_id, now_iso),
                )
        return project_id

    def _active_project_file(self) -> Path:
        return self.settings.projects_root / ".active_project"

    def get_active_project(self) -> str:
        all_p = self.list_projects()
        if self.settings.default_project and any(p["project_id"] == self.settings.default_project for p in all_p):
            return self.settings.default_project
        if all_p:
            return str(all_p[0]["project_id"])
        return self.settings.default_project

    def set_active_project(self, project_id: str) -> str:
        pdir = self.project_dir(project_id)
        if not pdir.is_dir():
            raise FileNotFoundError(f"项目不存在：{project_id}")
        return pdir.name

    def _ensure_unique_slug(self, desired: str, exclude_project_id: str | None = None) -> str:
        clean = re.sub(r"[^a-z0-9-]+", "-", (desired or "").strip().lower()).strip("-")[:48]
        if not clean or not _SAFE_SLUG_RE.match(clean):
            raise ValueError("项目 slug 仅允许小写字母、数字和连字符（2~48 字符，须以字母或数字开头）")
        existing = self.list_projects()
        taken = {
            str(p.get("slug") or "").strip().lower()
            for p in existing
            if p.get("project_id") != exclude_project_id and p.get("slug")
        }
        cand = clean
        idx = 2
        while cand in taken:
            cand = f"{clean[:42]}-{idx}"
            idx += 1
        return cand

    def resolve_project_id(self, ref: str | None) -> str:
        """Resolve either a project_id or a human-readable project slug to canonical project_id."""
        raw = (ref or "").strip()
        if not raw:
            pid = self.get_active_project()
            if not pid:
                raise FileNotFoundError("当前没有可用项目")
            return pid
        if "/" in raw or "\\" in raw or ".." in raw:
            raise ValueError(f"非法项目标识：{raw}")
        direct = (self.settings.projects_root / raw).resolve()
        if direct.is_dir():
            return direct.name
        slug_q = raw.lower()
        if self.db is not None:
            with self.db.connection() as conn:
                row = conn.execute(
                    "SELECT project_id FROM projects WHERE LOWER(slug) = %s LIMIT 1",
                    (slug_q,),
                ).fetchone()
            if row and (self.settings.projects_root / str(row["project_id"])).is_dir():
                return str(row["project_id"])
        for p in self.list_projects():
            if str(p.get("slug") or "").strip().lower() == slug_q:
                return str(p["project_id"])
        raise FileNotFoundError(f"项目不存在：{raw}")

    def update_project(
        self,
        project_id: str,
        *,
        name: str | None = None,
        slug: str | None = None,
        region: str | None = None,
        description: str | None = None,
    ) -> dict[str, Any]:
        pid = self.resolve_project_id(project_id)
        pdir = self.project_dir(pid)
        meta = self.get_project_meta(pid)
        if name is not None:
            clean_name = name.strip()
            if not clean_name:
                raise ValueError("项目名称不能为空")
            meta["name"] = clean_name
        if slug is not None:
            clean_slug = slug.strip().lower()
            if not _SAFE_SLUG_RE.match(clean_slug):
                raise ValueError("项目 slug 仅允许小写字母、数字和连字符（2~48 字符，须以字母或数字开头）")
            existing = self.list_projects()
            if any(str(p.get("slug") or "").lower() == clean_slug and p.get("project_id") != pid for p in existing):
                raise ValueError(f"slug 已被其他项目占用：{clean_slug}")
            meta["slug"] = clean_slug
        if region is not None:
            meta["region"] = region.strip()
        if description is not None:
            meta["description"] = description.strip()
        self._write_project_meta(pdir, meta)
        return meta

    def record_audit(
        self,
        *,
        actor: str,
        system_role: str = "member",
        action: str,
        project_id: str | None = None,
        target: str = "",
        detail: dict[str, Any] | None = None,
    ) -> None:
        now_iso = datetime.now(timezone.utc).isoformat()
        payload = detail or {}
        if self.db is not None:
            try:
                with self.db.connection() as conn:
                    conn.execute(
                        """
                        INSERT INTO audit_logs (ts, actor, system_role, project_id, action, target, detail)
                        VALUES (%s, %s, %s, %s, %s, %s, %s::jsonb)
                        """,
                        (
                            now_iso,
                            (actor or "system").strip(),
                            self.normalize_system_role(system_role),
                            project_id,
                            action,
                            target,
                            json.dumps(payload, ensure_ascii=False),
                        ),
                    )
                return
            except Exception:
                pass
        try:
            log_file = self.settings.data_root / "audit_logs.jsonl"
            rec = {
                "ts": now_iso,
                "actor": (actor or "system").strip(),
                "system_role": self.normalize_system_role(system_role),
                "project_id": project_id,
                "action": action,
                "target": target,
                "detail": payload,
            }
            with log_file.open("a", encoding="utf-8") as fh:
                fh.write(json.dumps(rec, ensure_ascii=False) + "\n")
        except Exception:
            pass

    def list_audit_logs(
        self,
        *,
        project_id: str | None = None,
        limit: int = 80,
    ) -> list[dict[str, Any]]:
        lim = max(1, min(500, int(limit)))
        if self.db is not None:
            with self.db.connection() as conn:
                if project_id:
                    rows = conn.execute(
                        """
                        SELECT id, ts, actor, system_role, project_id, action, target, detail
                        FROM audit_logs
                        WHERE project_id = %s
                        ORDER BY id DESC
                        LIMIT %s
                        """,
                        (project_id, lim),
                    ).fetchall()
                else:
                    rows = conn.execute(
                        """
                        SELECT id, ts, actor, system_role, project_id, action, target, detail
                        FROM audit_logs
                        ORDER BY id DESC
                        LIMIT %s
                        """,
                        (lim,),
                    ).fetchall()
            return [dict(r) for r in rows]
        log_file = self.settings.data_root / "audit_logs.jsonl"
        if not log_file.is_file():
            return []
        items: list[dict[str, Any]] = []
        for idx, line in enumerate(log_file.read_text(encoding="utf-8").splitlines(), start=1):
            if not line.strip():
                continue
            try:
                obj = json.loads(line)
                if project_id and obj.get("project_id") != project_id:
                    continue
                obj.setdefault("id", idx)
                items.append(obj)
            except Exception:
                continue
        items.reverse()
        return items[:lim]

    def project_dir(self, project_id: str | None = None) -> Path:
        pid = (project_id or self.get_active_project()).strip()
        if not pid or "/" in pid or "\\" in pid or ".." in pid:
            raise ValueError(f"非法项目 ID：{pid}")
        direct = (self.settings.projects_root / pid).resolve()
        if direct.is_dir():
            return direct
        try:
            resolved = self.resolve_project_id(pid)
            return (self.settings.projects_root / resolved).resolve()
        except FileNotFoundError:
            return direct

    def list_projects(self) -> list[dict[str, Any]]:
        if self.db is not None:
            self._sync_disk_projects_to_db()
            with self.db.connection() as conn:
                rows = conn.execute("SELECT * FROM projects ORDER BY project_id ASC").fetchall()
            out: list[dict[str, Any]] = []
            for r in rows:
                pid = str(r["project_id"])
                d = self.settings.projects_root / pid
                if not d.is_dir():
                    continue
                meta = dict(r.get("meta") or {})
                meta.update({
                    "project_id": pid,
                    "slug": str(r.get("slug") or meta.get("slug") or _generate_base_slug(str(r["name"]), pid)),
                    "name": r["name"],
                    "region": r["region"],
                    "description": r["description"],
                    "crs": r["crs"],
                    "bounds": r["bounds"],
                    "center": r["center"],
                    "created_by": r["created_by"],
                    "created_at": r["created_at"],
                    "synthetic": bool(r["synthetic"]),
                })
                meta["raster_count"] = len(list((d / "rasters").glob("*.tif"))) if (d / "rasters").is_dir() else 0
                meta["vector_count"] = len(list((d / "vectors").glob("*.geojson"))) if (d / "vectors").is_dir() else 0
                out.append(meta)
            return out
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
            meta.setdefault("slug", _generate_base_slug(str(meta.get("name") or ""), d.name))
            r_cnt = len(list((d / "rasters").glob("*.tif"))) if (d / "rasters").is_dir() else 0
            v_cnt = len(list((d / "vectors").glob("*.geojson"))) if (d / "vectors").is_dir() else 0
            meta["raster_count"] = r_cnt
            meta["vector_count"] = v_cnt
            out.append(meta)
        return out

    def get_project_meta(self, project_id: str | None = None) -> dict[str, Any]:
        pdir = self.project_dir(project_id)
        if not pdir.exists():
            raise FileNotFoundError(f"项目不存在：{pdir.name}")
        if self.db is not None:
            with self.db.connection() as conn:
                r = conn.execute("SELECT * FROM projects WHERE project_id = %s", (pdir.name,)).fetchone()
            if r is not None:
                meta = dict(r.get("meta") or {})
                meta.update({
                    "project_id": str(r["project_id"]),
                    "slug": str(r.get("slug") or meta.get("slug") or _generate_base_slug(str(r["name"]), str(r["project_id"]))),
                    "name": r["name"],
                    "region": r["region"],
                    "description": r["description"],
                    "crs": r["crs"],
                    "bounds": r["bounds"],
                    "center": r["center"],
                    "created_by": r["created_by"],
                    "created_at": r["created_at"],
                    "synthetic": bool(r["synthetic"]),
                })
                return meta
        meta_file = pdir / "project.json"
        if meta_file.is_file():
            return json.loads(meta_file.read_text(encoding="utf-8"))
        return {"project_id": pdir.name, "name": pdir.name}

    def _write_project_meta(self, pdir: Path, meta: dict[str, Any]) -> dict[str, Any]:
        meta_file = pdir / "project.json"
        tmp = pdir / "project.json.tmp"
        tmp.write_text(json.dumps(meta, ensure_ascii=False, indent=2), encoding="utf-8")
        tmp.replace(meta_file)
        if self.db is not None:
            pid = str(meta.get("project_id") or pdir.name)
            slug_val = str(meta.get("slug") or _generate_base_slug(str(meta.get("name") or ""), pid)).strip().lower()
            with self.db.connection() as conn:
                conn.execute(
                    """
                    INSERT INTO projects
                        (project_id, slug, name, region, description, crs, bounds, center,
                         created_by, created_at, synthetic, meta)
                    VALUES (%s, %s, %s, %s, %s, %s, %s::jsonb, %s::jsonb, %s, %s, %s, %s::jsonb)
                    ON CONFLICT (project_id) DO UPDATE SET
                        slug = EXCLUDED.slug,
                        name = EXCLUDED.name,
                        region = EXCLUDED.region,
                        description = EXCLUDED.description,
                        crs = EXCLUDED.crs,
                        bounds = EXCLUDED.bounds,
                        center = EXCLUDED.center,
                        meta = EXCLUDED.meta
                    """,
                    (
                        pid,
                        slug_val,
                        str(meta.get("name") or pid),
                        str(meta.get("region") or ""),
                        str(meta.get("description") or ""),
                        str(meta.get("crs") or "EPSG:4326"),
                        json.dumps(meta.get("bounds")) if meta.get("bounds") is not None else None,
                        json.dumps(meta.get("center")) if meta.get("center") is not None else None,
                        str(meta.get("created_by") or "admin"),
                        str(meta.get("created_at") or datetime.now(timezone.utc).isoformat()),
                        bool(meta.get("synthetic", False)),
                        json.dumps(meta, ensure_ascii=False),
                    ),
                )
                self.db.sync_project_geom(conn, pid, meta.get("bounds"))
        return meta

    def create_project(
        self,
        *,
        name: str,
        project_id: str | None = None,
        slug: str | None = None,
        region: str = "",
        description: str = "",
        created_by: str = "admin",
    ) -> dict[str, Any]:
        clean_name = name.strip()
        if not clean_name:
            raise ValueError("研究区名称不能为空")
        if project_id and project_id.strip():
            pid = project_id.strip()
        else:
            ascii_slug = re.sub(r"[^A-Za-z0-9]+", "_", clean_name).strip("_").lower()[:24]
            pid = f"proj_{ascii_slug}_{int(time.time())}" if ascii_slug else f"proj_{int(time.time())}"
        if not _SAFE_ID_RE.match(pid):
            raise ValueError("项目 ID 仅允许字母、数字、下划线或连字符（2~63 字符）")
        pdir = (self.settings.projects_root / pid).resolve()
        if pdir.exists():
            raise ValueError(f"项目 ID 已存在：{pid}")
        resolved_slug = self._ensure_unique_slug(slug or _generate_base_slug(clean_name, pid))
        (pdir / "rasters").mkdir(parents=True, exist_ok=True)
        (pdir / "vectors").mkdir(parents=True, exist_ok=True)
        (pdir / "outputs").mkdir(parents=True, exist_ok=True)
        (pdir / "kb").mkdir(parents=True, exist_ok=True)
        meta = {
            "project_id": pid,
            "slug": resolved_slug,
            "name": clean_name,
            "region": region.strip(),
            "description": description.strip(),
            "crs": "EPSG:4326",
            "bounds": None,
            "center": None,
            "created_by": created_by,
            "created_at": datetime.now(timezone.utc).isoformat(),
            "synthetic": False,
        }
        self._write_project_meta(pdir, meta)
        if created_by and created_by.strip().lower() not in {"system", "agent", "系统示范"}:
            self.upsert_project_member(pid, username=created_by.strip(), role="owner", added_by=created_by.strip())
            self.set_user_last_project(created_by.strip(), pid, system_role="sys_admin")
        return meta

    def delete_project(self, project_id: str) -> dict[str, Any]:
        pid = project_id.strip()
        pdir = self.project_dir(pid)
        if not pdir.is_dir():
            raise FileNotFoundError(f"项目不存在：{pid}")
        shutil.rmtree(pdir)
        if self.db is not None:
            with self.db.connection() as conn:
                conn.execute("DELETE FROM kb_documents WHERE kb_id = %s", (f"project:{pid}",))
                conn.execute("DELETE FROM project_members WHERE project_id = %s", (pid,))
                conn.execute("UPDATE user_project_prefs SET last_project_id = NULL WHERE last_project_id = %s", (pid,))
                conn.execute("DELETE FROM landslide_reviews WHERE project_id = %s", (pid,))
                conn.execute("DELETE FROM artifacts WHERE project_id = %s", (pid,))
                conn.execute("DELETE FROM map_events WHERE project_id = %s", (pid,))
                conn.execute("DELETE FROM project_rois WHERE project_id = %s", (pid,))
                conn.execute("DELETE FROM projects WHERE project_id = %s", (pid,))
        if self._active_project_file().is_file() and self._active_project_file().read_text(encoding="utf-8").strip() == pid:
            self._active_project_file().unlink(missing_ok=True)
        return {"ok": True, "deleted": pid}

    def data_inventory(self, project_id: str) -> dict[str, Any]:
        import rasterio
        from rasterio.warp import transform_bounds

        pdir = self.project_dir(project_id)
        if not pdir.is_dir():
            raise FileNotFoundError(f"项目不存在：{project_id}")
        meta = self.get_project_meta(project_id)

        rasters: list[dict[str, Any]] = []
        rdir = pdir / "rasters"
        if rdir.is_dir():
            for fp in sorted(rdir.glob("*.tif")):
                st = fp.stat()
                stamp = (st.st_mtime_ns, st.st_size)
                cache_key = f"r:{fp}"
                with _FILE_META_LOCK:
                    hit = _FILE_META_CACHE.get(cache_key)
                if hit and hit[0] == stamp:
                    rasters.append(dict(hit[1]))
                    continue
                info: dict[str, Any] = {
                    "id": fp.stem,
                    "filename": fp.name,
                    "size_bytes": st.st_size,
                    "updated_at": int(st.st_mtime),
                }
                try:
                    with rasterio.open(fp) as src:
                        b = src.bounds
                        wgs = (
                            list(transform_bounds(src.crs, "EPSG:4326", b.left, b.bottom, b.right, b.top))
                            if src.crs
                            else [b.left, b.bottom, b.right, b.top]
                        )
                        info.update({
                            "crs": str(src.crs) if src.crs else "未知",
                            "width": src.width,
                            "height": src.height,
                            "bands": src.count,
                            "bounds": [round(float(x), 6) for x in wgs],
                            "valid": True,
                        })
                except Exception as exc:
                    info.update({"valid": False, "error": str(exc)})
                with _FILE_META_LOCK:
                    if len(_FILE_META_CACHE) >= _FILE_META_MAX:
                        _FILE_META_CACHE.pop(next(iter(_FILE_META_CACHE)), None)
                    _FILE_META_CACHE[cache_key] = (stamp, dict(info))
                rasters.append(info)

        vectors: list[dict[str, Any]] = []
        vdir = pdir / "vectors"
        if vdir.is_dir():
            for fp in sorted(vdir.glob("*.geojson")):
                st = fp.stat()
                stamp = (st.st_mtime_ns, st.st_size)
                cache_key = f"v:{fp}"
                with _FILE_META_LOCK:
                    hit = _FILE_META_CACHE.get(cache_key)
                if hit and hit[0] == stamp:
                    vectors.append(dict(hit[1]))
                    continue
                info = {
                    "id": fp.stem,
                    "filename": fp.name,
                    "size_bytes": st.st_size,
                    "updated_at": int(st.st_mtime),
                }
                try:
                    fc = json.loads(fp.read_text(encoding="utf-8"))
                    feats = fc.get("features", []) if fc.get("type") == "FeatureCollection" else ([fc] if fc.get("type") == "Feature" else [])
                    gtypes = sorted({((f or {}).get("geometry") or {}).get("type", "Unknown") for f in feats})
                    info.update({
                        "feature_count": len(feats),
                        "geometry_types": gtypes,
                        "bounds": _geojson_bbox(fc),
                        "valid": True,
                    })
                except Exception as exc:
                    info.update({"valid": False, "error": str(exc)})
                with _FILE_META_LOCK:
                    if len(_FILE_META_CACHE) >= _FILE_META_MAX:
                        _FILE_META_CACHE.pop(next(iter(_FILE_META_CACHE)), None)
                    _FILE_META_CACHE[cache_key] = (stamp, dict(info))
                vectors.append(info)

        r_ids = {r["id"] for r in rasters if r.get("valid")}
        v_ids = {v["id"] for v in vectors if v.get("valid")}

        def _missing(req_r: list[str], req_v: list[str] | None = None) -> list[str]:
            miss = [x for x in req_r if x not in r_ids]
            for x in (req_v or []):
                if x not in v_ids:
                    miss.append(x)
            return miss

        stat_miss = _missing(["elevation", "slope"])
        susc_miss = _missing(["elevation", "slope", "landslide_locations"])
        insar_miss = _missing(["insar_los_vel"])

        readiness = [
            {"id": "kb_qa", "label": "知识库规范问答", "ready": True, "missing": [], "hint": "跨研究区共享，随时可用"},
            {
                "id": "spatial_stats",
                "label": "多图层联合空间统计",
                "ready": len(stat_miss) == 0,
                "missing": stat_miss,
                "hint": "就绪" if not stat_miss else f"至少需要上传栅格：{', '.join(stat_miss)}",
            },
            {
                "id": "susceptibility",
                "label": "区域易发性评价与 Word 报告",
                "ready": len(susc_miss) == 0,
                "missing": susc_miss,
                "hint": "就绪" if not susc_miss else f"缺少建模核心层：{', '.join(susc_miss)}",
            },
            {
                "id": "insar_detect",
                "label": "InSAR 滑坡识别与复核",
                "ready": len(insar_miss) == 0,
                "missing": insar_miss,
                "hint": "就绪" if not insar_miss else "缺少 insar_los_vel.tif 形变速率栅格",
            },
        ]

        return {
            "project": meta,
            "rasters": rasters,
            "vectors": vectors,
            "raster_specs": RASTER_LAYER_SPECS,
            "vector_specs": VECTOR_LAYER_SPECS,
            "readiness": readiness,
        }

    def save_uploaded_layer(
        self,
        project_id: str,
        *,
        category: str,
        layer_id: str,
        raw_bytes: bytes,
        filename: str = "",
    ) -> dict[str, Any]:
        import rasterio
        from rasterio.warp import transform_bounds
        from .risk_wrapper.engine import render_raster_to_overlay_png
        from .vector_io import parse_uploaded_vector

        pdir = self.project_dir(project_id)
        if not pdir.is_dir():
            raise FileNotFoundError(f"项目不存在：{project_id}")
        clean_id = layer_id.strip()
        if not _SAFE_ID_RE.match(clean_id):
            raise ValueError("图层标识仅允许字母、数字、下划线或连字符（2~63 字符）")
        if len(raw_bytes) == 0:
            raise ValueError("上传文件为空")
        if len(raw_bytes) > 100 * 1024 * 1024:
            raise ValueError("单图层文件不能超过 100 MB")

        meta = self.get_project_meta(project_id)

        if category == "raster":
            rdir = pdir / "rasters"
            rdir.mkdir(parents=True, exist_ok=True)
            tmp_path = rdir / f".upload_{clean_id}_{int(time.time() * 1000)}.tif"
            dest_path = rdir / f"{clean_id}.tif"
            tmp_path.write_bytes(raw_bytes)
            try:
                with rasterio.open(tmp_path) as src:
                    b = src.bounds
                    crs_str = str(src.crs) if src.crs else "EPSG:4326"
                    wgs = (
                        list(transform_bounds(src.crs, "EPSG:4326", b.left, b.bottom, b.right, b.top))
                        if src.crs
                        else [float(b.left), float(b.bottom), float(b.right), float(b.top)]
                    )
                    w, h, bands = src.width, src.height, src.count
            except Exception as exc:
                tmp_path.unlink(missing_ok=True)
                raise ValueError(f"无效的 GeoTIFF 文件：{exc}") from exc
            tmp_path.replace(dest_path)

            # Update project bounds/center from uploaded raster
            bounds = [round(float(x), 6) for x in wgs]
            if not meta.get("bounds"):
                meta["bounds"] = bounds
                meta["center"] = [round((bounds[0] + bounds[2]) / 2, 6), round((bounds[1] + bounds[3]) / 2, 6)]
                meta["crs"] = crs_str
            else:
                ob = meta["bounds"]
                merged = [
                    round(min(ob[0], bounds[0]), 6),
                    round(min(ob[1], bounds[1]), 6),
                    round(max(ob[2], bounds[2]), 6),
                    round(max(ob[3], bounds[3]), 6),
                ]
                meta["bounds"] = merged
                meta["center"] = [round((merged[0] + merged[2]) / 2, 6), round((merged[1] + merged[3]) / 2, 6)]
            self._write_project_meta(pdir, meta)

            # Refresh overlay preview for single-band visual layers
            ov_path = pdir / "outputs" / "overlays" / f"{clean_id}.png"
            for ext in (".png", ".webp", ".json"):
                (pdir / "outputs" / "overlays" / f"{clean_id}{ext}").unlink(missing_ok=True)
            if bands == 1 and clean_id in {"elevation", "slope", "insar_los_vel", "susceptibility_class", "risk_class", "rainfall", "twi", "ndvi", "vulnerability", "exposure", "population"}:
                mode = "risk" if "risk" in clean_id else "susceptibility" if "susceptibility" in clean_id else "insar" if "insar" in clean_id else "terrain"
                try:
                    render_raster_to_overlay_png(dest_path, ov_path, mode=mode)
                except Exception:
                    pass

            self._sync_dataset_manifest(pdir)

            return {
                "ok": True,
                "category": "raster",
                "layer_id": clean_id,
                "filename": dest_path.name,
                "crs": crs_str,
                "width": w,
                "height": h,
                "bands": bands,
                "bounds": bounds,
            }

        if category == "vector":
            parsed, vmeta = parse_uploaded_vector(raw_bytes, filename=filename)
            vdir = pdir / "vectors"
            vdir.mkdir(parents=True, exist_ok=True)
            dest_path = vdir / f"{clean_id}.geojson"
            dest_path.write_text(json.dumps(parsed, ensure_ascii=False), encoding="utf-8")
            vbounds = _geojson_bbox(parsed)
            if vbounds and not meta.get("bounds"):
                meta["bounds"] = [round(x, 6) for x in vbounds]
                meta["center"] = [round((vbounds[0] + vbounds[2]) / 2, 6), round((vbounds[1] + vbounds[3]) / 2, 6)]
                self._write_project_meta(pdir, meta)
            return {
                "ok": True,
                "category": "vector",
                "layer_id": clean_id,
                "filename": dest_path.name,
                "feature_count": len(parsed.get("features", [])),
                "bounds": vbounds,
                "source_format": vmeta.get("source_format"),
                "source_crs": vmeta.get("source_crs"),
                "reprojected_to_wgs84": vmeta.get("reprojected_to_wgs84"),
            }

        raise ValueError("category 必须为 raster 或 vector")

    def delete_layer(self, project_id: str, category: str, layer_id: str) -> dict[str, Any]:
        pdir = self.project_dir(project_id)
        clean_id = layer_id.strip()
        if not _SAFE_ID_RE.match(clean_id):
            raise ValueError("非法图层标识")
        if category == "raster":
            fp = pdir / "rasters" / f"{clean_id}.tif"
            if not fp.is_file():
                raise FileNotFoundError(f"栅格不存在：{clean_id}")
            fp.unlink()
            for ext in (".png", ".webp", ".json"):
                (pdir / "outputs" / "overlays" / f"{clean_id}{ext}").unlink(missing_ok=True)
            self._sync_dataset_manifest(pdir)
            return {"ok": True, "deleted": f"rasters/{clean_id}.tif"}
        if category == "vector":
            fp = pdir / "vectors" / f"{clean_id}.geojson"
            if not fp.is_file():
                raise FileNotFoundError(f"矢量不存在：{clean_id}")
            fp.unlink()
            return {"ok": True, "deleted": f"vectors/{clean_id}.geojson"}
        raise ValueError("category 必须为 raster 或 vector")

    def _sync_dataset_manifest(self, pdir: Path) -> dict[str, Any]:
        """Write rasters/dataset_manifest.json so standard + custom factors auto-enroll in modeling."""
        from landslide_ai_agent.preprocessing_catalog import (
            STANDARD_CATEGORICAL_ROLES,
            STANDARD_ROLE_FILES,
            STANDARD_ROLE_LABELS,
        )

        rdir = pdir / "rasters"
        if not rdir.is_dir():
            return {}

        non_factor_rasters = {
            "insar_los_vel",
            "insar_coherence",
            "optical_rgb",
            "vulnerability",
            "exposure",
            "population",
            "susceptibility_class",
            "susceptibility_probability",
            "risk_class",
            "risk_index",
            "hazard_index",
            "vulnerability_index",
        }
        extra_labels = {
            "slope_length": "坡长",
            "dist_to_road": "距道路距离",
            "ndbi": "NDBI",
            "mndwi": "MNDWI",
            "spi": "水流强度指数",
        }
        file_to_std_role = {fname: role for role, fname in STANDARD_ROLE_FILES.items()}

        canonical_files: dict[str, str] = {}
        available_roles: list[str] = []
        role_labels: dict[str, str] = {}
        role_types: dict[str, str] = {}
        role_sources: dict[str, str] = {}

        for tif in sorted(rdir.glob("*.tif")):
            if tif.name.startswith("."):
                continue
            stem = tif.stem
            if stem in non_factor_rasters:
                continue
            if tif.name in file_to_std_role:
                role = file_to_std_role[tif.name]
                source = "standard"
                label = STANDARD_ROLE_LABELS.get(role, role)
            else:
                role = stem
                source = "custom"
                label = extra_labels.get(role, role)
            rtype = (
                "label"
                if role == "landslide_label"
                else "categorical"
                if role in STANDARD_CATEGORICAL_ROLES or "lithology" in role or "land_use" in role or "landuse" in role
                else "continuous"
            )
            canonical_files[role] = tif.name
            available_roles.append(role)
            role_labels[role] = label
            role_types[role] = rtype
            role_sources[role] = source

        aspect_representation = "angles"
        aspect_tif = rdir / "aspect.tif"
        if aspect_tif.is_file():
            try:
                import numpy as np
                import rasterio

                with rasterio.open(aspect_tif) as asrc:
                    step = max(1, max(asrc.height, asrc.width) // 512)
                    arr = asrc.read(
                        1,
                        out_shape=(max(1, asrc.height // step), max(1, asrc.width // step)),
                    ).astype(np.float64)
                    if asrc.nodata is not None and not np.isnan(asrc.nodata):
                        arr[arr == asrc.nodata] = np.nan
                    fin = arr[np.isfinite(arr)]
                    if fin.size > 0 and (float(fin.max()) <= 10.0 or float(fin.min()) < -1.5):
                        aspect_representation = "continuous"
            except Exception:
                aspect_representation = "angles"

        manifest = {
            "schema_version": "1.0",
            "generated_at": datetime.now(timezone.utc).isoformat(),
            "aspect_representation": aspect_representation,
            "canonical_files": canonical_files,
            "available_roles": available_roles,
            "role_labels": role_labels,
            "role_types": role_types,
            "role_sources": role_sources,
        }
        (rdir / "dataset_manifest.json").write_text(
            json.dumps(manifest, ensure_ascii=False, indent=2),
            encoding="utf-8",
        )
        return manifest

    def import_zip_bundle(
        self,
        project_id: str,
        *,
        raw_bytes: bytes,
        filename: str = "bundle.zip",
        auto_align: bool = True,
    ) -> dict[str, Any]:
        """Batch-import a ZIP of rasters & vectors with auto-alignment, label rasterization & manifest sync."""
        import io
        import tempfile
        import zipfile
        import numpy as np
        import rasterio
        from rasterio.features import rasterize
        from rasterio.warp import Resampling, reproject, transform_bounds, transform_geom

        from landslide_ai_agent.preprocessing_catalog import (
            STANDARD_CATEGORICAL_ROLES,
            STANDARD_ROLE_FILES,
            _suggest_role,
        )
        from .risk_wrapper.engine import render_raster_to_overlay_png
        from .vector_io import parse_uploaded_vector

        pdir = self.project_dir(project_id)
        if not pdir.is_dir():
            raise FileNotFoundError(f"项目不存在：{project_id}")
        if not raw_bytes:
            raise ValueError("上传的 ZIP 文件为空")
        if len(raw_bytes) > 300 * 1024 * 1024:
            raise ValueError("ZIP 批量数据包不能超过 300 MB")

        extra_aliases = {
            "dem": "elevation",
            "高程": "elevation",
            "坡度": "slope",
            "坡向": "aspect",
            "坡长": "slope_length",
            "slopelength": "slope_length",
            "道路距离": "dist_to_road",
            "距道路距离": "dist_to_road",
            "road": "dist_to_road",
            "roaddist": "dist_to_road",
            "disttoroad": "dist_to_road",
            "水系距离": "dist_to_river",
            "河流距离": "dist_to_river",
            "构造距离": "dist_to_fault",
            "断层距离": "dist_to_fault",
            "平面曲率": "plan_curvature",
            "剖面曲率": "profile_curvature",
            "地表粗糙度": "surface_roughness",
            "地形起伏度": "topographic_relief",
            "地层岩性": "lithology",
            "岩性": "lithology",
            "土地利用": "land_use",
            "landuse": "land_use",
            "降雨": "rainfall",
            "ndvi": "ndvi",
            "ndbi": "ndbi",
            "mndwi": "mndwi",
            "twi": "twi",
            "spi": "spi",
            "滑坡": "landslide_label",
            "滑坡点": "landslide_label",
            "landslide": "landslide_label",
            "landslides": "landslide_label",
        }
        non_factor_ids = {
            "insar_los_vel",
            "insar_coherence",
            "optical_rgb",
            "vulnerability",
            "exposure",
            "population",
        }

        def _resolve_raster_layer_id(fp: Path) -> str:
            suggested = _suggest_role(fp)
            if suggested and suggested in STANDARD_ROLE_FILES:
                return Path(STANDARD_ROLE_FILES[suggested]).stem
            compact = re.sub(r"[\s_\-]+", "", fp.stem).lower()
            if compact in extra_aliases:
                role = extra_aliases[compact]
                return Path(STANDARD_ROLE_FILES[role]).stem if role in STANDARD_ROLE_FILES else role
            if fp.stem.lower() in non_factor_ids:
                return fp.stem.lower()
            clean = re.sub(r"[^A-Za-z0-9_-]+", "_", fp.stem).strip("_")
            if not clean or not clean[0].isalnum():
                clean = f"factor_{abs(hash(fp.stem)) % 100000}"
            return clean[:60]

        rdir = pdir / "rasters"
        vdir = pdir / "vectors"
        rdir.mkdir(parents=True, exist_ok=True)
        vdir.mkdir(parents=True, exist_ok=True)

        imported_rasters: list[dict[str, Any]] = []
        imported_vectors: list[dict[str, Any]] = []
        reprojected_rasters: list[str] = []
        skipped_files: list[str] = []
        custom_factors: list[str] = []
        rasterized_label = False

        with tempfile.TemporaryDirectory(prefix="georisk_zip_") as tmp:
            tmp_root = Path(tmp)
            try:
                with zipfile.ZipFile(io.BytesIO(raw_bytes)) as zf:
                    for info in zf.infolist():
                        if info.is_dir():
                            continue
                        rel = Path(info.filename)
                        if any(part.startswith(".") or part == "__MACOSX" or part == ".." for part in rel.parts):
                            continue
                        dest = (tmp_root / rel).resolve()
                        if not str(dest).startswith(str(tmp_root.resolve())):
                            continue
                        dest.parent.mkdir(parents=True, exist_ok=True)
                        dest.write_bytes(zf.read(info))
            except zipfile.BadZipFile as exc:
                raise ValueError(f"无效的 ZIP 压缩包：{exc}") from exc

            # Discover rasters and vectors
            tif_files = sorted(
                p for p in tmp_root.rglob("*") if p.is_file() and p.suffix.lower() in {".tif", ".tiff"}
            )
            shp_files = sorted(p for p in tmp_root.rglob("*.shp") if p.is_file())
            geojson_files = sorted(
                p for p in tmp_root.rglob("*") if p.is_file() and p.suffix.lower() in {".geojson", ".kml"}
            )

            # 1. Determine reference grid (prefer elevation, then existing elevation, then first valid 1-band tif)
            mapped_tifs: list[tuple[str, Path]] = []
            seen_ids: set[str] = set()
            for tfp in tif_files:
                lid = _resolve_raster_layer_id(tfp)
                if lid in seen_ids:
                    skipped_files.append(f"{tfp.name} (重复角色 {lid})")
                    continue
                seen_ids.add(lid)
                mapped_tifs.append((lid, tfp))

            ref_meta: dict[str, Any] | None = None
            ref_candidates = [p for lid, p in mapped_tifs if lid == "elevation"]
            if (rdir / "elevation.tif").is_file():
                ref_candidates.append(rdir / "elevation.tif")
            ref_candidates.extend(p for lid, p in mapped_tifs if lid == "landslide_locations")
            ref_candidates.extend(p for lid, p in mapped_tifs if lid not in non_factor_ids)
            for cand in ref_candidates:
                try:
                    with rasterio.open(cand) as src:
                        ref_meta = {
                            "crs": src.crs,
                            "transform": src.transform,
                            "width": src.width,
                            "height": src.height,
                            "bounds": src.bounds,
                            "source": cand.name,
                        }
                        break
                except Exception:
                    continue

            # 2. Import & auto-align rasters
            std_stems = {Path(v).stem for v in STANDARD_ROLE_FILES.values()}
            merged_bounds: list[float] | None = None
            for lid, tfp in mapped_tifs:
                dest_path = rdir / f"{lid}.tif"
                try:
                    with rasterio.open(tfp) as src:
                        same_grid = (
                            ref_meta is not None
                            and src.crs == ref_meta["crs"]
                            and src.width == ref_meta["width"]
                            and src.height == ref_meta["height"]
                            and src.transform.almost_equals(ref_meta["transform"], precision=1e-6)
                        )
                        should_align = (
                            auto_align
                            and ref_meta is not None
                            and not same_grid
                            and lid not in non_factor_ids
                            and src.count == 1
                        )
                        if should_align:
                            is_cat = (
                                lid == "landslide_locations"
                                or lid in STANDARD_CATEGORICAL_ROLES
                                or "lithology" in lid
                                or "land_use" in lid
                            )
                            dst_dtype = "uint8" if lid == "landslide_locations" else (
                                src.dtypes[0] if is_cat else "float32"
                            )
                            dst_nodata = 255 if lid == "landslide_locations" else (
                                src.nodata if src.nodata is not None else (-9999.0 if dst_dtype == "float32" else 0)
                            )
                            dst_arr = np.full(
                                (ref_meta["height"], ref_meta["width"]),
                                0 if lid == "landslide_locations" else dst_nodata,
                                dtype=dst_dtype,
                            )
                            reproject(
                                source=rasterio.band(src, 1),
                                destination=dst_arr,
                                src_transform=src.transform,
                                src_crs=src.crs,
                                dst_transform=ref_meta["transform"],
                                dst_crs=ref_meta["crs"],
                                resampling=Resampling.nearest if is_cat else Resampling.bilinear,
                                src_nodata=src.nodata,
                                dst_nodata=dst_nodata,
                            )
                            out_prof = src.profile.copy()
                            out_prof.update(
                                driver="GTiff",
                                crs=ref_meta["crs"],
                                transform=ref_meta["transform"],
                                width=ref_meta["width"],
                                height=ref_meta["height"],
                                count=1,
                                dtype=dst_dtype,
                                nodata=dst_nodata,
                                compress="deflate",
                            )
                            with rasterio.open(dest_path, "w", **out_prof) as dst:
                                dst.write(dst_arr, 1)
                            reprojected_rasters.append(lid)
                        else:
                            shutil.copy2(tfp, dest_path)

                    with rasterio.open(dest_path) as chk:
                        b = chk.bounds
                        crs_str = str(chk.crs) if chk.crs else "EPSG:4326"
                        wgs = (
                            list(transform_bounds(chk.crs, "EPSG:4326", b.left, b.bottom, b.right, b.top))
                            if chk.crs
                            else [float(b.left), float(b.bottom), float(b.right), float(b.top)]
                        )
                        if merged_bounds is None:
                            merged_bounds = wgs
                        else:
                            merged_bounds = [
                                min(merged_bounds[0], wgs[0]),
                                min(merged_bounds[1], wgs[1]),
                                max(merged_bounds[2], wgs[2]),
                                max(merged_bounds[3], wgs[3]),
                            ]
                        imported_rasters.append(
                            {
                                "layer_id": lid,
                                "filename": dest_path.name,
                                "crs": crs_str,
                                "width": chk.width,
                                "height": chk.height,
                                "aligned": lid in reprojected_rasters,
                            }
                        )
                        if lid not in std_stems and lid not in non_factor_ids:
                            custom_factors.append(lid)
                        if chk.count == 1 and lid in {"elevation", "slope", "insar_los_vel", "rainfall", "twi", "ndvi", "vulnerability"}:
                            ov_path = pdir / "outputs" / "overlays" / f"{lid}.png"
                            mode = "insar" if "insar" in lid else "terrain"
                            try:
                                render_raster_to_overlay_png(dest_path, ov_path, mode=mode)
                            except Exception:
                                pass
                except Exception as exc:
                    skipped_files.append(f"{tfp.name}: {exc}")

            # 3. Import vectors (.shp packed with sidecars & .geojson/.kml)
            landslide_vector_gj: dict[str, Any] | None = None
            for shp in shp_files:
                stem = shp.stem
                buf = io.BytesIO()
                with zipfile.ZipFile(buf, "w") as subz:
                    for side in shp.parent.glob(f"{stem}.*"):
                        subz.write(side, arcname=side.name)
                try:
                    parsed, vmeta = parse_uploaded_vector(buf.getvalue(), filename=f"{stem}.zip")
                    vlid = "landslides" if any(k in stem.lower() for k in ("landslide", "滑坡", "hazard")) else (
                        "townships" if any(k in stem.lower() for k in ("town", "admin", "乡镇", "边界", "boundary")) else (
                            "faults" if any(k in stem.lower() for k in ("fault", "断层", "构造")) else re.sub(r"[^A-Za-z0-9_-]+", "_", stem).strip("_") or "vector_layer"
                        )
                    )
                    (vdir / f"{vlid}.geojson").write_text(json.dumps(parsed, ensure_ascii=False), encoding="utf-8")
                    imported_vectors.append({"layer_id": vlid, "filename": f"{vlid}.geojson", "feature_count": len(parsed.get("features", []))})
                    if vlid == "landslides":
                        landslide_vector_gj = parsed
                except Exception as exc:
                    skipped_files.append(f"{shp.name}: {exc}")

            for gjp in geojson_files:
                stem = gjp.stem
                try:
                    parsed, _ = parse_uploaded_vector(gjp.read_bytes(), filename=gjp.name)
                    vlid = "landslides" if any(k in stem.lower() for k in ("landslide", "滑坡", "hazard")) else (
                        "townships" if any(k in stem.lower() for k in ("town", "admin", "乡镇", "边界", "boundary")) else (
                            "faults" if any(k in stem.lower() for k in ("fault", "断层", "构造")) else re.sub(r"[^A-Za-z0-9_-]+", "_", stem).strip("_") or "vector_layer"
                        )
                    )
                    (vdir / f"{vlid}.geojson").write_text(json.dumps(parsed, ensure_ascii=False), encoding="utf-8")
                    imported_vectors.append({"layer_id": vlid, "filename": f"{vlid}.geojson", "feature_count": len(parsed.get("features", []))})
                    if vlid == "landslides":
                        landslide_vector_gj = parsed
                except Exception as exc:
                    skipped_files.append(f"{gjp.name}: {exc}")

            # 4. Auto-rasterize landslide vector into landslide_locations.tif if missing
            label_tif = rdir / "landslide_locations.tif"
            if not label_tif.is_file() and landslide_vector_gj is not None and ref_meta is not None:
                geoms = []
                dst_crs = ref_meta["crs"]
                for feat in landslide_vector_gj.get("features", []):
                    geom = (feat or {}).get("geometry")
                    if not geom:
                        continue
                    if dst_crs and str(dst_crs).upper() != "EPSG:4326":
                        try:
                            geom = transform_geom("EPSG:4326", dst_crs, geom)
                        except Exception:
                            pass
                    geoms.append((geom, 1))
                if geoms:
                    mask = rasterize(
                        geoms,
                        out_shape=(ref_meta["height"], ref_meta["width"]),
                        transform=ref_meta["transform"],
                        fill=0,
                        all_touched=True,
                        dtype="uint8",
                    )
                    with rasterio.open(
                        label_tif,
                        "w",
                        driver="GTiff",
                        height=ref_meta["height"],
                        width=ref_meta["width"],
                        count=1,
                        dtype="uint8",
                        crs=dst_crs,
                        transform=ref_meta["transform"],
                        compress="deflate",
                    ) as dst:
                        dst.write(mask, 1)
                    rasterized_label = True
                    imported_rasters.append(
                        {
                            "layer_id": "landslide_locations",
                            "filename": "landslide_locations.tif",
                            "crs": str(dst_crs) if dst_crs else "EPSG:4326",
                            "width": ref_meta["width"],
                            "height": ref_meta["height"],
                            "aligned": True,
                            "rasterized_from_vector": True,
                        }
                    )

        # 5. Update project metadata & sync dataset_manifest.json
        meta = self.get_project_meta(project_id)
        if merged_bounds:
            bounds = [round(float(x), 6) for x in merged_bounds]
            meta["bounds"] = bounds
            meta["center"] = [round((bounds[0] + bounds[2]) / 2, 6), round((bounds[1] + bounds[3]) / 2, 6)]
            if ref_meta and ref_meta.get("crs"):
                meta["crs"] = str(ref_meta["crs"])
            self._write_project_meta(pdir, meta)

        manifest = self._sync_dataset_manifest(pdir)
        return {
            "ok": True,
            "filename": filename,
            "imported_rasters": imported_rasters,
            "imported_vectors": imported_vectors,
            "reprojected_rasters": reprojected_rasters,
            "rasterized_label": rasterized_label,
            "custom_factors": custom_factors,
            "manifest_factor_count": len(manifest.get("available_roles") or []),
            "skipped_files": skipped_files,
        }

    def save_roi(self, project_id: str | None, roi_geojson: dict[str, Any]) -> dict[str, Any]:
        pdir = self.project_dir(project_id)
        out_dir = pdir / "outputs"
        out_dir.mkdir(parents=True, exist_ok=True)
        saved_at = datetime.now(timezone.utc).isoformat()
        payload = {
            "saved_at": saved_at,
            "geojson": roi_geojson,
        }
        if self.db is not None:
            with self.db.connection() as conn:
                conn.execute(
                    """
                    INSERT INTO project_rois (project_id, saved_at, geojson)
                    VALUES (%s, %s, %s::jsonb)
                    ON CONFLICT (project_id) DO UPDATE SET
                        saved_at = EXCLUDED.saved_at,
                        geojson = EXCLUDED.geojson
                    """,
                    (pdir.name, saved_at, json.dumps(roi_geojson, ensure_ascii=False)),
                )
                self.db.sync_roi_geom(conn, pdir.name, roi_geojson)
        (out_dir / "current_roi.geojson").write_text(
            json.dumps(payload, ensure_ascii=False, indent=2),
            encoding="utf-8",
        )
        return payload

    def get_roi(self, project_id: str | None = None) -> dict[str, Any] | None:
        pdir = self.project_dir(project_id)
        if self.db is not None:
            with self.db.connection() as conn:
                row = conn.execute(
                    "SELECT saved_at, geojson FROM project_rois WHERE project_id = %s",
                    (pdir.name,),
                ).fetchone()
            if row is not None:
                return {"saved_at": row["saved_at"], "geojson": row["geojson"]}
        path = pdir / "outputs" / "current_roi.geojson"
        if not path.is_file():
            return None
        return json.loads(path.read_text(encoding="utf-8"))

    def clear_roi(self, project_id: str | None = None) -> None:
        pdir = self.project_dir(project_id)
        if self.db is not None:
            with self.db.connection() as conn:
                conn.execute("DELETE FROM project_rois WHERE project_id = %s", (pdir.name,))
        (pdir / "outputs" / "current_roi.geojson").unlink(missing_ok=True)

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
        now = datetime.now(timezone.utc).isoformat()
        if self.db is not None:
            with self.db.connection() as conn:
                row = conn.execute(
                    """
                    INSERT INTO map_events (project_id, event_type, bbox, active_layers, highlight_id, message, created_at)
                    VALUES (%s, %s, %s::jsonb, %s::jsonb, %s, %s, %s)
                    RETURNING seq
                    """,
                    (
                        pdir.name,
                        event_type,
                        json.dumps(bbox) if bbox is not None else None,
                        json.dumps(active_layers, ensure_ascii=False) if active_layers is not None else None,
                        highlight_id,
                        message,
                        now,
                    ),
                ).fetchone()
                # Keep last 100 events per project
                conn.execute(
                    """
                    DELETE FROM map_events
                    WHERE project_id = %s AND seq NOT IN (
                        SELECT seq FROM map_events WHERE project_id = %s ORDER BY seq DESC LIMIT 100
                    )
                    """,
                    (pdir.name, pdir.name),
                )
            return {
                "seq": int(row["seq"]) if row else int(time.time() * 1000),
                "timestamp": now,
                "type": event_type,
                "bbox": bbox,
                "active_layers": active_layers,
                "highlight_id": highlight_id,
                "message": message,
            }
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
            "timestamp": now,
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
        pdir = self.project_dir(project_id)
        if self.db is not None:
            with self.db.connection() as conn:
                rows = conn.execute(
                    """
                    SELECT seq, created_at AS timestamp, event_type AS type,
                           bbox, active_layers, highlight_id, message
                    FROM map_events
                    WHERE project_id = %s AND seq > %s
                    ORDER BY seq ASC
                    LIMIT 50
                    """,
                    (pdir.name, int(since_seq)),
                ).fetchall()
            return [dict(r) for r in rows]
        events_file = pdir / "outputs" / "map_events.json"
        if not events_file.is_file():
            return []
        try:
            events = json.loads(events_file.read_text(encoding="utf-8"))
        except json.JSONDecodeError:
            return []
        return [e for e in events if int(e.get("seq", 0)) > since_seq]
