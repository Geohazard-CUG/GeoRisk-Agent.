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
    }
    assert expected.issubset(names), f"Missing MCP tools: {expected - names}"
