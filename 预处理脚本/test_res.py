
from pathlib import Path
import numpy as np
import rasterio
from rasterio.warp import reproject, Resampling
from rasterio.transform import from_origin
from rasterio.crs import CRS

# ---------- 路径 ----------
BASE = Path(
    r"D:\Users\Lenovo\Desktop\QGIS_AI\Landslide_AI_Agent"
)
DATA = BASE / "data"
OUT = DATA / "processed_30m_epsg4547" / "test"

OUT.mkdir(parents=True, exist_ok=True)

# ---------- 目标网格 ----------
DST_CRS = CRS.from_epsg(4547)
WIDTH = 2046
HEIGHT = 1064
RESOLUTION = 30

TRANSFORM = from_origin(
    144098.570019,
    3448713.099478,
    RESOLUTION,
    RESOLUTION
)

# ---------- 试处理配置 ----------
JOBS = [
    ("slope.tif", "slope_test.tif", "bilinear", "float32", -9999.0),
    ("rainfall.tif", "rainfall_test.tif", "bilinear", "float32", -9999.0),
    ("land_use.tif", "land_use_test.tif", "nearest", "uint8", 255),
    ("landslide_locations.tif", "landslide_test.tif", "nearest", "uint8", 255),
]

METHODS = {
    "bilinear": Resampling.bilinear,
    "nearest": Resampling.nearest
}

# ---------- 执行 ----------
for src_name, dst_name, method, dtype, dst_nodata in JOBS:
    src_path = DATA / src_name
    dst_path = OUT / dst_name

    if not src_path.exists():
        raise FileNotFoundError(f"找不到输入文件：{src_path}")

    print(f"\n正在处理：{src_name}")

    with rasterio.open(src_path) as src:
        if src.crs is None:
            raise ValueError(f"{src_name} 没有CRS定义")

        destination = np.full(
            (HEIGHT, WIDTH),
            dst_nodata,
            dtype=dtype
        )

        reproject(
            source=rasterio.band(src, 1),
            destination=destination,
            src_transform=src.transform,
            src_crs=src.crs,
            src_nodata=src.nodata,
            dst_transform=TRANSFORM,
            dst_crs=DST_CRS,
            dst_nodata=dst_nodata,
            resampling=METHODS[method],
            init_dest_nodata=True
        )

        profile = {
            "driver": "GTiff",
            "width": WIDTH,
            "height": HEIGHT,
            "count": 1,
            "dtype": dtype,
            "crs": DST_CRS,
            "transform": TRANSFORM,
            "nodata": dst_nodata,
            "compress": "LZW"
        }

        with rasterio.open(dst_path, "w", **profile) as dst:
            dst.write(destination, 1)
            dst.update_tags(
                source_file=src_name,
                resampling=method,
                processing="30m EPSG:4547 test"
            )

    print(f"完成：{dst_path}")

# ---------- 验收 ----------
print("\n========== 输出检查 ==========")

for _, dst_name, method, _, nodata in JOBS:
    path = OUT / dst_name

    with rasterio.open(path) as ds:
        arr = ds.read(1)
        valid = arr != nodata

        print(f"\n文件：{dst_name}")
        print("CRS：", ds.crs)
        print("尺寸：", ds.width, "×", ds.height)
        print("分辨率：", ds.res)
        print("有效像元：", int(valid.sum()))
        print("NoData像元：", int((~valid).sum()))
        print("重采样：", method)

        if valid.any():
            print("最小值：", float(arr[valid].min()))
            print("最大值：", float(arr[valid].max()))

        if "land_use" in dst_name:
            print("土地利用类别：", np.unique(arr[valid]))

        if "landslide" in dst_name:
            print("滑坡标签类别：", np.unique(arr[valid]))

print("\n试处理完成。原始数据未修改。")
print("\n========== 网格一致性检查 ==========")

from rasterio.transform import array_bounds

files = [
    "slope_test.tif",
    "rainfall_test.tif",
    "land_use_test.tif",
    "landslide_test.tif"
]

for name in files:
    path = OUT / name

    with rasterio.open(path) as ds:
        print(f"\n{name}")
        print("Transform:", ds.transform)
        print("Bounds:", ds.bounds)
        print("CRS:", ds.crs)