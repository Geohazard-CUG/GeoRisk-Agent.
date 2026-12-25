from __future__ import annotations

import csv
import json
import math
import shutil
import struct
from datetime import datetime, timezone
from pathlib import Path

import numpy as np


CLASS_NAMES = {
    1: "极低",
    2: "低",
    3: "中",
    4: "高",
    5: "极高",
}
_CLASS_COLORS = (
    "#1A9850",
    "#91CF60",
    "#FFFFBF",
    "#FC8D59",
    "#D73027",
)
_SHAPEFILE_SIDECARS = (
    ".shp",
    ".shx",
    ".dbf",
    ".prj",
    ".cpg",
    ".qpj",
    ".sbn",
    ".sbx",
    ".qix",
)


def _configure_matplotlib():
    import matplotlib

    matplotlib.use("Agg")
    import matplotlib.pyplot as plt

    plt.rcParams["font.sans-serif"] = [
        "Microsoft YaHei",
        "SimHei",
        "Noto Sans CJK SC",
        "DejaVu Sans",
    ]
    plt.rcParams["axes.unicode_minus"] = False
    return plt


def _point_coordinates(path: str | Path) -> tuple[list[tuple[float, float]], object]:
    from .preprocessing_catalog import (
        _read_shapefile_crs,
        _read_shapefile_geometries,
    )

    shapefile = Path(path).expanduser().resolve()
    if shapefile.suffix.casefold() != ".shp" or not shapefile.is_file():
        raise FileNotFoundError(f"灾害点 Shapefile 不存在：{shapefile}")
    missing = [
        suffix
        for suffix in (".shx", ".dbf", ".prj")
        if not shapefile.with_suffix(suffix).is_file()
    ]
    if missing:
        raise ValueError(
            "灾害点 Shapefile 不完整，缺少同名附属文件："
            + "、".join(f"{shapefile.stem}{suffix}" for suffix in missing)
        )
    geometries = _read_shapefile_geometries(shapefile)
    points: list[tuple[float, float]] = []
    invalid_types = set()
    for geometry in geometries:
        geometry_type = str(geometry.get("type") or "")
        coordinates = geometry.get("coordinates") or []
        if geometry_type == "Point" and len(coordinates) >= 2:
            points.append((float(coordinates[0]), float(coordinates[1])))
        elif geometry_type == "MultiPoint":
            points.extend(
                (float(item[0]), float(item[1]))
                for item in coordinates
                if isinstance(item, (list, tuple)) and len(item) >= 2
            )
        else:
            invalid_types.add(geometry_type or "Unknown")
    if invalid_types:
        raise ValueError(
            "灾害点 Shapefile 必须全部为点要素，发现类型："
            + "、".join(sorted(invalid_types))
        )
    if not points:
        raise ValueError("灾害点 Shapefile 中没有有效点要素")
    return points, _read_shapefile_crs(shapefile)


def import_landslide_points(
    project_root: str | Path,
    source_path: str | Path,
    *,
    replace_existing: bool = True,
) -> tuple[Path, str | None]:
    """Validate and cache a user's point shapefile inside the project."""

    root = Path(project_root).expanduser().resolve()
    source = Path(source_path).expanduser().resolve()
    _point_coordinates(source)
    input_dir = root / "input"
    input_dir.mkdir(parents=True, exist_ok=True)
    target = input_dir / "landslide_point.shp"
    backup_note = None
    if target.is_file():
        try:
            unchanged = (
                source.resolve() == target.resolve()
                or source.read_bytes() == target.read_bytes()
            )
        except OSError:
            unchanged = False
        if not unchanged and not replace_existing:
            raise FileExistsError(
                "当前项目已有不同的 landslide_point.shp，未覆盖。"
            )
        if not unchanged:
            backup_dir = (
                input_dir
                / "backups"
                / (
                    "landslide_point_"
                    f"{datetime.now().strftime('%Y%m%d_%H%M%S_%f')}"
                )
            )
            backup_dir.mkdir(parents=True, exist_ok=True)
            backed_up_files: list[Path] = []
            for suffix in _SHAPEFILE_SIDECARS:
                old = target.with_suffix(suffix)
                if old.is_file():
                    shutil.copy2(old, backup_dir / old.name)
                    backed_up_files.append(old)
            for old in backed_up_files:
                old.unlink()
            backup_note = f"原有灾害点已备份到 {backup_dir}"
    if source.resolve() != target.resolve():
        for suffix in _SHAPEFILE_SIDECARS:
            item = source.with_suffix(suffix)
            if item.is_file():
                shutil.copy2(item, target.with_suffix(suffix))
    return target, backup_note


