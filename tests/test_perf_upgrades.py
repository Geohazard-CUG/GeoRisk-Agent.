from __future__ import annotations

import time
from dataclasses import replace
from pathlib import Path

import numpy as np
import rasterio
from fastapi.testclient import TestClient
from PIL import Image
from rasterio.transform import from_bounds

from georisk_core.config import GeoRiskSettings
from georisk_core.project_store import ProjectStore
from georisk_core.risk_wrapper.engine import render_raster_to_overlay_png
from georisk_core.tile_server import create_app


def _write_test_tif(path: Path, arr: np.ndarray, bounds=(110.66, 30.82, 110.86, 30.98)) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    h, w = arr.shape
    transform = from_bounds(*bounds, w, h)
    with rasterio.open(
        path,
        "w",
        driver="GTiff",
        height=h,
        width=w,
        count=1,
        dtype=arr.dtype,
        crs="EPSG:4326",
        transform=transform,
        nodata=-9999.0,
    ) as dst:
        dst.write(arr, 1)


def _make_client(tmp_path: Path) -> tuple[TestClient, ProjectStore]:
    cfg = replace(
        GeoRiskSettings.from_env(),
        data_root=tmp_path,
        projects_root=tmp_path / "projects",
        kb_root=tmp_path / "kb",
        kb_db_path=tmp_path / "kb.sqlite3",
        default_project="",
        database_url=None,
    )
    app = create_app(cfg)
    return TestClient(app), ProjectStore(cfg)


def test_overlay_v2_caps_max_dimension_and_shrinks_output(tmp_path: Path) -> None:
    tif = tmp_path / "slope.tif"
    arr = np.linspace(0, 65, 2000 * 2000, dtype=np.float32).reshape(2000, 2000)
    _write_test_tif(tif, arr)
    out_png = tmp_path / "overlays" / "slope.png"
    out_png.parent.mkdir(parents=True, exist_ok=True)
    meta = render_raster_to_overlay_png(tif, out_png, mode="continuous")
    assert meta["overlay_v"] >= 3
    webp_path = Path(meta["webp_path"])
    png_path = Path(meta["png_path"])
    assert webp_path.exists() and png_path.exists()
    with Image.open(webp_path) as im:
        assert max(im.size) <= 1440


def test_inventory_cache_etag_304_and_pixel_sample(tmp_path: Path) -> None:
    client, store = _make_client(tmp_path)
    store.create_project(name="测试库区", project_id="proj_perf", region="湖北", created_by="alice")
    pdir = store.project_dir("proj_perf")
    elev = np.full((120, 120), 620.5, dtype=np.float32)
    slope = np.full((120, 120), 27.4, dtype=np.float32)
    susc = np.full((120, 120), 4, dtype=np.float32)
    _write_test_tif(pdir / "rasters" / "elevation.tif", elev)
    _write_test_tif(pdir / "rasters" / "slope.tif", slope)
    _write_test_tif(pdir / "outputs" / "susceptibility_run" / "prediction" / "susceptibility_class.tif", susc)

    # 1. data_inventory cache speedup + correctness
    inv1 = store.data_inventory("proj_perf")
    t0 = time.perf_counter()
    inv2 = store.data_inventory("proj_perf")
    warm_ms = (time.perf_counter() - t0) * 1000.0
    assert len(inv1["rasters"]) == 2
    assert inv2["rasters"] == inv1["rasters"]
    assert warm_ms < 50.0

    # 2. ETag / 304 on /layers and /inventory
    for url in ("/api/projects/proj_perf/layers", "/api/projects/proj_perf/inventory"):
        r1 = client.get(url)
        assert r1.status_code == 200
        etag = r1.headers.get("etag")
        assert etag
        r2 = client.get(url, headers={"If-None-Match": etag})
        assert r2.status_code == 304

    # 3. Windowed pixel probe /sample
    rs = client.get("/api/projects/proj_perf/sample", params={"lon": 110.76, "lat": 30.90})
    assert rs.status_code == 200
    body = rs.json()
    by_id = {s["id"]: s for s in body["samples"]}
    assert "elevation" in by_id and abs(by_id["elevation"]["value"] - 620.5) < 0.1
    assert "slope" in by_id and abs(by_id["slope"]["value"] - 27.4) < 0.1
    assert "susceptibility_class" in by_id and by_id["susceptibility_class"]["display"] == "高易发"

    # Outside bounds returns empty samples cleanly
    rs_out = client.get("/api/projects/proj_perf/sample", params={"lon": 100.0, "lat": 20.0})
    assert rs_out.status_code == 200
    assert rs_out.json()["samples"] == []


def test_report_preview_version_sig_and_cache_headers(tmp_path: Path) -> None:
    from docx import Document

    client, store = _make_client(tmp_path)
    store.create_project(name="报告缓存测试区", project_id="proj_rep", region="湖北", created_by="alice")
    pdir = store.project_dir("proj_rep")
    rep_dir = pdir / "outputs" / "susceptibility_run" / "reports"
    rep_dir.mkdir(parents=True, exist_ok=True)
    docx_path = rep_dir / "地质灾害评价报告.docx"
    doc = Document()
    doc.add_heading("滑坡易发性评价报告", level=1)
    doc.add_paragraph("测试段落内容。")
    doc.save(docx_path)

    st_res = client.get("/api/projects/proj_rep/report-status")
    assert st_res.status_code == 200
    st_body = st_res.json()
    assert st_body["exists"] is True
    assert st_body["docx_sig"]
    assert st_body["updated_at"]

    pv_res = client.get("/api/projects/proj_rep/report-preview")
    assert pv_res.status_code == 200
    pv_body = pv_res.json()
    assert pv_body["exists"] is True
    assert pv_body["docx_sig"] == st_body["docx_sig"]
    assert pv_body["version_sig"]
    assert pv_body["download_url"] == "/georisk/api/projects/proj_rep/report-download"
    assert pv_body["raw_url"].startswith("/georisk/api/projects/proj_rep/report-download?v=")

    dl_nocache = client.get("/api/projects/proj_rep/report-download")
    assert dl_nocache.status_code == 200
    assert "no-cache" in dl_nocache.headers.get("cache-control", "")

    ver_qs = pv_body["raw_url"].split("?", 1)[1]
    dl_cached = client.get(f"/api/projects/proj_rep/report-download?{ver_qs}", headers={"Accept-Encoding": "gzip"})
    assert dl_cached.status_code == 200
    assert "max-age=3600" in dl_cached.headers.get("cache-control", "")
    # Already-compressed .docx binary should bypass GZipMiddleware and preserve exact Content-Length
    assert dl_cached.headers.get("content-encoding") is None
    assert int(dl_cached.headers.get("content-length", "0")) == docx_path.stat().st_size

