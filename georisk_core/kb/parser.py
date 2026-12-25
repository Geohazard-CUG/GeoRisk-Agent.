from __future__ import annotations

import html
import re
import shutil
import subprocess
import tempfile
from dataclasses import dataclass
from pathlib import Path
from typing import Iterable

import httpx
from docx import Document as DocxDocument
from pypdf import PdfReader

MAX_DOCUMENT_CHARS = 5_000_000
DEFAULT_CHUNK_CHARS = 2_000

DIRECT_TEXT_EXTS = {".txt", ".md", ".markdown", ".csv", ".json", ".yml", ".yaml", ".html", ".htm"}
LAYOUT_DOC_EXTS = {".pdf", ".docx"}
LEGACY_OFFICE_EXTS = {".doc", ".ppt"}


@dataclass
class ParsedChunk:
    page_no: int | None
    chunk_index: int
    heading: str
    text: str


@dataclass
class ParseResult:
    status: str  # ready | filename_only | failed
    chunks: list[ParsedChunk]
    page_count: int
    total_chars: int
    truncated: bool = False
    error_msg: str | None = None
    parser_used: str = "direct"


def _clean_html(raw: str) -> str:
    raw = re.sub(r"<(script|style)[^>]*>.*?</\1>", " ", raw, flags=re.I | re.S)
    raw = re.sub(r"<[^>]+>", "\n", raw)
    raw = html.unescape(raw)
    lines = [line.strip() for line in raw.splitlines() if line.strip()]
    return "\n".join(lines)


def _split_paragraphs_into_chunks(
    text: str,
    *,
    max_chars: int = DEFAULT_CHUNK_CHARS,
    page_no: int | None = None,
    start_index: int = 0,
) -> list[ParsedChunk]:
    chunks: list[ParsedChunk] = []
    current_heading = ""
    buf: list[str] = []
    buf_len = 0
    idx = start_index

    def flush() -> None:
        nonlocal buf, buf_len, idx
        if not buf:
            return
        body = "\n".join(buf).strip()
        if body:
            chunks.append(
                ParsedChunk(
                    page_no=page_no,
                    chunk_index=idx,
                    heading=current_heading,
                    text=body,
                )
            )
            idx += 1
        buf = []
        buf_len = 0

    for raw_line in text.splitlines():
        line = raw_line.strip()
        if not line:
            continue
        if re.match(r"^#{1,6}\s+", line) or re.match(r"^第[一二三四五六七八九十百0-9]+[章节条]", line):
            if buf_len > max_chars // 3:
                flush()
            current_heading = re.sub(r"^#{1,6}\s+", "", line)[:120]
        if buf_len + len(line) + 1 > max_chars and buf:
            flush()
        buf.append(line)
        buf_len += len(line) + 1
    flush()
    return chunks


def _try_docling_http(path: Path, docling_url: str) -> ParseResult | None:
    """Optional integration with an external Docling serve endpoint."""
    endpoint = docling_url.rstrip("/") + "/v1/convert/file"
    try:
        with path.open("rb") as fh:
            resp = httpx.post(
                endpoint,
                files={"files": (path.name, fh)},
                timeout=120.0,
            )
        if resp.status_code != 200:
            return None
        data = resp.json()
        md = (
            data.get("document", {}).get("md_content")
            or data.get("md_content")
            or ""
        )
        if not md.strip():
            return None
        truncated = len(md) > MAX_DOCUMENT_CHARS
        md = md[:MAX_DOCUMENT_CHARS]
        chunks = _split_paragraphs_into_chunks(md)
        return ParseResult(
            status="ready",
            chunks=chunks,
            page_count=max(1, len(chunks)),
            total_chars=len(md),
            truncated=truncated,
            parser_used="docling_http",
        )
    except Exception:
        return None


def _parse_pdf_local(path: Path) -> ParseResult:
    reader = PdfReader(str(path))
    chunks: list[ParsedChunk] = []
    total_chars = 0
    truncated = False
    chunk_idx = 0
    for page_num, page in enumerate(reader.pages, start=1):
        try:
            text = (page.extract_text() or "").strip()
        except Exception:
            text = ""
        if not text:
            continue
        remaining = MAX_DOCUMENT_CHARS - total_chars
        if remaining <= 0:
            truncated = True
            break
        if len(text) > remaining:
            text = text[:remaining]
            truncated = True
        first_line = next((ln.strip() for ln in text.splitlines() if ln.strip()), "")
        chunks.append(
            ParsedChunk(
                page_no=page_num,
                chunk_index=chunk_idx,
                heading=first_line[:120],
                text=text,
            )
        )
        chunk_idx += 1
        total_chars += len(text)
    if not chunks:
        return ParseResult(
            status="failed",
            chunks=[],
            page_count=len(reader.pages),
            total_chars=0,
            error_msg="未提取到文本（可能是纯扫描件 PDF；请配置 GEORISK_DOCLING_URL 开启 OCR 解析）",
            parser_used="pypdf",
        )
    return ParseResult(
        status="ready",
        chunks=chunks,
        page_count=len(reader.pages),
        total_chars=total_chars,
        truncated=truncated,
        parser_used="pypdf",
    )


