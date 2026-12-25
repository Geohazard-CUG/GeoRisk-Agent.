from __future__ import annotations

import os
import re
from pathlib import Path


_NEW_DATA_INTENT = re.compile(
    r"(?is)(?:"
    r"作为(?:一个)?(?:新的|新)?(?:研究项目|新研究区|新项目|研究区)"
    r".{0,8}(?:工程数据集|研究区数据|数据源|数据输入|数据|输入)?"
    r"|(?:新建|创建|建立)(?:一个)?(?:新的|新)?"
    r"(?:研究项目|新研究区|新项目).{0,16}"
    r"(?:作为|使用).{0,8}(?:数据源|工程数据集|数据输入)"
    r"|(?:新研究区|新项目|研究项目).{0,12}"
    r"(?:工程数据集|数据源|数据输入).{0,8}(?:输入|使用)"
    r")"
)


def _desktop_directories() -> list[Path]:
    home = Path.home()
    candidates = [
        home / "Desktop",
        home / "桌面",
        Path(os.path.expandvars(r"%USERPROFILE%\Desktop")),
        Path(os.path.expandvars(r"%USERPROFILE%\OneDrive\Desktop")),
    ]
    output = []
    seen = set()
    for candidate in candidates:
        try:
            resolved = candidate.expanduser().resolve()
        except OSError:
            continue
        key = os.path.normcase(str(resolved))
        if key not in seen:
            seen.add(key)
            output.append(resolved)
    return output


def _looks_like_path(value: str) -> bool:
    return bool(
        re.match(r"(?i)^(?:[a-z]:[\\/]|~[\\/]|\.\.?[\\/]|\\\\)", value)
    )


def _existing_path(value: str) -> Path | None:
    text = os.path.expandvars(value.strip().strip("\"'“”‘’「」"))
    candidates = []
    path = Path(text).expanduser()
    if path.is_absolute():
        candidates.append(path)
    else:
        candidates.append(Path.cwd() / path)
        candidates.extend(desktop / path for desktop in _desktop_directories())
    for candidate in candidates:
        try:
            resolved = candidate.resolve()
        except OSError:
            continue
        if resolved.is_dir():
            return resolved
    return None


def _path_candidates(text: str) -> list[str]:
    candidates: list[str] = []

    for pattern in (
        r'"([^"\r\n]+)"',
        r"“([^”\r\n]+)”",
        r"'([^'\r\n]+)'",
        r"「([^」\r\n]+)」",
    ):
        candidates.extend(re.findall(pattern, text))

    candidates.extend(
        match.strip()
        for match in re.findall(
            r"(?i)(?<![A-Za-z0-9])[A-Z]:[\\/][^\"\r\n<>|]+?"
            r"(?=\s*[，,。；;]?\s*(?:作为|当作|并|然后|输入|$))",
            text,
        )
    )

    desktop_match = re.search(
        r"(?:桌面(?:上|里|中)?|Desktop\s*(?:上|里|中)?)"
        r"(?:的|里的|中的)?[“\"'「]?([^“”\"'「」\r\n]+?)"
        r"[”\"'」]?(?=\s*[，,。；;]?\s*(?:作为|当作|并|然后|输入|$))",
        text,
        flags=re.IGNORECASE,
    )
    if desktop_match:
        raw = desktop_match.group(1).strip(" ，。；,.;")
        candidates.append(raw)
        for suffix in ("这个文件夹", "该文件夹", "文件夹", "目录"):
            if raw.endswith(suffix) and len(raw) > len(suffix):
                stripped = raw[: -len(suffix)].rstrip(" 的")
                if stripped:
                    candidates.append(stripped)

    binding_match = re.search(
        r"把(.+?)作为.{0,8}(?:新研究区|新项目|工程数据集|数据)",
        text,
        flags=re.IGNORECASE,
    )
    if binding_match:
        candidates.append(
            binding_match.group(1).strip(" ，。；,.;\"'“”")
        )

    output: list[str] = []
    seen: set[str] = set()
    for value in candidates:
        cleaned = value.strip(" ，。；,.;")
        if not cleaned:
            continue
        key = cleaned.casefold()
        if key not in seen:
            seen.add(key)
            output.append(cleaned)
    return output


def parse_new_project_source_request(text: str) -> dict | None:
    """Recognize only explicit 'folder as new project data' requests."""

    clean = " ".join(str(text or "").split())
    if not clean or not _NEW_DATA_INTENT.search(clean):
        return None
    candidates = _path_candidates(clean)
    resolved = None
    for candidate in candidates:
        resolved = _existing_path(candidate)
        if resolved is not None:
            break
    requested = candidates[0] if candidates else ""
    if resolved is None:
        return {
            "matched": True,
            "source_dir": None,
            "requested": requested,
            "suggested_name": "",
            "error": (
                "没有找到明确且存在的工程数据文件夹。"
                "请使用完整路径，例如：把 D:\\数据\\三峡库区 作为新研究区数据输入。"
            ),
        }
    name_match = re.search(
        r"(?:项目名称|项目名|命名为|取名)(?:为|是|叫)?"
        r"[“\"'「]?([^，。；,.;“”\"'「」\r\n]+)",
        clean,
    )
    suggested_name = (
        name_match.group(1).strip()
        if name_match
        else resolved.name
    )
    return {
        "matched": True,
        "source_dir": str(resolved),
        "requested": requested,
        "suggested_name": suggested_name,
        "error": "",
    }
