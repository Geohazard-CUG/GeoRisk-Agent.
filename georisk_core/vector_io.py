from __future__ import annotations

import io
import json
import re
import tempfile
import xml.etree.ElementTree as ET
import zipfile
from pathlib import Path
from typing import Any

import shapefile
from rasterio.crs import CRS
from rasterio.warp import transform_geom

MAX_ZIP_EXTRACT_BYTES = 250 * 1024 * 1024


def _strip_z(coords: Any) -> Any:
    if isinstance(coords, (list, tuple)):
        if coords and isinstance(coords[0], (int, float)):
            return [float(coords[0]), float(coords[1])]
        return [_strip_z(c) for c in coords]
    return coords


def _clean_geometry(geom: dict[str, Any] | None) -> dict[str, Any] | None:
    if not isinstance(geom, dict) or not geom.get("type"):
        return None
    gtype = geom["type"]
    if gtype == "GeometryCollection":
        geoms = [_clean_geometry(g) for g in (geom.get("geometries") or [])]
        geoms = [g for g in geoms if g is not None]
        return {"type": "GeometryCollection", "geometries": geoms} if geoms else None
    coords = geom.get("coordinates")
    if coords is None:
        return None
    return {"type": gtype, "coordinates": _strip_z(coords)}


def _json_safe_value(val: Any) -> Any:
    if val is None or isinstance(val, (str, int, float, bool)):
        return val
    if hasattr(val, "isoformat"):
        return val.isoformat()
    if isinstance(val, bytes):
        for enc in ("utf-8", "gb18030", "latin1"):
            try:
                return val.decode(enc)
            except UnicodeDecodeError:
                continue
    return str(val)


def _parse_shapefile_zip(raw_bytes: bytes) -> tuple[dict[str, Any], dict[str, Any]]:
    with tempfile.TemporaryDirectory(prefix="georisk_shp_") as tmp:
        tmp_root = Path(tmp).resolve()
        try:
            zf = zipfile.ZipFile(io.BytesIO(raw_bytes))
        except zipfile.BadZipFile as exc:
            raise ValueError(f"无效的 ZIP 压缩包：{exc}") from exc

        total_extracted = 0
        with zf:
            for info in zf.infolist():
                if info.is_dir():
                    continue
                name = info.filename.replace("\\", "/")
                if name.startswith("/") or ".." in Path(name).parts or name.startswith("__MACOSX/"):
                    continue
                total_extracted += info.file_size
                if total_extracted > MAX_ZIP_EXTRACT_BYTES:
                    raise ValueError("Shapefile 压缩包解压体积超过 250 MB 上限")
                dest = (tmp_root / Path(name).name).resolve()
                if not str(dest).startswith(str(tmp_root)):
                    continue
                with zf.open(info) as src, dest.open("wb") as dst:
                    dst.write(src.read())

        shp_files = sorted(tmp_root.glob("*.shp"))
        if not shp_files:
            raise ValueError("ZIP 压缩包中未找到 .shp 文件，请打包 .shp/.dbf/.shx/.prj 后上传")
        shp_path = shp_files[0]
        dbf_path = shp_path.with_suffix(".dbf")
        if not dbf_path.is_file():
            raise ValueError(f"Shapefile 缺少配套属性文件：{dbf_path.name}")

        # Detect encoding from .cpg or try UTF-8 / GB18030
        cpg_path = shp_path.with_suffix(".cpg")
        encodings = []
        if cpg_path.is_file():
            cpg_val = cpg_path.read_text(encoding="ascii", errors="ignore").strip()
            if cpg_val:
                encodings.append(cpg_val)
        encodings.extend(["utf-8", "gb18030", "gbk", "latin1"])

        reader = None
        last_err: Exception | None = None
        for enc in encodings:
            try:
                r = shapefile.Reader(str(shp_path), encoding=enc, encodingErrors="strict")
                # Trigger reading first record to validate encoding
                if len(r) > 0:
                    _ = r.record(0)
                reader = r
                break
            except Exception as exc:
                last_err = exc
        if reader is None:
            reader = shapefile.Reader(str(shp_path), encoding="utf-8", encodingErrors="replace")

        # Parse CRS from .prj
        src_crs = None
        crs_str = "EPSG:4326 (假定)"
        prj_path = shp_path.with_suffix(".prj")
        if prj_path.is_file():
            try:
                wkt = prj_path.read_text(encoding="utf-8", errors="replace").strip()
                if wkt:
                    src_crs = CRS.from_wkt(wkt)
                    crs_str = str(src_crs)
            except Exception:
                src_crs = None

        wgs84 = CRS.from_epsg(4326)
        need_reproject = bool(src_crs is not None and src_crs != wgs84)

        field_names = [f[0] for f in reader.fields[1:]]
        features: list[dict[str, Any]] = []
        for sr in reader.iterShapeRecords():
            geom = _clean_geometry(sr.shape.__geo_interface__)
            if geom is None:
                continue
            if need_reproject:
                try:
                    geom = _clean_geometry(transform_geom(src_crs, wgs84, geom))
                except Exception:
                    continue
            if geom is None:
                continue
            props = {k: _json_safe_value(v) for k, v in zip(field_names, sr.record)}
            features.append({"type": "Feature", "properties": props, "geometry": geom})

        if not features:
            raise ValueError("Shapefile 中未解析出有效空间要素" + (f"（{last_err}）" if last_err else ""))

        fc = {"type": "FeatureCollection", "features": features}
        meta = {
            "source_format": "shapefile_zip",
            "source_crs": crs_str,
            "reprojected_to_wgs84": need_reproject,
            "feature_count": len(features),
        }
        return fc, meta


