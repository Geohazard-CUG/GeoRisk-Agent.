from __future__ import annotations

import json
from pathlib import Path


AUDITED_PROCESSING_TOOLS = {
    "execute_processing",
    "execute_processing_batch",
}

FAILURE_MARKERS = (
    "traceback",
    "error code",
    "错误代码",
    "exception",
    "processing error",
)

FILE_SUFFIXES = {
    ".bmp",
    ".csv",
    ".geojson",
    ".gpkg",
    ".img",
    ".jpeg",
    ".jpg",
    ".json",
    ".nc",
    ".pdf",
    ".png",
    ".qml",
    ".shp",
    ".tif",
    ".tiff",
    ".vrt",
}


def _declared_file_outputs(value) -> list[str]:
    """Collect absolute, file-like output paths from an MCP result."""
    outputs: list[str] = []
    if isinstance(value, dict):
        for child in value.values():
            outputs.extend(_declared_file_outputs(child))
    elif isinstance(value, (list, tuple)):
        for child in value:
            outputs.extend(_declared_file_outputs(child))
    elif isinstance(value, str):
        candidate = value.split("|", 1)[0]
        if (
            "://" not in candidate
            and Path(candidate).is_absolute()
            and Path(candidate).suffix.lower() in FILE_SUFFIXES
        ):
            outputs.append(candidate)
    return outputs


def _warning_text(warnings) -> str:
    if not warnings:
        return ""
    if isinstance(warnings, str):
        return warnings
    return "\n".join(str(item) for item in warnings)


def _audit_result_record(record: dict) -> list[str]:
    issues: list[str] = []
    output_value = record.get("result")
    outputs = _declared_file_outputs(output_value)
    missing = [path for path in outputs if not Path(path).exists()]
    if missing:
        issues.append(
            "声明的输出文件不存在：" + ", ".join(missing)
        )

    warnings = record.get("warnings") or []
    warning_count = int(record.get("warning_count") or 0)
    warning_text = _warning_text(warnings).lower()
    if any(marker in warning_text for marker in FAILURE_MARKERS):
        issues.append(
            f"工具报告了 {warning_count or len(warnings)} 条失败警告"
        )
    elif warnings and not issues:
        issues.append(
            f"工具返回了 {warning_count or len(warnings)} 条未归类警告"
        )
    return issues


def audit_processing_result(
    tool_name: str,
    tool_text: str,
    reported_error: bool = False,
) -> tuple[str, list[str]]:
    """Return corrected processing output and audit issues.

    QGIS MCP 0.15.2 can mark a Processing run as successful when its output
    parent directory does not exist. The output path is then skipped by the
    plugin's existence check, even though the underlying process returned 1.
    """
    if tool_name not in AUDITED_PROCESSING_TOOLS:
        return tool_text, []
    if reported_error:
        return tool_text, []

    try:
        payload = json.loads(tool_text)
    except (TypeError, json.JSONDecodeError):
        return tool_text, []
    if not isinstance(payload, dict):
        return tool_text, []

    all_issues: list[str] = []
    records = payload.get("results")
    if isinstance(records, list):
        has_errors = False
        has_warnings = False
        for index, record in enumerate(records):
            if not isinstance(record, dict):
                continue
            issues = _audit_result_record(record)
            if not issues:
                continue
            labels = [f"batch[{index}]: {item}" for item in issues]
            all_issues.extend(labels)
            is_error = any(
                "不存在" in item or "失败警告" in item
                for item in issues
            )
            record["reported_status"] = record.get("status")
            record["status"] = "error" if is_error else "warning"
            record["audit"] = {
                "source": "agent-client-side",
                "issues": issues,
            }
            has_errors = has_errors or is_error
            has_warnings = True
        if all_issues:
            payload["reported_status"] = payload.get("status")
            payload["status"] = "error" if has_errors else "warning"
            payload["audit"] = {
                "source": "agent-client-side",
                "issues": all_issues,
            }
    else:
        issues = _audit_result_record(payload)
        if issues:
            all_issues.extend(issues)
            payload["reported_status"] = payload.get("status", "success")
            payload["status"] = (
                "error"
                if any(
                    "不存在" in item or "失败警告" in item
                    for item in issues
                )
                else "warning"
            )
            payload["audit"] = {
                "source": "agent-client-side",
                "issues": issues,
            }

    if not all_issues:
        return tool_text, []

    audited = json.dumps(payload, ensure_ascii=False, indent=2)
    status = payload.get("status", "warning").upper()
    return (
        f"本地结果审计判定为 {status}。不要把这批操作描述为成功。\n"
        f"{audited}",
        all_issues,
    )

