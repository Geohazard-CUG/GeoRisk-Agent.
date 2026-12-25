from __future__ import annotations

import filecmp
import json
import os
import shutil
import sys
import uuid
from dataclasses import dataclass
from datetime import datetime, timezone
from pathlib import Path
from typing import Any


PROJECT_FILENAME = "project.json"
PROJECT_SCHEMA_VERSION = 1
PROJECT_QGIS_FILENAME = "project.qgz"
DB_FILENAME = "landslide_ai.sqlite3"
_UNSET = object()
_ACTIVE_PROJECT_ROOT: Path | None = None
RECENT_PROJECTS_FILENAME = "recent_projects.json"


def utc_now() -> str:
    return datetime.now(timezone.utc).isoformat()


def app_root() -> Path:
    """Return the Landslide_AI_Agent application/checkout directory."""
    return Path(__file__).resolve().parents[2]


def default_projects_dir() -> Path:
    """Return the default sibling folder that holds research projects."""
    return app_root().parent / "Projects"


def recent_projects_file() -> Path:
    return app_root() / ".runtime" / RECENT_PROJECTS_FILENAME


def recent_projects(limit: int = 12) -> list[dict]:
    """Read the application-level recent-project list."""
    registry = _read_json(recent_projects_file())
    removed_entries = registry.get("removed_projects")
    if not isinstance(removed_entries, list):
        removed_entries = []
    removed_keys = {
        os.path.normcase(str(absolute_path(value)))
        for value in removed_entries
        if str(value).strip()
    }
    entries = registry.get("projects")
    if not isinstance(entries, list):
        return []
    results: list[dict] = []
    seen: set[str] = set()
    for item in entries:
        if not isinstance(item, dict):
            continue
        text = str(item.get("root") or "").strip()
        if not text:
            continue
        root = absolute_path(text)
        key = os.path.normcase(str(root))
        if key in seen or key in removed_keys:
            continue
        seen.add(key)
        exists = (root / PROJECT_FILENAME).is_file()
        if not exists:
            continue
        record = dict(item)
        record["root"] = str(root)
        record["exists"] = exists
        payload = _read_json(root / PROJECT_FILENAME)
        record["name"] = str(payload.get("name") or root.name)
        results.append(record)
        if len(results) >= max(1, int(limit)):
            break
    return results


def record_recent_project(root: str | Path) -> list[dict]:
    """Move an opened/created project to the top of the recent list."""
    root_path = absolute_path(root)
    if not (root_path / PROJECT_FILENAME).is_file():
        raise FileNotFoundError(f"不是研究项目目录：{root_path}")
    payload = load_project(root_path)
    existing = recent_projects(limit=50)
    key = os.path.normcase(str(root_path))
    registry = _read_json(recent_projects_file())
    removed_entries = registry.get("removed_projects")
    if not isinstance(removed_entries, list):
        removed_entries = []
    removed = [
        str(absolute_path(value))
        for value in removed_entries
        if str(value).strip()
        and os.path.normcase(str(absolute_path(value))) != key
    ]
    items = [
        {
            "root": str(root_path),
            "name": str(payload.get("name") or root_path.name),
            "last_opened_at": utc_now(),
        }
    ]
    items.extend(
        item
        for item in existing
        if os.path.normcase(str(item.get("root") or "")) != key
        and item.get("exists")
    )
    items = items[:20]
    _write_json(
        recent_projects_file(),
        {
            "projects": items,
            "removed_projects": removed,
        },
    )
    return items


def removed_projects() -> list[str]:
    """Return project roots removed from the visible project list."""
    registry = _read_json(recent_projects_file())
    entries = registry.get("removed_projects")
    if not isinstance(entries, list):
        return []
    results: list[str] = []
    seen: set[str] = set()
    for item in entries:
        text = str(item or "").strip()
        if not text:
            continue
        root = absolute_path(text)
        key = os.path.normcase(str(root))
        if key in seen:
            continue
        seen.add(key)
        results.append(str(root))
    return results


