from __future__ import annotations

import asyncio
import json
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from georisk_core.config import GeoRiskSettings
from georisk_core.demo_data import generate_zigui_demo
from georisk_core.insar_detect import InSARLandslideEngine
from georisk_core.kb import KBService
from georisk_core.mcp_server import mcp
from georisk_core.project_store import ProjectStore
from georisk_core.risk_wrapper import RiskAssessmentWrapper
from georisk_core.spatial_stats import SpatialStatsEngine
from georisk_core.tile_server import create_app


@pytest.fixture(scope="module")
def demo_settings(tmp_path_factory: pytest.TempPathFactory) -> GeoRiskSettings:
    tmp = tmp_path_factory.mktemp("georisk_v010")
    cfg = GeoRiskSettings(
        repo_root=Path(__file__).resolve().parent.parent,
        data_root=tmp / "data",
        projects_root=tmp / "data" / "projects",
        kb_root=tmp / "data" / "kb",
        kb_db_path=tmp / "data" / "kb_index.sqlite3",
        default_project="demo_zigui",
        tile_host="127.0.0.1",
        tile_port=18765,
        docling_url=None,
        vlm_api_key=None,
        vlm_base_url=None,
        vlm_model="qwen-vl-max",
    )
    res = generate_zigui_demo(cfg, force=True)
    assert res["status"] == "created"
    return cfg


def test_m1_syfo_style_kb_list_ls_search_read(demo_settings: GeoRiskSettings) -> None:
    kb = KBService(demo_settings)
    libs = kb.kb_list()["libraries"]
    ids = {item["kb_id"] for item in libs}
    assert ids == {"standards", "projects", "general"}
    assert all(item["ready_docs"] >= 1 for item in libs)

    # ls directory
    listing = kb.kb_ls("standards")
    assert any(f["name"] == "滑坡防治与风险评价" for f in listing["folders"])

    # Exact literal standard code search
    hit_std = kb.kb_search("standards", "T/CAGHP 038-2018")
    assert hit_std["returned_count"] >= 1
    top = hit_std["hits"][0]
    assert "T_CAGHP_038-2018" in top["filename"]

    # Chinese jieba + project DOCX table content search
    hit_proj = kb.kb_search("projects", "ZG-2025-008 归州镇")
    assert hit_proj["returned_count"] >= 1
    doc_id = hit_proj["hits"][0]["doc_id"]

    # Read full original text
    read_out = kb.kb_read(doc_id, max_chars=20000)
    assert "ZG-2025-008" in read_out["content"]
    assert "库水位骤降" in read_out["content"]


def test_m2_spatial_joint_stats(demo_settings: GeoRiskSettings) -> None:
    store = ProjectStore(demo_settings)
    engine = SpatialStatsEngine(store)
    layers = engine.list_layers("demo_zigui")
    raster_ids = {r["layer_id"] for r in layers["rasters"]}
    assert {"elevation", "slope", "dist_to_fault", "lithology", "insar_los_vel"}.issubset(raster_ids)

    # Admin township joint spatial stats
    stats = engine.joint_stats("demo_zigui", admin_name="归州镇", slope_threshold_deg=20.0, fault_buffer_m=1500.0)
    assert stats["roi_area_km2"] > 0
    assert "slope" in stats["raster_stats"]
    assert "lithology_distribution" in stats["raster_stats"]
    assert stats["joint_overlay"]["steep_area_km2"] >= 0
    assert stats["landslides"]["count"] >= 0


def test_m3_m4_end_to_end_susceptibility_insar_review_and_word_report(demo_settings: GeoRiskSettings) -> None:
    store = ProjectStore(demo_settings)
    insar = InSARLandslideEngine(demo_settings, store)
    risk = RiskAssessmentWrapper(store)

    # M4: InSAR anomaly detection + chip screening + expert review
    det = insar.detect_anomalies("demo_zigui", vel_threshold_mm_yr=15.0, min_coherence=0.35, min_slope_deg=10.0)
    assert det["candidate_count"] >= 3
    first_id = det["candidates"][0]["candidate_id"]

    screened = insar.vlm_screen_candidates("demo_zigui", candidate_ids=[first_id])
    assert screened["mode"] == "heuristic_fallback"
    assert screened["screened_count"] == 1
    assert screened["human_review_required"] is True

    rev = insar.submit_review("demo_zigui", candidate_id=first_id, decision="confirmed", notes="后缘裂缝清晰，确认隐患")
    assert rev["confirmed_total"] == 1

    # M3: Prepare + run real landslide_ai_agent workflow + generate Word report with confirmed InSAR list
    prep = risk.prepare_dataset("demo_zigui")
    assert prep["ready_for_modeling"] is True

    run_res = risk.run_susceptibility("demo_zigui", model_name="random_forest", n_estimators=40)
    assert run_res["status"] == "success"
    assert run_res["overlay"] is not None
    assert Path(run_res["overlay"]["png_path"]).is_file()

    rep = risk.generate_report("demo_zigui", include_confirmed_insar=True)
    assert rep["status"] == "success"
    assert Path(rep["report_path"]).is_file()
    assert rep["confirmed_insar_landslides_appended"] == 1


