from __future__ import annotations

import html
import json
import os
import shutil
import subprocess
import time
import uuid
from pathlib import Path
from urllib.parse import urlparse
from urllib.request import Request, urlopen

from qgis.core import (
    Qgis,
    QgsProject,
    QgsRasterLayer,
    QgsSettings,
    QgsVectorLayer,
)
from qgis.PyQt.QtCore import (
    QPoint,
    QProcess,
    QProcessEnvironment,
    QSize,
    Qt,
    QUrl,
    QTimer,
    pyqtSignal,
)
from qgis.PyQt.QtGui import (
    QDesktopServices,
    QIcon,
    QPixmap,
    QTextCursor,
    QTextDocument,
    QTextOption,
)
from qgis.PyQt.QtWidgets import (
    QCheckBox,
    QComboBox,
    QDialog,
    QDialogButtonBox,
    QDoubleSpinBox,
    QFileDialog,
    QFormLayout,
    QFrame,
    QGridLayout,
    QHBoxLayout,
    QInputDialog,
    QLabel,
    QLineEdit,
    QListWidget,
    QMenu,
    QMessageBox,
    QPushButton,
    QScrollArea,
    QStackedWidget,
    QTableWidget,
    QTableWidgetItem,
    QTextBrowser,
    QToolButton,
    QVBoxLayout,
    QWidget,
)

from .assistant_profile import (
    DEFAULT_TASKS,
    build_recommendations,
    load_profile,
    profile_path,
    record_task,
    save_profile,
)
from .backend import (
    agent_process_environment,
    choose_geopaper_port,
    configure_research_area,
    current_research_area,
    find_uvx,
    find_project_root,
    geopaper_interpreter,
    geopaper_knowledge_url,
    geopaper_service_environment,
    geopaper_url_port,
    interpreter_for_project,
    is_geopaper_service_ready,
    latest_workflow_root,
    list_completed_workflow_runs,
    list_research_areas,
    mark_qgis_project_saved,
    open_research_project,
    output_paths,
    project_summary,
    read_dotenv_value,
    register_research_area,
    register_workflow_output,
    report_process_environment,
    resolve_geopaper_root,
    validate_backend,
    validate_fixed_thresholds,
)
from .project_dialog import ProjectManagerDialog


CHECK_PROMPT = "请检查本地模型环境，并读取当前 QGIS 工程信息。"
WORKFLOW_PROMPT = (
    "请调用 run_susceptibility_workflow，使用 random_forest 完成滑坡易发性分析，"
    "进行空间交叉验证和发生概率校准，使用 quantile 生成五级分类，"
    "生成评价图表并在 QGIS 中导出专题图。"
)
DEFAULT_FIXED_THRESHOLDS = (0.05, 0.16, 0.36, 0.62)
EVENT_PREFIX = "@@AI_EVENT@@"
PRIVATE_LOG_COMMAND = "qyy_log"
RESULT_LINK_SCHEME = "landslide-result"
RESULT_IMAGE_SCHEME = "landslide-result-image"
KNOWLEDGE_LINK_SCHEME = "landslide-knowledge"
KNOWLEDGE_BODY_COLOR = "#276749"
KNOWLEDGE_LINK_COLOR = "#2563eb"
MAX_KNOWLEDGE_TABLE_ROWS = 80
LOOPBACK_HOSTS = {"127.0.0.1", "localhost", "::1"}
INLINE_IMAGE_SUFFIXES = {".png", ".jpg", ".jpeg", ".svg"}
MAX_INLINE_RESULT_IMAGES = 6
PREDICTION_LAYER_ROLE_PROPERTY = "landslide_prediction_role"
PREDICTION_LAYER_ROOT_PROPERTY = "landslide_prediction_output_root"
PREDICTION_LAYER_NAMES = {
    "滑坡易发性概率",
    "滑坡易发性五级分类",
}
PREDICTION_RASTER_NAMES = {
    "susceptibility_probability.tif",
    "susceptibility_class.tif",
}
RESULT_KIND_ORDER = (
    "map",
    "chart",
    "raster",
    "report",
    "model",
    "vector",
    "file",
)
RESULT_KIND_LABELS = {
    "map": "专题图",
    "chart": "统计图表",
    "raster": "栅格成果",
    "report": "报告与表格",
    "model": "模型文件",
    "vector": "矢量成果",
    "file": "其他成果",
}
MAP_SWITCH_TOOLS = {
    "add_raster_layer",
    "add_vector_layer",
    "apply_style_qml",
    "create_new_project",
    "execute_code",
    "execute_processing",
    "execute_processing_batch",
    "execute_qgis_python",
    "export_atlas",
    "export_layer",
    "export_layout",
    "export_susceptibility_layout",
    "load_project",
    "raster_calculator",
    "remove_layer",
    "render_map",
    "render_qgis_raster",
    "run_model",
    "run_preprocessing_workflow",
    "run_susceptibility_workflow",
    "sample_raster_values",
    "save_project",
    "set_active_layer",
    "set_canvas_extent",
    "set_canvas_scale",
    "set_layer_crs",
    "set_layer_labeling",
    "set_layer_order",
    "set_layer_property",
    "set_layer_style",
    "set_layer_visibility",
    "set_raster_style",
    "spatial_join",
    "start_processing_job",
    "zonal_statistics",
    "zoom_to_layer",
}

TOOL_STEP_LABELS = {
    # 读取与检查
    "ping": "检查 QGIS 连接",
    "diagnose": "诊断 QGIS 运行状态",
    "list_qgis_instances": "检查 QGIS 实例",
    "get_qgis_info": "读取 QGIS 环境信息",
    "get_project_info": "读取当前工程信息",
    "get_layers": "读取工程图层列表",
    "find_layer": "查找目标图层",
    "get_layer_features": "读取图层要素",
    "get_field_statistics": "统计图层字段",
    "get_raster_info": "读取栅格信息",
    "get_canvas_extent": "检查地图显示范围",
    "get_canvas_screenshot": "截取当前地图画面",
    "get_3d_screenshot": "截取三维视图",
    "get_unique_values": "统计字段取值",
    "get_algorithm_help": "查看分析算法说明",
    "list_processing_algorithms": "查询可用分析工具",
    "get_processing_providers": "查询分析工具来源",
    "get_processing_job": "查看后台分析进度",
    "list_processing_models": "查询分析模型",
    "list_layouts": "读取地图布局列表",
    "get_layout_info": "读取地图布局信息",
    "get_message_log": "查看 QGIS 消息日志",
    "list_plugins": "读取插件列表",
    "get_edit_status": "检查图层编辑状态",
    "get_selection": "检查当前选择要素",
    "identify_features": "查询地图要素信息",
    "evaluate_expression": "计算字段表达式",
    "list_checkpoints": "查询可用检查点",
    "get_layer_info": "读取图层详细信息",
    "get_layer_crs": "检查图层坐标系",
    "get_active_layer": "读取当前活动图层",
    "get_canvas_scale": "检查地图比例尺",
    "get_layer_labeling": "读取图层标注设置",
    "get_bookmarks": "读取地图书签",
    "get_map_themes": "读取地图主题",
    "get_layer_tree": "读取图层结构",
    "get_layer_extent": "检查图层范围",
    "get_project_variables": "读取工程变量",
    "validate_expression": "校验字段表达式",
    "get_setting": "读取 QGIS 设置",
    "transform_coordinates": "转换坐标",
    "list_connections": "读取数据连接列表",
    "list_connection_tables": "读取数据库表列表",
    "get_plugin_info": "读取插件信息",
    # 加载、分析与制图
    "add_raster_layer": "加载栅格图层",
    "add_vector_layer": "加载矢量图层",
    "execute_processing": "执行空间分析",
    "start_processing_job": "启动后台空间分析",
    "execute_processing_batch": "批量执行空间分析",
    "raster_calculator": "计算栅格表达式",
    "zonal_statistics": "统计分区栅格",
    "sample_raster_values": "采样栅格值",
    "spatial_join": "执行空间连接",
    "export_layer": "导出图层成果",
    "render_map": "渲染地图画面",
    "create_processing_model": "创建分析模型",
    "run_model": "运行分析模型",
    "set_layer_style": "设置图层样式",
    "set_raster_style": "设置栅格样式",
    "apply_style_qml": "应用图层样式",
    "export_layout": "导出地图布局",
    "export_atlas": "导出地图集",
    "save_project": "保存 QGIS 工程",
    "create_checkpoint": "创建工程检查点",
    "set_layer_visibility": "设置图层显示状态",
    "set_active_layer": "切换活动图层",
    "zoom_to_layer": "缩放到目标图层",
    "set_canvas_extent": "调整地图显示范围",
    "set_canvas_scale": "调整地图比例尺",
    "set_layer_labeling": "设置图层标注",
    # 本地业务工具
    "get_model_environment": "检查模型运行环境",
    "list_available_models": "读取可用模型列表",
    "list_mappable_layers": "扫描可制图图层",
    "search_knowledge": "查询地质灾害知识库",
    "run_preprocessing_workflow": "准备研究区标准化数据",
    "execute_qgis_python": "执行 QGIS 数据处理",
    "plot_raster_distribution": "绘制栅格频率分布与累积分布",
    "export_susceptibility_layout": "导出易发性专题图",
    "render_qgis_raster": "设置易发性栅格渲染",
    "run_susceptibility_workflow": "运行滑坡易发性分析流程",
    "generate_risk_brief": "生成地质灾害风险简报",
}


def _system_environment_dict() -> dict[str, str]:
    """Read the full QGIS process environment.

    QProcess.processEnvironment() returns an empty environment before the
    process starts, so callers must start from QProcessEnvironment.systemEnvironment.
    """
    values: dict[str, str] = {}
    for entry in QProcessEnvironment.systemEnvironment().toStringList():
        if "=" not in entry:
            continue
        key, value = entry.split("=", 1)
        if key:
            values[key] = value
    return values


def _qprocess_environment(values: dict[str, str]) -> QProcessEnvironment:
    environment = QProcessEnvironment()
    for key, value in values.items():
        environment.insert(key, value)
    return environment


def _short_text(value, limit: int = 32) -> str:
    text = " ".join(str(value or "").split())
    if not text:
        return ""
    if len(text) <= limit:
        return text
    return text[: max(1, limit - 1)].rstrip() + "…"


def _task_summary_from_request(text: str) -> str:
    clean = " ".join(str(text or "").split())
    if not clean:
        return "执行任务"
    lowered = clean.lower()
    if "简报" in clean or "risk_brief" in lowered:
        return "生成地质灾害风险简报"
    if "评价报告" in clean or "report_document" in lowered:
        return "生成地质灾害评价报告"
    if (
        "斜坡单元" in clean
        and any(word in clean for word in ("加载", "读取", "检查", "配置"))
        and "易发性" not in clean
    ):
        return "加载斜坡单元并配置研究区"
    if "易发性" in clean or "susceptibility" in lowered:
        return "滑坡易发性分析与制图"
    if any(word in clean for word in ("卡住", "当前状态", "执行进度")):
        return "查询当前任务状态"
    if "工程" in clean or "环境" in clean:
        return "检查 QGIS 工程与数据环境"
    return _short_text(clean, 22)


def _step_label(name: str, arguments: dict | None = None) -> str:
    arguments = arguments if isinstance(arguments, dict) else {}
    if name == "execute_qgis_python":
        purpose = _short_text(arguments.get("purpose"), 24)
        if purpose:
            return purpose
    if name in {"add_vector_layer", "add_raster_layer"}:
        base = TOOL_STEP_LABELS.get(name, "加载图层")
        layer_name = _short_text(arguments.get("name"), 14)
        if not layer_name and arguments.get("path"):
            layer_name = _short_text(
                Path(str(arguments["path"])).stem,
                14,
            )
        return f"{base}：{layer_name}" if layer_name else base
    return TOOL_STEP_LABELS.get(name) or "执行数据操作"


PREPROCESSING_ROLE_OPTIONS = (
    (
        "landslide_label",
        "滑坡标签",
        True,
        "核心因子。接受滑坡位置 TIFF 或 landslide_locations.shp；"
        "标准标签栅格中滑坡为 1，非滑坡为 0。",
    ),
    ("elevation", "高程", True, "核心因子。连续型栅格。"),
    ("slope", "坡度", True, "核心因子。连续型栅格。"),
    (
        "aspect",
        "坡向",
        False,
        "角度 0–360°、平坦区 -1；非角度连续分值将作为连续栅格处理。",
    ),
    ("curvature", "曲率", False, "连续型栅格。"),
    ("plan_curvature", "平面曲率", False, "连续型栅格。"),
    ("profile_curvature", "剖面曲率", False, "连续型栅格。"),
    ("surface_roughness", "地表粗糙度", False, "连续型栅格。"),
    ("topographic_relief", "地形起伏度", False, "连续型栅格。"),
    ("twi", "地形湿度指数", False, "连续型栅格。"),
    ("rainfall", "降雨", False, "连续型栅格。"),
    ("ndvi", "NDVI", False, "连续型栅格。"),
    (
        "land_use",
        "土地利用",
        False,
        "整数分类编码 0–254；固定非整数类别会自动映射为连续整数。",
    ),
    (
        "lithology",
        "岩性",
        False,
        "整数分类编码 0–254；固定非整数类别会自动映射为连续整数。",
    ),
    ("dist_to_fault", "距断层距离", False, "连续型栅格。"),
    ("dist_to_river", "距河流距离", False, "连续型栅格。"),
)


def _standard_factor_type_presentation(
    role: str,
) -> tuple[str, str, str]:
    """Return the actual processing type shown for a standard factor."""
    if role == "landslide_label":
        return (
            "label",
            "滑坡标签（固定）",
            "滑坡标签固定按 0/1 标签处理，使用最近邻重采样。",
        )
    if role in {"land_use", "lithology"}:
        return (
            "categorical",
            "分类型（固定）",
            "该标准因子固定按分类型处理，使用最近邻重采样并规范类别编码。",
        )
    if role == "aspect":
        return (
            "aspect_auto",
            "自动识别：角度 / 连续值",
            "坡向为 0–360°（平坦区 -1）时自动按角度循环编码；"
            "其他数值按连续型处理。",
        )
    return (
        "continuous",
        "连续型（固定）",
        "该标准因子固定按连续型处理，使用双线性重采样。",
    )


def _set_type_combo_options(
    combo: QComboBox,
    options: list[tuple[str, str]],
    current_data: str | None = None,
) -> None:
    """Replace combo options without treating them as a user edit."""
    combo.blockSignals(True)
    try:
        combo.clear()
        for label, data in options:
            combo.addItem(label, data)
        index = combo.findData(current_data) if current_data else -1
        combo.setCurrentIndex(index if index >= 0 else 0)
    finally:
        combo.blockSignals(False)


class _LegacyPreprocessingDialog(QDialog):
    def __init__(self, project_root: Path, parent=None):
        super().__init__(parent)
        self.project_root = Path(project_root).expanduser().resolve()
        project_file = self.project_root / "project.json"
        if not project_file.is_file():
            raise ValueError(f"不是研究项目目录：{self.project_root}")
        self.payload: dict | None = None
        self.mapping_combos: dict[str, QComboBox] = {}
        self.setWindowTitle("当前项目数据准备")
        self.resize(760, 720)

        layout = QVBoxLayout(self)
        intro = QLabel(
            "为本研究项目准备标准化数据。先加入原始栅格，"
            "再逐项明确指定因子；结果将写入项目的 "
            "data/standard/formal。系统不会根据文件名自动识别因子。",
            self,
        )
        intro.setWordWrap(True)
        intro.setStyleSheet("color:#475569;padding:2px 0 6px 0;")
        layout.addWidget(intro)

        files_group = QFrame(self)
        files_layout = QVBoxLayout(files_group)
        files_layout.setContentsMargins(10, 8, 10, 8)
        files_header = QHBoxLayout()
        files_header.addWidget(QLabel("候选数据文件", files_group))
        files_header.addStretch(1)
        add_button = QPushButton("添加栅格...", files_group)
        remove_button = QPushButton("移除所选", files_group)
        files_header.addWidget(add_button)
        files_header.addWidget(remove_button)
        files_layout.addLayout(files_header)
        self.file_list = QListWidget(files_group)
        self.file_list.setSelectionMode(
            QListWidget.ExtendedSelection
        )
        self.file_list.setMinimumHeight(90)
        self.file_list.setMaximumHeight(120)
        files_layout.addWidget(self.file_list)
        layout.addWidget(files_group)

        mapping_title = QLabel("数据到因子的显式映射", self)
        mapping_title.setStyleSheet(
            "font-weight:600;color:#1e293b;padding-top:4px;"
        )
        layout.addWidget(mapping_title)
        mapping_scroll = QScrollArea(self)
        mapping_scroll.setWidgetResizable(True)
        mapping_scroll.setMinimumHeight(300)
        mapping_panel = QWidget()
        mapping_layout = QGridLayout(mapping_panel)
        mapping_layout.setContentsMargins(4, 4, 8, 4)
        mapping_layout.setHorizontalSpacing(10)
        mapping_layout.setVerticalSpacing(5)
        for row, (role, label, required, tooltip) in enumerate(
            PREPROCESSING_ROLE_OPTIONS
        ):
            role_label = QLabel(
                f"{label} *" if required else label,
                mapping_panel,
            )
            role_label.setToolTip(tooltip)
            combo = QComboBox(mapping_panel)
            combo.setToolTip(tooltip)
            combo.addItem("未选择", None)
            combo.setMinimumWidth(480)
            mapping_layout.addWidget(role_label, row, 0)
            mapping_layout.addWidget(combo, row, 1)
            self.mapping_combos[role] = combo
        mapping_scroll.setWidget(mapping_panel)
        layout.addWidget(mapping_scroll, 1)

        grid_row = QHBoxLayout()
        grid_row.addWidget(QLabel("目标网格参考 *", self))
        self.grid_reference_combo = QComboBox(self)
        self.grid_reference_combo.addItem("未选择", None)
        for role, label, _required, _tooltip in PREPROCESSING_ROLE_OPTIONS:
            self.grid_reference_combo.addItem(label, role)
        grid_row.addWidget(self.grid_reference_combo, 1)
        layout.addLayout(grid_row)

        output_group = QFrame(self)
        output_layout = QFormLayout(output_group)
        output_layout.setContentsMargins(0, 4, 0, 4)
        self.name_edit = QLineEdit(output_group)
        try:
            project_payload = json.loads(
                project_file.read_text(encoding="utf-8")
            )
        except (OSError, json.JSONDecodeError):
            project_payload = {}
        self.name_edit.setText(
            str(
                project_payload.get("name")
                or self.project_root.name
            )
        )
        self.name_edit.setReadOnly(True)
        output_layout.addRow("研究区名称 *", self.name_edit)
        self.output_parent_edit = QLineEdit(output_group)
        self.output_parent_edit.setText(
            str(self.project_root / "data" / "standard")
        )
        self.output_parent_edit.setReadOnly(True)
        output_layout.addRow("输出位置 *", self.output_parent_edit)
        layout.addWidget(output_group)

        vector_group = QFrame(self)
        vector_layout = QFormLayout(vector_group)
        vector_layout.setContentsMargins(0, 4, 0, 4)
        self.river_path_edit = QLineEdit(vector_group)
        self.river_path_edit.setPlaceholderText(
            "可选：当前研究区水系矢量（.shp/.gpkg/.geojson）"
        )
        river_row = QWidget(vector_group)
        river_layout = QHBoxLayout(river_row)
        river_layout.setContentsMargins(0, 0, 0, 0)
        river_layout.addWidget(self.river_path_edit, 1)
        river_browse = QPushButton("选择", river_row)
        river_layout.addWidget(river_browse)
        vector_layout.addRow("水系矢量（可选）", river_row)
        self.admin_boundary_path_edit = QLineEdit(vector_group)
        self.admin_boundary_path_edit.setPlaceholderText(
            "可选：乡镇/斜坡单元/行政边界矢量（用于风险简报统计）"
        )
        admin_row = QWidget(vector_group)
        admin_layout = QHBoxLayout(admin_row)
        admin_layout.setContentsMargins(0, 0, 0, 0)
        admin_layout.addWidget(self.admin_boundary_path_edit, 1)
        admin_browse = QPushButton("选择", admin_row)
        admin_layout.addWidget(admin_browse)
        vector_layout.addRow("乡镇/行政边界矢量", admin_row)
        layout.addWidget(vector_group)

        output_note = QLabel(
            "将写入项目内 data/standard/formal；空白项目目录可直接写入，"
            "已有标准化数据时不会覆盖。未选择的因子保持缺失。",
            self,
        )
        output_note.setWordWrap(True)
        output_note.setStyleSheet("color:#64748b;font-size:12px;")
        layout.addWidget(output_note)

        buttons = QDialogButtonBox(self)
        start_button = buttons.addButton(
            "开始数据准备",
            QDialogButtonBox.AcceptRole,
        )
        cancel_button = buttons.addButton(
            "取消",
            QDialogButtonBox.RejectRole,
        )
        cancel_button.clicked.connect(self.reject)
        start_button.clicked.connect(self._accept_payload)
        layout.addWidget(buttons)

        add_button.clicked.connect(self._add_files)
        remove_button.clicked.connect(self._remove_files)
        river_browse.clicked.connect(
            lambda: self._browse_vector(self.river_path_edit)
        )
        admin_browse.clicked.connect(
            lambda: self._browse_vector(self.admin_boundary_path_edit)
        )

    def _add_files(self):
        paths, _ = QFileDialog.getOpenFileNames(
            self,
            "添加研究区栅格",
            str(self.project_root),
            "栅格数据 (*.tif *.tiff *.img *.vrt);;所有文件 (*)",
        )
        existing = {
            self.file_list.item(index).data(Qt.UserRole)
            for index in range(self.file_list.count())
        }
        for value in paths:
            path = Path(value).resolve()
            if str(path) in existing:
                continue
            self.file_list.addItem(str(path))
            self.file_list.item(
                self.file_list.count() - 1
            ).setData(Qt.UserRole, str(path))
        if paths:
            self._refresh_mapping_options()

    def _remove_files(self):
        for item in self.file_list.selectedItems():
            self.file_list.takeItem(self.file_list.row(item))
        self._refresh_mapping_options()

    def _refresh_mapping_options(self):
        paths = [
            self.file_list.item(index).data(Qt.UserRole)
            for index in range(self.file_list.count())
        ]
        for combo in self.mapping_combos.values():
            selected = combo.currentData()
            combo.blockSignals(True)
            combo.clear()
            combo.addItem("未选择", None)
            for path_text in paths:
                path = Path(path_text)
                label = f"{path.name} — {path.parent.name}"
                combo.addItem(label, str(path))
            index = combo.findData(selected)
            combo.setCurrentIndex(index if index >= 0 else 0)
            combo.blockSignals(False)

    def _browse_vector(self, target_edit: QLineEdit):
        selected, _ = QFileDialog.getOpenFileName(
            self,
            "选择研究区矢量数据",
            target_edit.text().strip() or str(self.project_root),
            "矢量数据 (*.shp *.gpkg *.geojson);;所有文件 (*)",
        )
        if selected:
            target_edit.setText(selected)

    def _accept_payload(self):
        role_map = {}
        for role, _label, _required, _tooltip in (
            PREPROCESSING_ROLE_OPTIONS
        ):
            path = self.mapping_combos[role].currentData()
            if path:
                role_map[role] = str(path)
        if "landslide_label" not in role_map:
            QMessageBox.warning(
                self,
                "缺少滑坡标签",
                "请明确选择一个数据文件作为滑坡标签。",
            )
            return
        if len(role_map) < 2:
            QMessageBox.warning(
                self,
                "缺少影响因子",
                "除滑坡标签外，至少需要选择一个影响因子。",
            )
            return
        grid_reference = self.grid_reference_combo.currentData()
        if not grid_reference or grid_reference not in role_map:
            QMessageBox.warning(
                self,
                "缺少目标网格",
                "请选择已经完成因子映射的数据作为目标网格参考。",
            )
            return
        output_dir = (
            self.project_root / "data" / "standard" / "formal"
        ).resolve()
        if output_dir.exists() and (
            not output_dir.is_dir()
            or any(output_dir.iterdir())
        ):
            QMessageBox.warning(
                self,
                "输出目录已存在",
                f"当前项目已有标准化数据，不会自动覆盖：\n{output_dir}",
            )
            return
        river_text = self.river_path_edit.text().strip()
        admin_text = self.admin_boundary_path_edit.text().strip()
        for label, value in (
            ("水系矢量", river_text),
            ("乡镇/行政边界矢量", admin_text),
        ):
            if value and not Path(value).expanduser().is_file():
                QMessageBox.warning(
                    self,
                    f"{label}无效",
                    f"找不到指定的{label}文件：\n{value}",
                )
                return
        self.payload = {
            "role_map": role_map,
            "grid_reference": str(grid_reference),
            "output_dir": str(output_dir),
            "river_path": river_text or None,
            "admin_boundary_path": admin_text or None,
        }
        self.accept()


