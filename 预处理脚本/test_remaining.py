
from pathlib import Path
import numpy as np
import rasterio
from rasterio.warp import reproject, Resampling
from rasterio.transform import from_origin
from rasterio.crs import CRS

BASE = Path(
    r"D:\Users\Lenovo\Desktop\QGIS_AI\Landslide_AI_Agent"
)

DATA = BASE / "data"
OUT = DATA / "processed_30m_epsg4547" / "standard" / "validation"
OUT.mkdir(parents=True, exist_ok=True)

DST_CRS = CRS.from_epsg(4547)
WIDTH, HEIGHT = 2046, 1064
NODATA = -9999.0

DST_TRANSFORM = from_origin(
    144098.570019,
    3448713.099478,
    30,
    30
)

FILES = [
    "curvature.tif",
    "plan_curvature.tif",
    "profile_curvature.tif",
    "surface_roughness.tif",
    "topographic_relief.tif",
    "twi.tif"
]

for filename in FILES:
    src_path = DATA / filename
    dst_path = OUT / filename.replace(".tif", "_test.tif")

    if not src_path.exists():
        raise FileNotFoundError(src_path)

    if dst_path.exists():
        raise FileExistsError(
            f"输出文件已存在，停止以防覆盖：{dst_path}"
        )

    print(f"\n正在处理：{filename}")

    with rasterio.open(src_path) as src:
        if src.crs is None:
            raise ValueError(f"{filename} 缺少CRS")

        dst = np.full(
            (HEIGHT, WIDTH),
            NODATA,
            dtype=np.float32
        )

        reproject(
            source=rasterio.band(src, 1),
            destination=dst,
            src_transform=src.transform,
            src_crs=src.crs,
            src_nodata=src.nodata,
            dst_transform=DST_TRANSFORM,
            dst_crs=DST_CRS,
            dst_nodata=NODATA,
            resampling=Resampling.bilinear,
            init_dest_nodata=True
        )

        profile = {
            "driver": "GTiff",
            "width": WIDTH,
            "height": HEIGHT,
            "count": 1,
            "dtype": "float32",
            "crs": DST_CRS,
            "transform": DST_TRANSFORM,
            "nodata": NODATA,
            "compress": "LZW"
        }

        with rasterio.open(dst_path, "w", **profile) as out:
            out.write(dst, 1)
            out.update_tags(
                source_file=filename,
                resampling="bilinear",
                processing="30m EPSG:4547 validation"
            )

    print(f"完成：{dst_path.name}")

print("\n========== 最后一批栅格验收 ==========")

for filename in FILES:
    dst_path = OUT / filename.replace(".tif", "_test.tif")

    with rasterio.open(dst_path) as ds:
        arr = ds.read(1)
        valid = ds.read_masks(1) > 0

        print(f"\n文件：{dst_path.name}")
        print("CRS：", ds.crs)
        print("尺寸：", ds.width, "×", ds.height)
        print("分辨率：", ds.res)
        print("范围：", ds.bounds)
        print("有效像元：", int(valid.sum()))
        print("NoData像元：", int((~valid).sum()))

        if valid.any():
            print("最小值：", float(arr[valid].min()))
            print("最大值：", float(arr[valid].max()))
            print("均值：", float(arr[valid].mean()))

print("\n全部试处理完成。")
