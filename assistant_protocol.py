from __future__ import annotations

import hashlib
import json
import re
import sys
import threading
from datetime import datetime
from pathlib import Path
from typing import Any, TextIO
from urllib.parse import urljoin, urlparse

from landslide_ai_agent import project as project_meta


EVENT_PREFIX = "@@AI_EVENT@@"
EVENT_TYPES = {
    "session_start",
    "request",
    "plan",
    "tool_start",
    "confirm_required",
    "confirm_result",
    "tool_end",
    "artifact",
    "stdout",
    "stderr",
    "exception",
    "task_end",
    "session_end",
}
STATUS_VALUES = {
    "running",
    "waiting_confirmation",
    "success",
    "partial",
    "failed",
    "cancelled",
    "skipped",
    "none",
}
_SENSITIVE_KEY = re.compile(
    r"(api[_-]?key|token|password|secret|authorization)",
    re.IGNORECASE,
)
_MAX_LOG_BYTES = 10 * 1024 * 1024
_MAX_PAYLOAD_BYTES = 16 * 1024
_MAX_LOG_FILES = 5
_LOOPBACK_HOSTS = {"127.0.0.1", "localhost", "::1"}


def _now() -> str:
    return datetime.now().astimezone().isoformat(timespec="milliseconds")


def _redact(value: Any, key: str = "") -> Any:
    if _SENSITIVE_KEY.search(key):
        return "***"
    if isinstance(value, dict):
        return {
            str(item_key): _redact(item_value, str(item_key))
            for item_key, item_value in value.items()
        }
    if isinstance(value, (list, tuple)):
        return [_redact(item) for item in value]
    if isinstance(value, str):
        redacted = re.sub(
            r"\bsk-[A-Za-z0-9_-]{8,}\b",
            "sk-***",
            value,
        )
        redacted = re.sub(
            r"(?i)(bearer\s+)[^\s\"']+",
            r"\1***",
            redacted,
        )
        return re.sub(
            r"(?i)((?:api[_-]?key|token|password|secret)"
            r"\s*[=:]\s*)[^\s,;\"']+",
            r"\1***",
            redacted,
        )
    return value


def _json_text(value: Any) -> str:
    return json.dumps(
        value,
        ensure_ascii=False,
        separators=(",", ":"),
        default=str,
    )


