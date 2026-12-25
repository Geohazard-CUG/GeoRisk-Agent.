---
name: georisk-workflow
description: GeoRisk 地灾空间统计、区域风险评价、InSAR+光学滑坡识别、成果版本管理，以及对话内生成式交互界面（georisk-ui 指标卡/图表/对比卡/滑块试算器/靶区快审卡）输出规范。
---

# GeoRisk 专业分析与地图协同规范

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

## 5. 生成式交互界面（`georisk-ui`）输出规范
当回答包含**多指标汇总、数据分布/排名、规范与现状对比、参数敏感性/安全系数/降雨阈值试算、或 InSAR 滑坡靶区复核**时，除简洁正文结论外，可插入 1～2 个 ` ```georisk-ui ` JSON 代码块，由前端实时渲染为可交互界面。

**克制与去重原则**：
- 普通单句问答、概念解释或寒暄只用简洁纯文本，不要堆砌装饰性卡片；卡片内数值必须严格来自工具实算或权威公式，严禁编造。
- **严禁正文与卡片重复同一份数据**：凡是已经用 `georisk-ui`（如 `metrics` / `chart` / `compare` / `table`）可视化展示的数据明细，正文只需提炼 1～3 句关键结论与工程建议，**不要再在正文里重复贴一张相同数据的 Markdown 表格**。

**支持的组件类型**（既可直接写单块 `{"type":"..."}` 也可组合为 `{"title":"...","subtitle":"...","badge":"...","blocks":[...]}`）：
1. **`metrics`（核心指标卡）**：`{"type":"metrics","items":[{"label":"ROC-AUC","value":"0.912","tone":"teal","sub":"5×5 空间交叉验证"}]}`（`tone`: `teal|sky|amber|rose`）
2. **`chart`（交互图表）**：
   - 环形占比 `chartType:"donut"`（适合易发性五级占比、岩性分布，极低/低/中/高/极高自动配色）
   - 排序柱图 `chartType:"bar"`（带降序切换）
   - 趋势/阈值折线 `chartType:"line"`（支持 `threshold:{"value":80,"label":"橙色预警"}`）
   - 示例：`{"type":"chart","chartType":"donut","unit":"%","centerLabel":"全区面积","centerValue":"120 km²","data":[{"label":"极高","value":12.4},{"label":"高","value":21.8}]}`
3. **`compare`（规范对照卡，支持点击跳转原文）**：
   `{"type":"compare","leftLabel":"T/CAGHP 规范要求","rightLabel":"秭归示范区现状","rows":[{"topic":"安全系数","left":"正常工况 ≥1.15","right":"局部前缘 1.08","status":"risk","cite":"T_CAGHP_001.pdf","note":"建议加密监测"}]}`（`status`: `ok|warn|risk|info`）
4. **`calculator`（滑块参数试算器：支持一键工况预设 `presets` + 自动分级红线标尺 `thresholds`/`gauge` + 安全数学表达式 `+ - * / ^ ( ) sqrt abs min max pow log exp sin cos tan rad deg clamp ? :`）**：
   - 强烈建议附带 2～3 个典型工程工况预设 `presets`（如常规干燥 / 暴雨饱和 / 库水位骤降）和 `thresholds`（前端自动渲染红黄绿分级标尺与实时滑动指针）。
   - 示例：`{"type":"calculator","title":"无限斜坡安全系数试算","presets":[{"label":"常规工况","values":{"alpha":28,"phi":26,"c":12,"z":3}},{"label":"暴雨饱和","values":{"alpha":28,"phi":20,"c":6,"z":3}},{"label":"陡坡危岩","values":{"alpha":42,"phi":24,"c":8,"z":4}}],"inputs":[{"id":"alpha","label":"坡角 α","min":10,"max":55,"step":1,"default":28,"unit":"°"},{"id":"phi","label":"内摩擦角 φ","min":12,"max":42,"step":1,"default":26,"unit":"°"},{"id":"c","label":"黏聚力 c","min":0,"max":40,"step":1,"default":12,"unit":"kPa"},{"id":"z","label":"滑面深度 z","min":1,"max":12,"step":0.5,"default":3,"unit":"m"}],"outputs":[{"label":"安全系数 Fs","expr":"(c + 20 * z * pow(cos(rad(alpha)), 2) * tan(rad(phi))) / (20 * z * sin(rad(alpha)) * cos(rad(alpha)))","digits":2,"thresholds":[{"lt":1.05,"label":"欠稳定","tone":"rose"},{"lt":1.15,"label":"基本稳定","tone":"amber"},{"gte":1.15,"label":"稳定","tone":"teal"}]}],"applyPrompt":"请结合当前试算参数（坡角 {{alpha}}°、内摩擦角 {{phi}}°、黏聚力 {{c}} kPa、滑深 {{z}} m）评估研究区高陡斜坡失稳风险。"}`
5. **`candidates`（InSAR 滑坡靶区原地快审卡，支持直接地图定位与确认/误报）**：
   `{"type":"candidates","items":[{"candidate_id":"INSAR-001","peak_vel_mm_yr":-38.2,"area_km2":0.14,"mean_slope_deg":28.5,"vlm_confidence":0.86,"chip_filename":"chip_INSAR-001.png","vlm_summary":"前缘沉降显著"}]}`
6. **`table`（可搜索排序数据表）**：`{"type":"table","columns":["区域","面积(km²)","滑坡密度"],"rows":[["归州镇",24.5,0.42]]}`
7. **`actions`（一键联动地图/知识库/追问）**：`{"type":"actions","items":[{"label":"在地图高亮易发性图层","action":"open_map","layer":"susceptibility_class","primary":true},{"label":"查看规范原文","action":"open_kb","filename":"T_CAGHP"}]}`
