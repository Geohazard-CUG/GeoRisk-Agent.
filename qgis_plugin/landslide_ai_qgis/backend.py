from __future__ import annotations

import json
import math
import os
import shutil
import socket
import subprocess
import sys
from datetime import datetime
from pathlib import Path
from urllib.parse import urlparse
from urllib.request import Request, urlopen


GREEN_TO_RED_COLORS = (
    "#1A9850",
    "#91CF60",
    "#FFFFBF",
    "#FC8D59",
    "#D73027",
)
LOW_TO_HIGH_CUMULATIVE_FRACTIONS = (0.15, 0.55, 0.80, 0.95)
TIANDITU_LAYERS = {
    "vec": ("vec", "cva"),
    "img": ("img", "cia"),
}


def _hex_to_rgb(color: str) -> tuple[int, int, int]:
    value = color.lstrip("#")
    if len(value) != 6:
        raise ValueError(f"颜色必须为 #RRGGBB 格式：{color}")
    try:
        return tuple(
            int(value[index : index + 2], 16)
            for index in (0, 2, 4)
        )
    except ValueError as error:
        raise ValueError(f"颜色必须为 #RRGGBB 格式：{color}") from error


def green_to_red_palette(class_count: int = 5) -> list[str]:
    """Return a low-risk-to-high-risk green/yellow/red palette."""
    if class_count < 2:
        raise ValueError("分级数必须至少为 2")
    if class_count == 5:
        return list(GREEN_TO_RED_COLORS)

    anchors = [
        _hex_to_rgb(GREEN_TO_RED_COLORS[0]),
        _hex_to_rgb(GREEN_TO_RED_COLORS[2]),
        _hex_to_rgb(GREEN_TO_RED_COLORS[-1]),
    ]
    palette = []
    for index in range(class_count):
        position = index / (class_count - 1) * 2.0
        segment = min(int(position), 1)
        fraction = position - segment
        start = anchors[segment]
        end = anchors[segment + 1]
        rgb = tuple(
            round(start[channel] + (end[channel] - start[channel]) * fraction)
            for channel in range(3)
        )
        palette.append("#" + "".join(f"{value:02X}" for value in rgb))
    return palette


def quantile_breaks(
    values: list[float],
    class_count: int = 5,
) -> list[float]:
    """Compute class breaks using the configured area proportions."""
    finite = sorted(
        float(value) for value in values if math.isfinite(float(value))
    )
    if len(finite) < class_count:
        raise ValueError(
            f"有效像元数 {len(finite)} 少于分级数 {class_count}"
        )
    if class_count == 5:
        quantiles = LOW_TO_HIGH_CUMULATIVE_FRACTIONS
    else:
        quantiles = tuple(
            index / class_count for index in range(1, class_count)
        )
    breaks = [
        finite[
            min(
                len(finite) - 1,
                max(0, round(position * (len(finite) - 1))),
            )
        ]
        for position in quantiles
    ]
    if any(
        left >= right
        for left, right in zip(breaks, breaks[1:])
    ):
        raise ValueError("当前栅格值过于集中，无法生成五级分位断点")
    return breaks


def validate_fixed_thresholds(
    values: list[float] | tuple[float, ...],
) -> tuple[float, ...]:
    """Validate four probability thresholds used by fixed classification."""
    try:
        thresholds = tuple(float(value) for value in values)
    except (TypeError, ValueError) as error:
        raise ValueError("阈值必须是数字") from error
    if len(thresholds) != 4:
        raise ValueError("固定分级必须提供 4 个阈值")
    if not all(math.isfinite(value) for value in thresholds):
        raise ValueError("阈值必须是有限数字")
    if not all(0.0 <= value <= 1.0 for value in thresholds):
        raise ValueError("概率阈值必须位于 0–1")
    if any(
        left >= right
        for left, right in zip(thresholds, thresholds[1:])
    ):
        raise ValueError("4 个阈值必须严格递增")
    return thresholds


def find_project_root(start: Path | None = None) -> Path | None:
    """Find the 滑坡风险评价智能体 checkout containing the backend files."""
    current = (start or Path(__file__)).resolve()
    candidates = [current, *current.parents]
    for candidate in candidates:
        if (
            (candidate / "agent.py").is_file()
            and (candidate / "pyproject.toml").is_file()
            and (candidate / "src" / "landslide_ai_agent").is_dir()
        ):
            return candidate
    return None


