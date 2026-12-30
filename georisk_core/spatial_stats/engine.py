from __future__ import annotations

import json
import math
from pathlib import Path
from typing import Any

import numpy as np
import rasterio
from rasterio.mask import mask as rasterio_mask
from rasterio.warp import transform_bounds, transform_geom
from shapely.geometry import shape, mapping
from shapely.ops import transform as shapely_transform

from ..project_store import ProjectStore

LITHOLOGY_LABELS = {
    1: "砂岩夹泥岩（软硬互层）",
    2: "灰岩（硬质碳酸盐岩）",
    3: "页岩/粉砂岩（易风化软岩）",
    4: "第四系松散堆积物",
}

LAND_USE_LABELS = {
    1: "林地",
    2: "耕地/柑橘园",
    3: "建设用地",
    4: "水体",
}

CLASS_LABEL_MAPS = {
    "lithology": LITHOLOGY_LABELS,
    "land_use": LAND_USE_LABELS,
    "susceptibility_class": {1: "极低易发", 2: "低易发", 3: "中易发", 4: "高易发", 5: "极高易发"},
    "risk_class": {1: "极低风险", 2: "低风险", 3: "中风险", 4: "高风险", 5: "极高风险"},
}

RASTER_DISPLAY_META: dict[str, dict[str, Any]] = {
    "susceptibility_class": {
        "label": "五级滑坡易发性区划 (RF)",
        "short_label": "易发性(RF)",
        "group": "model_output",
        "color": "#F97316",
        "default_opacity": 0.72,
        "priority": 10,
        "mode": "susceptibility",
        "unit": "class",
    },
    "susceptibility_class_logistic_regression": {
        "label": "五级滑坡易发性区划 (LR)",
        "short_label": "易发性(LR)",
        "group": "model_output",
        "color": "#FB923C",
        "default_opacity": 0.72,
        "priority": 12,
        "mode": "susceptibility",
        "unit": "class",
    },
    "susceptibility_class_mlp": {
        "label": "五级滑坡易发性区划 (MLP)",
        "short_label": "易发性(MLP)",
        "group": "model_output",
        "color": "#F59E0B",
        "default_opacity": 0.72,
        "priority": 14,
        "mode": "susceptibility",
        "unit": "class",
    },
    "susceptibility_probability": {
        "label": "滑坡易发性概率分布",
        "short_label": "易发概率",
        "group": "model_output",
        "color": "#EA580C",
        "default_opacity": 0.72,
        "priority": 16,
        "mode": "probability",
        "unit": "prob",
    },
    "risk_class": {
        "label": "五级综合风险区划 (H×V)",
        "short_label": "综合风险",
        "group": "model_output",
        "color": "#BE123C",
        "default_opacity": 0.74,
        "priority": 18,
        "mode": "risk",
        "unit": "risk",
    },
    "risk_index": {
        "label": "综合风险指数 (H×V)",
        "short_label": "风险指数",
        "group": "model_output",
        "color": "#E11D48",
        "default_opacity": 0.72,
        "priority": 19,
        "mode": "probability",
        "unit": "",
    },
    "hazard_index": {
        "label": "危险性指数 (Hazard)",
        "short_label": "危险性",
        "group": "model_output",
        "color": "#E11D48",
        "default_opacity": 0.70,
        "priority": 20,
        "mode": "probability",
        "unit": "",
    },
    "vulnerability_index": {
        "label": "易损性指数 (Vulnerability)",
        "short_label": "易损性",
        "group": "model_output",
        "color": "#A855F7",
        "default_opacity": 0.70,
        "priority": 22,
        "mode": "probability",
        "unit": "",
    },
    "insar_los_vel": {
        "label": "InSAR 年均形变速率",
        "short_label": "InSAR形变",
        "group": "insar",
        "color": "#F43F5E",
        "default_opacity": 0.78,
        "priority": 25,
        "mode": "insar",
        "unit": "mm/yr",
    },
    "insar_coherence": {
        "label": "InSAR 相干系数",
        "short_label": "相干系数",
        "group": "insar",
        "color": "#06B6D4",
        "default_opacity": 0.65,
        "priority": 28,
        "mode": "coherence",
        "unit": "",
    },
    "optical_rgb": {
        "label": "高分光学影像 RGB",
        "short_label": "光学影像",
        "group": "insar",
        "color": "#0284C7",
        "default_opacity": 0.90,
        "priority": 30,
        "mode": "rgb",
        "unit": "",
    },
    "landslide_locations": {
        "label": "历史滑坡样本分布",
        "short_label": "滑坡样本",
        "group": "label",
        "color": "#E11D48",
        "default_opacity": 0.90,
        "priority": 35,
        "mode": "landslide_mask",
        "unit": "mask",
    },
    "elevation": {
        "label": "数字高程 DEM",
        "short_label": "高程",
        "group": "factor",
        "color": "#38BDF8",
        "default_opacity": 0.66,
        "priority": 40,
        "mode": "elevation",
        "unit": "m",
    },
    "slope": {
        "label": "坡度地形因子",
        "short_label": "坡度",
        "group": "factor",
        "color": "#14B8A6",
        "default_opacity": 0.68,
        "priority": 42,
        "mode": "slope",
        "unit": "°",
    },
    "aspect": {
        "label": "坡向因子",
        "short_label": "坡向",
        "group": "factor",
        "color": "#6366F1",
        "default_opacity": 0.65,
        "priority": 44,
        "mode": "diverging",
        "unit": "aspect",
    },
    "lithology": {
        "label": "工程地质岩组",
        "short_label": "地层岩性",
        "group": "factor",
        "color": "#D97706",
        "default_opacity": 0.68,
        "priority": 46,
        "mode": "categorical",
        "unit": "lithology",
    },
    "land_use": {
        "label": "土地利用类型",
        "short_label": "土地利用",
        "group": "factor",
        "color": "#22C55E",
        "default_opacity": 0.68,
        "priority": 48,
        "mode": "categorical",
        "unit": "land_use",
    },
    "dist_to_fault": {
        "label": "距断裂带距离",
        "short_label": "距断层",
        "group": "factor",
        "color": "#FB7185",
        "default_opacity": 0.66,
        "priority": 50,
        "mode": "distance",
        "unit": "m",
    },
    "dist_to_river": {
        "label": "距水系距离",
        "short_label": "距水系",
        "group": "factor",
        "color": "#0EA5E9",
        "default_opacity": 0.66,
        "priority": 52,
        "mode": "hydrology",
        "unit": "m",
    },
    "dist_to_road": {
        "label": "距道路距离",
        "short_label": "距道路",
        "group": "factor",
        "color": "#F59E0B",
        "default_opacity": 0.66,
        "priority": 54,
        "mode": "distance",
        "unit": "m",
    },
    "ndvi": {
        "label": "植被指数 NDVI",
        "short_label": "NDVI",
        "group": "factor",
        "color": "#10B981",
        "default_opacity": 0.68,
        "priority": 56,
        "mode": "ndvi",
        "unit": "",
    },
    "twi": {
        "label": "地形湿度指数 TWI",
        "short_label": "TWI",
        "group": "factor",
        "color": "#0284C7",
        "default_opacity": 0.66,
        "priority": 58,
        "mode": "hydrology",
        "unit": "",
    },
    "plan_curvature": {
        "label": "平面曲率",
        "short_label": "平面曲率",
        "group": "factor",
        "color": "#8B5CF6",
        "default_opacity": 0.65,
        "priority": 60,
        "mode": "diverging",
        "unit": "",
    },
    "profile_curvature": {
        "label": "剖面曲率",
        "short_label": "剖面曲率",
        "group": "factor",
        "color": "#A855F7",
        "default_opacity": 0.65,
        "priority": 62,
        "mode": "diverging",
        "unit": "",
    },
    "rainfall": {
        "label": "年均降雨量",
        "short_label": "降雨量",
        "group": "factor",
        "color": "#2563EB",
        "default_opacity": 0.68,
        "priority": 64,
        "mode": "hydrology",
        "unit": "mm",
    },
    "vulnerability": {
        "label": "承灾体易损性",
        "short_label": "易损性",
        "group": "factor",
        "color": "#EC4899",
        "default_opacity": 0.68,
        "priority": 66,
        "mode": "probability",
        "unit": "",
    },
}

