# 滑坡风险评价智能体

一个基于 DeepSeek、QGIS MCP 和本地机器学习模块的滑坡风险评价智能体。
用户可以用自然语言发起任务，系统完成数据检查、样本构建、空间
交叉验证、概率校准、模型训练、整区预测、五级分类和评价图表；
专题图统一在 QGIS“布局预览/出图设计器”中制作和导出。

项目同时保留两种输入方式：

- 对话式：通过 `agent.py` 调用 DeepSeek 和 QGIS MCP。
- 脚本式：通过 `src/landslide_ai_agent/` 中的确定性工作流直接运行。

## 主要能力

- 读取 QGIS 当前工程、图层和栅格信息。
- 构建 30 m 滑坡存在/背景样本。
- 自动发现实际存在的因子；缺少部分因子时使用其余可用因子继续制图。
- 对因子空值和预测阶段缺失因子使用训练样本中位数兜底并记录质量警告。
- 使用 5×5 空间块和 5 折空间交叉验证。
- 对随机森林等分类模型进行先验加权 Platt 概率校准。
- 输出连续发生概率栅格和五级易发性分类栅格。
- 生成 ROC、PR、可靠性曲线、Brier Score、ECE 和特征重要性图表。
- 通过 QGIS“布局预览/出图设计器”配置打印布局并导出专题图。
- 对当前或指定 QGIS 栅格执行绿→红五级离散渲染。
- 支持随机森林、逻辑回归和可选的 XGBoost。
- 每次准备工程数据集时，自动在项目 `input/因子映射.xlsx` 预填当前文件夹的实际文件；支持标准因子、`custom` 自定义因子和 `ignore` 忽略，修改保存后重新读取。
- 支持在制图完成后按需统计灾害点并输出统计表、统计图和叠加专题图；没有灾害点时明确提示，不生成零统计。
- 回答按“当前系统成果 → geopaper 本地知识库 → Tavily 联网检索”的顺序取用资料并保留可信来源链接。
- 对话中的外部工程数据文件夹只会触发“命名 → 新建并切换项目 → 准备工程数据集”，不会直接污染当前项目。
- 预留实例分割模型接口。

## 系统架构

```text
用户自然语言
    ↓
agent.py
    ├── DeepSeek 任务理解与工具选择
    ├── 权限检查和人工确认
    ├── model_tools.py 本地工具适配
    │       ↓
    │   src/landslide_ai_agent/
    │       ├── 样本构建
    │       ├── 模型注册
    │       ├── 空间验证
    │       ├── 概率校准
    │       ├── 概率预测
    │       ├── 五级分类
    │       ├── 可视化
    │       └── 可恢复工作流
    └── QGIS MCP Client
            ↓
        QGIS MCP Plugin
            ↓
        PyQGIS 与 QGIS 工程
```

本地模型和 QGIS 使用不同职责：

- Python 独立环境负责建模、校准、预测和图表。
- QGIS 负责空间数据展示、样式、版面和地图导出。
- 两者通过 QGIS MCP 通信，不要求把机器学习依赖安装进 QGIS Python。

## 项目结构

```text
Landslide_AI_Agent/
├── agent.py                         # 对话入口
├── model_tools.py                   # DeepSeek 工具 Schema 和本地适配
├── modeling.py                      # v1 兼容脚本
├── qgis_tools_inventory.json        # QGIS MCP 工具清单
├── pyproject.toml                   # Python 依赖
├── uv.lock                          # 依赖锁定文件
├── .env.example                     # 环境变量模板
├── src/landslide_ai_agent/
│   ├── config.py
│   ├── samples.py
│   ├── preprocessing.py
│   ├── calibration.py
│   ├── inference.py
│   ├── workflow.py
│   ├── visualization.py
│   ├── mapping.py
│   ├── map_catalog.py
│   └── models/
└── tests/
```

程序目录只保存源码、虚拟环境和运行配置；标准化数据、叠加矢量、成果、
日志和 QGIS 工程都归属各自的独立研究项目，不再从程序目录读取或写入。

开发时以 `src/landslide_ai_agent/` 为主要实现。根目录的部分 `test_*.py`
和预处理脚本是早期实验脚本，不是完整工作流的启动入口。

## 独立研究项目

程序源码和虚拟环境仍然放在 `Landslide_AI_Agent/`；每个研究区则是一个
可独立复制、移动和备份的项目文件夹。默认项目父目录是程序目录同级的
`Projects/`，推荐结构如下：