def remove_recent_project(root: str | Path) -> list[str]:
    """Hide a project from lists without deleting its files."""
    root_path = absolute_path(root)
    if not (root_path / PROJECT_FILENAME).is_file():
        raise FileNotFoundError(f"不是研究项目目录：{root_path}")
    registry = _read_json(recent_projects_file())
    key = os.path.normcase(str(root_path))
    entries = registry.get("projects")
    items = (
        [
            item
            for item in entries
            if isinstance(item, dict)
            and os.path.normcase(str(item.get("root") or "")) != key
        ]
        if isinstance(entries, list)
        else []
    )
    removed = removed_projects()
    if all(os.path.normcase(item) != key for item in removed):
        removed.append(str(root_path))
    _write_json(
        recent_projects_file(),
        {
            "projects": items,
            "removed_projects": removed,
        },
    )
    return removed


def list_projects(parent_dir: str | Path) -> list[dict]:
    """List immediate child folders that contain a valid project.json."""
    parent = absolute_path(parent_dir)
    if not parent.is_dir():
        return []
    projects: list[dict] = []
    for child in parent.iterdir():
        if not child.is_dir() or not (child / PROJECT_FILENAME).is_file():
            continue
        try:
            info = project_info(child)
        except (OSError, ValueError):
            continue
        projects.append(
            {
                "root": info["root"],
                "name": info["name"],
                "updated_at": info["payload"].get("updated_at"),
                "qgis_project": info["qgis_project"],
                "qgis_project_exists": info["qgis_project_exists"],
            }
        )
    projects.sort(
        key=lambda item: str(item.get("updated_at") or ""),
        reverse=True,
    )
    return projects


def absolute_path(value: str | Path) -> Path:
    path = Path(value).expanduser()
    if not path.is_absolute():
        path = Path.cwd() / path
    try:
        return path.resolve()
    except OSError:
        return path.absolute()


def project_dir_from_argv(
    argv: list[str] | tuple[str, ...] | None = None,
) -> Path | None:
    arguments = list(sys.argv if argv is None else argv)
    for index, argument in enumerate(arguments):
        if argument == "--project" and index + 1 < len(arguments):
            return absolute_path(arguments[index + 1])
        if argument.startswith("--project="):
            value = argument.split("=", 1)[1].strip()
            if value:
                return absolute_path(value)
    env_value = os.environ.get("LANDSLIDE_PROJECT_DIR", "").strip()
    if env_value:
        return absolute_path(env_value)
    return None


def set_active_project_root(value: str | Path | None) -> Path | None:
    """Set the current process project; used by the agent and tests."""
    global _ACTIVE_PROJECT_ROOT
    if value is None:
        _ACTIVE_PROJECT_ROOT = None
        return None
    _ACTIVE_PROJECT_ROOT = absolute_path(value)
    return _ACTIVE_PROJECT_ROOT


def active_project_root() -> Path:
    """Return this process's explicitly bound research project root."""
    global _ACTIVE_PROJECT_ROOT
    if _ACTIVE_PROJECT_ROOT is not None:
        root = _ACTIVE_PROJECT_ROOT
        if is_project_root(root):
            return root
        raise FileNotFoundError(f"不是研究项目目录：{root}")
    discovered = project_dir_from_argv()
    if discovered is None:
        raise RuntimeError(
            "尚未绑定研究项目。请通过 --project、"
            "LANDSLIDE_PROJECT_DIR 或插件“项目”面板指定项目目录。"
        )
    if not is_project_root(discovered):
        raise FileNotFoundError(f"不是研究项目目录：{discovered}")
    _ACTIVE_PROJECT_ROOT = discovered
    return discovered


def is_project_root(root: str | Path | None) -> bool:
    if not root:
        return False
    return (Path(root) / PROJECT_FILENAME).is_file()


@dataclass(frozen=True)
class ProjectPaths:
    root: Path
    project_file: Path
    data_dir: Path
    output_dir: Path
    state_db: Path
    state_dir: Path
    logs_dir: Path
    input_dir: Path
    reports_dir: Path
    maps_dir: Path
    qgis_project: Path


def _read_json(path: Path) -> dict:
    try:
        payload = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError):
        return {}
    return payload if isinstance(payload, dict) else {}


