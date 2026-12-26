from __future__ import annotations

import json
from pathlib import Path

import openpyxl
import pandas as pd
import pytest

from georisk_core.config import GeoRiskSettings
from georisk_core.data_analysis import DataAnalysisService
from georisk_core.project_store import ProjectStore


@pytest.fixture
def analysis_env(tmp_path: Path) -> tuple[DataAnalysisService, Path, Path]:
    data_root = tmp_path / "data"
    pdir = data_root / "projects" / "demo_test"
    (pdir / "outputs" / "chat_uploads").mkdir(parents=True, exist_ok=True)
    (pdir / "vectors").mkdir(parents=True, exist_ok=True)
    (pdir / "project.json").write_text(json.dumps({"id": "demo_test", "name": "测试研究区"}), encoding="utf-8")

    # Monitoring timeseries CSV: rainfall + 2 displacement points + water level
    csv_path = pdir / "outputs" / "chat_uploads" / "monitoring_2024.csv"
    dates = pd.date_range("2024-05-01", periods=30, freq="D")
    rows = []
    cum_a = 0.0
    cum_b = 0.0
    for i, d in enumerate(dates):
        rain = 85.0 if i in (8, 9, 18, 19) else (12.0 if i % 4 == 0 else 2.0)
        cum_a -= 0.8 + rain * 0.12
        cum_b -= 0.4 + rain * 0.05
        water = 148.0 + (i * 0.25 if i < 15 else (30 - i) * 0.25)
        zone = "前缘强变形带" if i % 2 == 0 else "中后缘蠕滑带"
        rows.append({
            "date": d.strftime("%Y-%m-%d"),
            "zone": zone,
            "rainfall_mm": round(rain, 1),
            "disp_p1_mm": round(cum_a, 2),
            "disp_p2_mm": round(cum_b, 2),
            "water_level_m": round(water, 2),
            "slope_deg": round(22.0 + (i % 7) * 2.8, 1),
        })
    # Inject a deliberate anomaly on day 25
    rows[24]["rainfall_mm"] = 260.0
    pd.DataFrame(rows).to_csv(csv_path, index=False, encoding="utf-8-sig")

    # Excel workbook for xlsx test
    xlsx_path = pdir / "outputs" / "chat_uploads" / "hazard_inventory.xlsx"
    wb = openpyxl.Workbook()
    ws = wb.active
    ws.title = "台账"
    ws.append(["id", "township", "lithology", "slope_deg", "vel_mm_yr", "risk_level"])
    sample_data = [
        ("HP-01", "归州镇", "砂泥岩互层", 31.2, -45.5, "极高"),
        ("HP-02", "归州镇", "砂泥岩互层", 28.4, -36.2, "高"),
        ("HP-03", "归州镇", "灰岩", 18.5, -6.4, "低"),
        ("HP-04", "茅坪镇", "泥岩", 34.0, -52.1, "极高"),
        ("HP-05", "茅坪镇", "泥岩", 26.8, -28.0, "高"),
        ("HP-06", "茅坪镇", "灰岩", 14.2, -3.1, "低"),
        ("HP-07", "沙镇溪", "砂泥岩互层", 29.5, -39.4, "高"),
        ("HP-08", "沙镇溪", "泥岩", 36.1, -61.8, "极高"),
        ("HP-09", "沙镇溪", "灰岩", 16.0, -5.2, "低"),
        ("HP-10", "屈原镇", "砂泥岩互层", 24.0, -19.5, "中"),
    ]
    for r in sample_data:
        ws.append(list(r))
    wb.save(xlsx_path)

    settings = GeoRiskSettings(
        repo_root=Path(__file__).resolve().parent.parent,
        data_root=data_root,
        projects_root=data_root / "projects",
        kb_root=data_root / "kb",
        kb_db_path=data_root / "kb_index.sqlite3",
        default_project="demo_test",
        tile_host="127.0.0.1",
        tile_port=18765,
        docling_url=None,
        vlm_api_key=None,
        vlm_base_url=None,
        vlm_model="qwen-vl-max",
    )
    store = ProjectStore(settings)
    svc = DataAnalysisService(settings, store)
    return svc, csv_path, xlsx_path