class EventLogger:
    """Write one JSON event per physical line and mirror it to the UI."""

    def __init__(
        self,
        project_root: Path,
        event_stream: TextIO | None = None,
        session_id: str | None = None,
    ):
        self.project_root = Path(project_root).resolve()
        self.log_dir = project_meta.resolve_project_paths(
            self.project_root
        ).logs_dir
        self.payload_dir = self.log_dir / "payloads"
        self.log_path = self.log_dir / "log.txt"
        self.event_stream = event_stream
        self.session_id = session_id or datetime.now().strftime(
            "S%Y%m%d-%H%M%S"
        )
        self.task_id: str | None = None
        self._seq = 0
        self._lock = threading.Lock()
        self.log_dir.mkdir(parents=True, exist_ok=True)

    def begin_task(self, task_id: str) -> None:
        self.task_id = task_id

    def end_task(self) -> None:
        self.task_id = None

    def emit(
        self,
        event: str,
        *,
        status: str = "none",
        stage: str | None = None,
        name: str | None = None,
        duration_ms: int | None = None,
        message: str = "",
        data: dict[str, Any] | None = None,
        artifacts: list[dict[str, Any]] | None = None,
        error: dict[str, Any] | None = None,
        task_id: str | None = None,
    ) -> dict[str, Any]:
        if event not in EVENT_TYPES:
            raise ValueError(f"不支持的事件类型：{event}")
        if status not in STATUS_VALUES:
            raise ValueError(f"不支持的状态：{status}")

        with self._lock:
            self._seq += 1
            normalized_artifacts = []
            for item in artifacts or []:
                artifact = dict(item)
                path = artifact.get("path")
                if path:
                    artifact["exists"] = Path(path).is_file()
                normalized_artifacts.append(_redact(artifact))
            normalized_data = _redact(data or {})
            record: dict[str, Any] = {
                "ts": _now(),
                "seq": self._seq,
                "session_id": self.session_id,
                "task_id": task_id or self.task_id,
                "event": event,
                "stage": stage,
                "status": status,
                "name": name,
                "duration_ms": duration_ms,
                "message": " ".join(str(message).splitlines())[:200],
                "data": normalized_data,
                "artifacts": normalized_artifacts,
                "error": _redact(error),
            }
            self._externalize_large_data(record)
            line = _json_text(record)
            self._rotate_if_needed(len(line.encode("utf-8")) + 1)
            with self.log_path.open("a", encoding="utf-8", newline="\n") as file:
                file.write(line + "\n")
                file.flush()
            if self.event_stream is not None:
                self.event_stream.write(f"{EVENT_PREFIX}{line}\n")
                self.event_stream.flush()
            return record

    def _externalize_large_data(self, record: dict[str, Any]) -> None:
        payload = _json_text(record["data"]).encode("utf-8")
        if len(payload) <= _MAX_PAYLOAD_BYTES:
            return
        folder = (
            self.payload_dir
            / (record["task_id"] or "session")
        )
        folder.mkdir(parents=True, exist_ok=True)
        path = folder / f"{record['seq']:06d}.json"
        path.write_bytes(payload)
        record["data"] = {
            "payload_ref": str(path),
            "payload_bytes": len(payload),
            "payload_sha256": hashlib.sha256(payload).hexdigest(),
        }

    def _rotate_if_needed(self, incoming_bytes: int) -> None:
        try:
            if self.log_path.stat().st_size + incoming_bytes <= _MAX_LOG_BYTES:
                return
        except FileNotFoundError:
            return
        for index in range(_MAX_LOG_FILES - 1, 0, -1):
            source = (
                self.log_path
                if index == 1
                else self.log_path.with_name(f"log.{index - 1}.txt")
            )
            target = self.log_path.with_name(f"log.{index}.txt")
            if source.exists():
                target.unlink(missing_ok=True)
                source.replace(target)


class CapturedTextStream:
    """Capture ordinary print/stderr output without polluting UI events."""

    def __init__(self, logger: EventLogger, event: str):
        self.logger = logger
        self.event = event
        self._buffer = ""
        self.encoding = "utf-8"
        self.errors = "replace"

    def write(self, text: str) -> int:
        if not text:
            return 0
        self._buffer += text
        while "\n" in self._buffer:
            line, self._buffer = self._buffer.split("\n", 1)
            self._emit(line)
        return len(text)

    def flush(self) -> None:
        if self._buffer:
            self._emit(self._buffer)
            self._buffer = ""

    def isatty(self) -> bool:
        return False

    @property
    def closed(self) -> bool:
        return False

    def fileno(self) -> int:
        raise OSError("captured stream has no file descriptor")

    def _emit(self, line: str) -> None:
        line = line.rstrip("\r")
        if not line.strip():
            return
        try:
            self.logger.emit(
                self.event,
                status="running",
                name=self.event,
                message=line,
                data={"raw": line},
            )
        except Exception:
            pass


class TeeCapturedTextStream(CapturedTextStream):
    """Log ordinary output while preserving the interactive terminal."""

    def __init__(
        self,
        logger: EventLogger,
        event: str,
        forwarded: TextIO,
    ):
        super().__init__(logger, event)
        self.forwarded = forwarded

    def write(self, text: str) -> int:
        super().write(text)
        self.forwarded.write(text)
        return len(text)

    def flush(self) -> None:
        super().flush()
        self.forwarded.flush()


