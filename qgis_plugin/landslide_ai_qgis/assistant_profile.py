from __future__ import annotations

import json
from datetime import datetime
from pathlib import Path


DEFAULT_TASKS = {
    "prepare_new_area": {
        "title": "准备新研究区数据",
        "prompt": "",
        "action": "prepare_data",
    },
    "susceptibility": {
        "title": "滑坡易发性制图",
        "prompt": (
            "请调用 run_susceptibility_workflow，使用 random_forest "
            "完成滑坡易发性分析，进行空间交叉验证和发生概率校准，"
            "使用 quantile 生成五级分类，生成评价图表并在 QGIS 中加载图层"
            "导出专题图。"
        ),
    },
    "check_environment": {
        "title": "检查运行环境",
        "prompt": "请检查本地模型环境，并读取当前 QGIS 工程信息。",
    },
    "load_latest": {
        "title": "载入最新预测",
        "prompt": "",
        "action": "load_latest",
    },
    "open_output": {
        "title": "查看最新成果",
        "prompt": "",
        "action": "open_output",
    },
    "view_report": {
        "title": "查看评价报告",
        "prompt": "",
        "action": "view_report",
    },
    "view_brief": {
        "title": "生成风险简报",
        "prompt": "",
        "action": "view_brief",
    },
    "export_map": {
        "title": "导出专题图",
        "prompt": (
            "请调用 export_susceptibility_layout，"
            "使用当前研究区最新成果生成并导出专题图。"
        ),
    },
    "render_raster": {
        "title": "渲染当前栅格",
        "prompt": "",
        "action": "render_raster",
    },
}


def profile_path(
    project_root: Path,
) -> Path:
    root = Path(project_root).expanduser().resolve()
    if not (root / "project.json").is_file():
        raise FileNotFoundError(f"不是研究项目目录：{root}")
    return root / ".state" / "assistant" / "profile.json"


def load_profile(path: Path | None) -> dict:
    default = {
        "custom_tasks": [],
        "history": [],
    }
    if path is None:
        return default
    try:
        payload = json.loads(path.read_text(encoding="utf-8"))
    except (FileNotFoundError, OSError, json.JSONDecodeError):
        return default
    if not isinstance(payload, dict):
        return default
    default["custom_tasks"] = [
        item
        for item in payload.get("custom_tasks", [])
        if isinstance(item, dict)
        and item.get("id")
        and item.get("title")
        and item.get("prompt")
    ]
    default["history"] = [
        item
        for item in payload.get("history", [])
        if isinstance(item, dict)
    ][-200:]
    return default


def save_profile(path: Path | None, profile: dict) -> None:
    if path is None:
        return
    path.parent.mkdir(parents=True, exist_ok=True)
    temporary = path.with_suffix(".tmp")
    temporary.write_text(
        json.dumps(profile, ensure_ascii=False, indent=2),
        encoding="utf-8",
    )
    temporary.replace(path)


def record_task(
    profile: dict,
    *,
    task_id: str,
    title: str,
    request: str,
    status: str,
    artifacts: list[dict],
    started_at: str | None = None,
) -> None:
    profile.setdefault("history", []).append(
        {
            "task_id": task_id,
            "title": title,
            "request": request[:500],
            "status": status,
            "started_at": started_at,
            "finished_at": datetime.now().astimezone().isoformat(
                timespec="seconds"
            ),
            "artifacts": [
                {
                    "kind": item.get("kind"),
                    "path": item.get("path"),
                    "exists": bool(item.get("exists")),
                }
                for item in artifacts[:20]
            ],
        }
    )
    profile["history"] = profile["history"][-200:]


def _latest_manifest_status(project_root: Path | None) -> dict:
    if project_root is None:
        return {"completed": False, "path": None}
    from .backend import latest_workflow_root

    output_root = latest_workflow_root(project_root)
    if output_root is None:
        return {"completed": False, "path": None}
    path = output_root / "workflow_manifest.json"
    try:
        payload = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError):
        return {"completed": False, "path": str(path)}
    return {
        "completed": payload.get("status") == "completed",
        "path": str(path),
        "stages": payload.get("stages", {}),
    }


def build_recommendations(
    profile: dict,
    project_root: Path | None,
    has_active_raster: bool,
) -> list[dict]:
    latest = _latest_manifest_status(project_root)
    history = profile.get("history", [])
    custom_tasks = profile.get("custom_tasks", [])
    recommendations: list[dict] = []

    def add(task_id: str, title: str, prompt: str = "", action: str = ""):
        if any(item["id"] == task_id for item in recommendations):
            return
        recommendations.append(
            {
                "id": task_id,
                "title": title,
                "prompt": prompt,
                "action": action,
            }
        )

    task = DEFAULT_TASKS["susceptibility"]
    add(
        "susceptibility",
        task["title"],
        task["prompt"],
    )
    task = DEFAULT_TASKS["prepare_new_area"]
    add(
        "prepare_new_area",
        task["title"],
        task["prompt"],
        task["action"],
    )
    for task in custom_tasks:
        if task.get("pinned"):
            add(
                f"custom:{task['id']}",
                task["title"],
                task["prompt"],
            )
    if latest["completed"]:
        task = DEFAULT_TASKS["open_output"]
        add(
            task_id="open_output",
            title=task["title"],
            action=task["action"],
        )
        task = DEFAULT_TASKS["view_report"]
        add(
            task_id="view_report",
            title=task["title"],
            action=task["action"],
        )
        task = DEFAULT_TASKS["view_brief"]
        add(
            task_id="view_brief",
            title=task["title"],
            action=task["action"],
        )
        task = DEFAULT_TASKS["export_map"]
        add(
            "export_map",
            task["title"],
            task["prompt"],
        )
        task = DEFAULT_TASKS["load_latest"]
        add(
            task_id="load_latest",
            title=task["title"],
            action=task["action"],
        )

    counts: dict[str, int] = {}
    custom_by_title = {
        item["title"]: item for item in custom_tasks
    }
    for item in history[-60:]:
        title = str(item.get("title") or "")
        if title:
            counts[title] = counts.get(title, 0) + 1
    for title, _count in sorted(
        counts.items(),
        key=lambda item: item[1],
        reverse=True,
    ):
        if title in custom_by_title:
            task = custom_by_title[title]
            add(
                f"custom:{task['id']}",
                task["title"],
                task["prompt"],
            )
        else:
            for task_id, task in DEFAULT_TASKS.items():
                if task["title"] == title:
                    add(
                        task_id,
                        task["title"],
                        task.get("prompt", ""),
                        task.get("action", ""),
                    )
                    break

    for task_id in ("check_environment", "render_raster"):
        task = DEFAULT_TASKS[task_id]
        if task_id == "render_raster" and not has_active_raster:
            continue
        add(
            task_id,
            task["title"],
            task.get("prompt", ""),
            task.get("action", ""),
        )

    for task in sorted(
        custom_tasks,
        key=lambda item: bool(item.get("pinned")),
        reverse=True,
    ):
        add(
            f"custom:{task['id']}",
            task["title"],
            task["prompt"],
        )
    return recommendations[:5]