def interpreter_for_project(project_root: Path) -> Path:
    scripts_dir = "Scripts" if os.name == "nt" else "bin"
    executable = "python.exe" if os.name == "nt" else "python"
    return project_root / ".venv" / scripts_dir / executable


def validate_backend(project_root: Path, interpreter: Path) -> list[str]:
    """Validate the application/checkout directory and its interpreter."""
    problems: list[str] = []
    if not project_root.is_dir():
        problems.append(f"程序目录不存在：{project_root}")
        return problems
    if not (project_root / "agent.py").is_file():
        problems.append(f"未找到后台入口：{project_root / 'agent.py'}")
    if not interpreter.is_file():
        problems.append(
            "未找到虚拟环境解释器："
            f"{interpreter}。请先在项目目录运行 uv sync。"
        )
    if not (project_root / ".env").is_file():
        problems.append(
            f"未找到环境配置文件：{project_root / '.env'}"
        )
    return problems


def scan_data_folder_in_application(
    application_root: str | Path,
    interpreter: str | Path,
    source_dir: str | Path,
    *,
    mapping_path: str | Path | None = None,
    timeout: float = 30.0,
) -> dict:
    """Scan with the application interpreter so embedded QGIS reads .xls."""

    root = Path(application_root).expanduser().resolve()
    python = Path(interpreter).expanduser().resolve()
    source = Path(source_dir).expanduser().resolve()
    if not root.is_dir():
        raise FileNotFoundError(f"应用目录不存在：{root}")
    if not python.is_file():
        raise FileNotFoundError(f"Python 解释器不存在：{python}")
    if not source.is_dir():
        raise FileNotFoundError(f"数据文件夹不存在：{source}")
    mapping = (
        Path(mapping_path).expanduser().resolve()
        if mapping_path is not None and str(mapping_path).strip()
        else None
    )
    if mapping is not None and not mapping.is_file():
        raise FileNotFoundError(f"Excel 因子映射文件不存在：{mapping}")
    script = """
import json
import sys
from pathlib import Path

application_root = Path(sys.argv[1]).resolve()
source_dir = Path(sys.argv[2]).resolve()
mapping_path = Path(sys.argv[3]).resolve() if len(sys.argv) > 3 else None
sys.path.insert(0, str(application_root))
sys.path.insert(0, str(application_root / "src"))
from landslide_ai_agent.preprocessing_catalog import scan_data_folder

payload = scan_data_folder(source_dir, mapping_path=mapping_path)
print("@@LANDSLIDE_SCAN@@" + json.dumps(
    payload, ensure_ascii=False, default=str
))
"""
    environment = dict(os.environ)
    environment["PYTHONIOENCODING"] = "utf-8"
    environment["PYTHONDONTWRITEBYTECODE"] = "1"
    completed = subprocess.run(
        [
            str(python),
            "-c",
            script,
            str(root),
            str(source),
            *([str(mapping)] if mapping is not None else []),
        ],
        cwd=str(root),
        env=environment,
        capture_output=True,
        text=True,
        encoding="utf-8",
        errors="replace",
        timeout=max(1.0, float(timeout)),
        check=False,
        creationflags=(
            subprocess.CREATE_NO_WINDOW if os.name == "nt" else 0
        ),
    )
    marker = "@@LANDSLIDE_SCAN@@"
    for line in reversed(completed.stdout.splitlines()):
        if not line.startswith(marker):
            continue
        try:
            result = json.loads(line[len(marker) :])
        except json.JSONDecodeError as error:
            raise RuntimeError("扫描结果不是有效 JSON") from error
        if not isinstance(result, dict):
            raise RuntimeError("扫描结果格式无效")
        return result
    detail = " ".join(
        (completed.stderr or completed.stdout or "").split()
    )
    raise RuntimeError(
        "应用解释器扫描失败"
        + (f"：{detail[:300]}" if detail else "")
    )