def _iter_docx_blocks(doc: DocxDocument) -> Iterable[str]:
    from docx.oxml.table import CT_Tbl
    from docx.oxml.text.paragraph import CT_P
    from docx.table import Table
    from docx.text.paragraph import Paragraph

    for child in doc.element.body.iterchildren():
        if isinstance(child, CT_P):
            p = Paragraph(child, doc)
            text = p.text.strip()
            if not text:
                continue
            style_name = (p.style.name or "").lower() if p.style else ""
            if "heading" in style_name or "标题" in style_name:
                yield f"## {text}"
            else:
                yield text
        elif isinstance(child, CT_Tbl):
            tbl = Table(child, doc)
            rows = []
            for row in tbl.rows:
                cells = [c.text.replace("\n", " ").strip() for c in row.cells]
                if any(cells):
                    rows.append("| " + " | ".join(cells) + " |")
            if rows:
                yield "\n".join(rows)


def _parse_docx_local(path: Path) -> ParseResult:
    doc = DocxDocument(str(path))
    full_text = "\n".join(_iter_docx_blocks(doc))
    truncated = len(full_text) > MAX_DOCUMENT_CHARS
    full_text = full_text[:MAX_DOCUMENT_CHARS]
    chunks = _split_paragraphs_into_chunks(full_text, max_chars=DEFAULT_CHUNK_CHARS)
    return ParseResult(
        status="ready",
        chunks=chunks,
        page_count=max(1, len(chunks)),
        total_chars=len(full_text),
        truncated=truncated,
        parser_used="python-docx",
    )


def _convert_legacy_to_pdf(path: Path) -> Path | None:
    soffice = shutil.which("soffice") or shutil.which("libreoffice")
    if not soffice:
        return None
    tmp_dir = Path(tempfile.mkdtemp(prefix="georisk_lo_"))
    try:
        res = subprocess.run(
            [soffice, "--headless", "--convert-to", "pdf", "--outdir", str(tmp_dir), str(path)],
            capture_output=True,
            text=True,
            timeout=90,
        )
        if res.returncode != 0:
            return None
        pdfs = list(tmp_dir.glob("*.pdf"))
        return pdfs[0] if pdfs else None
    except Exception:
        return None


def parse_document(path: Path, *, docling_url: str | None = None) -> ParseResult:
    """Extract readable text and page/section structure from a document."""
    ext = path.suffix.lower()
    try:
        if ext in DIRECT_TEXT_EXTS:
            raw = path.read_text(encoding="utf-8", errors="replace")
            text = _clean_html(raw) if ext in {".html", ".htm"} else raw
            truncated = len(text) > MAX_DOCUMENT_CHARS
            text = text[:MAX_DOCUMENT_CHARS]
            chunks = _split_paragraphs_into_chunks(text, max_chars=DEFAULT_CHUNK_CHARS)
            return ParseResult(
                status="ready",
                chunks=chunks,
                page_count=max(1, len(chunks)),
                total_chars=len(text),
                truncated=truncated,
                parser_used="direct_text",
            )

        if ext in LAYOUT_DOC_EXTS:
            if docling_url:
                docling_res = _try_docling_http(path, docling_url)
                if docling_res is not None:
                    return docling_res
            if ext == ".pdf":
                return _parse_pdf_local(path)
            if ext == ".docx":
                return _parse_docx_local(path)

        if ext in LEGACY_OFFICE_EXTS:
            converted = _convert_legacy_to_pdf(path)
            if converted is None:
                return ParseResult(
                    status="failed",
                    chunks=[],
                    page_count=0,
                    total_chars=0,
                    error_msg="老格式 .doc/.ppt 需要本机安装 LibreOffice (soffice) 转 PDF 后再解析，或另存为 .docx/.pdf 后上传",
                    parser_used="legacy_office",
                )
            try:
                if docling_url:
                    docling_res = _try_docling_http(converted, docling_url)
                    if docling_res is not None:
                        return docling_res
                return _parse_pdf_local(converted)
            finally:
                shutil.rmtree(converted.parent, ignore_errors=True)

        return ParseResult(
            status="filename_only",
            chunks=[],
            page_count=0,
            total_chars=0,
            parser_used="filename_only",
        )
    except Exception as exc:
        return ParseResult(
            status="failed",
            chunks=[],
            page_count=0,
            total_chars=0,
            error_msg=f"解析失败：{exc}",
            parser_used="error",
        )
