from __future__ import annotations

import os
import re
from pathlib import Path

from qgis.core import QgsLayoutExporter, QgsProject

from .backend import latest_workflow_root, output_paths


REPORT_LAYOUT_FILENAME = "report_layout.png"


def report_layout_path(output_root: str | Path) -> Path:
    return (
        Path(output_root).expanduser().resolve()
        / "reports"
        / REPORT_LAYOUT_FILENAME
    )


def resolve_report_output_root(
    project_root: str | Path,
) -> Path | None:
    root = Path(project_root).expanduser().resolve()
    latest = latest_workflow_root(root)
    if latest is not None:
        return latest
    try:
        probability_path, _class_path = output_paths(root)
    except Exception:
        return None
    return probability_path.parent.parent


def _layout_timestamp(name: str) -> str:
    match = re.search(r"(\d{8}_\d{6})", str(name or ""))
    return match.group(1) if match else ""


def select_report_layout(preferred_layout=None):
    if (
        preferred_layout is not None
        and hasattr(preferred_layout, "pageCollection")
    ):
        return preferred_layout
    project = QgsProject.instance()
    if project is None:
        return None
    layouts = list(project.layoutManager().layouts())
    if not layouts:
        return None
    relevant = [
        layout
        for layout in layouts
        if "易发性" in str(layout.name() or "")
    ]
    candidates = relevant or layouts
    indexed = list(enumerate(candidates))
    _index, layout = max(
        indexed,
        key=lambda item: (
            _layout_timestamp(item[1].name()),
            item[0],
        ),
    )
    return layout


def export_report_layout_image(
    layout,
    output_root: str | Path,
    *,
    dpi: int = 300,
    refresh: bool = False,
) -> Path:
    target = report_layout_path(output_root)
    target.parent.mkdir(parents=True, exist_ok=True)
    temporary = target.with_name(
        f".{target.stem}.{os.getpid()}.tmp.png"
    )
    try:
        if refresh:
            layout.refresh()
        exporter = QgsLayoutExporter(layout)
        settings = QgsLayoutExporter.ImageExportSettings()
        settings.dpi = int(dpi)
        result = exporter.exportToImage(str(temporary), settings)
        if result != QgsLayoutExporter.Success:
            raise RuntimeError(f"布局导出返回代码：{result}")
        temporary.replace(target)
    finally:
        if temporary.exists():
            temporary.unlink()
    return target


def export_project_layout_for_report(
    project_root: str | Path,
    *,
    output_root: str | Path | None = None,
    preferred_layout=None,
    dpi: int = 300,
    refresh: bool = False,
) -> Path | None:
    resolved_output = (
        Path(output_root).expanduser().resolve()
        if output_root is not None
        else resolve_report_output_root(project_root)
    )
    if resolved_output is None:
        return None
    layout = select_report_layout(preferred_layout)
    if layout is None:
        return None
    return export_report_layout_image(
        layout,
        resolved_output,
        dpi=dpi,
        refresh=refresh,
    )