```text
D:\QGIS_AI\Projects\<项目名>\
├── project.json                    # 项目名称、相对路径、矢量配置
├── project.qgz                     # 当前项目的 QGIS 工程
├── input/                          # 项目内水系、行政边界等矢量
├── data\standard\formal\           # 该项目唯一的标准化数据目录
├── output\<YYYYMMDD_HHMMSS>\       # 每次分析独立的时间戳成果
├── reports\
├── maps\
├── logs\                           # 当前项目的 agent 日志
└── .state\
    ├── landslide_ai.sqlite3        # 可重建索引，不是事实来源
    └── assistant\profile.json      # 当前项目的快捷任务与历史
```

事实来源是 `project.json`、`workflow_manifest.json` 和磁盘上的数据；
项目内的 SQLite 只加速查询。删除 `.state/landslide_ai.sqlite3` 后，重新
打开项目会扫描 `output/*/workflow_manifest.json` 自动重建索引。配置中的
项目矢量使用相对路径，QGIS 保存工程时也写入相对数据源，因此复制或移动
整个项目文件夹后仍可使用。`.env`、`.venv`、DeepSeek 配置和
`.runtime/mcp-temp` 始终留在程序目录，不属于研究数据。

在 QGIS 插件中点击顶部的“项目”按钮，或“配置 → 研究项目管理...”：

- “新建项目”会创建上述目录，可复制一个已有的 `standard/formal` 数据
  目录；也可以建立空白项目，再通过“准备工程数据集”把标准化结果直接
  写入项目的 `data/standard/formal`。
- “打开项目”列出最近项目和 `Projects/` 中扫描到的项目，也可选择任意
  含有效 `project.json` 的文件夹。
- “移除所选项目”只从可见列表移除记录，不删除项目文件夹；以后从
  “打开其他项目...”重新打开即可恢复。

一个 agent 进程始终只绑定一个项目。插件切换项目时会检查 QGIS 未保存
修改并询问是否写入当前项目的 `project.qgz`，随后打开目标项目的
`project.qgz`（没有则新建空白工程），停止旧空闲 agent 并用
`agent.py --ui-protocol --project <项目目录>` 重启。若任务或报告正在执行，
会先要求等待完成或取消。模型没有“切换研究项目”的工具。

命令行必须直接绑定项目：

```powershell
.\.venv\Scripts\python.exe agent.py --project "D:\QGIS_AI\Projects\秭归"
```

也可以用环境变量 `LANDSLIDE_PROJECT_DIR` 指定。未绑定研究项目时，
agent 会明确报错，程序目录不再作为研究区回退路径。

省略 `data_dir` 时只使用当前项目的数据；省略 `output_root` 时写入
`<项目>/output/<时间戳>/`。数据、成果、profile 和日志都只读写当前
项目内部。

## 环境要求

建议环境：

