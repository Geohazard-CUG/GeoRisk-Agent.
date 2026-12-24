
from pathlib import Path
import csv
import numpy as np
import rasterio

from rasterio.crs import CRS
from rasterio.transform import from_origin
from rasterio.warp import reproject, Resampling


# =====================================================
# 1. 路径与目标网格
# =====================================================

BASE = Path(
    r"D:\Users\Lenovo\Desktop\QGIS_AI\Landslide_AI_Agent"
)

DATA = BASE / "data"

OUT = (
    DATA
    / "processed_30m_epsg4547"
    / "standard"
    / "formal"
)

OUT.mkdir(parents=True, exist_ok=True)

DST_CRS = CRS.from_epsg(4547)

WIDTH = 2046
HEIGHT = 1064

RESOLUTION = 30

DST_TRANSFORM = from_origin(
    144098.570019,
    3448713.099478,
    RESOLUTION,
    RESOLUTION
)

FLOAT_NODATA = -9999.0
BYTE_NODATA = 255
UINT32_NODATA = 4294967295

EXPECTED_BOUNDS = (
    144098.570019,
    3416793.099478,
    205478.570019,
    3448713.099478
)


# =====================================================
# 2. 文件处理配置
# =====================================================

JOBS = [
    {
        "src": "elevation_clean.tif",
        "dst": "elevation.tif",
        "method": "bilinear",
        "dtype": "float32",
        "nodata": FLOAT_NODATA
    },
    {
        "src": "slope.tif",
        "dst": "slope.tif",
        "method": "bilinear",
        "dtype": "float32",
        "nodata": FLOAT_NODATA
    },
    {
        "src": "curvature.tif",
        "dst": "curvature.tif",
        "method": "bilinear",
        "dtype": "float32",
        "nodata": FLOAT_NODATA
    },
    {
        "src": "plan_curvature.tif",
        "dst": "plan_curvature.tif",
        "method": "bilinear",
        "dtype": "float32",
        "nodata": FLOAT_NODATA
    },
    {
        "src": "profile_curvature.tif",
        "dst": "profile_curvature.tif",
        "method": "bilinear",
        "dtype": "float32",
        "nodata": FLOAT_NODATA
    },
    {
        "src": "surface_roughness.tif",
        "dst": "surface_roughness.tif",
        "method": "bilinear",
        "dtype": "float32",
        "nodata": FLOAT_NODATA
    },
    {
        "src": "topographic_relief.tif",
        "dst": "topographic_relief.tif",
        "method": "bilinear",
        "dtype": "float32",
        "nodata": FLOAT_NODATA
    },
    {
        "src": "twi.tif",
        "dst": "twi.tif",
        "method": "bilinear",
        "dtype": "float32",
        "nodata": FLOAT_NODATA
    },
    {
        "src": "rainfall.tif",
        "dst": "rainfall.tif",
        "method": "bilinear",
        "dtype": "float32",
        "nodata": FLOAT_NODATA
    },
    {
        "src": "ndvi.tif",
        "dst": "ndvi.tif",
        "method": "bilinear",
        "dtype": "float32",
        "nodata": FLOAT_NODATA
    },
    {
        "src": "land_use.tif",
        "dst": "land_use.tif",
        "method": "nearest",
        "dtype": "uint8",
        "nodata": BYTE_NODATA
    },
    {
        "src": "lithology.tif",
        "dst": "lithology.tif",
        "method": "nearest",
        "dtype": "uint8",
        "nodata": BYTE_NODATA
    },
    {
        "src": "dist_to_fault.tif",
        "dst": "dist_to_fault.tif",
        "method": "nearest",
        "dtype": "uint32",
        "nodata": UINT32_NODATA
    },
    {
        "src": "dist_to_river.tif",
        "dst": "dist_to_river.tif",
        "method": "nearest",
        "dtype": "uint32",
        "nodata": UINT32_NODATA
    },
    {
        "src": "landslide_locations.tif",
        "dst": "landslide_locations.tif",
        "method": "nearest",
        "dtype": "uint8",
        "nodata": BYTE_NODATA
    }
]