def _write_json(path: Path, payload: dict) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    temporary = path.with_suffix(path.suffix + ".tmp")
    temporary.write_text(
        json.dumps(payload, ensure_ascii=False, indent=2) + "\n",
        encoding="utf-8",
    )
    temporary.replace(path)


def _safe_project_child(
    root: Path,
    value: str | Path,
    fallback: str | Path,
) -> Path:
    candidate = Path(value).expanduser()
    if not candidate.is_absolute():
        candidate = root / candidate
    try:
        resolved = candidate.resolve()
        resolved.relative_to(root)
        return resolved
    except (OSError, ValueError):
        return (root / fallback).resolve()


def resolve_project_paths(root: str | Path) -> ProjectPaths:
    """Resolve paths inside one self-contained research project."""
    root_path = absolute_path(root)
    project_file = root_path / PROJECT_FILENAME
    if not project_file.is_file():
        raise FileNotFoundError(
            f"不是研究项目目录（缺少 {PROJECT_FILENAME}）：{root_path}"
        )
    payload = _read_json(project_file)
    layout = payload.get("paths")
    if not isinstance(layout, dict):
        layout = {}
    data_dir = _safe_project_child(
        root_path,
        layout.get("data", "data/standard/formal"),
        "data/standard/formal",
    )
    output_dir = _safe_project_child(
        root_path,
        layout.get("output", "output"),
        "output",
    )
    state_dir = _safe_project_child(
        root_path,
        layout.get("state", ".state"),
        ".state",
    )
    logs_dir = _safe_project_child(
        root_path,
        layout.get("logs", "logs"),
        "logs",
    )
    input_dir = _safe_project_child(
        root_path,
        layout.get("input", "input"),
        "input",
    )
    reports_dir = _safe_project_child(
        root_path,
        layout.get("reports", "reports"),
        "reports",
    )
    maps_dir = _safe_project_child(
        root_path,
        layout.get("maps", "maps"),
        "maps",
    )
    qgis_project = _safe_project_child(
        root_path,
        layout.get("qgis_project", PROJECT_QGIS_FILENAME),
        PROJECT_QGIS_FILENAME,
    )
    return ProjectPaths(
        root=root_path,
        project_file=project_file,
        data_dir=data_dir,
        output_dir=output_dir,
        state_db=state_dir / DB_FILENAME,
        state_dir=state_dir,
        logs_dir=logs_dir,
        input_dir=input_dir,
        reports_dir=reports_dir,
        maps_dir=maps_dir,
        qgis_project=qgis_project,
    )


def load_project(root: str | Path) -> dict:
    root_path = absolute_path(root)
    project_file = root_path / PROJECT_FILENAME
    if not project_file.is_file():
        raise FileNotFoundError(f"不是研究项目目录：{root_path}")
    try:
        payload = json.loads(project_file.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError) as error:
        raise ValueError(f"项目清单无法读取：{project_file}") from error
    if not isinstance(payload, dict):
        raise ValueError(f"项目清单格式无效：{project_file}")
    schema_version = int(payload.get("schema_version") or 1)
    if schema_version > PROJECT_SCHEMA_VERSION:
        raise ValueError(
            "项目清单版本高于当前程序支持的版本："
            f"{schema_version} > {PROJECT_SCHEMA_VERSION}"
        )
    if not str(payload.get("project_id") or "").strip():
        payload["project_id"] = uuid.uuid4().hex
    if not str(payload.get("name") or "").strip():
        payload["name"] = root_path.name
    return payload


def save_project(root: str | Path, payload: dict) -> dict:
    root_path = absolute_path(root)
    payload = dict(payload)
    payload["schema_version"] = PROJECT_SCHEMA_VERSION
    payload["updated_at"] = utc_now()
    _write_json(root_path / PROJECT_FILENAME, payload)
    return payload