- Windows 10/11
- Python 3.12
- [uv](https://docs.astral.sh/uv/) 0.12 或更高版本
- QGIS 3.28 或更高版本
- DeepSeek API Key
- 首次安装 QGIS MCP 时需要网络

检查命令：

```powershell
python --version
uv --version
```

QGIS 版本可以在 `帮助 → 关于` 中查看。

## 首次安装

### 1. 进入项目目录

```powershell
cd D:\path\to\Landslide_AI_Agent
```

### 2. 安装 Python 依赖

```powershell
uv sync
```

这会根据 `pyproject.toml` 和 `uv.lock` 创建 `.venv`。不要直接把项目的
依赖安装到 QGIS 自带 Python，也不要随意复用其他 Python 环境。

验证环境：

```powershell
uv run python -c "import numpy, pandas, sklearn, rasterio, matplotlib; print('dependencies ok')"
```

### 3. 配置环境变量

复制模板：

```powershell
Copy-Item .env.example .env
```

编辑 `.env`：

```dotenv
DEEPSEEK_API_KEY=your_deepseek_api_key

# 可选：填写本地 QGIS MCP 压缩包或 GitHub 地址
QGIS_MCP_REPO=https://github.com/nkarasiak/qgis-mcp/archive/refs/heads/main.zip

# 可选：geopaper 知识库只读服务（默认值如下）
GEOPAPER_KNOWLEDGE_URL=http://127.0.0.1:5000
# GEOPAPER_KNOWLEDGE_TIMEOUT=10

# 可选：系统成果和本地知识库均无答案时用于联网检索
TAVILY_API_KEY=your_tavily_api_key
# TAVILY_TIMEOUT=15
```

不要把真实 API Key 提交到 Git。

如果使用本地 QGIS MCP 压缩包：

```dotenv
QGIS_MCP_REPO=D:\path\to\qgis-mcp-main.zip
```

未设置 `QGIS_MCP_REPO` 时，`agent.py` 会依次使用：

1. 项目上一级目录中的 `qgis-mcp-main.zip`。
2. GitHub 上的 QGIS MCP 主分支压缩包。

### 4. 安装并启动 QGIS MCP

在 QGIS 中：

1. 打开 `插件 → 管理和安装插件`。
2. 搜索 `QGIS MCP`。
3. 安装插件并重启 QGIS。
4. 打开 QGIS MCP 工具栏图标的下拉菜单，勾选 `Auto-start on startup`。
5. 服务默认监听 `localhost:9876`；勾选后 QGIS 每次启动都会自动开启。

建议验证 QGIS 服务：

```powershell
Test-NetConnection localhost -Port 9876
```

如果 `TcpTestSucceeded` 为 `True`，说明插件端口已经开放。

### 5. 启动 Agent

先在 QGIS 中打开或新建一个独立研究项目，再绑定该项目运行：

```powershell
uv run python agent.py --project "D:\QGIS_AI\Projects\秭归"
```

插件中启动智能体时会自动传入当前项目目录；也可以用环境变量
`LANDSLIDE_PROJECT_DIR` 指定。未绑定项目时 agent 会提示先选择项目，
不再回退到程序目录。

启动成功后应看到：

```text
QGIS MCP 已连接！
QGIS + DeepSeek 智能体启动成功！
```

工具列表中应包含：

```text
list_available_models
list_mappable_layers
run_susceptibility_workflow
render_qgis_raster
execute_qgis_python
```

### 6. 接入 geopaper 地质灾害知识库（可选）

地灾助手通过本机只读 HTTP 接口查询 geopaper 中可用的 Wiki 页面，
不直接读取 `knowledge/wiki/` 文件，也不需要把 geopaper 的依赖装入助手环境。

QGIS 助手窗口打开时会自动查找 geopaper（默认 `D:\geopaper`，也可通过
`GEOPAPER_ROOT` 指定），并使用 geopaper 自己的 `.venv` 启动后台服务；
关闭助手窗口或卸载插件时只关闭由插件启动的服务。若已有手动启动的
geopaper 服务，则直接复用，关闭 QGIS 时不会误关。

默认地址为 `http://127.0.0.1:5000`。如果该端口不可用，插件会自动选择
一个本机空闲端口并在面板日志中显示地址。需要手动覆盖时可在助手 `.env` 中设置：

```dotenv
GEOPAPER_ROOT=D:\geopaper
GEOPAPER_KNOWLEDGE_URL=http://127.0.0.1:5000
GEOPAPER_KNOWLEDGE_TIMEOUT=10
```

工具 `search_knowledge` 为自动执行的只读工具，只查询 `active` 状态
的页面；`archived` 页面不会进入默认回答。它适合回答方法、规范、
适用条件、局限和论文结论等可复用知识。当前工程参数、精度指标和最新成果
仍由当前项目工具、状态库和成果文件回答。

需要导入新论文或规范时，在助手窗口打开期间用浏览器访问
`http://127.0.0.1:5000/knowledge`（如果换了端口，使用面板日志中的地址），
在“资料登记”中上传 PDF 并选择资料类型。助手面板本身只负责查询，不承担上传。

知识咨询会显示为独立的知识回答：绿色正文、论文式首行缩进、默认折叠的
“依据 N 条”入口；展开后可查看页面标题、版本、固定原文片段和原文链接。
执行分析、制图、导出或查询当前工程时，仍使用原有的“状态 + 标题 +
注意事项 + 成果文件”任务回答。

如果知识库中没有相关内容，助手会先说明“当前知识库未收录该内容”，
再允许使用 DeepSeek 自身通用知识补充并标注“不来自当前知识库”，且不附依据；
模型也无法可靠判断时明确说明无法回答。

## 首次验收

启动 Agent 后，依次尝试：

```text
请检查本地模型环境，并读取当前 QGIS 工程信息。
```

预期行为：

- 自动调用 `get_model_environment`。
- 自动调用 `get_project_info` 或 `ping`。
- 返回 Python 版本、依赖状态、工程 CRS 和图层概况。

然后测试目录扫描：

```text
请扫描 input 目录，列出可用于地图叠加的图层和原始 CRS。
```

## 运行完整滑坡易发性工作流

在 Agent 中输入：

```text
请调用 run_susceptibility_workflow，使用 random_forest 完成滑坡易发性分析，
进行空间交叉验证和发生概率校准，使用 quantile 生成五级分类，
并生成评价图表。
```

## 准备工程数据集

独立项目如果没有在创建时复制标准化数据，可在该项目的“功能 → 快速任务
→ 准备工程数据集...”中准备一次，输出固定为项目的
`data/standard/formal/`。空白目录会自动启用，已有数据时不会覆盖。

如果项目还没有统一网格，在 QGIS 助手的“功能 → 快速任务 →
准备工程数据集...”中选择**工程数据文件夹**。系统会自动生成或复用当前
项目内的 `input/因子映射.xlsx`，直接列出该文件夹顶层的实际文件：

1. 已按标准文件名识别的文件自动填好标准因子代码；
2. 未识别或疑似错拼的文件以黄色标记，等待填写标准因子代码、`custom` 或
   `ignore`；
3. 重复映射的文件以橙色标记，必须只保留一个，或把另一个改为自定义因子/
   忽略；
4. 已有项目映射表默认直接复用，不覆盖用户修改；只有点击“重新生成...”
   并确认后才按当前文件夹重新预填。

点击“打开映射表”可用 Excel/WPS 编辑并保存；回到窗口点击“重新读取”，
系统会重新校验并刷新状态。全部识别且核心因子齐全时可直接开始；仍有
待处理、错误、重复或缺少核心因子时会明确列出并阻止开始。映射表只解释
实际栅格文件的对应关系，不会把表格本身作为因子：

1. 系统只扫描该文件夹顶层，不递归子目录；
2. 核心因子为滑坡标签、高程和坡度，三者必须同时存在；滑坡标签接受
   `landslide_locations.tif`、`landslide_label.tif` 和
   `landslide_locations.shp`；
3. 其余标准因子可缺失；错拼只显示疑似建议，不静默改名，同一因子有
   多个候选文件时由用户确认保留项；
4. 未定义栅格可在映射表中改为 `custom`，填写自定义名称并选择连续型
   （默认）或分类型；标准因子的类型由因子角色固定。土地利用、岩性按
   分类型处理，坡向自动区分角度编码与连续值；
5. 目标网格默认优先采用高程，其次坡度，也可在高级选项覆盖。

主窗口不再显示大表格；“目标网格、水系、行政边界和灾害点数据”收在
“更多选项...”中。项目自动生成的映射表包含“因子映射”“填写说明”“检查
摘要”三张工作表，因此不需要另外维护一份固定的样例 Excel。

同一窗口还可选择可选的灾害点 `landslide_point.shp`，或由系统自动发现
数据文件夹顶层同名点文件。点数据会复制到当前项目 `input/`；若已有不同
点文件则拒绝覆盖。制图过程不会自动统计灾害点，只有在制图完成后用户明确
要求“查看灾害点统计情况”时才调用。它读取最新
`prediction/susceptibility_class.tif`，输出
`landslide_point_statistics.csv/json/png` 和 `landslide_point_map.png`；
没有灾害点时不生成零统计。示例目录中的 `landslide_point.shp` 是从滑坡
标签 `label=1` 像元派生的合成功能演示点，不是实地调查数据。

在对话中输入“把桌面上的某工程数据文件夹，作为新研究区数据输入，项目命名
为……”时，插件会先要求确认名称，新建并切换到新项目，再打开以该目录为
数据源的数据准备窗口，并在新项目中自动生成 `input/因子映射.xlsx`。若在
数据准备窗口选择了当前项目外且未授权的文件夹，也会转入同一新建项目流程。
外部目录只记录为新项目的授权源数据，不会绑到当前项目。

滑坡标签栅格必须为 0/1 单波段栅格；Shapefile 标签按要素覆盖范围栅格化
为 1，其余网格为 0。土地利用
和岩性的 0–254 整数编码会原样保留；如果分类栅格使用固定的非整数编码，
系统会自动按数值顺序映射为从 0 开始的连续整数，并在
`dataset_manifest.json` 中保存每个原始值到新编码的对应关系；超过 255
类的数据会被拒绝。坡向为 0–360°（平坦区 -1）时采用正弦/余弦循环处理；
如果提供的是非角度连续分值，则保留为连续栅格并使用双线性重采样，
后续模型直接使用 `aspect_value`，不再做角度转换。

连续因子采用双线性重采样，分类因子和滑坡标签采用最近邻。自定义因子
会使用安全的内部 ID 写入标准目录，用户填写的名称保存在清单中，并用于
报告和特征重要性图。

输出目录固定为当前项目的 `data/standard/formal/`，其中包含统一命名的
因子、`dataset_manifest.json` 和 `processing_report.csv`。已有目录不会被
覆盖。预处理完成后会自动登记为当前研究区的数据，直接点击常用任务中的
“滑坡易发性制图”即可继续使用同一套样本、模型、预测和制图流程。

预处理也可以直接作为本地工具调用：

```json
{
  "source_dir": "原始数据",
  "role_map": {
    "landslide_label": "原始数据/标签.tif",
    "elevation": "原始数据/高程.tif",
    "slope": "原始数据/坡度.tif"
  },
  "custom_factors": [
    {
      "path": "原始数据/土壤类型.tif",
      "label": "土壤类型",
      "type": "categorical"
    }
  ],
  "landslide_point_path": "原始数据/landslide_point.shp",
  "output_dir": "data/standard/formal"
}
```

制图或写入操作前会要求输入：

```text
yes
```

首次运行大约需要数分钟。每次运行默认新建带时间戳的成果目录，保留历史
版本；只有明确要求复用时才传入 `result_policy="reuse"`。成果始终写入
当前项目的 `output/` 目录。

默认成果目录（目录名带运行时间）：

```text
<项目>/output/20261221_101500/
├── workflow_manifest.json
├── samples/
├── cross_validation/
├── model/
├── prediction/
│   ├── susceptibility_probability.tif
│   └── susceptibility_class.tif
├── figures/
├── reports/
│   ├── classification_area_statistics.csv
│   ├── model_metrics.csv
│   ├── evaluation_summary.json
│   └── report_layout.png
```

省略 `output_root` 时，每次运行都会在项目 `output/` 下生成形如
`YYYYMMDD_HHMMSS` 的新目录，不会覆盖或重命名旧成果。
省略 `output_root` 且传入 `result_policy="reuse"` 时，会复用当前研究区、
模型和分类方法下最新的已完成成果；找不到匹配成果时仍会新建时间戳目录。

历史成果不会被删除。QGIS 插件“地图与成果 → 历史记录...”按完成时间
列出当前研究区带时间戳的已完成成果，可以把任一次成果的分类和概率栅格
切换到当前地图；独立地图视图中的“历史记录”下拉框也提供相同能力。
历史列表来自项目现有的 SQLite 状态库 `state.db`，该操作只改变地图显示，
不改变最新成果记录、报告读取的成果或后续运行默认复用的成果。

`run_susceptibility_workflow` 支持可选的 `output_root`。当因子文件集合发生
变化时，可以显式传入新的成果目录。相对路径按当前项目根解析，且必须位于
项目的 `output/` 内，例如：

```json
{
  "model_name": "random_forest",
  "output_root": "output/20261221_partial_factors"
}
```

缺失因子的处理规则：

- 训练前扫描标准化目录，仅使用文件存在且与标签网格一致的因子。
- 单个因子内的空值使用该因子的训练样本中位数插补。
- 已训练模型在后续预测时若遇到因子缺失，则使用训练中位数兜底。
- 被排除、网格不一致和兜底使用的因子都会写入样本元数据、预测元数据和
  工作流清单，不应把结果表述为“完整因子模型”。

## 直接运行分析工作流

如果不使用 DeepSeek，可以直接运行确定性工作流。`WorkflowConfig` 必须
显式传入项目的数据目录和成果目录，不再从程序目录推断默认路径：

```powershell
uv run python -c "from pathlib import Path; from landslide_ai_agent.config import WorkflowConfig; from landslide_ai_agent.workflow import run_analysis_workflow; p=Path(r'D:\QGIS_AI\Projects\秭归'); c=WorkflowConfig(data_dir=p/'data/standard/formal', output_root=p/'output/20261221_101500'); print(run_analysis_workflow(c))"
```

逻辑回归实验：

```powershell
uv run python -c "from pathlib import Path; from landslide_ai_agent.config import WorkflowConfig; from landslide_ai_agent.workflow import run_analysis_workflow; p=Path(r'D:\QGIS_AI\Projects\秭归'); c=WorkflowConfig(data_dir=p/'data/standard/formal', output_root=p/'output/20261221_logistic', model_name='logistic_regression', model_parameters={'C':1.0,'max_iter':2000}); run_analysis_workflow(c)"
```

## 更换模型

模型通过注册表创建，样本构建、校准、预测和制图流程不依赖具体算法。

当前模型：

| 模型 ID | 状态 | 说明 |
|---|---|---|
| `random_forest` | 可用 | 当前主模型 |
| `logistic_regression` | 可用 | 已通过完整流程测试 |
| `xgboost` | 条件可用 | 执行 `uv add xgboost` 后启用 |
| `instance_segmentation` | 接口预留 | 尚未绑定具体网络和训练数据 |

查看模型状态：

```text
请列出当前可用的分析模型及依赖状态。
```

实例分割与逐像元分类不共用概率校准流程。接入实例分割需要额外实现影像块
数据集、对象标注、掩膜推理、对象级置信度校准和矢量结果导出。

## 科学解释与概率校准

原始随机森林使用正负样本约 1:1 训练，其输出不能直接解释为研究区发生
概率。v2 工作流使用空间折外预测和样本逆抽样权重，执行先验加权 Platt
校准。

当前数据下研究区正样本比例约 `3.43%`。校准评价包括：

- ROC AUC
- 平均精度 AP
- Brier Score
- Log Loss
- Expected Calibration Error
- 可靠性曲线

默认五级分类采用 `quantile`，沿用原有面积比例：

```text
极低 15%
低   40%
中   25%
高   15%
极高  5%
```

程序按校准概率从高到低排序并确定 4 个分位断点。不再使用自适应断点，
也不再使用 20% 等比例分级：

```text
极低易发性：score <= t1
低易发性：  t1 < score <= t2
中易发性：  t2 < score <= t3
高易发性：  t3 < score <= t4
极高易发性：score > t4
```

也可以显式选择 `fixed` 并给出 4 个严格递增的固定概率阈值。

在 QGIS 插件面板的“手动分级阈值”区域勾选“使用手动概率阈值”，
输入 `t1–t4` 后点击“运行完整分析”，即可直接使用固定阈值。阈值必须
位于 0–1 且严格递增；输入值会保存到 QGIS 设置中。

每次运行会生成面积统计 CSV、模型指标 CSV 和 HTML 对比报告。报告中的
面积占比保留两位小数，并同时记录有效像元数、面积、ROC AUC、AP、
Brier Score、Log Loss 和 ECE。多模型报告写入：

```text
<项目>/output/model_comparison.csv
<项目>/output/reports/model_comparison.html
```

当前标签是滑坡编目位置，不是长期重复观测记录，因此结果应表述为：

> 基于滑坡编目和空间先验加权的观测期滑坡发生概率估计。

它不能直接等同于多年实测年均发生频率。

## 向地图叠加其他数据

支持以下格式：

```text
.shp
.gpkg
.geojson
.tif
.tiff
```

可先扫描目录：

```text
请调用 list_mappable_layers 扫描 input 目录。
```

使用“功能 → 地图与成果 → 图层管理（加载/移除）...”将数据加入当前工程。
图层保留原始 CRS，QGIS 会动态转换到项目 CRS；设置样式和叠放顺序后，
在“布局预览”中生成或刷新专题图即可。系统不再提供旧版自动叠加制图入口。

## QGIS 栅格分级渲染

在插件停靠面板的“当前栅格渲染”中可选择分位数、等间距或 `1–5 分类值`，
然后点击“绿→红五级渲染”。插件会修改当前活动栅格，使用离散色阶显示：

五级“分位数”渲染使用累计分位断点 `15%、55%、80%、95%`，对应像元
占比为极低 15%、低 40%、中 25%、高 15%、极高 5%，不会再使用每级 20%
的等比例分位。

```text
极低/低风险：绿色
中风险：浅黄色
高/极高风险：红色
```

也可以通过 Agent 指定图层：

```text
请调用 render_qgis_raster，把当前栅格按分位数做绿到红五级渲染。
```

显式指定栅格图层时传入 `layer_id`：

```json
{
  "layer_id": "susceptibility_probability_123",
  "class_count": 5,
  "classification": "quantile"
}
```

对 `susceptibility_class.tif` 这类值域为 1–5 的分类栅格，应使用
`"classification": "class"`。渲染只修改当前 QGIS 会话；若要长期保存，
请在确认后单独保存工程或 QML 样式。

## 易发性出图设计器

QGIS 插件面板中的“出图设计器”提供可视化布局配置：

- A4/A3、横向/纵向和页边距；
- 使用五级分类栅格或连续概率栅格；
- 地图框的位置和尺寸；
- 图名、字号、图例标题；
- 比例尺位置、尺寸和样式；
- 指北针位置和尺寸；
- 格网 CRS、经纬间隔；
- 地图框边框和页面外边框颜色、宽度。

点击“生成并打开布局设计器”后，系统会创建 QGIS 打印布局并打开原生
布局设计器。可继续拖拽元素、调整字体、添加图片或指北针、修改图例，
最后导出 PNG、PDF、SVG 等成果。生成评价报告或风险简报时，当前布局会
自动导出为成果目录下的 `reports/report_layout.png`，并作为报告配图。

所有布局参数保存在 QGIS 设置中，下次打开时自动恢复。

## 紧凑插件与独立地图视图

QGIS 加载插件后会自动显示完整工作台：左侧是智能体，右侧是独立地图与
布局视图；尚未打开研究项目时先显示左侧助手。顶部只有
品牌图标、“配置”和“功能”三个下拉入口：启动/停止位于品牌图标菜单，
配置位于“配置”菜单，快速任务、手动阈值、渲染和地图成果位于“功能”
菜单。标题栏下方显示当前独立项目，点击“项目”即可新建、打开或切换
研究项目。聊天区保持主要空间。

“独立地图视图”提供不占用 QGIS 主画布的二维地图和布局预览：

- 浏览当前工程图层或最新易发性栅格；
- 平移、缩放和全图查看；
- 天地图矢量、影像和注记 WMTS 底图；
- 预览当前 QGIS 打印布局并导出 PNG/PDF。

左侧回复区只保留最近一次结果，文件名以蓝色链接显示；点击链接会在
资源管理器中定位文件。PNG、JPG/JPEG、SVG 图表可直接在回复区内预览，
单次最多 6 张，其余文件统一通过“查看全部成果”打开所在成果目录。

制图、加载/移除图层、样式修改和 QGIS Python 任务完成后会即时刷新
右侧地图，制图与图层类任务会自动切回地图视图；有新增或更新的数据时
缩放到新范围，仅做无变化刷新时保留当前视图。“功能 → 地图与成果 →
图层管理（加载/移除）...”可在不启动模型的情况下直接管理当前工程的
栅格和矢量图层，移除操作不会删除磁盘文件。

天地图需要在界面中填写天地图开发者 `tk`，二维底图直接嵌入插件窗口。

## DeepSeek 生成 PyQGIS 代码

当现有 QGIS MCP 工具和业务工具无法完成目标时，可以要求 Agent 调用
`execute_qgis_python`。DeepSeek 会生成最小化 PyQGIS 代码，在 QGIS 自带
的 Python 环境中执行：

```text
现有工具无法完成这个图层操作。请生成最小 PyQGIS 代码，
调用 execute_qgis_python 完成，先让我检查代码。
```

该工具具有以下保护：

- 完整代码参数会在执行前显示，并要求输入 `yes` 确认。
- 执行前自动创建 QGIS 检查点。
- 默认超时 30 秒，最长 120 秒。
- 只允许 QGIS、Processing、NumPy 等建模相关模块导入。
- 拦截系统命令、网络、`eval`/`exec`、动态导入、文件删除和双下划线反射。
- 原始 MCP 工具 `execute_code` 仍然不会直接开放给 DeepSeek。

执行结果会返回代码、目的、超时、检查点和 QGIS Python 控制台输出。工程
不会自动保存。

## 测试

```powershell
uv run python -m unittest discover -s tests -v
```

当前测试覆盖独立项目创建与移动重定位、项目状态库重建与越界拒绝、
项目绑定输出、项目级日志与 `qyy_log` 隔离、模型注册、实例分割任务隔离、
逻辑回归概率接口、概率校准、五级分类数量、缺失因子采样与预测兜底、
绿→红五级色板、QGIS Python 代码安全策略和通用图层目录扫描。

## 常见问题

### `Could not connect to localhost:9876`

QGIS MCP 插件服务器没有启动。打开 QGIS MCP 工具栏图标的下拉菜单，
勾选 `Auto-start on startup` 或点击 `Start Server`，然后重启 Agent。

### `请先设置 DEEPSEEK_API_KEY`

确认程序目录存在 `.env`，并且其中包含：

```dotenv
DEEPSEEK_API_KEY=your_deepseek_api_key
```

### 找不到 `qgis-mcp-server` 或无法下载

检查 `QGIS_MCP_REPO`。内网或离线环境建议先下载
`qgis-mcp-main.zip`，再填写绝对路径。

### Agent 看不到刚新增的工具

`agent.py` 启动时读取工具列表，运行中的进程不会热更新。输入 `exit`
退出，再重新运行：

```powershell
uv run python agent.py --project "D:\QGIS_AI\Projects\秭归"
```

### 输出目录已存在或旧成果被占用

正常使用时，省略 `output_root` 会写入新的时间戳目录，不会触碰旧成果。
只有显式指定一个已存在的 `output_root` 且 `result_policy="replace"` 时，
才会先把旧目录移动到同级隐藏备份目录，然后从头重新计算。备份目录名称
形如：

```text
.20261221_101500.backup_20261221_101600_123456
```

执行替换前，智能体会先移除当前 QGIS 工程中数据源位于该旧成果目录的
图层，避免 QGIS 占用栅格文件。目录重命名遇到短暂的 `PermissionError`
时会自动重试；若仍失败，会明确提示可能占用的程序（QGIS 图层、资源
管理器、文档编辑器或杀毒软件）以及旧目录和备份目标路径。此时关闭占用
程序后重试，或省略 `output_root` 改用新的时间戳目录即可。

每次制图前还会自动移除此前由工作流生成、指向旧成果的“滑坡易发性”图层，
再加载当前成果图层；其他用户图层只隐藏，不会被删除。

如果希望直接使用最新成果，传入：

```json
{
  "result_policy": "reuse"
}
```

省略 `output_root` 时会复用同一研究区、模型和分类方法的最新完成成果。
显式指定已有的 `output_root` 时，即使请求参数与已有成果不完全一致，
`reuse` 也会返回现有成果并列出差异，不会覆盖文件或直接报错。

### Rasterio/PROJ 警告

项目代码优先使用 Rasterio 自带的 PROJ 数据。如果手工启动其他脚本时出现
PROJ 数据库冲突，可在本次 PowerShell 会话中设置：

```powershell
$env:PROJ_LIB = (Resolve-Path ".venv\Lib\site-packages\rasterio\proj_data").Path
$env:PROJ_DATA = $env:PROJ_LIB
```

### 中文输出显示乱码

优先使用 Windows Terminal 或 VS Code 集成终端。如果旧控制台仍乱码，可
执行 `chcp 65001` 后重新启动 Agent。

## 安全与数据保护

- 项目 `data/standard/formal/` 中的标准化输入只读，工作流不覆盖原始因子。
- 新结果默认写入项目的带时间戳版本化 `output/` 目录，旧成果保留。
- 旧成果目录被 QGIS 图层占用时会先安全释放相关图层；仅移除数据源明确
  属于成果目录或自动生成的滑坡易发性图层，不会按名称误删用户图层。
- 制图前调用 QGIS `create_checkpoint`。
- 默认不保存当前 QGIS 工程。
- 常规读取、图层加载与编辑、样式设置、分析、制图和成果生成自动执行；
  只有删除用户数据、清空要素/字段/图层/布局或重置工程等操作需要输入
  `yes` 确认。
- 原始 `.prj` 不会被强制改写。
- 外部原始数据文件夹不能直接作为已有项目的输入；只能通过插件命名、新建并
  切换项目后作为新项目授权源。准备工程数据集不会移动或改写原目录。
- 联网检索位于当前系统结果和 geopaper 之后；包含 Windows/UNC 本地路径或
  `file://` 的查询会在联网前被拦截。Tavily Key 只存本机 `.env`，不进入
  聊天、日志、成果或 Git。

## 当前限制

- 实例分割只有接口，不能直接运行。
- XGBoost 需要手动安装。
- QGIS 地图质量依赖当前工程可用的字体和样式环境。
- 校准概率是观测期空间发生概率估计，不是时间序列频率。
- QGIS 通用渲染可通过工具和插件操作；复杂规则样式仍可通过 QML 扩展。
