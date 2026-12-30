from __future__ import annotations

import json
from dataclasses import replace
from pathlib import Path

import numpy as np
import rasterio
from fastapi.testclient import TestClient
from PIL import Image
from rasterio.transform import from_bounds

from georisk_core.config import GeoRiskSettings
from georisk_core.project_store import ProjectStore
from georisk_core.tile_server import create_app


def _write_tif(
    path: Path,
    arr: np.ndarray,
    *,
    bounds=(110.30, 30.62, 111.02, 31.20),
    nodata: float | None = -9999.0,
) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    if arr.ndim == 3:
        count, h, w = arr.shape
    else:
        count = 1
        h, w = arr.shape
    transform = from_bounds(*bounds, w, h)
    with rasterio.open(
        path,
        "w",
        driver="GTiff",
        height=h,
        width=w,
        count=count,
        dtype=arr.dtype,
        crs="EPSG:4326",
        transform=transform,
        nodata=nodata,
    ) as dst:
        if arr.ndim == 3:
            dst.write(arr)
        else:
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


def test_dynamic_layer_catalog_raster_only_project(tmp_path: Path) -> None:
    """Projects like real Zigui (rasters + prediction outputs, zero vectors, zero InSAR) expose accurate capabilities and overlays."""
    client, store = _make_client(tmp_path)
    store.create_project(name="秭归实测", project_id="proj_zigui_like", region="湖北", created_by="alice")
    pdir = store.project_dir("proj_zigui_like")

    # Input rasters
    _write_tif(pdir / "rasters" / "elevation.tif", np.linspace(120, 1800, 64 * 64, dtype=np.float32).reshape(64, 64))
    _write_tif(pdir / "rasters" / "slope.tif", np.linspace(0, 55, 64 * 64, dtype=np.float32).reshape(64, 64))
    _write_tif(pdir / "rasters" / "dist_to_fault.tif", np.linspace(100, 5000, 64 * 64, dtype=np.float32).reshape(64, 64))
    _write_tif(pdir / "rasters" / "lithology.tif", np.tile([1, 2, 3, 4], (64, 16)).astype(np.uint8), nodata=255)
    _write_tif(pdir / "rasters" / "land_use.tif", np.tile([1, 2, 3, 4], (64, 16)).astype(np.uint8), nodata=255)
    ls_mask = np.zeros((64, 64), dtype=np.uint8)
    ls_mask[10:15, 10:15] = 1
    ls_mask[40:44, 30:35] = 1
    _write_tif(pdir / "rasters" / "landslide_locations.tif", ls_mask, nodata=255)

    # Prediction outputs
    susc = np.tile([1, 2, 3, 4, 5], (64, 13))[:, :64].astype(np.uint8)
    _write_tif(pdir / "outputs" / "susceptibility_run" / "prediction" / "susceptibility_class.tif", susc, nodata=0)
    _write_tif(
        pdir / "outputs" / "susceptibility_run" / "prediction" / "susceptibility_class_mlp.tif",
        susc,
        nodata=0,
    )
    prob = np.linspace(0.02, 0.96, 64 * 64, dtype=np.float32).reshape(64, 64)
    _write_tif(pdir / "outputs" / "susceptibility_run" / "prediction" / "susceptibility_probability.tif", prob)

    r = client.get("/api/projects/proj_zigui_like/layers")
    assert r.status_code == 200
    data = r.json()
    caps = data["capabilities"]
    assert caps["has_insar_raster"] is False
    assert caps["has_insar_candidates"] is False
    assert caps["has_susceptibility"] is True
    assert caps["has_risk"] is False
    assert caps["vector_count"] == 0

    r_ids = [item["layer_id"] for item in data["raster_layers"]]
    for expected in (
        "susceptibility_class",
        "susceptibility_class_mlp",
        "susceptibility_probability",
        "elevation",
        "slope",
        "lithology",
        "land_use",
        "landslide_locations",
    ):
        assert expected in r_ids

    # 1. Probability overlay must use "probability" mode (NOT discrete susceptibility 1..5 where <0.5 disappears!)
    rp = client.get("/api/projects/proj_zigui_like/overlay/susceptibility_probability")
    assert rp.status_code == 200
    pmeta = rp.json()
    assert pmeta["mode"] == "probability"
    assert pmeta["overlay_v"] >= 3
    with Image.open(pmeta["png_path"]) as im:
        arr = np.array(im.convert("RGBA"))
        # >95% of pixels must be opaque (not lost to class rounding)
        assert float(np.mean(arr[:, :, 3] > 0)) > 0.95

    # 2. Landslide mask overlay must keep 0-pixels fully transparent and 1-pixels opaque
    rl = client.get("/api/projects/proj_zigui_like/overlay/landslide_locations")
    assert rl.status_code == 200
    lmeta = rl.json()
    assert lmeta["mode"] == "landslide_mask"
    with Image.open(lmeta["png_path"]) as im:
        arr = np.array(im.convert("RGBA"))
        opaque_ratio = float(np.mean(arr[:, :, 3] > 0))
        assert 0.005 < opaque_ratio < 0.10

    # 3. Categorical overlay produces Chinese labels
    rc = client.get("/api/projects/proj_zigui_like/overlay/land_use")
    assert rc.status_code == 200
    cmeta = rc.json()
    assert cmeta["mode"] == "categorical"
    labels = [it["label"] for it in cmeta["legend"]]
    assert "林地" in labels and "水体" in labels

    # 4. Dynamic pixel probe includes prediction + probability + categorical labels
    rs = client.get("/api/projects/proj_zigui_like/sample", params={"lon": 110.66, "lat": 30.91})
    assert rs.status_code == 200
    by_id = {s["id"]: s for s in rs.json()["samples"]}
    assert "susceptibility_class" in by_id
    assert "susceptibility_probability" in by_id and by_id["susceptibility_probability"]["display"].endswith("%")
    assert "land_use" in by_id and by_id["land_use"]["display"] in {"林地", "耕地/柑橘园", "建设用地", "水体"}
    assert "landslide_locations" in by_id

    # 5. quick-stats falls back to raster landslide patches AND does NOT emit a hijacking map event
    ev_before = client.get("/api/projects/proj_zigui_like/events?since=0").json()["events"]
    qs = client.post("/api/projects/proj_zigui_like/quick-stats", json={"geojson": None, "use_saved_roi": False})
    assert qs.status_code == 200
    qdata = qs.json()
    assert qdata["roi_label"] == "研究区全域"
    assert qdata["landslides"]["source"] == "raster_label"
    assert qdata["landslides"]["count"] == 2
    assert qdata["landslides"]["pixel_count"] == 45
    ev_after = client.get("/api/projects/proj_zigui_like/events?since=0").json()["events"]
    assert len(ev_after) == len(ev_before)