def _classify_points(
    point_path: Path,
    class_path: Path,
) -> dict:
    import rasterio
    from rasterio.warp import transform as transform_coordinates

    points, source_crs = _point_coordinates(point_path)
    xs = [item[0] for item in points]
    ys = [item[1] for item in points]
    with rasterio.open(class_path) as dataset:
        array = dataset.read(1)
        transform = dataset.transform
        destination_crs = dataset.crs
        raster_shape = (dataset.height, dataset.width)
        crs_text = dataset.crs.to_string() if dataset.crs else ""
    if destination_crs is None:
        raise ValueError("最新易发性分类栅格缺少坐标系，不能统计灾害点")
    target_x, target_y = transform_coordinates(
        source_crs,
        destination_crs,
        xs,
        ys,
    )
    counts = {class_id: 0 for class_id in CLASS_NAMES}
    valid_points: list[tuple[float, float, int]] = []
    invalid_count = 0
    for x, y in zip(target_x, target_y):
        if not (math.isfinite(x) and math.isfinite(y)):
            invalid_count += 1
            continue
        try:
            row, column = rasterio.transform.rowcol(transform, x, y)
        except Exception:
            invalid_count += 1
            continue
        if not (0 <= row < raster_shape[0] and 0 <= column < raster_shape[1]):
            invalid_count += 1
            continue
        value = int(array[row, column])
        if value not in CLASS_NAMES:
            invalid_count += 1
            continue
        counts[value] += 1
        valid_points.append((float(x), float(y), value))
    if not valid_points:
        raise ValueError(
            "全部灾害点都位于最新易发性分类栅格的范围外或 NoData 区，"
            "无法生成有效统计。"
        )
    return {
        "input_count": len(points),
        "valid_count": len(valid_points),
        "invalid_count": invalid_count,
        "counts": counts,
        "points": valid_points,
        "source_crs": source_crs.to_string(),
        "raster_crs": crs_text,
    }