def _parse_kml_coords(coord_text: str) -> list[list[float]]:
    pts: list[list[float]] = []
    for tok in re.split(r"\s+", (coord_text or "").strip()):
        if not tok:
            continue
        parts = tok.split(",")
        if len(parts) >= 2:
            try:
                pts.append([float(parts[0]), float(parts[1])])
            except ValueError:
                continue
    return pts


def _local_tag(tag: str) -> str:
    return tag.rsplit("}", 1)[-1] if "}" in tag else tag


def _parse_kml_geometry(elem: ET.Element) -> dict[str, Any] | None:
    tag = _local_tag(elem.tag)
    if tag == "Point":
        for ch in elem.iter():
            if _local_tag(ch.tag) == "coordinates" and ch.text:
                pts = _parse_kml_coords(ch.text)
                if pts:
                    return {"type": "Point", "coordinates": pts[0]}
    elif tag == "LineString":
        for ch in elem.iter():
            if _local_tag(ch.tag) == "coordinates" and ch.text:
                pts = _parse_kml_coords(ch.text)
                if len(pts) >= 2:
                    return {"type": "LineString", "coordinates": pts}
    elif tag == "Polygon":
        rings: list[list[list[float]]] = []
        for ch in elem:
            ctag = _local_tag(ch.tag)
            if ctag in {"outerBoundaryIs", "innerBoundaryIs"}:
                for sub in ch.iter():
                    if _local_tag(sub.tag) == "coordinates" and sub.text:
                        pts = _parse_kml_coords(sub.text)
                        if len(pts) >= 3:
                            if pts[0] != pts[-1]:
                                pts.append(pts[0])
                            rings.append(pts)
        if rings:
            return {"type": "Polygon", "coordinates": rings}
    elif tag == "MultiGeometry":
        geoms = []
        for ch in elem:
            g = _parse_kml_geometry(ch)
            if g is not None:
                geoms.append(g)
        if len(geoms) == 1:
            return geoms[0]
        if geoms:
            gtypes = {g["type"] for g in geoms}
            if gtypes == {"Polygon"}:
                return {"type": "MultiPolygon", "coordinates": [g["coordinates"] for g in geoms]}
            if gtypes == {"LineString"}:
                return {"type": "MultiLineString", "coordinates": [g["coordinates"] for g in geoms]}
            if gtypes == {"Point"}:
                return {"type": "MultiPoint", "coordinates": [g["coordinates"] for g in geoms]}
            return {"type": "GeometryCollection", "geometries": geoms}
    return None