def install_ui_logging(
    project_root: Path,
) -> tuple[EventLogger, TextIO, TextIO]:
    """Keep stdout for protocol events and capture all ordinary output."""
    logger = EventLogger(project_root, event_stream=sys.stdout)
    original_stdout = sys.stdout
    original_stderr = sys.stderr
    sys.stdout = CapturedTextStream(logger, "stdout")
    sys.stderr = CapturedTextStream(logger, "stderr")
    return logger, original_stdout, original_stderr


def install_terminal_logging(logger: EventLogger) -> None:
    original_stdout = sys.stdout
    original_stderr = sys.stderr
    sys.stdout = TeeCapturedTextStream(
        logger,
        "stdout",
        original_stdout,
    )
    sys.stderr = TeeCapturedTextStream(
        logger,
        "stderr",
        original_stderr,
    )


def _normalize_final_body(value, *, max_chars: int = 600) -> list[str]:
    if value is None:
        return []
    values = value if isinstance(value, (list, tuple)) else [value]
    paragraphs: list[str] = []
    for item in values:
        if not isinstance(item, (str, int, float)):
            continue
        text = str(item).replace("\r\n", "\n").replace("\r", "\n")
        for block in re.split(r"\n\s*\n+", text):
            cleaned = " ".join(block.split()).strip()
            if not cleaned:
                continue
            if len(cleaned) > max_chars:
                cleaned = cleaned[: max_chars - 1].rstrip() + "…"
            paragraphs.append(cleaned)
            if len(paragraphs) >= 3:
                return paragraphs
    return paragraphs


def _normalize_final_citations(value) -> list[dict]:
    if not isinstance(value, list):
        return []
    citations = []
    for item in value[:8]:
        if not isinstance(item, dict):
            continue
        citation = {}
        for key in (
            "citation_id",
            "source_type",
            "page_id",
            "page_title",
            "doc_id",
            "doc_title",
            "section",
            "chunk_ref",
            "label",
        ):
            text = " ".join(str(item.get(key) or "").split()).strip()
            if text:
                citation[key] = text[:160]
        version = item.get("page_version", item.get("version"))
        try:
            citation["page_version"] = max(1, int(version))
        except (TypeError, ValueError):
            pass
        if citation:
            citations.append(citation)
    return citations


def parse_final_payload(content: str | None) -> dict[str, Any]:
    """解析任务或知识回答，同时兼容原有 headline + notes 格式。"""

    text = str(content or "").strip()
    if not text:
        return {
            "mode": "task",
            "headline": "",
            "notes": [],
            "body": [],
            "citations": [],
        }
    try:
        payload = json.loads(text)
    except json.JSONDecodeError:
        payload = None
    if isinstance(payload, dict):
        headline = str(payload.get("headline") or "").strip()
        raw_notes = payload.get("notes") or []
        if not isinstance(raw_notes, list):
            raw_notes = [raw_notes]
        notes = [
            " ".join(str(item).splitlines()).strip()
            for item in raw_notes[:2]
            if str(item).strip()
        ]
        mode = (
            "knowledge"
            if str(payload.get("mode") or "").strip().casefold()
            == "knowledge"
            else "task"
        )
        return {
            "mode": mode,
            "headline": headline[:60],
            "notes": [item[:60] for item in notes],
            "body": (
                _normalize_final_body(payload.get("body"))
                if mode == "knowledge"
                else []
            ),
            "citations": (
                _normalize_final_citations(payload.get("citations"))
                if mode == "knowledge"
                else []
            ),
        }
    first_line = next(
        (line.strip() for line in text.splitlines() if line.strip()),
        "",
    )
    return {
        "mode": "task",
        "headline": first_line.lstrip("# ")[:60],
        "notes": [],
        "body": [],
        "citations": [],
    }


def parse_final_message(content: str | None) -> tuple[str, list[str]]:
    payload = parse_final_payload(content)
    return payload["headline"], payload["notes"]


