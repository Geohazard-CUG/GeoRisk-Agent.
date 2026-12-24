
from pathlib import Path
import numpy as np
import rasterio
from rasterio.warp import reproject, Resampling
from rasterio.transform import from_origin
from rasterio.crs import CRS

# ==============================
# 1. 路径和目标网格
# ==============================

BASE = Path(
    r"D:\Users\Lenovo\Desktop\QGIS_AI\Landslide_AI_Agent"
)

DATA = BASE / "data"
OUT = DATA / "processed_30m_epsg4547" / "standard" / "validation"
OUT.mkdir(parents=True, exist_ok=True)

DST_CRS = CRS.from_epsg(4547)
WIDTH = 2046
HEIGHT = 1064
RES = 30

DST_TRANSFORM = from_origin(
    144098.570019,
    3448713.099478,
    RES,
    RES
)

FLOAT_NODATA = -9999.0
BYTE_NODATA = 255
UINT32_NODATA = 4294967295

# ==============================
# 2. 通用重投影函数
# ==============================

def process_raster(
    src_name,
    dst_name,
    resampling,
    dst_dtype,
    dst_nodata
):
    src_path = DATA / src_name
    dst_path = OUT / dst_name

    if not src_path.exists():
        raise FileNotFoundError(src_path)

    if dst_path.exists():
        raise FileExistsError(
            f"输出文件已存在，为防止覆盖而停止：{dst_path}"
        )

    with rasterio.open(src_path) as src:
        if src.crs is None:
            raise ValueError(f"{src_name} 缺少CRS")

        destination = np.full(
            (HEIGHT, WIDTH),
            dst_nodata,
            dtype=dst_dtype
        )

        reproject(
            source=rasterio.band(src, 1),
            destination=destination,
            src_transform=src.transform,
            src_crs=src.crs,
            src_nodata=src.nodata,
            dst_transform=DST_TRANSFORM,
            dst_crs=DST_CRS,
            dst_nodata=dst_nodata,
            resampling=resampling,
            init_dest_nodata=True
        )

        profile = {
            "driver": "GTiff",
            "width": WIDTH,
            "height": HEIGHT,
            "count": 1,
            "dtype": dst_dtype,
            "crs": DST_CRS,
            "transform": DST_TRANSFORM,
            "nodata": dst_nodata,
            "compress": "LZW"
        }

        with rasterio.open(dst_path, "w", **profile) as dst:
            dst.write(destination, 1)
            dst.update_tags(
                source_file=src_name,
                processing="30m EPSG:4547 validation"
            )

    print(f"完成：{dst_name}")


# ==============================
# 3. 坡向特殊处理
# ==============================

def process_aspect():
    src_path = DATA / "aspect.tif"
    dst_path = OUT / "aspect_test.tif"

    if dst_path.exists():
        raise FileExistsError(dst_path)

    with rasterio.open(src_path) as src:
        if src.crs is None:
            raise ValueError("aspect.tif 缺少CRS")

        arr = src.read(1).astype(np.float32)

        valid = np.isfinite(arr)

        if src.nodata is not None:
            valid &= arr != src.nodata

        # -1代表平坦区域，单独记录
        flat = valid & np.isclose(arr, -1.0)

        # 只对正常角度计算正弦和余弦
        angle_valid = valid & ~flat

        sin_src = np.full(
            arr.shape, FLOAT_NODATA, dtype=np.float32
        )
        cos_src = np.full(
            arr.shape, FLOAT_NODATA, dtype=np.float32
        )

        radians = np.deg2rad(arr[angle_valid])

        sin_src[angle_valid] = np.sin(radians)
        cos_src[angle_valid] = np.cos(radians)

        sin_dst = np.full(
            (HEIGHT, WIDTH), FLOAT_NODATA, dtype=np.float32
        )
        cos_dst = np.full(
            (HEIGHT, WIDTH), FLOAT_NODATA, dtype=np.float32
        )

        common_args = {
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
            **common_args
        )

        reproject(
            source=cos_src,
            destination=cos_dst,
            **common_args
        )

        # 平坦区域掩膜采用最近邻
        flat_src = np.full(
            arr.shape, 255, dtype=np.uint8
        )
        flat_src[valid] = 0
        flat_src[flat] = 1

        flat_dst = np.full(
            (HEIGHT, WIDTH), 255, dtype=np.uint8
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
        )

        magnitude = np.hypot(sin_dst, cos_dst)

        vector_valid &= magnitude > 1e-6

        # 还原0至360度坡向
        angles = (
            np.degrees(
                np.arctan2(
                    sin_dst[vector_valid],
                    cos_dst[vector_valid]
                )
            ) + 360.0
        ) % 360.0

        result[vector_valid] = angles

        # 平坦区域仍然使用-1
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

        with rasterio.open(dst_path, "w", **profile) as dst:
            dst.write(result, 1)
            dst.update_tags(
                source_file="aspect.tif",
                resampling="circular sin-cos bilinear",
                flat_value="-1"
            )

    print("完成：aspect_test.tif")


# ==============================
# 4. 执行特殊栅格试处理
# ==============================

JOBS = [
    (
        "elevation_clean.tif",
        "elevation_test.tif",
        Resampling.bilinear,
        "float32",
        FLOAT_NODATA
    ),
    (
        "lithology.tif",
        "lithology_test.tif",
        Resampling.nearest,
        "uint8",
        BYTE_NODATA
    ),
    (
        "dist_to_fault.tif",
        "dist_to_fault_test.tif",
        Resampling.nearest,
        "uint32",
        UINT32_NODATA
    ),
    (
        "dist_to_river.tif",
        "dist_to_river_test.tif",
        Resampling.nearest,
        "uint32",
        UINT32_NODATA
    )
]

for job in JOBS:
    process_raster(*job)

process_aspect()

# ==============================
# 5. 输出检查
# ==============================

print("\n========== 特殊栅格验收 ==========")

for path in sorted(OUT.glob("*_test.tif")):
    with rasterio.open(path) as ds:
        arr = ds.read(1)
        valid = ds.read_masks(1) > 0

        print(f"\n文件：{path.name}")
        print("CRS：", ds.crs)
        print("尺寸：", ds.width, "×", ds.height)
        print("分辨率：", ds.res)
        print("范围：", ds.bounds)
        print("有效像元：", int(valid.sum()))
        print("NoData像元：", int((~valid).sum()))

        if valid.any():
            values = arr[valid]
            print("最小值：", float(values.min()))
            print("最大值：", float(values.max()))

            if "lithology" in path.name:
                print("岩性类别：", np.unique(values))

            if "aspect" in path.name:
                print(
                    "平坦区域像元：",
                    int(np.sum(values == -1))
                )
                print(
                    "正常坡向范围：",
                    float(values[values >= 0].min())
                    if np.any(values >= 0) else None,
                    float(values.max())
                )

            if "dist_to_" in path.name:
                print("距离唯一值：", np.unique(values))

print("\n特殊栅格试处理完成。")