def test_spatial_http_api_and_mcp_tool_registry(demo_settings: GeoRiskSettings) -> None:
    app = create_app(demo_settings)
    client = TestClient(app)

    assert client.get("/api/health").status_code == 200
    assert client.get("/api/projects/demo_zigui/layers").status_code == 200
    assert client.get("/api/projects/demo_zigui/overlay/elevation.png").status_code == 200
    assert client.get("/api/kb/libraries").status_code == 200

    # Verify MCP server exposes all expected tools
    tools = asyncio.run(mcp.list_tools())
    names = {t.name for t in tools}
    expected = {
        "kb_list",
        "kb_ls",
        "kb_search",
        "kb_read",
        "kb_ingest",
        "gis_list_projects",
        "gis_list_layers",
        "gis_joint_stats",
        "risk_prepare_dataset",
        "risk_run_susceptibility",
        "risk_publish_map_layer",
        "risk_generate_report",
        "insar_detect_anomalies",
        "landslide_vlm_screen",
        "landslide_submit_review",
        "map_sync_viewport",
        "map_get_roi",
        "artifact_declare",
        "artifact_revise",
        "artifact_list",
        "artifact_read",
    }
    assert expected.issubset(names), f"Missing MCP tools: {expected - names}"


def test_project_creation_layer_upload_and_kb_delete(demo_settings: GeoRiskSettings) -> None:
    import base64

    app = create_app(demo_settings)
    client = TestClient(app)

    # 1. Create blank study area project
    cr = client.post(
        "/api/projects",
        json={"name": "巴东测试研究区", "project_id": "proj_badong_qa", "region": "湖北巴东"},
        headers={"x-georisk-user": "yusong", "x-georisk-role": "admin"},
    )
    assert cr.status_code == 200
    assert cr.json()["project"]["created_by"] == "yusong"

    inv0 = client.get("/api/projects/proj_badong_qa/inventory").json()
    assert len(inv0["rasters"]) == 0
    assert any(r["id"] == "spatial_stats" and not r["ready"] for r in inv0["readiness"])

    # 2. Upload real GeoTIFF + GeoJSON into the new project
    sample_tif = (demo_settings.projects_root / "demo_zigui" / "rasters" / "elevation.tif").read_bytes()
    sample_slope = (demo_settings.projects_root / "demo_zigui" / "rasters" / "slope.tif").read_bytes()
    sample_vec = (demo_settings.projects_root / "demo_zigui" / "vectors" / "landslides.geojson").read_bytes()

    up1 = client.post("/api/projects/proj_badong_qa/upload-layer?category=raster&layer_id=elevation", content=sample_tif)
    assert up1.status_code == 200 and up1.json()["width"] > 0
    up2 = client.post("/api/projects/proj_badong_qa/upload-layer?category=raster&layer_id=slope", content=sample_slope)
    assert up2.status_code == 200
    up3 = client.post("/api/projects/proj_badong_qa/upload-layer?category=vector&layer_id=landslides", content=sample_vec)
    assert up3.status_code == 200 and up3.json()["feature_count"] > 0

    inv1 = client.get("/api/projects/proj_badong_qa/inventory").json()
    assert len(inv1["rasters"]) == 2
    assert len(inv1["vectors"]) == 1
    assert any(r["id"] == "spatial_stats" and r["ready"] for r in inv1["readiness"])
    assert inv1["project"]["bounds"] is not None

    # 3. Active project binding & delete layer / project
    assert client.post("/api/projects/active", json={"project_id": "proj_badong_qa"}).status_code == 200
    assert client.delete("/api/projects/proj_badong_qa/layers/vector/landslides").status_code == 200
    assert client.delete(
        "/api/projects/proj_badong_qa",
        headers={"x-georisk-user": "yusong", "x-georisk-role": "admin"},
    ).status_code == 200

    # 4. KB upload + delete round-trip
    up_kb = client.post(
        "/api/kb/upload",
        json={
            "kb_id": "projects",
            "filename": "qa_temp_note.md",
            "content_base64": base64.b64encode("# 临时测试\n巴东滑坡安全系数".encode("utf-8")).decode("ascii"),
        },
    )
    assert up_kb.status_code == 200
    doc_id = up_kb.json()["document"]["doc_id"]
    assert client.delete(f"/api/kb/documents/{doc_id}").status_code == 200