def knowledge_citations_from_tool_output(
    tool_output: str,
) -> list[dict[str, Any]]:
    """从 search_knowledge 返回中提取可供界面核对的权威引用。"""

    try:
        payload = json.loads(tool_output)
    except (TypeError, json.JSONDecodeError):
        return []
    if not isinstance(payload, dict):
        return []
    if str(payload.get("status") or "").casefold() != "success":
        return []
    results = payload.get("results")
    if not isinstance(results, list):
        return []
    service = str(payload.get("service") or "").strip()
    citations: list[dict[str, Any]] = []
    seen: set[str] = set()
    for page in results:
        if not isinstance(page, dict):
            continue
        page_id = str(page.get("page_id") or "").strip()
        page_title = str(page.get("title") or "").strip()
        page_type = str(
            page.get("node_type") or page.get("type") or ""
        ).strip()
        page_table = _compact_table_meta(
            page.get("table"),
            fallback_caption=page_title,
        )
        try:
            page_version = max(1, int(page.get("version") or 1))
        except (TypeError, ValueError):
            page_version = 1
        for item in page.get("citations") or []:
            if not isinstance(item, dict):
                continue
            citation = dict(item)
            citation.setdefault("page_id", page_id)
            citation.setdefault("page_title", page_title)
            citation["page_version"] = int(
                citation.get("page_version") or page_version
            )
            if page_type:
                citation.setdefault("node_type", page_type)
            if page_table is not None:
                citation.setdefault("table", page_table)
            doc_id = str(citation.get("doc_id") or "").strip()
            chunk_ref = str(citation.get("chunk_ref") or "").strip()
            citation_id = str(
                citation.get("citation_id")
                or (f"{doc_id}#{chunk_ref}" if doc_id and chunk_ref else "")
            ).strip()
            if not citation_id or citation_id in seen:
                continue
            citation["citation_id"] = citation_id
            citation["evidence_url"] = _service_absolute_url(
                citation.get("evidence_url"),
                service,
            )
            evidence_api_url = _service_absolute_url(
                citation.get("evidence_path"),
                service,
            )
            if evidence_api_url:
                citation["evidence_api_url"] = evidence_api_url
            else:
                citation.pop("evidence_api_url", None)
            citations.append(citation)
            seen.add(citation_id)
            if len(citations) >= 12:
                return citations
    return citations


def web_citations_from_tool_output(
    tool_output: str,
) -> list[dict[str, Any]]:
    """Convert Tavily results into references the model may cite."""

    try:
        payload = json.loads(tool_output)
    except (TypeError, json.JSONDecodeError):
        return []
    if not isinstance(payload, dict):
        return []
    if str(payload.get("status") or "").casefold() != "success":
        return []
    results = payload.get("results")
    if not isinstance(results, list):
        return []
    citations: list[dict[str, Any]] = []
    seen: set[str] = set()
    for index, item in enumerate(results):
        if not isinstance(item, dict):
            continue
        url = str(item.get("url") or "").strip()
        parsed = urlparse(url)
        if parsed.scheme not in {"http", "https"} or not parsed.hostname:
            continue
        citation_id = "web:" + hashlib.sha1(
            url.encode("utf-8")
        ).hexdigest()[:16]
        if citation_id in seen:
            continue
        seen.add(citation_id)
        title = " ".join(
            str(item.get("title") or parsed.hostname).split()
        ).strip()
        content = " ".join(
            str(item.get("content") or "").split()
        ).strip()
        citation = {
            "citation_id": citation_id,
            "source_type": "web",
            "page_id": citation_id,
            "page_title": title[:160] or parsed.hostname,
            "page_version": 1,
            "snippet": content[:420],
            "evidence_url": url,
            "label": f"网页 {index + 1}",
        }
        published_date = str(
            item.get("published_date") or ""
        ).strip()
        if published_date:
            citation["section"] = published_date[:80]
        citations.append(citation)
        if len(citations) >= 8:
            break
    return citations


def _loopback_http_url(value: Any) -> str:
    text = str(value or "").strip()
    if not text:
        return ""
    parsed = urlparse(text)
    if (
        parsed.scheme not in {"http", "https"}
        or not parsed.hostname
        or parsed.hostname.casefold() not in _LOOPBACK_HOSTS
    ):
        return ""
    return text


