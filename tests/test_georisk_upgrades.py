from __future__ import annotations

import io
import zipfile
from pathlib import Path

import pytest
import shapefile
from docx import Document
from PIL import Image, ImageDraw, ImageFont

from georisk_core.config import GeoRiskSettings
from georisk_core.demo_data import generate_zigui_demo
from georisk_core.insar_detect import InSARLandslideEngine
from georisk_core.kb.parser import parse_document
from georisk_core.project_store import ProjectStore
from georisk_core.risk_wrapper import RiskAssessmentWrapper
from georisk_core.spatial_stats import SpatialStatsEngine
from georisk_core.vector_io import parse_uploaded_vector


def _make_settings(tmp_path: Path) -> GeoRiskSettings:
    data_root = tmp_path / "data"
    return GeoRiskSettings(
        repo_root=Path(__file__).resolve().parent.parent,
        data_root=data_root,
        projects_root=data_root / "projects",
        kb_root=data_root / "kb",
        kb_db_path=data_root / "kb_index.sqlite3",
        default_project="demo_zigui",
        tile_host="127.0.0.1",
        tile_port=18765,
        docling_url=None,
        vlm_api_key=None,
        vlm_base_url=None,
        vlm_model="qwen-vl-max",
    )


def test_module2_shapefile_zip_kml_kmz_and_custom_joint_stats(tmp_path: Path) -> None:
    # 1. Build a real Shapefile in EPSG:3857 (Web Mercator) with Chinese attributes + .prj + .cpg
    shp_dir = tmp_path / "shp_src"
    shp_dir.mkdir()
    shp_base = shp_dir / "custom_roads"
    w = shapefile.Writer(str(shp_base), shapeType=shapefile.POLYLINE, encoding="utf-8")
    w.field("name", "C", 40)
    w.field("grade", "C", 20)
    # Approx Zigui (110.72E, 30.88N) -> (110.80E, 30.92N) in EPSG:3857
    w.line([[[12325300.0, 3617200.0], [12334200.0, 3622400.0]]])
    w.record("秭归沿江国道", "二级公路")
    w.close()
    (shp_dir / "custom_roads.cpg").write_text("UTF-8", encoding="ascii")
    (shp_dir / "custom_roads.prj").write_text(
        'PROJCS["WGS 84 / Pseudo-Mercator",GEOGCS["WGS 84",DATUM["WGS_1984",'
        'SPHEROID["WGS 84",6378137,298.257223563]],PRIMEM["Greenwich",0],'
        'UNIT["degree",0.0174532925199433]],PROJECTION["Mercator_1SP"],'
        'PARAMETER["central_meridian",0],PARAMETER["scale_factor",1],'
        'PARAMETER["false_easting",0],PARAMETER["false_northing",0],UNIT["metre",1],'
        'AUTHORITY["EPSG","3857"]]',
        encoding="utf-8",
    )
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w") as zf:
        for f in shp_dir.iterdir():
            zf.write(f, arcname=f.name)
    fc, vmeta = parse_uploaded_vector(buf.getvalue(), filename="custom_roads.zip")
    assert vmeta["source_format"] == "shapefile_zip"
    assert vmeta["reprojected_to_wgs84"] is True
    assert len(fc["features"]) == 1
    assert fc["features"][0]["properties"]["name"] == "秭归沿江国道"
    lon0, lat0 = fc["features"][0]["geometry"]["coordinates"][0]
    assert 110.0 < lon0 < 112.0 and 30.0 < lat0 < 32.0

    # 2. KML & KMZ parsing
    kml_xml = """<?xml version="1.0" encoding="UTF-8"?>
    <kml xmlns="http://www.opengis.net/kml/2.2">
      <Document>
        <Placemark>
          <name>重点居民点A</name>
          <ExtendedData><Data name="pop"><value>320</value></Data></ExtendedData>
          <Point><coordinates>110.75,30.90,250</coordinates></Point>
        </Placemark>
      </Document>
    </kml>""".encode("utf-8")
    fc_kml, km = parse_uploaded_vector(kml_xml, filename="villages.kml")
    assert km["source_format"] == "kml"
    assert fc_kml["features"][0]["properties"]["name"] == "重点居民点A"
    assert fc_kml["features"][0]["properties"]["pop"] == "320"
    assert fc_kml["features"][0]["geometry"]["coordinates"] == [110.75, 30.9]

    kmz_buf = io.BytesIO()
    with zipfile.ZipFile(kmz_buf, "w") as zf:
        zf.writestr("doc.kml", kml_xml)
    fc_kmz, kmz_m = parse_uploaded_vector(kmz_buf.getvalue(), filename="villages.kmz")
    assert kmz_m["source_format"] == "kmz"
    assert len(fc_kmz["features"]) == 1

    # 3. Upload SHP.zip into demo project & run custom compound conditions + cross_tab + buffer analysis
    cfg = _make_settings(tmp_path)
    generate_zigui_demo(cfg, force=True)
    store = ProjectStore(cfg)
    up = store.save_uploaded_layer("demo_zigui", category="vector", layer_id="roads", raw_bytes=buf.getvalue(), filename="custom_roads.zip")
    assert up["ok"] is True
    assert up["reprojected_to_wgs84"] is True

    stats = SpatialStatsEngine(store)
    res = stats.joint_stats(
        "demo_zigui",
        raster_layers=["slope", "land_use", "lithology"],
        vector_layers=["roads"],
        conditions=[
            {"layer": "slope", "op": ">=", "value": 20},
            {"layer": "land_use", "op": "in", "value": [2, 3]},
        ],
        cross_tab_layers=["land_use", "lithology"],
        buffer_vector_layer="roads",
        buffer_m=600.0,
    )
    assert res["custom_conditions_overlay"] is not None
    assert len(res["custom_conditions_overlay"]["rules"]) == 2
    assert res["cross_tab"] is not None and len(res["cross_tab"]["rows"]) > 0
    assert "roads" in res["vector_overlays"] and res["vector_overlays"]["roads"]["total_length_km"] > 0
    assert res["buffer_analysis"] is not None and res["buffer_analysis"]["buffer_area_in_roi_km2"] > 0