def test_syfo_style_artifacts_declare_revise_search_pagination_and_preview(demo_settings: GeoRiskSettings) -> None:
    store = ProjectStore(demo_settings)
    risk = RiskAssessmentWrapper(store)
    risk.run_susceptibility("demo_zigui", model_name="random_forest", n_estimators=20)
    risk.generate_report("demo_zigui", include_confirmed_insar=False)

    app = create_app(demo_settings)
    client = TestClient(app)

    # 1. Clean empty state (base raster overlays must NOT leak into deliverables)
    d0 = client.get("/api/projects/demo_zigui/artifacts").json()
    assert d0["total"] == 0 and d0["items"] == []

    # 2. Declare Markdown document artifact v1 anchored to a session
    c1 = client.post(
        "/api/projects/demo_zigui/artifacts",
        json={
            "title": "茅坪镇滑坡隐患排查简报",
            "kind": "document",
            "content_text": "# 茅坪镇排查简报\n\n高危区面积 1.24 km²。",
            "note": "初稿生成",
            "session_id": "session-maoping-01",
            "session_title": "帮我分析茅坪镇滑坡风险",
        },
        headers={"x-georisk-user": "yusong", "x-georisk-role": "admin"},
    )
    assert c1.status_code == 200
    art1 = c1.json()["artifact"]
    aid1 = art1["artifact_id"]
    assert art1["current_version"] == 1 and art1["created_by"] == "yusong"
    assert art1["session_id"] == "session-maoping-01"

    # 3. Same-object revise -> v2 (keeps v1 immutable)
    r2 = client.post(
        f"/api/projects/demo_zigui/artifacts/{aid1}/revise",
        json={
            "content_text": "# 茅坪镇排查简报（修订版）\n\n补充强降雨工况监测建议。",
            "note": "补充强降雨工况建议",
        },
        headers={"x-georisk-user": "chao", "x-georisk-role": "user"},
    )
    assert r2.status_code == 200 and r2.json()["version"]["version"] == 2

    p_v1 = client.get(f"/api/projects/demo_zigui/artifacts/{aid1}/v1/preview").json()
    p_v2 = client.get(f"/api/projects/demo_zigui/artifacts/{aid1}/v2/preview").json()
    assert p_v1["preview_type"] == "markdown" and "1.24 km²" in p_v1["content"]
    assert p_v2["preview_type"] == "markdown" and "强降雨工况" in p_v2["content"]

    # 4. Declare Word report snapshot as independent artifact
    c2 = client.post(
        "/api/projects/demo_zigui/artifacts",
        json={"title": "秭归示范区易发性评价报告", "source_key": "report_docx", "note": "全区五折验证报告"},
        headers={"x-georisk-user": "chao", "x-georisk-role": "user"},
    )
    assert c2.status_code == 200
    aid2 = c2.json()["artifact"]["artifact_id"]
    p_doc = client.get(f"/api/projects/demo_zigui/artifacts/{aid2}/v1/preview")
    assert p_doc.status_code == 200 and p_doc.json()["preview_type"] == "docx" and len(p_doc.json()["blocks"]) > 0
    dl_doc = client.get(f"/api/projects/demo_zigui/artifacts/{aid2}/v1/download")
    assert dl_doc.status_code == 200 and len(dl_doc.content) > 1000

    # 5. Search, filter by kind/author, and pagination
    q_res = client.get("/api/projects/demo_zigui/artifacts?q=茅坪镇").json()
    assert q_res["total"] == 1 and q_res["items"][0]["artifact_id"] == aid1
    k_res = client.get("/api/projects/demo_zigui/artifacts?kind=report").json()
    assert k_res["total"] == 1 and k_res["items"][0]["artifact_id"] == aid2
    pg_res = client.get("/api/projects/demo_zigui/artifacts?page=1&page_size=1").json()
    assert pg_res["total"] == 2 and pg_res["total_pages"] == 2 and len(pg_res["items"]) == 1

    # 6. Rename + delete v1 (keep v2) + delete whole artifact
    rn = client.patch(f"/api/projects/demo_zigui/artifacts/{aid1}", json={"title": "茅坪镇滑坡隐患专题简报"})
    assert rn.status_code == 200 and rn.json()["artifact"]["title"] == "茅坪镇滑坡隐患专题简报"
    del_v1 = client.delete(f"/api/projects/demo_zigui/artifacts/{aid1}/v1")
    assert del_v1.status_code == 200
    meta_after = client.get(f"/api/projects/demo_zigui/artifacts/{aid1}").json()["artifact"]
    assert len(meta_after["versions"]) == 1 and meta_after["versions"][0]["version"] == 2
    assert client.delete(f"/api/projects/demo_zigui/artifacts/{aid1}").status_code == 200
    assert client.delete(f"/api/projects/demo_zigui/artifacts/{aid2}").status_code == 200
    assert client.get("/api/projects/demo_zigui/artifacts").json()["total"] == 0


