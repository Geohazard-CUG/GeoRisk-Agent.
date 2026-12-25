"""Generate an optional standalone Excel mapping reference sheet.

The application normally creates a project-specific input/因子映射.xlsx
automatically. This helper only creates a separate reference template and
never replaces the mapping stored in a project.
"""

from __future__ import annotations

from pathlib import Path

import xlwt


ROWS = [
    ("landslide_label", "滑坡标签", "landslide_locations.tif", "0/1标签", "是", "也接受 landslide_locations.shp"),
    ("elevation", "高程", "elevation.tif", "连续型", "是", "核心因子，目标网格首选"),
    ("slope", "坡度", "slope.tif", "连续型", "是", "核心因子"),
    ("aspect", "坡向", "aspect.tif", "自动识别", "是", "0–360°按角度循环编码"),
    ("curvature", "曲率", "curvature.tif", "连续型", "是", ""),
    ("plan_curvature", "平面曲率", "plan_curvature.tif", "连续型", "是", ""),
    ("profile_curvature", "剖面曲率", "profile_curvature.tif", "连续型", "是", ""),
    ("surface_roughness", "地表粗糙度", "surface_roughness.tif", "连续型", "是", ""),
    ("topographic_relief", "地形起伏度", "topographic_relief.tif", "连续型", "是", ""),
    ("twi", "地形湿度指数", "twi.tif", "连续型", "是", ""),
    ("rainfall", "降雨", "rainfall.tif", "连续型", "是", ""),
    ("ndvi", "NDVI", "ndvi.tif", "连续型", "是", ""),
    ("land_use", "土地利用", "land_use.tif", "分类型", "是", "整数分类编码"),
    ("lithology", "岩性", "lithology.tif", "分类型", "是", "整数分类编码"),
    ("dist_to_fault", "距断层距离", "dist_to_fault.tif", "连续型", "是", ""),
    ("dist_to_river", "距河流距离", "dist_to_river.tif", "连续型", "是", ""),
]


def main() -> None:
    output = (
        Path(__file__).resolve().parent.parent
        / "examples"
        / "三峡库区因子映射样例"
        / "因子映射参考模板.xls"
    )
    output.parent.mkdir(parents=True, exist_ok=True)
    workbook = xlwt.Workbook(encoding="utf-8")
    sheet = workbook.add_sheet("因子映射")
    headers = [
        "标准因子代码",
        "标准因子名称",
        "源文件名",
        "因子类型",
        "是否启用",
        "备注",
    ]
    header_style = xlwt.easyxf(
        "font: bold on, colour white; "
        "pattern: pattern solid, fore_colour dark_blue; "
        "alignment: horiz center, vert center;"
    )
    text_style = xlwt.easyxf(
        "alignment: vert center, wrap on;"
    )
    widths = [24, 18, 30, 16, 12, 42]
    for column, (header, width) in enumerate(zip(headers, widths)):
        sheet.write(0, column, header, header_style)
        sheet.col(column).width = 256 * width
    sheet.row(0).height_mismatch = True
    sheet.row(0).height = 520
    for row_index, values in enumerate(ROWS, start=1):
        for column, value in enumerate(values):
            sheet.write(row_index, column, value, text_style)
        sheet.row(row_index).height_mismatch = True
        sheet.row(row_index).height = 430
    sheet.set_panes_frozen(True)
    sheet.set_horz_split_pos(1)
    sheet.set_remove_splits(True)

    help_sheet = workbook.add_sheet("填写说明")
    notes = [
        ("项目", "说明"),
        ("日常使用", "准备工程数据集时系统会自动生成或复用项目内 input/因子映射.xlsx；本文件仅是独立的字段参考模板。"),
        ("用途", "只说明源文件对应哪个标准因子，不读取表格数值作为因子。"),
        ("工作表", "优先读取名为“因子映射”的工作表；也可把有效映射放在第一张表。"),
        ("源文件名", "只填数据目录顶层的实际文件名，不能包含路径；系统只读取这些原始文件。"),
        ("因子类型", "连续型、分类型、0/1标签；坡向填“自动识别”。类型必须与标准因子角色一致。"),
        ("是否启用", "填写是/否（或 TRUE/FALSE、1/0）。停用后该文件默认不参与建模。"),
        ("自定义与忽略", "未知文件填 custom 并在名称列填写自定义名称，或填 ignore 忽略。"),
        ("冲突", "同一因子出现多个启用映射、源文件重复或格式不符时会阻止开始；引用已移除文件的行会跳过。"),
        ("灾害点", "landslide_point.shp 是可选输入，不写进因子映射表；制作完成后明确查看灾害点统计时才会使用。"),
        ("示例数据", "本样例只列三峡库区常用因子和源文件名，不包含任何栅格数据。"),
    ]
    for row_index, (key, value) in enumerate(notes):
        style = header_style if row_index == 0 else text_style
        help_sheet.write(row_index, 0, key, style)
        help_sheet.write(row_index, 1, value, style)
        help_sheet.row(row_index).height_mismatch = True
        help_sheet.row(row_index).height = 520 if row_index else 440
    help_sheet.col(0).width = 256 * 18
    help_sheet.col(1).width = 256 * 92
    workbook.save(str(output))
    print(output)


if __name__ == "__main__":
    main()
