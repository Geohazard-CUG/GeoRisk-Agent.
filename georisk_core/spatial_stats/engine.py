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

    def joint_stats(
        self,
        project_id: str | None = None,
        *,
        roi_geojson: dict[str, Any] | None = None,
        admin_name: str | None = None,
        use_saved_map_roi: bool = False,
        slope_threshold_deg: float = 25.0,
        fault_buffer_m: float = 500.0,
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
        pixel_area_km2 = 0.0

        for name in ("elevation", "slope", "dist_to_fault", "lithology", "rainfall", "insar_los_vel"):
            tif = rdir / f"{name}.tif"
            if not tif.is_file():
                continue
            arr, px_km2 = self._mask_raster(tif, roi_wgs84)
            arrays[name] = arr
            if pixel_area_km2 <= 0:
                pixel_area_km2 = px_km2
            valid = arr[np.isfinite(arr)]
            if valid.size == 0:
                continue
            if name == "lithology":
                vals, counts = np.unique(valid.astype(int), return_counts=True)
                total = int(valid.size)
                raster_stats["lithology_distribution"] = [
                    {
                        "code": int(v),
                        "label": LITHOLOGY_LABELS.get(int(v), f"岩性类 {int(v)}"),
                        "area_km2": round(float(c * px_km2), 4),
                        "ratio_pct": round(float(c * 100.0 / total), 2),
                    }
                    for v, c in zip(vals, counts)
                ]
            else:
                raster_stats[name] = {
                    "min": round(float(np.min(valid)), 2),
                    "mean": round(float(np.mean(valid)), 2),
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
