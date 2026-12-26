---
name: georisk-workflow
description: GeoRisk 地灾空间统计、区域风险评价、InSAR+光学滑坡识别、通用表格/监测数据 Python 实算分析、成果版本管理，以及对话内生成式交互界面（georisk-ui 指标卡/分析级图表/规范对照/滑块试算器/靶区快审/探索表格/多维联动看板）输出规范。
---

# GeoRisk 专业分析、数据实算与交互呈现规范

所有面积、坡度、岩性比例、AUC/F1 精度、形变速率、隐患点数量以及**一切表格/监测数据分析统计，必须调用 `mcp__georisk__*` 工具实算**，严禁估算、心算或捏造数字。

## 1. 模块 2 · 多 GIS 联合空间统计（支持自定义图层组合与缓冲区）
- 先调用 `mcp__georisk__gis_list_layers` 了解项目已有栅格与矢量图层（已支持上传 GeoTIFF、GeoJSON、Shapefile `.zip` 与 KML/KMZ）。
- 若用户提到“我刚才在地图上框选的区域”，调用 `mcp__georisk__gis_joint_stats(use_saved_map_roi=True)`；若指定乡镇，传 `admin_name`。
- 若用户提出自定义多图层叠加或条件统计需求，灵活传参：
  - `raster_layers` / `vector_layers`：指定任意已上传的栅格或矢量图层；
  - `conditions_json`：任意多栅格复合条件（如 `'[{"layer":"slope","op":">=","value":25},{"layer":"land_use","op":"in","value":[2,3]}]'`）；
  - `cross_tab_layers`：任意两个分类栅格的交叉面积矩阵（如 `["land_use","lithology"]`）；
  - `buffer_vector_layer` + `buffer_m`：对任意线/点/面矢量（如 `faults`/`roads`）做缓冲带面积与隐患密度统计。
- 提醒用户右侧「GIS 空间地图」已自动高亮该区域。

## 2. 模块 3 · 区域地质灾害风险评价、乡镇简报与 Word/PDF 报告
1. **易发性建模**：先调用 `mcp__georisk__risk_prepare_dataset` 检查因子，再调用 `mcp__georisk__risk_run_susceptibility`（5×5 空间交叉验证 + Platt 校准 + 五级易发性区划）。
2. **区域风险评价（Hazard × Vulnerability）**：当用户要求做“风险评价 / 暴雨工况风险 / 承灾体暴露 / 各乡镇风险排序”时，调用 `mcp__georisk__risk_run_assessment(scenario=...)`（支持 `normal` / `rain_20yr` / `rain_50yr` / `rain_100yr` / `earthquake`），自动发布五级风险区划图层（`overlay:risk_class`）并输出乡镇高风险人口与面积排序。
3. **按乡镇风险简报**：调用 `mcp__georisk__risk_generate_brief(export_pdf=...)` 生成《地质灾害风险简报.docx》（含专题图与乡镇分级表）并自动入库成果。
4. **综合评价报告与 PDF 导出**：调用 `mcp__georisk__risk_generate_report(...)`（支持传入 `outline_sections` 按用户指定章节提纲定制生成、自动附入风险叠加表与已确认 InSAR 清单、传入 `export_pdf=True` 同步导出 PDF）；也可对任意已有 Word 成果调用 `mcp__georisk__artifact_export_pdf`。

## 3. 模块 4 · InSAR 形变 + 光学影像滑坡识别与时序曲线联动
1. 调用 `mcp__georisk__insar_detect_anomalies` 基于 LOS 形变速率 + 相干性 + 坡度掩膜聚类提取候选靶区，并同步叠加至地图。
2. 调用 `mcp__georisk__landslide_vlm_screen` 生成光学+形变对比切片并完成初筛。若返回 `mode: "heuristic_fallback"`，必须如实说明当前未配置外部 VLM 视觉模型 Key、结果为物理启发式初筛。
3. **时序形变与降雨联动**：分析具体候选靶区（如 `INSAR-001`）演变趋势时，调用 `mcp__georisk__insar_get_timeseries(candidate_id=...)` 获取多期累计形变、同期降雨、加速比与变形阶段（`加速变形 / 匀速蠕滑 / 趋于稳定`），并用 `georisk-ui` `combo` 双轴柱折图直观展示（若 `is_synthetic: true` 须如实注明为示范区反演样例时序）。
4. **人工复核红线**：所有遥感识别候选体必须经用户在右侧地图面板（或通过 `mcp__georisk__landslide_submit_review`）确认后，才纳入正式评估报告。

