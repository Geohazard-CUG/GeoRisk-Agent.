from __future__ import annotations

import html
import json
import os
import threading
from pathlib import Path

from qgis.PyQt.QtCore import (
    QObject,
    QRunnable,
    QThreadPool,
    Qt,
    QUrl,
    pyqtSignal,
)
from qgis.PyQt.QtGui import QDesktopServices
from qgis.PyQt.QtWidgets import (
    QComboBox,
    QDialog,
    QDialogButtonBox,
    QFileDialog,
    QFormLayout,
    QFrame,
    QHBoxLayout,
    QLabel,
    QLineEdit,
    QMessageBox,
    QPushButton,
    QVBoxLayout,
    QWidget,
)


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

PROJECT_MAPPING_FILENAME = "因子映射.xlsx"


def _project_mapping_path(project_root: Path) -> Path:
    return (project_root / "input" / PROJECT_MAPPING_FILENAME).resolve()


def _default_prepare_mapping(
    source_dir: str | Path,
    mapping_path: str | Path,
    *,
    overwrite: bool = False,
) -> dict:
    from landslide_ai_agent.preprocessing_catalog import (
        ensure_factor_mapping_workbook,
    )

    return ensure_factor_mapping_workbook(
        source_dir,
        mapping_path,
        overwrite=overwrite,
    )


def _role_label(role: str | None) -> str:
    for candidate, label, _required, _tooltip in PREPROCESSING_ROLE_OPTIONS:
        if candidate == role:
            return label
    return "无可用栅格"


def _path_is_within(path: Path, root: Path) -> bool:
    try:
        return os.path.commonpath(
            [
                os.path.normcase(str(path.resolve())),
                os.path.normcase(str(root.resolve())),
            ]
        ) == os.path.normcase(str(root.resolve()))
    except (OSError, ValueError):
        return False


_MAPPING_PREPARE_LOCKS: dict[str, threading.Lock] = {}
_MAPPING_PREPARE_LOCKS_GUARD = threading.Lock()


def _mapping_prepare_lock(mapping_path: Path) -> threading.Lock:
    key = os.path.normcase(str(mapping_path.expanduser().resolve()))
    with _MAPPING_PREPARE_LOCKS_GUARD:
        return _MAPPING_PREPARE_LOCKS.setdefault(key, threading.Lock())


class _MappingPrepareSignals(QObject):
    finished = pyqtSignal(int, object)
    failed = pyqtSignal(int, str)


class _MappingPrepareRunnable(QRunnable):
    def __init__(
        self,
        request_id: int,
        prepare_function,
        source_dir: Path,
        mapping_path: Path,
        *,
        overwrite: bool,
        signals: _MappingPrepareSignals,
    ):
        super().__init__()
        self._request_id = request_id
        self._prepare_function = prepare_function
        self._source_dir = source_dir
        self._mapping_path = mapping_path
        self._overwrite = overwrite
        self._signals = signals
        self._lock = _mapping_prepare_lock(mapping_path)

    def run(self):
        try:
            with self._lock:
                result = self._prepare_function(
                    self._source_dir,
                    self._mapping_path,
                    overwrite=self._overwrite,
                )
        except Exception as error:
            self._signals.failed.emit(
                self._request_id,
                str(error) or error.__class__.__name__,
            )
        else:
            self._signals.finished.emit(self._request_id, result)