class PreprocessingDialog(QDialog):
    """Prepare one project from a standard-named data folder."""

    def __init__(self, project_root: Path, parent=None):
        super().__init__(parent)
        self.project_root = Path(project_root).expanduser().resolve()
        project_file = self.project_root / "project.json"
        if not project_file.is_file():
            raise ValueError(f"不是研究项目目录：{self.project_root}")
        self.payload: dict | None = None
        self.scan_result: dict | None = None
        self._records: list[dict] = []
        self.setWindowTitle("当前项目数据准备")
        self.resize(980, 760)

        layout = QVBoxLayout(self)
        intro = QLabel(
            "选择一个研究区数据文件夹。系统按标准文件名自动识别当前层"
            "数据，不递归子目录；命名错误只提示疑似项，不会静默改名。"
            "滑坡标签、高程和坡度是核心因子，其余标准因子可缺失。",
            self,
        )
        intro.setWordWrap(True)
        intro.setStyleSheet("color:#475569;padding:2px 0 6px 0;")
        layout.addWidget(intro)

        folder_group = QFrame(self)
        folder_layout = QHBoxLayout(folder_group)
        folder_layout.setContentsMargins(10, 8, 10, 8)
        folder_layout.addWidget(QLabel("数据文件夹", folder_group))
        self.folder_edit = QLineEdit(folder_group)
        self.folder_edit.setReadOnly(True)
        self.folder_edit.setPlaceholderText(
            "请选择包含标准化命名栅格（以及可选滑坡标签 Shapefile）的文件夹"
        )
        folder_layout.addWidget(self.folder_edit, 1)
        self.browse_button = QPushButton("选择文件夹...", folder_group)
        folder_layout.addWidget(self.browse_button)
        self.rescan_button = QPushButton("重新扫描", folder_group)
        self.rescan_button.setEnabled(False)
        folder_layout.addWidget(self.rescan_button)
        layout.addWidget(folder_group)

        self.scan_summary_label = QLabel(
            "尚未选择数据文件夹。",
            self,
        )
        self.scan_summary_label.setWordWrap(True)
        self.scan_summary_label.setTextFormat(Qt.RichText)
        self.scan_summary_label.setStyleSheet(
            "background:#f8fafc;border:1px solid #dbe4ee;"
            "border-radius:6px;padding:8px;color:#334155;"
        )
        layout.addWidget(self.scan_summary_label)

        self.table = QTableWidget(0, 5, self)
        self.table.setHorizontalHeaderLabels(
            [
                "数据文件",
                "自动识别结果",
                "处理方式",
                "自定义因子名称",
                "因子类型",
            ]
        )
        self.table.verticalHeader().setVisible(False)
        self.table.setAlternatingRowColors(True)
        self.table.setMinimumHeight(300)
        self.table.horizontalHeader().setStretchLastSection(True)
        self.table.setColumnWidth(0, 190)
        self.table.setColumnWidth(1, 235)
        self.table.setColumnWidth(2, 190)
        self.table.setColumnWidth(3, 170)
        layout.addWidget(self.table, 1)

        self.mapping_help = QLabel(
            "自动识别仅接受标准文件名。对疑似错拼，可在“处理方式”中"
            "选择正确的标准因子；未定义栅格可选择“自定义因子”，填写"
            "名称并选择类型（默认连续型）。标准因子的类型由因子角色"
            "固定，界面显示其实际处理类型，不能单独改动。",
            self,
        )
        self.mapping_help.setWordWrap(True)
        self.mapping_help.setStyleSheet(
            "color:#64748b;font-size:12px;"
        )
        layout.addWidget(self.mapping_help)

        grid_row = QHBoxLayout()
        grid_row.addWidget(QLabel("目标网格参考", self))
        self.grid_reference_combo = QComboBox(self)
        self.grid_reference_combo.addItem(
            "自动（优先高程，其次坡度）",
            None,
        )
        for role, label, _required, _tooltip in (
            PREPROCESSING_ROLE_OPTIONS
        ):
            if role != "landslide_label":
                self.grid_reference_combo.addItem(label, role)
        grid_row.addWidget(self.grid_reference_combo, 1)
        layout.addLayout(grid_row)

        output_group = QFrame(self)
        output_layout = QFormLayout(output_group)
        output_layout.setContentsMargins(0, 4, 0, 4)
        self.name_edit = QLineEdit(output_group)
        try:
            project_payload = json.loads(
                project_file.read_text(encoding="utf-8")
            )
        except (OSError, json.JSONDecodeError):
            project_payload = {}
        self.name_edit.setText(
            str(
                project_payload.get("name")
                or self.project_root.name
            )
        )
        self.name_edit.setReadOnly(True)
        output_layout.addRow("研究区名称 *", self.name_edit)
        self.output_parent_edit = QLineEdit(output_group)
        self.output_parent_edit.setText(
            str(self.project_root / "data" / "standard")
        )
        self.output_parent_edit.setReadOnly(True)
        output_layout.addRow("输出位置 *", self.output_parent_edit)
        layout.addWidget(output_group)

        vector_group = QFrame(self)
        vector_layout = QFormLayout(vector_group)
        vector_layout.setContentsMargins(0, 4, 0, 4)
        self.river_path_edit = QLineEdit(vector_group)
        self.river_path_edit.setPlaceholderText(
            "可选：当前研究区水系矢量（.shp/.gpkg/.geojson）"
        )
        river_row = QWidget(vector_group)
        river_layout = QHBoxLayout(river_row)
        river_layout.setContentsMargins(0, 0, 0, 0)
        river_layout.addWidget(self.river_path_edit, 1)
        river_browse = QPushButton("选择", river_row)
        river_layout.addWidget(river_browse)
        vector_layout.addRow("水系矢量（可选）", river_row)
        self.admin_boundary_path_edit = QLineEdit(vector_group)
        self.admin_boundary_path_edit.setPlaceholderText(
            "可选：乡镇/斜坡单元/行政边界矢量（用于风险简报统计）"
        )
        admin_row = QWidget(vector_group)
        admin_layout = QHBoxLayout(admin_row)
        admin_layout.setContentsMargins(0, 0, 0, 0)
        admin_layout.addWidget(self.admin_boundary_path_edit, 1)
        admin_browse = QPushButton("选择", admin_row)
        admin_layout.addWidget(admin_browse)
        vector_layout.addRow("乡镇/行政边界矢量", admin_row)
        layout.addWidget(vector_group)

        output_note = QLabel(
            "将写入项目内 data/standard/formal；空白项目目录可直接写入，"
            "已有标准化数据时不会覆盖。",
            self,
        )
        output_note.setWordWrap(True)
        output_note.setStyleSheet(
            "color:#64748b;font-size:12px;"
        )
        layout.addWidget(output_note)

        buttons = QDialogButtonBox(self)
        start_button = buttons.addButton(
            "开始数据准备",
            QDialogButtonBox.AcceptRole,
        )
        cancel_button = buttons.addButton(
            "取消",
            QDialogButtonBox.RejectRole,
        )
        cancel_button.clicked.connect(self.reject)
        start_button.clicked.connect(self._accept_payload)
        layout.addWidget(buttons)

        self.browse_button.clicked.connect(self._browse_folder)
        self.rescan_button.clicked.connect(self._rescan_folder)
        river_browse.clicked.connect(
            lambda: self._browse_vector(self.river_path_edit)
        )
        admin_browse.clicked.connect(
            lambda: self._browse_vector(
                self.admin_boundary_path_edit
            )
        )

    def _browse_folder(self):
        selected = QFileDialog.getExistingDirectory(
            self,
            "选择研究区数据文件夹",
            (
                self.folder_edit.text().strip()
                or str(self.project_root)
            ),
        )
        if selected:
            self.scan_folder(selected)

    def _rescan_folder(self):
        current = self.folder_edit.text().strip()
        if current:
            self.scan_folder(current)

    def scan_folder(self, folder: str | Path) -> dict:
        from landslide_ai_agent.preprocessing_catalog import (
            scan_data_folder,
        )

        result = scan_data_folder(folder)
        self.scan_result = result
        self.folder_edit.setText(result["source_dir"])
        self.rescan_button.setEnabled(True)
        self._populate_table(result)
        self._show_scan_summary(result)
        default_grid = result.get("default_grid_reference")
        index = (
            self.grid_reference_combo.findData(default_grid)
            if default_grid
            else 0
        )
        self.grid_reference_combo.setCurrentIndex(
            index if index >= 0 else 0
        )
        return result

    def _show_scan_summary(self, result: dict):
        missing = result.get("missing_core_role_labels") or []
        if missing:
            core_html = (
                "<span style='color:#b91c1c;font-weight:600;'>"
                + "缺少核心因子："
                + html.escape("、".join(missing))
                + "</span>"
            )
        else:
            core_html = (
                "<span style='color:#15803d;font-weight:600;'>"
                + "核心因子已齐：滑坡标签、高程、坡度"
                + "</span>"
            )
        default_grid = result.get("default_grid_reference")
        grid_label = next(
            (
                label
                for role, label, _required, _tooltip in (
                    PREPROCESSING_ROLE_OPTIONS
                )
                if role == default_grid
            ),
            "无可用栅格",
        )
        warnings = result.get("warnings") or []
        warning_html = ""
        if warnings:
            warning_html = (
                "<br><span style='color:#9a3412;'>"
                + html.escape("；".join(warnings))
                + "</span>"
            )
        self.scan_summary_label.setText(
            core_html
            + "<br>默认目标网格："
            + html.escape(grid_label)
            + warning_html
        )

    def _populate_table(self, result: dict):
        self.table.setRowCount(0)
        self._records = []
        for item in result.get("files") or []:
            row = self.table.rowCount()
            self.table.insertRow(row)
            name_item = QTableWidgetItem(item["name"])
            name_item.setToolTip(item["path"])
            name_item.setFlags(
                name_item.flags() & ~Qt.ItemIsEditable
            )
            self.table.setItem(row, 0, name_item)

            status = item.get("status")
            if status == "recognized":
                text = f"已识别：{item.get('role_label')}"
                if item.get("role") in {
                    "landslide_label",
                    "elevation",
                    "slope",
                }:
                    text += "（核心）"
            elif status == "duplicate":
                text = (
                    f"重复：{item.get('role_label')}有多个候选文件，"
                    "请只保留一个"
                )
            elif status == "suspected":
                text = (
                    f"疑似{item.get('suggested_role_label')}；"
                    f"{item.get('suggestion_reason')}"
                )
            else:
                text = "未定义栅格，可命名或忽略"
            status_item = QTableWidgetItem(text)
            status_item.setToolTip(text)
            status_item.setFlags(
                status_item.flags() & ~Qt.ItemIsEditable
            )
            self.table.setItem(row, 1, status_item)

            mapping_combo = QComboBox(self.table)
            mapping_combo.addItem(
                "忽略（不参与建模）",
                "__ignore__",
            )
            mapping_combo.addItem(
                "自定义因子...",
                "__custom__",
            )
            for role, label, required, _tooltip in (
                PREPROCESSING_ROLE_OPTIONS
            ):
                mapping_combo.addItem(
                    f"{label}{'（核心）' if required else ''}",
                    role,
                )
            if item.get("role"):
                initial_role = item["role"]
            else:
                initial_role = "__ignore__"
            mapping_combo.setCurrentIndex(
                max(0, mapping_combo.findData(initial_role))
            )
            self.table.setCellWidget(row, 2, mapping_combo)

            custom_name = QLineEdit(self.table)
            custom_name.setPlaceholderText("填写因子名称")
            suggestion = item.get("suggested_role")
            if suggestion:
                custom_name.setToolTip(
                    f"若命名错误，可在左侧改选标准因子；"
                    f"也可以给该栅格另起自定义名称"
                )
            self.table.setCellWidget(row, 3, custom_name)

            type_combo = QComboBox(self.table)
            type_combo.addItem("连续型（默认）", "continuous")
            type_combo.addItem("分类型", "categorical")
            self.table.setCellWidget(row, 4, type_combo)

            record = {
                "path": item["path"],
                "name": item["name"],
                "extension": item.get("extension", ""),
                "scan": item,
                "mapping_combo": mapping_combo,
                "name_edit": custom_name,
                "type_combo": type_combo,
                "type_mode": None,
                "custom_type": "continuous",
                "status_item": status_item,
            }
            self._records.append(record)
            mapping_combo.currentIndexChanged.connect(
                lambda _index, record_index=row: (
                    self._update_row_mode(record_index)
                )
            )
            self._update_row_mode(row, update_status=False)

    def _update_row_mode(
        self,
        row: int,
        update_status: bool = True,
    ):
        if row < 0 or row >= len(self._records):
            return
        record = self._records[row]
        mode = record["mapping_combo"].currentData()
        is_custom = mode == "__custom__"
        previous_type_mode = record.get("type_mode")
        type_combo = record["type_combo"]
        if previous_type_mode == "custom" and not is_custom:
            record["custom_type"] = (
                type_combo.currentData() or "continuous"
            )
        if is_custom:
            if previous_type_mode != "custom":
                _set_type_combo_options(
                    type_combo,
                    [
                        ("连续型（默认）", "continuous"),
                        ("分类型", "categorical"),
                    ],
                    record.get("custom_type"),
                )
            record["type_mode"] = "custom"
            type_combo.setEnabled(True)
            type_combo.setToolTip(
                "自定义因子可选择连续型（双线性重采样）或"
                "分类型（最近邻重采样）。"
            )
        else:
            if mode == "__ignore__":
                _set_type_combo_options(
                    type_combo,
                    [("不参与建模", "__ignore__")],
                )
                type_combo.setToolTip(
                    "该文件不参与标准化和建模。"
                )
            else:
                type_data, type_label, type_tooltip = (
                    _standard_factor_type_presentation(str(mode))
                )
                _set_type_combo_options(
                    type_combo,
                    [(type_label, type_data)],
                )
                type_combo.setToolTip(type_tooltip)
            record["type_mode"] = "standard"
            type_combo.setEnabled(False)
        record["name_edit"].setEnabled(is_custom)
        if not update_status:
            return
        if is_custom:
            record["status_item"].setText(
                "将作为自定义因子；请填写名称并选择类型"
            )
        elif mode == "__ignore__":
            record["status_item"].setText(
                "已忽略：该文件不参与标准化和建模"
            )
        else:
            record["status_item"].setText(
                "将作为标准因子："
                + record["mapping_combo"].currentText()
            )

    def _browse_vector(self, target_edit: QLineEdit):
        selected, _ = QFileDialog.getOpenFileName(
            self,
            "选择研究区矢量数据",
            target_edit.text().strip() or str(self.project_root),
            "矢量数据 (*.shp *.gpkg *.geojson);;所有文件 (*)",
        )
        if selected:
            target_edit.setText(selected)

    def _accept_payload(self):
        if self.scan_result is None:
            QMessageBox.warning(
                self,
                "尚未选择数据文件夹",
                "请先选择并扫描一个研究区数据文件夹。",
            )
            return
        role_map: dict[str, str] = {}
        custom_factors: list[dict] = []
        role_owner: dict[str, str] = {}
        standard_labels = {
            label.casefold()
            for _role, label, _required, _tooltip in (
                PREPROCESSING_ROLE_OPTIONS
            )
        }
        custom_names: set[str] = set()
        for record in self._records:
            mode = record["mapping_combo"].currentData()
            if mode == "__ignore__":
                continue
            if mode == "__custom__":
                label = record["name_edit"].text().strip()
                if not label:
                    QMessageBox.warning(
                        self,
                        "自定义因子缺少名称",
                        f"请为 {record['name']} 填写因子名称。",
                    )
                    return
                normalized = label.casefold()
                if (
                    normalized in standard_labels
                    or normalized in custom_names
                ):
                    QMessageBox.warning(
                        self,
                        "自定义因子名称重复",
                        f"因子名称“{label}”已被使用，请换一个名称。",
                    )
                    return
                custom_names.add(normalized)
                custom_factors.append(
                    {
                        "path": record["path"],
                        "label": label,
                        "type": record["type_combo"].currentData()
                        or "continuous",
                    }
                )
                continue
            role = str(mode)
            if (
                record["extension"].lower() == ".shp"
                and role != "landslide_label"
            ):
                QMessageBox.warning(
                    self,
                    "Shapefile 映射无效",
                    "滑坡位置 Shapefile 只能作为滑坡标签。",
                )
                return
            if role in role_map:
                QMessageBox.warning(
                    self,
                    "标准因子重复",
                    f"{role_owner[role]} 与 {record['name']} "
                    "都被指定为同一标准因子。请只保留一个，"
                    "或把另一个改为自定义因子/忽略。",
                )
                return
            role_map[role] = record["path"]
            role_owner[role] = record["name"]

        missing_core = [
            label
            for role, label, required, _tooltip in (
                PREPROCESSING_ROLE_OPTIONS
            )
            if required and role not in role_map
        ]
        if missing_core:
            QMessageBox.warning(
                self,
                "缺少核心因子",
                "运行前必须同时具备滑坡标签、高程和坡度。"
                "当前缺少："
                + "、".join(missing_core),
            )
            return
        grid_reference = self.grid_reference_combo.currentData()
        if grid_reference and grid_reference not in role_map:
            QMessageBox.warning(
                self,
                "目标网格不可用",
                "所选目标网格参考没有对应的已确认标准栅格，"
                "请改为自动选择或重新指定。",
            )
            return
        output_dir = (
            self.project_root / "data" / "standard" / "formal"
        ).resolve()
        if output_dir.exists() and (
            not output_dir.is_dir()
            or any(output_dir.iterdir())
        ):
            QMessageBox.warning(
                self,
                "输出目录已存在",
                f"当前项目已有标准化数据，不会自动覆盖：\n{output_dir}",
            )
            return
        river_text = self.river_path_edit.text().strip()
        admin_text = self.admin_boundary_path_edit.text().strip()
        for label, value in (
            ("水系矢量", river_text),
            ("乡镇/行政边界矢量", admin_text),
        ):
            if value and not Path(value).expanduser().is_file():
                QMessageBox.warning(
                    self,
                    f"{label}无效",
                    f"找不到指定的{label}文件：\n{value}",
                )
                return
        self.payload = {
            "source_dir": self.scan_result["source_dir"],
            "role_map": role_map,
            "custom_factors": custom_factors,
            "grid_reference": grid_reference,
            "output_dir": str(output_dir),
            "river_path": river_text or None,
            "admin_boundary_path": admin_text or None,
        }
        self.accept()