VECTOR_DISPLAY_META: dict[str, dict[str, Any]] = {
    "faults": {"label": "活动断裂带", "color": "#FB7185", "group": "vector", "priority": 10},
    "landslides": {"label": "历史滑坡隐患点", "color": "#F59E0B", "group": "vector", "priority": 12},
    "output:insar_candidates": {"label": "InSAR 识别靶区", "color": "#F43F5E", "group": "analysis_output", "priority": 14},
    "townships": {"label": "乡镇行政区界", "color": "#94A3B8", "group": "vector", "priority": 16},
    "buildings": {"label": "居民点 / 建筑承灾体", "color": "#A855F7", "group": "vector", "priority": 18},
    "roads": {"label": "交通干线 / 道路", "color": "#0EA5E9", "group": "vector", "priority": 20},
    "output:last_stats_roi": {"label": "联合统计高亮区", "color": "#38BDF8", "group": "analysis_output", "priority": 30},
}

_CUSTOM_VECTOR_COLORS = ["#0D9488", "#0284C7", "#8B5CF6", "#D97706", "#EC4899", "#10B981"]


def describe_raster_layer(layer_id: str, *, default_group: str = "factor") -> dict[str, Any]:
    meta = RASTER_DISPLAY_META.get(layer_id)
    if meta:
        return dict(meta)
    low = layer_id.lower()
    if low.startswith("susceptibility_class_"):
        suffix = layer_id[len("susceptibility_class_"):].replace("_", " ").upper()
        return {
            "label": f"五级滑坡易发性区划 ({suffix})",
            "short_label": f"易发性({suffix[:8]})",
            "group": "model_output",
            "color": "#F97316",
            "default_opacity": 0.72,
            "priority": 15,
            "mode": "susceptibility",
            "unit": "class",
        }
    if "susceptibility" in low and "prob" in low:
        return {
            "label": f"滑坡易发概率 ({layer_id})",
            "short_label": "易发概率",
            "group": "model_output",
            "color": "#EA580C",
            "default_opacity": 0.72,
            "priority": 17,
            "mode": "probability",
            "unit": "prob",
        }
    if "risk" in low:
        is_cls = "class" in low or "grade" in low or "level" in low
        return {
            "label": f"风险区划 ({layer_id})" if is_cls else f"风险指数 ({layer_id})",
            "short_label": "风险区划" if is_cls else "风险指数",
            "group": "model_output",
            "color": "#BE123C",
            "default_opacity": 0.74,
            "priority": 19,
            "mode": "risk" if is_cls else "probability",
            "unit": "risk" if is_cls else "",
        }
    return {
        "label": layer_id.replace("_", " "),
        "short_label": layer_id[:10],
        "group": default_group,
        "color": "#0D9488",
        "default_opacity": 0.68,
        "priority": 80,
        "mode": "terrain",
        "unit": "",
    }