def test_module3_risk_assessment_brief_custom_outline_and_pdf(tmp_path: Path) -> None:
    cfg = _make_settings(tmp_path)
    generate_zigui_demo(cfg, force=True)
    store = ProjectStore(cfg)
    risk = RiskAssessmentWrapper(store)

    # 1. Run susceptibility + regional risk (Hazard x Vulnerability)
    susc = risk.run_susceptibility("demo_zigui", n_estimators=40)
    assert susc["status"] == "success"

    r_res = risk.run_risk_assessment("demo_zigui", scenario="rain_50yr")
    assert r_res["status"] == "success"
    assert len(r_res["class_stats"]) == 5
    assert abs(sum(c["ratio_pct"] for c in r_res["class_stats"]) - 100.0) < 0.2
    assert len(r_res["township_risk_stats"]) == 4
    assert Path(r_res["outputs"]["risk_class_tif"]).is_file()
    assert Path(r_res["overlay"]["png_path"]).is_file()

    # 2. Generate township risk brief + PDF export
    brief = risk.generate_risk_brief("demo_zigui", export_pdf=True)
    assert Path(brief["report_path"]).is_file()
    assert brief.get("risk_assessment_appended") is True
    assert Path(brief["pdf_path"]).is_file()
    assert Path(brief["pdf_path"]).read_bytes()[:5] == b"%PDF-"

    # 3. Custom outline report + PDF export
    custom = risk.generate_report(
        "demo_zigui",
        outline_sections=["研究区背景与数据", "易发性建模精度", "50年一遇暴雨风险与乡镇排序", "综合防治建议"],
        custom_notes="面向客户现场演示定制精简版",
        export_pdf=True,
    )
    assert custom["custom_outline"] is True
    doc = Document(custom["report_path"])
    full_txt = "\n".join(p.text for p in doc.paragraphs)
    assert "50年一遇暴雨风险与乡镇排序" in full_txt
    assert "面向客户现场演示定制精简版" in full_txt
    assert Path(custom["pdf_path"]).read_bytes()[:5] == b"%PDF-"


def test_module4_insar_timeseries_and_csv_override(tmp_path: Path) -> None:
    cfg = _make_settings(tmp_path)
    generate_zigui_demo(cfg, force=True)
    store = ProjectStore(cfg)
    insar = InSARLandslideEngine(cfg, store)

    det = insar.detect_anomalies("demo_zigui")
    assert det["candidate_count"] >= 1
    cid = det["candidates"][0]["candidate_id"]

    # Reconstructed demo time series
    ts = insar.get_candidate_timeseries("demo_zigui", cid)
    assert ts["epochs"] == 18
    assert ts["stage_code"] in {"accelerating", "steady_creep", "stabilizing"}
    assert ts["rainfall_correlation_r"] is not None

    # Real CSV override
    csv_path = cfg.projects_root / "demo_zigui" / "rasters" / "insar_timeseries.csv"
    csv_path.write_text(
        "candidate_id,date,los_disp_mm,rainfall_mm\n"
        f"{cid},2025-01-01,0.0,20\n"
        f"{cid},2025-02-01,-4.0,30\n"
        f"{cid},2025-03-01,-8.5,55\n"
        f"{cid},2025-04-01,-16.0,110\n"
        f"{cid},2025-05-01,-30.5,210\n"
        f"{cid},2025-06-01,-52.0,280\n",
        encoding="utf-8",
    )
    ts_real = insar.get_candidate_timeseries("demo_zigui", cid)
    assert ts_real["is_synthetic"] is False
    assert ts_real["source_mode"] == "csv:insar_timeseries.csv"
    assert ts_real["epochs"] == 6
    assert ts_real["total_displacement_mm"] == -52.0
    assert ts_real["stage_code"] == "accelerating"


def test_module1_scanned_pdf_local_ocr(tmp_path: Path) -> None:
    # Create an image-only PDF (zero embedded text) to force local Tesseract OCR fallback
    img = Image.new("RGB", (900, 260), (255, 255, 255))
    draw = ImageDraw.Draw(img)
    try:
        font = ImageFont.truetype("/System/Library/Fonts/Helvetica.ttc", 42)
    except Exception:
        font = ImageFont.load_default()
    draw.text((40, 60), "GEORISK STANDARD T/CAGHP 038-2018", fill=(0, 0, 0), font=font)
    draw.text((40, 140), "LANDSLIDE SAFETY FACTOR FS >= 1.15", fill=(0, 0, 0), font=font)
    pdf_path = tmp_path / "scanned_standard.pdf"
    img.save(pdf_path, "PDF", resolution=150.0)

    res = parse_document(pdf_path)
    assert res.status == "ready"
    assert "tesseract_ocr" in res.parser_used
    full_txt = "\n".join(c.text for c in res.chunks).upper()
    assert "GEORISK" in full_txt and "1.15" in full_txt