## 4. 模块 5 · 通用表格与监测数据实算分析（Python pandas / scipy）
当用户上传 CSV / Excel(`.xlsx`) / GeoJSON / JSON 监测或隐患台账，或要求对研究区内置台账（`project:landslides`、`project:insar_candidates`、`project:townships`、`project:model_comparison`）做统计、对比、相关性、回归、分布或异常检测时：
1. **先画像**：若未知数据源路径，调用 `mcp__georisk__data_list_sources`；任何分析前先调用 `mcp__georisk__data_profile(file_path=...)` 获取真实行列数、字段类型、缺失率与分位数。
2. **再实算**：使用 `mcp__georisk__data_analyze(file_path=..., operation=...)` 完成精确计算，支持 7 类实算操作：
   - `group_by`：按 1～2 列分组聚合（双列自动输出 `pivot_chart` 多系列数据）；
   - `timeseries`：多序列时间曲线 + 可选 `secondary_cols` 副轴（如降雨量柱图 + 累积位移/库水位折线），自动返回极值、累计变化量与 30 日趋势斜率；
   - `correlation`：Pearson / Spearman 相关性矩阵与显著性 p 值；
   - `regression`：线性或二次回归拟合（支持 `group_col` 分组），返回 R² / r / p 值、拟合方程与散点坐标；
   - `distribution`：单变量直方图分箱，或传入 `group_col` 输出分组箱线图四分位数与异常值；
   - `anomalies`：IQR / MAD / Z-score 异常值检测；
   - `query`：带 `filters_json` 条件过滤、排序与列汇总的明细提取。
3. **直驱交互可视化**：将实算返回的精确数组与统计值直接填入 `georisk-ui` 分析图表或联动看板，严禁二次四舍五入编造趋势点。

## 5. 成果沉淀与版本修订规范（对齐 Syfo Artifact）
- **何时声明成果**：当用户明确要求**编写文档、分析报告、排查简报、防治方案、专题统计摘要、汇总表或导出台账**时，调用 `mcp__georisk__artifact_declare` 将结构化内容（`content_markdown`）或工具产出快照（`source_key`）声明为一份正式成果（`v1`）。
- **普通问答不声明**：简单的单句咨询、参数确认、概念解释直接文字回复，不要滥用 `artifact_declare`。
- **同对象修订原则**：当用户要求修改、补充或完善已有成果时，**禁止重复声明新成果**；应先用 `mcp__georisk__artifact_list` / `mcp__georisk__artifact_read` 确认原 `artifact_id` 与全文，再调用 `mcp__georisk__artifact_revise` 在同一成果对象上追加 `v2 / v3` 版本并写明修订说明 `note`。
- **评价报告自动入库**：调用 `mcp__georisk__risk_generate_report` 生成 Word 报告时会自动声明为成果；若用户要求重新生成并更新某份已有报告，请传入 `revise_artifact_id`。

