
import os
import glob
import numpy as np
from osgeo import gdal, osr, ogr

# =====================================================
# 1. 路径配置
# =====================================================

DATA_DIR = r"D:\Users\Lenovo\Desktop\QGIS_AI\data"

CLEAN_DIR = (
    r"D:\Users\Lenovo\Desktop\QGIS_AI"
    r"\Landslide_AI_Agent\output\preprocessing_v1\01_cleaned"
)

TARGET_EPSG = 4490

gdal.UseExceptions()

# 目标 CRS：EPSG:4490
target_srs = osr.SpatialReference()
target_srs.ImportFromEPSG(TARGET_EPSG)

# 尽可能统一轴顺序，避免经纬度轴顺序影响比较
if hasattr(osr, "OAMS_TRADITIONAL_GIS_ORDER"):
    target_srs.SetAxisMappingStrategy(
        osr.OAMS_TRADITIONAL_GIS_ORDER
    )

RASTER_EXTENSIONS = {
    ".tif", ".tiff", ".img", ".vrt"
}

VECTOR_EXTENSIONS = {
    ".shp", ".gpkg", ".geojson", ".json"
}

SENTINEL = np.float32(-3.4028230607370965e38)


# =====================================================
# 2. 工具函数
# =====================================================

def heading(text):
    print("\n" + "=" * 80)
    print(text)
    print("=" * 80)


def get_crs_info(wkt):
    if not wkt:
        return {
            "wkt": None,
            "epsg": None,
            "geographic": None,
            "units": None,
            "same4490": None,
            "description": None
        }

    srs = osr.SpatialReference()

    try:
        result = srs.ImportFromWkt(wkt)
        if result != 0:
            raise ValueError("ImportFromWkt failed")

        if hasattr(osr, "OAMS_TRADITIONAL_GIS_ORDER"):
            srs.SetAxisMappingStrategy(
                osr.OAMS_TRADITIONAL_GIS_ORDER
            )

        srs.AutoIdentifyEPSG()

        epsg = (
            srs.GetAuthorityCode(None)
            or srs.GetAuthorityCode("GEOGCS")
            or srs.GetAuthorityCode("PROJCS")
        )

        geographic = bool(srs.IsGeographic())

        try:
            units = srs.GetLinearUnitsName()
            if geographic:
                units = srs.GetAngularUnitsName()
        except Exception:
            units = None

        try:
            same4490 = bool(srs.IsSame(target_srs))
        except Exception as e:
            same4490 = "比较失败: " + str(e)

        return {
            "wkt": srs.ExportToPrettyWkt(),
            "epsg": epsg,
            "geographic": geographic,
            "units": units,
            "same4490": same4490,
            "description": srs.GetName()
        }

    except Exception as e:
        return {
            "wkt": wkt,
            "epsg": None,
            "geographic": None,
            "units": None,
            "same4490": "解析失败: " + str(e),
            "description": None
        }


def find_files(folder, extensions):
    results = []

    if not os.path.isdir(folder):
        print("目录不存在:", folder)
        return results

    for root, dirs, files in os.walk(folder):
        # 排除常见临时目录
        dirs[:] = [
            d for d in dirs
            if d not in {"__pycache__", ".git"}
        ]

        for filename in files:
            ext = os.path.splitext(filename)[1].lower()

            if ext in extensions:
                results.append(
                    os.path.join(root, filename)
                )

    return sorted(set(results))


# =====================================================
# 3. 栅格检查
# =====================================================