def prepare_factor_mapping_in_application(
    application_root: str | Path,
    interpreter: str | Path,
    source_dir: str | Path,
    mapping_path: str | Path,
    *,
    template_path: str | Path | None = None,
    overwrite: bool = False,
    timeout: float = 60.0,
) -> dict:
    """Generate or reload a project mapping workbook with QGIS/raster support."""

    root = Path(application_root).expanduser().resolve()
    python = Path(interpreter).expanduser().resolve()
    source = Path(source_dir).expanduser().resolve()
    mapping = Path(mapping_path).expanduser().resolve()
    if not root.is_dir():
        raise FileNotFoundError(f"应用目录不存在：{root}")
    if not python.is_file():
        raise FileNotFoundError(f"Python 解释器不存在：{python}")
    if not source.is_dir():
        raise FileNotFoundError(f"数据文件夹不存在：{source}")
    if mapping.suffix.casefold() != ".xlsx":
        raise ValueError("项目因子映射表必须是 .xlsx 文件")
    template = (
        Path(template_path).expanduser().resolve()
        if template_path is not None and str(template_path).strip()
        else None
    )
    if template is not None and not template.is_file():
        raise FileNotFoundError(f"所选 Excel 映射表不存在：{template}")
    script = """
import json
import sys
from pathlib import Path

application_root = Path(sys.argv[1]).resolve()
source_dir = Path(sys.argv[2]).resolve()
mapping_path = Path(sys.argv[3]).resolve()
template_arg = sys.argv[4].strip() if len(sys.argv) > 4 else ""
template_path = Path(template_arg).resolve() if template_arg else None
overwrite = len(sys.argv) > 5 and sys.argv[5] == "1"
sys.path.insert(0, str(application_root))
sys.path.insert(0, str(application_root / "src"))
from landslide_ai_agent.preprocessing_catalog import (
    ensure_factor_mapping_workbook,
)

payload = ensure_factor_mapping_workbook(
    source_dir,
    mapping_path,
    template_path=template_path,
    overwrite=overwrite,
)
print("@@LANDSLIDE_PREPARE@@" + json.dumps(
    payload, ensure_ascii=False, default=str
))
"""
    environment = dict(os.environ)
    environment["PYTHONIOENCODING"] = "utf-8"
    environment["PYTHONDONTWRITEBYTECODE"] = "1"
    completed = subprocess.run(
        [
            str(python),
            "-c",
            script,
            str(root),
            str(source),
            str(mapping),
            str(template) if template is not None else "",
            "1" if overwrite else "0",
        ],
        cwd=str(root),
        env=environment,
        capture_output=True,
        text=True,
        encoding="utf-8",
        errors="replace",
        timeout=max(1.0, float(timeout)),
        check=False,
        creationflags=(
            subprocess.CREATE_NO_WINDOW if os.name == "nt" else 0
        ),
    )
    marker = "@@LANDSLIDE_PREPARE@@"
    for line in reversed(completed.stdout.splitlines()):
        if not line.startswith(marker):
            continue
        try:
            result = json.loads(line[len(marker) :])
        except json.JSONDecodeError as error:
            raise RuntimeError("映射表准备结果不是有效 JSON") from error
        if not isinstance(result, dict):
            raise RuntimeError("映射表准备结果格式无效")
        return result
    detail = " ".join(
        (completed.stderr or completed.stdout or "").split()
    )
    raise RuntimeError(
        "应用解释器生成或读取映射表失败"
        + (f"：{detail[:300]}" if detail else "")
    )


DEFAULT_GEOPAPER_KNOWLEDGE_URL = "http://127.0.0.1:5000"
GEOPAPER_SERVICE_NAME = "geopaper-knowledge"
_LOOPBACK_HOSTS = {"127.0.0.1", "localhost", "::1"}


def geopaper_interpreter(root: Path | str) -> Path:
    """Return the isolated interpreter used by the geopaper checkout."""
    base = Path(root)
    scripts_dir = "Scripts" if os.name == "nt" else "bin"
    executable = "python.exe" if os.name == "nt" else "python"
    return base / ".venv" / scripts_dir / executable


def _geopaper_root_ready(root: Path) -> bool:
    return (
        (root / "main.py").is_file()
        and (root / "src" / "ui" / "web.py").is_file()
        and geopaper_interpreter(root).is_file()
    )


def resolve_geopaper_root(
    application_root: Path | str | None = None,
    base_environ=None,
) -> Path | None:
    """Locate the geopaper checkout without importing its Python modules."""
    environment = base_environ if base_environ is not None else os.environ
    configured = str(environment.get("GEOPAPER_ROOT") or "").strip()
    if configured:
        candidate = Path(configured).expanduser()
        try:
            candidate = candidate.resolve()
        except OSError:
            return None
        return candidate if _geopaper_root_ready(candidate) else None

    candidates: list[Path] = []
    if application_root:
        app_root = Path(application_root).expanduser()
        candidates.extend(
            [
                app_root.parent / "geopaper",
                app_root.parent.parent / "geopaper",
            ]
        )
    candidates.append(Path("D:/geopaper"))
    try:
        candidates.append(Path.home() / "geopaper")
    except RuntimeError:
        pass

    seen: set[str] = set()
    for candidate in candidates:
        try:
            resolved = candidate.resolve()
        except OSError:
            continue
        key = str(resolved).casefold()
        if key in seen:
            continue
        seen.add(key)
        if _geopaper_root_ready(resolved):
            return resolved
    return None