def test_full_insar_risk_rgb_and_custom_vectors(tmp_path: Path) -> None:
    """Full multi-modal project: InSAR grid downsampling, risk_run lookup, RGB overlay, and custom vector discovery."""
    client, store = _make_client(tmp_path)
    store.create_project(name="全要素监测区", project_id="proj_full", region="三峡", created_by="alice")
    pdir = store.project_dir("proj_full")

    # Large 900x900 InSAR grid -> must downsample cleanly <= 360px
    vel = np.linspace(-35.0, 6.0, 900 * 900, dtype=np.float32).reshape(900, 900)
    _write_tif(pdir / "rasters" / "insar_los_vel.tif", vel)

    # 3-band RGB optical raster
    rgb = np.stack(
        [
            np.full((64, 64), 180, dtype=np.uint8),
            np.full((64, 64), 120, dtype=np.uint8),
            np.full((64, 64), 90, dtype=np.uint8),
        ],
        axis=0,
    )
    _write_tif(pdir / "rasters" / "optical_rgb.tif", rgb, nodata=0)

    # Risk output in outputs/risk_run/risk_class.tif
    risk = np.full((64, 64), 5, dtype=np.int16)
    _write_tif(pdir / "outputs" / "risk_run" / "risk_class.tif", risk, nodata=0)

    # Custom vector layer (roads) + InSAR candidates output
    vdir = pdir / "vectors"
    vdir.mkdir(parents=True, exist_ok=True)
    (vdir / "roads.geojson").write_text(
        json.dumps(
            {
                "type": "FeatureCollection",
                "features": [
                    {
                        "type": "Feature",
                        "properties": {"name": "G348 沿江公路"},
                        "geometry": {"type": "LineString", "coordinates": [[110.5, 30.8], [110.8, 30.9]]},
                    }
                ],
            }
        ),
        encoding="utf-8",
    )
    odir = pdir / "outputs"
    odir.mkdir(parents=True, exist_ok=True)
    (odir / "insar_candidates.geojson").write_text(
        json.dumps(
            {
                "type": "FeatureCollection",
                "features": [
                    {
                        "type": "Feature",
                        "properties": {
                            "candidate_id": "CAND-01",
                            "peak_vel_mm_yr": -31.2,
                            "bbox_wgs84": [110.60, 30.88, 110.64, 30.92],
                        },
                        "geometry": {
                            "type": "Polygon",
                            "coordinates": [[[110.60, 30.88], [110.64, 30.88], [110.64, 30.92], [110.60, 30.92], [110.60, 30.88]]],
                        },
                    }
                ],
            }
        ),
        encoding="utf-8",
    )

    layers = client.get("/api/projects/proj_full/layers").json()
    assert layers["capabilities"]["has_insar_raster"] is True
    assert layers["capabilities"]["has_insar_candidates"] is True
    assert layers["capabilities"]["has_risk"] is True
    vec_ids = [v["layer_id"] for v in layers["vector_layers"]]
    assert "roads" in vec_ids and "output:insar_candidates" in vec_ids

    # risk_class overlay found from outputs/risk_run/risk_class.tif
    rr = client.get("/api/projects/proj_full/overlay/risk_class")
    assert rr.status_code == 200
    assert rr.json()["mode"] == "risk"

    # optical_rgb rendered as true-color RGB
    ro = client.get("/api/projects/proj_full/overlay/optical_rgb")
    assert ro.status_code == 200
    assert ro.json()["mode"] == "rgb"

    # InSAR grid downsampled cleanly to <=360px
    ig = client.get("/api/projects/proj_full/insar-grid")
    assert ig.status_code == 200
    gdata = ig.json()
    assert max(gdata["width"], gdata["height"]) <= 360
    assert len(gdata["values"]) == gdata["width"] * gdata["height"]

    # Sample finds outputs/risk_run/risk_class.tif + insar_los_vel
    rs = client.get("/api/projects/proj_full/sample", params={"lon": 110.66, "lat": 30.91}).json()
    by_id = {s["id"]: s for s in rs["samples"]}
    assert by_id["risk_class"]["display"] == "极高风险"
    assert "insar_los_vel" in by_id and "mm/yr" in by_id["insar_los_vel"]["display"]