def create_project(
    root: str | Path,
    name: str | None = None,
    *,
    copy_from_data_dir: str | Path | None = None,
    source_dataset_dir: str | Path | None = None,
) -> dict:
    """Create a self-contained research project folder."""
    root_path = absolute_path(root)
    if root_path.exists():
        if not root_path.is_dir():
            raise ValueError(f"目标路径已存在且不是文件夹：{root_path}")
        if (root_path / PROJECT_FILENAME).is_file():
            raise FileExistsError(f"项目已存在：{root_path}")
        if any(root_path.iterdir()):
            raise ValueError(
                f"目标目录已存在且不为空：{root_path}。请选择新目录。"
            )
    source_data: Path | None = None
    if copy_from_data_dir is not None:
        source_data = absolute_path(copy_from_data_dir)
        if not source_data.is_dir():
            raise FileNotFoundError(f"标准化数据目录不存在：{source_data}")
    source_dataset: Path | None = None
    if source_dataset_dir is not None:
        source_dataset = absolute_path(source_dataset_dir)
        if not source_dataset.is_dir():
            raise FileNotFoundError(
                f"工程数据集文件夹不存在：{source_dataset}"
            )
    root_path.mkdir(parents=True, exist_ok=True)
    now = utc_now()
    payload = {
        "schema_version": PROJECT_SCHEMA_VERSION,
        "project_id": uuid.uuid4().hex,
        "name": (name or root_path.name).strip() or root_path.name,
        "created_at": now,
        "updated_at": now,
        "paths": {
            "data": "data/standard/formal",
            "output": "output",
            "input": "input",
            "reports": "reports",
            "maps": "maps",
            "logs": "logs",
            "state": ".state",
            "qgis_project": PROJECT_QGIS_FILENAME,
        },
        "vectors": {
            "river": None,
            "admin_boundary": None,
        },
        "qgis_project_saved_at": None,
        "source_dataset": (
            {
                "path": str(source_dataset),
                "authorized_at": now,
            }
            if source_dataset is not None
            else None
        ),
    }
    for relative in (
        "input",
        "data/standard/formal",
        "output",
        "reports",
        "maps",
        "logs",
        ".state",
    ):
        (root_path / relative).mkdir(parents=True, exist_ok=True)
    _write_json(root_path / PROJECT_FILENAME, payload)
    if source_data is not None:
        shutil.copytree(
            source_data,
            resolve_project_paths(root_path).data_dir,
            dirs_exist_ok=True,
        )
    return payload


def authorized_source_dataset(root: str | Path) -> Path | None:
    """Return the external dataset folder explicitly bound to a new project."""

    payload = load_project(root)
    binding = payload.get("source_dataset")
    if not isinstance(binding, dict):
        return None
    value = str(binding.get("path") or "").strip()
    if not value:
        return None
    try:
        path = absolute_path(value)
    except (OSError, RuntimeError):
        return None
    return path if path.is_dir() else None


def open_project(root: str | Path) -> dict:
    """Validate and open a project, relocating paths after folder moves."""
    root_path = absolute_path(root)
    payload = load_project(root_path)
    resolve_project_paths(root_path)
    relocate_project_paths(root_path)
    return payload


def is_path_within(path: str | Path, root: str | Path) -> bool:
    try:
        path_path = absolute_path(path)
        root_path = absolute_path(root)
        return os.path.commonpath(
            [os.path.normcase(str(path_path)), os.path.normcase(str(root_path))]
        ) == os.path.normcase(str(root_path))
    except (OSError, ValueError):
        return False


def vector_path(
    root: str | Path,
    value: str | Path | None,
) -> Path | None:
    if value is None:
        return None
    text = str(value).strip()
    if not text:
        return None
    path = Path(text).expanduser()
    if not path.is_absolute():
        path = absolute_path(root) / path
    return path