def _write_statistics_outputs(
    output_root: Path,
    classification: dict,
    class_path: Path,
    point_path: Path,
    *,
    imported_note: str | None = None,
) -> dict:
    output_root.mkdir(parents=True, exist_ok=True)
    valid_count = classification["valid_count"]
    rows = []
    for class_id, name in CLASS_NAMES.items():
        count = classification["counts"][class_id]
        percentage = count / valid_count * 100 if valid_count else 0.0
        rows.append(
            {
                "等级": name,
                "class_id": class_id,
                "点数": count,
                "占比": round(percentage, 2),
            }
        )
    csv_path = output_root / "landslide_point_statistics.csv"
    with csv_path.open("w", encoding="utf-8-sig", newline="") as file:
        writer = csv.DictWriter(
            file,
            fieldnames=["等级", "class_id", "点数", "占比"],
        )
        writer.writeheader()
        writer.writerows(rows)
    json_path = output_root / "landslide_point_statistics.json"
    chart_path = output_root / "landslide_point_statistics.png"
    map_path = output_root / "landslide_point_map.png"

    plt = _configure_matplotlib()
    names = [CLASS_NAMES[index] for index in range(1, 6)]
    counts = [classification["counts"][index] for index in range(1, 6)]
    percentages = [
        count / valid_count * 100 if valid_count else 0.0
        for count in counts
    ]
    figure, axis = plt.subplots(figsize=(9.6, 5.8), dpi=180)
    bars = axis.bar(
        names,
        counts,
        color=list(_CLASS_COLORS),
        edgecolor="#475569",
        linewidth=0.8,
    )
    axis.set_title("滑坡灾害点易发性等级统计", fontsize=16, pad=14)
    axis.set_xlabel("易发性等级")
    axis.set_ylabel("灾害点数（个）")
    axis.grid(axis="y", linestyle="--", alpha=0.25)
    axis.set_axisbelow(True)
    for bar, count, percentage in zip(bars, counts, percentages):
        axis.text(
            bar.get_x() + bar.get_width() / 2,
            bar.get_height(),
            f"{count}个\n{percentage:.1f}%",
            ha="center",
            va="bottom",
            fontsize=10,
        )
    axis.set_ylim(0, max(counts) * 1.22 + 0.5)
    figure.tight_layout()
    figure.savefig(chart_path, bbox_inches="tight")
    plt.close(figure)

    import rasterio
    from matplotlib.colors import BoundaryNorm, ListedColormap
    from matplotlib.patches import Patch

    with rasterio.open(class_path) as dataset:
        array = dataset.read(1)
        bounds = dataset.bounds
        geographic = bool(dataset.crs and dataset.crs.is_geographic)
        crs_label = dataset.crs.to_string() if dataset.crs else ""
        pixel_width = abs(float(dataset.transform.a))
    masked = np.ma.masked_where((array < 1) | (array > 5), array)
    figure, axis = plt.subplots(figsize=(10.8, 7.6), dpi=180)
    cmap = ListedColormap(list(_CLASS_COLORS))
    axis.imshow(
        masked,
        cmap=cmap,
        norm=BoundaryNorm(
            [0.5, 1.5, 2.5, 3.5, 4.5, 5.5],
            cmap.N,
        ),
        extent=[bounds.left, bounds.right, bounds.bottom, bounds.top],
        interpolation="nearest",
    )
    point_x = [item[0] for item in classification["points"]]
    point_y = [item[1] for item in classification["points"]]
    axis.scatter(
        point_x,
        point_y,
        s=26,
        c="#111827",
        edgecolors="#ffffff",
        linewidths=0.75,
        zorder=5,
        label=f"滑坡灾害点（{len(point_x)}个）",
    )
    axis.set_title("滑坡灾害点与易发性等级分布", fontsize=17, pad=14)
    axis.set_xlabel(f"X（{crs_label}）")
    axis.set_ylabel(f"Y（{crs_label}）")
    axis.grid(linestyle="--", alpha=0.2)
    handles = [
        Patch(
            facecolor=_CLASS_COLORS[index - 1],
            edgecolor="#64748b",
            label=f"{CLASS_NAMES[index]}（{classification['counts'][index]}个）",
        )
        for index in range(1, 6)
    ]
    handles.append(
        plt.Line2D(
            [0],
            [0],
            marker="o",
            color="none",
            markerfacecolor="#111827",
            markeredgecolor="#ffffff",
            markersize=7,
            label=f"灾害点（{len(point_x)}个）",
        )
    )
    axis.legend(
        handles=handles,
        loc="lower right",
        frameon=True,
        framealpha=0.9,
        fontsize=9,
    )
    axis.annotate(
        "N",
        xy=(0.94, 0.91),
        xytext=(0.94, 0.80),
        xycoords="axes fraction",
        textcoords="axes fraction",
        ha="center",
        fontsize=11,
        fontweight="bold",
        arrowprops={"arrowstyle": "-|>", "color": "#111827", "lw": 1.5},
    )
    width = bounds.right - bounds.left
    scale_units = width * 0.16
    if geographic:
        middle_latitude = (bounds.bottom + bounds.top) / 2
        km = scale_units * 111.32 * max(
            0.1, math.cos(math.radians(middle_latitude))
        )
        scale_label = f"约 {km:.1f} km（近似）"
    else:
        unit = "m"
        unit_text = str(getattr(dataset.crs, "linear_units", "") or "")
        if "foot" in unit_text.casefold() or "feet" in unit_text.casefold():
            km = scale_units * 0.3048 / 1000
            scale_label = f"约 {km:.2f} km"
        else:
            km = scale_units / 1000
            scale_label = f"{km:.1f} km"
        _ = unit, pixel_width
    x_start = bounds.left + width * 0.06
    y_start = bounds.bottom + (bounds.top - bounds.bottom) * 0.07
    axis.plot(
        [x_start, x_start + scale_units],
        [y_start, y_start],
        color="#111827",
        linewidth=3,
        solid_capstyle="butt",
        zorder=7,
    )
    axis.text(
        x_start + scale_units / 2,
        y_start,
        scale_label,
        ha="center",
        va="bottom",
        fontsize=9,
        zorder=8,
    )
    figure.tight_layout()
    figure.savefig(map_path, bbox_inches="tight")
    plt.close(figure)

    result = {
        "status": "success",
        "message": "滑坡灾害点统计与制图完成",
        "input_points": classification["input_count"],
        "valid_points": valid_count,
        "invalid_or_nodata_points": classification["invalid_count"],
        "classes": rows,
        "point_path": str(point_path),
        "class_raster": str(class_path),
        "source_crs": classification["source_crs"],
        "raster_crs": classification["raster_crs"],
        "notes": ([imported_note] if imported_note else []),
        "outputs": {
            "landslide_point_statistics_csv": str(csv_path),
            "landslide_point_statistics_json": str(json_path),
            "landslide_point_statistics_chart_png": str(chart_path),
            "landslide_point_map_png": str(map_path),
        },
    }
    json_path.write_text(
        json.dumps(result, ensure_ascii=False, indent=2),
        encoding="utf-8",
    )
    return result