RESAMPLING = {
    "bilinear": Resampling.bilinear,
    "nearest": Resampling.nearest
}


# =====================================================
# 3. 预检查：防止覆盖和缺失文件
# =====================================================

print("========== 正式处理预检查 ==========")

for job in JOBS:
    src_path = DATA / job["src"]
    dst_path = OUT / job["dst"]

    if not src_path.exists():
        raise FileNotFoundError(
            f"原始文件不存在：{src_path}"
        )

    if dst_path.exists():
        raise FileExistsError(
            f"正式输出文件已经存在，为防止覆盖而停止：{dst_path}"
        )

    if not src_path.is_file():
        raise ValueError(f"不是有效文件：{src_path}")

    with rasterio.open(src_path) as src:
        if src.crs is None:
            raise ValueError(
                f"原始文件缺少CRS：{job['src']}"
            )

        if src.nodata is None:
            raise ValueError(
                f"原始文件未定义NoData：{job['src']}"
            )

print("16个输入文件检查通过。")
print("正式输出文件不存在，不会覆盖已有文件。")


# =====================================================
# 4. 通用栅格处理函数
# =====================================================

def process_normal(job):

    src_path = DATA / job["src"]
    dst_path = OUT / job["dst"]

    temp_path = OUT / (job["dst"] + ".tmp.tif")

    if temp_path.exists():
        raise FileExistsError(
            f"临时文件已存在，请先检查：{temp_path}"
        )

    print(f"\n正在处理：{job['src']}")

    try:
        with rasterio.open(src_path) as src:

            destination = np.full(
                (HEIGHT, WIDTH),
                job["nodata"],
                dtype=job["dtype"]
            )

            reproject(
                source=rasterio.band(src, 1),
                destination=destination,

                src_transform=src.transform,
                src_crs=src.crs,
                src_nodata=src.nodata,

                dst_transform=DST_TRANSFORM,
                dst_crs=DST_CRS,
                dst_nodata=job["nodata"],

                resampling=RESAMPLING[job["method"]],
                init_dest_nodata=True
            )

            profile = {
                "driver": "GTiff",
                "width": WIDTH,
                "height": HEIGHT,
                "count": 1,
                "dtype": job["dtype"],
                "crs": DST_CRS,
                "transform": DST_TRANSFORM,
                "nodata": job["nodata"],
                "compress": "LZW"
            }

            with rasterio.open(
                temp_path, "w", **profile
            ) as dst:

                dst.write(destination, 1)

                dst.update_tags(
                    source_file=job["src"],
                    resampling=job["method"],
                    target_crs="EPSG:4547",
                    target_resolution="30m"
                )

        # 临时文件写完后，原子重命名
        temp_path.replace(dst_path)

        print(f"完成：{job['dst']}")

    except Exception:
        if temp_path.exists():
            temp_path.unlink()
        raise


# =====================================================
# 5. 坡向特殊处理
# =====================================================

