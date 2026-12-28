from __future__ import annotations

import json
import re
import shutil
import time
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

from .config import GeoRiskSettings
from .db import get_db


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
                conn.execute(
                    """
                    INSERT INTO projects
                        (project_id, name, region, description, crs, bounds, center,
                         created_by, created_at, synthetic, meta, is_active)
                    VALUES (%s, %s, %s, %s, %s, %s::jsonb, %s::jsonb, %s, %s, %s, %s::jsonb, %s)
                    ON CONFLICT (project_id) DO NOTHING
                    """,
                    (
                        d.name,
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
                        d.name == (active_disk or self.settings.default_project),
                    ),
                )
                self.db.sync_project_geom(conn, d.name, meta.get("bounds"))

    def _active_project_file(self) -> Path:
        return self.settings.projects_root / ".active_project"

    def get_active_project(self) -> str:
        if self.db is not None:
            with self.db.connection() as conn:
                row = conn.execute(
                    "SELECT project_id FROM projects WHERE is_active = TRUE LIMIT 1"
                ).fetchone()
                if row:
                    pid = str(row["project_id"])
                    if (self.settings.projects_root / pid).is_dir():
                        return pid
        af = self._active_project_file()
        if af.is_file():
            pid = af.read_text(encoding="utf-8").strip()
            if pid and (self.settings.projects_root / pid).is_dir():
                return pid
        return self.settings.default_project

    def set_active_project(self, project_id: str) -> str:
        pdir = self.project_dir(project_id)
        if not pdir.is_dir():
            raise FileNotFoundError(f"项目不存在：{project_id}")
        if self.db is not None:
            with self.db.connection() as conn:
                conn.execute("UPDATE projects SET is_active = FALSE WHERE is_active = TRUE")
                conn.execute("UPDATE projects SET is_active = TRUE WHERE project_id = %s", (pdir.name,))
        self._active_project_file().write_text(pdir.name, encoding="utf-8")
        return pdir.name

    def project_dir(self, project_id: str | None = None) -> Path:
        pid = (project_id or self.get_active_project()).strip()
        if not pid or "/" in pid or "\\" in pid or ".." in pid:
            raise ValueError(f"非法项目 ID：{pid}")
        return (self.settings.projects_root / pid).resolve()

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
            with self.db.connection() as conn:
                conn.execute(
                    """
                    INSERT INTO projects
                        (project_id, name, region, description, crs, bounds, center,
                         created_by, created_at, synthetic, meta)
                    VALUES (%s, %s, %s, %s, %s, %s::jsonb, %s::jsonb, %s, %s, %s, %s::jsonb)
                    ON CONFLICT (project_id) DO UPDATE SET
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
        (pdir / "rasters").mkdir(parents=True, exist_ok=True)
        (pdir / "vectors").mkdir(parents=True, exist_ok=True)
        (pdir / "outputs").mkdir(parents=True, exist_ok=True)
        meta = {
            "project_id": pid,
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
        return meta

    def delete_project(self, project_id: str) -> dict[str, Any]:
        pid = project_id.strip()
        if pid == self.settings.default_project:
            raise ValueError("内置示范区项目不可删除")
        pdir = self.project_dir(pid)
        if not pdir.is_dir():
            raise FileNotFoundError(f"项目不存在：{pid}")
        shutil.rmtree(pdir)
        if self.db is not None:
            with self.db.connection() as conn:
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
                info: dict[str, Any] = {
                    "id": fp.stem,
                    "filename": fp.name,
                    "size_bytes": fp.stat().st_size,
                    "updated_at": int(fp.stat().st_mtime),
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
                rasters.append(info)

        vectors: list[dict[str, Any]] = []
        vdir = pdir / "vectors"
        if vdir.is_dir():
            for fp in sorted(vdir.glob("*.geojson")):
                info = {
                    "id": fp.stem,
                    "filename": fp.name,
                    "size_bytes": fp.stat().st_size,
                    "updated_at": int(fp.stat().st_mtime),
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
            return {"ok": True, "deleted": f"rasters/{clean_id}.tif"}
        if category == "vector":
            fp = pdir / "vectors" / f"{clean_id}.geojson"
            if not fp.is_file():
                raise FileNotFoundError(f"矢量不存在：{clean_id}")
            fp.unlink()
            return {"ok": True, "deleted": f"vectors/{clean_id}.geojson"}
        raise ValueError("category 必须为 raster 或 vector")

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