def _service_absolute_url(value: Any, service: str) -> str:
    text = str(value or "").strip()
    if not text:
        return ""
    direct = _loopback_http_url(text)
    if direct:
        return direct
    parsed = urlparse(text)
    if parsed.scheme:
        return ""
    base = _loopback_http_url(service)
    if not base:
        return ""
    return _loopback_http_url(
        urljoin(base.rstrip("/") + "/", text.lstrip("/"))
    )


def _compact_table_meta(value: Any, *, fallback_caption: str = "") -> dict | None:
    if not isinstance(value, dict):
        return None
    caption = " ".join(
        str(value.get("caption") or fallback_caption or "").split()
    ).strip()
    output: dict[str, Any] = {}
    if caption:
        output["caption"] = caption[:120]
    for key in ("row_count", "column_count"):
        try:
            number = int(value.get(key) or 0)
        except (TypeError, ValueError):
            number = 0
        if number > 0:
            output[key] = number
    return output or None


def merge_knowledge_citations(
    catalog: list[dict[str, Any]],
    tool_output: str,
) -> list[dict[str, Any]]:
    known = {
        str(item.get("citation_id") or "")
        for item in catalog
    }
    for item in knowledge_citations_from_tool_output(tool_output):
        citation_id = str(item.get("citation_id") or "")
        if citation_id and citation_id not in known:
            catalog.append(item)
            known.add(citation_id)
    return catalog


def merge_web_citations(
    catalog: list[dict[str, Any]],
    tool_output: str,
) -> list[dict[str, Any]]:
    known = {
        str(item.get("citation_id") or "")
        for item in catalog
    }
    for item in web_citations_from_tool_output(tool_output):
        citation_id = str(item.get("citation_id") or "")
        if citation_id and citation_id not in known:
            catalog.append(item)
            known.add(citation_id)
    return catalog


def resolve_knowledge_citations(
    reported: list[dict[str, Any]] | None,
    catalog: list[dict[str, Any]] | None,
    *,
    limit: int = 5,
) -> list[dict[str, Any]]:
    """只采用知识服务返回过的引用，防止模型编造来源。"""

    available = [
        item for item in (catalog or []) if isinstance(item, dict)
    ]
    if not available:
        return []
    selected: list[dict[str, Any]] = []
    seen: set[str] = set()

    def select(match: dict[str, Any]) -> None:
        citation_id = str(match.get("citation_id") or "")
        if not citation_id or citation_id in seen:
            return
        selected.append(match)
        seen.add(citation_id)

    for wanted in reported or []:
        if not isinstance(wanted, dict):
            continue
        wanted_id = str(wanted.get("citation_id") or "").strip()
        wanted_doc = str(wanted.get("doc_id") or "").strip()
        wanted_chunk = str(wanted.get("chunk_ref") or "").strip()
        wanted_page = str(wanted.get("page_id") or "").strip()
        matches = []
        for item in available:
            if wanted_id and item.get("citation_id") == wanted_id:
                matches.append(item)
            elif wanted_doc and item.get("doc_id") != wanted_doc:
                continue
            elif wanted_chunk and item.get("chunk_ref") != wanted_chunk:
                continue
            elif wanted_page and item.get("page_id") != wanted_page:
                continue
            elif wanted_doc or wanted_chunk or wanted_page:
                matches.append(item)
        for match in matches[:1]:
            select(match)
            break
        if len(selected) >= limit:
            break

    if not selected:
        for item in available[: min(3, limit)]:
            select(item)
    output = []
    for item in selected[:limit]:
        source_type = (
            "web"
            if str(item.get("source_type") or "").casefold() == "web"
            else "knowledge"
        )
        snippet = " ".join(
            str(item.get("snippet") or "").split()
        ).strip()
        if len(snippet) > 300:
            snippet = snippet[:299].rstrip() + "…"
        evidence_url = str(item.get("evidence_url") or "").strip()
        if source_type == "web":
            parsed_evidence = urlparse(evidence_url)
            safe_evidence_url = (
                evidence_url
                if parsed_evidence.scheme in {"http", "https"}
                and parsed_evidence.hostname
                else ""
            )
        else:
            safe_evidence_url = _loopback_http_url(evidence_url)
        citation = {
            "citation_id": str(item.get("citation_id") or ""),
            "page_id": str(item.get("page_id") or ""),
            "page_title": str(item.get("page_title") or "")[:120],
            "page_version": int(item.get("page_version") or 1),
            "doc_id": str(item.get("doc_id") or ""),
            "doc_title": str(item.get("doc_title") or "")[:120],
            "doc_type": str(item.get("doc_type") or ""),
            "section": str(item.get("section") or "")[:120],
            "chunk_ref": str(item.get("chunk_ref") or ""),
            "label": str(item.get("label") or "")[:80],
            "snippet": snippet,
            "evidence_url": safe_evidence_url,
        }
        if source_type == "web":
            citation["source_type"] = "web"
        evidence_api_url = _loopback_http_url(
            item.get("evidence_api_url")
            or item.get("evidence_path")
        )
        if evidence_api_url:
            citation["evidence_api_url"] = evidence_api_url
        node_type = str(item.get("node_type") or "").strip()[:40]
        if node_type:
            citation["node_type"] = node_type
        table = _compact_table_meta(
            item.get("table"),
            fallback_caption=citation["page_title"],
        )
        if table is not None:
            citation["table"] = table
        output.append(citation)
    return output