def test_postgresql_backend_end_to_end(tmp_path: Path) -> None:
    import os

    pg_url = os.environ.get("GEORISK_TEST_DATABASE_URL")
    if not pg_url:
        pytest.skip("GEORISK_TEST_DATABASE_URL not set")

    from georisk_core.db import reset_db_cache

    reset_db_cache()
    cfg = GeoRiskSettings(
        repo_root=Path(__file__).resolve().parent.parent,
        data_root=tmp_path / "data",
        projects_root=tmp_path / "data" / "projects",
        kb_root=tmp_path / "data" / "kb",
        kb_db_path=tmp_path / "data" / "kb_index.sqlite3",
        default_project="demo_zigui",
        tile_host="127.0.0.1",
        tile_port=18765,
        docling_url=None,
        vlm_api_key=None,
        vlm_base_url=None,
        vlm_model="qwen-vl-max",
        database_url=pg_url,
    )
    generate_zigui_demo(cfg, force=True)

    app = create_app(cfg)
    client = TestClient(app)

    # 1. Health reports PostgreSQL backend
    h = client.get("/api/health").json()
    assert h["database"]["backend"] == "postgresql"
    assert h["database"]["version"].startswith("16.")

    # 2. KB sync + GIN tsvector & literal search on PostgreSQL
    kb = KBService(cfg)
    libs = kb.kb_list()["libraries"]
    assert {item["kb_id"] for item in libs} == {"standards", "projects", "general"}
    hit_std = kb.kb_search("standards", "T/CAGHP 038-2018")
    assert hit_std["returned_count"] >= 1
    hit_cn = kb.kb_search("projects", "归州镇 库水位")
    assert hit_cn["returned_count"] >= 1
    doc_read = kb.kb_read(hit_cn["hits"][0]["doc_id"], max_chars=20000)
    assert "归州镇" in doc_read["content"]

    # 3. Projects + ROI + Map events in PostgreSQL
    cr = client.post(
        "/api/projects",
        json={"name": "PG集成测试区", "project_id": "proj_pg_qa", "region": "三峡库区"},
        headers={"x-georisk-user": "yusong", "x-georisk-role": "admin"},
    )
    assert cr.status_code == 200
    assert client.post("/api/projects/active", json={"project_id": "proj_pg_qa"}).status_code == 200
    assert client.get("/api/projects").json()["active_project"] == "proj_pg_qa"

    roi_geo = {"type": "Polygon", "coordinates": [[[110.5, 30.8], [110.6, 30.8], [110.6, 30.9], [110.5, 30.9], [110.5, 30.8]]]}
    assert client.post("/api/projects/demo_zigui/roi", json={"geojson": roi_geo}).status_code == 200
    assert client.get("/api/projects/demo_zigui/roi").json()["geojson"]["type"] == "Polygon"
    assert client.delete("/api/projects/demo_zigui/roi").status_code == 200
    assert client.get("/api/projects/demo_zigui/roi").json()["geojson"] is None

    # 4. InSAR review persistence in PostgreSQL
    store = ProjectStore(cfg)
    insar = InSARLandslideEngine(cfg, store)
    det = insar.detect_anomalies("demo_zigui", vel_threshold_mm_yr=15.0, min_coherence=0.35, min_slope_deg=10.0)
    cid = det["candidates"][0]["candidate_id"]
    rev = insar.submit_review("demo_zigui", candidate_id=cid, decision="confirmed", notes="PG复核确认")
    assert rev["confirmed_total"] >= 1

    # 5. Artifacts declare + revise + delete in PostgreSQL
    c1 = client.post(
        "/api/projects/demo_zigui/artifacts",
        json={"title": "PG 成果测试", "kind": "document", "content_text": "# v1\nPG存储", "note": "初稿"},
        headers={"x-georisk-user": "yusong", "x-georisk-role": "admin"},
    )
    assert c1.status_code == 200
    aid = c1.json()["artifact"]["artifact_id"]
    r2 = client.post(
        f"/api/projects/demo_zigui/artifacts/{aid}/revise",
        json={"content_text": "# v2\nPG修订", "note": "修订"},
        headers={"x-georisk-user": "yusong", "x-georisk-role": "admin"},
    )
    assert r2.status_code == 200 and r2.json()["version"]["version"] == 2
    assert client.delete(f"/api/projects/demo_zigui/artifacts/{aid}").status_code == 200
    assert client.delete(
        "/api/projects/proj_pg_qa",
        headers={"x-georisk-user": "yusong", "x-georisk-role": "admin"},
    ).status_code == 200
    reset_db_cache()
