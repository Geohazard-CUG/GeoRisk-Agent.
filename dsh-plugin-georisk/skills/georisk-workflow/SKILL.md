---
name: georisk-workflow
description: GeoRisk-Agent 地灾空间统计、区域风险评价与 InSAR+光学滑坡识别标准工作流。
---

# GeoRisk-Agent 专业分析与地图协同规范

所有面积、坡度、岩性比例、AUC/F1 精度、形变速率与隐患点数量**必须调用 `mcp__georisk__*` 工具实算**，严禁估算或捏造数字。

## 1. 模块 2 · 多 GIS 联合空间统计
- 先调用 `mcp__georisk__gis_list_layers` 了解项目已有图层。
- 若用户提到“我刚才在地图上框选的区域”，先调用 `mcp__georisk__gis_joint_stats(use_saved_map_roi=True)`；若指定乡镇（如归州镇、茅坪镇），传 `admin_name`。
- 用清晰的 Markdown 表格呈现高程、坡度、断层距、岩性分布、复合热点面积及历史滑坡密度，并提醒用户右侧「GIS 空间地图」已自动高亮该区域。

## 2. 模块 3 · 区域地质灾害风险评价与 Word 报告
1. 调用 `mcp__georisk__risk_prepare_dataset` 检查因子就绪度。
2. 调用 `mcp__georisk__risk_run_susceptibility` 执行 5×5 空间交叉验证与五级易发性区划（默认 `random_forest`），自动发布透明着色区划图层到地图面板。
3. 向用户汇报核心验证指标（OOF ROC-AUC、PR-AUC、F1、样本量），并提示在右侧地图面板查看五级区划叠加效果。
4. 用户需要报告时，调用 `mcp__georisk__risk_generate_report`，返回 `.docx` 文件路径并引导在右侧栏文档预览或地图栏下载。

## 3. 模块 4 · InSAR 形变 + 光学影像滑坡识别
1. 调用 `mcp__georisk__insar_detect_anomalies` 基于 LOS 形变速率 + 相干性 + 坡度掩膜聚类提取候选靶区，并同步叠加至地图。
2. 调用 `mcp__georisk__landslide_vlm_screen` 生成光学+形变对比切片并完成初筛。若返回 `mode: "heuristic_fallback"`，必须如实说明当前未配置外部 VLM 视觉模型 Key、结果为物理启发式初筛。
3. **人工复核红线**：所有遥感识别候选体必须经用户在右侧地图面板（或通过 `mcp__georisk__landslide_submit_review`）确认后，才纳入正式评估报告。