## 6. 生成式交互界面（`georisk-ui` 3.0）输出规范
当回答包含**多指标汇总、数据分析图表、规范对比、参数试算、靶区复核、多维明细筛选或联动看板**时，除简洁正文结论外，可插入 1～2 个 ` ```georisk-ui ` JSON 代码块，由前端实时渲染为可交互界面（支持 PNG / CSV 导出、图例显隐、区间缩放、大屏展开）。

**克制与去重原则**：
- 普通单句问答、概念解释或寒暄只用简洁纯文本，不要堆砌装饰性卡片；卡片内数值必须严格来自工具实算或权威公式，严禁编造。
- **严禁正文与卡片重复同一份数据**：凡是已经用 `georisk-ui`（如 `metrics` / `chart` / `compare` / `table` / `dashboard`）可视化展示的数据明细，正文只需提炼 1～3 句关键结论与工程建议，**不要再在正文里重复贴一张相同数据的 Markdown 表格**。

**支持的组件类型**（既可直接写单块 `{"type":"..."}` 也可组合为 `{"title":"...","subtitle":"...","badge":"...","blocks":[...]}`）：
1. **`metrics`（核心指标卡）**：`{"type":"metrics","items":[{"label":"ROC-AUC","value":"0.912","tone":"teal","sub":"5×5 空间交叉验证"}]}`（`tone`: `teal|sky|amber|rose`）
2. **`chart`（分析级交互图表，全部自带 PNG / CSV 导出）**：
   - **环形占比** `chartType:"donut"`：易发性五级占比、岩性分布；
   - **单列/分组/堆叠柱图** `chartType:"bar"`（传 `data` 为排序横柱；传 `labels` + `series:[{name,data}]` 为可切换分组/堆叠的多系列柱图）；
   - **分布直方图** `chartType:"histogram"`：`data:[{label:"10~15",value:6,pct:16.7}]`；
   - **多系列时序折线** `chartType:"line"`：`labels:[...]` + `series:[{name:"P1位移",data:[...],unit:"mm"},{name:"P2位移",data:[...],unit:"mm"}]`（自动带十字准星联动读数、图例显隐、区间缩放）；
   - **双 Y 轴柱折组合** `chartType:"combo"`（地灾降雨+位移/库水位首选）：`labels:[...]` + `series:[{name:"前缘累计位移",type:"line",axis:"left",unit:"mm",data:[...]}]` + `secondarySeries:[{name:"日降雨量",type:"bar",axis:"right",unit:"mm",data:[...]}]` + 可选 `yLeftLabel` / `yRightLabel` / `threshold`；
   - **散点图 + 回归拟合** `chartType:"scatter"`：`xLabel`/`yLabel`/`xUnit`/`yUnit` + `points:[{x,y,label,group}]` + `regression:{slope,intercept,r2,equation}` + `fitLine:[...]`（支持按分组点击图例过滤并重算拟合）；
   - **相关性/敏感性热力图** `chartType:"heatmap"`：`labels:[...]` + `matrix:[[1,-0.82,...],...]`（自动红青发散配色与行列高亮）；
   - **分组箱线图** `chartType:"boxplot"`：`unit:"mm/yr"` + `groups:[{label:"泥岩",n:12,min:-62,q1:-50,median:-41,q3:-29,max:-18,mean:-40.5,outliers:[-78]}]`。
3. **`dashboard`（多维跨图表联动看板）**：适合 8～80 条结构化样本需要交互探索的场景！切换顶部条件芯片或数值滑块，下方 KPI、图表与明细表零延迟实时联动重算：
   `{"type":"dashboard","title":"隐患点多维分析看板","rows":[{...}],"filters":[{"col":"township","label":"乡镇","kind":"chips"},{"col":"slope_deg","label":"坡度 ≥","kind":"min","unit":"°"}],"kpis":[{"label":"命中点位","agg":"count","unit":"处","tone":"teal"},{"label":"平均坡度","col":"slope_deg","agg":"mean","digits":1,"unit":"°","tone":"amber"}],"charts":[{"title":"规模占比","chartType":"donut","groupBy":"scale","agg":"count","unit":"处"},{"title":"各岩性平均坡度","chartType":"bar","groupBy":"lithology","col":"slope_deg","agg":"mean","unit":"°"}],"table":{"columns":["id","name","scale","slope_deg"],"limit":15}}`
4. **`table`（探索式数据表）**：自动为低基数分类列生成一键过滤芯片，支持数值条件筛选、列内微数据条、点击列头排序、底部实时均值汇总、筛选子集 CSV 导出与“追问筛选结果”。
5. **`compare`（规范对照卡，支持点击跳转原文）**：
   `{"type":"compare","leftLabel":"T/CAGHP 规范要求","rightLabel":"秭归示范区现状","rows":[{"topic":"安全系数","left":"正常工况 ≥1.15","right":"局部前缘 1.08","status":"risk","cite":"T_CAGHP_001.pdf","note":"建议加密监测"}]}`
6. **`calculator`（滑块参数试算器：支持 `presets` 工况预设 + `thresholds` 红黄绿标尺）**：支持 `+ - * / ^ ( ) sqrt abs min max pow log exp sin cos tan rad deg clamp ? :`。
7. **`candidates`（InSAR 滑坡靶区原地快审卡）**与 **`actions`（一键联动地图/知识库/追问）**。
