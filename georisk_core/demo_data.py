from __future__ import annotations

import json
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

import numpy as np
import rasterio
from docx import Document
from rasterio.transform import from_bounds

from .config import GeoRiskSettings
from .kb import KBService


def _write_single_band(path: Path, arr: np.ndarray, transform, crs: str = "EPSG:4326", nodata: float | None = -9999.0) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    with rasterio.open(
        path,
        "w",
        driver="GTiff",
        height=arr.shape[0],
        width=arr.shape[1],
        count=1,
        dtype=arr.dtype,
        crs=crs,
        transform=transform,
        nodata=nodata,
    ) as dst:
        dst.write(arr, 1)


def _write_rgb(path: Path, rgb: np.ndarray, transform, crs: str = "EPSG:4326") -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    with rasterio.open(
        path,
        "w",
        driver="GTiff",
        height=rgb.shape[1],
        width=rgb.shape[2],
        count=3,
        dtype=np.uint8,
        crs=crs,
        transform=transform,
    ) as dst:
        dst.write(rgb)


def generate_zigui_demo(settings: GeoRiskSettings | None = None, *, force: bool = False) -> dict[str, Any]:
    """Generate a self-contained Zigui (秭归示范区) synthetic demo dataset + KB docs for v0.1.0."""
    cfg = settings or GeoRiskSettings.from_env()
    cfg.ensure_dirs()
    pdir = cfg.projects_root / "demo_zigui"
    if (pdir / "project.json").is_file() and not force:
        kb = KBService(cfg)
        kb.sync()
        return {"status": "exists", "project_dir": str(pdir)}

    rdir = pdir / "rasters"
    vdir = pdir / "vectors"
    odir = pdir / "outputs"
    for d in (rdir, vdir, odir):
        d.mkdir(parents=True, exist_ok=True)

    # Synthetic Zigui Yangtze valley extent: 110.66E - 110.86E, 30.82N - 30.98N
    minx, miny, maxx, maxy = 110.66, 30.82, 110.86, 30.98
    w, h = 140, 120
    transform = from_bounds(minx, miny, maxx, maxy, w, h)
    rng = np.random.default_rng(42)

    xs = np.linspace(0.0, 1.0, w)
    ys = np.linspace(0.0, 1.0, h)
    xx, yy = np.meshgrid(xs, ys)

    # Yangtze river valley running diagonally through center
    river_y = 0.52 + 0.14 * np.sin(xx * np.pi * 1.6)
    dist_river_norm = np.abs(yy - river_y)
    dist_to_river = (dist_river_norm * 14000.0).astype(np.float32)

    # Elevation rises sharply away from river valley (145m -> 1150m)
    ridge = 180.0 * np.sin(xx * 9.0) * np.cos(yy * 7.0)
    elevation = (155.0 + 1450.0 * np.power(dist_river_norm, 0.85) + ridge + rng.normal(0, 14, (h, w)))
    elevation = np.clip(elevation, 140.0, 1380.0).astype(np.float32)

    # Slope & aspect derived from elevation gradient
    gy, gx = np.gradient(elevation, 145.0, 135.0)
    slope = np.degrees(np.arctan(np.hypot(gx, gy))).astype(np.float32)
    slope = np.clip(slope * 2.2 + 5.0 + rng.normal(0, 1.8, (h, w)), 1.0, 58.0).astype(np.float32)
    aspect = ((np.degrees(np.arctan2(-gx, gy)) + 360.0) % 360.0).astype(np.float32)

    # Fault trace running NNE-SSW across western-central belt
    fault_x = 0.36 + 0.22 * yy
    dist_to_fault = (np.abs(xx - fault_x) * 18500.0).astype(np.float32)

    # Lithology (1:砂岩夹泥岩 2:灰岩 3:页岩软岩 4:第四系堆积)
    lithology = np.full((h, w), 2, dtype=np.int16)
    lithology[(dist_river_norm < 0.22)] = 1
    lithology[(xx > 0.25) & (xx < 0.62) & (yy > 0.28) & (yy < 0.76)] = 3
    lithology[(dist_river_norm < 0.06)] = 4

    # Land use (1:林地 2:耕地/柑橘园 3:建设用地 4:水体)
    land_use = np.full((h, w), 1, dtype=np.int16)
    land_use[dist_river_norm < 0.14] = 2
    land_use[(xx > 0.44) & (xx < 0.56) & (dist_river_norm < 0.09)] = 3
    land_use[dist_river_norm < 0.025] = 4

    # Rainfall, NDVI, TWI
    rainfall = (1180.0 + 260.0 * yy + 110.0 * xx + rng.normal(0, 18, (h, w))).astype(np.float32)
    ndvi = np.clip(0.74 - 0.35 * (land_use == 3) - 0.55 * (land_use == 4) - 0.15 * (land_use == 2) + rng.normal(0, 0.05, (h, w)), -0.1, 0.92).astype(np.float32)
    twi = np.clip(8.5 - 0.08 * slope - 0.0002 * dist_to_river + rng.normal(0, 0.6, (h, w)), 1.5, 14.0).astype(np.float32)

    # Synthetic landslide probability surface -> generate realistic binary label raster + GeoJSON points
    logit = (
        -0.6
        + 0.09 * (slope - 20.0)
        - 0.00018 * dist_to_fault
        - 0.00012 * dist_to_river
        + 1.1 * (lithology == 3)
        + 0.7 * (lithology == 1)
        + 0.45 * (land_use == 2)
    )
    prob = 1.0 / (1.0 + np.exp(-logit))
    # Guarantee positive landslide clusters distributed across all 5x5 spatial blocks
    landslide_raster = np.zeros((h, w), dtype=np.int16)
    ls_features = []
    scale_names = ["小型", "中型", "大型", "特大型"]
    ls_idx = 0
    for r in range(8, h - 8, 13):
        for c in range(8, w - 8, 15):
            local_p = float(prob[r, c])
            if local_p > 0.32 or rng.random() < max(0.35, local_p):
                ls_idx += 1
                rad = int(rng.integers(2, 4))
                landslide_raster[max(0, r - rad) : min(h, r + rad + 1), max(0, c - rad) : min(w, c + rad + 1)] = 1
                lon, lat = transform * (c + 0.5, r + 0.5)
                sc = scale_names[min(3, int(local_p * 4.0))]
                ls_features.append(
                    {
                        "type": "Feature",
                        "properties": {
                            "id": f"ZG-HP-{ls_idx:03d}",
                            "name": f"秭归示范滑坡点 #{ls_idx:02d}",
                            "scale": sc,
                            "slope_deg": round(float(slope[r, c]), 1),
                            "lithology_code": int(lithology[r, c]),
                            "status": "历史在册隐患点",
                        },
                        "geometry": {"type": "Point", "coordinates": [round(float(lon), 6), round(float(lat), 6)]},
                    }
                )

    # InSAR LOS deformation velocity (mm/yr) + coherence + 5 realistic active landslide deformation anomalies
    insar_vel = rng.normal(0.0, 3.2, (h, w)).astype(np.float32)
    insar_coh = np.clip(0.72 - 0.28 * (land_use == 4) + rng.normal(0, 0.08, (h, w)), 0.12, 0.96).astype(np.float32)
    anomaly_specs = [
        (34, 48, 5.5, -44.0),  # 强烈沉降靶区 1（新滩北侧斜坡）
        (68, 62, 4.8, -36.5),  # 靶区 2（茅坪库岸）
        (46, 88, 4.5, -28.0),  # 靶区 3（归州东坡）
        (86, 42, 4.2, -23.5),  # 靶区 4（沙镇溪南坡）
        (26, 102, 3.8, -19.5), # 靶区 5（郭家坝岸坡）
    ]
    rr_grid, cc_grid = np.ogrid[:h, :w]
    for cy, cx, radius, peak_v in anomaly_specs:
        d2 = ((rr_grid - cy) ** 2 + (cc_grid - cx) ** 2) / (radius ** 2)
        insar_vel += (peak_v * np.exp(-d2 * 1.35)).astype(np.float32)
        # Ensure high slope & coherence at active targets
        slope[d2 < 1.2] = np.maximum(slope[d2 < 1.2], 24.0)
        insar_coh[d2 < 1.2] = np.maximum(insar_coh[d2 < 1.2], 0.68)

    # Synthetic Optical RGB imagery (vegetated hills, river channel, bright bare-soil scarps on anomalies)
    r_ch = np.clip(58 + 0.06 * elevation + 35 * (land_use == 2) + 85 * (land_use == 3) - 35 * (land_use == 4), 20, 235)
    g_ch = np.clip(98 + 0.04 * elevation + 20 * (land_use == 1) + 45 * (land_use == 3) - 20 * (land_use == 4), 30, 235)
    b_ch = np.clip(55 + 0.03 * elevation + 65 * (land_use == 4) + 35 * (land_use == 3), 25, 220)
    for cy, cx, radius, _ in anomaly_specs:
        d2 = ((rr_grid - cy) ** 2 + (cc_grid - cx) ** 2) / (radius ** 2)
        scar = d2 < 0.7
        r_ch[scar] = np.clip(r_ch[scar] + 75, 0, 245)
        g_ch[scar] = np.clip(g_ch[scar] + 35, 0, 225)
        b_ch[scar] = np.clip(b_ch[scar] + 10, 0, 195)
    optical_rgb = np.stack([r_ch, g_ch, b_ch], axis=0).astype(np.uint8)

    # Write all rasters
    _write_single_band(rdir / "elevation.tif", elevation, transform)
    _write_single_band(rdir / "slope.tif", slope, transform)
    _write_single_band(rdir / "aspect.tif", aspect, transform)
    _write_single_band(rdir / "lithology.tif", lithology, transform, nodata=-9999)
    _write_single_band(rdir / "land_use.tif", land_use, transform, nodata=-9999)
    _write_single_band(rdir / "dist_to_fault.tif", dist_to_fault, transform)
    _write_single_band(rdir / "dist_to_river.tif", dist_to_river, transform)
    _write_single_band(rdir / "rainfall.tif", rainfall, transform)
    _write_single_band(rdir / "ndvi.tif", ndvi, transform)
    _write_single_band(rdir / "twi.tif", twi, transform)
    _write_single_band(rdir / "landslide_locations.tif", landslide_raster, transform, nodata=-9999)
    _write_single_band(rdir / "insar_los_vel.tif", insar_vel, transform)
    _write_single_band(rdir / "insar_coherence.tif", insar_coh, transform)
    _write_rgb(rdir / "optical_rgb.tif", optical_rgb, transform)

    # Write GeoJSON vectors (4 townships + historical landslides + fault trace)
    midx = (minx + maxx) / 2.0
    midy = (miny + maxy) / 2.0
    townships_fc = {
        "type": "FeatureCollection",
        "features": [
            {
                "type": "Feature",
                "properties": {"id": "TW-01", "name": "归州镇（示范区西北）", "population": 28400},
                "geometry": {"type": "Polygon", "coordinates": [[[minx, midy], [midx, midy], [midx, maxy], [minx, maxy], [minx, midy]]]},
            },
            {
                "type": "Feature",
                "properties": {"id": "TW-02", "name": "屈原镇（示范区东北）", "population": 21600},
                "geometry": {"type": "Polygon", "coordinates": [[[midx, midy], [maxx, midy], [maxx, maxy], [midx, maxy], [midx, midy]]]},
            },
            {
                "type": "Feature",
                "properties": {"id": "TW-03", "name": "沙镇溪镇（示范区西南）", "population": 19500},
                "geometry": {"type": "Polygon", "coordinates": [[[minx, miny], [midx, miny], [midx, midy], [minx, midy], [minx, miny]]]},
            },
            {
                "type": "Feature",
                "properties": {"id": "TW-04", "name": "茅坪镇（示范区东南）", "population": 42800},
                "geometry": {"type": "Polygon", "coordinates": [[[midx, miny], [maxx, miny], [maxx, midy], [midx, midy], [midx, miny]]]},
            },
        ],
    }
    (vdir / "townships.geojson").write_text(json.dumps(townships_fc, ensure_ascii=False, indent=2), encoding="utf-8")
    (vdir / "landslides.geojson").write_text(
        json.dumps({"type": "FeatureCollection", "features": ls_features}, ensure_ascii=False, indent=2),
        encoding="utf-8",
    )
    faults_fc = {
        "type": "FeatureCollection",
        "features": [
            {
                "type": "Feature",
                "properties": {"id": "FLT-01", "name": "仙女山-九畹溪分支断裂（示范）", "type": "逆断层"},
                "geometry": {
                    "type": "LineString",
                    "coordinates": [
                        [round(minx + 0.36 * (maxx - minx), 5), maxy],
                        [round(minx + 0.47 * (maxx - minx), 5), midy],
                        [round(minx + 0.58 * (maxx - minx), 5), miny],
                    ],
                },
            }
        ],
    }
    (vdir / "faults.geojson").write_text(json.dumps(faults_fc, ensure_ascii=False, indent=2), encoding="utf-8")

    # Project metadata
    project_meta = {
        "project_id": "demo_zigui",
        "name": "三峡库区秭归示范区（v0.1.0 合成演示数据）",
        "region": "湖北省宜昌市秭归县（合成样例）",
        "crs": "EPSG:4326",
        "center": [round((minx + maxx) / 2.0, 5), round((miny + maxy) / 2.0, 5)],
        "bounds_wgs84": [minx, miny, maxx, maxy],
        "landslide_count": len(ls_features),
        "is_synthetic_demo": True,
        "created_at": datetime.now(timezone.utc).isoformat(),
    }
    (pdir / "project.json").write_text(json.dumps(project_meta, ensure_ascii=False, indent=2), encoding="utf-8")

    # Seed realistic geohazard KB documents (standards / projects / general)
    _seed_demo_kb(cfg)
    kb = KBService(cfg)
    sync_summary = kb.sync()

    return {
        "status": "created",
        "project_dir": str(pdir),
        "landslide_points": len(ls_features),
        "kb_sync": sync_summary,
    }