_ARTIFACT_KEY_LABELS = {
    "class_raster": "五级分类栅格",
    "probability_raster": "连续概率栅格",
    "model": "模型文件",
    "model_artifact": "模型文件",
    "evaluation_report": "评价摘要",
    "summary_json": "评价摘要",
    "metrics_csv": "评价指标表",
    "comparison_csv": "模型对比表",
    "comparison_html": "模型对比报告",
    "report": "评价报告",
    "report_path": "报告",
    "payload_path": "报告数据",
    "map_png": "专题图（PNG）",
    "map_pdf": "专题图（PDF）",
    "map_image": "专题图",
    "generated_figures": "统计图表",
    "figures": "统计图表",
    "feature_importance": "特征重要性表",
    "manifest": "成果清单",
    "metadata_json": "元数据",
    "landslide_point_statistics_csv": "灾害点统计表（CSV）",
    "landslide_point_statistics_json": "灾害点统计摘要（JSON）",
    "landslide_point_statistics_chart_png": "灾害点等级统计图（PNG）",
    "landslide_point_map_png": "灾害点叠加专题图（PNG）",
}
_IMAGE_SUFFIXES = {".png", ".jpg", ".jpeg", ".svg", ".bmp", ".webp"}
_RASTER_SUFFIXES = {".tif", ".tiff", ".img", ".vrt", ".jp2"}
_VECTOR_SUFFIXES = {
    ".shp",
    ".gpkg",
    ".geojson",
    ".kml",
    ".gml",
    ".tab",
}
_MODEL_SUFFIXES = {".joblib", ".pkl", ".pickle", ".pt", ".pth", ".onnx"}
_REPORT_SUFFIXES = {
    ".csv",
    ".docx",
    ".html",
    ".htm",
    ".json",
    ".md",
    ".pdf",
    ".txt",
    ".xlsx",
    ".xls",
}
_IGNORED_PATH_KEYS = {
    "admin_boundary",
    "admin_boundary_path",
    "data_dir",
    "directory",
    "dir",
    "grid_reference",
    "input",
    "input_path",
    "output_root",
    "project_path",
    "project_root",
    "river_path",
    "root",
    "source",
    "source_path",
    "style_path",
    "temp_dir",
    "template_path",
    "work_dir",
    "working_dir",
}
_RESULT_PATH_KEYS = {
    *_ARTIFACT_KEY_LABELS.keys(),
    "path",
    "output_path",
    "output_file",
    "output_layer",
    "result_path",
    "exported_path",
    "saved_path",
    "file_path",
    "figure_path",
    "chart_path",
    "image_path",
    "report_docx",
    "report_html",
    "report_json",
    "classification_area_csv",
    "area_statistics_csv",
    "class_tif",
    "probability_tif",
}


