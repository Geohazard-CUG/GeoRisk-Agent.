import json
import struct
import tempfile
import unittest
from pathlib import Path

from docx import Document

from landslide_ai_agent import project as project_meta
from landslide_ai_agent import state_db
from landslide_ai_agent.risk_brief import (
    BRIEF_FILENAME,
    BRIEF_PAYLOAD_FILENAME,
    _configure_proj_env,
    build_brief_payload,
    generate_brief_report,
)


def wgs84_wkt() -> str:
    _configure_proj_env()
    import rasterio

    return rasterio.crs.CRS.from_epsg(4326).to_wkt()


def write_test_raster(path: Path) -> None:
    _configure_proj_env()
    import numpy as np
    import rasterio
    from rasterio.transform import from_origin

    path.parent.mkdir(parents=True, exist_ok=True)
    # 4x4 grid, 1 degree pixels; left two columns high class, right low.
    array = np.array(
        [
            [5, 5, 1, 1],
            [5, 5, 1, 1],
            [4, 4, 2, 2],
            [4, 4, 2, 2],
        ],
        dtype="uint8",
    )
    with rasterio.open(
        path,
        "w",
        driver="GTiff",
        height=4,
        width=4,
        count=1,
        dtype="uint8",
        crs="EPSG:4326",
        transform=from_origin(0.0, 4.0, 1.0, 1.0),
        nodata=0,
    ) as dataset:
        dataset.write(array, 1)


def _polygon_record(coords):
    """Build one shapefile polygon record content (shape type 5)."""
    xs = [point[0] for point in coords]
    ys = [point[1] for point in coords]
    bbox = (min(xs), min(ys), max(xs), max(ys))
    content = struct.pack("<i", 5)
    content += struct.pack("<4d", *bbox)
    content += struct.pack("<ii", 1, len(coords))
    content += struct.pack("<i", 0)
    for x, y in coords:
        content += struct.pack("<2d", x, y)
    return content