def geopaper_knowledge_url(base_environ=None) -> str:
    """Return the configured loopback URL for the geopaper service."""
    environment = base_environ if base_environ is not None else os.environ
    value = str(
        environment.get("GEOPAPER_KNOWLEDGE_URL")
        or DEFAULT_GEOPAPER_KNOWLEDGE_URL
    ).strip().rstrip("/")
    parsed = urlparse(value)
    if (
        parsed.scheme not in {"http", "https"}
        or not parsed.hostname
        or parsed.hostname.casefold() not in _LOOPBACK_HOSTS
    ):
        return DEFAULT_GEOPAPER_KNOWLEDGE_URL
    return value


def read_dotenv_value(path: Path | str, key: str) -> str | None:
    """Read one key from an assistant .env file without importing dotenv."""
    target = Path(path)
    if not target.is_file():
        return None
    try:
        lines = target.read_text(encoding="utf-8-sig").splitlines()
    except OSError:
        return None
    for line in lines:
        stripped = line.strip()
        if (
            not stripped
            or stripped.startswith("#")
            or "=" not in stripped
        ):
            continue
        name, value = stripped.split("=", 1)
        if name.strip() != key:
            continue
        value = value.strip().strip('"').strip("'")
        return value or None
    return None


def geopaper_url_port(base_url: str, default: int = 5000) -> int:
    try:
        parsed = urlparse(base_url)
        return int(parsed.port or default)
    except (TypeError, ValueError):
        return default


def choose_geopaper_port(preferred: int = 5000) -> int:
    """Prefer the configured port and fall back to an ephemeral loopback port."""
    if 0 < int(preferred) < 65536:
        with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as sock:
            try:
                sock.bind(("127.0.0.1", int(preferred)))
            except OSError:
                pass
            else:
                return int(preferred)
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as sock:
        sock.bind(("127.0.0.1", 0))
        return int(sock.getsockname()[1])


def is_geopaper_service_ready(
    base_url: str,
    timeout: float = 0.5,
) -> bool:
    """Check whether the URL is served by this geopaper knowledge service."""
    if not base_url:
        return False
    request = Request(
        f"{base_url.rstrip('/')}/api/knowledge/health",
        headers={"Accept": "application/json"},
    )
    try:
        with urlopen(request, timeout=timeout) as response:
            payload = json.loads(
                response.read().decode("utf-8", errors="replace")
            )
    except (OSError, ValueError):
        return False
    return (
        isinstance(payload, dict)
        and str(payload.get("status") or "").casefold() == "ok"
        and payload.get("service") == GEOPAPER_SERVICE_NAME
    )


def geopaper_service_environment(base_environ) -> dict[str, str]:
    """Build an isolated environment for the geopaper Flask subprocess."""
    environment = clean_venv_environment(base_environ)
    environment["PYTHONUNBUFFERED"] = "1"
    environment["PYTHONIOENCODING"] = "utf-8"
    environment["PYTHONUTF8"] = "1"
    return environment


_QGIS_PYTHON_ENV_VARIABLES = (
    "PYTHONHOME",
    "PYTHONPATH",
    "PYTHONEXECUTABLE",
    "PYTHONSTARTUP",
    "VIRTUAL_ENV",
)


def clean_venv_environment(base_environ) -> dict[str, str]:
    """Copy QGIS environment without overrides that hide the project venv."""
    blocked = {name.upper() for name in _QGIS_PYTHON_ENV_VARIABLES}
    cleaned: dict[str, str] = {}
    for key, value in dict(base_environ).items():
        key_text = str(key)
        if not key_text or key_text.upper() in blocked:
            continue
        cleaned[key_text] = str(value)
    return cleaned


def agent_process_environment(
    base_environ,
    project_root: Path,
    uvx_path: Path | str | None = None,
    active_project: Path | str | None = None,
    knowledge_url: str | None = None,
) -> dict[str, str]:
    """Build the environment for the QGIS dock's agent subprocess.

    ``project_root`` is the application/checkout directory. The selected
    research project is passed separately and is also bound through argv.
    """
    environment = clean_venv_environment(base_environ)
    environment["PYTHONUNBUFFERED"] = "1"
    environment["PYTHONIOENCODING"] = "utf-8"
    runtime_temp = Path(project_root) / ".runtime" / "mcp-temp"
    runtime_temp.mkdir(parents=True, exist_ok=True)
    for variable in ("TEMP", "TMP", "TMPDIR"):
        environment[variable] = str(runtime_temp)
    if uvx_path is not None:
        environment["UVX_PATH"] = str(uvx_path)
    if active_project is not None:
        environment["LANDSLIDE_PROJECT_DIR"] = str(
            Path(active_project).expanduser().resolve()
        )
    if knowledge_url:
        environment["GEOPAPER_KNOWLEDGE_URL"] = str(knowledge_url).rstrip("/")
    return environment