def describe_vector_layer(layer_id: str, idx: int = 0) -> dict[str, Any]:
    meta = VECTOR_DISPLAY_META.get(layer_id)
    if meta:
        return dict(meta)
    is_out = layer_id.startswith("output:")
    clean = layer_id.split(":", 1)[1] if is_out else layer_id
    return {
        "label": clean.replace("_", " "),
        "color": _CUSTOM_VECTOR_COLORS[idx % len(_CUSTOM_VECTOR_COLORS)],
        "group": "analysis_output" if is_out else "vector",
        "priority": 40 if is_out else 25,
    }


def _geojson_bounds(obj: dict[str, Any]) -> list[float] | None:
    xs: list[float] = []
    ys: list[float] = []

    def walk(c: Any) -> None:
        if not isinstance(c, list) or not c:
            return
        if isinstance(c[0], (int, float)) and len(c) >= 2:
            xs.append(float(c[0]))
            ys.append(float(c[1]))
        else:
            for item in c:
                walk(item)

    if obj.get("type") == "FeatureCollection":
        for f in obj.get("features") or []:
            g = (f or {}).get("geometry") or {}
            walk(g.get("coordinates"))
    elif obj.get("type") == "Feature":
        g = obj.get("geometry") or {}
        walk(g.get("coordinates"))
    elif obj.get("coordinates"):
        walk(obj.get("coordinates"))
    if not xs or not ys:
        return None
    return [round(min(xs), 6), round(min(ys), 6), round(max(xs), 6), round(max(ys), 6)]


def _approx_length_km(geom_wgs84) -> float:
    minx, miny, maxx, maxy = geom_wgs84.bounds
    lat0 = math.radians((miny + maxy) / 2.0)
    kx = 111.320 * math.cos(lat0)
    ky = 110.574
    projected = shapely_transform(lambda x, y, z=None: (x * kx, y * ky), geom_wgs84)
    return float(projected.length)


def _buffer_wgs84_meters(geom_wgs84, buffer_m: float):
    minx, miny, maxx, maxy = geom_wgs84.bounds
    lat0 = math.radians((miny + maxy) / 2.0)
    kx = 111320.0 * math.cos(lat0)
    ky = 110574.0
    proj = shapely_transform(lambda x, y, z=None: (x * kx, y * ky), geom_wgs84)
    buf_proj = proj.buffer(float(buffer_m))
    return shapely_transform(lambda x, y, z=None: (x / kx, y / ky), buf_proj)


def _eval_raster_condition(arr: np.ndarray, op: str, val: Any) -> np.ndarray:
    finite = np.isfinite(arr)
    if op == ">=":
        return finite & (arr >= float(val))
    if op == ">":
        return finite & (arr > float(val))
    if op == "<=":
        return finite & (arr <= float(val))
    if op == "<":
        return finite & (arr < float(val))
    if op in {"==", "="}:
        return finite & (np.abs(arr - float(val)) < 1e-6)
    if op == "!=":
        return finite & (np.abs(arr - float(val)) >= 1e-6)
    if op == "in" and isinstance(val, (list, tuple, set)):
        vals = [float(v) for v in val]
        return finite & np.isin(np.round(arr, 4), np.round(vals, 4))
    if op == "between" and isinstance(val, (list, tuple)) and len(val) == 2:
        return finite & (arr >= float(val[0])) & (arr <= float(val[1]))
    raise ValueError(f"不支持的条件运算符：{op}")


def _extract_geometry(geojson_obj: dict[str, Any]) -> dict[str, Any]:
    gtype = geojson_obj.get("type")
    if gtype == "Feature":
        return geojson_obj["geometry"]
    if gtype == "FeatureCollection":
        feats = geojson_obj.get("features") or []
        if not feats:
            raise ValueError("ROI FeatureCollection 为空")
        geoms = [shape(f["geometry"]) for f in feats if f.get("geometry")]
        union = geoms[0]
        for g in geoms[1:]:
            union = union.union(g)
        return mapping(union)
    if gtype in {"Polygon", "MultiPolygon"}:
        return geojson_obj
    raise ValueError(f"不支持的 ROI 几何类型：{gtype}")


def _approx_area_km2(geom_wgs84) -> float:
    """Approximate polygon area in km² from WGS84 lon/lat using local equirectangular scaling."""
    minx, miny, maxx, maxy = geom_wgs84.bounds
    lat0 = math.radians((miny + maxy) / 2.0)
    kx = 111.320 * math.cos(lat0)
    ky = 110.574
    projected = shapely_transform(lambda x, y, z=None: (x * kx, y * ky), geom_wgs84)
    return float(abs(projected.area))