def _parse_kml_bytes(kml_bytes: bytes, source_format: str = "kml") -> tuple[dict[str, Any], dict[str, Any]]:
    try:
        root = ET.fromstring(kml_bytes)
    except ET.ParseError as exc:
        raise ValueError(f"无效的 KML 文件：{exc}") from exc

    features: list[dict[str, Any]] = []
    for pm in root.iter():
        if _local_tag(pm.tag) != "Placemark":
            continue
        props: dict[str, Any] = {}
        geom = None
        for ch in pm:
            ctag = _local_tag(ch.tag)
            if ctag == "name" and ch.text:
                props["name"] = ch.text.strip()
            elif ctag == "description" and ch.text:
                props["description"] = ch.text.strip()
            elif ctag == "ExtendedData":
                for sub in ch.iter():
                    stag = _local_tag(sub.tag)
                    if stag == "Data" and sub.attrib.get("name"):
                        val_el = next((x for x in sub if _local_tag(x.tag) == "value"), None)
                        props[sub.attrib["name"]] = (val_el.text or "").strip() if val_el is not None else ""
                    elif stag == "SimpleData" and sub.attrib.get("name"):
                        props[sub.attrib["name"]] = (sub.text or "").strip()
            elif ctag in {"Point", "LineString", "Polygon", "MultiGeometry"} and geom is None:
                geom = _parse_kml_geometry(ch)
        if geom is not None:
            features.append({"type": "Feature", "properties": props, "geometry": geom})

    if not features:
        raise ValueError("KML/KMZ 文件中未解析出任何 Placemark 空间要素")
    return {"type": "FeatureCollection", "features": features}, {
        "source_format": source_format,
        "source_crs": "EPSG:4326",
        "reprojected_to_wgs84": False,
        "feature_count": len(features),
    }


def _parse_kmz_bytes(raw_bytes: bytes) -> tuple[dict[str, Any], dict[str, Any]]:
    try:
        with zipfile.ZipFile(io.BytesIO(raw_bytes)) as zf:
            kml_names = [n for n in zf.namelist() if n.lower().endswith(".kml") and not n.startswith("__MACOSX/")]
            if not kml_names:
                raise ValueError("KMZ 压缩包中未找到 .kml 文件")
            preferred = next((n for n in kml_names if Path(n).name.lower() == "doc.kml"), kml_names[0])
            return _parse_kml_bytes(zf.read(preferred), source_format="kmz")
    except zipfile.BadZipFile as exc:
        raise ValueError(f"无效的 KMZ 文件：{exc}") from exc


def parse_uploaded_vector(raw_bytes: bytes, filename: str = "") -> tuple[dict[str, Any], dict[str, Any]]:
    """Parse GeoJSON / Shapefile (.zip) / KML / KMZ into normalized WGS84 GeoJSON FeatureCollection."""
    ext = Path(filename or "").suffix.lower()
    if ext == ".kmz":
        return _parse_kmz_bytes(raw_bytes)
    if ext == ".kml":
        return _parse_kml_bytes(raw_bytes, source_format="kml")
    if ext == ".zip" or (not ext and raw_bytes[:2] == b"PK"):
        # Distinguish KMZ vs Shapefile ZIP if extension omitted
        try:
            with zipfile.ZipFile(io.BytesIO(raw_bytes)) as zf:
                names = [n.lower() for n in zf.namelist()]
                if any(n.endswith(".kml") for n in names) and not any(n.endswith(".shp") for n in names):
                    return _parse_kmz_bytes(raw_bytes)
        except zipfile.BadZipFile:
            pass
        return _parse_shapefile_zip(raw_bytes)

    # Default: GeoJSON
    try:
        parsed = json.loads(raw_bytes.decode("utf-8"))
    except Exception as exc:
        raise ValueError(f"不支持的矢量格式或无效 GeoJSON（支持 .geojson / .shp.zip / .kml / .kmz）：{exc}") from exc
    if not isinstance(parsed, dict) or parsed.get("type") not in {"FeatureCollection", "Feature"}:
        raise ValueError("GeoJSON 必须是 FeatureCollection 或 Feature")
    if parsed.get("type") == "Feature":
        parsed = {"type": "FeatureCollection", "features": [parsed]}
    cleaned_feats = []
    for f in parsed.get("features") or []:
        g = _clean_geometry((f or {}).get("geometry"))
        if g is None:
            continue
        cleaned_feats.append({"type": "Feature", "properties": (f or {}).get("properties") or {}, "geometry": g})
    fc = {"type": "FeatureCollection", "features": cleaned_feats}
    return fc, {
        "source_format": "geojson",
        "source_crs": "EPSG:4326",
        "reprojected_to_wgs84": False,
        "feature_count": len(cleaned_feats),
    }