def report_process_environment(
    base_environ,
    project_root: Path,
) -> dict[str, str]:
    """Build the environment for report/brief generator subprocesses."""
    environment = clean_venv_environment(base_environ)
    environment["PYTHONUNBUFFERED"] = "1"
    environment["PYTHONIOENCODING"] = "utf-8"
    source_dir = Path(project_root) / "src"
    if source_dir.is_dir():
        existing = environment.get("PYTHONPATH", "")
        parts = [part for part in existing.split(os.pathsep) if part]
        if str(source_dir) not in parts:
            parts.insert(0, str(source_dir))
        environment["PYTHONPATH"] = os.pathsep.join(parts)
    return environment


def find_uvx() -> Path | None:
    """Resolve uvx even when QGIS starts with a minimal PATH."""
    configured = os.getenv("UVX_PATH")
    if configured and Path(configured).is_file():
        return Path(configured).resolve()

    found = shutil.which("uvx")
    if found:
        return Path(found).resolve()

    candidates = [
        Path(sys.executable).resolve().parent / "uvx.exe",
        Path(sys.executable).resolve().parent / "uvx",
    ]
    conda_prefix = os.getenv("CONDA_PREFIX")
    if conda_prefix:
        candidates.extend(
            [
                Path(conda_prefix) / "Scripts" / "uvx.exe",
                Path(conda_prefix) / "bin" / "uvx",
            ]
        )
    for home in _user_home_candidates():
        candidates.extend(
            [
                home / ".local" / "bin" / "uvx.exe",
                home / ".local" / "bin" / "uvx",
            ]
        )

    if os.name == "nt":
        candidates.extend(_windows_path_uvx_candidates())

    for candidate in candidates:
        if candidate.is_file():
            return candidate.resolve()
    return None


def _user_home_candidates() -> list[Path]:
    candidates = []
    for variable in ("USERPROFILE", "HOME"):
        value = os.getenv(variable)
        if value and value != "~":
            candidates.append(Path(value))
    drive = os.getenv("HOMEDRIVE")
    home_path = os.getenv("HOMEPATH")
    if drive and home_path:
        candidates.append(Path(f"{drive}{home_path}"))
    local_app_data = os.getenv("LOCALAPPDATA")
    if local_app_data:
        local_path = Path(local_app_data)
        if local_path.parent.name == "AppData":
            candidates.append(local_path.parent.parent)
    try:
        candidates.append(Path.home())
    except RuntimeError:
        pass
    return candidates


def _windows_path_uvx_candidates() -> list[Path]:
    try:
        import winreg
    except ImportError:
        return []

    candidates: list[Path] = []
    locations = (
        (winreg.HKEY_CURRENT_USER, r"Environment"),
        (
            winreg.HKEY_LOCAL_MACHINE,
            r"SYSTEM\CurrentControlSet\Control\Session Manager\Environment",
        ),
    )
    for hive, key_path in locations:
        try:
            with winreg.OpenKey(hive, key_path) as key:
                value, _ = winreg.QueryValueEx(key, "Path")
        except OSError:
            continue
        expanded = winreg.ExpandEnvironmentStrings(value)
        for entry in expanded.split(os.pathsep):
            entry = entry.strip()
            if entry:
                candidates.append(Path(entry) / "uvx.exe")
    return candidates


def _load_state_db(project_root: Path | None = None):
    """Import the shared SQLite state module used by plugin and agent."""
    try:
        from landslide_ai_agent import state_db

        return state_db
    except Exception:
        pass
    roots: list[Path] = []
    if project_root is not None:
        roots.append(Path(project_root))
    try:
        found = find_project_root(Path(__file__))
    except Exception:
        found = None
    if found is not None:
        roots.append(found)
    for root in roots:
        src = root / "src"
        state_file = src / "landslide_ai_agent" / "state_db.py"
        if not state_file.is_file():
            continue
        src_text = str(src)
        if src_text not in sys.path:
            sys.path.insert(0, src_text)
        try:
            from landslide_ai_agent import state_db

            return state_db
        except Exception:
            continue
    return None