def store_vector_path(
    root: str | Path,
    source: str | Path | None,
    *,
    copy_into_input: bool = False,
    role: str | None = None,
) -> str | None:
    if source is None:
        return None
    text = str(source).strip()
    if not text:
        return None
    root_path = absolute_path(root)
    source_path = Path(text).expanduser()
    if not source_path.is_absolute():
        source_path = absolute_path(root_path / source_path)
    else:
        source_path = absolute_path(source_path)
    input_dir = resolve_project_paths(root_path).input_dir
    if (
        copy_into_input
        and source_path.exists()
        and not is_path_within(source_path, input_dir)
    ):
        input_dir.mkdir(parents=True, exist_ok=True)
        destination = input_dir / source_path.name
        if destination.exists() and destination.resolve() != source_path:
            try:
                identical = filecmp.cmp(
                    source_path,
                    destination,
                    shallow=False,
                )
            except OSError:
                identical = False
            if identical:
                source_path = destination.resolve()
            else:
                suffix = f"_{role}" if role else "_copy"
                destination = (
                    input_dir
                    / f"{source_path.stem}{suffix}{source_path.suffix}"
                )
        if destination.exists() and destination.resolve() == source_path:
            return destination.relative_to(root_path).as_posix()
        if source_path.suffix.lower() == ".shp":
            sidecars = sorted(
                path
                for path in source_path.parent.glob(
                    f"{source_path.stem}.*"
                )
                if path.is_file()
            )
            for sidecar in sidecars:
                sidecar_suffix = sidecar.name[len(source_path.stem):]
                target_file = destination.with_name(
                    destination.stem + sidecar_suffix
                )
                shutil.copy2(sidecar, target_file)
        else:
            shutil.copy2(source_path, destination)
        source_path = destination.resolve()
    if is_path_within(source_path, root_path):
        try:
            return source_path.relative_to(root_path).as_posix()
        except ValueError:
            pass
    return str(source_path)


def set_project_vectors(
    root: str | Path,
    *,
    river_path: str | Path | None | object = _UNSET,
    admin_boundary_path: str | Path | None | object = _UNSET,
    copy_into_input: bool = False,
) -> dict:
    root_path = absolute_path(root)
    payload = load_project(root_path)
    vectors = payload.get("vectors")
    if not isinstance(vectors, dict):
        vectors = {"river": None, "admin_boundary": None}
    if river_path is not _UNSET:
        vectors["river"] = store_vector_path(
            root_path,
            river_path,
            copy_into_input=copy_into_input,
            role="river",
        )
    if admin_boundary_path is not _UNSET:
        vectors["admin_boundary"] = store_vector_path(
            root_path,
            admin_boundary_path,
            copy_into_input=copy_into_input,
            role="admin_boundary",
        )
    payload["vectors"] = vectors
    return save_project(root_path, payload)


def update_project(
    root: str | Path,
    *,
    name: str | None = None,
    qgis_project_saved_at: str | None | object = _UNSET,
) -> dict:
    root_path = absolute_path(root)
    payload = load_project(root_path)
    if name is not None and str(name).strip():
        payload["name"] = str(name).strip()
    if qgis_project_saved_at is not _UNSET:
        payload["qgis_project_saved_at"] = qgis_project_saved_at
    return save_project(root_path, payload)


def find_enclosing_project_root(path: str | Path) -> Path | None:
    candidate = absolute_path(path)
    for current in (candidate, *candidate.parents):
        if (current / PROJECT_FILENAME).is_file():
            return current
    return None


def _replace_root_in_string(
    value: Any,
    mappings: list[tuple[Path, Path]],
) -> Any:
    if not isinstance(value, str) or not value:
        return value
    suffix = ""
    base = value
    if "|" in value:
        possible_base, possible_suffix = value.split("|", 1)
        if Path(possible_base).is_absolute():
            base = possible_base
            suffix = "|" + possible_suffix
    if not Path(base).is_absolute():
        return value
    normalized_base = os.path.normcase(str(Path(base)))
    for old_root, new_root in mappings:
        old_text = os.path.normcase(str(old_root)).rstrip("\\/")
        if normalized_base == old_text:
            return str(new_root) + suffix
        if normalized_base.startswith(old_text + os.sep) or normalized_base.startswith(
            old_text + "/"
        ):
            relative = base[len(old_text):].lstrip("\\/")
            return str(new_root / Path(relative)) + suffix
    return value


def _rewrite_json_value(value: Any, mappings: list[tuple[Path, Path]]) -> Any:
    if isinstance(value, str):
        return _replace_root_in_string(value, mappings)
    if isinstance(value, list):
        return [_rewrite_json_value(item, mappings) for item in value]
    if isinstance(value, dict):
        return {
            key: _rewrite_json_value(item, mappings)
            for key, item in value.items()
        }
    return value