def write_shapefile(
    path: Path,
    polygons: list[tuple[list[tuple[float, float]], dict[str, str]]],
    *,
    wkt: str,
) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    records = []
    for coords, attributes in polygons:
        content = _polygon_record(coords)
        records.append(content)
    # Main .shp
    all_x = [p[0] for coords, _ in polygons for p in coords]
    all_y = [p[1] for coords, _ in polygons for p in coords]
    header = bytearray(100)
    struct.pack_into(">i", header, 0, 9994)
    total_words = 50 + sum(
        len(r) // 2 + 4 for r in records
    )
    struct.pack_into(">i", header, 24, total_words)
    struct.pack_into("<i", header, 28, 1000)
    struct.pack_into("<i", header, 32, 5)
    struct.pack_into("<4d", header, 36, min(all_x), min(all_y), max(all_x), max(all_y))
    body = bytearray()
    for index, content in enumerate(records, 1):
        body += struct.pack(">II", index, len(content) // 2)
        body += content
    path.write_bytes(bytes(header) + bytes(body))
    path.with_suffix(".prj").write_text(wkt, encoding="utf-8")
    path.with_suffix(".cpg").write_text("UTF-8", encoding="utf-8")

    # Minimal DBF with fields xzmc and qxmc (character fields).
    fields = [("xzmc", 30), ("qxmc", 20)]
    field_descriptors = bytearray()
    for name, length in fields:
        descriptor = bytearray(32)
        descriptor[: len(name)] = name.encode("ascii")
        descriptor[11] = ord("C")
        descriptor[16] = length
        field_descriptors += descriptor
    field_descriptors += b"\x0d"
    header_len = 32 + len(field_descriptors)
    record_len = 1 + sum(length for _, length in fields)
    dbf = bytearray()
    dbf += struct.pack("<BBBBIHH20x", 3, 26, 12, 17, len(polygons), header_len, record_len)
    dbf += field_descriptors
    for _coords, attributes in polygons:
        row = bytearray(b" ")
        for name, length in fields:
            value = str(attributes.get(name, "")).encode("utf-8")[:length]
            row += value.ljust(length, b" ")
        dbf += row
    dbf += b"\x1a"
    path.with_suffix(".dbf").write_bytes(bytes(dbf))


def write_workflow_manifest(
    output_root: Path,
    data_dir: Path,
    *,
    started_at: str = "2026-12-14T11:37:20+00:00",
    completed_at: str = "2026-12-14T11:52:41+00:00",
) -> None:
    output_root.mkdir(parents=True, exist_ok=True)
    manifest = {
        "status": "completed",
        "config": {
            "data_dir": str(data_dir),
            "model_name": "random_forest",
            "classification_method": "quantile",
        },
        "started_at_utc": started_at,
        "completed_at_utc": completed_at,
    }
    (output_root / "workflow_manifest.json").write_text(
        json.dumps(manifest, ensure_ascii=False),
        encoding="utf-8",
    )
    prediction = {
        "created_at_utc": completed_at,
        "classification": {
            "method": "quantile",
            "area_km2": {
                "1": 1.0,
                "2": 2.0,
                "3": 1.0,
                "4": 1.0,
                "5": 1.0,
            },
            "actual_fractions": {
                "1": 0.1,
                "2": 0.2,
                "3": 0.25,
                "4": 0.2,
                "5": 0.25,
            },
        },
    }
    prediction_path = output_root / "prediction" / "prediction_metadata.json"
    prediction_path.parent.mkdir(parents=True, exist_ok=True)
    prediction_path.write_text(
        json.dumps(prediction, ensure_ascii=False),
        encoding="utf-8",
    )


class RiskBriefTests(unittest.TestCase):
    def _prepare_area(self, root: Path, area_name="测试县", output_name=None):
        project_meta.create_project(root, area_name)
        paths = project_meta.resolve_project_paths(root)
        data_dir = paths.data_dir
        output_root = paths.output_dir / "20261214_115241"
        write_test_raster(
            output_root / "prediction" / "susceptibility_class.tif"
        )
        write_workflow_manifest(output_root, data_dir)
        return data_dir, output_root

    def test_grouped_slope_units_brief_uses_actual_data_and_admin_fields(self):
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            _data_dir, output_root = self._prepare_area(root)
            # Left half (lon 0..2) has four slope units of 甲镇 with a
            # high dominant class; right half (lon 2..4) has two units of
            # 乙镇 with a low dominant class.
            admin = (
                root / "input"
                / "ZGxiepodanyuan.shp"
            )
            units = []
            for index in range(2):
                units.append(
                    (
                        [
                            (index, 0),
                            (index, 4),
                            (index + 1, 4),
                            (index + 1, 0),
                            (index, 0),
                        ],
                        {"xzmc": "甲镇", "qxmc": "测试县"},
                    )
                )
            for index in range(2, 4):
                units.append(
                    (
                        [
                            (index, 0),
                            (index, 4),
                            (index + 1, 4),
                            (index + 1, 0),
                            (index, 0),
                        ],
                        {"xzmc": "乙镇", "qxmc": "测试县"},
                    )
                )
            write_shapefile(admin, units, wkt=wgs84_wkt())
            state_db.register_prepared_area(
                root,
                _data_dir,
                admin_boundary_path=admin,
            )
            state_db.register_workflow_output(root, output_root)

            # Configured admin layer is resolved from SQLite automatically.
            payload = build_brief_payload(output_root, project_root=root)
            self.assertEqual(payload["region_name"], "测试县")
            self.assertEqual(payload["mode"], "grouped_units")
            self.assertEqual(payload["unit_label"], "斜坡单元")
            self.assertEqual(
                payload["report_title"],
                "测试县地质灾害气象风险预警报告",
            )
            lines = payload["lines"]
            self.assertTrue(any(line.startswith("甲镇：") for line in lines))
            self.assertTrue(any(line.startswith("乙镇：") for line in lines))
            jia = next(line for line in lines if line.startswith("甲镇："))
            self.assertIn("风险很大（2个斜坡单元）", jia)
            self.assertIn("风险较小（0个斜坡单元）", jia)
            yi = next(line for line in lines if line.startswith("乙镇："))
            self.assertIn("风险很大（0个斜坡单元）", yi)
            self.assertIn("风险较小（2个斜坡单元）", yi)
            self.assertEqual(
                payload["issuers"],
                ["测试县规划和自然资源局", "测试县气象局"],
            )
            self.assertIn("2026年12月14日", payload["time_range"]["text"])
            self.assertEqual(payload["admin_boundary"], str(admin.resolve()))
            self.assertEqual(
                Path(payload["map_image"]).name,
                "risk_brief_map.png",
            )
            self.assertTrue(Path(payload["map_image"]).is_file())
            self.assertIn("斜坡单元", payload["map_caption"])

            result = generate_brief_report(output_root, project_root=root)
            report = Path(result["report_path"])
            self.assertEqual(report.name, BRIEF_FILENAME)
            self.assertTrue(report.is_file())
            self.assertEqual(report.read_bytes()[:2], b"PK")
            saved = json.loads(
                (output_root / "reports" / BRIEF_PAYLOAD_FILENAME)
                .read_text(encoding="utf-8")
            )
            self.assertEqual(saved["mode"], "grouped_units")
            self.assertEqual(saved["region_name"], "测试县")
            generated = Document(report)
            text = "\n".join(p.text for p in generated.paragraphs)
            self.assertIn("测试县地质灾害气象风险预警报告", text)
            self.assertIn("甲镇：风险很大（2个斜坡单元）", text)
            self.assertIn("测试县气象局", text)
            self.assertTrue(Path(result["map_image"]).is_file())
            self.assertEqual(len(generated.inline_shapes), 1)

    def test_township_polygons_count_grades_across_region(self):
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            _data_dir, output_root = self._prepare_area(root)
            admin = (
                root / "input"
                / "townships.shp"
            )
            write_shapefile(
                admin,
                [
                    (
                        [(0, 0), (0, 4), (2, 4), (2, 0), (0, 0)],
                        {"xzmc": "甲镇", "qxmc": "测试县"},
                    ),
                    (
                        [(2, 0), (2, 4), (4, 4), (4, 0), (2, 0)],
                        {"xzmc": "乙镇", "qxmc": "测试县"},
                    ),
                ],
                wkt=wgs84_wkt(),
            )
            payload = build_brief_payload(
                output_root,
                admin_boundary=admin,
                project_root=root,
            )
            self.assertEqual(payload["mode"], "unit_grades")
            self.assertEqual(payload["unit_label"], "乡镇")
            self.assertEqual(payload["region_name"], "测试县")
            line = payload["lines"][0]
            self.assertTrue(line.startswith("测试县："))
            self.assertIn("风险很大（1个乡镇）", line)
            self.assertIn("风险较小（1个乡镇）", line)
            self.assertEqual(payload["classified_unit_count"], 2)
            self.assertIn("乡镇", payload["map_caption"])
            self.assertTrue(Path(payload["map_image"]).is_file())

    def test_whole_area_fallback_without_admin_boundary(self):
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            _data_dir, output_root = self._prepare_area(
                root,
                area_name="无界县",
                output_name="susceptibility_无界县_v3",
            )
            payload = build_brief_payload(output_root, project_root=root)
            self.assertEqual(payload["mode"], "whole_area")
            self.assertIsNone(payload["admin_boundary"])
            self.assertIn("未配置乡镇/行政边界矢量", payload["fallback_note"])
            line = payload["lines"][0]
            self.assertTrue(line.startswith("无界县（全区）："))
            self.assertIn("风险很大", line)
            self.assertIn("风险较小", line)
            self.assertEqual(
                payload["issuers"],
                ["无界县规划和自然资源局", "无界县气象局"],
            )
            self.assertIsNone(payload["map_image"])
            self.assertIn("未插入配图", payload["fallback_note"])
            result = generate_brief_report(output_root, project_root=root)
            self.assertTrue(Path(result["report_path"]).is_file())
            generated = Document(result["report_path"])
            self.assertEqual(len(generated.inline_shapes), 0)

            layout_image = (
                output_root / "reports" / "report_layout.png"
            )
            layout_image.parent.mkdir(parents=True, exist_ok=True)
            icon = (
                Path(__file__).resolve().parents[1]
                / "qgis_plugin"
                / "landslide_ai_qgis"
                / "icon.png"
            )
            layout_image.write_bytes(icon.read_bytes())
            preferred = build_brief_payload(
                output_root,
                project_root=root,
            )
            self.assertEqual(
                Path(preferred["map_image"]),
                layout_image.resolve(),
            )
            preferred_result = generate_brief_report(
                output_root,
                project_root=root,
            )
            self.assertEqual(
                Path(preferred_result["map_image"]),
                layout_image.resolve(),
            )

    def test_missing_admin_boundary_falls_back_with_explicit_note(self):
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            _data_dir, output_root = self._prepare_area(root)
            payload = build_brief_payload(
                output_root,
                admin_boundary=root / "missing.shp",
                project_root=root,
            )
            self.assertEqual(payload["mode"], "whole_area")
            self.assertIn("不存在", payload["fallback_note"])


if __name__ == "__main__":
    unittest.main()
