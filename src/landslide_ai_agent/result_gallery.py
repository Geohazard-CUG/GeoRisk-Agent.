from __future__ import annotations

import json
from pathlib import Path


IMAGE_SUFFIXES = {".png", ".jpg", ".jpeg", ".svg"}
MAP_RELATIVE_PATH = Path("reports") / "report_layout.png"
FIGURES_DIRECTORY = "figures"
FIGURE_SUMMARY_FILENAME = "figure_summary.json"


def _read_json(path: Path) -> dict:
    try:
        payload = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError):
        return {}
    return payload if isinstance(payload, dict) else {}


def _valid_image(path: Path, output_root: Path) -> Path | None:
    from . import project as project_meta

    try:
        resolved = path.expanduser().resolve()
    except (OSError, RuntimeError):
        return None
    if (
        not project_meta.is_path_within(resolved, output_root)
        or not resolved.is_file()
        or resolved.suffix.casefold() not in IMAGE_SUFFIXES
    ):
        return None
    try:
        if resolved.stat().st_size <= 0:
            return None
    except OSError:
        return None
    return resolved


def _summary_figure_paths(output_root: Path) -> list[Path]:
    figures_dir = output_root / FIGURES_DIRECTORY
    summary = _read_json(figures_dir / FIGURE_SUMMARY_FILENAME)
    values = summary.get("generated_figures")
    if not isinstance(values, list):
        return []
    paths: list[Path] = []
    for value in values:
        if not isinstance(value, str) or not value.strip():
            continue
        candidate = Path(value.strip()).expanduser()
        if not candidate.is_absolute():
            candidate = output_root / candidate
        paths.append(candidate)
    return paths


def _result_chart_paths(output_root: Path) -> list[Path]:
    charts: list[Path] = []
    seen: set[str] = set()

    def add(path: Path) -> None:
        valid = _valid_image(path, output_root)
        if valid is None:
            return
        key = str(valid).casefold()
        if key in seen:
            return
        seen.add(key)
        charts.append(valid)

    for path in _summary_figure_paths(output_root):
        add(path)

    figures_dir = output_root / FIGURES_DIRECTORY
    if figures_dir.is_dir():
        for path in sorted(
            figures_dir.iterdir(),
            key=lambda item: item.name.casefold(),
        ):
            if path.is_file() and path.suffix.casefold() in IMAGE_SUFFIXES:
                add(path)
    return charts


def get_latest_result_figures(
    project_root: str | Path,
) -> dict:
    """Return the current area's newest completed map and chart images."""

    from . import project as project_meta
    from .state_db import StateStore

    root = Path(project_root).expanduser().resolve()
    paths = project_meta.resolve_project_paths(root)
    store = StateStore(root)
    store.ensure_bootstrapped(default_data_dir=paths.data_dir)
    area = store.current_area_with_run()
    run = area.get("latest_run") if isinstance(area, dict) else None
    output_value = run.get("output_root") if isinstance(run, dict) else None
    if not output_value:
        return {
            "status": "failed",
            "reason": "missing_results",
            "message": (
                "当前研究区还没有已完成的易发性评价成果，"
                "请先完成滑坡易发性分析。"
            ),
            "output_root": None,
            "map_image": None,
            "generated_figures": [],
        }

    output_root = Path(str(output_value)).expanduser().resolve()
    if (
        output_root.parent != paths.output_dir.resolve()
        or not project_meta.is_path_within(output_root, paths.output_dir)
    ):
        return {
            "status": "failed",
            "reason": "invalid_output_root",
            "message": "最新成果目录不在当前研究项目的 output 目录内。",
            "output_root": str(output_root),
            "map_image": None,
            "generated_figures": [],
        }

    manifest = _read_json(output_root / "workflow_manifest.json")
    if str(manifest.get("status") or "") != "completed":
        return {
            "status": "failed",
            "reason": "incomplete_results",
            "message": "最新成果尚未完成，无法展示结果图件。",
            "output_root": str(output_root),
            "map_image": None,
            "generated_figures": [],
        }

    map_image = _valid_image(output_root / MAP_RELATIVE_PATH, output_root)
    charts = _result_chart_paths(output_root)
    if map_image is None and not charts:
        return {
            "status": "failed",
            "reason": "missing_figures",
            "message": (
                "最新成果目录中没有找到可展示的专题图或统计图表："
                f"{output_root}"
            ),
            "output_root": str(output_root),
            "map_image": None,
            "generated_figures": [],
        }

    messages = []
    warnings = []
    if map_image is not None and charts:
        messages.append(
            f"已找到最新成果的专题图和 {len(charts)} 张评价统计图。"
        )
    elif map_image is not None:
        messages.append("已找到最新成果的专题图。")
        warnings.append("最新成果目录中未找到评价统计图。")
    else:
        messages.append(f"已找到 {len(charts)} 张评价统计图。")
        warnings.append(
            "尚未找到 reports/report_layout.png；可在 QGIS“布局预览”中"
            "导出专题图后再次查看。"
        )

    config = manifest.get("config")
    model_name = (
        str(config.get("model_name") or "")
        if isinstance(config, dict)
        else ""
    )
    return {
        "status": "success",
        "reason": None,
        "message": "".join(messages + warnings),
        "warnings": warnings,
        "area_name": (
            str(area.get("name") or "") if isinstance(area, dict) else ""
        ),
        "model_name": model_name,
        "output_root": str(output_root),
        "map_image": str(map_image) if map_image is not None else None,
        "generated_figures": [str(path) for path in charts],
        "chart_count": len(charts),
    }
