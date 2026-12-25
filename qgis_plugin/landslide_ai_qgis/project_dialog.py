from __future__ import annotations

from pathlib import Path

from qgis.PyQt.QtCore import Qt
from qgis.PyQt.QtWidgets import (
    QApplication,
    QCheckBox,
    QDialog,
    QDialogButtonBox,
    QFileDialog,
    QFormLayout,
    QHBoxLayout,
    QLabel,
    QLineEdit,
    QListWidget,
    QMessageBox,
    QPushButton,
    QTabWidget,
    QVBoxLayout,
    QWidget,
)

from .backend import (
    create_research_project,
    default_research_projects_dir,
    list_research_projects,
    project_summary,
    recent_research_projects,
    remove_research_project,
    validate_project_name,
)


class ProjectManagerDialog(QDialog):
    """Create and open independent research projects."""

    def __init__(self, parent=None):
        super().__init__(parent)
        self.selected_project: Path | None = None
        self.changed = False
        self._scan_parent_path = default_research_projects_dir()
        self.setWindowTitle("研究项目管理")
        self.resize(720, 560)

        layout = QVBoxLayout(self)
        note = QLabel(
            "每个研究区使用一个独立项目文件夹，包含数据、成果、日志和 "
            "QGIS 工程。切换项目会停止旧智能体并在当前 QGIS 中打开目标工程。",
            self,
        )
        note.setWordWrap(True)
        layout.addWidget(note)

        self.tabs = QTabWidget(self)
        layout.addWidget(self.tabs, 1)
        self._build_open_tab()
        self._build_new_tab()

        buttons = QDialogButtonBox(QDialogButtonBox.Cancel, self)
        cancel = buttons.button(QDialogButtonBox.Cancel)
        if cancel is not None:
            cancel.setText("关闭")
        buttons.rejected.connect(self.reject)
        layout.addWidget(buttons)
        self._refresh_projects()

    def _build_open_tab(self):
        tab = QWidget(self)
        layout = QVBoxLayout(tab)
        hint = QLabel(
            "选择最近项目或 Projects 文件夹内已发现的项目。",
            tab,
        )
        layout.addWidget(hint)
        self.project_list = QListWidget(tab)
        layout.addWidget(self.project_list, 1)
        row = QHBoxLayout()
        browse_scan = QPushButton("扫描文件夹...", tab)
        browse_single = QPushButton("打开其他项目...", tab)
        remove_button = QPushButton("移除所选项目", tab)
        open_button = QPushButton("打开所选项目", tab)
        open_button.setDefault(True)
        row.addWidget(browse_scan)
        row.addWidget(browse_single)
        row.addStretch(1)
        row.addWidget(remove_button)
        row.addWidget(open_button)
        layout.addLayout(row)
        browse_scan.clicked.connect(self._scan_parent)
        browse_single.clicked.connect(self._choose_project_folder)
        remove_button.clicked.connect(self._remove_selected)
        open_button.clicked.connect(self._open_selected)
        self.project_list.itemDoubleClicked.connect(
            lambda _item: self._open_selected()
        )
        self.tabs.addTab(tab, "打开项目")

    def _build_new_tab(self):
        tab = QWidget(self)
        layout = QVBoxLayout(tab)
        form = QFormLayout()
        default_parent = default_research_projects_dir()
        self.new_parent_edit = QLineEdit(str(default_parent), tab)
        parent_row = QWidget(tab)
        parent_layout = QHBoxLayout(parent_row)
        parent_layout.setContentsMargins(0, 0, 0, 0)
        parent_layout.addWidget(self.new_parent_edit, 1)
        parent_browse = QPushButton("选择", parent_row)
        parent_layout.addWidget(parent_browse)
        form.addRow("项目父目录", parent_row)
        self.new_name_edit = QLineEdit(tab)
        self.new_name_edit.setPlaceholderText("例如：秭归")
        form.addRow("项目名称", self.new_name_edit)
        self.copy_data_check = QCheckBox(
            "复制已有标准化数据到新项目",
            tab,
        )
        form.addRow("", self.copy_data_check)
        self.copy_data_edit = QLineEdit(tab)
        self.copy_data_edit.setPlaceholderText(
            "可选：...\\standard\\formal"
        )
        copy_row = QWidget(tab)
        copy_layout = QHBoxLayout(copy_row)
        copy_layout.setContentsMargins(0, 0, 0, 0)
        copy_layout.addWidget(self.copy_data_edit, 1)
        copy_browse = QPushButton("选择", copy_row)
        copy_layout.addWidget(copy_browse)
        form.addRow("数据来源", copy_row)
        layout.addLayout(form)
        info = QLabel(
            "不复制数据时会建立空白项目，之后可在项目中执行一次"
            "“准备工程数据集”，标准化结果会直接写入该项目。",
            tab,
        )
        info.setWordWrap(True)
        layout.addWidget(info)
        layout.addStretch(1)
        create_button = QPushButton("创建项目", tab)
        create_button.clicked.connect(self._create_project)
        layout.addWidget(create_button, 0, Qt.AlignRight)
        parent_browse.clicked.connect(self._browse_new_parent)
        copy_browse.clicked.connect(self._browse_copy_data)
        self.copy_data_check.toggled.connect(
            self._sync_copy_controls
        )
        self._sync_copy_controls(False)
        self.tabs.addTab(tab, "新建项目")

    def _refresh_projects(self, parent: Path | None = None):
        self.project_list.clear()
        candidates: list[dict] = []
        seen: set[str] = set()
        for item in recent_research_projects():
            root = Path(str(item.get("root") or ""))
            key = str(root).casefold()
            if key in seen or not item.get("exists"):
                continue
            seen.add(key)
            candidates.append(item)
        scan_parent = parent or self._scan_parent_path
        self._scan_parent_path = scan_parent
        for item in list_research_projects(scan_parent):
            root = Path(str(item.get("root") or ""))
            key = str(root).casefold()
            if key in seen:
                continue
            seen.add(key)
            candidates.append(item)
        for item in candidates:
            root = Path(str(item.get("root") or ""))
            saved = bool(item.get("qgis_project_exists"))
            text = (
                f"{item.get('name') or root.name}    "
                f"[{'含已保存工程' if saved else '未保存 QGIS 工程'}]"
            )
            self.project_list.addItem(text)
            row = self.project_list.item(
                self.project_list.count() - 1
            )
            row.setData(Qt.UserRole, str(root))
            row.setToolTip(str(root))
        if not candidates:
            self.project_list.addItem("尚未发现研究项目，请新建或选择项目文件夹。")

    def _scan_parent(self):
        selected = QFileDialog.getExistingDirectory(
            self,
            "选择包含研究项目的父文件夹",
            str(default_research_projects_dir()),
        )
        if selected:
            self._refresh_projects(Path(selected))

    def _choose_project_folder(self):
        selected = QFileDialog.getExistingDirectory(
            self,
            "选择研究项目文件夹",
            str(default_research_projects_dir()),
        )
        if not selected:
            return
        if project_summary(selected) is None:
            QMessageBox.warning(
                self,
                "不是研究项目",
                "所选文件夹缺少有效的 project.json。",
            )
            return
        self._finish_project(Path(selected))

    def _open_selected(self):
        item = self.project_list.currentItem()
        if item is None:
            return
        value = item.data(Qt.UserRole)
        if not value:
            return
        root = Path(str(value))
        if project_summary(root) is None:
            QMessageBox.warning(
                self,
                "打开失败",
                "无法打开所选项目，请检查 project.json 和目录权限。",
            )
            return
        self._finish_project(root)

    def _remove_selected(self):
        item = self.project_list.currentItem()
        if item is None:
            return
        value = item.data(Qt.UserRole)
        if not value:
            return
        root = Path(str(value))
        answer = QMessageBox.question(
            self,
            "移除所选项目？",
            "仅从项目列表移除，不会删除项目文件夹中的数据、模型和成果。\n"
            "以后仍可通过“打开其他项目...”重新打开。\n\n"
            f"{root}\n\n确定移除吗？",
            QMessageBox.Yes | QMessageBox.No,
            QMessageBox.No,
        )
        if answer != QMessageBox.Yes:
            return
        try:
            remove_research_project(root)
        except Exception as exc:
            QMessageBox.warning(self, "移除失败", str(exc))
            return
        self._refresh_projects()

    def _browse_new_parent(self):
        selected = QFileDialog.getExistingDirectory(
            self,
            "选择研究项目父目录",
            self.new_parent_edit.text() or str(Path.home()),
        )
        if selected:
            self.new_parent_edit.setText(selected)

    def _browse_copy_data(self):
        selected = QFileDialog.getExistingDirectory(
            self,
            "选择已有标准化数据目录",
            self.copy_data_edit.text() or str(Path.home()),
        )
        if selected:
            self.copy_data_edit.setText(selected)
            self.copy_data_check.setChecked(True)

    def _sync_copy_controls(self, checked: bool):
        self.copy_data_edit.setEnabled(bool(checked))

    def _create_project(self):
        name = self.new_name_edit.text().strip()
        error = validate_project_name(name)
        if error:
            QMessageBox.warning(self, "项目名称无效", error)
            return
        parent = self.new_parent_edit.text().strip()
        if not parent:
            QMessageBox.warning(self, "缺少父目录", "请选择项目父目录。")
            return
        copy_source = None
        if self.copy_data_check.isChecked():
            copy_source = self.copy_data_edit.text().strip()
            if not copy_source or not Path(copy_source).is_dir():
                QMessageBox.warning(
                    self,
                    "数据目录无效",
                    "请选择存在的标准化数据目录。",
                )
                return
        try:
            QApplication.setOverrideCursor(Qt.WaitCursor)
            QApplication.processEvents()
            created = create_research_project(
                parent,
                name,
                copy_data_from=copy_source,
            )
        except Exception as exc:
            QMessageBox.warning(self, "创建失败", str(exc))
            return
        finally:
            QApplication.restoreOverrideCursor()
        self._finish_project(Path(created["root"]))

    def _finish_project(self, root: Path):
        info = project_summary(root)
        if info is None:
            QMessageBox.warning(
                self,
                "项目不可用",
                f"无法读取项目：{root}",
            )
            return
        self.selected_project = Path(info["root"])
        self.changed = True
        self.accept()