def inspect_raster(path):
    print("\n" + "-" * 80)
    print("栅格:", path)

    ds = gdal.Open(path, gdal.GA_ReadOnly)

    if ds is None:
        print("无法作为栅格打开")
        return

    print("驱动:", ds.GetDriver().ShortName)
    print("尺寸:", ds.RasterXSize, "x", ds.RasterYSize)
    print("波段数:", ds.RasterCount)

    gt = ds.GetGeoTransform(can_return_null=True)

    print("GeoTransform:", gt)

    if gt:
        print("像元宽度:", gt[1])
        print("旋转项 X:", gt[2])
        print("左上角 X:", gt[0])
        print("旋转项 Y:", gt[4])
        print("左上角 Y:", gt[3])
        print("像元高度:", gt[5])

    wkt = ds.GetProjectionRef()

    info = get_crs_info(wkt)

    print("\nCRS名称:", info["description"])
    print("EPSG识别:", info["epsg"])
    print("是否地理坐标系:", info["geographic"])
    print("单位:", info["units"])
    print("与EPSG:4490是否IsSame:", info["same4490"])

    print("\n完整WKT:")
    print(info["wkt"] if info["wkt"] else "无WKT")

    for band_index in range(1, ds.RasterCount + 1):
        band = ds.GetRasterBand(band_index)

        print("\n波段:", band_index)
        print("数据类型:", gdal.GetDataTypeName(band.DataType))

        nodata = band.GetNoDataValue()
        print("NoData:", nodata)

        print("Mask Flags:", band.GetMaskFlags())

        # 只读载入像元，不写入任何数据
        arr = band.ReadAsArray()

        if arr is None:
            print("无法读取像元数组")
            continue

        finite = np.isfinite(arr)

        print("总像元数:", arr.size)
        print("NaN/Inf数量:", int((~finite).sum()))

        if nodata is not None:
            if np.isnan(nodata):
                nodata_mask = np.isnan(arr)
            else:
                nodata_mask = arr == nodata

            print("等于声明NoData的像元数:",
                  int(nodata_mask.sum()))
        else:
            nodata_mask = np.zeros(arr.shape, dtype=bool)
            print("未声明NoData")

        sentinel_count = int((arr == SENTINEL).sum())
        extreme_count = int((arr < -1e30).sum())

        print("精确等于已知Float32哨兵值的数量:",
              sentinel_count)
        print("小于-1e30的像元数:", extreme_count)

        valid_mask = finite & ~nodata_mask

        if valid_mask.any():
            valid = arr[valid_mask]

            print("排除声明NoData后的最小值:",
                  float(valid.min()))
            print("排除声明NoData后的最大值:",
                  float(valid.max()))
            print("排除声明NoData后的均值:",
                  float(valid.mean()))

            # 额外报告排除极端负值后的候选范围
            candidate = valid[valid >= -1e30]

            print("排除极端负值后的候选像元数:",
                  int(candidate.size))

            if candidate.size:
                print("候选最小值:", float(candidate.min()))
                print("候选最大值:", float(candidate.max()))
        else:
            print("没有可统计的有效像元")

    ds = None


# =====================================================
# 4. 矢量检查
# =====================================================

def inspect_vector(path):
    print("\n" + "-" * 80)
    print("矢量:", path)

    ds = ogr.Open(path, 0)

    if ds is None:
        print("无法作为矢量打开")
        return

    print("图层数量:", ds.GetLayerCount())

    for i in range(ds.GetLayerCount()):
        layer = ds.GetLayerByIndex(i)

        print("\n图层名称:", layer.GetName())
        print("要素数量:", layer.GetFeatureCount())
        print("几何类型:",
              ogr.GeometryTypeToName(
                  layer.GetGeomType()
              ))
        print("范围:", layer.GetExtent())

        srs = layer.GetSpatialRef()

        if srs:
            srs_copy = srs.Clone()

            if hasattr(osr, "OAMS_TRADITIONAL_GIS_ORDER"):
                srs_copy.SetAxisMappingStrategy(
                    osr.OAMS_TRADITIONAL_GIS_ORDER
                )

            print("CRS名称:", srs_copy.GetName())
            print("EPSG识别:",
                  srs_copy.GetAuthorityCode(None))
            print("是否地理坐标系:",
                  bool(srs_copy.IsGeographic()))
            print("与EPSG:4490是否IsSame:",
                  bool(srs_copy.IsSame(target_srs)))
            print("完整WKT:")
            print(srs_copy.ExportToPrettyWkt())
        else:
            print("没有空间参考信息")

    ds = None


# =====================================================
# 5. 扫描目录并执行检查
# =====================================================

heading("A. 原始数据目录栅格检查")

rasters = find_files(DATA_DIR, RASTER_EXTENSIONS)

print("找到栅格文件数量:", len(rasters))

for path in rasters:
    inspect_raster(path)


heading("B. 清理结果目录栅格检查")

clean_rasters = find_files(CLEAN_DIR, RASTER_EXTENSIONS)

print("找到清理结果数量:", len(clean_rasters))

for path in clean_rasters:
    inspect_raster(path)


heading("C. 原始数据目录矢量检查")

vectors = find_files(DATA_DIR, VECTOR_EXTENSIONS)

print("找到矢量文件数量:", len(vectors))

for path in vectors:
    inspect_vector(path)


heading("D. 检查结束")

print("本脚本只读打开数据，没有执行任何写入操作。")
print("请保存或复制本次终端输出，供后续核验。")
