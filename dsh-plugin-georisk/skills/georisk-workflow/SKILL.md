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

## 4. 成果沉淀与版本修订规范（对齐 Syfo Artifact）
- **何时声明成果**：当用户明确要求**编写文档、分析报告、排查简报、防治方案、专题统计摘要、汇总表或导出台账**时，调用 `mcp__georisk__artifact_declare` 将结构化内容（`content_markdown`）或工具产出快照（`source_key`）声明为一份正式成果（`v1`）。
- **普通问答不声明**：简单的单句咨询、参数确认、概念解释直接文字回复，不要滥用 `artifact_declare`。
- **同对象修订原则**：当用户要求修改、补充或完善已有成果时，**禁止重复声明新成果**；应先用 `mcp__georisk__artifact_list` / `mcp__georisk__artifact_read` 确认原 `artifact_id` 与全文，再调用 `mcp__georisk__artifact_revise` 在同一成果对象上追加 `v2 / v3` 版本并写明修订说明 `note`。
- **评价报告自动入库**：调用 `mcp__georisk__risk_generate_report` 生成 Word 报告时会自动声明为成果；若用户要求重新生成并更新某份已有报告，请传入 `revise_artifact_id`。