def _write_rewritten_json(
    path: Path,
    mappings: list[tuple[Path, Path]],
) -> bool:
    if not path.is_file():
        return False
    payload = _read_json(path)
    if not payload:
        return False
    rewritten = _rewrite_json_value(payload, mappings)
    if rewritten == payload:
        return False
    _write_json(path, rewritten)
    return True


def relocate_project_paths(root: str | Path) -> dict:
    """Rewrite absolute paths inside a project copied or moved elsewhere."""
    root_path = absolute_path(root)
    payload = load_project(root_path)
    paths = resolve_project_paths(root_path)
    relocated_runs: list[str] = []
    dataset_manifest = paths.data_dir / "dataset_manifest.json"
    if dataset_manifest.is_file():
        dataset = _read_json(dataset_manifest)
        old_data = str(dataset.get("output_dir") or "").strip()
        if old_data and Path(old_data).is_absolute():
            old_data_path = absolute_path(old_data)
            if os.path.normcase(str(old_data_path)) != os.path.normcase(
                str(paths.data_dir)
            ):
                try:
                    old_root = old_data_path.parents[2]
                except IndexError:
                    old_root = None
                if old_root is not None:
                    dataset = _rewrite_json_value(
                        dataset,
                        [(old_root, root_path)],
                    )
                dataset["output_dir"] = str(paths.data_dir)
                _write_json(dataset_manifest, dataset)
    if not paths.output_dir.is_dir():
        return {"relocated_runs": relocated_runs, "count": 0}
    for manifest_path in paths.output_dir.glob(
        "*/workflow_manifest.json"
    ):
        run_dir = manifest_path.parent
        manifest = _read_json(manifest_path)
        candidates: list[Path] = []
        for value in (
            manifest.get("project_root"),
            manifest.get("output_root"),
            (manifest.get("config") or {}).get("output_root"),
        ):
            if not value or not Path(str(value)).is_absolute():
                continue
            old_output = Path(str(value))
            if value == manifest.get("project_root"):
                candidates.append(old_output)
            elif (
                old_output.name == run_dir.name
                and old_output.parent.name.lower() == "output"
            ):
                candidates.append(old_output.parent.parent)
        old_roots = [
            candidate
            for candidate in candidates
            if candidate.is_absolute()
            and os.path.normcase(str(candidate))
            != os.path.normcase(str(root_path))
        ]
        if not old_roots:
            continue
        mappings = [(old_root, root_path) for old_root in old_roots]
        for json_path in run_dir.rglob("*.json"):
            _write_rewritten_json(json_path, mappings)
        manifest = _read_json(manifest_path)
        config = manifest.get("config")
        if isinstance(config, dict):
            config["data_dir"] = str(paths.data_dir)
            config["output_root"] = str(run_dir)
        manifest["output_root"] = str(run_dir)
        manifest["project_root"] = str(root_path)
        manifest["project_id"] = payload.get("project_id")
        _write_json(manifest_path, manifest)
        relocated_runs.append(str(run_dir))
    return {
        "relocated_runs": relocated_runs,
        "count": len(relocated_runs),
    }


def project_info(root: str | Path) -> dict:
    root_path = absolute_path(root)
    payload = load_project(root_path)
    paths = resolve_project_paths(root_path)
    vectors = payload.get("vectors") if isinstance(payload.get("vectors"), dict) else {}
    return {
        "root": str(root_path),
        "name": str(payload.get("name") or root_path.name),
        "project_id": payload.get("project_id"),
        "data_dir": str(paths.data_dir),
        "output_dir": str(paths.output_dir),
        "input_dir": str(paths.input_dir),
        "logs_dir": str(paths.logs_dir),
        "state_db": str(paths.state_db),
        "qgis_project": str(paths.qgis_project),
        "qgis_project_exists": paths.qgis_project.is_file(),
        "qgis_project_saved_at": payload.get("qgis_project_saved_at"),
        "river_path": str(vector_path(root_path, vectors.get("river")))
        if vectors.get("river")
        else None,
        "admin_boundary_path": str(
            vector_path(root_path, vectors.get("admin_boundary"))
        )
        if vectors.get("admin_boundary")
        else None,
        "payload": payload,
    }