def process_aspect():

    src_path = DATA / "aspect.tif"
    dst_path = OUT / "aspect.tif"
    temp_path = OUT / "aspect.tif.tmp.tif"

    if dst_path.exists() or temp_path.exists():
        raise FileExistsError(
            "aspect输出或临时文件已存在，请检查。"
        )

    print("\n正在特殊处理：aspect.tif")

    try:
        with rasterio.open(src_path) as src:

            arr = src.read(1).astype(np.float32)

            valid = np.isfinite(arr)

            if src.nodata is not None:
                valid &= arr != src.nodata

            # 平坦区域：-1
            flat = valid & np.isclose(arr, -1.0)

            # 正常角度区域
            angle_valid = valid & ~flat

            if np.any(
                angle_valid & ((arr < 0) | (arr >= 360))
            ):
                raise ValueError(
                    "aspect存在非预期角度值，请检查原始数据。"
                )

            # 将角度转换为正弦、余弦
            sin_src = np.full(
                arr.shape,
                FLOAT_NODATA,
                dtype=np.float32
            )

            cos_src = np.full(
                arr.shape,
                FLOAT_NODATA,
                dtype=np.float32
            )

            radians = np.deg2rad(arr[angle_valid])

            sin_src[angle_valid] = np.sin(radians)
            cos_src[angle_valid] = np.cos(radians)

            sin_dst = np.full(
                (HEIGHT, WIDTH),
                FLOAT_NODATA,
                dtype=np.float32
            )

            cos_dst = np.full(
                (HEIGHT, WIDTH),
                FLOAT_NODATA,
                dtype=np.float32
            )

            vector_args = {
                "src_transform": src.transform,
                "src_crs": src.crs,
                "src_nodata": FLOAT_NODATA,
                "dst_transform": DST_TRANSFORM,
                "dst_crs": DST_CRS,
                "dst_nodata": FLOAT_NODATA,
                "resampling": Resampling.bilinear,
                "init_dest_nodata": True
            }

            reproject(
                source=sin_src,
                destination=sin_dst,
                **vector_args
            )

            reproject(
                source=cos_src,
                destination=cos_dst,
                **vector_args
            )

            # 平坦区域采用最近邻单独重采样
            flat_src = np.full(
                arr.shape,
                255,
                dtype=np.uint8
            )

            flat_src[valid] = 0
            flat_src[flat] = 1

            flat_dst = np.full(
                (HEIGHT, WIDTH),
                255,
                dtype=np.uint8
            )

            reproject(
                source=flat_src,
                destination=flat_dst,

                src_transform=src.transform,
                src_crs=src.crs,
                src_nodata=255,

                dst_transform=DST_TRANSFORM,
                dst_crs=DST_CRS,
                dst_nodata=255,

                resampling=Resampling.nearest,
                init_dest_nodata=True
            )

            result = np.full(
                (HEIGHT, WIDTH),
                FLOAT_NODATA,
                dtype=np.float32
            )

            vector_valid = (
                (sin_dst != FLOAT_NODATA)
                & (cos_dst != FLOAT_NODATA)
                & np.isfinite(sin_dst)
                & np.isfinite(cos_dst)
            )

            magnitude = np.hypot(
                sin_dst,
                cos_dst
            )

            vector_valid &= magnitude > 1e-6

            # 还原坡向
            angles = (
                np.degrees(
                    np.arctan2(
                        sin_dst[vector_valid],
                        cos_dst[vector_valid]
                    )
                ) + 360.0
            ) % 360.0

            result[vector_valid] = angles

            # 平坦区域恢复为-1
            result[flat_dst == 1] = -1.0

            profile = {
                "driver": "GTiff",
                "width": WIDTH,
                "height": HEIGHT,
                "count": 1,
                "dtype": "float32",
                "crs": DST_CRS,
                "transform": DST_TRANSFORM,
                "nodata": FLOAT_NODATA,
                "compress": "LZW"
            }

            with rasterio.open(
                temp_path, "w", **profile
            ) as dst:

                dst.write(result, 1)

                dst.update_tags(
                    source_file="aspect.tif",
                    resampling="circular_sin_cos_bilinear",
                    flat_value="-1"
                )

        temp_path.replace(dst_path)

        print("完成：aspect.tif")

    except Exception:
        if temp_path.exists():
            temp_path.unlink()
        raise


# =====================================================
# 6. 执行正式处理
# =====================================================

print("\n========== 开始正式批量处理 ==========")

completed = []

try:

    for job in JOBS:
        process_normal(job)
        completed.append(job["dst"])

    process_aspect()
    completed.append("aspect.tif")