class PreprocessingAdvancedDialog(QDialog):
    """Low-frequency preprocessing options kept out of the compact main UI."""

    def __init__(
        self,
        project_root: Path,
        parent=None,
        *,
        options: dict | None = None,
        scan_result: dict | None = None,
    ):
        super().__init__(parent)
        self.project_root = Path(project_root).expanduser().resolve()
        self.scan_result = scan_result
        self.options = {
            "grid_reference": None,
            "river_path": "",
            "admin_boundary_path": "",
            "landslide_point_path": "",
            **(options or {}),
        }
        self.setWindowTitle("更多选项")
        self.resize(650, 390)

        layout = QVBoxLayout(self)
        intro = QLabel(
            "这些选项均可留空。目标网格选择“自动”时优先采用高程，"
            "其次采用坡度；已有标准化数据不会被覆盖。",
            self,
        )
        intro.setWordWrap(True)
        intro.setStyleSheet("color:#475569;padding:2px 0 6px 0;")
        layout.addWidget(intro)

        form = QFormLayout()
        project_payload = self._read_project_payload()
        self.name_edit = QLineEdit(self)
        self.name_edit.setText(
            str(
                project_payload.get("name")
                or self.project_root.name
            )
        )
        self.name_edit.setReadOnly(True)
        form.addRow("研究区名称", self.name_edit)

        self.grid_reference_combo = QComboBox(self)
        self.grid_reference_combo.addItem(
            "自动（优先高程，其次坡度）",
            None,
        )
        for role, label, _required, tooltip in (
            PREPROCESSING_ROLE_OPTIONS
        ):
            if role == "landslide_label":
                continue
            self.grid_reference_combo.addItem(label, role)
            self.grid_reference_combo.setItemData(
                self.grid_reference_combo.count() - 1,
                tooltip,
                Qt.ToolTipRole,
            )
        selected_grid = self.options.get("grid_reference")
        index = self.grid_reference_combo.findData(selected_grid)
        if index < 0:
            detected = (
                (self.scan_result or {}).get("default_grid_reference")
            )
            index = self.grid_reference_combo.findData(detected)
        self.grid_reference_combo.setCurrentIndex(
            index if index >= 0 else 0
        )
        form.addRow("目标网格参考", self.grid_reference_combo)

        self.output_parent_edit = QLineEdit(self)
        self.output_parent_edit.setText(
            str(self.project_root / "data" / "standard")
        )
        self.output_parent_edit.setReadOnly(True)
        form.addRow("标准化输出位置", self.output_parent_edit)
        layout.addLayout(form)

        optional_group = QFrame(self)
        optional_layout = QFormLayout(optional_group)
        optional_layout.setContentsMargins(0, 6, 0, 0)
        self.river_path_edit, river_row = self._path_row(
            optional_group,
            "可选：水系矢量（.shp/.gpkg/.geojson）",
            "选择水系矢量",
            "矢量数据 (*.shp *.gpkg *.geojson);;所有文件 (*)",
            self.options.get("river_path"),
        )
        optional_layout.addRow("水系矢量", river_row)
        self.admin_boundary_path_edit, admin_row = self._path_row(
            optional_group,
            "可选：乡镇/斜坡单元/行政边界矢量",
            "选择行政边界矢量",
            "矢量数据 (*.shp *.gpkg *.geojson);;所有文件 (*)",
            self.options.get("admin_boundary_path"),
        )
        optional_layout.addRow("行政边界矢量", admin_row)
        self.landslide_point_path_edit, point_row = self._path_row(
            optional_group,
            "可选：滑坡灾害点 Shapefile（landslide_point.shp）",
            "选择滑坡灾害点",
            "Shapefile (*.shp);;所有文件 (*)",
            self.options.get("landslide_point_path"),
        )
        optional_layout.addRow("灾害点数据", point_row)
        layout.addWidget(optional_group)

        note = QLabel(
            "灾害点不是制图的必需输入。完成制图后，只有明确要求“查看"
            "灾害点统计情况”时才会读取项目 input 中的点数据。",
            self,
        )
        note.setWordWrap(True)
        note.setStyleSheet("color:#64748b;font-size:12px;")
        layout.addWidget(note)
        layout.addStretch(1)

        buttons = QDialogButtonBox(self)
        save_button = buttons.addButton(
            "保存选项",
            QDialogButtonBox.AcceptRole,
        )
        cancel_button = buttons.addButton(
            "取消",
            QDialogButtonBox.RejectRole,
        )
        cancel_button.clicked.connect(self.reject)
        save_button.clicked.connect(self._accept_options)
        layout.addWidget(buttons)

    def _read_project_payload(self) -> dict:
        try:
            payload = json.loads(
                (self.project_root / "project.json").read_text(
                    encoding="utf-8"
                )
            )
        except (OSError, json.JSONDecodeError):
            return {}
        return payload if isinstance(payload, dict) else {}

    def _path_row(
        self,
        parent: QWidget,
        placeholder: str,
        caption: str,
        file_filter: str,
        initial: str | None,
    ) -> tuple[QLineEdit, QWidget]:
        row = QWidget(parent)
        row_layout = QHBoxLayout(row)
        row_layout.setContentsMargins(0, 0, 0, 0)
        edit = QLineEdit(row)
        edit.setPlaceholderText(placeholder)
        edit.setText(str(initial or ""))
        row_layout.addWidget(edit, 1)
        browse = QPushButton("选择", row)
        clear = QPushButton("清除", row)
        row_layout.addWidget(browse)
        row_layout.addWidget(clear)

        def choose_file():
            selected, _ = QFileDialog.getOpenFileName(
                self,
                caption,
                edit.text().strip() or str(self.project_root),
                file_filter,
            )
            if selected:
                edit.setText(selected)

        browse.clicked.connect(choose_file)
        clear.clicked.connect(edit.clear)
        return edit, row

    def _accept_options(self):
        river = self.river_path_edit.text().strip()
        admin = self.admin_boundary_path_edit.text().strip()
        points = self.landslide_point_path_edit.text().strip()
        for label, value in (
            ("水系矢量", river),
            ("行政边界矢量", admin),
            ("灾害点 Shapefile", points),
        ):
            if value and not Path(value).expanduser().is_file():
                QMessageBox.warning(
                    self,
                    f"{label}无效",
                    f"找不到指定的{label}文件：\n{value}",
                )
                return
        if points and Path(points).suffix.casefold() != ".shp":
            QMessageBox.warning(
                self,
                "灾害点格式无效",
                "灾害点数据仅接受 Shapefile（.shp）。",
            )
            return
        grid_reference = self.grid_reference_combo.currentData()
        if (
            grid_reference
            and self.scan_result is not None
            and grid_reference
            not in ((self.scan_result or {}).get("recognized_files") or {})
        ):
            QMessageBox.warning(
                self,
                "目标网格不可用",
                "所选目标网格参考没有对应的已识别标准栅格，"
                "请改为自动选择或先完成映射。",
            )
            return
        self.options = {
            "grid_reference": grid_reference,
            "river_path": river,
            "admin_boundary_path": admin,
            "landslide_point_path": points,
        }
        self.accept()


