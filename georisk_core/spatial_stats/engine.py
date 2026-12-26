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

        rasters = []
        rdir = pdir / "rasters"
        if rdir.is_dir():
            for tif in sorted(rdir.glob("*.tif")):
                with rasterio.open(tif) as src:
                    b = src.bounds
                    wgs = (
                        transform_bounds(src.crs, "EPSG:4326", b.left, b.bottom, b.right, b.top)
                        if src.crs
                        else (b.left, b.bottom, b.right, b.top)
                    )
                    rasters.append(
                        {
                            "layer_id": tif.stem,
                            "type": "raster",
                            "filename": tif.name,
                            "crs": str(src.crs),
                            "width": src.width,
                            "height": src.height,
                            "bands": src.count,
                            "dtype": str(src.dtypes[0]),
                            "bounds_wgs84": [round(float(x), 6) for x in wgs],
                        }
                    )

        vectors = []
        vdir = pdir / "vectors"
        if vdir.is_dir():
            for gj in sorted(vdir.glob("*.geojson")):
                data = json.loads(gj.read_text(encoding="utf-8"))
                feats = data.get("features") or []
                sample_props = list((feats[0].get("properties") or {}).keys()) if feats else []
                geom_types = sorted({f.get("geometry", {}).get("type", "") for f in feats if f.get("geometry")})
                vectors.append(
                    {
                        "layer_id": gj.stem,
                        "type": "vector",
                        "filename": gj.name,
                        "feature_count": len(feats),
                        "geometry_types": geom_types,
                        "fields": sample_props,
                    }
                )

        # Also check generated overlays / outputs
        outputs = []
        odir = pdir / "outputs"
        if odir.is_dir():
            for gj in sorted(odir.glob("*.geojson")):
                if gj.name == "current_roi.geojson":
                    continue
                data = json.loads(gj.read_text(encoding="utf-8"))
                feats = data.get("features") or []
                outputs.append(
                    {
                        "layer_id": f"output:{gj.stem}",
                        "type": "vector_output",
                        "filename": gj.name,
                        "feature_count": len(feats),
                    }
                )
            ovdir = odir / "overlays"
            if ovdir.is_dir():
                for meta_p in sorted(ovdir.glob("*.json")):
                    meta = json.loads(meta_p.read_text(encoding="utf-8"))
                    outputs.append(
                        {
                            "layer_id": f"overlay:{meta_p.stem}",
                            "type": "raster_overlay",
                            **meta,
                        }
                    )

        return {
            "project_id": pdir.name,
            "rasters": rasters,
            "vectors": vectors,
            "outputs": outputs,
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

        # Default to full study-area extent from elevation.tif
        elev = pdir / "rasters" / "elevation.tif"
        if not elev.is_file():
            raise FileNotFoundError("未提供 ROI 且项目缺少 elevation.tif")
        with rasterio.open(elev) as src:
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
            return poly, "示范区全域"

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

        # Vector overlay: historical landslides inside ROI
        landslide_summary: dict[str, Any] = {"count": 0, "density_per_km2": 0.0, "points": []}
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
                "count": len(inside),
                "density_per_km2": round(len(inside) / max(roi_area_km2, 1e-6), 4),
                "by_scale": self._group_counts(inside, "scale"),
                "sample_points": inside[:15],
            }

        # Save highlight ROI GeoJSON and notify map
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
        self.store.push_map_event(
            pdir.name,
            event_type="stats_highlight",
            bbox=bbox,
            active_layers=["slope", "landslides", "output:last_stats_roi"],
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