def _load_project_module(reference: Path | None = None):
    """Import project helpers from the application source tree."""
    try:
        from landslide_ai_agent import project

        return project
    except Exception:
        pass
    root = find_project_root(Path(__file__))
    if root is not None:
        src = root / "src"
        if str(src) not in sys.path:
            sys.path.insert(0, str(src))
        try:
            from landslide_ai_agent import project

            return project
        except Exception:
            return None
    return None


def project_summary(project_dir: str | Path) -> dict | None:
    """Return project paths/state summary, or None for a non-project folder."""
    module = _load_project_module()
    if module is None:
        return None
    root = Path(project_dir).expanduser()
    if not (root / module.PROJECT_FILENAME).is_file():
        return None
    try:
        module.open_project(root)
        info = module.project_info(root)
        store = _state_store(root)
        area = store.current_area_with_run() if store is not None else None
        info["area"] = area
        return info
    except Exception:
        return None


def recent_research_projects(limit: int = 12) -> list[dict]:
    module = _load_project_module()
    if module is None:
        return []
    removed = {
        os.path.normcase(str(Path(value).resolve()))
        for value in module.removed_projects()
    }
    return [
        item
        for item in module.recent_projects(limit=limit)
        if os.path.normcase(
            str(Path(str(item.get("root") or "")).resolve())
        )
        not in removed
    ]


def default_research_projects_dir() -> Path:
    module = _load_project_module()
    if module is not None:
        return module.default_projects_dir()
    return find_project_root(Path(__file__)).parent / "Projects"


def list_research_projects(
    parent_dir: str | Path,
    *,
    include_removed: bool = False,
) -> list[dict]:
    module = _load_project_module()
    if module is None:
        return []
    projects = module.list_projects(parent_dir)
    if include_removed:
        return projects
    removed = {
        os.path.normcase(str(Path(value).resolve()))
        for value in module.removed_projects()
    }
    return [
        item
        for item in projects
        if os.path.normcase(
            str(Path(str(item.get("root") or "")).resolve())
        )
        not in removed
    ]


def remove_research_project(project_dir: str | Path) -> list[str]:
    """Remove a project from visible lists while keeping its files intact."""
    module = _load_project_module()
    if module is None:
        raise RuntimeError("无法加载项目模块")
    return module.remove_recent_project(project_dir)


def open_research_project(project_dir: str | Path) -> dict | None:
    module = _load_project_module()
    if module is None:
        return None
    root = Path(project_dir).expanduser().resolve()
    try:
        module.open_project(root)
        module.record_recent_project(root)
    except Exception:
        return None
    return project_summary(root)


_WINDOWS_RESERVED_NAMES = {
    "CON",
    "PRN",
    "AUX",
    "NUL",
    *(f"COM{index}" for index in range(1, 10)),
    *(f"LPT{index}" for index in range(1, 10)),
}


def validate_project_name(name: str) -> str | None:
    value = str(name).strip()
    if not value:
        return "项目名称不能为空。"
    if any(character in value for character in '<>:"/\\|?*'):
        return "项目名称不能包含 Windows 路径禁用字符。"
    if value in {".", ".."} or value.endswith("."):
        return "项目名称不能以句点结尾。"
    if value.split(".", 1)[0].upper() in _WINDOWS_RESERVED_NAMES:
        return "项目名称不能使用 Windows 保留设备名。"
    return None


def create_research_project(
    parent_dir: str | Path,
    name: str,
    *,
    copy_data_from: str | Path | None = None,
    source_dataset_dir: str | Path | None = None,
    river_path: str | Path | None = None,
    admin_boundary_path: str | Path | None = None,
) -> dict:
    """Create a blank/copied self-contained research project."""
    module = _load_project_module()
    if module is None:
        raise RuntimeError("无法加载项目模块")
    project_name = str(name).strip()
    name_error = validate_project_name(project_name)
    if name_error:
        raise ValueError(name_error)
    parent = Path(parent_dir).expanduser().resolve()
    target = parent / project_name
    module.create_project(
        target,
        project_name,
        copy_from_data_dir=copy_data_from,
        source_dataset_dir=source_dataset_dir,
    )
    if river_path or admin_boundary_path:
        module.set_project_vectors(
            target,
            river_path=river_path,
            admin_boundary_path=admin_boundary_path,
            copy_into_input=True,
        )
    store = _state_store(target)
    if store is None:
        raise RuntimeError("研究项目已创建，但状态库初始化失败")
    module.record_recent_project(target)
    summary = project_summary(target)
    if summary is None:
        raise RuntimeError("研究项目已创建，但无法读取项目信息")
    summary["created"] = True
    return summary