except Exception as exc:

    print("\n处理发生错误，已停止后续任务。")
    print("错误信息：", repr(exc))
    print("已完成文件：", completed)

    raise


# =====================================================
# 7. 正式输出验收
# =====================================================

print("\n========== 正式输出验收 ==========")

report = []

for job in JOBS:

    path = OUT / job["dst"]

    with rasterio.open(path) as ds:

        if ds.crs != DST_CRS:
            raise ValueError(f"CRS检查失败：{job['dst']}")

        if ds.width != WIDTH or ds.height != HEIGHT:
            raise ValueError(f"尺寸检查失败：{job['dst']}")

        if not np.allclose(
            tuple(ds.bounds),
            EXPECTED_BOUNDS,
            atol=1e-6
        ):
            raise ValueError(f"范围检查失败：{job['dst']}")

        if not np.allclose(
            ds.res,
            (30, 30),
            atol=1e-9
        ):
            raise ValueError(f"分辨率检查失败：{job['dst']}")

        valid = ds.read_masks(1) > 0
        values = ds.read(1)[valid]

        if values.size == 0:
            raise ValueError(f"没有有效像元：{job['dst']}")

        row = {
            "file": job["dst"],
            "source": job["src"],
            "method": job["method"],
            "crs": ds.crs.to_string(),
            "width": ds.width,
            "height": ds.height,
            "resolution": "30x30",
            "valid_pixels": int(valid.sum()),
            "nodata_pixels": int((~valid).sum()),
            "minimum": float(values.min()),
            "maximum": float(values.max()),
            "mean": float(values.astype(np.float64).mean())
        }

        report.append(row)

        print(
            f"{job['dst']}: "
            f"有效={row['valid_pixels']}, "
            f"NoData={row['nodata_pixels']}, "
            f"范围={row['minimum']:.6f}~{row['maximum']:.6f}"
        )


# 坡向单独检查
aspect_path = OUT / "aspect.tif"

with rasterio.open(aspect_path) as ds:

    valid = ds.read_masks(1) > 0
    values = ds.read(1)[valid]

    normal = values[values >= 0]
    flat_count = int(np.sum(values == -1))

    if np.any(normal >= 360) or np.any(normal < 0):
        raise ValueError("坡向角度范围检查失败。")

    if np.any(values < 0):
        if not np.all(values[values < 0] == -1):
            raise ValueError("坡向存在非预期负值。")

    report.append({
        "file": "aspect.tif",
        "source": "aspect.tif",
        "method": "sin_cos_bilinear",
        "crs": ds.crs.to_string(),
        "width": ds.width,
        "height": ds.height,
        "resolution": "30x30",
        "valid_pixels": int(valid.sum()),
        "nodata_pixels": int((~valid).sum()),
        "minimum": float(values.min()),
        "maximum": float(values.max()),
        "mean": float(values.astype(np.float64).mean())
    })

    print(
        f"aspect.tif: 有效={int(valid.sum())}, "
        f"平坦区域={flat_count}, "
        f"正常坡向范围={normal.min():.6f}~{normal.max():.6f}"
    )


# =====================================================
# 8. 保存处理报告
# =====================================================

report_path = OUT / "processing_report.csv"

fieldnames = [
    "file",
    "source",
    "method",
    "crs",
    "width",
    "height",
    "resolution",
    "valid_pixels",
    "nodata_pixels",
    "minimum",
    "maximum",
    "mean"
]

with open(
    report_path,
    "w",
    newline="",
    encoding="utf-8-sig"
) as f:

    writer = csv.DictWriter(
        f,
        fieldnames=fieldnames
    )

    writer.writeheader()
    writer.writerows(report)


# =====================================================
# 9. 结束
# =====================================================

print("\n========== 正式处理完成 ==========")

print("正式输出目录：", OUT)
print("正式栅格数量：", len(report))
print("处理报告：", report_path)

print("\n原始数据未修改。")