class PreprocessingDialog(QDialog):
    """Prepare one project from a data folder and its project mapping sheet."""

    def __init__(
        self,
        project_root: Path,
        parent=None,
        *,
        prepare_function=None,
        initial_source_dir: str | Path | None = None,
        request_new_project_for_external: bool = True,
    ):
        super().__init__(parent)
        self.project_root = Path(project_root).expanduser().resolve()
        project_file = self.project_root / "project.json"
        if not project_file.is_file():
            raise ValueError(f"不是研究项目目录：{self.project_root}")
        try:
            project_payload = json.loads(
                project_file.read_text(encoding="utf-8")
            )
        except (OSError, json.JSONDecodeError):
            project_payload = {}
        if not isinstance(project_payload, dict):
            project_payload = {}

        self.payload: dict | None = None
        self.scan_result: dict | None = None
        self.source_dir: Path | None = None
        self.mapping_path = _project_mapping_path(self.project_root)
        self._mapping_busy = False
        self._mapping_request_id = 0
        self._mapping_requests: dict[int, _MappingPrepareSignals] = {}
        self._mapping_runnables: dict[int, _MappingPrepareRunnable] = {}
        self._accept_after_mapping = False
        self.prepare_function = (
            prepare_function or _default_prepare_mapping
        )
        self.request_new_project_for_external = bool(
            request_new_project_for_external
        )
        self.requested_new_project_source: Path | None = None
        self.bound_source = self._project_source_dataset(
            project_payload
        )
        self._auto_point_path: Path | None = None
        vector_payload = project_payload.get("vectors") or {}
        self.options = {
            "grid_reference": None,
            "river_path": self._stored_vector_path(
                vector_payload.get("river")
            ),
            "admin_boundary_path": self._stored_vector_path(
                vector_payload.get("admin_boundary")
            ),
            "landslide_point_path": "",
        }
        project_point = (
            self.project_root / "input" / "landslide_point.shp"
        )
        if project_point.is_file():
            self.options["landslide_point_path"] = str(
                project_point.resolve()
            )

        self.setWindowTitle("准备工程数据集")
        self.resize(700, 500)
        self.setMinimumSize(620, 440)

        layout = QVBoxLayout(self)
        intro = QLabel(
            "选择工程数据文件夹。系统会在当前项目内自动生成或复用"
            "“input/因子映射.xlsx”，用 Excel/WPS 检查并修改黄色或橙色行，"
            "保存后回到这里点击“重新读取”。",
            self,
        )
        intro.setWordWrap(True)
        intro.setStyleSheet("color:#475569;padding:2px 0 6px 0;")
        layout.addWidget(intro)

        source_row = QHBoxLayout()
        source_row.addWidget(QLabel("工程数据文件夹", self))
        self.source_dir_edit = QLineEdit(self)
        self.source_dir_edit.setReadOnly(True)
        self.source_dir_edit.setPlaceholderText(
            "请选择包含原始因子文件的文件夹（只扫描当前层）"
        )
        source_row.addWidget(self.source_dir_edit, 1)
        self.browse_button = QPushButton("选择文件夹...", self)
        source_row.addWidget(self.browse_button)
        layout.addLayout(source_row)

        mapping_row = QHBoxLayout()
        mapping_row.addWidget(QLabel("项目映射表", self))
        self.mapping_path_edit = QLineEdit(self)
        self.mapping_path_edit.setReadOnly(True)
        self.mapping_path_edit.setText(str(self.mapping_path))
        self.mapping_path_edit.setToolTip(
            "项目内自动生成并复用的 Excel 映射表，不会把表格数值当作因子。"
        )
        mapping_row.addWidget(self.mapping_path_edit, 1)
        self.open_mapping_button = QPushButton("打开映射表", self)
        mapping_row.addWidget(self.open_mapping_button)
        layout.addLayout(mapping_row)

        mapping_actions = QHBoxLayout()
        self.reload_mapping_button = QPushButton("重新读取", self)
        self.reload_mapping_button.setToolTip(
            "读取已保存的 input/因子映射.xlsx，并刷新就绪状态"
        )
        self.regenerate_mapping_button = QPushButton(
            "重新生成...",
            self,
        )
        self.regenerate_mapping_button.setToolTip(
            "按当前文件夹重新预填映射表；会覆盖你对该项目映射表的修改"
        )
        mapping_actions.addWidget(self.reload_mapping_button)
        mapping_actions.addWidget(self.regenerate_mapping_button)
        mapping_actions.addStretch(1)
        layout.addLayout(mapping_actions)

        self.scan_summary_label = QLabel(
            "尚未选择工程数据文件夹。",
            self,
        )
        self.scan_summary_label.setWordWrap(True)
        self.scan_summary_label.setTextFormat(Qt.RichText)
        self.scan_summary_label.setAlignment(
            Qt.AlignLeft | Qt.AlignTop
        )
        self.scan_summary_label.setMinimumHeight(150)
        self.scan_summary_label.setStyleSheet(
            "background:#f8fafc;border:1px solid #dbe4ee;"
            "border-radius:6px;padding:10px;color:#334155;"
        )
        layout.addWidget(self.scan_summary_label, 1)

        mapping_tip = QLabel(
            "黄色行需要确认：填写标准因子代码、custom 或 ignore；"
            "重复映射显示为橙色，必须只保留一个文件或把另一个改为 custom/"
            "ignore。核心因子必须为滑坡标签、高程和坡度。",
            self,
        )
        mapping_tip.setWordWrap(True)
        mapping_tip.setStyleSheet("color:#64748b;font-size:12px;")
        layout.addWidget(mapping_tip)

        bottom = QHBoxLayout()
        self.advanced_button = QPushButton("更多选项...", self)
        self.advanced_button.setToolTip(
            "目标网格、水系、行政边界和灾害点数据"
        )
        bottom.addWidget(self.advanced_button)
        bottom.addStretch(1)
        self.cancel_button = QPushButton("取消", self)
        self.start_button = QPushButton("开始数据准备", self)
        bottom.addWidget(self.cancel_button)
        bottom.addWidget(self.start_button)
        layout.addLayout(bottom)

        self.browse_button.clicked.connect(self._browse_source_folder)
        self.open_mapping_button.clicked.connect(self._open_mapping_table)
        self.reload_mapping_button.clicked.connect(
            self._reload_mapping_table
        )
        self.regenerate_mapping_button.clicked.connect(
            self._regenerate_mapping_table
        )
        self.advanced_button.clicked.connect(self._open_advanced_options)
        self.cancel_button.clicked.connect(self.reject)
        self.start_button.clicked.connect(self._accept_payload)
        self.finished.connect(self._cancel_mapping_requests)

        self._update_controls()
        if initial_source_dir is not None:
            self._apply_source_folder(Path(initial_source_dir))
        elif self.bound_source is not None:
            self._apply_source_folder(
                self.bound_source,
                allow_external=True,
            )
        elif self.options["landslide_point_path"]:
            self._show_initial_summary()

    @staticmethod
    def _project_source_dataset(payload: dict) -> Path | None:
        binding = payload.get("source_dataset")
        if not isinstance(binding, dict):
            return None
        value = str(binding.get("path") or "").strip()
        if not value:
            return None
        try:
            candidate = Path(value).expanduser().resolve()
        except OSError:
            return None
        return candidate if candidate.is_dir() else None

    def _stored_vector_path(self, value) -> str:
        text = str(value or "").strip()
        if not text:
            return ""
        candidate = Path(text).expanduser()
        if not candidate.is_absolute():
            candidate = self.project_root / candidate
        return str(candidate.resolve()) if candidate.is_file() else ""

    def _show_initial_summary(self):
        self.scan_summary_label.setText(
            "<span style='color:#64748b;'>尚未选择工程数据文件夹。"
            "点击“选择文件夹...”后，系统会扫描顶层数据并准备项目映射表。"
            "</span>"
        )

    def _update_controls(self):
        has_source = self.source_dir is not None
        busy = self._mapping_busy
        self.browse_button.setEnabled(not busy)
        self.open_mapping_button.setEnabled(
            not busy and self.mapping_path.is_file()
        )
        self.reload_mapping_button.setEnabled(not busy and has_source)
        self.regenerate_mapping_button.setEnabled(not busy and has_source)
        self.advanced_button.setEnabled(not busy)
        self.start_button.setEnabled(not busy and has_source)

    def _browse_source_folder(self):
        initial = (
            str(self.source_dir)
            if self.source_dir is not None
            else (
                str(self.bound_source)
                if self.bound_source is not None
                else str(self.project_root)
            )
        )
        selected = QFileDialog.getExistingDirectory(
            self,
            "选择工程数据文件夹",
            initial,
        )
        if selected:
            self._apply_source_folder(Path(selected))

    def _apply_source_folder(
        self,
        folder: str | Path,
        *,
        overwrite_mapping: bool = False,
        allow_external: bool = False,
    ) -> bool:
        try:
            source = Path(folder).expanduser().resolve()
        except OSError as error:
            QMessageBox.warning(
                self,
                "数据文件夹无效",
                f"无法解析工程数据文件夹：\n{folder}\n\n{error}",
            )
            return False
        if not source.is_dir():
            QMessageBox.warning(
                self,
                "数据文件夹不存在",
                f"找不到工程数据文件夹：\n{source}",
            )
            return False
        if (source / "project.json").is_file():
            QMessageBox.warning(
                self,
                "不能作为工程数据集",
                "所选目录本身已经是研究项目，请选择包含原始因子文件的"
                "工程数据文件夹。",
            )
            return False
        external = not _path_is_within(source, self.project_root)
        authorized = (
            self.bound_source is not None
            and os.path.normcase(str(source))
            == os.path.normcase(str(self.bound_source))
        )
        if (
            external
            and not authorized
            and not allow_external
            and self.request_new_project_for_external
        ):
            self.requested_new_project_source = source
            self.reject()
            return False
        if allow_external and external and not authorized:
            QMessageBox.warning(
                self,
                "不能直接使用外部文件夹",
                "当前项目未绑定该外部文件夹。请先新建并切换研究项目，"
                "再通过新项目准备工程数据集。",
            )
            return False

        self.source_dir = source
        self.source_dir_edit.setText(str(source))
        current_point = str(
            self.options.get("landslide_point_path") or ""
        ).strip()
        previous_auto = (
            str(self._auto_point_path)
            if self._auto_point_path is not None
            else ""
        )
        if not current_point or current_point == previous_auto:
            detected = source / "landslide_point.shp"
            if detected.is_file():
                self._auto_point_path = detected.resolve()
                self.options["landslide_point_path"] = str(
                    self._auto_point_path
                )
            else:
                self._auto_point_path = None
                self.options["landslide_point_path"] = ""
        return self._prepare_mapping(overwrite=overwrite_mapping)

    def _prepare_mapping(
        self,
        *,
        overwrite: bool,
        accept_after: bool = False,
    ) -> bool:
        if self.source_dir is None:
            QMessageBox.warning(
                self,
                "尚未选择工程数据文件夹",
                "请先点击“选择文件夹...”，再准备因子映射表。",
            )
            return False
        if self._mapping_busy:
            self._accept_after_mapping = (
                self._accept_after_mapping or accept_after
            )
            return True
        self._mapping_busy = True
        self._accept_after_mapping = accept_after
        self._mapping_request_id += 1
        request_id = self._mapping_request_id
        signals = _MappingPrepareSignals()
        runnable = _MappingPrepareRunnable(
            request_id,
            self.prepare_function,
            self.source_dir,
            self.mapping_path,
            overwrite=overwrite,
            signals=signals,
        )
        signals.finished.connect(self._mapping_prepare_finished)
        signals.failed.connect(self._mapping_prepare_failed)
        self._mapping_requests[request_id] = signals
        self._mapping_runnables[request_id] = runnable
        action = "重新生成" if overwrite else "读取并检查"
        self.scan_summary_label.setText(
            "<span style='color:#475569;font-weight:600;'>"
            f"正在后台{action}项目映射表...</span><br>"
            "<span style='color:#64748b;'>窗口可继续操作，"
            "完成后会自动刷新映射状态。</span>"
        )
        self._update_controls()
        QThreadPool.globalInstance().start(runnable)
        return True

    def _mapping_prepare_finished(
        self,
        request_id: int,
        result,
    ):
        self._mapping_requests.pop(request_id, None)
        self._mapping_runnables.pop(request_id, None)
        if request_id != self._mapping_request_id:
            return
        self._mapping_busy = False
        if not isinstance(result, dict):
            result = {}
        if not result.get("source_dir") and self.source_dir is not None:
            result["source_dir"] = str(self.source_dir)
        self.scan_result = result
        self.mapping_path_edit.setText(str(self.mapping_path))
        self._show_scan_summary(result)
        self._update_controls()
        if self._accept_after_mapping:
            self._accept_after_mapping = False
            self._finish_accept_payload()

    def _mapping_prepare_failed(self, request_id: int, message: str):
        self._mapping_requests.pop(request_id, None)
        self._mapping_runnables.pop(request_id, None)
        if request_id != self._mapping_request_id:
            return
        self._mapping_busy = False
        self._accept_after_mapping = False
        self.scan_result = None
        error_text = message or "未知错误"
        self.scan_summary_label.setText(
            "<span style='color:#b91c1c;font-weight:600;'>"
            "因子映射准备失败</span><br>"
            + html.escape(error_text)
        )
        self._update_controls()
        QMessageBox.warning(
            self,
            "因子映射准备失败",
            f"无法生成或读取项目因子映射表：\n{error_text}",
        )

    def _cancel_mapping_requests(self, _result: int | None = None):
        self._mapping_request_id += 1
        self._mapping_busy = False
        self._accept_after_mapping = False
        self._mapping_requests.clear()
        self._mapping_runnables.clear()

    def _reload_mapping_table(self):
        self._prepare_mapping(overwrite=False)

    def _regenerate_mapping_table(self):
        if self.source_dir is None:
            return
        if self.mapping_path.is_file():
            answer = QMessageBox.question(
                self,
                "重新生成因子映射表？",
                "这将覆盖当前项目中的映射表，并清除你手工填写的"
                "自定义因子、忽略项和修正。\n\n"
                f"{self.mapping_path}\n\n确定重新生成吗？",
                QMessageBox.Yes | QMessageBox.No,
                QMessageBox.No,
            )
            if answer != QMessageBox.Yes:
                return
        self._prepare_mapping(overwrite=True)

    def _open_mapping_table(self):
        if not self.mapping_path.is_file():
            QMessageBox.information(
                self,
                "映射表尚未生成",
                "请先选择工程数据文件夹。",
            )
            return
        QDesktopServices.openUrl(
            QUrl.fromLocalFile(str(self.mapping_path))
        )

    def _open_advanced_options(self):
        dialog = PreprocessingAdvancedDialog(
            self.project_root,
            self,
            options=self.options,
            scan_result=self.scan_result,
        )
        if dialog.exec_() == QDialog.Accepted:
            self.options = dict(dialog.options)
            if self.scan_result is not None:
                self._show_scan_summary(self.scan_result)

    @staticmethod
    def _scan_counts(scan_result: dict) -> dict[str, int]:
        counts = {
            "standard": 0,
            "custom": 0,
            "ignored": 0,
            "pending": 0,
        }
        for item in scan_result.get("files") or []:
            status = item.get("status")
            if status in {"recognized", "excel_mapped"}:
                counts["standard"] += 1
            elif status == "excel_custom":
                counts["custom"] += 1
            elif status == "ignored_by_mapping":
                counts["ignored"] += 1
            else:
                counts["pending"] += 1
        return counts

    def _blocking_messages(self, scan_result: dict) -> list[str]:
        mapping = scan_result.get("excel_mapping") or {}
        issues = [
            str(value).strip()
            for value in mapping.get("issues") or []
            if str(value).strip()
        ]
        messages = list(issues)
        duplicates = list(scan_result.get("duplicates") or [])
        if duplicates:
            messages.append(
                "重复映射："
                + "、".join(
                    str(item.get("role_label") or item.get("role"))
                    for item in duplicates
                )
                + "（同一因子只能保留一个文件）"
            )
        pending_files = [
            item
            for item in scan_result.get("pending_files") or []
            if item.get("status") != "duplicate"
        ]
        if pending_files:
            names = [
                str(item.get("name") or "")
                for item in pending_files
                if item.get("name")
            ]
            shown = "、".join(names[:6])
            if len(names) > 6:
                shown += f" 等 {len(names)} 个"
            messages.append(f"待处理文件：{shown}")
        elif mapping.get("pending_rows"):
            messages.append(
                f"映射表还有 {len(mapping['pending_rows'])} 行待确认"
            )
        missing_core = list(
            scan_result.get("missing_core_role_labels") or []
        )
        if missing_core:
            messages.append(
                "缺少核心因子：" + "、".join(missing_core)
            )
        if (
            not messages
            and not (scan_result.get("recognized_files") or {})
            and not (scan_result.get("custom_factors") or [])
        ):
            messages.append("没有可参与标准化的因子文件")
        grid_reference = self.options.get("grid_reference")
        if (
            grid_reference
            and grid_reference
            not in (scan_result.get("recognized_files") or {})
        ):
            messages.append(
                f"目标网格参考“{_role_label(grid_reference)}”当前不可用"
            )
        return messages

    def _show_scan_summary(self, scan_result: dict):
        counts = self._scan_counts(scan_result)
        blocking = self._blocking_messages(scan_result)
        if blocking:
            status_html = (
                "<span style='color:#b45309;font-weight:600;'>"
                f"还需要处理 {len(blocking)} 项，暂时不能开始</span>"
            )
        else:
            status_html = (
                "<span style='color:#15803d;font-weight:600;'>"
                "映射已就绪，可以开始数据准备</span>"
            )
        missing_core = scan_result.get("missing_core_role_labels") or []
        if missing_core:
            core_html = (
                "<span style='color:#b91c1c;'>缺少："
                + html.escape("、".join(missing_core))
                + "</span>"
            )
        else:
            core_html = (
                "<span style='color:#15803d;'>滑坡标签、高程、坡度已齐"
                "</span>"
            )
        mapping = scan_result.get("excel_mapping") or {}
        origin = (
            "本次已按当前文件夹预填"
            if scan_result.get("mapping_generated")
            else "已复用项目内保存的映射表"
        )
        grid_role = self.options.get("grid_reference")
        if grid_role is None:
            grid_role = scan_result.get("default_grid_reference")
            grid_prefix = "自动"
        else:
            grid_prefix = "指定"
        grid_html = (
            f"{grid_prefix}：{html.escape(_role_label(grid_role))}"
        )
        lines = [
            f"<b>状态</b>：{status_html}",
            f"<b>项目映射</b>：{html.escape(origin)}",
            (
                "<b>扫描结果</b>：标准因子 "
                f"{counts['standard']}，自定义因子 {counts['custom']}，"
                f"忽略 {counts['ignored']}，待处理 {counts['pending']}"
            ),
            f"<b>核心因子</b>：{core_html}",
            f"<b>目标网格</b>：{grid_html}",
        ]
        if blocking:
            lines.append("<b>待处理事项</b>：")
            for message in blocking[:4]:
                lines.append(
                    "<span style='color:#9a3412;'>• "
                    + html.escape(message)
                    + "</span>"
                )
            if len(blocking) > 4:
                lines.append(
                    f"<span style='color:#9a3412;'>• 另有 "
                    f"{len(blocking) - 4} 项，请打开映射表检查</span>"
                )
        skipped_rows = list(mapping.get("skipped_rows") or [])
        if skipped_rows:
            names = [
                str(item.get("source_file") or "")
                for item in skipped_rows[:3]
                if item.get("source_file")
            ]
            suffix = f"：{'、'.join(names)}" if names else ""
            lines.append(
                "<span style='color:#64748b;'>映射表中有 "
                f"{len(skipped_rows)} 行对应的文件已不在当前文件夹，"
                f"本次已跳过{suffix}。如无需保留可点击“重新生成”。"
                "</span>"
            )
        if not blocking and scan_result.get("mapping_generated"):
            lines.append(
                "<span style='color:#475569;'>映射表已预填。建议打开"
                " Excel 快速核对后，再点击“开始数据准备”。</span>"
            )
        self.scan_summary_label.setText("<br>".join(lines))

    def _accept_payload(self):
        if self.source_dir is None:
            QMessageBox.warning(
                self,
                "尚未选择工程数据文件夹",
                "请先点击“选择文件夹...”，选择包含原始因子文件的文件夹。",
            )
            return
        if not self._prepare_mapping(
            overwrite=False,
            accept_after=True,
        ):
            return

    def _finish_accept_payload(self):
        scan_result = self.scan_result or {}
        blocking = self._blocking_messages(scan_result)
        if blocking:
            QMessageBox.warning(
                self,
                "还不能开始数据准备",
                "请先处理以下事项：\n\n"
                + "\n".join(f"• {message}" for message in blocking)
                + "\n\n可点击“打开映射表”，用 Excel/WPS 修改并保存后，"
                "再点击“重新读取”或“开始数据准备”。",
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

        river_text = str(
            self.options.get("river_path") or ""
        ).strip()
        admin_text = str(
            self.options.get("admin_boundary_path") or ""
        ).strip()
        point_text = str(
            self.options.get("landslide_point_path") or ""
        ).strip()
        for label, value in (
            ("水系矢量", river_text),
            ("乡镇/行政边界矢量", admin_text),
            ("滑坡灾害点 Shapefile", point_text),
        ):
            if value and not Path(value).expanduser().is_file():
                QMessageBox.warning(
                    self,
                    f"{label}无效",
                    f"找不到指定的{label}文件：\n{value}",
                )
                return
        if point_text and Path(point_text).suffix.casefold() != ".shp":
            QMessageBox.warning(
                self,
                "灾害点格式无效",
                "灾害点数据目前仅接受 Shapefile（.shp）。",
            )
            return

        role_map = {
            str(role): str(path)
            for role, path in (
                scan_result.get("recognized_files") or {}
            ).items()
        }
        custom_factors = [
            dict(item)
            for item in scan_result.get("custom_factors") or []
            if isinstance(item, dict)
        ]
        self.payload = {
            "source_dir": str(self.source_dir),
            "mapping_path": str(self.mapping_path),
            "role_map": role_map,
            "custom_factors": custom_factors,
            "grid_reference": self.options.get("grid_reference"),
            "output_dir": str(output_dir),
            "river_path": river_text or None,
            "admin_boundary_path": admin_text or None,
            "landslide_point_path": point_text or None,
        }
        self.accept()
