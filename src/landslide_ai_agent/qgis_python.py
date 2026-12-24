from __future__ import annotations

import ast
from datetime import datetime


MAX_CODE_LENGTH = 30_000
MAX_TIMEOUT_SECONDS = 120

ALLOWED_IMPORT_ROOTS = {
    "collections",
    "copy",
    "datetime",
    "itertools",
    "json",
    "math",
    "numpy",
    "pandas",
    "processing",
    "qgis",
    "re",
    "statistics",
}

BLOCKED_CALL_NAMES = {
    "__import__",
    "breakpoint",
    "compile",
    "eval",
    "exec",
    "exit",
    "help",
    "input",
    "open",
    "quit",
}

BLOCKED_ATTRIBUTE_CALLS = {
    "rmdir",
    "rmtree",
    "unlink",
}


def validate_qgis_python_code(
    code: str,
    max_length: int = MAX_CODE_LENGTH,
) -> None:
    """Validate generated PyQGIS code before it reaches QGIS.

    The policy keeps the QGIS tool focused on QGIS APIs. Host command
    execution, networking, dynamic code loading, and filesystem deletion
    remain unavailable through this wrapper.
    """
    if not isinstance(code, str) or not code.strip():
        raise ValueError("QGIS Python 代码不能为空")
    if len(code) > max_length:
        raise ValueError(
            f"QGIS Python 代码过长：{len(code)} > {max_length} 字符"
        )
    try:
        tree = ast.parse(code, filename="<deepseek_qgis_python>")
    except SyntaxError as error:
        raise ValueError(
            f"QGIS Python 代码语法错误：第 {error.lineno} 行 "
            f"{error.msg}"
        ) from error

    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            for alias in node.names:
                _validate_import(alias.name)
        elif isinstance(node, ast.ImportFrom):
            if node.level:
                raise ValueError("不允许使用相对导入")
            _validate_import(node.module or "")
        elif isinstance(node, ast.Name):
            if node.id in BLOCKED_CALL_NAMES:
                raise ValueError(
                    f"禁止调用动态或宿主函数：{node.id}"
                )
        elif isinstance(node, ast.Call):
            if (
                isinstance(node.func, ast.Name)
                and node.func.id in {"getattr", "setattr", "delattr"}
                and len(node.args) >= 2
                and isinstance(node.args[1], ast.Constant)
                and isinstance(node.args[1].value, str)
                and node.args[1].value.startswith("__")
            ):
                raise ValueError("禁止通过反射访问双下划线属性")
        elif isinstance(node, ast.Attribute):
            if node.attr.startswith("__"):
                raise ValueError(
                    f"禁止访问双下划线属性：{node.attr}"
                )
            if (
                isinstance(node.ctx, ast.Load)
                and node.attr in BLOCKED_ATTRIBUTE_CALLS
            ):
                raise ValueError(
                    f"禁止调用文件删除方法：{node.attr}"
                )


def _validate_import(module_name: str) -> None:
    root = module_name.split(".", 1)[0]
    if root not in ALLOWED_IMPORT_ROOTS:
        allowed = ", ".join(sorted(ALLOWED_IMPORT_ROOTS))
        raise ValueError(
            f"禁止导入模块 {module_name!r}。"
            f"允许的顶层模块：{allowed}"
        )


async def execute_qgis_python(
    session,
    code: str,
    purpose: str,
    timeout: int = 30,
) -> dict:
    """Execute reviewed PyQGIS code inside the connected QGIS process."""
    validate_qgis_python_code(code)
    purpose = str(purpose or "").strip()
    if not purpose:
        raise ValueError("必须说明生成并执行这段 QGIS Python 代码的用途")
    timeout = int(timeout)
    if timeout < 1 or timeout > MAX_TIMEOUT_SECONDS:
        raise ValueError(
            f"timeout 必须位于 1–{MAX_TIMEOUT_SECONDS} 秒"
        )

    from .mapping import _call_mcp_json

    timestamp = datetime.now().strftime("%Y%m%d_%H%M%S")
    checkpoint = await _call_mcp_json(
        session,
        "create_checkpoint",
        {
            "name": f"before_deepseek_qgis_python_{timestamp}",
        },
    )
    execution = await _call_mcp_json(
        session,
        "execute_code",
        {
            "code": code,
            "timeout": timeout,
        },
    )
    return {
        "status": "success",
        "purpose": purpose,
        "code_chars": len(code),
        "timeout_seconds": timeout,
        "checkpoint": checkpoint,
        "execution": execution,
        "note": (
            "代码已在 QGIS 自带的 Python 环境中执行。"
            "执行前已创建检查点，但 QGIS 工程不会自动保存。"
        ),
    }