class ResearchAreaDialog(QDialog):
    """Show the project data and configure its vector layers."""

    def __init__(self, project_root: Path, parent=None):
        super().__init__(parent)
        self.project_root = Path(project_root).expanduser().resolve()
        if not (self.project_root / "project.json").is_file():
            raise ValueError(f"不是研究项目目录：{self.project_root}")
        self.changed = False
        self.areas: list[dict] = []
        self.current_area: dict | None = None
        self.setWindowTitle("当前项目数据与矢量设置")
        self.resize(700, 380)

        layout = QVBoxLayout(self)
        intro = QLabel(
            "一个项目对应一个研究区。这里只配置当前项目的水系和"
            "乡镇/行政边界；标准化数据由当前项目数据准备生成，"
            "切换研究项目请使用“项目”面板。",
            self,
        )
        intro.setWordWrap(True)
        intro.setStyleSheet("color:#475569;padding:2px 0 6px 0;")
        layout.addWidget(intro)

        form = QFormLayout()
        self.area_name_label = QLabel(self)
        self.area_name_label.setTextInteractionFlags(
            Qt.TextSelectableByMouse
        )
        form.addRow("当前研究区", self.area_name_label)

        self.data_dir_label = QLabel(self)
        self.data_dir_label.setWordWrap(True)
        self.data_dir_label.setTextInteractionFlags(Qt.TextSelectableByMouse)
        self.output_dir_label = QLabel(self)
        self.output_dir_label.setWordWrap(True)
        self.output_dir_label.setTextInteractionFlags(Qt.TextSelectableByMouse)
        self.area_status_label = QLabel(self)
        self.area_status_label.setWordWrap(True)
        form.addRow("标准化数据目录", self.data_dir_label)
        form.addRow("最新成果目录", self.output_dir_label)
        form.addRow("成果状态", self.area_status_label)

        self.river_edit = QLineEdit(self)
        self.river_edit.setPlaceholderText(
            "可选：水系矢量（.shp/.gpkg/.geojson）"
        )
        river_row = QWidget(self)
        river_layout = QHBoxLayout(river_row)
        river_layout.setContentsMargins(0, 0, 0, 0)
        river_layout.addWidget(self.river_edit, 1)
        river_browse = QPushButton("选择...", river_row)
        river_clear = QPushButton("清除", river_row)
        river_layout.addWidget(river_browse)
        river_layout.addWidget(river_clear)
        form.addRow("水系矢量", river_row)

        self.admin_edit = QLineEdit(self)
        self.admin_edit.setPlaceholderText(
            "可选：乡镇/斜坡单元/行政边界矢量（.shp/.geojson）"
        )
        admin_row = QWidget(self)
        admin_layout = QHBoxLayout(admin_row)
        admin_layout.setContentsMargins(0, 0, 0, 0)
        admin_layout.addWidget(self.admin_edit, 1)
        admin_browse = QPushButton("选择...", admin_row)
        admin_clear = QPushButton("清除", admin_row)
        admin_layout.addWidget(admin_browse)
        admin_layout.addWidget(admin_clear)
        form.addRow("乡镇/行政边界矢量", admin_row)
        layout.addLayout(form)
        layout.addStretch(1)

        buttons = QDialogButtonBox(self)
        save_button = buttons.addButton(
            "保存设置",
            QDialogButtonBox.AcceptRole,
        )
        self.save_button = save_button
        cancel_button = buttons.addButton(
            "取消",
            QDialogButtonBox.RejectRole,
        )
        cancel_button.clicked.connect(self.reject)
        save_button.clicked.connect(self._apply)
        layout.addWidget(buttons)

        river_browse.clicked.connect(lambda: self._browse(self.river_edit))
        admin_browse.clicked.connect(lambda: self._browse(self.admin_edit))
        river_clear.clicked.connect(self.river_edit.clear)
        admin_clear.clicked.connect(self.admin_edit.clear)

        self._reload_area()

    def _reload_area(self):
        self.areas = list_research_areas(self.project_root)
        self.current_area = current_research_area(self.project_root)
        if self.current_area is None and self.areas:
            self.current_area = self.areas[0]
        area = self.current_area
        if area is None:
            self.area_name_label.setText("—")
            self.data_dir_label.setText("—")
            self.output_dir_label.setText("—")
            self.area_status_label.setText("项目状态库中没有研究区记录")
            self.river_edit.clear()
            self.admin_edit.clear()
            self.save_button.setEnabled(False)
            return
        self.save_button.setEnabled(True)
        self.area_name_label.setText(str(area.get("name") or "—"))
        self.data_dir_label.setText(str(area.get("data_dir") or "—"))
        self.output_dir_label.setText(
            str(area.get("output_root") or "尚无已完成成果")
        )
        run = area.get("latest_run") or {}
        if run:
            self.area_status_label.setText(
                "已完成："
                f"{run.get('model_name') or '未知模型'} / "
                f"{run.get('classification_method') or '未知分级'} / "
                f"完成于 {run.get('completed_at') or '未知时间'}"
            )
        else:
            self.area_status_label.setText(
                "当前项目尚未登记已完成的易发性分析成果"
            )
        self.river_edit.setText(str(area.get("river_path") or ""))
        self.admin_edit.setText(
            str(area.get("admin_boundary_path") or "")
        )

    def _browse(self, target_edit: QLineEdit):
        selected, _ = QFileDialog.getOpenFileName(
            self,
            "选择项目矢量数据",
            target_edit.text().strip()
            or str(self.project_root / "input"),
            "矢量数据 (*.shp *.gpkg *.geojson);;所有文件 (*)",
        )
        if selected:
            target_edit.setText(selected)

    def _apply(self):
        area = self.current_area
        if area is None:
            QMessageBox.warning(
                self,
                "项目尚未初始化",
                "项目状态库中没有研究区记录。",
            )
            return
        river_text = self.river_edit.text().strip()
        admin_text = self.admin_edit.text().strip()
        for label, value in (
            ("水系矢量", river_text),
            ("乡镇/行政边界矢量", admin_text),
        ):
            if value and not Path(value).expanduser().is_file():
                QMessageBox.warning(
                    self,
                    f"{label}无效",
                    f"找不到指定的{label}文件：\n{value}",
                )
                return
        result = configure_research_area(
            self.project_root,
            area.get("id"),
            river_path=river_text or None,
            admin_boundary_path=admin_text or None,
        )
        if result is None:
            QMessageBox.warning(
                self,
                "保存失败",
                "无法写入项目矢量配置，请检查项目目录权限。",
            )
            return
        self.changed = True
        self.accept()


class PanelDialog(QDialog):
    def __init__(self, title: str, panel: QWidget, parent=None):
        super().__init__(parent)
        self.setWindowTitle(title)
        self.resize(560, 230)
        layout = QVBoxLayout(self)
        layout.addWidget(panel, 1)
        buttons = QDialogButtonBox(QDialogButtonBox.Close, self)
        buttons.rejected.connect(self.reject)
        layout.addWidget(buttons)


class ResultTextDocument(QTextDocument):
    """Text document that serves already-scaled result images from memory."""

    def __init__(self, parent=None):
        super().__init__(parent)
        self.image_resources: dict[str, object] = {}

    def register_image(self, key: str, image) -> None:
        self.image_resources[key] = image

    def clear_images(self) -> None:
        self.image_resources.clear()

    def loadResource(self, resource_type, url):
        if resource_type == QTextDocument.ImageResource:
            resource = self.image_resources.get(url.toString())
            if resource is not None:
                return resource
        return super().loadResource(resource_type, url)


class LayerManagerDialog(QDialog):
    """Load and remove project layers without deleting source files."""

    layers_changed = pyqtSignal()

    def __init__(self, start_dir: Path | None = None, parent=None):
        super().__init__(parent)
        self.start_dir = Path(start_dir) if start_dir else Path.cwd()
        self.setWindowTitle("图层管理")
        self.resize(680, 440)
        self.setMinimumSize(560, 360)

        layout = QVBoxLayout(self)
        hint = QLabel(
            "加载图层到当前 QGIS 工程，或从工程中移除不需要的图层。\n"
            "移除只影响当前工程，不会删除磁盘上的数据文件。",
            self,
        )
        hint.setWordWrap(True)
        layout.addWidget(hint)
        self.count_label = QLabel(self)
        layout.addWidget(self.count_label)
        self.layer_list = QListWidget(self)
        self.layer_list.setAlternatingRowColors(True)
        layout.addWidget(self.layer_list, 1)

        buttons = QHBoxLayout()
        load_raster_button = QPushButton("加载栅格...", self)
        load_vector_button = QPushButton("加载矢量...", self)
        remove_button = QPushButton("移除所选图层", self)
        load_raster_button.clicked.connect(
            lambda: self._load_layer("raster")
        )
        load_vector_button.clicked.connect(
            lambda: self._load_layer("vector")
        )
        remove_button.clicked.connect(self._remove_selected_layer)
        buttons.addWidget(load_raster_button)
        buttons.addWidget(load_vector_button)
        buttons.addWidget(remove_button)
        buttons.addStretch(1)
        layout.addLayout(buttons)

        close_buttons = QDialogButtonBox(QDialogButtonBox.Close, self)
        close_buttons.rejected.connect(self.reject)
        layout.addWidget(close_buttons)
        self.refresh_layers()

    @staticmethod
    def _ordered_layers():
        project = QgsProject.instance()
        ordered = [
            layer
            for layer in project.layerTreeRoot().layerOrder()
            if layer is not None
        ]
        seen = {layer.id() for layer in ordered}
        for layer in project.mapLayers().values():
            if layer.id() not in seen:
                ordered.append(layer)
                seen.add(layer.id())
        return ordered

    def refresh_layers(self):
        self.layer_list.clear()
        layers = self._ordered_layers()
        for layer in layers:
            if isinstance(layer, QgsRasterLayer):
                type_label = "栅格"
            elif isinstance(layer, QgsVectorLayer):
                type_label = "矢量"
            else:
                type_label = "图层"
            state = "有效" if layer.isValid() else "数据源不可用"
            item_text = f"{layer.name()}  ·  {type_label}  ·  {state}"
            self.layer_list.addItem(item_text)
            item = self.layer_list.item(self.layer_list.count() - 1)
            item.setData(Qt.UserRole, layer.id())
            item.setToolTip(layer.source())
        self.count_label.setText(f"当前工程共 {len(layers)} 个图层")
        if layers:
            self.layer_list.setCurrentRow(0)

    @staticmethod
    def _unique_layer_name(path: Path) -> str:
        existing = {
            layer.name()
            for layer in QgsProject.instance().mapLayers().values()
        }
        base = path.stem or "未命名图层"
        candidate = base
        index = 2
        while candidate in existing:
            candidate = f"{base} ({index})"
            index += 1
        return candidate

    def _load_layer(self, layer_type: str):
        if layer_type == "raster":
            file_filter = (
                "栅格文件 (*.tif *.tiff *.img *.vrt *.jp2);;"
                "所有文件 (*)"
            )
        else:
            file_filter = (
                "矢量文件 (*.shp *.gpkg *.geojson *.json *.kml "
                "*.gml *.tab);;所有文件 (*)"
            )
        path_text, _ = QFileDialog.getOpenFileName(
            self,
            "加载栅格图层" if layer_type == "raster" else "加载矢量图层",
            str(self.start_dir)
            if self.start_dir.is_dir()
            else str(self.start_dir.parent),
            file_filter,
        )
        if not path_text:
            return
        path = Path(path_text)
        layer_name = self._unique_layer_name(path)
        if layer_type == "raster":
            layer = QgsRasterLayer(str(path), layer_name, "gdal")
        else:
            layer = QgsVectorLayer(str(path), layer_name, "ogr")
        if not layer.isValid():
            QMessageBox.warning(
                self,
                "图层加载失败",
                f"无法读取所选数据源：\n{path}",
            )
            return
        if QgsProject.instance().addMapLayer(layer) is None:
            QMessageBox.warning(
                self,
                "图层加载失败",
                f"QGIS 工程未能添加图层：\n{path}",
            )
            return
        self.refresh_layers()
        self.layers_changed.emit()

    def _remove_selected_layer(self):
        item = self.layer_list.currentItem()
        if item is None:
            return
        layer_id = item.data(Qt.UserRole)
        project = QgsProject.instance()
        layer = project.mapLayer(layer_id)
        if layer is None:
            self.refresh_layers()
            return
        layer_name = layer.name()
        answer = QMessageBox.question(
            self,
            "移除图层",
            f"从当前 QGIS 工程移除图层“{layer_name}”？\n\n"
            "只从工程移除，不会删除磁盘上的数据文件。",
            QMessageBox.Yes | QMessageBox.No,
            QMessageBox.No,
        )
        if answer != QMessageBox.Yes:
            return
        project.removeMapLayer(layer_id)
        self.refresh_layers()
        self.layers_changed.emit()


class PredictionHistoryDialog(QDialog):
    """Choose one completed prediction to display without changing latest."""

    def __init__(self, runs: list[dict], parent=None):
        super().__init__(parent)
        self.runs = list(runs)
        self.setWindowTitle("易发性结果历史记录")
        self.resize(760, 430)
        self.setMinimumSize(620, 320)

        layout = QVBoxLayout(self)
        hint = QLabel(
            "选择一次已完成的易发性结果并显示在 QGIS 地图中。"
            "列表按完成时间从新到旧排列，并以成果目录名"
            "（通常为时间戳）标识每次结果。"
            "这里只切换地图图层，不会改变当前研究区的最新成果、"
            "报告或后续建模默认使用的数据。",
            self,
        )
        hint.setWordWrap(True)
        layout.addWidget(hint)

        self.result_list = QListWidget(self)
        self.result_list.setAlternatingRowColors(True)
        for run in self.runs:
            label = str(run.get("display_label") or run.get("output_root"))
            self.result_list.addItem(label)
            item = self.result_list.item(self.result_list.count() - 1)
            item.setData(Qt.UserRole, str(run.get("output_root") or ""))
            item.setToolTip(str(run.get("output_root") or ""))
        if self.runs:
            self.result_list.setCurrentRow(0)
        self.result_list.itemDoubleClicked.connect(
            lambda _item: self.accept()
        )
        layout.addWidget(self.result_list, 1)

        buttons = QDialogButtonBox(
            QDialogButtonBox.Ok | QDialogButtonBox.Cancel,
            self,
        )
        ok_button = buttons.button(QDialogButtonBox.Ok)
        ok_button.setText("显示所选结果")
        buttons.accepted.connect(self.accept)
        buttons.rejected.connect(self.reject)
        layout.addWidget(buttons)

    def selected_run(self) -> dict | None:
        row = self.result_list.currentRow()
        if row < 0 or row >= len(self.runs):
            return None
        return self.runs[row]