def mark_qgis_project_saved(project_dir: str | Path) -> dict | None:
    module = _load_project_module()
    if module is None:
        return None
    root = Path(project_dir).expanduser().resolve()
    try:
        return module.update_project(
            root,
            qgis_project_saved_at=module.utc_now(),
        )
    except Exception:
        return None


def _state_store(project_root: Path, *, bootstrap: bool = True):
    root = Path(project_root)
    if not root.is_dir():
        return None
    module = _load_state_db(root)
    if module is None:
        return None
    try:
        store = module.StateStore(root)
        if bootstrap:
            store.ensure_bootstrapped(
                default_data_dir=module.default_data_dir_for(root),
                default_output_root=module.default_output_root_for(root),
            )
        return store
    except Exception:
        return None


def _manifest_is_completed(output_root: Path) -> bool:
    manifest = Path(output_root) / "workflow_manifest.json"
    if not manifest.is_file():
        return False
    try:
        payload = json.loads(manifest.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError):
        return False
    return payload.get("status") == "completed"


def current_research_area(project_root: Path) -> dict | None:
    """Return the current research area and its latest completed run."""
    store = _state_store(Path(project_root))
    if store is None:
        return None
    try:
        return store.current_area_with_run()
    except Exception:
        return None


def list_research_areas(project_root: Path) -> list[dict]:
    store = _state_store(Path(project_root))
    if store is None:
        return []
    areas = []
    try:
        for area in store.list_areas():
            item = dict(area)
            run = store.latest_run_for_area(
                area["id"],
                completed_only=True,
            )
            item["latest_run"] = run
            item["output_root"] = run["output_root"] if run else None
            areas.append(item)
    except Exception:
        return []
    return areas


def set_current_research_area(
    project_root: Path,
    identifier,
) -> dict | None:
    store = _state_store(Path(project_root))
    if store is None:
        return None
    try:
        store.set_current_area(identifier)
    except Exception:
        return None
    return current_research_area(project_root)


def register_research_area(
    project_root: Path,
    data_dir: str | Path,
    *,
    name: str | None = None,
    river_path: str | Path | None = None,
    admin_boundary_path: str | Path | None = None,
    make_current: bool = False,
) -> dict | None:
    root = Path(project_root)
    module = _load_state_db(root)
    if module is None or not root.is_dir():
        return None
    kwargs = {}
    if river_path:
        kwargs["river_path"] = river_path
    if admin_boundary_path:
        kwargs["admin_boundary_path"] = admin_boundary_path
    try:
        area = module.register_prepared_area(
            root,
            data_dir,
            name=name,
            make_current=make_current,
            **kwargs,
        )
    except Exception:
        return None
    return area


def configure_research_area(
    project_root: Path,
    area_id,
    *,
    river_path: str | Path | None = None,
    admin_boundary_path: str | Path | None = None,
) -> dict | None:
    """Set (or clear with None/empty) the river and admin layers of an area."""
    root = Path(project_root)
    project_module = _load_project_module()
    if project_module is None or not project_module.is_project_root(root):
        return None
    try:
        payload = project_module.set_project_vectors(
            root,
            river_path=(str(river_path) if river_path else None),
            admin_boundary_path=(
                str(admin_boundary_path)
                if admin_boundary_path
                else None
            ),
            copy_into_input=True,
        )
        store = _state_store(root)
        if store is None:
            return None
        area = (
            store.get_area(area_id)
            if area_id is not None
            else store.get_current_area()
        )
        if area is None:
            return None
        vectors = payload.get("vectors")
        if not isinstance(vectors, dict):
            vectors = {}
        return store.update_area_paths(
            area["id"],
            river_path=project_module.vector_path(
                root,
                vectors.get("river"),
            ),
            admin_boundary_path=project_module.vector_path(
                root,
                vectors.get("admin_boundary"),
            ),
        )
    except Exception:
        return None


def register_workflow_output(
    project_root: Path,
    output_root: str | Path,
    *,
    data_dir: str | Path | None = None,
    model_name: str | None = None,
    classification_method: str | None = None,
    status: str | None = None,
    make_current: bool = True,
) -> dict | None:
    root = Path(project_root)
    module = _load_state_db(root)
    if module is None or not root.is_dir():
        return None
    try:
        return module.register_workflow_output(
            root,
            output_root,
            data_dir=data_dir,
            model_name=model_name,
            classification_method=classification_method,
            status=status,
            make_current=make_current,
        )
    except Exception:
        return None