def test_profile_and_list_sources(analysis_env):
    svc, csv_path, xlsx_path = analysis_env
    sources = svc.list_sources(project_id="demo_test")
    names = [u["filename"] for u in sources["uploaded_data_files"]]
    assert "monitoring_2024.csv" in names
    assert "hazard_inventory.xlsx" in names

    prof = svc.profile(str(csv_path), project_id="demo_test")
    assert prof["ok"] is True
    assert prof["row_count"] == 30
    assert "date" in prof["datetime_columns"]
    assert "rainfall_mm" in prof["numeric_columns"]
    assert "zone" in prof["categorical_columns"]
    assert len(prof["suggested_analyses"]) >= 2

    xprof = svc.profile("hazard_inventory.xlsx", project_id="demo_test")
    assert xprof["ok"] is True
    assert xprof["row_count"] == 10
    assert xprof["source"]["active_sheet"] == "台账"


def test_timeseries_dual_axis_and_anomalies(analysis_env):
    svc, csv_path, _ = analysis_env
    ts = svc.analyze(
        str(csv_path),
        "timeseries",
        project_id="demo_test",
        time_col="date",
        value_cols="disp_p1_mm,disp_p2_mm",
        secondary_cols="rainfall_mm",
    )
    assert ts["ok"] is True
    assert len(ts["labels"]) == 30
    assert len(ts["series"]) == 2
    assert len(ts["secondary_series"]) == 1
    assert ts["secondary_series"][0]["name"] == "rainfall_mm"
    assert ts["summary"]["disp_p1_mm"]["delta"] < 0
    assert ts["summary"]["rainfall_mm"]["max"] == 260.0

    anom = svc.analyze(
        str(csv_path),
        "anomalies",
        project_id="demo_test",
        value_col="rainfall_mm",
        method="iqr",
    )
    assert anom["ok"] is True
    assert anom["anomaly_count"] >= 1
    assert anom["anomalies"][0]["rainfall_mm"] == 260.0


def test_groupby_correlation_regression_distribution_query(analysis_env):
    svc, _, xlsx_path = analysis_env

    gb = svc.analyze(
        str(xlsx_path),
        "group_by",
        project_id="demo_test",
        group_by="township,risk_level",
        metrics="vel_mm_yr:mean,slope_deg:mean",
    )
    assert gb["ok"] is True
    assert "pivot_chart" in gb
    assert len(gb["pivot_chart"]["labels"]) == 4

    corr = svc.analyze(str(xlsx_path), "correlation", project_id="demo_test")
    assert corr["ok"] is True
    assert len(corr["labels"]) == 2
    assert corr["top_pairs"][0]["r"] < -0.9  # Steeper slope => more negative vel

    reg = svc.analyze(
        str(xlsx_path),
        "regression",
        project_id="demo_test",
        x_col="slope_deg",
        y_col="vel_mm_yr",
        group_col="lithology",
    )
    assert reg["ok"] is True
    assert reg["regression"]["r2"] > 0.85
    assert len(reg["fit_line"]) == 2
    assert len(reg["points"]) == 10

    dist_grp = svc.analyze(
        str(xlsx_path),
        "distribution",
        project_id="demo_test",
        value_col="vel_mm_yr",
        group_col="lithology",
    )
    assert dist_grp["ok"] is True
    assert len(dist_grp["groups"]) == 3

    dist_hist = svc.analyze(
        str(xlsx_path),
        "distribution",
        project_id="demo_test",
        value_col="slope_deg",
        bins=5,
    )
    assert len(dist_hist["histogram"]) == 5

    q = svc.analyze(
        str(xlsx_path),
        "query",
        project_id="demo_test",
        filters_json=json.dumps([{"col": "slope_deg", "op": ">=", "value": 28}]),
        sort_by="vel_mm_yr",
        descending=False,
    )
    assert q["filtered_rows"] == 5
    assert q["rows"][0]["id"] == "HP-08"


def test_sandbox_blocks_outside_data_root(analysis_env):
    svc, _, _ = analysis_env
    with pytest.raises(ValueError):
        svc.profile("/etc/hosts", project_id="demo_test")