def _is_artifact_key(key: str) -> bool:
    normalized = key.casefold()
    if normalized in _IGNORED_PATH_KEYS:
        return False
    if any(
        word in normalized
        for word in (
            "input",
            "source",
            "directory",
            "data_dir",
            "work_dir",
            "template",
            "boundary",
            "river",
            "reference",
            "python",
            "executable",
            "interpreter",
            "plugin",
            "server",
            "runtime",
            "cache",
            "temp",
            "style",
        )
    ):
        return False
    if normalized in _RESULT_PATH_KEYS:
        return True
    if normalized.endswith(("_path", "_file")):
        return True
    return any(
        token in normalized
        for token in (
            "artifact",
            "chart",
            "csv",
            "document",
            "docx",
            "export",
            "figure",
            "html",
            "image",
            "json",
            "map_",
            "output",
            "pdf",
            "report",
            "result",
            "table",
        )
    )


def _artifact_kind(key: str, suffix: str) -> str:
    normalized = key.casefold()
    if suffix in _RASTER_SUFFIXES:
        return "raster"
    if suffix in _VECTOR_SUFFIXES:
        return "vector"
    if suffix in _MODEL_SUFFIXES or "model" in normalized:
        return "model"
    if suffix in _IMAGE_SUFFIXES and (
        normalized in {"map_png", "map_image"}
        or normalized.startswith("map_")
    ):
        return "map"
    if suffix in _IMAGE_SUFFIXES:
        return "chart"
    if normalized in {"map_pdf"}:
        return "map"
    if suffix in _REPORT_SUFFIXES:
        return "report"
    return "file"


def extract_artifacts(tool_output: str) -> list[dict[str, Any]]:
    """Extract user-facing result files from a structured tool response.

    Only concrete file paths are returned. Input/data directories and project
    roots are deliberately ignored so they do not masquerade as results.
    """

    try:
        payload = json.loads(tool_output)
    except (TypeError, json.JSONDecodeError):
        return []
    candidates: list[tuple[str, str]] = []

    def visit(value: Any, key: str = "") -> None:
        if isinstance(value, dict):
            for child_key, child_value in value.items():
                visit(child_value, str(child_key))
        elif isinstance(value, list):
            for child in value:
                visit(child, key)
        elif (
            isinstance(value, str)
            and key
            and _is_artifact_key(key)
            and "\n" not in value
        ):
            candidates.append((key, value.strip()))

    visit(payload)
    artifacts: list[dict[str, Any]] = []
    seen_paths: set[str] = set()
    for key, path_text in candidates:
        if (
            not path_text
            or "://" in path_text
            or "\x00" in path_text
        ):
            continue
        try:
            path = Path(path_text).expanduser()
            if not path.is_absolute():
                continue
            normalized_path = str(path.resolve())
            exists = path.is_file()
        except (OSError, RuntimeError, ValueError):
            continue
        dedupe_key = normalized_path.casefold()
        if dedupe_key in seen_paths:
            continue
        seen_paths.add(dedupe_key)
        suffix = path.suffix.lower()
        if not suffix:
            continue
        kind = _artifact_kind(key, suffix)
        label = _ARTIFACT_KEY_LABELS.get(key.casefold())
        if not label or key.casefold() in {"figures", "generated_figures"}:
            label = path.name
        artifacts.append(
            {
                "kind": kind,
                "path": normalized_path,
                "label": label,
                "exists": exists,
            }
        )
    return artifacts[:80]