def output_paths(project_root: Path) -> tuple[Path, Path]:
    root = Path(project_root)
    store = _state_store(root)
    module = _load_state_db(root)
    if store is None or module is None:
        raise FileNotFoundError(f"不是研究项目目录：{root}")
    area = store.get_current_area()
    if area is None:
        raise RuntimeError("研究项目状态库中没有可用研究区")
    run = store.latest_run_for_area(
        area["id"],
        completed_only=True,
    )
    if run:
        output_root = Path(run["output_root"])
    else:
        output_root = (
            module.expected_output_root_for_area(root, area)
            or module.default_output_root_for(root)
        )
    prediction_dir = output_root / "prediction"
    return (
        prediction_dir / "susceptibility_probability.tif",
        prediction_dir / "susceptibility_class.tif",
    )


def latest_workflow_root(project_root: Path) -> Path | None:
    """Return the current area's newest completed workflow directory."""
    root = Path(project_root)
    store = _state_store(root)
    if store is None:
        return None
    try:
        area = store.get_current_area()
        if area is None:
            return None
        run = store.latest_run_for_area(
            area["id"],
            completed_only=True,
        )
    except Exception:
        return None
    if not run:
        return None
    output_root = Path(run["output_root"])
    return output_root if _manifest_is_completed(output_root) else None


def _format_run_timestamp(value) -> str:
    text = str(value or "").strip()
    if not text:
        return ""
    try:
        moment = datetime.fromisoformat(text.replace("Z", "+00:00"))
        if moment.tzinfo is not None:
            moment = moment.astimezone()
        return moment.strftime("%Y-%m-%d %H:%M")
    except ValueError:
        return ""


def list_completed_workflow_runs(project_root: Path) -> list[dict]:
    """List viewable completed predictions for the current research area."""
    root = Path(project_root)
    store = _state_store(root)
    if store is None:
        return []
    try:
        area = store.get_current_area()
        if area is None:
            return []
        stored_runs = store.list_runs_for_area(
            area["id"],
            completed_only=True,
        )
    except Exception:
        return []

    model_labels = {
        "random_forest": "随机森林",
        "logistic_regression": "逻辑回归",
    }
    method_labels = {
        "fixed": "固定阈值",
        "quantile": "分位数",
    }
    results = []
    for run in stored_runs:
        output_root = Path(str(run.get("output_root") or ""))
        if not _manifest_is_completed(output_root):
            continue
        prediction_dir = output_root / "prediction"
        probability_path = (
            prediction_dir / "susceptibility_probability.tif"
        )
        class_path = prediction_dir / "susceptibility_class.tif"
        if not probability_path.is_file() and not class_path.is_file():
            continue
        item = dict(run)
        item["output_root"] = str(output_root)
        item["probability_path"] = str(probability_path)
        item["class_path"] = str(class_path)
        timestamp = _format_run_timestamp(
            run.get("completed_at") or run.get("updated_at")
        )
        folder_name = output_root.name or str(output_root)
        parts = [
            f"{folder_name}（最新）" if not results else folder_name
        ]
        if timestamp:
            parts.append(timestamp)
        model_label = model_labels.get(
            str(run.get("model_name") or "").strip()
        )
        method_label = method_labels.get(
            str(run.get("classification_method") or "").strip()
        )
        if model_label:
            parts.append(model_label)
        if method_label:
            parts.append(method_label)
        item["display_label"] = " · ".join(parts)
        item["is_latest"] = not results
        results.append(item)
    return results


def river_vector(project_root: Path) -> tuple[Path | None, str]:
    """Resolve the current project's configured river vector."""
    root = Path(project_root)
    store = _state_store(root)
    module = _load_state_db(root)
    if store is not None and module is not None:
        try:
            area = store.get_current_area()
            return module.resolve_river_path(root, area, store=store)
        except Exception:
            pass
    return (
        None,
        "尚未打开有效研究项目或项目未配置水系矢量。",
    )


def admin_boundary_path(project_root: Path) -> Path | None:
    root = Path(project_root)
    store = _state_store(root)
    module = _load_state_db(root)
    if store is not None and module is not None:
        try:
            area = store.get_current_area()
            if area is None:
                return None
            return module.resolved_admin_boundary(root, area)
        except Exception:
            return None
    return None