def _seed_demo_kb(cfg: GeoRiskSettings) -> None:
    std_dir = cfg.kb_root / "standards" / "滑坡防治与风险评价"
    prj_dir = cfg.kb_root / "projects" / "秭归示范区"
    gen_dir = cfg.kb_root / "general" / "方法与机理"
    for d in (std_dir, prj_dir, gen_dir):
        d.mkdir(parents=True, exist_ok=True)

    # 1. Standard Markdown (T/CAGHP 038-2018 & DZ/T 0261 reference excerpt for demo)
    (std_dir / "T_CAGHP_038-2018_滑坡防治工程设计规范摘要.md").write_text(
        """# T/CAGHP 038-2018 滑坡防治工程设计规范（示范摘要）

## 第 4 章 滑坡防治工程安全等级与稳定安全系数

### 4.1 工程安全等级划分
依据受威胁人口及潜在直接经济损失，滑坡防治工程安全等级分为一级、二级、三级：
- **一级工程**：威胁人数 ≥ 100 人，或潜在直接经济损失 ≥ 1000 万元，或危及重要交通干线与库岸枢纽。
- **二级工程**：威胁人数 10~99 人，或潜在直接经济损失 100~999 万元。
- **三级工程**：威胁人数 < 10 人，且潜在直接经济损失 < 100 万元。

### 4.2 不同工况设计安全系数 Fs 要求
| 工程安全等级 | 正常工况（自重+常水位） | 暴雨工况（含极端强降雨/库水位骤降） | 地震工况 |
| --- | --- | --- | --- |
| 一级 | 1.25 ~ 1.35 | 1.15 ~ 1.20 | 1.05 ~ 1.10 |
| 二级 | 1.15 ~ 1.25 | 1.10 ~ 1.15 | 1.05 |
| 三级 | 1.10 ~ 1.15 | 1.05 ~ 1.10 | 1.02 ~ 1.05 |

注：三峡库区涉水滑坡在「库水位骤降 + 极端暴雨」叠加工况下，一级工程设计安全系数不应低于 1.15，且需复核滑带土饱水软化后的抗剪强度折减参数。
""",
        encoding="utf-8",
    )

    (std_dir / "DZ_T_0261-2014_滑坡崩塌泥石流灾害调查规范摘要.md").write_text(
        """# DZ/T 0261-2014 滑坡崩塌泥石流灾害调查规范（1:50000 示范摘要）

## 第 6 章 地质灾害易发性与风险区划
1. 区域滑坡易发性一般划分为 **极高易发、高易发、中易发、低易发、极低易发** 五个等级（或四级）。
2. 评价因子应涵盖地形地貌（高程、坡度、坡向、起伏度）、基础地质（地层岩性、距断裂带距离）、水文气象（距水系距离、降雨量）及人类工程活动（土地利用/切坡道路）。
3. 遥感解译与 InSAR 形变监测发现的疑似滑坡隐患，必须经过光学地貌特征复核与地面核查后，方可纳入正式隐患点台账。
""",
        encoding="utf-8",
    )

    # 2. Project report DOCX (tests python-docx parser + table preservation!)
    docx_path = prj_dir / "秭归示范区地质灾害背景与历史排查简报.docx"
    doc = Document()
    doc.add_heading("三峡库区秭归示范区地质灾害排查背景简报（示范文档）", level=1)
    doc.add_paragraph(
        "示范区位于湖北省宜昌市秭归县长江干流两岸，出露地层以侏罗系砂岩夹泥岩软硬互层、"
        "三叠系巴东组易风化页岩/粉砂岩及第四系松散堆积层为主，仙女山-九畹溪分支断裂横穿中西部。"
    )
    doc.add_heading("一、重点关注区与历史隐患特征", level=2)
    doc.add_paragraph(
        "历史统计表明，示范区滑坡集中发育在坡度 20°~40°、距断裂带 500 m 以内、以及库水位 145~175 m 消落带斜坡上。"
        "项目编号 ZG-2025-008 专项排查重点关注归州镇与茅坪镇沿江公路切坡段。"
    )
    tbl = doc.add_table(rows=3, cols=4)
    rows_data = [
        ["重点乡镇", "典型岩性", "主要诱发因素", "历史核查建议"],
        ["归州镇", "砂岩夹泥岩/页岩", "库水位骤降 + 极端暴雨", "优先开展 InSAR 长期形变追踪"],
        ["茅坪镇", "第四系堆积层", "强降雨 + 公路切坡", "加强坡脚排水与裂缝巡查"],
    ]
    for r_i, row_vals in enumerate(rows_data):
        for c_i, val in enumerate(row_vals):
            tbl.rows[r_i].cells[c_i].text = val
    doc.save(docx_path)

    # 3. General geohazard knowledge doc
    (gen_dir / "区域滑坡易发性评价与InSAR识别技术要点.md").write_text(
        """# 区域滑坡易发性评价与 InSAR+光学识别技术要点

## 1. 空间交叉验证（Spatial Cross-Validation）的重要性
在区域滑坡易发性机器学习建模中，传统随机 K 折划分会导致空间自相关泄漏，使测试集 AUC 虚高。
推荐采用 5×5 空间分块交叉验证（Spatial Block CV），并结合 Platt Sigmoid 校准校正先验概率。

## 2. InSAR 形变与光学影像联合识别流程
1. **物理掩膜过滤**：利用 DEM 坡度（≥10°）和 InSAR 相干性（≥0.35）剔除平地沉降区与茂密植被失相干噪点。
2. **形变聚类**：对 |LOS 速率| ≥ 15 mm/yr 的连续像元进行连通域聚类，提取候选靶区边界与峰值速率。
3. **光学影像判别**：观察圈椅状后缘、拉张裂缝、醉汉林/植被破坏、坡脚鼓胀与溪沟挤压等典型滑坡地貌。
4. **专家复核闭环**：遥感解译结果须经地质专家在地图上逐一确认或驳回，再写入正式评估报告。
""",
        encoding="utf-8",
    )


if __name__ == "__main__":
    print(json.dumps(generate_zigui_demo(force=True), ensure_ascii=False, indent=2))