class LandslideAIDock(QWidget):
    viewer_requested = pyqtSignal()
    area_changed = pyqtSignal()
    map_refresh_requested = pyqtSignal(bool)

    def __init__(self, iface, parent, plugin_dir: Path):
        super().__init__(parent)
        self.iface = iface
        self.plugin_dir = plugin_dir
        self.settings = QgsSettings()
        self.process = None
        self.report_process = None
        self.knowledge_process = None
        self._knowledge_process_owned = False
        self._knowledge_service_url: str | None = None
        self._knowledge_start_pending = False
        self._knowledge_output = ""
        self._knowledge_poll_deadline = 0.0
        self._pending_agent_start: dict | None = None
        self._knowledge_poll_timer = QTimer(self)
        self._knowledge_poll_timer.setInterval(250)
        self._knowledge_poll_timer.timeout.connect(
            self._poll_knowledge_service
        )
        self._active_report: dict | None = None
        self.pending_lines: list[str] = []
        self.input_ready = False
        self._stdout_buffer = ""
        self._chain_nodes: list[dict] = []
        self._task_summary = ""
        self._task_status = "idle"
        self._task_expanded = False
        self._chain_spinner_phase = 0
        self._chain_spinner_labels: list[QLabel] = []
        self._current_request = ""
        self._current_task_id: str | None = None
        self._current_task_started_at: str | None = None
        self._current_task_started_monotonic: float | None = None
        self._task_terminal_seen = False
        self._stop_requested = False
        self._pending_river_path: str | None = None
        self._pending_admin_boundary_path: str | None = None
        self._area_refresh_pending = False
        self._task_map_touched = False
        self._result_links: dict[str, Path] = {}
        self._result_overview_dir: Path | None = None
        self._result_render_generation = 0
        self._knowledge_citation_links: dict[str, str] = {}
        self._knowledge_citation_apis: dict[str, str] = {}
        self._knowledge_table_meta: dict[str, dict] = {}
        self._knowledge_table_cache: dict[str, dict] = {}
        self._knowledge_table_errors: dict[str, str] = {}
        self._knowledge_tables_expanded: set[str] = set()
        self._last_knowledge_event: dict | None = None
        self._knowledge_citations_expanded = False
        self.current_project_dir: Path | None = None
        self.profile: dict = {"custom_tasks": [], "history": []}
        self._chain_spinner_timer = QTimer(self)
        self._chain_spinner_timer.setInterval(160)
        self._chain_spinner_timer.timeout.connect(
            self._advance_chain_spinner
        )

        self.setMinimumWidth(420)
        self.setMaximumWidth(420)
        self.setMinimumHeight(650)
        self._build_ui()
        self._load_settings()

    def _build_ui(self):
        container = QWidget(self)
        container.setObjectName("LandslideCard")
        layout = QVBoxLayout(container)
        layout.setContentsMargins(10, 8, 10, 8)
        layout.setSpacing(6)

        header = QHBoxLayout()
        header.setSpacing(7)
        self.logo_button = QToolButton(container)
        self.logo_button.setObjectName("LogoButton")
        self.logo_button.setIcon(
            QIcon(
                str(self.plugin_dir / "icon.png")
            )
        )
        self.logo_button.setIconSize(QSize(38, 38))
        self.logo_button.setAutoRaise(True)
        self.logo_button.setToolTip("启动、停止或配置智能体")
        self.agent_menu = QMenu(self.logo_button)
        self.start_button = self.agent_menu.addAction(
            "启动智能体",
            self.start_agent,
        )
        self.stop_button = self.agent_menu.addAction(
            "停止智能体",
            self.stop_agent,
        )
        self.stop_button.setEnabled(False)
        self.logo_button.clicked.connect(self._show_agent_menu)
        self.brand_arrow = QToolButton(container)
        self.brand_arrow.setObjectName("BrandArrow")
        self.brand_arrow.setText("▾")
        self.brand_arrow.setFixedWidth(14)
        self.brand_arrow.setAutoRaise(True)
        self.brand_arrow.clicked.connect(self._show_agent_menu)
        self.brand_arrow.setVisible(False)

        university_label = QLabel(container)
        university_pixmap = QPixmap(
            str(self.plugin_dir / "地大图标.jpg")
        )
        if not university_pixmap.isNull():
            university_pixmap = university_pixmap.scaled(
                QSize(38, 38),
                Qt.KeepAspectRatio,
                Qt.SmoothTransformation,
            )
            university_label.setPixmap(university_pixmap)
        university_label.setFixedSize(38, 38)
        university_label.setAlignment(Qt.AlignCenter)
        university_label.setToolTip(
            "中国地质大学（武汉）地理与信息工程学院"
        )
        header.addWidget(university_label)
        header.addWidget(self.logo_button)
        header.addWidget(self.brand_arrow)

        self.config_button = QToolButton(container)
        self.config_button.setObjectName("HeaderMenuButton")
        self.config_button.setText("配置")
        self.config_button.setFixedWidth(72)
        self.config_button.setPopupMode(QToolButton.InstantPopup)
        self.config_menu = QMenu(self.config_button)
        self.config_menu.addAction(
            "研究项目管理...",
            self.open_project_manager,
        )
        self.config_menu.addAction(
            "程序目录与解释器...",
            self.open_config_dialog,
        )
        self.config_menu.addAction(
            "研究区设置...",
            self.open_research_area_dialog,
        )
        self.config_menu.addAction(
            "天地图 tk...",
            self.configure_tianditu_token,
        )
        self.config_button.setMenu(self.config_menu)
        header.addWidget(self.config_button)

        self.function_button = QToolButton(container)
        self.function_button.setObjectName("HeaderMenuButton")
        self.function_button.setText("功能")
        self.function_button.setFixedWidth(72)
        self.function_button.setPopupMode(QToolButton.InstantPopup)
        self.function_menu = QMenu(self.function_button)
        self.quick_menu = self.function_menu.addMenu("快速任务")
        self.quick_menu.addAction(
            "检查环境",
            lambda: self.send_prompt(CHECK_PROMPT),
        )
        self.preprocess_action = self.quick_menu.addAction(
            "准备当前项目数据...",
            self.open_preprocessing_dialog,
        )
        self.quick_menu.addAction("运行完整分析", self.start_workflow)
        self.quick_menu.addAction(
            "确认当前操作",
            lambda: self.send_prompt("yes"),
        )
        self.quick_menu.addSeparator()
        self.quick_menu.addAction(
            "管理自定义快捷任务...",
            self.open_quick_task_dialog,
        )
        self.quick_custom_start = self.quick_menu.addSeparator()
        self.function_menu.addSeparator()
        self.function_menu.addAction(
            "手动分级阈值...",
            self.open_threshold_dialog,
        )
        render_menu = self.function_menu.addMenu("当前栅格渲染")
        render_menu.addAction(
            "分位数绿→红五级",
            lambda: self.render_active_raster("quantile"),
        )
        render_menu.addAction(
            "等间距绿→红五级",
            lambda: self.render_active_raster("equal_interval"),
        )
        render_menu.addAction(
            "按 1–5 分类值",
            lambda: self.render_active_raster("class"),
        )
        map_menu = self.function_menu.addMenu("地图与成果")
        map_menu.addAction(
            "载入最新预测",
            self.load_latest_prediction,
        )
        map_menu.addAction(
            "历史记录...",
            self.select_historical_prediction,
        )
        map_menu.addAction(
            "查看评价报告",
            self.view_evaluation_report,
        )
        map_menu.addAction(
            "生成风险简报",
            self.view_risk_brief,
        )
        map_menu.addAction(
            "独立地图与布局视图",
            self.open_standalone_viewer,
        )
        map_menu.addAction(
            "打开成果目录",
            self.open_output_directory,
        )
        map_menu.addSeparator()
        map_menu.addAction(
            "图层管理（加载/移除）...",
            self.open_layer_manager,
        )
        self.function_button.setMenu(self.function_menu)
        header.addWidget(self.function_button)

        header.addStretch(1)
        self.status_label = QLabel("● 未启动", container)
        self.status_label.setStyleSheet(
            "color: #dc2626; font-size: 14px; font-weight: 400;"
        )
        header.addWidget(self.status_label)
        layout.addLayout(header)

        divider = QFrame(container)
        divider.setFrameShape(QFrame.HLine)
        divider.setStyleSheet("color: #e2e8f0;")
        layout.addWidget(divider)

        area_bar = QFrame(container)
        area_bar.setObjectName("CurrentAreaBar")
        area_bar_layout = QHBoxLayout(area_bar)
        area_bar_layout.setContentsMargins(8, 5, 8, 5)
        area_bar_layout.setSpacing(6)
        self.current_area_label = QLabel("当前项目：未设置", area_bar)
        self.current_area_label.setStyleSheet(
            "color:#1e293b;font-size:12px;font-weight:600;"
        )
        self.current_area_label.setToolTip("当前研究项目的数据与成果")
        self.current_area_button = QToolButton(area_bar)
        self.current_area_button.setText("项目")
        self.current_area_button.setAutoRaise(True)
        self.current_area_button.setToolTip(
            "新建、打开或切换研究项目"
        )
        self.current_area_button.clicked.connect(
            self.open_project_manager
        )
        area_bar_layout.addWidget(self.current_area_label, 1)
        area_bar_layout.addWidget(self.current_area_button)
        layout.addWidget(area_bar)

        recommendation_shell = QFrame(container)
        recommendation_shell.setObjectName("RecommendationShell")
        recommendation_layout = QVBoxLayout(recommendation_shell)
        recommendation_layout.setContentsMargins(4, 4, 4, 4)
        recommendation_layout.setSpacing(4)
        recommendation_header = QHBoxLayout()
        recommendation_header.addWidget(QLabel("常用任务", recommendation_shell))
        recommendation_header.addStretch(1)
        manage_button = QToolButton(recommendation_shell)
        manage_button.setText("管理")
        manage_button.setAutoRaise(True)
        manage_button.clicked.connect(self.open_quick_task_dialog)
        recommendation_header.addWidget(manage_button)
        recommendation_layout.addLayout(recommendation_header)
        self.recommendation_grid = QGridLayout()
        self.recommendation_grid.setContentsMargins(0, 0, 0, 0)
        self.recommendation_grid.setHorizontalSpacing(5)
        self.recommendation_grid.setVerticalSpacing(5)
        recommendation_layout.addLayout(self.recommendation_grid)
        layout.addWidget(recommendation_shell)

        chain_shell = QFrame(container)
        chain_shell.setObjectName("TaskChainShell")
        chain_shell_layout = QVBoxLayout(chain_shell)
        chain_shell_layout.setContentsMargins(0, 0, 0, 0)
        chain_shell_layout.setSpacing(0)
        self.chain_scroll = QScrollArea(chain_shell)
        self.chain_scroll.setObjectName("TaskChainScroll")
        self.chain_scroll.setWidgetResizable(True)
        self.chain_scroll.setHorizontalScrollBarPolicy(Qt.ScrollBarAlwaysOff)
        self.chain_scroll.setVerticalScrollBarPolicy(Qt.ScrollBarAsNeeded)
        self.chain_scroll.setFrameShape(QFrame.NoFrame)
        self.chain_scroll.setStyleSheet(
            "QScrollArea{border:none;background:#ffffff;}"
        )
        self.chain_scroll.setFixedHeight(42)
        self.chain_widget = QWidget()
        self.chain_widget.setObjectName("TaskChainContent")
        self.chain_widget.setStyleSheet("background:#ffffff;")
        self.chain_layout = QVBoxLayout(self.chain_widget)
        self.chain_layout.setContentsMargins(10, 7, 8, 7)
        self.chain_layout.setSpacing(3)
        self.chain_scroll.setWidget(self.chain_widget)
        chain_shell_layout.addWidget(self.chain_scroll)
        layout.addWidget(chain_shell)
        self.status_detail = QLabel("准备就绪", container)
        self.status_detail.setObjectName("StatusDetail")
        self.status_detail.setWordWrap(True)
        layout.addWidget(self.status_detail)

        config_widget = QWidget()
        config_layout = QFormLayout(config_widget)
        config_layout.setContentsMargins(4, 4, 4, 4)
        self.project_edit = QLineEdit(config_widget)
        self.interpreter_edit = QLineEdit(config_widget)

        project_row = QWidget(config_widget)
        project_layout = QHBoxLayout(project_row)
        project_layout.setContentsMargins(0, 0, 0, 0)
        project_layout.addWidget(self.project_edit, 1)
        project_browse = QPushButton("选择", project_row)
        project_browse.clicked.connect(self._browse_project)
        project_layout.addWidget(project_browse)

        interpreter_row = QWidget(config_widget)
        interpreter_layout = QHBoxLayout(interpreter_row)
        interpreter_layout.setContentsMargins(0, 0, 0, 0)
        interpreter_layout.addWidget(self.interpreter_edit, 1)
        interpreter_browse = QPushButton("选择", interpreter_row)
        interpreter_browse.clicked.connect(self._browse_interpreter)
        interpreter_layout.addWidget(interpreter_browse)

        config_layout.addRow("程序目录", project_row)
        config_layout.addRow("Python", interpreter_row)
        self.config_dialog = PanelDialog(
            "运行配置",
            config_widget,
            self,
        )

        threshold_widget = QWidget()
        threshold_layout = QVBoxLayout(threshold_widget)
        threshold_layout.setContentsMargins(4, 4, 4, 4)
        self.use_manual_thresholds = QCheckBox(
            "使用手动概率阈值（fixed）",
            threshold_widget,
        )
        threshold_layout.addWidget(self.use_manual_thresholds)

        threshold_row = QHBoxLayout()
        self.threshold_inputs = []
        for index, default in enumerate(DEFAULT_FIXED_THRESHOLDS, 1):
            threshold_row.addWidget(
                QLabel(f"t{index}", threshold_widget)
            )
            field = QDoubleSpinBox(threshold_widget)
            field.setRange(0.0, 1.0)
            field.setDecimals(6)
            field.setSingleStep(0.001)
            field.setValue(default)
            field.setEnabled(False)
            self.threshold_inputs.append(field)
            threshold_row.addWidget(field)
        threshold_layout.addLayout(threshold_row)
        threshold_layout.addWidget(
            QLabel(
                "score ≤ t1：极低；t1–t2：低；t2–t3：中；"
                "t3–t4：高；> t4：极高",
                threshold_widget,
            )
        )
        self.use_manual_thresholds.toggled.connect(
            self._set_threshold_fields_enabled
        )
        self.threshold_dialog = PanelDialog(
            "手动分级阈值",
            threshold_widget,
            self,
        )

        self.log = QTextBrowser(container)
        self.log.setObjectName("ChatLog")
        self.log.setMinimumHeight(320)
        self.log.setReadOnly(True)
        self.log.setOpenLinks(False)
        self.log.setOpenExternalLinks(False)
        self.log.setFrameShape(QFrame.NoFrame)
        self.log.setHorizontalScrollBarPolicy(Qt.ScrollBarAlwaysOff)
        self._result_document = ResultTextDocument(self.log)
        text_option = QTextOption()
        text_option.setWrapMode(
            QTextOption.WrapAtWordBoundaryOrAnywhere
        )
        self._result_document.setDefaultTextOption(
            text_option
        )
        self.log.setDocument(self._result_document)
        self.log.anchorClicked.connect(self._handle_result_link)
        self.empty_state = QWidget(container)
        empty_layout = QVBoxLayout(self.empty_state)
        empty_layout.setContentsMargins(28, 28, 28, 28)
        empty_layout.addStretch(1)
        empty_icon = QLabel(self.empty_state)
        pixmap = QPixmap(
            str(
                self.plugin_dir
                / "assets"
                / "chat_bubble.svg"
            )
        )
        if not pixmap.isNull():
            empty_icon.setPixmap(
                pixmap.scaled(
                    68,
                    68,
                    Qt.KeepAspectRatio,
                    Qt.SmoothTransformation,
                )
            )
        empty_icon.setAlignment(Qt.AlignCenter)
        empty_layout.addWidget(empty_icon)
        empty_text = QLabel(
            "执行状态和结果会显示在这里。\n"
            "首次使用请先启动 QGIS MCP 服务。",
            self.empty_state,
        )
        empty_text.setAlignment(Qt.AlignCenter)
        empty_text.setWordWrap(True)
        empty_text.setStyleSheet(
            "color: #8a93a3; font-size: 14px; line-height: 160%;"
        )
        empty_layout.addWidget(empty_text)
        empty_layout.addStretch(1)

        self.log_stack = QStackedWidget(container)
        self.log_stack.setObjectName("ChatStack")
        self.log_stack.addWidget(self.empty_state)
        self.log_stack.addWidget(self.log)
        self.log_stack.setCurrentWidget(self.empty_state)
        layout.addWidget(self.log_stack, 1)

        input_shell = QFrame(container)
        input_shell.setObjectName("InputShell")
        input_row = QHBoxLayout(input_shell)
        input_row.setContentsMargins(6, 5, 5, 5)
        input_row.setSpacing(6)
        self.input_edit = QLineEdit(input_shell)
        self.input_edit.setObjectName("ChatInput")
        self.input_edit.setPlaceholderText(
            "输入任务或确认词，按 Enter 发送"
        )
        send_button = QPushButton("发送", input_shell)
        send_button.setObjectName("SendButton")
        self.input_edit.returnPressed.connect(self._send_input)
        send_button.clicked.connect(self._send_input)
        input_row.addWidget(self.input_edit, 1)
        input_row.addWidget(send_button)
        layout.addWidget(input_shell)

        self.setStyleSheet(
            """
            QWidget#LandslideCard {
                background: #ffffff;
                border: none;
                border-radius: 0;
            }
            QToolButton#HeaderMenuButton {
                font-size: 14px;
                font-weight: 400;
                padding: 6px 8px;
                border: 1px solid #dbe3ef;
                border-radius: 6px;
                background: #ffffff;
            }
            QToolButton#HeaderMenuButton:hover {
                background: #eff6ff;
                border-color: #2563eb;
                color: #1d4ed8;
            }
            QToolButton#LogoButton {
                border: none;
                background: transparent;
            }
            QToolButton#BrandArrow {
                border: none;
                background: transparent;
                padding: 0 6px 0 0;
                font-size: 14px;
                color: #2563eb;
            }
            QTextBrowser#ChatLog {
                border: none;
                background: #ffffff;
                font-size: 14px;
                padding: 4px;
            }
            QFrame#RecommendationShell {
                background: #f8fafc;
                border: 1px solid #e2e8f0;
                border-radius: 8px;
            }
            QFrame#TaskChainShell {
                background: #ffffff;
                border: 1px solid #e2e8f0;
                border-radius: 8px;
            }
            QFrame#CurrentAreaBar {
                background: #eff6ff;
                border: 1px solid #dbeafe;
                border-radius: 6px;
            }
            QPushButton#RecommendationButton {
                text-align: left;
                border: 1px solid #dbe3ef;
                border-radius: 6px;
                padding: 6px 8px;
                background: #ffffff;
                color: #1e293b;
                font-size: 13px;
            }
            QPushButton#RecommendationButton:hover {
                border-color: #2563eb;
                background: #eff6ff;
            }
            QLabel#StatusDetail {
                color: #64748b;
                font-size: 12px;
                padding: 0 3px;
            }
            QScrollArea {
                border: none;
                background: transparent;
            }
            QWidget#ChatStack {
                border: none;
                background: #ffffff;
            }
            QFrame#InputShell {
                background: #f1f5f9;
                border: 1px solid #e2e8f0;
                border-radius: 10px;
            }
            QLineEdit#ChatInput {
                border: none;
                border-radius: 7px;
                padding: 5px;
                background: transparent;
                font-size: 14px;
            }
            QLineEdit#ChatInput:focus {
                background: #ffffff;
                border: 1px solid #60a5fa;
            }
            QPushButton#SendButton {
                border: 1px solid #2563eb;
                border-radius: 8px;
                padding: 6px 14px;
                background: #2563eb;
                color: white;
                font-weight: 400;
                font-size: 14px;
            }
            QMenu {
                background: #ffffff;
                border: 1px solid #cbd5e1;
                padding: 4px;
            }
            QMenu::item {
                padding: 6px 24px 6px 10px;
            }
            QMenu::item:selected {
                background: #eff6ff;
                color: #0f172a;
            }
            """
        )
        root_layout = QVBoxLayout(self)
        root_layout.setContentsMargins(0, 0, 0, 0)
        root_layout.addWidget(container)

    def _load_settings(self):
        discovered_root = find_project_root(self.plugin_dir)
        default_root = (
            str(discovered_root)
            if discovered_root is not None
            else ""
        )
        project_root = self.settings.value(
            "landslide_ai/project_root",
            default_root,
            type=str,
        )
        self.project_edit.setText(project_root)
        current_project = self.settings.value(
            "landslide_ai/current_project_dir",
            "",
            type=str,
        )
        current_path = (
            Path(current_project).expanduser()
            if current_project
            else None
        )
        if (
            current_path is not None
            and (current_path / "project.json").is_file()
        ):
            self.current_project_dir = current_path.resolve()
        else:
            self.current_project_dir = None
            if current_project:
                self.settings.remove(
                    "landslide_ai/current_project_dir"
                )
        default_interpreter = (
            str(interpreter_for_project(Path(project_root)))
            if project_root
            else ""
        )
        interpreter = self.settings.value(
            "landslide_ai/interpreter",
            default_interpreter,
            type=str,
        )
        self.interpreter_edit.setText(interpreter)
        self.use_manual_thresholds.setChecked(
            self.settings.value(
                "landslide_ai/use_manual_thresholds",
                False,
                type=bool,
            )
        )
        for index, field in enumerate(self.threshold_inputs, 1):
            value = self.settings.value(
                f"landslide_ai/threshold_{index}",
                DEFAULT_FIXED_THRESHOLDS[index - 1],
                type=float,
            )
            field.setValue(float(value))
        self._set_threshold_fields_enabled(
            self.use_manual_thresholds.isChecked()
        )
        self._load_assistant_profile()
        self._refresh_quick_tasks()
        self._refresh_current_area_label()
        self._refresh_recommendations()
        self._render_chain()

    def _refresh_current_area_label(self):
        project_root = self._backend_paths()[0]
        if project_root is None:
            self.preprocess_action.setText("准备当前项目数据...")
            self.current_area_label.setText("尚未打开研究项目")
            self.current_area_label.setToolTip(
                "请点击“项目”，打开已有研究项目或新建项目。"
            )
            return
        info = None
        try:
            info = project_summary(project_root)
        except Exception:
            info = None
        if info is not None:
            self.preprocess_action.setText("准备当前项目数据...")
            self.current_area_label.setText(
                f"当前项目：{info.get('name') or project_root.name}"
            )
            saved = (
                "已保存"
                if info.get("qgis_project_exists")
                else "尚未保存"
            )
            self.current_area_label.setToolTip(
                f"项目目录：{info.get('root')}\n"
                f"标准化数据：{info.get('data_dir')}\n"
                f"成果目录：{info.get('output_dir')}\n"
                f"QGIS 工程：{info.get('qgis_project')}（{saved}）"
            )
            return
        self.preprocess_action.setText("准备当前项目数据...")
        self.current_area_label.setText("研究项目不可用")
        self.current_area_label.setToolTip(
            "无法读取当前项目的 project.json 或状态库，"
            "请通过“项目”面板重新打开有效项目。"
        )

    def open_research_area_dialog(self):
        project_root, _ = self._backend_paths()
        if project_root is None:
            QMessageBox.warning(
                self,
                "尚未打开研究项目",
                "请先点击“项目”，打开或新建一个研究项目。",
            )
            return
        dialog = ResearchAreaDialog(project_root, self)
        accepted = dialog.exec_() == QDialog.Accepted
        if accepted or dialog.changed:
            self._refresh_current_area_label()
            self._refresh_recommendations()
            self.area_changed.emit()
            self._append_log("当前项目矢量设置已更新。")

    def _save_settings(self):
        self.settings.setValue(
            "landslide_ai/project_root",
            self.project_edit.text().strip(),
        )
        self.settings.setValue(
            "landslide_ai/interpreter",
            self.interpreter_edit.text().strip(),
        )
        if self.current_project_dir is not None:
            self.settings.setValue(
                "landslide_ai/current_project_dir",
                str(self.current_project_dir),
            )
        else:
            self.settings.remove("landslide_ai/current_project_dir")
        self.settings.setValue(
            "landslide_ai/use_manual_thresholds",
            self.use_manual_thresholds.isChecked(),
        )
        for index, field in enumerate(self.threshold_inputs, 1):
            self.settings.setValue(
                f"landslide_ai/threshold_{index}",
                field.value(),
            )

    def _assistant_profile_path(self) -> Path | None:
        project_root = self._backend_paths()[0]
        if project_root is None:
            return None
        return profile_path(project_root)

    def _load_assistant_profile(self):
        self.profile = load_profile(self._assistant_profile_path())

    def _save_assistant_profile(self):
        save_profile(
            self._assistant_profile_path(),
            self.profile,
        )

    def _refresh_quick_tasks(self):
        for action in list(self.quick_menu.actions()):
            if action.data() == "custom_task":
                self.quick_menu.removeAction(action)
        for task in self.profile.get("custom_tasks", []):
            action = self.quick_menu.addAction(
                task["title"],
                lambda checked=False, prompt=task["prompt"]: (
                    self.send_prompt(prompt)
                ),
            )
            action.setData("custom_task")

    def _refresh_recommendations(self):
        while self.recommendation_grid.count():
            item = self.recommendation_grid.takeAt(0)
            widget = item.widget()
            if widget is not None:
                widget.deleteLater()
        project_root = self._backend_paths()[0]
        try:
            has_active_raster = self.iface.activeLayer() is not None
        except (AttributeError, RuntimeError):
            has_active_raster = False
        recommendations = build_recommendations(
            self.profile,
            project_root,
            has_active_raster,
        )
        for index, recommendation in enumerate(recommendations):
            button = QPushButton(recommendation["title"])
            button.setObjectName("RecommendationButton")
            button.setCursor(Qt.PointingHandCursor)
            button.setToolTip(
                "点击后自动生成并发送任务请求"
            )
            button.clicked.connect(
                lambda checked=False, item=recommendation: (
                    self.run_recommendation(item)
                )
            )
            self.recommendation_grid.addWidget(
                button,
                index // 2,
                index % 2,
            )

    def run_recommendation(self, recommendation: dict):
        action = recommendation.get("action")
        if action == "load_latest":
            self.load_latest_prediction()
            return
        if action == "open_output":
            self.open_output_directory()
            return
        if action == "view_report":
            self.view_evaluation_report()
            return
        if action == "view_brief":
            self.view_risk_brief()
            return
        if action == "render_raster":
            self.render_active_raster("quantile")
            return
        if action == "prepare_data":
            self.open_preprocessing_dialog()
            return
        if recommendation.get("id") == "susceptibility":
            self.start_workflow()
            return
        prompt = recommendation.get("prompt", "")
        if prompt:
            self.send_prompt(prompt)

    def open_quick_task_dialog(self):
        panel = QWidget()
        layout = QVBoxLayout(panel)
        task_list = QListWidget(panel)
        for task in self.profile.get("custom_tasks", []):
            task_list.addItem(task["title"])
        layout.addWidget(task_list, 1)
        buttons = QHBoxLayout()
        add_button = QPushButton("新增", panel)
        edit_button = QPushButton("编辑", panel)
        delete_button = QPushButton("删除", panel)
        pin_button = QPushButton("固定/取消", panel)
        up_button = QPushButton("上移", panel)
        down_button = QPushButton("下移", panel)
        clear_history_button = QPushButton("清空历史", panel)
        buttons.addWidget(add_button)
        buttons.addWidget(edit_button)
        buttons.addWidget(delete_button)
        buttons.addWidget(pin_button)
        buttons.addWidget(up_button)
        buttons.addWidget(down_button)
        buttons.addWidget(clear_history_button)
        buttons.addStretch(1)
        layout.addLayout(buttons)

        def add_task():
            title, accepted = QInputDialog.getText(
                panel,
                "新增快捷任务",
                "任务名称：",
            )
            if not accepted or not title.strip():
                return
            prompt, accepted = QInputDialog.getMultiLineText(
                panel,
                "新增快捷任务",
                "自动发送的完整任务请求：",
            )
            if not accepted or not prompt.strip():
                return
            self.profile["custom_tasks"].append(
                {
                    "id": uuid.uuid4().hex[:8],
                    "title": title.strip()[:30],
                    "prompt": prompt.strip(),
                }
            )
            task_list.addItem(title.strip()[:30])
            self._save_assistant_profile()
            self._refresh_quick_tasks()
            self._refresh_recommendations()

        def edit_task():
            row = task_list.currentRow()
            tasks = self.profile.get("custom_tasks", [])
            if row < 0 or row >= len(tasks):
                return
            task = tasks[row]
            title, accepted = QInputDialog.getText(
                panel,
                "编辑快捷任务",
                "任务名称：",
                text=task["title"],
            )
            if not accepted or not title.strip():
                return
            prompt, accepted = QInputDialog.getMultiLineText(
                panel,
                "编辑快捷任务",
                "自动发送的完整任务请求：",
                task["prompt"],
            )
            if not accepted or not prompt.strip():
                return
            task["title"] = title.strip()[:30]
            task["prompt"] = prompt.strip()
            task_list.currentItem().setText(task["title"])
            self._save_assistant_profile()
            self._refresh_quick_tasks()
            self._refresh_recommendations()

        def delete_task():
            row = task_list.currentRow()
            tasks = self.profile.get("custom_tasks", [])
            if row < 0 or row >= len(tasks):
                return
            tasks.pop(row)
            task_list.takeItem(row)
            self._save_assistant_profile()
            self._refresh_quick_tasks()
            self._refresh_recommendations()

        def clear_history():
            answer = QMessageBox.question(
                panel,
                "清空任务历史",
                "确定清空历史记录吗？自定义快捷任务会保留。",
            )
            if answer != QMessageBox.Yes:
                return
            self.profile["history"] = []
            self._save_assistant_profile()
            self._refresh_recommendations()

        def toggle_pin():
            row = task_list.currentRow()
            tasks = self.profile.get("custom_tasks", [])
            if row < 0 or row >= len(tasks):
                return
            tasks[row]["pinned"] = not bool(tasks[row].get("pinned"))
            self._save_assistant_profile()
            self._refresh_recommendations()

        def move_task(offset: int):
            row = task_list.currentRow()
            target = row + offset
            tasks = self.profile.get("custom_tasks", [])
            if row < 0 or target < 0 or target >= len(tasks):
                return
            tasks[row], tasks[target] = tasks[target], tasks[row]
            item = task_list.takeItem(row)
            task_list.insertItem(target, item)
            task_list.setCurrentRow(target)
            self._save_assistant_profile()
            self._refresh_quick_tasks()
            self._refresh_recommendations()

        add_button.clicked.connect(add_task)
        edit_button.clicked.connect(edit_task)
        delete_button.clicked.connect(delete_task)
        pin_button.clicked.connect(toggle_pin)
        up_button.clicked.connect(lambda: move_task(-1))
        down_button.clicked.connect(lambda: move_task(1))
        clear_history_button.clicked.connect(clear_history)
        dialog = PanelDialog("管理自定义快捷任务", panel, self)
        dialog.exec_()

    def _set_threshold_fields_enabled(self, enabled: bool):
        for field in self.threshold_inputs:
            field.setEnabled(bool(enabled))

    def open_config_dialog(self):
        self.config_dialog.exec_()
        if (
            self.current_project_dir is None
            or not (
                self.current_project_dir / "project.json"
            ).is_file()
        ):
            self.current_project_dir = None
        self._save_settings()
        self._load_assistant_profile()
        self._refresh_quick_tasks()
        self._refresh_current_area_label()
        self._refresh_recommendations()
        self.area_changed.emit()

    def configure_tianditu_token(self):
        current = self.settings.value(
            "landslide_ai/tianditu_token",
            "",
            type=str,
        )
        value, accepted = QInputDialog.getText(
            self,
            "天地图 tk",
            "输入天地图浏览器端 tk（留空表示清除）：",
            QLineEdit.Password,
            current,
        )
        if not accepted:
            return
        self.settings.setValue(
            "landslide_ai/tianditu_token",
            value.strip(),
        )
        self._append_log(
            "天地图 tk 已更新。若地图已打开，请点击“刷新”。"
        )

    def _show_agent_menu(self):
        self.agent_menu.popup(
            self.brand_arrow.mapToGlobal(
                QPoint(0, self.brand_arrow.height())
            )
        )

    def open_threshold_dialog(self):
        self.threshold_dialog.exec_()
        self._save_settings()

    def _build_workflow_prompt(self, data_dir: str | None = None) -> str:
        if not self.use_manual_thresholds.isChecked():
            prompt = WORKFLOW_PROMPT
        else:
            thresholds = validate_fixed_thresholds(
                [field.value() for field in self.threshold_inputs]
            )
            prompt = (
                "请调用 run_susceptibility_workflow，使用 random_forest "
                "完成滑坡易发性分析，进行空间交叉验证和发生概率校准。"
                "classification_method 必须使用 fixed，"
                "classification_boundaries 为 "
                f"{json.dumps(list(thresholds))}；"
                "生成评价图表并在 QGIS 中导出专题图。"
            )
        if data_dir:
            prompt += (
                "本次必须使用用户已完成预处理的数据，data_dir 参数为 "
                f"{json.dumps(str(data_dir), ensure_ascii=False)}；"
                "不得改用默认标注数据。"
            )
        else:
            project_root = self._backend_paths()[0]
            if project_root is not None:
                try:
                    area = current_research_area(project_root)
                except Exception:
                    area = None
                if (
                    area is not None
                    and area.get("data_dir")
                ):
                    prompt += (
                        "本次必须使用当前项目研究区"
                        f"（{area.get('name')}）的标准化数据，"
                        "data_dir 参数为 "
                        f"{json.dumps(str(area['data_dir']), ensure_ascii=False)}；"
                        "不得改用其他项目的数据。"
                    )
        return prompt

    def start_workflow(self):
        try:
            prompt = self._build_workflow_prompt()
        except ValueError as error:
            QMessageBox.warning(
                self,
                "阈值无效",
                str(error),
            )
            return
        self._save_settings()
        self.send_prompt(prompt)

    def open_preprocessing_dialog(self):
        project_root, _ = self._backend_paths()
        if project_root is None:
            QMessageBox.warning(
                self,
                "尚未打开研究项目",
                "请先点击“项目”，打开或新建一个研究项目。",
            )
            return
        dialog = PreprocessingDialog(project_root, self)
        if dialog.exec_() != QDialog.Accepted or not dialog.payload:
            return
        self._pending_river_path = dialog.payload.get("river_path")
        self._pending_admin_boundary_path = dialog.payload.get(
            "admin_boundary_path"
        )
        prompt_payload = {
            key: value
            for key, value in dialog.payload.items()
            if key not in {"river_path", "admin_boundary_path"}
        }
        if prompt_payload.get("grid_reference") is None:
            prompt_payload.pop("grid_reference", None)
        prompt = (
            "请调用 run_preprocessing_workflow 准备当前研究项目的数据。"
            "以下参数来自标准命名文件夹扫描和用户在数据准备界面中的"
            "确认，包含已确认的标准因子映射、自定义因子名称与类型；"
            "不得擅自更改映射、替用户猜因子或补充未确认文件："
            f"{json.dumps(prompt_payload, ensure_ascii=False)}。"
            "完成后只报告标准化结果、核心因子状态、自定义因子和未提供"
            "的可选因子，不要自动开始易发性制图。"
        )
        self.send_prompt(prompt)

    def _browse_project(self):
        selected = QFileDialog.getExistingDirectory(
            self,
            "选择 Landslide_AI_Agent 程序目录",
            self.project_edit.text() or str(Path.home()),
        )
        if selected:
            self.project_edit.setText(selected)
            interpreter = interpreter_for_project(Path(selected))
            if interpreter.is_file():
                self.interpreter_edit.setText(str(interpreter))

    def _browse_interpreter(self):
        selected, _ = QFileDialog.getOpenFileName(
            self,
            "选择程序虚拟环境中的 Python",
            self.interpreter_edit.text() or str(Path.home()),
            "Python (python.exe python);;所有文件 (*)",
        )
        if selected:
            self.interpreter_edit.setText(selected)

    def _application_paths(self) -> tuple[Path, Path]:
        application_root = Path(self.project_edit.text().strip())
        interpreter = Path(self.interpreter_edit.text().strip())
        return application_root, interpreter

    def _backend_paths(self) -> tuple[Path | None, Path]:
        """Return the active project root and the application interpreter."""
        _application_root, interpreter = self._application_paths()
        current = self.current_project_dir
        if (
            current is not None
            and (current / "project.json").is_file()
        ):
            return current.resolve(), interpreter
        return None, interpreter

    def _project_qgis_path(self, root: Path) -> Path:
        payload_path = root / "project.json"
        if payload_path.is_file():
            try:
                payload = json.loads(
                    payload_path.read_text(encoding="utf-8")
                )
                value = (payload.get("paths") or {}).get(
                    "qgis_project",
                    "project.qgz",
                )
                candidate = Path(str(value))
                if not candidate.is_absolute():
                    candidate = root / candidate
                return candidate.resolve()
            except (OSError, json.JSONDecodeError):
                pass
        return (root / "project.qgz").resolve()

    def _save_qgis_project(self, root: Path) -> tuple[bool, str]:
        target = self._project_qgis_path(root)
        try:
            target.parent.mkdir(parents=True, exist_ok=True)
            if target.is_file():
                shutil.copy2(
                    target,
                    target.with_name(target.name + ".bak"),
                )
        except OSError:
            # A backup failure must not prevent the user's explicit save.
            pass
        try:
            QgsProject.instance().setFilePathStorage(
                Qgis.FilePathType.Relative
            )
            QgsProject.instance().writeEntryBool(
                "Paths",
                "Absolute",
                False,
            )
        except Exception:
            pass
        ok = bool(
            QgsProject.instance().write(str(target))
        )
        if not ok:
            return False, f"无法写入 QGIS 工程：{target}"
        mark_qgis_project_saved(root)
        return True, str(target)

    def _load_qgis_project(self, root: Path) -> bool:
        target = self._project_qgis_path(root)
        qgs_project = QgsProject.instance()
        if target.is_file():
            if qgs_project.read(str(target)):
                return True
            QMessageBox.critical(
                self,
                "工程打开失败",
                f"无法打开目标项目的 QGIS 工程：\n{target}",
            )
            return False
        qgs_project.clear()
        qgs_project.setFileName(str(target))
        try:
            payload = json.loads(
                (root / "project.json").read_text(encoding="utf-8")
            )
            title = str(payload.get("name") or root.name)
        except (OSError, json.JSONDecodeError):
            title = root.name
        qgs_project.setTitle(title)
        return True

    def open_project_manager(self):
        dialog = ProjectManagerDialog(self)
        if (
            dialog.exec_() == QDialog.Accepted
            and dialog.selected_project is not None
        ):
            self.switch_project(dialog.selected_project)

    def switch_project(self, target: Path) -> bool:
        """Save the old QGIS project, bind the new folder and restart safely."""
        target = Path(target).expanduser().resolve()
        if project_summary(target) is None:
            QMessageBox.warning(
                self,
                "项目无效",
                f"无法打开研究项目：\n{target}",
            )
            return False
        current_root, _ = self._backend_paths()
        if current_root is not None and current_root.resolve() == target:
            self._refresh_current_area_label()
            return True
        if self.report_process is not None:
            QMessageBox.warning(
                self,
                "报告正在生成",
                "请等待当前报告生成完成，再切换研究项目。",
            )
            return False
        active_agent = self.process is not None
        if active_agent and (
            self._task_status in {"running", "waiting_confirmation"}
            or not self.input_ready
            or bool(self.pending_lines)
        ):
            QMessageBox.warning(
                self,
                "智能体正在执行任务",
                "请等待当前任务完成或先停止智能体，再切换研究项目。",
            )
            return False

        qgs_project = QgsProject.instance()
        dirty = bool(qgs_project.isDirty())
        if dirty:
            current_target = (
                self._project_qgis_path(current_root)
                if current_root is not None
                else None
            )
            box = QMessageBox(self)
            box.setIcon(QMessageBox.Question)
            box.setWindowTitle("切换研究项目")
            box.setText(
                (
                    "当前 QGIS 工程有未保存的修改。切换前是否保存？"
                    if current_target is not None
                    else "当前 QGIS 工程有未保存的修改，但没有已打开的研究项目。"
                )
            )
            if current_target is not None:
                box.setInformativeText(
                    f"保存位置：\n{current_target}"
                )
                save_button = box.addButton(
                    "保存后切换",
                    QMessageBox.AcceptRole,
                )
            else:
                box.setInformativeText(
                    "继续会把 QGIS 当前内容替换为目标研究项目的工程。"
                )
                save_button = None
            discard_button = box.addButton(
                "不保存并切换",
                QMessageBox.DestructiveRole,
            )
            box.addButton("取消", QMessageBox.RejectRole)
            box.exec_()
            clicked = box.clickedButton()
            if save_button is not None and clicked is save_button:
                saved, detail = self._save_qgis_project(current_root)
                if not saved:
                    QMessageBox.warning(
                        self,
                        "保存失败",
                        detail,
                    )
                    return False
            elif clicked is not discard_button:
                return False
        elif (
            current_root is not None
            and qgs_project.fileName()
            and Path(qgs_project.fileName()).resolve()
            == self._project_qgis_path(current_root)
        ):
            # Keep metadata/bookkeeping current when QGIS already considers
            # the project clean but it is bound to the current project file.
            self._save_qgis_project(current_root)

        if active_agent:
            self.stop_agent()
            if self.process is not None:
                old_process = self.process
                try:
                    old_process.finished.disconnect()
                except (RuntimeError, TypeError):
                    pass
                try:
                    old_process.deleteLater()
                except RuntimeError:
                    pass
                self.process = None
                self.input_ready = False
                self._stop_requested = False
                self.start_button.setEnabled(True)
                self.stop_button.setEnabled(False)

        if not self._load_qgis_project(target):
            if active_agent:
                QTimer.singleShot(0, self.start_agent)
            return False
        self.current_project_dir = target
        self.settings.setValue(
            "landslide_ai/current_project_dir",
            str(target),
        )
        self.settings.sync()
        open_research_project(target)
        self.pending_lines.clear()
        self._current_task_id = None
        self._task_status = "idle"
        self._task_summary = ""
        self._task_expanded = False
        self._chain_nodes = []
        self._render_chain()
        self._load_assistant_profile()
        self._refresh_quick_tasks()
        self._refresh_current_area_label()
        self._refresh_recommendations()
        self.area_changed.emit()
        self._append_log(f"已切换到研究项目：{target}")
        if active_agent:
            QTimer.singleShot(0, self.start_agent)
        return True

    def start_agent(self):
        if self.process is not None:
            self._append_log("智能体已经在运行。")
            return
        if self._pending_agent_start is not None:
            return

        application_root, interpreter = self._application_paths()
        project_root, _ = self._backend_paths()
        if project_root is None:
            QMessageBox.warning(
                self,
                "尚未打开研究项目",
                "请先点击“项目”，打开或新建一个研究项目。",
            )
            return
        if not application_root.is_absolute() or not interpreter.is_absolute():
            QMessageBox.warning(
                self,
                "配置不完整",
                "请先选择完整的程序目录和 Python 解释器路径。",
            )
            return

        problems = validate_backend(application_root, interpreter)
        uvx_path = find_uvx()
        if uvx_path is None:
            problems.append(
                "未找到 uvx.exe。请在项目 .env 中设置 "
                "UVX_PATH=D:\\anaconda3\\Scripts\\uvx.exe，"
                "或把 uvx 所在目录加入 Windows 用户 PATH。"
            )
        if problems:
            QMessageBox.warning(
                self,
                "后台环境未就绪",
                "\n".join(problems),
            )
            self._append_log("\n".join(problems))
            return

        self._save_settings()
        self._pending_agent_start = {
            "application_root": application_root,
            "interpreter": interpreter,
            "project_root": project_root,
            "uvx_path": uvx_path,
        }
        self.log.clear()
        self._current_request = ""
        self._current_task_id = None
        self._task_terminal_seen = False
        self._chain_nodes = [
            {
                "kind": "session",
                "name": "启动智能体",
                "status": "running",
            }
        ]
        self._task_summary = "启动智能体"
        self._task_status = "running"
        self._task_expanded = False
        self._render_chain()
        self.status_detail.setText(
            "正在准备知识库服务"
        )
        self.input_ready = False
        self.start_button.setEnabled(False)
        self.stop_button.setEnabled(True)
        self.status_label.setText("● 启动中")
        self.status_label.setStyleSheet(
            "color: #d97706; font-size: 14px; font-weight: 400;"
        )
        self.ensure_knowledge_service()

    def ensure_knowledge_service(self):
        pending = self._pending_agent_start
        if self._knowledge_start_pending:
            return
        application_root = (
            pending["application_root"] if pending is not None else None
        )
        if application_root is None:
            configured_root = self.project_edit.text().strip()
            if configured_root:
                application_root = Path(configured_root)

        environment = _system_environment_dict()
        if application_root is not None:
            dotenv_path = Path(application_root) / ".env"
            for key in ("GEOPAPER_ROOT", "GEOPAPER_KNOWLEDGE_URL"):
                if not environment.get(key):
                    value = read_dotenv_value(dotenv_path, key)
                    if value:
                        environment[key] = value

        current_url = self._knowledge_service_url
        if current_url:
            if is_geopaper_service_ready(current_url):
                if pending is not None:
                    self._launch_agent_process()
                return
            self.stop_knowledge_service()

        preferred_url = geopaper_knowledge_url(environment)
        if is_geopaper_service_ready(preferred_url):
            self._knowledge_service_url = preferred_url
            self._knowledge_process_owned = False
            self._append_log(
                f"已连接运行中的知识库服务：{preferred_url}"
            )
            if pending is not None:
                self._launch_agent_process()
            return

        root = resolve_geopaper_root(application_root, environment)
        if root is None:
            self._append_log(
                "未找到 geopaper 知识库程序，可设置 GEOPAPER_ROOT。"
                + (
                    "本次仍会启动助手，但知识查询暂不可用。"
                    if pending is not None
                    else "知识查询暂不可用。"
                )
            )
            if pending is not None:
                self._launch_agent_process()
            return

        geopaper_python = geopaper_interpreter(root)
        if not geopaper_python.is_file():
            self._append_log(
                f"geopaper 虚拟环境解释器不存在：{geopaper_python}。"
                + (
                    "本次仍会启动助手，但知识查询暂不可用。"
                    if pending is not None
                    else "知识查询暂不可用。"
                )
            )
            if pending is not None:
                self._launch_agent_process()
            return

        port = choose_geopaper_port(geopaper_url_port(preferred_url))
        service_url = f"http://127.0.0.1:{port}"
        process = QProcess(self)
        process.setProgram(str(geopaper_python))
        process.setArguments(
            [
                str(root / "main.py"),
                "web",
                "--port",
                str(port),
            ]
        )
        process.setWorkingDirectory(str(root))
        process.setProcessChannelMode(QProcess.MergedChannels)
        process.readyReadStandardOutput.connect(
            self._read_knowledge_output
        )
        process.errorOccurred.connect(self._knowledge_process_error)
        process.finished.connect(self._knowledge_process_finished)
        process.setProcessEnvironment(
            _qprocess_environment(
                geopaper_service_environment(
                    _system_environment_dict()
                )
            )
        )
        self.knowledge_process = process
        self._knowledge_process_owned = True
        self._knowledge_service_url = service_url
        self._knowledge_output = ""
        self._knowledge_start_pending = True
        self._knowledge_poll_deadline = time.monotonic() + 15.0
        self._append_log(f"正在启动知识库服务：{service_url}")
        process.start()
        self._knowledge_poll_timer.start()

    def _read_knowledge_output(self):
        if self.knowledge_process is None:
            return
        data = bytes(
            self.knowledge_process.readAllStandardOutput()
        ).decode("utf-8", errors="replace")
        if data:
            self._knowledge_output = (
                self._knowledge_output + data
            )[-2000:]

    def _knowledge_process_error(self, error):
        if self.knowledge_process is None:
            return
        self._knowledge_output = (
            f"{self._knowledge_output}\nQProcess error: {error}"
        )[-2000:]

    def _knowledge_process_finished(self, exit_code, exit_status):
        process = self.knowledge_process
        if process is not None:
            process.deleteLater()
        self.knowledge_process = None
        self._knowledge_process_owned = False
        if self._knowledge_start_pending:
            self._knowledge_poll_timer.stop()
            self._knowledge_start_pending = False
            self._knowledge_service_url = None
            detail = " ".join(self._knowledge_output.split())[-300:]
            self._append_log(
                "知识库服务启动失败"
                + (f"：{detail}" if detail else "")
            )
            if self._pending_agent_start is not None:
                self._launch_agent_process()
            return
        if self._knowledge_service_url:
            self._append_log("知识库服务已退出。")
            self._knowledge_service_url = None

    def _poll_knowledge_service(self):
        url = self._knowledge_service_url
        if not self._knowledge_start_pending or not url:
            self._knowledge_poll_timer.stop()
            return
        if is_geopaper_service_ready(url, timeout=0.4):
            self._knowledge_poll_timer.stop()
            self._knowledge_start_pending = False
            self._append_log(f"知识库服务已就绪：{url}")
            if self._pending_agent_start is not None:
                self._launch_agent_process()
            return
        process = self.knowledge_process
        timed_out = time.monotonic() > self._knowledge_poll_deadline
        not_running = (
            process is None
            or process.state() == QProcess.NotRunning
        )
        if timed_out or not_running:
            self._knowledge_poll_timer.stop()
            self._knowledge_start_pending = False
            detail = " ".join(self._knowledge_output.split())[-300:]
            self._append_log(
                "知识库服务启动失败"
                + (f"：{detail}" if detail else "")
            )
            self.stop_knowledge_service()
            if self._pending_agent_start is not None:
                self._launch_agent_process()

    def _launch_agent_process(self):
        pending = self._pending_agent_start
        if pending is None:
            return
        self._pending_agent_start = None
        application_root = pending["application_root"]
        interpreter = pending["interpreter"]
        project_root = pending["project_root"]
        uvx_path = pending["uvx_path"]

        self.process = QProcess(self)
        self.process.setProgram(str(interpreter))
        arguments = [
            str(application_root / "agent.py"),
            "--ui-protocol",
            "--project",
            str(project_root),
        ]
        self.process.setArguments(arguments)
        self.process.setWorkingDirectory(str(application_root))
        self.process.setProcessChannelMode(QProcess.SeparateChannels)
        environment = _qprocess_environment(
            agent_process_environment(
                _system_environment_dict(),
                application_root,
                uvx_path,
                active_project=project_root,
                knowledge_url=self._knowledge_service_url,
            )
        )
        self.process.setProcessEnvironment(environment)
        self.process.readyReadStandardOutput.connect(self._read_output)
        self.process.readyReadStandardError.connect(self._read_stderr)
        self.process.errorOccurred.connect(self._process_error)
        self.process.finished.connect(self._process_finished)
        self.status_detail.setText(
            "请确认 QGIS MCP 服务已启动"
        )
        self.process.start()
        self.input_ready = False

    def stop_knowledge_service(self):
        self._knowledge_poll_timer.stop()
        self._knowledge_start_pending = False
        process = self.knowledge_process
        owned = self._knowledge_process_owned
        self.knowledge_process = None
        self._knowledge_process_owned = False
        self._knowledge_service_url = None
        self._knowledge_output = ""
        if process is None:
            return
        if owned:
            for signal, slot in (
                (process.finished, self._knowledge_process_finished),
                (process.errorOccurred, self._knowledge_process_error),
                (
                    process.readyReadStandardOutput,
                    self._read_knowledge_output,
                ),
            ):
                try:
                    signal.disconnect(slot)
                except (RuntimeError, TypeError):
                    pass
            try:
                self._stop_qprocess_tree(process)
            finally:
                process.deleteLater()
        else:
            process.deleteLater()

    @staticmethod
    def _stop_qprocess_tree(process) -> None:
        """Stop a QProcess and any concrete interpreter it launched."""

        if process is None:
            return
        try:
            running = process.state() != QProcess.NotRunning
        except RuntimeError:
            running = False
        if not running:
            return
        try:
            pid = int(process.processId() or 0)
        except (RuntimeError, TypeError, ValueError):
            pid = 0
        if os.name == "nt" and pid > 0:
            try:
                subprocess.run(
                    [
                        "taskkill",
                        "/PID",
                        str(pid),
                        "/T",
                        "/F",
                    ],
                    stdout=subprocess.DEVNULL,
                    stderr=subprocess.DEVNULL,
                    check=False,
                    timeout=3,
                    creationflags=getattr(
                        subprocess,
                        "CREATE_NO_WINDOW",
                        0,
                    ),
                )
            except (OSError, subprocess.SubprocessError):
                pass
            try:
                process.waitForFinished(1500)
            except RuntimeError:
                return
            try:
                if process.state() == QProcess.NotRunning:
                    return
            except RuntimeError:
                return
        try:
            process.terminate()
            if not process.waitForFinished(1500):
                process.kill()
                process.waitForFinished(1000)
        except RuntimeError:
            pass

    def stop_agent(self):
        if self.process is None:
            if self._pending_agent_start is not None:
                self._pending_agent_start = None
                self.start_button.setEnabled(True)
                self.stop_button.setEnabled(False)
                self.status_label.setText("● 已退出")
                self.status_label.setStyleSheet(
                    "color: #dc2626; font-size: 14px; font-weight: 400;"
                )
                self.status_detail.setText("已取消启动")
                self._stop_requested = False
            return
        self.pending_lines.clear()
        self._stop_requested = True
        self.status_detail.setText("正在取消，请稍候")
        self.process.terminate()
        if not self.process.waitForFinished(1500):
            self.process.kill()
            self.process.waitForFinished(1000)

    @staticmethod
    def _chain_symbol(status: str) -> str:
        return {
            "running": "◐",
            "waiting_confirmation": "!",
            "success": "✓",
            "partial": "◐",
            "failed": "×",
            "cancelled": "–",
            "skipped": "–",
            "none": "·",
        }.get(status, "·")

    @staticmethod
    def _chain_color(status: str) -> str:
        return {
            "running": "#2563eb",
            "waiting_confirmation": "#d97706",
            "success": "#16a34a",
            "partial": "#b45309",
            "failed": "#dc2626",
            "cancelled": "#64748b",
            "skipped": "#64748b",
            "none": "#64748b",
        }.get(status, "#64748b")

    def _append_chain_node(
        self,
        kind: str,
        name: str,
        status: str,
        detail: str = "",
    ):
        node = {
            "kind": kind,
            "name": name,
            "status": status,
        }
        if detail:
            node["detail"] = detail
        self._chain_nodes.append(node)
        self._render_chain()

    def _update_chain_node(
        self,
        kind: str,
        name: str,
        status: str,
        detail: str | None = None,
    ) -> bool:
        candidates = [
            node
            for node in self._chain_nodes
            if node.get("kind") == kind and node.get("name") == name
        ]
        if not candidates:
            return False
        running = [
            node
            for node in candidates
            if node.get("status") == "running"
        ]
        node = running[-1] if running else candidates[-1]
        node["status"] = status
        if detail is not None:
            node["detail"] = detail
        self._render_chain()
        return True

    def _toggle_chain(self):
        self._task_expanded = not self._task_expanded
        self._render_chain()

    def _advance_chain_spinner(self):
        self._chain_spinner_phase = (self._chain_spinner_phase + 1) % 4
        symbol = "◐◓◑◒"[self._chain_spinner_phase]
        for label in list(self._chain_spinner_labels):
            try:
                label.setText(symbol)
            except RuntimeError:
                continue

    def _step_nodes(self) -> list[dict]:
        return [
            node
            for node in self._chain_nodes
            if node.get("kind") != "result"
        ]

    def _task_header_status(self, steps: list[dict]) -> str:
        terminal = {"success", "partial", "failed", "cancelled", "none"}
        if self._task_status in terminal:
            return self._task_status
        if any(
            node.get("status") == "waiting_confirmation"
            for node in steps
        ):
            return "waiting_confirmation"
        return "running"

    def _render_chain(self):
        self._chain_spinner_labels = []
        while self.chain_layout.count():
            item = self.chain_layout.takeAt(0)
            widget = item.widget()
            if widget is not None:
                widget.deleteLater()
        if not self._chain_nodes:
            idle = QLabel("○ 任务步骤会显示在这里", self.chain_widget)
            idle.setStyleSheet(
                "font-size:12px;padding:4px 4px;"
                "color:#64748b;background:transparent;"
            )
            self.chain_layout.addWidget(idle)
            self.chain_scroll.setFixedHeight(42)
            self._chain_spinner_timer.stop()
            return

        steps = self._step_nodes()
        total = len(steps)
        completed = sum(
            1 for node in steps if node.get("status") == "success"
        )
        failed_count = sum(
            1 for node in steps if node.get("status") == "failed"
        )
        waiting = any(
            node.get("status") == "waiting_confirmation"
            for node in steps
        )
        header_status = self._task_header_status(steps)
        terminal = self._task_status in {
            "success",
            "partial",
            "failed",
            "cancelled",
            "none",
        }

        # 第一行：任务总结 + 状态图标 + 展开/收起
        header_widget = QWidget(self.chain_widget)
        header_widget.setStyleSheet("background:transparent;")
        header_layout = QHBoxLayout(header_widget)
        header_layout.setContentsMargins(0, 0, 0, 0)
        header_layout.setSpacing(6)
        header_icon = QLabel(
            self._chain_symbol(header_status),
            header_widget,
        )
        header_icon.setFixedWidth(16)
        header_icon.setAlignment(Qt.AlignCenter)
        header_icon.setStyleSheet(
            "font-size:14px;font-weight:700;"
            f"color:{self._chain_color(header_status)};"
            "background:transparent;"
        )
        if header_status == "running":
            self._chain_spinner_labels.append(header_icon)
        header_layout.addWidget(header_icon)
        summary = QLabel(
            _short_text(self._task_summary or "任务执行", 22),
            header_widget,
        )
        summary.setStyleSheet(
            "font-size:13px;font-weight:600;color:#1e293b;"
            "background:transparent;"
        )
        summary.setToolTip(self._current_request or self._task_summary)
        header_layout.addWidget(summary, 1)
        toggle = QToolButton(header_widget)
        toggle.setAutoRaise(True)
        toggle.setText("收起 ▴" if self._task_expanded else "展开 ▾")
        toggle.setToolTip(
            "收起任务步骤" if self._task_expanded else "展开任务步骤"
        )
        toggle.setCursor(Qt.PointingHandCursor)
        toggle.setStyleSheet(
            "QToolButton{border:none;background:transparent;"
            "color:#64748b;font-size:11px;padding:1px 3px;}"
            "QToolButton:hover{color:#2563eb;}"
        )
        toggle.clicked.connect(self._toggle_chain)
        header_layout.addWidget(toggle)
        self.chain_layout.addWidget(header_widget)

        # 进度行
        if total == 0:
            progress_text = "准备中"
        elif terminal:
            if self._task_status == "success":
                progress_text = f"{completed}/{total} 已完成"
            elif failed_count:
                progress_text = (
                    f"{completed}/{total} 已完成 · "
                    f"{failed_count} 步未完成"
                )
            elif self._task_status == "cancelled":
                progress_text = f"{completed}/{total} 已完成 · 已取消"
            elif self._task_status == "partial":
                progress_text = f"{completed}/{total} 已完成 · 部分完成"
            else:
                progress_text = f"{completed}/{total} 已完成"
        elif waiting:
            progress_text = f"等待确认 · {completed}/{total} 已完成"
        elif any(node.get("status") == "running" for node in steps):
            progress_text = f"进行中 · {completed}/{total} 已完成"
        else:
            progress_text = f"{completed}/{total} 已完成"
        progress = QLabel(progress_text, self.chain_widget)
        progress.setContentsMargins(22, 0, 0, 0)
        if header_status == "success":
            progress_color = "#16a34a"
        elif header_status in {"failed", "waiting_confirmation"}:
            progress_color = (
                "#dc2626" if header_status == "failed" else "#d97706"
            )
        elif header_status == "partial":
            progress_color = "#b45309"
        else:
            progress_color = "#64748b"
        progress.setStyleSheet(
            f"font-size:11px;color:{progress_color};"
            "background:transparent;"
        )
        self.chain_layout.addWidget(progress)

        # 步骤行
        visible_steps = steps
        hidden_count = 0
        if self._task_expanded and len(steps) > 12:
            visible_steps = steps[-12:]
            hidden_count = len(steps) - len(visible_steps)
        if self._task_expanded:
            if hidden_count:
                hidden = QLabel(
                    f"前 {hidden_count} 步已完成",
                    self.chain_widget,
                )
                hidden.setContentsMargins(22, 0, 0, 0)
                hidden.setStyleSheet(
                    "font-size:11px;color:#94a3b8;"
                    "background:transparent;"
                )
                self.chain_layout.addWidget(hidden)
            for node in visible_steps:
                status = str(node.get("status") or "none")
                row = QWidget(self.chain_widget)
                row.setStyleSheet("background:transparent;")
                row_layout = QHBoxLayout(row)
                row_layout.setContentsMargins(22, 0, 0, 0)
                row_layout.setSpacing(6)
                step_icon = QLabel(self._chain_symbol(status), row)
                step_icon.setFixedWidth(14)
                step_icon.setAlignment(Qt.AlignCenter)
                step_icon.setStyleSheet(
                    "font-size:12px;font-weight:700;"
                    f"color:{self._chain_color(status)};"
                    "background:transparent;"
                )
                if status == "running":
                    self._chain_spinner_labels.append(step_icon)
                row_layout.addWidget(step_icon)
                kind = str(node.get("kind") or "")
                label_text = str(node.get("name") or "步骤")
                detail = _short_text(node.get("detail"), 26)
                if kind == "confirm" and detail:
                    label_text = f"{label_text}：{detail}"
                elif detail and status == "failed":
                    label_text = f"{label_text}（{detail}）"
                step_label = QLabel(label_text, row)
                step_label.setToolTip(
                    str(node.get("detail") or label_text)
                )
                if status == "running":
                    step_color = "#1d4ed8"
                elif status == "failed":
                    step_color = "#dc2626"
                elif status == "waiting_confirmation":
                    step_color = "#b45309"
                elif status in {"success", "skipped", "cancelled"}:
                    step_color = "#475569"
                else:
                    step_color = "#334155"
                step_label.setStyleSheet(
                    f"font-size:12px;color:{step_color};"
                    "background:transparent;"
                )
                row_layout.addWidget(step_label, 1)
                self.chain_layout.addWidget(row)
            expanded_rows = len(visible_steps) + (1 if hidden_count else 0)
            height = min(240, 66 + expanded_rows * 23 + 4)
        else:
            height = 62
        self.chain_scroll.setFixedHeight(max(48, height))
        if self._chain_spinner_labels:
            self._chain_spinner_timer.start()
        else:
            self._chain_spinner_timer.stop()

    def _read_stderr(self):
        if self.process is None:
            return
        self.process.readAllStandardError()

    def _read_output(self):
        if self.process is None:
            return
        data = bytes(self.process.readAllStandardOutput()).decode(
            "utf-8",
            errors="replace",
        )
        if not data:
            return
        self._stdout_buffer += data
        while "\n" in self._stdout_buffer:
            line, self._stdout_buffer = self._stdout_buffer.split(
                "\n",
                1,
            )
            if not line.startswith(EVENT_PREFIX):
                continue
            try:
                event = json.loads(line[len(EVENT_PREFIX):])
            except json.JSONDecodeError:
                continue
            self._handle_event(event)

    def _handle_event(self, event: dict):
        event_type = event.get("event")
        status = str(event.get("status") or "none")
        name = str(event.get("name") or "")
        message = str(event.get("message") or "")
        data = event.get("data") if isinstance(event.get("data"), dict) else {}
        arguments = (
            data.get("arguments")
            if isinstance(data.get("arguments"), dict)
            else {}
        )
        label = _step_label(name, arguments)

        if event_type == "session_start":
            if status == "failed":
                self._task_status = "failed"
                self._task_expanded = False
                for node in self._chain_nodes:
                    if node.get("kind") == "session":
                        node["status"] = "failed"
                if not any(
                    node.get("kind") == "result"
                    and node.get("status") == "failed"
                    for node in self._chain_nodes
                ):
                    self._append_chain_node(
                        "result",
                        "启动失败",
                        "failed",
                    )
                self._render_chain()
                self.input_ready = False
                self.status_label.setText("● 启动失败")
                self.status_label.setStyleSheet(
                    "color:#dc2626;font-size:14px;font-weight:400;"
                )
                self.status_detail.setText(message or "QGIS MCP 启动失败")
                return
            self._task_status = "success"
            self._task_expanded = False
            for node in self._chain_nodes:
                if node.get("kind") == "session":
                    node["status"] = "success"
            self._render_chain()
            self.input_ready = True
            self.status_label.setText("● 已连接")
            self.status_label.setStyleSheet(
                "color:#16a34a;font-size:14px;font-weight:400;"
            )
            self.status_detail.setText(message or "智能体已连接")
        elif event_type == "request":
            self._current_request = message
            self._current_task_id = event.get("task_id")
            self._current_task_started_at = event.get("ts")
            self._current_task_started_monotonic = time.monotonic()
            self._task_terminal_seen = False
            self._task_map_touched = False
            self._task_summary = _task_summary_from_request(message)
            self._task_status = "running"
            self._task_expanded = True
            self._chain_nodes = [
                {
                    "kind": "phase",
                    "name": "理解任务",
                    "status": "running",
                }
            ]
            self._render_chain()
            self.status_detail.setText("正在理解任务")
        elif event_type == "plan":
            if not self._update_chain_node(
                "phase",
                "理解任务",
                "success",
            ):
                self._append_chain_node(
                    "phase",
                    "理解任务",
                    "success",
                )
            self.status_detail.setText(message or "已制定执行计划")
        elif event_type == "confirm_required":
            self.input_ready = True
            self._task_expanded = True
            self._append_chain_node(
                "confirm",
                "等待确认",
                "waiting_confirmation",
                detail=label,
            )
            self.status_label.setText("● 等待确认")
            self.status_label.setStyleSheet(
                "color:#d97706;font-size:14px;font-weight:400;"
            )
            self.status_detail.setText(
                f"{message}。确认后执行，其他输入作为补充意见。"
            )
        elif event_type == "confirm_result":
            self.input_ready = False
            updated = False
            for node in reversed(self._chain_nodes):
                if (
                    node.get("kind") == "confirm"
                    and node.get("status") == "waiting_confirmation"
                ):
                    if status == "success":
                        node["status"] = "success"
                        node["name"] = "已确认执行"
                    else:
                        node["status"] = status
                        node["name"] = (
                            "已跳过" if status == "skipped" else "未确认"
                        )
                    updated = True
                    break
            if updated:
                self._render_chain()
            self.status_detail.setText(
                "已确认，准备执行" if status == "success" else "未获批准"
            )
        elif event_type == "tool_start":
            self.input_ready = False
            self.status_label.setText("● 执行中")
            self.status_label.setStyleSheet(
                "color:#2563eb;font-size:14px;font-weight:400;"
            )
            self._append_chain_node(
                "tool",
                label,
                "running",
            )
            self.status_detail.setText(f"正在执行：{label}")
        elif event_type == "tool_end":
            detail = message if status == "failed" else ""
            if status == "success" and name in MAP_SWITCH_TOOLS:
                self._task_map_touched = True
            if not self._update_chain_node(
                "tool",
                label,
                status,
                detail=detail,
            ):
                self._append_chain_node(
                    "tool",
                    label,
                    status,
                    detail=detail,
                )
            if status == "success" and name in {
                "run_preprocessing_workflow",
                "run_susceptibility_workflow",
                "generate_risk_brief",
            }:
                raw_output = (event.get("data") or {}).get(
                    "raw_output"
                )
                try:
                    result = json.loads(raw_output)
                except (TypeError, json.JSONDecodeError):
                    result = {}
                if not isinstance(result, dict):
                    result = {}
                project_root, _ = self._backend_paths()
                if name == "run_preprocessing_workflow":
                    outputs = result.get("outputs")
                    data_dir = (
                        outputs.get("data_dir")
                        if isinstance(outputs, dict)
                        else None
                    )
                    if data_dir:
                        if project_root is not None:
                            register_research_area(
                                project_root,
                                data_dir,
                                river_path=self._pending_river_path,
                                admin_boundary_path=(
                                    self._pending_admin_boundary_path
                                ),
                                make_current=True,
                            )
                        self._pending_river_path = None
                        self._pending_admin_boundary_path = None
                        self._area_refresh_pending = True
                elif (
                    name == "run_susceptibility_workflow"
                    and project_root is not None
                ):
                    output_root = result.get("output_root")
                    if output_root:
                        register_workflow_output(
                            project_root,
                            output_root,
                            make_current=True,
                        )
                        self._area_refresh_pending = True
                elif name == "generate_risk_brief":
                    self._area_refresh_pending = True
                self._refresh_current_area_label()
            elif (
                name == "run_preprocessing_workflow"
                and status != "success"
            ):
                self._pending_river_path = None
                self._pending_admin_boundary_path = None
            self.status_detail.setText(message or label)
        elif event_type == "exception":
            self.status_detail.setText(message or "执行出现异常")
        elif event_type == "task_end":
            self._task_terminal_seen = True
            self._task_status = status
            for node in self._chain_nodes:
                if node.get("status") != "running":
                    continue
                if status == "success":
                    node["status"] = "success"
                elif status == "partial":
                    node["status"] = "partial"
                elif status == "cancelled":
                    node["status"] = "cancelled"
                elif status == "failed":
                    node["status"] = "failed"
                else:
                    node["status"] = "skipped"
            has_tool_execution = any(
                node["kind"] == "tool"
                for node in self._chain_nodes
            )
            self._render_result(event)
            if not any(
                node["kind"] == "result"
                for node in self._chain_nodes
            ):
                if status == "success" and not has_tool_execution:
                    terminal_name = "已回复"
                else:
                    terminal_name = {
                        "success": "成功",
                        "partial": "部分成功",
                        "failed": "失败",
                        "cancelled": "取消",
                        "none": "未执行",
                    }.get(status, "未执行")
                self._chain_nodes.append({
                    "kind": "result",
                    "name": terminal_name,
                    "status": status,
                })
            self._task_expanded = False
            self._render_chain()
            self.input_ready = True
            self._pending_river_path = None
            self._pending_admin_boundary_path = None
            self.status_label.setText("● 已连接")
            self.status_label.setStyleSheet(
                "color:#16a34a;font-size:14px;font-weight:400;"
            )
            self._record_history(event)
            if self.pending_lines:
                self._write_line(self.pending_lines.pop(0))
            self._refresh_current_area_label()
            has_artifacts = any(
                isinstance(item, dict)
                and item.get("exists")
                and item.get("path")
                for item in (event.get("artifacts") or [])
            )
            if (
                self._area_refresh_pending
                or self._task_map_touched
                or has_artifacts
            ):
                switch_to_map = (
                    self._task_map_touched
                    and status in {"success", "partial"}
                )
                self._area_refresh_pending = False
                self.map_refresh_requested.emit(switch_to_map)
            self._task_map_touched = False
            QTimer.singleShot(100, self._refresh_recommendations)
        if self.input_ready and event_type == "session_start" and self.pending_lines:
            self._write_line(self.pending_lines.pop(0))

    @staticmethod
    def _artifact_kind_for_path(path: Path, current: str = "") -> str:
        kind = str(current or "").strip().casefold()
        if kind:
            return kind
        suffix = path.suffix.casefold()
        if suffix in {".tif", ".tiff", ".img", ".vrt", ".jp2"}:
            return "raster"
        if suffix in {
            ".shp",
            ".gpkg",
            ".geojson",
            ".kml",
            ".gml",
            ".tab",
        }:
            return "vector"
        if suffix in {".joblib", ".pkl", ".pickle", ".pt", ".pth", ".onnx"}:
            return "model"
        if suffix in INLINE_IMAGE_SUFFIXES or suffix in {
            ".bmp",
            ".webp",
        }:
            return "chart"
        if suffix in {
            ".csv",
            ".docx",
            ".html",
            ".htm",
            ".json",
            ".md",
            ".pdf",
            ".txt",
            ".xlsx",
            ".xls",
        }:
            return "report"
        return "file"

    def _normalized_result_artifacts(
        self,
        artifacts: list[dict],
    ) -> list[dict]:
        normalized: list[dict] = []
        seen: set[str] = set()
        for item in artifacts or []:
            if not isinstance(item, dict):
                continue
            raw_path = item.get("path")
            if not raw_path:
                continue
            path = Path(str(raw_path)).expanduser()
            try:
                path = path.resolve()
            except OSError:
                pass
            if not path.is_file():
                continue
            dedupe_key = str(path).casefold()
            if dedupe_key in seen:
                continue
            seen.add(dedupe_key)
            label = str(item.get("label") or "").strip()
            normalized.append(
                {
                    "path": path,
                    "kind": self._artifact_kind_for_path(
                        path,
                        str(item.get("kind") or ""),
                    ),
                    "label": label or path.name,
                }
            )
        return normalized

    @staticmethod
    def _result_overview_directory(artifacts: list[dict]) -> Path:
        parents = sorted({str(item["path"].parent) for item in artifacts})
        try:
            overview = Path(os.path.commonpath(parents))
        except ValueError:
            overview = Path(artifacts[0]["path"]).parent
        grouped_dirs = {
            "figures",
            "model",
            "models",
            "outputs",
            "prediction",
            "qgis_maps",
            "reports",
        }
        while (
            overview.name.casefold() in grouped_dirs
            and overview.parent != overview
        ):
            overview = overview.parent
        return overview

    def _render_result(self, event: dict):
        data = event.get("data")
        if isinstance(data, dict) and data.get("mode") == "knowledge":
            self._render_knowledge_result(event)
            return
        self._last_knowledge_event = None
        self._knowledge_citations_expanded = False
        self._knowledge_citation_links = {}
        self._knowledge_citation_apis = {}
        self._knowledge_table_meta = {}
        self._knowledge_table_cache = {}
        self._knowledge_table_errors = {}
        self._knowledge_tables_expanded.clear()
        status = str(event.get("status") or "none")
        headline = str(event.get("message") or "")
        has_tool_execution = any(
            node["kind"] in {"tool", "report"}
            for node in self._chain_nodes
        )
        if status in {"failed", "cancelled", "none"} and any(
            word in headline
            for word in ("成功", "已完成", "已生成", "任务完成")
        ):
            headline = {
                "failed": "任务未完成",
                "cancelled": "任务已取消",
                "none": "未执行任何操作",
            }[status]
        status_text = {
            "success": "✓ 成功",
            "partial": "◐ 部分成功",
            "failed": "× 失败",
            "cancelled": "– 取消",
            "none": "· 未执行",
        }.get(status, "· 未执行")
        if status == "success" and not has_tool_execution:
            status_text = "✓ 已回复"
        elapsed = ""
        duration_ms = event.get("duration_ms")
        if isinstance(duration_ms, (int, float)):
            elapsed = f" · {max(0, round(duration_ms / 1000))} 秒"
        elif self._current_task_started_monotonic is not None:
            elapsed = (
                f" · {max(0, round(time.monotonic() - self._current_task_started_monotonic))} 秒"
            )
        status_color = {
            "success": "#15803d",
            "partial": "#b45309",
            "failed": "#dc2626",
            "cancelled": "#64748b",
            "none": "#64748b",
        }.get(status, "#64748b")
        parts = [
            '<div style="margin: 2px 0 8px 0;">'
            f'<span style="color:{status_color}; font-weight:600;">'
            f"{html.escape(status_text)}</span>"
            f" · {html.escape(headline[:60])}"
            f"{html.escape(elapsed)}</div>"
        ]
        notes = (event.get("data") or {}).get("notes") or []
        for note in notes[:2]:
            text = " ".join(str(note).splitlines()).strip()
            if text:
                parts.append(
                    '<div style="color:#92400e; margin:3px 0;">'
                    f"注意：{html.escape(text)}</div>"
                )

        artifacts = self._normalized_result_artifacts(
            event.get("artifacts") or []
        )
        self._result_render_generation += 1
        self._result_links = {}
        self._result_document.clear_images()
        self._result_overview_dir = None
        if artifacts:
            self._result_overview_dir = self._result_overview_directory(
                artifacts
            )
            parts.append(
                '<div style="color:#64748b; margin:10px 0 4px 0;">'
                "成果文件（点击链接可在文件夹中定位）</div>"
            )
            image_candidates = sum(
                1
                for item in artifacts
                if item["path"].suffix.casefold()
                in INLINE_IMAGE_SUFFIXES
            )
            shown_images = 0
            ordered_kinds = [
                *RESULT_KIND_ORDER,
                *sorted(
                    {
                        item["kind"]
                        for item in artifacts
                        if item["kind"] not in RESULT_KIND_ORDER
                    }
                ),
            ]
            for kind in ordered_kinds:
                group = [
                    item for item in artifacts if item["kind"] == kind
                ]
                if not group:
                    continue
                parts.append(
                    '<div style="color:#475569; font-weight:600; '
                    f'margin:8px 0 3px 0;">'
                    f"{html.escape(RESULT_KIND_LABELS.get(kind, kind))}"
                    "</div>"
                )
                for item in group:
                    path = item["path"]
                    link_id = str(len(self._result_links))
                    self._result_links[link_id] = path
                    href = (
                        f"{RESULT_LINK_SCHEME}://artifact/{link_id}"
                    )
                    label = item["label"]
                    display = (
                        label
                        if label == path.name
                        else f"{label}（{path.name}）"
                    )
                    parts.append(
                        '<div style="margin:3px 0;">'
                        f'<a href="{href}" '
                        'style="color:#2563eb; text-decoration:underline;" '
                        f'title="{html.escape(str(path), quote=True)}">'
                        f"{html.escape(display)}</a></div>"
                    )
                    suffix = path.suffix.casefold()
                    if (
                        suffix not in INLINE_IMAGE_SUFFIXES
                        or shown_images >= MAX_INLINE_RESULT_IMAGES
                    ):
                        continue
                    pixmap = QPixmap(str(path))
                    if pixmap.isNull():
                        continue
                    scaled = pixmap.scaled(
                        QSize(300, 210),
                        Qt.KeepAspectRatio,
                        Qt.SmoothTransformation,
                    )
                    if scaled.isNull() or scaled.width() <= 0 or scaled.height() <= 0:
                        continue
                    resource_url = (
                        f"{RESULT_IMAGE_SCHEME}/"
                        f"{self._result_render_generation}/{link_id}"
                    )
                    self._result_document.register_image(
                        resource_url,
                        scaled.toImage(),
                    )
                    parts.append(
                        '<div style="margin:6px 0 10px 0;">'
                        f'<a href="{href}">'
                        f'<img src="{resource_url}" '
                        f'width="{scaled.width()}" '
                        f'height="{scaled.height()}" /></a></div>'
                    )
                    shown_images += 1
            if image_candidates > shown_images:
                remaining = image_candidates - shown_images
                parts.append(
                    '<div style="color:#64748b; margin:6px 0;">'
                    f"还有 {remaining} 张图片未在当前回复中展开，请"
                    f'<a href="{RESULT_LINK_SCHEME}://all" '
                    'style="color:#2563eb; text-decoration:underline;">'
                    "查看全部成果</a>。</div>"
                )
            parts.append(
                '<div style="margin:10px 0 4px 0;">'
                f'<a href="{RESULT_LINK_SCHEME}://all" '
                'style="color:#2563eb; text-decoration:underline;">'
                "查看全部成果</a></div>"
            )
        self._result_document.setHtml("".join(parts))
        self.log.verticalScrollBar().setValue(0)
        self.log_stack.setCurrentWidget(self.log)
        self.status_detail.setText(
            "结果已生成"
            if status in {"success", "partial"} and has_tool_execution
            else headline
        )

    def _render_knowledge_result(
        self,
        event: dict,
        *,
        expanded: bool = False,
    ):
        """渲染只包含正文、留白和可展开依据的知识回答卡片。"""

        same_event = event is self._last_knowledge_event
        if not same_event:
            self._knowledge_table_cache.clear()
            self._knowledge_table_errors.clear()
            self._knowledge_tables_expanded.clear()
        self._last_knowledge_event = event
        self._knowledge_citations_expanded = bool(expanded)
        data = (
            event.get("data")
            if isinstance(event.get("data"), dict)
            else {}
        )
        raw_body = data.get("body")
        if not isinstance(raw_body, (list, tuple)):
            raw_body = [raw_body] if raw_body else []
        body: list[str] = []
        for item in raw_body:
            if not isinstance(item, (str, int, float)):
                continue
            text = " ".join(str(item).split()).strip()
            if text:
                body.append(text)
            if len(body) >= 3:
                break
        if not body:
            fallback = " ".join(
                str(event.get("message") or "").split()
            ).strip()
            body = [fallback or "当前知识库中没有相关内容。"]

        raw_citations = data.get("citations")
        citations = (
            [
                item
                for item in raw_citations
                if isinstance(item, dict)
            ]
            if isinstance(raw_citations, list)
            else []
        )

        self._result_render_generation += 1
        self._result_links = {}
        self._result_overview_dir = None
        self._result_document.clear_images()
        self._knowledge_citation_links = {}
        self._knowledge_citation_apis = {}
        self._knowledge_table_meta = {}

        parts: list[str] = []
        body_color = KNOWLEDGE_BODY_COLOR if citations else "#2f3b33"
        for paragraph in body:
            parts.append(
                f'<div style="color:{body_color}; '
                "font-size:15px; line-height:1.7; "
                'margin:0 0 9px 0;">'
                f"{html.escape(paragraph)}</div>"
            )

        if citations:
            toggle_text = (
                "收起依据 ⌃"
                if expanded
                else f"依据 {len(citations)} 条 ⌄"
            )
            parts.append(
                '<div style="margin:9px 0 0 0;">'
                f'<a href="{KNOWLEDGE_LINK_SCHEME}://toggle" '
                f'style="color:{KNOWLEDGE_LINK_COLOR}; '
                'text-decoration:none;">'
                f"{html.escape(toggle_text)}</a></div>"
            )

        if expanded and citations:
            parts.append('<div style="margin:8px 0 0 0;">')
            for index, citation in enumerate(citations):
                page_title = " ".join(
                    str(
                        citation.get("page_title")
                        or citation.get("page_id")
                        or "已发布知识页"
                    ).split()
                )
                try:
                    version = max(
                        1,
                        int(
                            citation.get("page_version")
                            or citation.get("version")
                            or 1
                        ),
                    )
                except (TypeError, ValueError):
                    version = 1
                snippet = " ".join(
                    str(citation.get("snippet") or "").split()
                ).strip()
                doc_title = " ".join(
                    str(citation.get("doc_title") or "").split()
                )
                section = " ".join(
                    str(citation.get("section") or "").split()
                )
                doc_id = str(citation.get("doc_id") or "").strip()
                chunk_ref = str(
                    citation.get("chunk_ref") or ""
                ).strip()
                location = (
                    f"{doc_id}#{chunk_ref}"
                    if doc_id and chunk_ref
                    else (chunk_ref or doc_id)
                )
                meta_text = " · ".join(
                    item for item in (doc_title, section, location) if item
                )
                evidence_url = str(
                    citation.get("evidence_url") or ""
                ).strip()
                evidence_qurl = QUrl(evidence_url)
                has_evidence_link = (
                    bool(evidence_url)
                    and evidence_qurl.scheme() in {"http", "https"}
                )
                link_id = str(index)
                if has_evidence_link:
                    self._knowledge_citation_links[
                        link_id
                    ] = evidence_url
                table_info = (
                    citation.get("table")
                    if isinstance(citation.get("table"), dict)
                    else {}
                )
                node_type = str(
                    citation.get("node_type") or ""
                ).strip()
                has_table_preview = (
                    node_type.casefold() == "table"
                    or bool(table_info)
                )
                if has_table_preview:
                    self._knowledge_table_meta[link_id] = {
                        key: value
                        for key, value in table_info.items()
                        if key
                        in {
                            "caption",
                            "headers",
                            "row_count",
                            "column_count",
                            "rows",
                            "text",
                        }
                    }
                    if isinstance(table_info.get("rows"), list):
                        self._knowledge_table_cache.setdefault(
                            link_id,
                            table_info,
                        )
                    else:
                        api_url = str(
                            citation.get("evidence_api_url") or ""
                        ).strip()
                        if not api_url and evidence_url:
                            api_url = self._evidence_api_from_page_url(
                                evidence_url
                            )
                        if self._is_loopback_url(api_url):
                            self._knowledge_citation_apis[
                                link_id
                            ] = api_url

                parts.append('<div style="margin:0 0 11px 0;">')
                parts.append(
                    '<div style="color:#334155; font-size:13px; '
                    'font-weight:600; margin:0 0 3px 0;">'
                    f"{html.escape(page_title)}"
                    '<span style="color:#64748b; font-weight:400;">'
                    f" · v{version}</span></div>"
                )
                if snippet:
                    parts.append(
                        '<div style="color:#475569; font-size:12px; '
                        'line-height:1.55; margin:0 0 3px 0;">'
                        f"{html.escape(snippet)}</div>"
                    )
                if meta_text:
                    parts.append(
                        '<div style="color:#64748b; font-size:11px; '
                        'line-height:1.45; margin:0 0 3px 0;">'
                        f"{html.escape(meta_text)}</div>"
                    )
                actions: list[str] = []
                if has_evidence_link:
                    actions.append(
                        f'<a href="{KNOWLEDGE_LINK_SCHEME}://evidence/'
                        f'{index}" style="color:{KNOWLEDGE_LINK_COLOR}; '
                        'text-decoration:none;">查看原文 ↗</a>'
                    )
                if has_table_preview:
                    table_expanded = (
                        link_id in self._knowledge_tables_expanded
                    )
                    action_text = (
                        "收起表格 ⌃"
                        if table_expanded
                        else "预览表格 ⌄"
                    )
                    actions.append(
                        f'<a href="{KNOWLEDGE_LINK_SCHEME}://table/'
                        f'{index}" style="color:{KNOWLEDGE_LINK_COLOR}; '
                        f'text-decoration:none;">{action_text}</a>'
                    )
                if actions:
                    parts.append(
                        '<div style="margin:0;">'
                        '<span style="color:#cbd5e1;">　</span>'.join(
                            actions
                        )
                        + "</div>"
                    )
                if (
                    has_table_preview
                    and link_id in self._knowledge_tables_expanded
                ):
                    parts.append(
                        self._knowledge_table_preview_html(link_id)
                    )
                parts.append("</div>")
            parts.append("</div>")

        self._result_document.setHtml("".join(parts))
        remaining_body = list(body)
        block = self.log.document().findBlockByNumber(0)
        while block.isValid() and remaining_body:
            if block.text().strip() == remaining_body[0].strip():
                cursor = QTextCursor(block)
                block_format = block.blockFormat()
                block_format.setTextIndent(30.0)
                cursor.setBlockFormat(block_format)
                remaining_body.pop(0)
            block = block.next()
        self.log.verticalScrollBar().setValue(0)
        self.log_stack.setCurrentWidget(self.log)
        self.status_detail.setText("")

    @staticmethod
    def _is_loopback_url(value: str) -> bool:
        parsed = urlparse(str(value or "").strip())
        return (
            parsed.scheme in {"http", "https"}
            and bool(parsed.hostname)
            and parsed.hostname.casefold() in LOOPBACK_HOSTS
        )

    @classmethod
    def _evidence_api_from_page_url(cls, value: str) -> str:
        text = str(value or "").strip()
        if not cls._is_loopback_url(text):
            return ""
        parsed = urlparse(text)
        marker = "/knowledge/evidence/"
        if marker not in parsed.path:
            return ""
        return parsed._replace(
            path=parsed.path.replace(
                marker,
                "/api/knowledge/evidence/",
                1,
            )
        ).geturl()

    @staticmethod
    def _fetch_evidence_table(api_url: str) -> dict:
        parsed = urlparse(str(api_url or "").strip())
        if (
            parsed.scheme not in {"http", "https"}
            or not parsed.hostname
            or parsed.hostname.casefold() not in LOOPBACK_HOSTS
        ):
            return {}
        request = Request(
            str(api_url),
            headers={"Accept": "application/json"},
        )
        with urlopen(request, timeout=5) as response:
            payload = json.loads(
                response.read().decode("utf-8", errors="replace")
            )
        if not isinstance(payload, dict):
            return {}
        evidence = payload.get("evidence")
        if not isinstance(evidence, dict):
            return {}
        table = evidence.get("table")
        return table if isinstance(table, dict) else {}

    def _knowledge_table_preview_html(self, link_id: str) -> str:
        error = self._knowledge_table_errors.get(link_id)
        if error:
            return (
                '<div style="color:#b45309; font-size:12px; '
                'line-height:1.5; margin:7px 0 3px 0;">'
                f"{html.escape(error)}</div>"
            )
        table = self._knowledge_table_cache.get(link_id) or {}
        meta = self._knowledge_table_meta.get(link_id) or {}
        raw_rows = table.get("rows")
        rows = raw_rows if isinstance(raw_rows, list) else []
        caption = " ".join(
            str(
                table.get("caption")
                or meta.get("caption")
                or ""
            ).split()
        ).strip()
        parts = ['<div style="margin:9px 0 2px 0;">']
        if caption:
            parts.append(
                '<div style="color:#1f2937; font-size:12px; '
                'font-weight:600; margin:0 0 5px 0;">'
                f"{html.escape(caption)}</div>"
            )
        if rows:
            display_rows = rows[:MAX_KNOWLEDGE_TABLE_ROWS]
            parts.append(
                '<table width="100%" cellspacing="0" cellpadding="5" '
                'border="1" style="border-color:#cbd5e1;">'
                "<tbody>"
            )
            for row_index, row in enumerate(display_rows):
                cells = (
                    row
                    if isinstance(row, (list, tuple))
                    else [row]
                )
                parts.append("<tr>")
                for cell in cells:
                    if isinstance(cell, dict):
                        text = str(cell.get("text") or "")
                        header = bool(cell.get("header"))
                        rowspan = self._safe_table_span(
                            cell.get("rowspan")
                        )
                        colspan = self._safe_table_span(
                            cell.get("colspan")
                        )
                    else:
                        text = str(cell or "")
                        header = False
                        rowspan = 1
                        colspan = 1
                    if row_index == 0:
                        header = True
                    tag = "th" if header else "td"
                    attrs = []
                    if rowspan > 1:
                        attrs.append(f' rowspan="{rowspan}"')
                    if colspan > 1:
                        attrs.append(f' colspan="{colspan}"')
                    if header:
                        attrs.append(' bgcolor="#edf5ef"')
                    style = (
                        f"font-size:12px; color:"
                        f"{'#1f2937' if header else '#334155'};"
                        f"{' font-weight:600;' if header else ''}"
                    )
                    attrs.append(f' style="{style}"')
                    parts.append(
                        f"<{tag}{''.join(attrs)}>"
                        f"{html.escape(text)}</{tag}>"
                    )
                parts.append("</tr>")
            parts.append("</tbody></table>")
            row_count = self._positive_int(
                table.get("row_count")
                or meta.get("row_count")
                or len(rows)
            )
            column_count = self._positive_int(
                table.get("column_count")
                or meta.get("column_count")
                or len(table.get("headers") or [])
            )
            info = []
            if row_count:
                info.append(f"{row_count} 行")
            if column_count:
                info.append(f"{column_count} 列")
            if len(rows) > len(display_rows):
                info.append(
                    f"仅展示前 {len(display_rows)} 行，"
                    "完整内容请查看原文"
                )
            if info:
                parts.append(
                    '<div style="color:#64748b; font-size:11px; '
                    'line-height:1.45; margin:5px 0 0 0;">'
                    f"{html.escape(' · '.join(info))}</div>"
                )
        elif table.get("text") or meta.get("text"):
            fallback = str(
                table.get("text") or meta.get("text") or ""
            ).strip()
            parts.append(
                '<div style="color:#334155; font-size:12px; '
                'line-height:1.55; margin:0;">'
                f"{html.escape(fallback).replace(chr(10), '<br>')}</div>"
            )
        else:
            parts.append(
                '<div style="color:#64748b; font-size:12px; '
                'line-height:1.5; margin:0;">'
                "暂无可预览的表格内容，请点击“查看原文”。</div>"
            )
        parts.append("</div>")
        return "".join(parts)

    @staticmethod
    def _safe_table_span(value) -> int:
        try:
            number = int(value or 1)
        except (TypeError, ValueError):
            return 1
        return max(1, min(50, number))

    @staticmethod
    def _positive_int(value) -> int:
        try:
            number = int(value or 0)
        except (TypeError, ValueError):
            return 0
        return max(0, number)

    def _toggle_knowledge_table(self, link_id: str):
        if link_id in self._knowledge_tables_expanded:
            self._knowledge_tables_expanded.discard(link_id)
        else:
            if link_id not in self._knowledge_table_cache:
                api_url = self._knowledge_citation_apis.get(link_id, "")
                table: dict = {}
                error = ""
                if not api_url:
                    error = (
                        "当前依据没有可用的表格数据，请点击“查看原文”。"
                    )
                else:
                    try:
                        table = self._fetch_evidence_table(api_url)
                    except Exception:
                        error = (
                            "表格预览加载失败，请点击“查看原文”。"
                        )
                if isinstance(table, dict) and (
                    table.get("rows") or table.get("text")
                ):
                    self._knowledge_table_cache[link_id] = table
                    self._knowledge_table_errors.pop(link_id, None)
                else:
                    self._knowledge_table_errors[link_id] = (
                        error
                        or "这条依据没有可预览的表格内容，"
                        "请点击“查看原文”。"
                    )
            self._knowledge_tables_expanded.add(link_id)
        if self._last_knowledge_event is not None:
            self._render_knowledge_result(
                self._last_knowledge_event,
                expanded=self._knowledge_citations_expanded,
            )

    def _reveal_result_path(self, path: Path):
        path = Path(path)
        if path.is_dir():
            QDesktopServices.openUrl(QUrl.fromLocalFile(str(path)))
            return
        if not path.is_file():
            QMessageBox.information(
                self,
                "文件不存在",
                f"找不到结果文件：\n{path}",
            )
            return
        if os.name == "nt":
            started = QProcess.startDetached(
                "explorer.exe",
                ["/select,", os.path.normpath(str(path))],
            )
            if not started:
                QDesktopServices.openUrl(
                    QUrl.fromLocalFile(str(path.parent))
                )
            return
        QDesktopServices.openUrl(QUrl.fromLocalFile(str(path.parent)))

    def _open_result_overview(self):
        if (
            self._result_overview_dir is not None
            and self._result_overview_dir.is_dir()
        ):
            QDesktopServices.openUrl(
                QUrl.fromLocalFile(str(self._result_overview_dir))
            )
            return
        self.open_output_directory()

    def _handle_result_link(self, url):
        if not isinstance(url, QUrl):
            url = QUrl(str(url))
        if url.scheme() == KNOWLEDGE_LINK_SCHEME:
            if url.host() == "toggle":
                if self._last_knowledge_event is not None:
                    self._render_knowledge_result(
                        self._last_knowledge_event,
                        expanded=not self._knowledge_citations_expanded,
                    )
                return
            if url.host() == "table":
                link_id = url.path().lstrip("/")
                self._toggle_knowledge_table(link_id)
                return
            if url.host() == "evidence":
                link_id = url.path().lstrip("/")
                target = self._knowledge_citation_links.get(link_id)
                if target:
                    target_url = QUrl(target)
                    if target_url.scheme() in {"http", "https"}:
                        QDesktopServices.openUrl(target_url)
                return
            return
        if url.scheme() != RESULT_LINK_SCHEME:
            return
        if url.host() == "all":
            self._open_result_overview()
            return
        if url.host() != "artifact":
            return
        link_id = url.path().lstrip("/")
        path = self._result_links.get(link_id)
        if path is not None:
            self._reveal_result_path(path)

    def _render_local_result(self, label: str, path: Path):
        path = Path(path)
        self._render_result(
            {
                "status": "success",
                "message": f"{label}已生成",
                "duration_ms": 0,
                "data": {"notes": []},
                "artifacts": [
                    {
                        "kind": "report",
                        "path": str(path),
                        "label": label,
                        "exists": path.is_file(),
                    }
                ],
            }
        )

    def _record_history(self, event: dict):
        if not self._current_task_id:
            return
        request = self._current_request
        if "run_preprocessing_workflow" in request:
            title = "准备当前项目数据"
        elif "run_susceptibility_workflow" in request:
            title = "滑坡易发性制图"
        else:
            title = str(event.get("message") or "任务")[:30]
            if str(event.get("status")) in {
                "failed",
                "cancelled",
                "none",
            } and any(
                word in title
                for word in ("成功", "已完成", "已生成", "任务完成")
            ):
                title = "未完成任务"
        record_task(
            self.profile,
            task_id=self._current_task_id,
            title=title,
            request=request,
            status=str(event.get("status") or "none"),
            artifacts=event.get("artifacts") or [],
            started_at=self._current_task_started_at,
        )
        self._save_assistant_profile()

    def open_log_file(self):
        project_root, _ = self._backend_paths()
        if project_root is None:
            QMessageBox.information(
                self,
                "尚未打开研究项目",
                "请先点击“项目”，打开或新建一个研究项目。\n"
                "日志只属于当前研究项目，不会读取程序目录或其他项目。",
            )
            return
        info = project_summary(project_root)
        path = (
            Path(info["logs_dir"]) / "log.txt"
            if info is not None
            else project_root / "logs" / "log.txt"
        )
        if not path.is_file():
            QMessageBox.information(
                self,
                "日志尚未生成",
                f"未找到日志文件：\n{path}",
            )
            return
        QDesktopServices.openUrl(QUrl.fromLocalFile(str(path)))

    def _process_error(self, error):
        self.status_detail.setText(f"后台进程错误：{error}")

    def _process_finished(self, exit_code, exit_status):
        if self._current_task_id and not self._task_terminal_seen:
            terminal = "cancelled" if self._stop_requested else "failed"
            event = {
                "status": terminal,
                "message": "任务已取消" if terminal == "cancelled" else "智能体异常退出",
                "artifacts": [],
                "data": {},
            }
            self._task_status = terminal
            for node in self._chain_nodes:
                if node.get("status") == "running":
                    node["status"] = terminal
            self._render_result(event)
            self._chain_nodes.append({
                "kind": "result",
                "name": "取消" if terminal == "cancelled" else "失败",
                "status": terminal,
            })
            self._task_expanded = False
            self._render_chain()
        self.status_label.setText("● 已退出")
        self.status_label.setStyleSheet(
            "color: #dc2626; font-size: 14px; font-weight: 400;"
        )
        self.start_button.setEnabled(True)
        self.stop_button.setEnabled(False)
        self.process.deleteLater()
        self.process = None
        self.input_ready = False
        self._stop_requested = False
        self.status_detail.setText(
            f"后台智能体已退出（{exit_status}）"
        )

    def _write_line(self, text: str):
        if self.process is None:
            return
        payload = (text.rstrip() + "\n").encode("utf-8")
        self.process.write(payload)
        self.input_ready = False

    def _send_input(self):
        text = self.input_edit.text().strip()
        if not text:
            return
        self.input_edit.clear()
        if text.lower() == PRIVATE_LOG_COMMAND:
            self.open_log_file()
            return
        self.send_prompt(text)

    def send_prompt(self, text: str):
        if self.process is None:
            self.start_agent()
            if self.process is None:
                return
        if self.input_ready:
            self._write_line(text)
        else:
            self.pending_lines.append(text)

    def _append_log(self, text: str):
        if text.strip():
            self.log_stack.setCurrentWidget(self.log)
        escaped = html.escape(text).replace("\n", "<br>")
        self.log.append(
            f'<div style="margin:4px 0; color:#334155;">{escaped}</div>'
        )
        scroll_bar = self.log.verticalScrollBar()
        scroll_bar.setValue(scroll_bar.maximum())

    @staticmethod
    def _is_managed_prediction_layer(layer) -> bool:
        role = str(
            layer.customProperty(PREDICTION_LAYER_ROLE_PROPERTY) or ""
        )
        if role in {"probability", "class"}:
            return True
        source = str(layer.source()).split("|", 1)[0]
        return (
            layer.name() in PREDICTION_LAYER_NAMES
            and Path(source).name in PREDICTION_RASTER_NAMES
        )

    def _load_prediction_result(
        self,
        project_root: Path,
        run: dict,
    ) -> bool:
        output_root = Path(str(run.get("output_root") or ""))
        probability_path = Path(
            str(
                run.get("probability_path")
                or output_root
                / "prediction"
                / "susceptibility_probability.tif"
            )
        )
        class_path = Path(
            str(
                run.get("class_path")
                or output_root
                / "prediction"
                / "susceptibility_class.tif"
            )
        )
        version = output_root.name or "所选成果"
        pending_layers = []
        for role, path, base_name in (
            ("probability", probability_path, "滑坡易发性概率"),
            ("class", class_path, "滑坡易发性五级分类"),
        ):
            if not path.is_file():
                continue
            layer_name = f"{base_name}（{version}）"
            layer = QgsRasterLayer(str(path), layer_name, "gdal")
            if not layer.isValid():
                self._append_log(f"无法读取预测栅格：{path}")
                continue
            layer.setCustomProperty(
                PREDICTION_LAYER_ROLE_PROPERTY,
                role,
            )
            layer.setCustomProperty(
                PREDICTION_LAYER_ROOT_PROPERTY,
                str(output_root),
            )
            pending_layers.append((role, layer))
        if not pending_layers:
            QMessageBox.information(
                self,
                "没有可载入结果",
                f"所选成果中没有可读取的易发性栅格：\n{output_root}",
            )
            return False

        project = QgsProject.instance()
        for layer in list(project.mapLayers().values()):
            if self._is_managed_prediction_layer(layer):
                project.removeMapLayer(layer.id())
        for role, layer in pending_layers:
            added_layer = project.addMapLayer(layer)
            if role == "class":
                try:
                    from .renderer import apply_green_red_renderer

                    apply_green_red_renderer(
                        added_layer or layer,
                        classification="class",
                    )
                except Exception as error:
                    self._append_log(
                        f"五级分类自动渲染失败：{error}"
                    )
        label = str(
            run.get("display_label")
            or output_root.name
            or str(project_root)
        )
        self._append_log(
            f"已将“{label}”的 {len(pending_layers)} 个易发性栅格"
            "载入当前工程；仅切换地图显示，不修改最新成果记录。"
        )
        self.map_refresh_requested.emit(True)
        return True

    def _no_prediction_message(self, project_root: Path) -> str:
        detail = "当前研究区尚未生成预测栅格。请先完成完整分析流程。"
        try:
            area = current_research_area(project_root)
        except Exception:
            area = None
        if area is not None and not area.get("output_root"):
            detail = (
                f"当前研究区“{area.get('name')}”尚未生成预测栅格。"
                "请先完成完整分析流程。"
            )
        return detail

    def load_latest_prediction(self):
        project_root, _ = self._backend_paths()
        if project_root is None:
            QMessageBox.warning(
                self,
                "尚未打开研究项目",
                "请先点击“项目”，打开或新建一个研究项目。",
            )
            return
        runs = list_completed_workflow_runs(project_root)
        if runs:
            self._load_prediction_result(project_root, runs[0])
            return

        # Keep direct loading available for a completed folder that has not
        # yet been indexed by the project state database.
        try:
            probability_path, class_path = output_paths(project_root)
        except Exception:
            probability_path = class_path = None
        if (
            probability_path is not None
            and class_path is not None
            and (probability_path.is_file() or class_path.is_file())
        ):
            if self._load_prediction_result(
                project_root,
                {
                    "output_root": str(probability_path.parent.parent),
                    "probability_path": str(probability_path),
                    "class_path": str(class_path),
                    "display_label": "最新预测",
                },
            ):
                return
        QMessageBox.information(
            self,
            "没有可载入结果",
            self._no_prediction_message(project_root),
        )

    def select_historical_prediction(self):
        project_root, _ = self._backend_paths()
        if project_root is None:
            QMessageBox.warning(
                self,
                "尚未打开研究项目",
                "请先点击“项目”，打开或新建一个研究项目。",
            )
            return
        runs = list_completed_workflow_runs(project_root)
        if not runs:
            QMessageBox.information(
                self,
                "没有历史成果",
                self._no_prediction_message(project_root),
            )
            return
        dialog = PredictionHistoryDialog(runs, self)
        if dialog.exec_() != QDialog.Accepted:
            return
        run = dialog.selected_run()
        if run is not None:
            self._load_prediction_result(project_root, run)

    def render_active_raster(self, classification: str | None = None):
        layer = self.iface.activeLayer()
        try:
            from .renderer import apply_green_red_renderer

            result = apply_green_red_renderer(
                layer,
                classification=classification or "quantile",
                class_count=5,
            )
        except Exception as error:
            QMessageBox.warning(
                self,
                "无法渲染当前图层",
                str(error),
            )
            return
        self.iface.mapCanvas().refresh()
        self._append_log(
            f"已将“{result['layer_name']}”设置为"
            f"绿→红 {result['class_count']} 级离散渲染。"
        )
        self.map_refresh_requested.emit(True)

    def open_layout_designer(self):
        project_root, _ = self._backend_paths()
        if project_root is None:
            QMessageBox.warning(
                self,
                "尚未打开研究项目",
                "请先点击“项目”，打开或新建一个研究项目。",
            )
            return
        from .layout_designer import LayoutDesignerDialog

        dialog = LayoutDesignerDialog(
            self.iface,
            project_root,
            self.plugin_dir,
        )
        dialog.exec_()

    def open_standalone_viewer(self):
        self.viewer_requested.emit()

    def open_layer_manager(self):
        project_root, _ = self._backend_paths()
        start_dir = project_root
        if project_root is not None:
            info = project_summary(project_root)
            data_value = info.get("data_dir") if info else None
            data_dir = Path(data_value) if data_value else None
            if data_dir is not None and data_dir.is_dir():
                start_dir = data_dir
        dialog = LayerManagerDialog(start_dir, self)
        dialog.layers_changed.connect(
            lambda: self._on_layers_managed()
        )
        dialog.exec_()

    def _on_layers_managed(self):
        self.map_refresh_requested.emit(True)

    def open_output_directory(self):
        project_root, _ = self._backend_paths()
        if project_root is None:
            QMessageBox.warning(
                self,
                "尚未打开研究项目",
                "请先点击“项目”，打开或新建一个研究项目。",
            )
            return
        if (
            self._result_overview_dir is not None
            and self._result_overview_dir.is_dir()
        ):
            QDesktopServices.openUrl(
                QUrl.fromLocalFile(str(self._result_overview_dir))
            )
            return
        probability_path, _ = output_paths(project_root)
        path = probability_path.parent.parent
        if not path.is_dir():
            detail = f"尚未生成成果目录：\n{path}"
            try:
                area = current_research_area(project_root)
            except Exception:
                area = None
            if area is not None:
                detail = (
                    f"当前研究区“{area.get('name')}”尚未生成成果目录：\n{path}"
                )
            QMessageBox.information(
                self,
                "目录不存在",
                detail,
            )
            return
        QDesktopServices.openUrl(QUrl.fromLocalFile(str(path)))

    def _report_environment(self, application_root: Path):
        return _qprocess_environment(
            report_process_environment(
                _system_environment_dict(),
                application_root,
            )
        )

    def _start_report_process(
        self,
        *,
        module: str,
        output_root: Path,
        report_path: Path,
        label: str,
        status_text: str,
        busy_text: str,
    ):
        if self.report_process is not None:
            self.status_detail.setText(busy_text)
            return
        project_root, interpreter = self._backend_paths()
        application_root, _ = self._application_paths()
        if (
            project_root is None
            or not application_root.is_dir()
            or not interpreter.is_file()
        ):
            QMessageBox.warning(
                self,
                f"无法生成{label}",
                "请先打开有效研究项目，并在配置中设置程序目录和"
                " Python 解释器。",
            )
            return
        self.report_process = QProcess(self)
        self.report_process.setProgram(str(interpreter))
        self.report_process.setArguments(
            [
                "-m",
                module,
                str(output_root),
            ]
        )
        self.report_process.setWorkingDirectory(str(application_root))
        self.report_process.setProcessChannelMode(QProcess.MergedChannels)
        self.report_process.setProcessEnvironment(
            self._report_environment(application_root)
        )
        self._active_report = {
            "label": label,
            "path": str(report_path),
        }
        self.report_process.finished.connect(
            lambda code, status: self._report_finished(
                report_path,
                code,
                status,
            )
        )
        self.report_process.errorOccurred.connect(
            lambda error: self.status_detail.setText(
                f"{label}生成进程错误：{error}"
            )
        )
        self._task_summary = (
            "生成地质灾害评价报告"
            if label == "评价报告"
            else "生成地质灾害风险简报"
            if label == "风险简报"
            else f"生成{label}"
        )
        self._task_status = "running"
        self._task_expanded = True
        self._chain_nodes = [
            {
                "kind": "report",
                "name": f"生成{label}",
                "status": "running",
            }
        ]
        self._render_chain()
        self.status_detail.setText(status_text)
        self.report_process.start()

    def _report_output_root_or_notify(self, label: str) -> Path | None:
        project_root, _ = self._backend_paths()
        if project_root is None:
            QMessageBox.warning(
                self,
                f"无法生成{label}",
                "请先点击“项目”，打开或新建一个研究项目。",
            )
            return None
        output_root = latest_workflow_root(project_root)
        if output_root is None:
            message = "当前项目尚未找到已完成的评价成果。"
            try:
                area = current_research_area(project_root)
            except Exception:
                area = None
            if area is not None:
                message = (
                    f"当前研究区“{area.get('name')}”尚未找到已完成的"
                    "评价成果。请先完成易发性分析流程。"
                )
            QMessageBox.information(
                self,
                "没有可用成果",
                message,
            )
            return None
        return output_root

    def view_evaluation_report(self):
        output_root = self._report_output_root_or_notify("评价报告")
        if output_root is None:
            return
        report_path = output_root / "reports" / "地质灾害评价报告.docx"
        self._start_report_process(
            module="landslide_ai_agent.report_document",
            output_root=output_root,
            report_path=report_path,
            label="评价报告",
            status_text="正在生成 DOCX 评价报告",
            busy_text="评价报告正在生成",
        )

    def view_risk_brief(self):
        output_root = self._report_output_root_or_notify("风险简报")
        if output_root is None:
            return
        report_path = (
            output_root / "reports" / "地质灾害风险简报.docx"
        )
        self._start_report_process(
            module="landslide_ai_agent.risk_brief",
            output_root=output_root,
            report_path=report_path,
            label="风险简报",
            status_text="正在生成 DOCX 风险简报",
            busy_text="风险简报正在生成",
        )

    def _report_finished(self, report_path: Path, exit_code, exit_status):
        process = self.report_process
        output = ""
        if process is not None:
            output = bytes(process.readAllStandardOutput()).decode(
                "utf-8",
                errors="replace",
            )
            process.deleteLater()
        self.report_process = None
        info = self._active_report or {}
        label = str(info.get("label") or "评价报告")
        if info.get("path"):
            report_path = Path(info["path"])
        self._active_report = None
        if (
            exit_code == 0
            and report_path.is_file()
            and report_path.stat().st_size > 0
        ):
            self._update_chain_node(
                "report",
                f"生成{label}",
                "success",
            )
            self._task_status = "success"
            self._task_expanded = False
            self._render_chain()
            self.status_detail.setText(f"{label}已生成")
            self._render_local_result(label, report_path)
            return
        self._update_chain_node(
            "report",
            f"生成{label}",
            "failed",
        )
        self._task_status = "failed"
        self._task_expanded = False
        self._render_chain()
        detail = " ".join(output.splitlines())[-500:]
        self.status_detail.setText(f"{label}生成失败")
        QMessageBox.warning(
            self,
            f"{label}生成失败",
            detail or f"报告生成进程已退出：{exit_status}",
        )

    def closeEvent(self, event):
        if self.report_process is not None:
            self.report_process.terminate()
            if not self.report_process.waitForFinished(1000):
                self.report_process.kill()
        super().closeEvent(event)