class SpatialStatsEngine:
    """Module 2: Multi-GIS joint spatial statistics engine (rasterio + shapely)."""

    def __init__(self, store: ProjectStore) -> None:
        self.store = store

    def list_layers(self, project_id: str | None = None) -> dict[str, Any]:
        pdir = self.store.project_dir(project_id)
        if not pdir.exists():
            raise FileNotFoundError(f"项目不存在：{pdir.name}")

        def _inspect_tif(tif: Path, *, source_kind: str, default_group: str) -> dict[str, Any]:
            with rasterio.open(tif) as src:
                b = src.bounds
                crs_obj = src.crs
                wgs = (
                    transform_bounds(crs_obj, "EPSG:4326", b.left, b.bottom, b.right, b.top)
                    if crs_obj
                    else (b.left, b.bottom, b.right, b.top)
                )
                epsg = crs_obj.to_epsg() if crs_obj else None
                crs_str = f"EPSG:{epsg}" if epsg else (crs_obj.wkt if crs_obj else "")
                dmeta = describe_raster_layer(tif.stem, default_group=default_group)
                return {
                    "layer_id": tif.stem,
                    "type": "raster",
                    "source_kind": source_kind,
                    "filename": tif.name,
                    "label": dmeta["label"],
                    "short_label": dmeta["short_label"],
                    "group": dmeta["group"],
                    "color": dmeta["color"],
                    "default_opacity": dmeta["default_opacity"],
                    "priority": dmeta["priority"],
                    "mode": dmeta["mode"],
                    "crs": crs_str,
                    "width": src.width,
                    "height": src.height,
                    "bands": src.count,
                    "dtype": str(src.dtypes[0]),
                    "bounds_wgs84": [round(float(x), 6) for x in wgs],
                }

        rasters: list[dict[str, Any]] = []
        raster_catalog_by_id: dict[str, dict[str, Any]] = {}
        with rasterio.Env(GDAL_DISABLE_READDIR_ON_OPEN="EMPTY_DIR"):
            rdir = pdir / "rasters"
            if rdir.is_dir():
                for tif in sorted(rdir.glob("*.tif")):
                    try:
                        rec = _inspect_tif(tif, source_kind="input_raster", default_group="factor")
                        rasters.append(rec)
                        raster_catalog_by_id[tif.stem] = rec
                    except Exception:
                        continue

            # Discover generated model prediction & risk rasters so all real outputs appear in layer panel
            model_dirs = [
                (pdir / "outputs" / "susceptibility_run" / "prediction", "prediction_raster"),
                (pdir / "outputs" / "risk_run", "risk_raster"),
            ]
            for mdir, skind in model_dirs:
                if not mdir.is_dir():
                    continue
                for tif in sorted(mdir.glob("*.tif")):
                    try:
                        rec = _inspect_tif(tif, source_kind=skind, default_group="model_output")
                        raster_catalog_by_id[tif.stem] = rec
                    except Exception:
                        continue

        vectors: list[dict[str, Any]] = []
        vector_catalog: list[dict[str, Any]] = []
        vdir = pdir / "vectors"
        v_idx = 0
        if vdir.is_dir():
            for gj in sorted(vdir.glob("*.geojson")):
                try:
                    data = json.loads(gj.read_text(encoding="utf-8"))
                except Exception:
                    continue
                feats = data.get("features") or []
                sample_props = list((feats[0].get("properties") or {}).keys()) if feats else []
                geom_types = sorted({f.get("geometry", {}).get("type", "") for f in feats if f.get("geometry")})
                vmeta = describe_vector_layer(gj.stem, v_idx)
                v_idx += 1
                rec = {
                    "layer_id": gj.stem,
                    "type": "vector",
                    "filename": gj.name,
                    "label": vmeta["label"],
                    "color": vmeta["color"],
                    "group": vmeta["group"],
                    "priority": vmeta["priority"],
                    "feature_count": len(feats),
                    "geometry_types": geom_types,
                    "fields": sample_props,
                    "bounds_wgs84": _geojson_bounds(data),
                }
                vectors.append(rec)
                vector_catalog.append(rec)

        # Also check generated overlays / outputs
        outputs: list[dict[str, Any]] = []
        odir = pdir / "outputs"
        if odir.is_dir():
            for gj in sorted(odir.glob("*.geojson")):
                if gj.name == "current_roi.geojson":
                    continue
                try:
                    data = json.loads(gj.read_text(encoding="utf-8"))
                except Exception:
                    continue
                feats = data.get("features") or []
                lid = f"output:{gj.stem}"
                vmeta = describe_vector_layer(lid, v_idx)
                v_idx += 1
                geom_types = sorted({f.get("geometry", {}).get("type", "") for f in feats if f.get("geometry")})
                rec = {
                    "layer_id": lid,
                    "type": "vector_output",
                    "filename": gj.name,
                    "label": vmeta["label"],
                    "color": vmeta["color"],
                    "group": vmeta["group"],
                    "priority": vmeta["priority"],
                    "feature_count": len(feats),
                    "geometry_types": geom_types,
                    "bounds_wgs84": _geojson_bounds(data),
                }
                outputs.append(rec)
                vector_catalog.append(rec)
            ovdir = odir / "overlays"
            if ovdir.is_dir():
                for meta_p in sorted(ovdir.glob("*.json")):
                    try:
                        meta = json.loads(meta_p.read_text(encoding="utf-8"))
                    except Exception:
                        continue
                    outputs.append(
                        {
                            "layer_id": f"overlay:{meta_p.stem}",
                            "type": "raster_overlay",
                            **meta,
                        }
                    )
                    if meta_p.stem not in raster_catalog_by_id:
                        dmeta = describe_raster_layer(meta_p.stem, default_group="model_output")
                        raster_catalog_by_id[meta_p.stem] = {
                            "layer_id": meta_p.stem,
                            "type": "raster",
                            "source_kind": "overlay_cache",
                            "filename": f"{meta_p.stem}.png",
                            "label": dmeta["label"],
                            "short_label": dmeta["short_label"],
                            "group": dmeta["group"],
                            "color": dmeta["color"],
                            "default_opacity": dmeta["default_opacity"],
                            "priority": dmeta["priority"],
                            "mode": meta.get("mode") or dmeta["mode"],
                            "bounds_wgs84": meta.get("bounds_wgs84"),
                            "width": meta.get("width"),
                            "height": meta.get("height"),
                        }

        raster_layers = sorted(
            raster_catalog_by_id.values(),
            key=lambda item: (int(item.get("priority", 99)), str(item.get("layer_id", ""))),
        )
        vector_layers = sorted(
            vector_catalog,
            key=lambda item: (int(item.get("priority", 99)), str(item.get("layer_id", ""))),
        )
        insar_cand_item = next((v for v in vector_layers if v["layer_id"] == "output:insar_candidates"), None)
        capabilities = {
            "has_insar_raster": "insar_los_vel" in raster_catalog_by_id,
            "has_insar_candidates": bool(insar_cand_item and int(insar_cand_item.get("feature_count") or 0) > 0),
            "has_susceptibility": any(k.startswith("susceptibility_class") for k in raster_catalog_by_id),
            "has_risk": "risk_class" in raster_catalog_by_id,
            "raster_count": len(raster_layers),
            "vector_count": len(vector_layers),
        }

        return {
            "project_id": pdir.name,
            "rasters": rasters,
            "vectors": vectors,
            "outputs": outputs,
            "raster_layers": raster_layers,
            "vector_layers": vector_layers,
            "capabilities": capabilities,
        }

    def _resolve_roi(
        self,
        pdir: Path,
        *,
        roi_geojson: dict[str, Any] | None = None,
        admin_name: str | None = None,
        use_saved_map_roi: bool = False,
    ) -> tuple[dict[str, Any], str]:
        if roi_geojson is not None:
            return _extract_geometry(roi_geojson), "自定义 ROI 区域"

        if admin_name:
            townships = pdir / "vectors" / "townships.geojson"
            if not townships.is_file():
                raise FileNotFoundError("项目缺少 townships.geojson 行政区边界图层")
            data = json.loads(townships.read_text(encoding="utf-8"))
            for feat in data.get("features", []):
                props = feat.get("properties") or {}
                name = str(props.get("name") or props.get("NAME") or "")
                fid = str(props.get("id") or "")
                if admin_name == name or admin_name == fid or admin_name in name:
                    return feat["geometry"], f"行政区：{name or fid}"
            raise ValueError(f"未找到匹配的行政区：{admin_name}")

        if use_saved_map_roi:
            saved = self.store.get_roi(pdir.name)
            if saved and saved.get("geojson"):
                return _extract_geometry(saved["geojson"]), "地图框选 ROI"

        # Default to full study-area extent from elevation.tif (or any available raster)
        ref_tif = pdir / "rasters" / "elevation.tif"
        if not ref_tif.is_file():
            cands = sorted((pdir / "rasters").glob("*.tif")) if (pdir / "rasters").is_dir() else []
            if not cands:
                pred_dir = pdir / "outputs" / "susceptibility_run" / "prediction"
                cands = sorted(pred_dir.glob("*.tif")) if pred_dir.is_dir() else []
            if not cands:
                raise FileNotFoundError("未提供 ROI 且项目缺少可用栅格图层")
            ref_tif = cands[0]
        with rasterio.open(ref_tif) as src:
            b = src.bounds
            wgs = (
                transform_bounds(src.crs, "EPSG:4326", b.left, b.bottom, b.right, b.top)
                if src.crs
                else (b.left, b.bottom, b.right, b.top)
            )
            minx, miny, maxx, maxy = wgs
            poly = {
                "type": "Polygon",
                "coordinates": [[[minx, miny], [maxx, miny], [maxx, maxy], [minx, maxy], [minx, miny]]],
            }
            return poly, "研究区全域"

    def _mask_raster(self, tif_path: Path, roi_wgs84: dict[str, Any]) -> tuple[np.ndarray, float]:
        with rasterio.open(tif_path) as src:
            geom_in_crs = (
                transform_geom("EPSG:4326", src.crs, roi_wgs84)
                if src.crs and str(src.crs) != "EPSG:4326"
                else roi_wgs84
            )
            arr, _ = rasterio_mask(src, [geom_in_crs], crop=True, filled=False)
            band = np.where(arr.mask[0], np.nan, arr.data[0].astype(np.float64))
            if src.nodata is not None and not np.isnan(src.nodata):
                band[band == src.nodata] = np.nan
            # Approximate pixel area in km²
            b = src.bounds
            wgs = (
                transform_bounds(src.crs, "EPSG:4326", b.left, b.bottom, b.right, b.top)
                if src.crs
                else (b.left, b.bottom, b.right, b.top)
            )
            lat0 = math.radians((wgs[1] + wgs[3]) / 2.0)
            dx_km = abs((wgs[2] - wgs[0]) / src.width) * 111.320 * math.cos(lat0)
            dy_km = abs((wgs[3] - wgs[1]) / src.height) * 110.574
            return band, dx_km * dy_km

    def _find_raster_path(self, pdir: Path, name: str) -> Path | None:
        clean = name.strip().removesuffix(".tif")
        candidates = [
            pdir / "rasters" / f"{clean}.tif",
            pdir / "outputs" / "risk_run" / f"{clean}.tif",
            pdir / "outputs" / "susceptibility_run" / "prediction" / f"{clean}.tif",
        ]
        return next((c for c in candidates if c.is_file()), None)

    def _find_vector_path(self, pdir: Path, name: str) -> Path | None:
        clean = name.strip().removesuffix(".geojson")
        candidates = [
            pdir / "vectors" / f"{clean}.geojson",
            pdir / "outputs" / f"{clean}.geojson",
        ]
        return next((c for c in candidates if c.is_file()), None)

    def joint_stats(
        self,
        project_id: str | None = None,
        *,
        roi_geojson: dict[str, Any] | None = None,
        admin_name: str | None = None,
        use_saved_map_roi: bool = False,
        slope_threshold_deg: float = 25.0,
        fault_buffer_m: float = 500.0,
        raster_layers: list[str] | None = None,
        vector_layers: list[str] | None = None,
        conditions: list[dict[str, Any]] | None = None,
        cross_tab_layers: list[str] | None = None,
        buffer_vector_layer: str | None = None,
        buffer_m: float = 500.0,
        categorical_layers: list[str] | None = None,
        emit_map_event: bool = True,
    ) -> dict[str, Any]:
        pdir = self.store.project_dir(project_id)
        roi_wgs84, roi_label = self._resolve_roi(
            pdir,
            roi_geojson=roi_geojson,
            admin_name=admin_name,
            use_saved_map_roi=use_saved_map_roi,
        )
        roi_shape = shape(roi_wgs84)
        roi_area_km2 = round(_approx_area_km2(roi_shape), 4)
        bbox = [round(float(x), 6) for x in roi_shape.bounds]

        rdir = pdir / "rasters"
        raster_stats: dict[str, Any] = {}
        arrays: dict[str, np.ndarray] = {}
        pixel_areas: dict[str, float] = {}
        pixel_area_km2 = 0.0

        # Resolve target raster layers: standard 6 + any explicitly requested / condition / cross-tab / custom rasters
        default_layers = ["elevation", "slope", "dist_to_fault", "lithology", "rainfall", "insar_los_vel"]
        target_rasters: list[str] = []
        if raster_layers:
            for l in raster_layers:
                if l and l not in target_rasters:
                    target_rasters.append(l)
        else:
            target_rasters.extend(default_layers)
            # Also auto-include extra uploaded single-band rasters (e.g. land_use, vulnerability, custom)
            if rdir.is_dir():
                for fp in sorted(rdir.glob("*.tif")):
                    if fp.stem not in target_rasters and fp.stem not in {"optical_rgb", "landslide_locations", "insar_coherence", "aspect"}:
                        target_rasters.append(fp.stem)
        for cond in (conditions or []):
            lname = str(cond.get("layer") or "").strip()
            if lname and lname not in target_rasters:
                target_rasters.append(lname)
        for lname in (cross_tab_layers or []):
            if lname and lname not in target_rasters:
                target_rasters.append(lname)

        cat_set = {"lithology", "land_use", "susceptibility_class", "risk_class"}
        if categorical_layers:
            cat_set.update(categorical_layers)

        for name in target_rasters:
            tif = self._find_raster_path(pdir, name)
            if tif is None:
                continue
            try:
                arr, px_km2 = self._mask_raster(tif, roi_wgs84)
            except Exception:
                continue
            arrays[name] = arr
            pixel_areas[name] = px_km2
            if pixel_area_km2 <= 0:
                pixel_area_km2 = px_km2
            valid = arr[np.isfinite(arr)]
            if valid.size == 0:
                continue

            is_cat = name in cat_set
            if not is_cat:
                # Auto-detect integer categorical rasters with <= 12 unique integer values
                if np.all(np.abs(valid - np.round(valid)) < 1e-6) and np.unique(valid.astype(int)).size <= 10 and name not in {"elevation", "slope", "rainfall"}:
                    is_cat = True

            if is_cat:
                vals, counts = np.unique(valid.astype(int), return_counts=True)
                total = int(valid.size)
                lmap = CLASS_LABEL_MAPS.get(name, {})
                dist_rows = [
                    {
                        "code": int(v),
                        "label": lmap.get(int(v), f"{name} 类 {int(v)}"),
                        "area_km2": round(float(c * px_km2), 4),
                        "ratio_pct": round(float(c * 100.0 / total), 2),
                    }
                    for v, c in zip(vals, counts)
                ]
                if name == "lithology":
                    raster_stats["lithology_distribution"] = dist_rows
                else:
                    raster_stats[f"{name}_distribution"] = dist_rows
            else:
                raster_stats[name] = {
                    "min": round(float(np.min(valid)), 2),
                    "mean": round(float(np.mean(valid)), 2),
                    "median": round(float(np.median(valid)), 2),
                    "max": round(float(np.max(valid)), 2),
                    "std": round(float(np.std(valid)), 2),
                    "p90": round(float(np.percentile(valid, 90)), 2),
                }

        # Multi-factor joint spatial overlay (slope >= threshold AND dist_to_fault <= buffer)
        joint_overlay: dict[str, Any] = {}
        if "slope" in arrays and "dist_to_fault" in arrays:
            s_arr = arrays["slope"]
            f_arr = arrays["dist_to_fault"]
            min_h = min(s_arr.shape[0], f_arr.shape[0])
            min_w = min(s_arr.shape[1], f_arr.shape[1])
            s_sub = s_arr[:min_h, :min_w]
            f_sub = f_arr[:min_h, :min_w]
            valid_mask = np.isfinite(s_sub) & np.isfinite(f_sub)
            valid_n = int(np.sum(valid_mask))
            if valid_n > 0:
                steep = valid_mask & (s_sub >= slope_threshold_deg)
                near_fault = valid_mask & (f_sub <= fault_buffer_m)
                both = steep & near_fault
                joint_overlay = {
                    "condition": f"坡度 ≥ {slope_threshold_deg}° 且 距断层 ≤ {fault_buffer_m} m",
                    "steep_area_km2": round(float(np.sum(steep) * pixel_area_km2), 4),
                    "steep_ratio_pct": round(float(np.sum(steep) * 100.0 / valid_n), 2),
                    "near_fault_area_km2": round(float(np.sum(near_fault) * pixel_area_km2), 4),
                    "near_fault_ratio_pct": round(float(np.sum(near_fault) * 100.0 / valid_n), 2),
                    "joint_hotspot_area_km2": round(float(np.sum(both) * pixel_area_km2), 4),
                    "joint_hotspot_ratio_pct": round(float(np.sum(both) * 100.0 / valid_n), 2),
                }
                if "lithology" in arrays:
                    l_sub = arrays["lithology"][:min_h, :min_w]
                    hot_lith = l_sub[both & np.isfinite(l_sub)].astype(int)
                    if hot_lith.size > 0:
                        vals, counts = np.unique(hot_lith, return_counts=True)
                        joint_overlay["hotspot_dominant_lithology"] = [
                            {
                                "code": int(v),
                                "label": LITHOLOGY_LABELS.get(int(v), f"岩性类 {int(v)}"),
                                "ratio_pct": round(float(c * 100.0 / hot_lith.size), 2),
                            }
                            for v, c in sorted(zip(vals, counts), key=lambda x: x[1], reverse=True)
                        ]

        # Flexible arbitrary multi-raster compound conditions overlay
        custom_conditions_overlay: dict[str, Any] | None = None
        if conditions:
            cond_arrays = []
            for c in conditions:
                lname = str(c.get("layer") or "").strip()
                if lname in arrays:
                    cond_arrays.append((c, arrays[lname]))
            if cond_arrays:
                min_h = min(a.shape[0] for _, a in cond_arrays)
                min_w = min(a.shape[1] for _, a in cond_arrays)
                valid_mask = np.ones((min_h, min_w), dtype=bool)
                for _, a in cond_arrays:
                    valid_mask &= np.isfinite(a[:min_h, :min_w])
                valid_n = int(np.sum(valid_mask))
                if valid_n > 0:
                    joint_mask = valid_mask.copy()
                    per_rule = []
                    for c, a in cond_arrays:
                        sub = a[:min_h, :min_w]
                        rmask = valid_mask & _eval_raster_condition(sub, str(c.get("op") or ">="), c.get("value"))
                        joint_mask &= rmask
                        cnt = int(np.sum(rmask))
                        per_rule.append({
                            "layer": c.get("layer"),
                            "op": c.get("op"),
                            "value": c.get("value"),
                            "area_km2": round(float(cnt * pixel_area_km2), 4),
                            "ratio_pct": round(float(cnt * 100.0 / valid_n), 2),
                        })
                    jcnt = int(np.sum(joint_mask))
                    custom_conditions_overlay = {
                        "rules": per_rule,
                        "joint_area_km2": round(float(jcnt * pixel_area_km2), 4),
                        "joint_ratio_pct": round(float(jcnt * 100.0 / valid_n), 2),
                    }

        # Flexible 2-layer raster cross-tabulation (area km² & % matrix)
        cross_tab: dict[str, Any] | None = None
        if cross_tab_layers and len(cross_tab_layers) >= 2:
            la, lb = cross_tab_layers[0], cross_tab_layers[1]
            if la in arrays and lb in arrays:
                aa, ab = arrays[la], arrays[lb]
                mh, mw = min(aa.shape[0], ab.shape[0]), min(aa.shape[1], ab.shape[1])
                sa, sb = aa[:mh, :mw], ab[:mh, :mw]
                vm = np.isfinite(sa) & np.isfinite(sb)
                vn = int(np.sum(vm))
                if vn > 0:
                    va, vb = np.round(sa[vm]).astype(int), np.round(sb[vm]).astype(int)
                    map_a, map_b = CLASS_LABEL_MAPS.get(la, {}), CLASS_LABEL_MAPS.get(lb, {})
                    rows_ct = []
                    for ca in sorted(np.unique(va).tolist()):
                        ma = va == ca
                        for cb in sorted(np.unique(vb[ma]).tolist()):
                            cnt = int(np.sum(ma & (vb == cb)))
                            rows_ct.append({
                                la: map_a.get(int(ca), f"{la}:{ca}"),
                                lb: map_b.get(int(cb), f"{lb}:{cb}"),
                                "area_km2": round(float(cnt * pixel_area_km2), 4),
                                "ratio_pct": round(float(cnt * 100.0 / vn), 2),
                            })
                    rows_ct.sort(key=lambda r: r["area_km2"], reverse=True)
                    cross_tab = {"layer_a": la, "layer_b": lb, "rows": rows_ct}

        # Arbitrary vector layer overlays inside ROI
        vector_overlays: dict[str, Any] = {}
        vdir = pdir / "vectors"
        target_vectors = list(vector_layers) if vector_layers else (
            [fp.stem for fp in sorted(vdir.glob("*.geojson")) if fp.stem not in {"landslides", "townships"}]
            if vdir.is_dir()
            else []
        )
        for vname in target_vectors:
            vp = self._find_vector_path(pdir, vname)
            if vp is None:
                continue
            try:
                vfc = json.loads(vp.read_text(encoding="utf-8"))
                pt_cnt = 0
                line_cnt = 0
                line_len_km = 0.0
                poly_cnt = 0
                poly_area_km2 = 0.0
                sample_props = []
                for feat in vfc.get("features") or []:
                    g = feat.get("geometry")
                    if not g:
                        continue
                    shp = shape(g)
                    if not roi_shape.intersects(shp):
                        continue
                    clipped = roi_shape.intersection(shp)
                    if clipped.is_empty:
                        continue
                    gt = clipped.geom_type
                    if gt in {"Point", "MultiPoint"}:
                        pt_cnt += 1
                    elif gt in {"LineString", "MultiLineString"}:
                        line_cnt += 1
                        line_len_km += _approx_length_km(clipped)
                    elif gt in {"Polygon", "MultiPolygon"}:
                        poly_cnt += 1
                        poly_area_km2 += _approx_area_km2(clipped)
                    else:
                        pt_cnt += 1
                    if len(sample_props) < 10:
                        sample_props.append(feat.get("properties") or {})
                vector_overlays[vname] = {
                    "feature_count": pt_cnt + line_cnt + poly_cnt,
                    "point_count": pt_cnt,
                    "point_density_per_km2": round(pt_cnt / max(roi_area_km2, 1e-6), 4) if pt_cnt else 0.0,
                    "line_count": line_cnt,
                    "total_length_km": round(line_len_km, 3),
                    "polygon_count": poly_cnt,
                    "overlap_area_km2": round(poly_area_km2, 4),
                    "overlap_ratio_pct": round(poly_area_km2 * 100.0 / max(roi_area_km2, 1e-6), 2) if poly_area_km2 else 0.0,
                    "sample_features": sample_props,
                }
            except Exception:
                continue

        # Optional vector buffer analysis (e.g. faults / roads / custom vector buffer_m)
        buffer_analysis: dict[str, Any] | None = None
        if buffer_vector_layer:
            bvp = self._find_vector_path(pdir, buffer_vector_layer)
            if bvp is not None:
                try:
                    bfc = json.loads(bvp.read_text(encoding="utf-8"))
                    bgeoms = [shape(f["geometry"]) for f in (bfc.get("features") or []) if f.get("geometry")]
                    if bgeoms:
                        union_g = bgeoms[0]
                        for g in bgeoms[1:]:
                            union_g = union_g.union(g)
                        buf_geom = _buffer_wgs84_meters(union_g, float(buffer_m))
                        buf_in_roi = roi_shape.intersection(buf_geom)
                        buf_area = round(_approx_area_km2(buf_in_roi), 4) if not buf_in_roi.is_empty else 0.0
                        ls_in_buf = 0
                        ls_p = pdir / "vectors" / "landslides.geojson"
                        if ls_p.is_file() and not buf_in_roi.is_empty:
                            ls_d = json.loads(ls_p.read_text(encoding="utf-8"))
                            for f in ls_d.get("features") or []:
                                if f.get("geometry") and buf_in_roi.intersects(shape(f["geometry"])):
                                    ls_in_buf += 1
                        buffer_analysis = {
                            "vector_layer": buffer_vector_layer,
                            "buffer_m": float(buffer_m),
                            "buffer_area_in_roi_km2": buf_area,
                            "buffer_ratio_of_roi_pct": round(buf_area * 100.0 / max(roi_area_km2, 1e-6), 2),
                            "landslides_inside_buffer": ls_in_buf,
                            "landslide_density_in_buffer_per_km2": round(ls_in_buf / max(buf_area, 1e-6), 4) if buf_area > 0 else 0.0,
                        }
                except Exception:
                    buffer_analysis = None

        # Vector overlay: historical landslides inside ROI (with raster sample fallback)
        landslide_summary: dict[str, Any] = {"count": 0, "density_per_km2": 0.0, "points": [], "source": "none"}
        ls_path = pdir / "vectors" / "landslides.geojson"
        if ls_path.is_file():
            ls_data = json.loads(ls_path.read_text(encoding="utf-8"))
            inside = []
            for feat in ls_data.get("features", []):
                g = feat.get("geometry")
                if not g:
                    continue
                pt = shape(g)
                if roi_shape.intersects(pt):
                    inside.append(feat.get("properties") or {})
            landslide_summary = {
                "source": "vector",
                "count": len(inside),
                "density_per_km2": round(len(inside) / max(roi_area_km2, 1e-6), 4),
                "by_scale": self._group_counts(inside, "scale"),
                "sample_points": inside[:15],
            }
        else:
            ls_tif = pdir / "rasters" / "landslide_locations.tif"
            if ls_tif.is_file():
                try:
                    ls_arr, ls_px_km2 = self._mask_raster(ls_tif, roi_wgs84)
                    pos_mask = np.isfinite(ls_arr) & (ls_arr > 0.5)
                    pos_pixels = int(np.sum(pos_mask))
                    patch_cnt = 0
                    if pos_pixels > 0:
                        try:
                            from scipy.ndimage import label as _nd_label

                            _, patch_cnt = _nd_label(pos_mask)
                        except Exception:
                            patch_cnt = pos_pixels
                    pos_area = round(float(pos_pixels * ls_px_km2), 4)
                    landslide_summary = {
                        "source": "raster_label",
                        "count": int(patch_cnt),
                        "pixel_count": pos_pixels,
                        "area_km2": pos_area,
                        "density_per_km2": round(float(patch_cnt) / max(roi_area_km2, 1e-6), 4),
                        "sample_points": [],
                    }
                except Exception:
                    pass

        # Save highlight ROI GeoJSON and optionally notify map
        out_dir = pdir / "outputs"
        out_dir.mkdir(parents=True, exist_ok=True)
        highlight_fc = {
            "type": "FeatureCollection",
            "features": [
                {
                    "type": "Feature",
                    "properties": {
                        "name": roi_label,
                        "area_km2": roi_area_km2,
                        "landslide_count": landslide_summary["count"],
                    },
                    "geometry": roi_wgs84,
                }
            ],
        }
        (out_dir / "last_stats_roi.geojson").write_text(
            json.dumps(highlight_fc, ensure_ascii=False, indent=2),
            encoding="utf-8",
        )
        if emit_map_event:
            self.store.push_map_event(
                pdir.name,
                event_type="stats_highlight",
                bbox=bbox,
                active_layers=["output:last_stats_roi"],
                message=f"已完成「{roi_label}」多 GIS 联合空间统计",
            )

        return {
            "project_id": pdir.name,
            "roi_label": roi_label,
            "roi_area_km2": roi_area_km2,
            "bbox_wgs84": bbox,
            "raster_stats": raster_stats,
            "joint_overlay": joint_overlay,
            "custom_conditions_overlay": custom_conditions_overlay,
            "cross_tab": cross_tab,
            "vector_overlays": vector_overlays,
            "buffer_analysis": buffer_analysis,
            "landslides": landslide_summary,
            "highlight_layer_id": "output:last_stats_roi",
        }

    @staticmethod
    def _group_counts(items: list[dict[str, Any]], key: str) -> dict[str, int]:
        counts: dict[str, int] = {}
        for item in items:
            val = str(item.get(key) or "未分级")
            counts[val] = counts.get(val, 0) + 1
        return counts