def analyze_landslide_point_statistics(
    point_path: str | Path,
    class_raster: str | Path,
    output_root: str | Path,
    *,
    imported_note: str | None = None,
) -> dict:
    point = Path(point_path).expanduser().resolve()
    class_path = Path(class_raster).expanduser().resolve()
    if not class_path.is_file():
        raise FileNotFoundError(
            f"最新五级分类栅格不存在：{class_path}"
        )
    classification = _classify_points(point, class_path)
    return _write_statistics_outputs(
        Path(output_root).expanduser().resolve(),
        classification,
        class_path,
        point,
        imported_note=imported_note,
    )


def _shapefile_header(
    shape_type: int,
    file_length_bytes: int,
    bounds: tuple[float, float, float, float],
) -> bytes:
    header = bytearray(100)
    struct.pack_into(">i", header, 0, 9994)
    struct.pack_into(">i", header, 24, file_length_bytes // 2)
    struct.pack_into("<i", header, 28, 1000)
    struct.pack_into("<i", header, 32, shape_type)
    xmin, ymin, xmax, ymax = bounds
    struct.pack_into("<4d", header, 36, xmin, ymin, xmax, ymax)
    return bytes(header)


def _dbf_text_bytes(value: str, width: int) -> bytes:
    encoded = value.encode("utf-8")
    while len(encoded) > width:
        value = value[:-1]
        encoded = value.encode("utf-8")
    return encoded.ljust(width, b" ")


def _write_dbf(path: Path, records: list[dict]) -> None:
    fields = [
        ("POINT_ID", "N", 10, 0),
        ("SOURCE", "C", 24, 0),
        ("SYNTHETIC", "C", 3, 0),
        ("NOTE", "C", 128, 0),
    ]
    header_length = 32 + 32 * len(fields) + 1
    record_length = 1 + sum(item[2] for item in fields)
    now = datetime.now()
    header = bytearray(32)
    header[0] = 0x03
    header[1:4] = bytes((now.year - 1900, now.month, now.day))
    struct.pack_into("<I", header, 4, len(records))
    struct.pack_into("<H", header, 8, header_length)
    struct.pack_into("<H", header, 10, record_length)
    descriptors = bytearray()
    for name, field_type, width, decimals in fields:
        descriptor = bytearray(32)
        descriptor[: len(name)] = name.encode("ascii")
        descriptor[11] = ord(field_type)
        descriptor[16] = width
        descriptor[17] = decimals
        descriptors.extend(descriptor)
    content = bytearray(header + descriptors + b"\r")
    for record in records:
        content.extend(b" ")
        content.extend(
            str(int(record["POINT_ID"])).rjust(10).encode("ascii")
        )
        content.extend(
            _dbf_text_bytes(str(record["SOURCE"]), 24)
        )
        content.extend(
            _dbf_text_bytes(str(record["SYNTHETIC"]), 3)
        )
        content.extend(_dbf_text_bytes(str(record["NOTE"]), 128))
    content.append(0x1A)
    path.write_bytes(bytes(content))


def write_point_shapefile(
    points: list[tuple[float, float]],
    output_path: str | Path,
    crs,
    records: list[dict] | None = None,
) -> Path:
    """Write a small point shapefile without requiring GDAL Python bindings."""

    if not points:
        raise ValueError("没有可写入的灾害点")
    shapefile = Path(output_path).expanduser().resolve()
    if shapefile.suffix.casefold() != ".shp":
        raise ValueError("灾害点输出路径必须以 .shp 结尾")
    shapefile.parent.mkdir(parents=True, exist_ok=True)
    xs = [item[0] for item in points]
    ys = [item[1] for item in points]
    bounds = (min(xs), min(ys), max(xs), max(ys))
    shp_records = bytearray()
    shx_records = bytearray()
    offset_words = 50
    for index, (x, y) in enumerate(points, start=1):
        content = struct.pack("<i2d", 1, x, y)
        record = (
            struct.pack(">2i", index, len(content) // 2)
            + content
        )
        shx_records.extend(
            struct.pack(">2i", offset_words, len(content) // 2)
        )
        shp_records.extend(record)
        offset_words += len(record) // 2
    shp_length = 100 + len(shp_records)
    shp_bytes = (
        _shapefile_header(1, shp_length, bounds)
        + bytes(shp_records)
    )
    shx_length = 100 + len(shx_records)
    shx_bytes = (
        _shapefile_header(1, shx_length, bounds)
        + bytes(shx_records)
    )
    shapefile.write_bytes(shp_bytes)
    shapefile.with_suffix(".shx").write_bytes(shx_bytes)
    _write_dbf(shapefile.with_suffix(".dbf"), records or [])
    shapefile.with_suffix(".prj").write_text(
        crs.to_wkt(),
        encoding="utf-8",
    )
    shapefile.with_suffix(".cpg").write_text(
        "UTF-8",
        encoding="ascii",
    )
    return shapefile


def create_demo_landslide_points_from_label(
    label_raster: str | Path,
    output_shapefile: str | Path,
    *,
    count: int = 80,
    seed: int = 42,
) -> Path:
    """Create deterministic synthetic demo points on real label=1 pixels."""

    import rasterio
    from scipy import ndimage

    label_path = Path(label_raster).expanduser().resolve()
    target = Path(output_shapefile).expanduser().resolve()
    count = max(5, min(500, int(count)))
    with rasterio.open(label_path) as dataset:
        labels = dataset.read(1)
        transform = dataset.transform
        crs = dataset.crs
    mask = labels == 1
    if not mask.any():
        raise ValueError("滑坡标签栅格中没有值为 1 的滑坡像元")
    components, component_count = ndimage.label(mask)
    candidates: list[tuple[int, int]] = []
    if component_count:
        centers = ndimage.center_of_mass(
            mask,
            components,
            range(1, component_count + 1),
        )
        for component_id, (row_float, column_float) in enumerate(
            centers,
            start=1,
        ):
            row = int(round(row_float))
            column = int(round(column_float))
            if not (
                mask[row, column]
                and components[row, column] == component_id
            ):
                rows, columns = np.where(components == component_id)
                if rows.size == 0:
                    continue
                row = int(rows[len(rows) // 2])
                column = int(columns[len(columns) // 2])
            candidates.append((row, column))
    candidates = sorted(set(candidates))
    if len(candidates) > count:
        indexes = np.linspace(
            0,
            len(candidates) - 1,
            count,
        ).round().astype(int)
        chosen_pixels = [candidates[int(index)] for index in indexes]
    elif candidates:
        chosen_pixels = list(candidates)
        used = set(chosen_pixels)
        all_rows, all_columns = np.where(mask)
        order = np.random.default_rng(seed).permutation(all_rows.size)
        for index in order:
            pixel = (
                int(all_rows[int(index)]),
                int(all_columns[int(index)]),
            )
            if pixel in used:
                continue
            chosen_pixels.append(pixel)
            used.add(pixel)
            if len(chosen_pixels) >= count:
                break
    else:
        chosen_pixels = []
    points = []
    for row, column in chosen_pixels:
        x, y = transform @ (column + 0.5, row + 0.5)
        points.append((float(x), float(y)))
    records = [
        {
            "POINT_ID": index,
            "SOURCE": "DERIVED_LABEL_DEMO",
            "SYNTHETIC": "YES",
            "NOTE": "合成演示点；由滑坡标签栅格派生，非实地调查灾点",
        }
        for index in range(1, len(points) + 1)
    ]
    result = write_point_shapefile(points, target, crs, records)
    metadata = {
        "synthetic": True,
        "derived_from": label_path.name,
        "feature_count": len(points),
        "selection": "connected_component_centroids_stratified",
        "seed": seed,
        "disclaimer": (
            "这些点仅用于演示灾害点统计与制图功能，由现有滑坡标签"
            "栅格确定性派生，不是历史灾害记录或实地调查灾点。"
        ),
        "created_at": datetime.now(timezone.utc).isoformat(),
    }
    target.with_name(
        "landslide_point_metadata.json"
    ).write_text(
        json.dumps(metadata, ensure_ascii=False, indent=2),
        encoding="utf-8",
    )
    return result
