"""Publication-grade academic Word report renderer for GeoRisk-Agent.

Ports the approved 19-page academic framework visual design:
- Deep navy (#1B365D) bottom-bordered Heading 1, mid-navy (#234A76) Heading 2
- Bilingual Chinese + English table & figure captions (above tables, below figures)
- Crisp three-line academic tables with light-slate header shading (#F2F5F9)
- Compact dynamic dual-column 8-column Factor Frequency Ratio (FR) table
- True Word OMML stacked-fraction / n-ary equations (FR, LR/RF/MLP, Pearson, SHAP, DeLong)
- Clean single-section layout with different-first-page header/footer (— PAGE —)
- Dual-mode support: academic susceptibility core + adaptive Ch.5 Risk=H×V engineering chapter
"""

from __future__ import annotations

import json
import re
from datetime import datetime
from pathlib import Path
from typing import Any

from docx import Document
from docx.enum.table import WD_CELL_VERTICAL_ALIGNMENT, WD_TABLE_ALIGNMENT
from docx.enum.text import WD_ALIGN_PARAGRAPH
from docx.oxml import OxmlElement, parse_xml
from docx.oxml.ns import nsdecls, qn
from docx.shared import Cm, Pt, RGBColor


NAVY = RGBColor(0x1B, 0x36, 0x5D)
NAVY_MID = RGBColor(0x23, 0x4A, 0x76)
TEXT_DARK = RGBColor(0x1A, 0x1A, 0x1A)
TEXT_SUB = RGBColor(0x4A, 0x55, 0x68)
TEXT_MUTED = RGBColor(0x64, 0x74, 0x8B)

FONT_CN_BODY = "宋体"
FONT_CN_HEAD = "黑体"
FONT_LATIN = "Times New Roman"


# ---------------------------------------------------------------------------
# Low-level XML / Typography helpers
# ---------------------------------------------------------------------------

def _set_run_font(
    run,
    *,
    cn_font: str = FONT_CN_BODY,
    latin_font: str = FONT_LATIN,
    size_pt: float = 11.0,
    bold: bool = False,
    italic: bool = False,
    color: RGBColor = TEXT_DARK,
) -> None:
    run.font.name = latin_font
    run.font.size = Pt(size_pt)
    run.bold = bold
    run.italic = italic
    run.font.color.rgb = color
    rPr = run._r.get_or_add_rPr()
    rFonts = rPr.find(qn("w:rFonts"))
    if rFonts is None:
        rFonts = OxmlElement("w:rFonts")
        rPr.insert(0, rFonts)
    rFonts.set(qn("w:ascii"), latin_font)
    rFonts.set(qn("w:hAnsi"), latin_font)
    rFonts.set(qn("w:eastAsia"), cn_font)
    rFonts.set(qn("w:cs"), latin_font)


def _set_cell_shading(cell, fill_hex: str) -> None:
    tcPr = cell._tc.get_or_add_tcPr()
    for old in tcPr.findall(qn("w:shd")):
        tcPr.remove(old)
    shd = parse_xml(f'<w:shd {nsdecls("w")} w:val="clear" w:color="auto" w:fill="{fill_hex}"/>')
    tcPr.append(shd)


def _set_cell_margins(cell, top=55, bottom=55, left=80, right=80) -> None:
    tcPr = cell._tc.get_or_add_tcPr()
    for old in tcPr.findall(qn("w:tcMar")):
        tcPr.remove(old)
    tcMar = OxmlElement("w:tcMar")
    for side, val in (("top", top), ("bottom", bottom), ("left", left), ("right", right)):
        node = OxmlElement(f"w:{side}")
        node.set(qn("w:w"), str(val))
        node.set(qn("w:type"), "dxa")
        tcMar.append(node)
    tcPr.append(tcMar)


def _set_cell_borders(
    cell,
    *,
    top: tuple[str, int, str] | None = None,
    bottom: tuple[str, int, str] | None = None,
    left: tuple[str, int, str] | None = None,
    right: tuple[str, int, str] | None = None,
) -> None:
    tcPr = cell._tc.get_or_add_tcPr()
    tcBorders = tcPr.find(qn("w:tcBorders"))
    if tcBorders is None:
        tcBorders = OxmlElement("w:tcBorders")
        tcPr.append(tcBorders)
    for side, spec in (("top", top), ("bottom", bottom), ("left", left), ("right", right)):
        if spec is None:
            continue
        old = tcBorders.find(qn(f"w:{side}"))
        if old is not None:
            tcBorders.remove(old)
        b = OxmlElement(f"w:{side}")
        val, sz, color = spec
        b.set(qn("w:val"), val)
        if val != "none":
            b.set(qn("w:sz"), str(sz))
            b.set(qn("w:space"), "0")
            b.set(qn("w:color"), color)
        tcBorders.append(b)


def _clear_table_borders(table) -> None:
    tblPr = table._tbl.tblPr
    for old in tblPr.findall(qn("w:tblBorders")):
        tblPr.remove(old)
    borders = parse_xml(
        f'<w:tblBorders {nsdecls("w")}>'
        '<w:top w:val="none"/><w:left w:val="none"/><w:bottom w:val="none"/>'
        '<w:right w:val="none"/><w:insideH w:val="none"/><w:insideV w:val="none"/>'
        "</w:tblBorders>"
    )
    tblPr.append(borders)


def _set_row_cant_split(row) -> None:
    trPr = row._tr.get_or_add_trPr()
    if trPr.find(qn("w:cantSplit")) is None:
        trPr.append(OxmlElement("w:cantSplit"))


def _set_row_header(row) -> None:
    trPr = row._tr.get_or_add_trPr()
    if trPr.find(qn("w:tblHeader")) is None:
        trPr.append(OxmlElement("w:tblHeader"))


def _set_table_col_widths(table, widths_cm: list[float]) -> None:
    table.autofit = False
    tblPr = table._tbl.tblPr
    tblLayout = tblPr.find(qn("w:tblLayout"))
    if tblLayout is None:
        tblLayout = OxmlElement("w:tblLayout")
        tblPr.append(tblLayout)
    tblLayout.set(qn("w:type"), "fixed")

    tblGrid = table._tbl.find(qn("w:tblGrid"))
    if tblGrid is not None:
        table._tbl.remove(tblGrid)
    tblGrid = OxmlElement("w:tblGrid")
    for w in widths_cm:
        gc = OxmlElement("w:gridCol")
        gc.set(qn("w:w"), str(int(round(w * 567))))
        tblGrid.append(gc)
    table._tbl.insert(1, tblGrid)

    for row in table.rows:
        for idx, w in enumerate(widths_cm):
            if idx < len(row.cells):
                cell = row.cells[idx]
                cell.width = Cm(w)
                tcPr = cell._tc.get_or_add_tcPr()
                tcW = tcPr.find(qn("w:tcW"))
                if tcW is None:
                    tcW = OxmlElement("w:tcW")
                    tcPr.append(tcW)
                tcW.set(qn("w:w"), str(int(round(w * 567))))
                tcW.set(qn("w:type"), "dxa")


def _add_field(
    paragraph,
    instr: str,
    *,
    size_pt: float = 9.0,
    color: RGBColor = TEXT_MUTED,
    placeholder: str = "1",
) -> None:
    run1 = paragraph.add_run()
    _set_run_font(run1, size_pt=size_pt, color=color)
    fld1 = OxmlElement("w:fldChar")
    fld1.set(qn("w:fldCharType"), "begin")
    run1._r.append(fld1)

    run2 = paragraph.add_run()
    _set_run_font(run2, size_pt=size_pt, color=color)
    instr_el = OxmlElement("w:instrText")
    instr_el.set(qn("xml:space"), "preserve")
    instr_el.text = f" {instr} "
    run2._r.append(instr_el)

    run3 = paragraph.add_run()
    _set_run_font(run3, size_pt=size_pt, color=color)
    fld2 = OxmlElement("w:fldChar")
    fld2.set(qn("w:fldCharType"), "separate")
    run3._r.append(fld2)

    if placeholder:
        run4 = paragraph.add_run(placeholder)
        _set_run_font(run4, size_pt=size_pt, color=color)

    run5 = paragraph.add_run()
    _set_run_font(run5, size_pt=size_pt, color=color)
    fld3 = OxmlElement("w:fldChar")
    fld3.set(qn("w:fldCharType"), "end")
    run5._r.append(fld3)


def _add_p_bottom_border(paragraph, color_hex: str = "1B365D", sz: int = 8) -> None:
    pPr = paragraph._p.get_or_add_pPr()
    for old in pPr.findall(qn("w:pBdr")):
        pPr.remove(old)
    pBdr = OxmlElement("w:pBdr")
    bottom = OxmlElement("w:bottom")
    bottom.set(qn("w:val"), "single")
    bottom.set(qn("w:sz"), str(sz))
    bottom.set(qn("w:space"), "4")
    bottom.set(qn("w:color"), color_hex)
    pBdr.append(bottom)
    pPr.append(pBdr)


def _clear_paragraph(p) -> None:
    p.text = ""
    pPr = p._p.find(qn("w:pPr"))
    if pPr is not None:
        for old in pPr.findall(qn("w:pBdr")):
            pPr.remove(old)


# ---------------------------------------------------------------------------
# OMML Native Math Helpers (True Stacked Fractions, Subscripts, Summations)
# ---------------------------------------------------------------------------

def _m_r(text: str, *, roman: bool = False) -> str:
    sty = '<m:rPr><m:sty m:val="p"/></m:rPr>' if roman else ""
    safe = text.replace("&", "&amp;").replace("<", "&lt;").replace(">", "&gt;")
    return (
        f'<m:r>{sty}<w:rPr><w:rFonts w:ascii="Cambria Math" w:hAnsi="Cambria Math"/>'
        f'<w:sz w:val="22"/></w:rPr><m:t>{safe}</m:t></m:r>'
    )


def _m_frac(num: str, den: str) -> str:
    return f"<m:f><m:num>{num}</m:num><m:den>{den}</m:den></m:f>"


def _m_sub(base: str, sub: str) -> str:
    return f"<m:sSub><m:e>{base}</m:e><m:sub>{sub}</m:sub></m:sSub>"


def _m_sup(base: str, sup: str) -> str:
    return f"<m:sSup><m:e>{base}</m:e><m:sup>{sup}</m:sup></m:sSup>"


def _m_rad(inner: str) -> str:
    return f'<m:rad><m:radPr><m:degHide m:val="1"/></m:radPr><m:deg/><m:e>{inner}</m:e></m:rad>'


def _m_nary(op: str, sub: str, sup: str, expr: str) -> str:
    if sup:
        return (
            "<m:nary>"
            f'<m:naryPr><m:chr m:val="{op}"/><m:limLoc m:val="undOvr"/></m:naryPr>'
            f"<m:sub>{sub}</m:sub><m:sup>{sup}</m:sup><m:e>{expr}</m:e>"
            "</m:nary>"
        )
    return (
        "<m:nary>"
        f'<m:naryPr><m:chr m:val="{op}"/><m:limLoc m:val="undOvr"/><m:supHide m:val="1"/></m:naryPr>'
        f"<m:sub>{sub}</m:sub><m:e>{expr}</m:e>"
        "</m:nary>"
    )


def _add_omml_equation(doc: Document, omath_inner_xml: str, eq_num: str) -> None:
    tbl = doc.add_table(rows=1, cols=2)
    tbl.alignment = WD_TABLE_ALIGNMENT.CENTER
    _clear_table_borders(tbl)
    _set_table_col_widths(tbl, [13.6, 1.8])
    _set_row_cant_split(tbl.rows[0])

    c_eq, c_num = tbl.cell(0, 0), tbl.cell(0, 1)
    c_eq.vertical_alignment = WD_CELL_VERTICAL_ALIGNMENT.CENTER
    c_num.vertical_alignment = WD_CELL_VERTICAL_ALIGNMENT.CENTER
    _set_cell_margins(c_eq, top=40, bottom=40, left=40, right=40)
    _set_cell_margins(c_num, top=40, bottom=40, left=20, right=20)

    p_eq = c_eq.paragraphs[0]
    p_eq.alignment = WD_ALIGN_PARAGRAPH.CENTER
    p_eq.paragraph_format.space_before = Pt(2)
    p_eq.paragraph_format.space_after = Pt(2)
    omath = parse_xml(
        '<m:oMath xmlns:m="http://schemas.openxmlformats.org/officeDocument/2006/math" '
        'xmlns:w="http://schemas.openxmlformats.org/wordprocessingml/2006/main">'
        f"{omath_inner_xml}"
        "</m:oMath>"
    )
    p_eq._p.append(omath)

    p_num = c_num.paragraphs[0]
    p_num.alignment = WD_ALIGN_PARAGRAPH.RIGHT
    p_num.paragraph_format.space_before = Pt(2)
    p_num.paragraph_format.space_after = Pt(2)
    rn = p_num.add_run(f"({eq_num})")
    _set_run_font(rn, size_pt=10.5)

    sp = doc.add_paragraph()
    sp.paragraph_format.space_before = Pt(0)
    sp.paragraph_format.space_after = Pt(3)


# ---------------------------------------------------------------------------
# Semantic Document Blocks (Headings, Body, Callouts, Tables, Figures)
# ---------------------------------------------------------------------------

def _add_bookmark(paragraph, bm_id: int, bm_name: str) -> None:
    """Attach a Word bookmark around paragraph content for live PAGEREF TOC entries."""
    start = OxmlElement("w:bookmarkStart")
    start.set(qn("w:id"), str(bm_id))
    start.set(qn("w:name"), bm_name)
    end = OxmlElement("w:bookmarkEnd")
    end.set(qn("w:id"), str(bm_id))
    p_el = paragraph._p
    pPr = p_el.find(qn("w:pPr"))
    if pPr is not None:
        pPr.addnext(start)
    else:
        p_el.insert(0, start)
    p_el.append(end)


def _add_toc_entry(
    doc: Document,
    title: str,
    bm_name: str,
    *,
    level: int = 1,
) -> None:
    """Add a conventional academic TOC line with dot leaders and auto-resolved page number."""
    p = doc.add_paragraph()
    p.alignment = WD_ALIGN_PARAGRAPH.LEFT
    p.paragraph_format.line_spacing = 1.35
    if level == 1:
        p.paragraph_format.space_before = Pt(5.5)
        p.paragraph_format.space_after = Pt(2.5)
        p.paragraph_format.left_indent = Pt(0)
    elif level == 2:
        p.paragraph_format.space_before = Pt(1.5)
        p.paragraph_format.space_after = Pt(1.5)
        p.paragraph_format.left_indent = Pt(20)
    else:
        p.paragraph_format.space_before = Pt(1.0)
        p.paragraph_format.space_after = Pt(1.0)
        p.paragraph_format.left_indent = Pt(38)

    # Right-aligned dot-leader tab stop at 15.4 cm (8732 twips)
    pPr = p._p.get_or_add_pPr()
    tabs = OxmlElement("w:tabs")
    tab = OxmlElement("w:tab")
    tab.set(qn("w:val"), "right")
    tab.set(qn("w:leader"), "dot")
    tab.set(qn("w:pos"), "8732")
    tabs.append(tab)
    pPr.append(tabs)

    rt = p.add_run(title)
    if level == 1:
        _set_run_font(rt, cn_font=FONT_CN_HEAD, size_pt=11.0, bold=True, color=TEXT_DARK)
    else:
        _set_run_font(rt, cn_font=FONT_CN_BODY, size_pt=10.5, bold=False, color=TEXT_DARK)

    r_tab = p.add_run("\t")
    _set_run_font(r_tab, size_pt=10.5, color=TEXT_SUB)

    _add_field(p, f"PAGEREF {bm_name} \\h", size_pt=10.5, color=TEXT_DARK, placeholder="—")


def _add_h1(doc: Document, text: str, *, page_break_before: bool = False, bookmark: tuple[int, str] | None = None) -> None:
    p = doc.add_paragraph(style="Heading 1")
    p.alignment = WD_ALIGN_PARAGRAPH.LEFT
    p.paragraph_format.space_before = Pt(4 if page_break_before else 14)
    p.paragraph_format.space_after = Pt(8)
    p.paragraph_format.line_spacing = 1.25
    p.paragraph_format.keep_with_next = True
    p.paragraph_format.page_break_before = page_break_before
    r = p.add_run(text)
    _set_run_font(r, cn_font=FONT_CN_HEAD, size_pt=15.5, bold=True, color=NAVY)
    _add_p_bottom_border(p, "1B365D", 8)
    if bookmark is not None:
        _add_bookmark(p, bookmark[0], bookmark[1])


def _add_h2(doc: Document, text: str, *, bookmark: tuple[int, str] | None = None) -> None:
    p = doc.add_paragraph(style="Heading 2")
    p.alignment = WD_ALIGN_PARAGRAPH.LEFT
    p.paragraph_format.space_before = Pt(11)
    p.paragraph_format.space_after = Pt(5)
    p.paragraph_format.line_spacing = 1.25
    p.paragraph_format.keep_with_next = True
    r = p.add_run(text)
    _set_run_font(r, cn_font=FONT_CN_HEAD, size_pt=13.5, bold=True, color=NAVY_MID)
    if bookmark is not None:
        _add_bookmark(p, bookmark[0], bookmark[1])


def _add_h3(doc: Document, text: str, *, bookmark: tuple[int, str] | None = None) -> None:
    p = doc.add_paragraph(style="Heading 3")
    p.alignment = WD_ALIGN_PARAGRAPH.LEFT
    p.paragraph_format.space_before = Pt(8)
    p.paragraph_format.space_after = Pt(4)
    p.paragraph_format.line_spacing = 1.25
    p.paragraph_format.keep_with_next = True
    r = p.add_run(text)
    _set_run_font(r, cn_font=FONT_CN_HEAD, size_pt=11.8, bold=True, color=TEXT_DARK)
    if bookmark is not None:
        _add_bookmark(p, bookmark[0], bookmark[1])


def _add_body(
    doc: Document,
    text: str,
    *,
    indent: bool = True,
    bold_prefix: str | None = None,
    space_after: float = 5.0,
) -> None:
    p = doc.add_paragraph()
    p.alignment = WD_ALIGN_PARAGRAPH.JUSTIFY
    p.paragraph_format.line_spacing = 1.4
    p.paragraph_format.space_before = Pt(0)
    p.paragraph_format.space_after = Pt(space_after)
    if indent:
        p.paragraph_format.first_line_indent = Pt(22)
    if bold_prefix:
        rb = p.add_run(bold_prefix)
        _set_run_font(rb, cn_font=FONT_CN_HEAD, size_pt=11.0, bold=True, color=TEXT_DARK)
    r = p.add_run(text)
    _set_run_font(r, cn_font=FONT_CN_BODY, size_pt=11.0, color=TEXT_DARK)


def _add_callout(doc: Document, title: str, lines: list[str]) -> None:
    tbl = doc.add_table(rows=1, cols=1)
    tbl.alignment = WD_TABLE_ALIGNMENT.CENTER
    _clear_table_borders(tbl)
    _set_table_col_widths(tbl, [15.4])
    cell = tbl.cell(0, 0)
    _set_cell_shading(cell, "F3F6FA")
    _set_cell_margins(cell, top=80, bottom=80, left=130, right=110)
    _set_cell_borders(
        cell,
        left=("single", 18, "234A76"),
        top=("single", 4, "D8E2EE"),
        right=("single", 4, "D8E2EE"),
        bottom=("single", 4, "D8E2EE"),
    )
    _set_row_cant_split(tbl.rows[0])

    p0 = cell.paragraphs[0]
    p0.paragraph_format.space_before = Pt(0)
    p0.paragraph_format.space_after = Pt(3)
    p0.paragraph_format.line_spacing = 1.3
    rt = p0.add_run(title)
    _set_run_font(rt, cn_font=FONT_CN_HEAD, size_pt=10.0, bold=True, color=NAVY)

    for i, line in enumerate(lines):
        p = cell.add_paragraph()
        p.paragraph_format.space_before = Pt(0)
        p.paragraph_format.space_after = Pt(2 if i < len(lines) - 1 else 0)
        p.paragraph_format.line_spacing = 1.3
        r = p.add_run(line)
        _set_run_font(r, cn_font=FONT_CN_BODY, size_pt=9.5, color=TEXT_SUB)

    sp = doc.add_paragraph()
    sp.paragraph_format.space_before = Pt(0)
    sp.paragraph_format.space_after = Pt(4)


def _add_table_caption(
    doc: Document,
    cn_title: str,
    en_title: str,
    *,
    page_break_before: bool = False,
) -> None:
    p1 = doc.add_paragraph()
    p1.alignment = WD_ALIGN_PARAGRAPH.CENTER
    p1.paragraph_format.space_before = Pt(4 if page_break_before else 8)
    p1.paragraph_format.space_after = Pt(1)
    p1.paragraph_format.keep_with_next = True
    p1.paragraph_format.page_break_before = page_break_before
    r1 = p1.add_run(cn_title)
    _set_run_font(r1, cn_font=FONT_CN_HEAD, size_pt=10.0, bold=True, color=TEXT_DARK)

    p2 = doc.add_paragraph()
    p2.alignment = WD_ALIGN_PARAGRAPH.CENTER
    p2.paragraph_format.space_before = Pt(0)
    p2.paragraph_format.space_after = Pt(4)
    p2.paragraph_format.keep_with_next = True
    r2 = p2.add_run(en_title)
    _set_run_font(r2, cn_font=FONT_CN_BODY, size_pt=9.5, color=TEXT_SUB)


def _add_three_line_table(
    doc: Document,
    headers: list[str],
    rows: list[list[str]],
    widths_cm: list[float],
    *,
    aligns: list[WD_ALIGN_PARAGRAPH] | None = None,
    font_size: float = 9.5,
    header_fill: str = "F2F5F9",
    merge_col0_groups: list[tuple[int, int]] | None = None,
    group_bottom_rows: set[int] | None = None,
    keep_together: bool = True,
    row_pad_v: int = 44,
) -> None:
    if not rows:
        return
    tbl = doc.add_table(rows=1 + len(rows), cols=len(headers))
    tbl.alignment = WD_TABLE_ALIGNMENT.CENTER
    _clear_table_borders(tbl)
    _set_table_col_widths(tbl, widths_cm)

    hrow = tbl.rows[0]
    _set_row_header(hrow)
    _set_row_cant_split(hrow)
    for j, htext in enumerate(headers):
        cell = hrow.cells[j]
        cell.vertical_alignment = WD_CELL_VERTICAL_ALIGNMENT.CENTER
        _set_cell_shading(cell, header_fill)
        _set_cell_margins(cell, top=55, bottom=55, left=60, right=60)
        _set_cell_borders(
            cell,
            top=("single", 12, "111111"),
            bottom=("single", 6, "111111"),
        )
        p = cell.paragraphs[0]
        p.alignment = WD_ALIGN_PARAGRAPH.CENTER
        p.paragraph_format.space_before = Pt(0)
        p.paragraph_format.space_after = Pt(0)
        p.paragraph_format.line_spacing = 1.15
        if keep_together:
            p.paragraph_format.keep_with_next = True
        r = p.add_run(htext)
        _set_run_font(r, cn_font=FONT_CN_HEAD, size_pt=font_size, bold=True, color=TEXT_DARK)

    for i, rdata in enumerate(rows):
        row = tbl.rows[i + 1]
        _set_row_cant_split(row)
        is_last = i == len(rows) - 1
        is_group_end = bool(group_bottom_rows and i in group_bottom_rows and not is_last)
        for j, val in enumerate(rdata):
            cell = row.cells[j]
            cell.vertical_alignment = WD_CELL_VERTICAL_ALIGNMENT.CENTER
            _set_cell_margins(cell, top=row_pad_v, bottom=row_pad_v, left=60, right=60)
            if is_last:
                _set_cell_borders(cell, bottom=("single", 12, "111111"))
            elif is_group_end:
                _set_cell_borders(cell, bottom=("single", 4, "CBD5E1"))
            p = cell.paragraphs[0]
            p.alignment = aligns[j] if aligns else WD_ALIGN_PARAGRAPH.CENTER
            p.paragraph_format.space_before = Pt(0)
            p.paragraph_format.space_after = Pt(0)
            p.paragraph_format.line_spacing = 1.15
            if keep_together and not is_last:
                p.paragraph_format.keep_with_next = True
            r = p.add_run(str(val))
            _set_run_font(r, cn_font=FONT_CN_BODY, size_pt=font_size, color=TEXT_DARK)

    if merge_col0_groups:
        for start_idx, end_idx in merge_col0_groups:
            if end_idx > start_idx:
                top_cell = tbl.cell(start_idx + 1, 0)
                bot_cell = tbl.cell(end_idx + 1, 0)
                txt = top_cell.text
                top_cell.merge(bot_cell)
                top_cell.text = ""
                top_cell.vertical_alignment = WD_CELL_VERTICAL_ALIGNMENT.CENTER
                p = top_cell.paragraphs[0]
                p.alignment = WD_ALIGN_PARAGRAPH.CENTER
                p.paragraph_format.space_before = Pt(0)
                p.paragraph_format.space_after = Pt(0)
                if keep_together and end_idx < len(rows) - 1:
                    p.paragraph_format.keep_with_next = True
                r = p.add_run(txt)
                _set_run_font(r, cn_font=FONT_CN_HEAD, size_pt=font_size, bold=True, color=TEXT_DARK)
                if end_idx == len(rows) - 1:
                    _set_cell_borders(top_cell, bottom=("single", 12, "111111"))
                elif group_bottom_rows and end_idx in group_bottom_rows:
                    _set_cell_borders(top_cell, bottom=("single", 4, "CBD5E1"))

    sp = doc.add_paragraph()
    sp.paragraph_format.space_before = Pt(0)
    sp.paragraph_format.space_after = Pt(4)


def _add_dual_column_fr_table(doc: Document, fr_factors: list[dict[str, Any]]) -> None:
    """Build compact dual-column 8-column three-line Table for any number of factors."""
    # Greedily balance factor blocks across left and right streams by row count
    left_blocks: list[tuple[str, list[tuple[str, str, str]]]] = []
    right_blocks: list[tuple[str, list[tuple[str, str, str]]]] = []
    left_cnt = 0
    right_cnt = 0

    for fac in fr_factors:
        items = [
            (str(lv["level"]), str(lv["range_label"]), f"{float(lv['fr']):.3f}")
            for lv in (fac.get("levels") or [])
        ]
        if not items:
            continue
        if left_cnt <= right_cnt:
            left_blocks.append((str(fac["label"]), items))
            left_cnt += len(items)
        else:
            right_blocks.append((str(fac["label"]), items))
            right_cnt += len(items)

    left_rows: list[tuple[str, str, str, str]] = []
    left_spans: list[tuple[int, int, str]] = []
    for name, items in left_blocks:
        start = len(left_rows)
        for lvl, rng, fr in items:
            left_rows.append((name, lvl, rng, fr))
        left_spans.append((start, len(left_rows) - 1, name))

    right_rows: list[tuple[str, str, str, str]] = []
    right_spans: list[tuple[int, int, str]] = []
    for name, items in right_blocks:
        start = len(right_rows)
        for lvl, rng, fr in items:
            right_rows.append((name, lvl, rng, fr))
        right_spans.append((start, len(right_rows) - 1, name))

    total_rows = max(len(left_rows), len(right_rows))
    if total_rows == 0:
        return
    while len(left_rows) < total_rows:
        left_rows.append(("", "", "", ""))
    while len(right_rows) < total_rows:
        right_rows.append(("", "", "", ""))

    left_ends = {e for _, e, _ in left_spans}
    right_ends = {e for _, e, _ in right_spans}

    headers = ["评价指标", "等级", "分级范围", "频率比", "评价指标", "等级", "分级范围", "频率比"]
    widths = [2.2, 0.85, 3.1, 1.55, 2.2, 0.85, 3.1, 1.55]
    font_sz = 8.2 if total_rows > 32 else 8.8
    pad_v = 20 if total_rows > 32 else 30

    tbl = doc.add_table(rows=1 + total_rows, cols=8)
    tbl.alignment = WD_TABLE_ALIGNMENT.CENTER
    _clear_table_borders(tbl)
    _set_table_col_widths(tbl, widths)

    hrow = tbl.rows[0]
    _set_row_header(hrow)
    _set_row_cant_split(hrow)
    for j, htext in enumerate(headers):
        cell = hrow.cells[j]
        cell.vertical_alignment = WD_CELL_VERTICAL_ALIGNMENT.CENTER
        _set_cell_shading(cell, "F2F5F9")
        _set_cell_margins(cell, top=42, bottom=42, left=36, right=36)
        _set_cell_borders(
            cell,
            top=("single", 12, "111111"),
            bottom=("single", 6, "111111"),
            right=("single", 4, "CBD5E1") if j == 3 else None,
        )
        p = cell.paragraphs[0]
        p.alignment = WD_ALIGN_PARAGRAPH.CENTER
        p.paragraph_format.space_before = Pt(0)
        p.paragraph_format.space_after = Pt(0)
        r = p.add_run(htext)
        _set_run_font(r, cn_font=FONT_CN_HEAD, size_pt=font_sz, bold=True, color=TEXT_DARK)

    for i in range(total_rows):
        row = tbl.rows[i + 1]
        _set_row_cant_split(row)
        is_last = i == total_rows - 1
        vals = [*left_rows[i], *right_rows[i]]
        for j, val in enumerate(vals):
            cell = row.cells[j]
            cell.vertical_alignment = WD_CELL_VERTICAL_ALIGNMENT.CENTER
            _set_cell_margins(cell, top=pad_v, bottom=pad_v, left=34, right=34)
            is_left_end = (j < 4) and (i in left_ends) and not is_last
            is_right_end = (j >= 4) and (i in right_ends) and not is_last
            _set_cell_borders(
                cell,
                bottom=("single", 12, "111111")
                if is_last
                else (("single", 4, "CBD5E1") if (is_left_end or is_right_end) else None),
                right=("single", 4, "CBD5E1") if j == 3 else None,
            )
            p = cell.paragraphs[0]
            p.alignment = WD_ALIGN_PARAGRAPH.CENTER
            p.paragraph_format.space_before = Pt(0)
            p.paragraph_format.space_after = Pt(0)
            p.paragraph_format.line_spacing = 1.08
            r = p.add_run(val)
            _set_run_font(r, cn_font=FONT_CN_BODY, size_pt=font_sz, color=TEXT_DARK)

    # Merge factor name cells on col 0 and col 4
    for col_idx, spans in ((0, left_spans), (4, right_spans)):
        for start, end, name in spans:
            if end > start:
                top_c = tbl.cell(start + 1, col_idx)
                bot_c = tbl.cell(end + 1, col_idx)
                top_c.merge(bot_c)
            else:
                top_c = tbl.cell(start + 1, col_idx)
            top_c.text = ""
            top_c.vertical_alignment = WD_CELL_VERTICAL_ALIGNMENT.CENTER
            p = top_c.paragraphs[0]
            p.alignment = WD_ALIGN_PARAGRAPH.CENTER
            p.paragraph_format.space_before = Pt(0)
            p.paragraph_format.space_after = Pt(0)
            p.paragraph_format.line_spacing = 1.08
            r = p.add_run(name)
            _set_run_font(r, cn_font=FONT_CN_HEAD, size_pt=font_sz, bold=True, color=TEXT_DARK)
            _set_cell_borders(
                top_c,
                bottom=("single", 12, "111111") if end == total_rows - 1 else ("single", 4, "CBD5E1"),
            )

    sp = doc.add_paragraph()
    sp.paragraph_format.space_before = Pt(0)
    sp.paragraph_format.space_after = Pt(4)


def _add_embedded_figure(
    doc: Document,
    img_path: str | Path,
    fig_cn: str,
    fig_en: str,
    *,
    width_cm: float = 14.8,
) -> bool:
    p = Path(img_path)
    if not p.is_file():
        return False
    p_img = doc.add_paragraph()
    p_img.alignment = WD_ALIGN_PARAGRAPH.CENTER
    p_img.paragraph_format.space_before = Pt(6)
    p_img.paragraph_format.space_after = Pt(4)
    p_img.paragraph_format.keep_with_next = True
    p_img.add_run().add_picture(str(p), width=Cm(width_cm))

    pc = doc.add_paragraph()
    pc.alignment = WD_ALIGN_PARAGRAPH.CENTER
    pc.paragraph_format.space_before = Pt(0)
    pc.paragraph_format.space_after = Pt(1)
    pc.paragraph_format.keep_with_next = True
    rc = pc.add_run(fig_cn)
    _set_run_font(rc, cn_font=FONT_CN_HEAD, size_pt=10.0, bold=True, color=TEXT_DARK)

    pe = doc.add_paragraph()
    pe.alignment = WD_ALIGN_PARAGRAPH.CENTER
    pe.paragraph_format.space_before = Pt(0)
    pe.paragraph_format.space_after = Pt(8)
    re_run = pe.add_run(fig_en)
    _set_run_font(re_run, cn_font=FONT_CN_BODY, size_pt=9.5, color=TEXT_SUB)
    return True


def _add_risk_matrix(doc: Document, matrix: list[list[str]]) -> None:
    colors = {
        "极高": ("C00000", RGBColor(0xFF, 0xFF, 0xFF)),
        "高": ("F4B183", TEXT_DARK),
        "中": ("FFE699", TEXT_DARK),
        "低": ("00B050", RGBColor(0xFF, 0xFF, 0xFF)),
    }
    tbl = doc.add_table(rows=5, cols=5)
    tbl.alignment = WD_TABLE_ALIGNMENT.CENTER
    _clear_table_borders(tbl)
    _set_table_col_widths(tbl, [3.4, 3.0, 3.0, 3.0, 3.0])

    headers = ["易损性 ＼ 危险性", "极高", "高", "中", "低"]
    _set_row_cant_split(tbl.rows[0])
    for j, h in enumerate(headers):
        c = tbl.cell(0, j)
        c.vertical_alignment = WD_CELL_VERTICAL_ALIGNMENT.CENTER
        _set_cell_shading(c, "1B365D")
        _set_cell_margins(c, top=60, bottom=60, left=60, right=60)
        _set_cell_borders(c, top=("single", 8, "1B365D"), bottom=("single", 6, "1B365D"), left=("single", 4, "FFFFFF"), right=("single", 4, "FFFFFF"))
        p = c.paragraphs[0]
        p.alignment = WD_ALIGN_PARAGRAPH.CENTER
        r = p.add_run(h)
        _set_run_font(r, cn_font=FONT_CN_HEAD, size_pt=9.5, bold=True, color=RGBColor(0xFF, 0xFF, 0xFF))

    row_labels = ["极高", "高", "中", "低"]
    for i, rlabel in enumerate(row_labels):
        _set_row_cant_split(tbl.rows[i + 1])
        c0 = tbl.cell(i + 1, 0)
        c0.vertical_alignment = WD_CELL_VERTICAL_ALIGNMENT.CENTER
        _set_cell_shading(c0, "F2F5F9")
        _set_cell_margins(c0, top=55, bottom=55, left=60, right=60)
        _set_cell_borders(c0, top=("single", 4, "CBD5E1"), bottom=("single", 8 if i == 3 else 4, "1B365D" if i == 3 else "CBD5E1"))
        p0 = c0.paragraphs[0]
        p0.alignment = WD_ALIGN_PARAGRAPH.CENTER
        r0 = p0.add_run(rlabel)
        _set_run_font(r0, cn_font=FONT_CN_HEAD, size_pt=9.5, bold=True, color=NAVY)

        for j in range(4):
            val = matrix[i][j]
            fill, txt_col = colors.get(val, ("FFFFFF", TEXT_DARK))
            c = tbl.cell(i + 1, j + 1)
            c.vertical_alignment = WD_CELL_VERTICAL_ALIGNMENT.CENTER
            _set_cell_shading(c, fill)
            _set_cell_margins(c, top=55, bottom=55, left=60, right=60)
            _set_cell_borders(c, top=("single", 4, "FFFFFF"), bottom=("single", 8 if i == 3 else 4, "1B365D" if i == 3 else "FFFFFF"), left=("single", 4, "FFFFFF"), right=("single", 4, "FFFFFF"))
            p = c.paragraphs[0]
            p.alignment = WD_ALIGN_PARAGRAPH.CENTER
            r = p.add_run(val)
            _set_run_font(r, cn_font=FONT_CN_HEAD, size_pt=9.5, bold=True, color=txt_col)

    sp = doc.add_paragraph()
    sp.paragraph_format.space_before = Pt(0)
    sp.paragraph_format.space_after = Pt(4)


# ---------------------------------------------------------------------------
# Main Academic Template Renderer
# ---------------------------------------------------------------------------

def _fmt_num(val: Any, digits: int = 4) -> str:
    try:
        if val is None:
            return "—"
        f = float(val)
        if f != f:
            return "—"
        return f"{f:.{digits}f}"
    except (TypeError, ValueError):
        return "—"


def _cover_date(value: Any) -> str:
    if isinstance(value, str) and value:
        try:
            dt = datetime.fromisoformat(value)
            return f"{dt.year}/{dt.month}/{dt.day}"
        except ValueError:
            pass
    now = datetime.now()
    return f"{now.year}/{now.month}/{now.day}"


def render_academic_report(doc: Document, payload: dict[str, Any]) -> None:
    """Render the complete GeoRisk-Agent report using the approved academic template."""
    # Single-section page geometry (A4, 2.8 cm margins, different first page for cover)
    sec = doc.sections[0]
    sec.page_width = Cm(21.0)
    sec.page_height = Cm(29.7)
    sec.top_margin = Cm(2.54)
    sec.bottom_margin = Cm(2.54)
    sec.left_margin = Cm(2.8)
    sec.right_margin = Cm(2.8)
    sec.header_distance = Cm(1.4)
    sec.footer_distance = Cm(1.5)
    sec.different_first_page_header_footer = True

    # Suppress cover header/footer
    for p in list(sec.first_page_header.paragraphs):
        _clear_paragraph(p)
    for p in list(sec.first_page_footer.paragraphs):
        _clear_paragraph(p)

    # Body page header
    hdr_p = sec.header.paragraphs[0]
    _clear_paragraph(hdr_p)
    hdr_p.alignment = WD_ALIGN_PARAGRAPH.RIGHT
    r_hdr = hdr_p.add_run(f"{payload['report_title']}  |  {payload['project'].get('study_area_name') or '一般调查区'}")
    _set_run_font(r_hdr, size_pt=9.0, color=TEXT_MUTED)
    _add_p_bottom_border(hdr_p, "CBD5E1", 4)

    # Body page footer: — PAGE —
    ftr_p = sec.footer.paragraphs[0]
    _clear_paragraph(ftr_p)
    ftr_p.alignment = WD_ALIGN_PARAGRAPH.CENTER
    r_pre = ftr_p.add_run("—  ")
    _set_run_font(r_pre, size_pt=9.0, color=TEXT_MUTED)
    _add_field(ftr_p, "PAGE", size_pt=9.0, color=TEXT_MUTED, placeholder="1")
    r_suf = ftr_p.add_run("  —")
    _set_run_font(r_suf, size_pt=9.0, color=TEXT_MUTED)

    # Enable updateFields on open
    settings = doc.settings.element
    if settings.find(qn("w:updateFields")) is None:
        uf = OxmlElement("w:updateFields")
        uf.set(qn("w:val"), "true")
        settings.append(uf)

    # Clear any stray empty body paragraphs from opened template
    for p in list(doc.paragraphs):
        p._element.getparent().remove(p._element)
    for t in list(doc.tables):
        t._element.getparent().remove(t._element)

    narrative = payload.get("narrative") or {}
    analytics = payload.get("analytics") or {}
    multi = payload.get("multi_model") or {}
    risk_real = payload.get("risk_real") or {}
    is_dual = payload.get("report_mode") == "dual_risk" and bool(risk_real.get("evaluated"))

    tbl_seq = 0
    fig_seq = 0

    def next_tbl() -> int:
        nonlocal tbl_seq
        tbl_seq += 1
        return tbl_seq

    def next_fig() -> int:
        nonlocal fig_seq
        fig_seq += 1
        return fig_seq

    # =========================================================================
    # COVER PAGE
    # =========================================================================
    for _ in range(3):
        sp = doc.add_paragraph()
        sp.paragraph_format.space_before = Pt(18)

    p_title = doc.add_paragraph()
    p_title.alignment = WD_ALIGN_PARAGRAPH.CENTER
    p_title.paragraph_format.space_before = Pt(24)
    p_title.paragraph_format.space_after = Pt(14)
    rt = p_title.add_run(payload["report_title"])
    _set_run_font(rt, cn_font=FONT_CN_HEAD, size_pt=26.0, bold=True, color=NAVY)

    p_sub = doc.add_paragraph()
    p_sub.alignment = WD_ALIGN_PARAGRAPH.CENTER
    p_sub.paragraph_format.space_before = Pt(0)
    p_sub.paragraph_format.space_after = Pt(10)
    rs = p_sub.add_run(payload["evaluation_type"])
    _set_run_font(rs, cn_font=FONT_CN_BODY, size_pt=14.0, color=NAVY_MID)

    # Subtle decorative divider rule
    p_rule = doc.add_paragraph()
    p_rule.alignment = WD_ALIGN_PARAGRAPH.CENTER
    p_rule.paragraph_format.space_before = Pt(4)
    p_rule.paragraph_format.space_after = Pt(60)
    r_rule = p_rule.add_run("━━━━━━━━━━━━━━━━━━━━━━━━━━━━")
    _set_run_font(r_rule, size_pt=10.0, color=RGBColor(0x94, 0xA3, 0xB8))

    for meta_line in (
        f"研究区域：{payload['project'].get('study_area_name') or payload['project']['name']}",
        f"编制单位：{payload['compiler']}",
        f"生成时间：{_cover_date(payload.get('generated_at'))}",
    ):
        pm = doc.add_paragraph()
        pm.alignment = WD_ALIGN_PARAGRAPH.CENTER
        pm.paragraph_format.space_before = Pt(6)
        pm.paragraph_format.space_after = Pt(6)
        rm = pm.add_run(meta_line)
        _set_run_font(rm, cn_font=FONT_CN_BODY, size_pt=12.5, color=TEXT_DARK)

    for _ in range(5):
        sp = doc.add_paragraph()
        sp.paragraph_format.space_before = Pt(16)

    p_ach = doc.add_paragraph()
    p_ach.alignment = WD_ALIGN_PARAGRAPH.CENTER
    p_ach.paragraph_format.space_before = Pt(18)
    ra = p_ach.add_run(f"成果内容：{payload['achievement_content']}")
    _set_run_font(ra, cn_font=FONT_CN_BODY, size_pt=10.0, color=TEXT_SUB)

    # =========================================================================
    # DIRECTORY (CONVENTIONAL ACADEMIC TOC — NO TABLE)
    # =========================================================================
    fr_factors = ((analytics.get("factor_fr") or {}).get("factors") or [])
    has_multi = bool(multi.get("models") and len(multi["models"]) >= 2)

    p_toc_title = doc.add_paragraph()
    p_toc_title.alignment = WD_ALIGN_PARAGRAPH.CENTER
    p_toc_title.paragraph_format.page_break_before = True
    p_toc_title.paragraph_format.space_before = Pt(6)
    p_toc_title.paragraph_format.space_after = Pt(14)
    p_toc_title.paragraph_format.keep_with_next = True
    r_toc_t = p_toc_title.add_run("目  录")
    _set_run_font(r_toc_t, cn_font=FONT_CN_HEAD, size_pt=16.5, bold=True, color=NAVY)
    _add_p_bottom_border(p_toc_title, "1B365D", 8)

    toc_plan: list[tuple[int, str, str]] = [
        (1, "摘  要", "_Toc_abs"),
        (1, "1  引言", "_Toc_ch1"),
        (1, "2  研究区概况与数据源", "_Toc_ch2"),
        (2, "2.1  研究区概况", "_Toc_2_1"),
        (2, "2.2  数据源与滑坡影响因子体系", "_Toc_2_2"),
    ]
    if fr_factors:
        toc_plan.append((2, "2.3  评价因子频率比（FR）分析", "_Toc_2_3"))
    toc_plan.extend([
        (1, "3  样本构建与方法原理", "_Toc_ch3"),
        (2, "3.1  样本构建与平衡策略", "_Toc_3_1"),
        (2, "3.2  滑坡易发性预测模型原理", "_Toc_3_2"),
        (2, "3.3  相关性检验、SHAP 可解释性与显著性检验原理", "_Toc_3_3"),
        (1, "4  评价结果与分析", "_Toc_ch4"),
        (2, "4.1  评价因子相关性检验与重要性评价", "_Toc_4_1"),
        (3, "4.1.1  评价因子 Pearson 相关性检验", "_Toc_4_1_1"),
        (3, "4.1.2  评价因子重要性与 SHAP 可解释性分析", "_Toc_4_1_2"),
        (2, "4.2  模型精度验证与概率校准", "_Toc_4_2"),
    ])
    if has_multi:
        toc_plan.append((3, "4.2.1  多模型对比与 DeLong 显著性检验", "_Toc_4_2_1"))
    toc_plan.extend([
        (2, "4.3  易发性分区栅格统计与专题制图", "_Toc_4_3"),
        (1, "5  地质灾害风险评价与管控（工程扩展章）", "_Toc_ch5"),
    ])
    if is_dual:
        toc_plan.append((2, "5.1  区域综合风险评价实测结果（Risk = H × V）", "_Toc_5_1"))
        toc_plan.append((2, "5.2  危险性与易损性叠加矩阵及分级管控", "_Toc_5_2"))
    else:
        toc_plan.append((2, "5.1  工程风险评价扩展接口说明", "_Toc_5_1"))
    toc_plan.extend([
        (1, "6  结论与防灾建议", "_Toc_ch6"),
        (1, "参考文献", "_Toc_ref"),
        (1, "附  录  运行参数与成果文件溯源", "_Toc_app"),
    ])

    bm_ids = {bm_name: idx for idx, (_, _, bm_name) in enumerate(toc_plan, start=101)}
    for lvl, lbl, bm_name in toc_plan:
        _add_toc_entry(doc, lbl, bm_name, level=lvl)

    # =========================================================================
    # ABSTRACT & KEYWORDS
    # =========================================================================
    _add_h1(doc, "摘  要", page_break_before=True, bookmark=(bm_ids["_Toc_abs"], "_Toc_abs"))
    _add_body(doc, str(narrative.get("abstract") or ""))

    keywords = narrative.get("keywords") or ["滑坡易发性评价", payload["model"]["name"], "空间交叉验证", "频率比", "SHAP 可解释性"]
    p_kw = doc.add_paragraph()
    p_kw.paragraph_format.space_before = Pt(8)
    p_kw.paragraph_format.space_after = Pt(10)
    rkl = p_kw.add_run("关键词：")
    _set_run_font(rkl, cn_font=FONT_CN_HEAD, size_pt=10.5, bold=True, color=NAVY)
    rkv = p_kw.add_run("；".join(str(k) for k in keywords))
    _set_run_font(rkv, cn_font=FONT_CN_BODY, size_pt=10.5, color=TEXT_DARK)

    roc = (payload["model"]["metrics"].get("roc_auc") or {})
    rfr = analytics.get("susceptibility_raster_fr") or {}
    shap_ranks = (analytics.get("shap") or {}).get("rankings") or []
    _add_callout(
        doc,
        "核心成果速览（由 GeoRisk-Agent 建模流水线自动汇总）",
        [
            f"• 研究区与网格：{payload['project'].get('study_area_name')}，有效面积 {payload['project']['area_km2']:.2f} km²，坐标系 {payload['project']['crs']}，分辨率 {payload['project']['pixel_size']}。",
            f"• 建模与验证：主模型 {payload['model']['name']}，投入 {len(payload['data']['features'])} 个因子、{payload['data']['samples'].get('total') or 0} 个样本，{payload['model']['cross_validation'].get('folds') or 5} 折空间 CV 平均 ROC-AUC = {_fmt_num(roc.get('mean'), 3)}。",
            f"• 空间聚焦与主导因子：高+极高易发区占 {rfr.get('high_very_high_zone_pct', '—')}% 面积，捕获 {rfr.get('high_very_high_landslide_pct', '—')}% 历史滑坡像元；SHAP Top3 主导因子为 {'、'.join(r['label'] for r in shap_ranks[:3]) or '见第 4 章'}。",
        ],
    )

    # =========================================================================
    # CHAPTER 1: INTRODUCTION
    # =========================================================================
    _add_h1(doc, "1  引言", page_break_before=True, bookmark=(bm_ids["_Toc_ch1"], "_Toc_ch1"))
    _add_body(
        doc,
        "我国是世界上地质灾害较严重、受威胁人口较多的国家之一，而滑坡是最常见且突发性强的地质灾害类型，严重威胁山区城镇、库区岸坡与交通生命线工程安全。开展高精度、空间稳健且具备物理可解释性的滑坡易发性与风险评价，对科学预测滑坡空间分布格局、指导监测预警布设与防灾减灾规划具有重要意义。",
    )
    _add_body(
        doc,
        f"本报告依托 GeoRisk-Agent 空间智能评估流水线，针对{payload['project'].get('study_area_name') or '研究区'}开展全流程定量滑坡易发性评价：首先在统一空间网格上完成多源环境因子编录与频率比（FR）先验分析；其次构建样本数据集并结合空间分块交叉验证与概率校准训练{payload['model']['name']}模型；随后通过 Pearson 相关性检验、SHAP 归因与五级栅格频率比验证模型精度与工程地质合理性；最后编制高清易发性分区专题图"
        + ("，并进一步叠加降雨工况与承灾体数据完成综合风险区划（Risk=H×V）与分级管控建议。" if is_dual else "，并给出后续扩展至综合风险评价的技术接口与管控建议。"),
    )

    geo = (payload.get("project") or {}).get("geo_stats") or {}
    t1 = next_tbl()
    _add_table_caption(doc, f"表 {t1}  研究区空间范围与运行基础信息", f"Table {t1} Study Area Spatial Extent and Run Metadata")
    meta_rows = [
        ["研究区名称", str(payload["project"].get("study_area_name") or payload["project"]["name"])],
        ["有效评价面积", f"{payload['project']['area_km2']:.2f} km²"],
        ["有效像元数 / 尺寸", f"{payload['project']['valid_pixels'] or '—'}（{payload['project']['width']} × {payload['project']['height']}）" if payload["project"]["width"] else str(payload["project"]["valid_pixels"] or "—")],
        ["参考坐标系 / 分辨率", f"{payload['project']['crs'] or '—'} / {payload['project']['pixel_size']}"],
    ]
    if geo.get("elevation_min") is not None and geo.get("elevation_max") is not None:
        meta_rows.append(["高程范围与均值", f"{geo['elevation_min']:.0f}–{geo['elevation_max']:.0f} m（均值 {geo.get('elevation_mean', 0):.0f} m）"])
    if geo.get("slope_mean") is not None:
        meta_rows.append(["坡度均值与最大值", f"均值 {geo['slope_mean']:.1f}°，最大 {geo.get('slope_max', 0):.1f}°"])
    meta_rows.extend([
        ["评价模式", "易发性 + 综合风险评价（Risk=H×V）" if is_dual else "滑坡易发性专题评价"],
        ["运行编号", str(payload["run_id"])],
    ])
    _add_three_line_table(
        doc,
        ["属性项", "参数值"],
        meta_rows,
        [4.8, 10.6],
        aligns=[WD_ALIGN_PARAGRAPH.CENTER, WD_ALIGN_PARAGRAPH.LEFT],
    )

    # =========================================================================
    # CHAPTER 2: STUDY AREA, DATA SOURCES & FACTOR FR
    # =========================================================================
    _add_h1(doc, "2  研究区概况与数据源", page_break_before=True, bookmark=(bm_ids["_Toc_ch2"], "_Toc_ch2"))
    _add_h2(doc, "2.1  研究区概况", bookmark=(bm_ids["_Toc_2_1"], "_Toc_2_1"))
    _add_body(doc, str(narrative.get("study_area_overview") or ""))

    sa_name = str(payload["project"].get("study_area_name") or "研究区")
    sa_map = (analytics.get("study_area_map") or {}).get("figure_path")
    if sa_map and Path(sa_map).is_file():
        f1 = next_fig()
        _add_embedded_figure(
            doc,
            sa_map,
            f"图 {f1}  {sa_name}高程地貌与历史滑坡分布概况",
            f"Fig. {f1} Topography and Historical Landslide Distribution of the Study Area",
            width_cm=14.6,
        )

    _add_h2(doc, "2.2  数据源与滑坡影响因子体系", bookmark=(bm_ids["_Toc_2_2"], "_Toc_2_2"))
    _add_body(
        doc,
        f"影响因子的科学选取直接决定滑坡易发性评价精度。结合研究区地形地貌、地质构造、水文气象与地表覆盖特征，本次建模共采用 {len(payload['data']['features'])} 项对齐至统一网格的评价因子，详细清单与样本统计见下表。",
    )
    t2 = next_tbl()
    _add_table_caption(doc, f"表 {t2}  评价因子数据类型与网格规格", f"Table {t2} Conditioning Factor Data Types and Grid Specifications")
    _add_three_line_table(
        doc,
        ["序号", "评价因子", "字段标识", "数据类型", "分辨率"],
        [
            [str(idx), item["name"], item["id"], "分类栅格" if item["id"] in {"land_use", "lithology"} else "连续栅格", payload["project"]["pixel_size"]]
            for idx, item in enumerate(payload["data"]["features"], start=1)
        ],
        [1.4, 4.4, 4.4, 2.6, 2.6],
        aligns=[WD_ALIGN_PARAGRAPH.CENTER, WD_ALIGN_PARAGRAPH.LEFT, WD_ALIGN_PARAGRAPH.LEFT, WD_ALIGN_PARAGRAPH.CENTER, WD_ALIGN_PARAGRAPH.CENTER],
        font_size=9.0,
        row_pad_v=36,
    )

    samples = payload["data"]["samples"]
    buf_m = float(samples.get("negative_buffer_m") or 0.0)
    oversamp = str(samples.get("oversampling_method") or "none")
    t3 = next_tbl()
    _add_table_caption(doc, f"表 {t3}  样本构建与数据可用性统计", f"Table {t3} Sample Construction and Data Availability Summary")
    _add_three_line_table(
        doc,
        ["质控项", "统计值或配置说明"],
        [
            ["滑坡正样本 / 非滑坡负样本", f"{samples.get('positive') or 0} / {samples.get('negative') or 0}（总计 {samples.get('total') or 0} 个样本）"],
            ["负样本空间缓冲策略", f"滑坡外 {buf_m:.0f} m 缓冲区采负样本" if buf_m > 0 else "全区非滑坡有效域随机采负样本"],
            ["过采样平衡策略", oversamp.upper() if oversamp not in {"", "none"} else "未启用（1:1 平衡采样）"],
            ["未参与建模因子", "、".join(payload["data"]["unavailable_features"]) or "无"],
        ],
        [4.8, 10.6],
        aligns=[WD_ALIGN_PARAGRAPH.CENTER, WD_ALIGN_PARAGRAPH.LEFT],
        font_size=9.2,
    )

    # 2.3 Dynamic Dual-Column Factor Frequency Ratio (FR)
    if fr_factors:
        _add_h2(doc, "2.3  评价因子频率比（FR）分析", bookmark=(bm_ids["_Toc_2_3"], "_Toc_2_3"))
        _add_body(
            doc,
            "频率比（Frequency Ratio，FR）定量反映各影响因子属性分级区间与滑坡发生的空间相关性。FR > 1 表示该区间滑坡发育密度高于全区平均水平，有利于滑坡发生；FR < 1 表示不利于滑坡发生。连续因子采用 Fisher-Jenks 自然断点法划分为 5 级，坡向按 9 方位划分，分类因子按原始类别统计，计算公式如式(1)所示：",
        )
        eq_fr = (
            _m_r("FR", roman=True)
            + _m_r(" = ")
            + _m_frac(
                _m_frac(_m_sub(_m_r("N"), _m_r("i")), _m_r("N")),
                _m_frac(_m_sub(_m_r("S"), _m_r("i")), _m_r("S")),
            )
        )
        _add_omml_equation(doc, eq_fr, "1")
        _add_body(
            doc,
            "式中，Nᵢ 为第 i 分级区间内滑坡像元数，N 为研究区总滑坡像元数；Sᵢ 为第 i 分级区间像元数，S 为研究区总有效像元数。",
            indent=False,
        )
        t_fr = next_tbl()
        approx_rows = sum(len(f.get("levels") or []) for f in fr_factors) // 2
        _add_table_caption(
            doc,
            f"表 {t_fr}  滑坡影响因子各分级的频率比",
            f"Table {t_fr} Frequency Ratio of Each Classification Level of Landslide Influencing Factors",
            page_break_before=(approx_rows >= 18),
        )
        _add_dual_column_fr_table(doc, fr_factors)

    # =========================================================================
    # CHAPTER 3: METHODOLOGY & VALIDATION PRINCIPLES
    # =========================================================================
    _add_h1(doc, "3  样本构建与方法原理", page_break_before=True, bookmark=(bm_ids["_Toc_ch3"], "_Toc_ch3"))
    _add_h2(doc, "3.1  样本构建与平衡策略", bookmark=(bm_ids["_Toc_3_1"], "_Toc_3_1"))
    _add_body(
        doc,
        "以历史滑坡编录栅格中滑坡像元为正样本（label=1），在全区非滑坡有效域（或设定缓冲区之外）按既定比例抽取非滑坡负样本（label=0），并结合规则空间网格进行分块编号。当样本类别显著失衡时，系统支持按需启用 SMOTE、Borderline-SMOTE 或 ADASYN 过采样方法合成少数类边界样本，以提升模型对高风险滑坡特征的识别灵敏度。",
    )

    _add_h2(doc, "3.2  滑坡易发性预测模型原理", bookmark=(bm_ids["_Toc_3_2"], "_Toc_3_2"))
    model = payload["model"]
    model_id = str(model.get("id") or "random_forest")
    if model_id == "logistic_regression":
        _add_body(
            doc,
            "逻辑回归（Logistic Regression，LR）通过 Sigmoid 连接函数将多元影响因子线性组合映射至 [0, 1] 概率区间，模型结构透明、参数具备清晰统计解释性，其预测概率表达式如式(2)所示：",
        )
        eq_m = (
            _m_r("P(y=1|x) = ")
            + _m_frac(
                _m_r("1"),
                _m_r("1 + exp(-(")
                + _m_sub(_m_r("β"), _m_r("0"))
                + _m_r(" + ")
                + _m_nary("∑", _m_r("j=1"), _m_r("m"), _m_sub(_m_r("β"), _m_r("j")) + _m_sub(_m_r("x"), _m_r("j")))
                + _m_r("))"),
            )
        )
    elif model_id == "mlp":
        _add_body(
            doc,
            "多层感知机（Multilayer Perceptron，MLP）通过多层隐藏神经元、非线性激活函数与反向传播算法学习滑坡与多源致灾因子间的高阶非线性耦合关系，前向预测表达如式(2)所示：",
        )
        eq_m = _m_r("P(y=1|x) = σ(") + _m_sub(_m_r("W"), _m_r("L")) + _m_r(" · φ(…φ(") + _m_sub(_m_r("W"), _m_r("1")) + _m_r("x + ") + _m_sub(_m_r("b"), _m_r("1")) + _m_r(")) + ") + _m_sub(_m_r("b"), _m_r("L")) + _m_r(")")
    else:
        _add_body(
            doc,
            f"本次评价采用 {model['name']} 算法构建滑坡易发性模型。随机森林（Random Forest，RF）基于 Bootstrap 自助重采样与节点特征随机子集训练多棵决策树，并对全部基学习器的正类预测概率取集成均值（式(2)），可有效抑制过拟合并刻画地形、岩性与水文因子的非线性交互效应：",
        )
        eq_m = _m_sub(_m_r("P"), _m_r("RF")) + _m_r("(y=1|x) = ") + _m_frac(_m_r("1"), _m_r("T")) + _m_nary("∑", _m_r("t=1"), _m_r("T"), _m_sub(_m_r("h"), _m_r("t")) + _m_r("(x)"))
    _add_omml_equation(doc, eq_m, "2")

    cv = model["cross_validation"]
    t_cfg = next_tbl()
    _add_table_caption(doc, f"表 {t_cfg}  模型超参数与空间验证配置", f"Table {t_cfg} Model Hyperparameters and Spatial Validation Configuration")
    _add_three_line_table(
        doc,
        ["配置项", "取值"],
        [
            ["主评价模型", str(model["name"])],
            ["模型核心参数", json.dumps(model["parameters"], ensure_ascii=False) if model["parameters"] else "默认参数"],
            ["空间交叉验证", f"{cv.get('folds') or 5} 折空间分块交叉验证（分块 {cv.get('block_rows') or 5} × {cv.get('block_cols') or 5}）"],
            ["概率校准方法", str(cv.get("calibration_method") or "sigmoid_prior_weighted")],
            [
                "易发性分级方式",
                "累计概率分位阈值法（目标占比 45%/25%/15%/10%/5%，同概率归入前级，下一级严格 > 阈值）"
                if str(payload["susceptibility"].get("classification_method") or "quantile") == "quantile"
                else str(payload["susceptibility"].get("classification_method")),
            ],
            ["随机种子", str(model.get("seed") or 42)],
        ],
        [4.8, 10.6],
        aligns=[WD_ALIGN_PARAGRAPH.CENTER, WD_ALIGN_PARAGRAPH.LEFT],
        font_size=9.2,
    )

    _add_h2(doc, "3.3  相关性检验、SHAP 可解释性与显著性检验原理", bookmark=(bm_ids["_Toc_3_3"], "_Toc_3_3"))
    _add_body(
        doc,
        "为诊断因子间多重共线性、揭示黑箱模型的工程地质决策机理并科学比较模型精度差异，分别引入 Pearson 相关系数 r（式(3)）、基于博弈论 Shapley 值的 SHAP 归因算法（式(4)）以及非参数 DeLong 显著性检验（式(5)），并全程采用空间分块交叉验证避免空间自相关引发的精度虚高。",
    )
    eq_r = _m_r("r = ") + _m_frac(
        _m_nary("∑", _m_r("i=1"), _m_r("n"), _m_r("(") + _m_sub(_m_r("x"), _m_r("i")) + _m_r(" - x̄)(") + _m_sub(_m_r("y"), _m_r("i")) + _m_r(" - ȳ)")),
        _m_rad(
            _m_nary("∑", _m_r("i=1"), _m_r("n"), _m_sup(_m_r("(") + _m_sub(_m_r("x"), _m_r("i")) + _m_r(" - x̄)"), _m_r("2")))
            + _m_r(" · ")
            + _m_nary("∑", _m_r("i=1"), _m_r("n"), _m_sup(_m_r("(") + _m_sub(_m_r("y"), _m_r("i")) + _m_r(" - ȳ)"), _m_r("2")))
        ),
    )
    _add_omml_equation(doc, eq_r, "3")

    eq_shap = (
        _m_r("f(x) = ")
        + _m_sub(_m_r("φ"), _m_r("0", roman=True))
        + _m_r(" + ")
        + _m_nary("∑", _m_r("j=1"), _m_r("p"), _m_sub(_m_r("φ"), _m_r("j")) + _m_r("(x)"))
    )
    _add_omml_equation(doc, eq_shap, "4")

    eq_dl = _m_r("Z = ") + _m_frac(
        _m_sub(_m_r("AUC"), _m_r("A")) + _m_r(" - ") + _m_sub(_m_r("AUC"), _m_r("B")),
        _m_rad(_m_r("Var(") + _m_sub(_m_r("AUC"), _m_r("A")) + _m_r(") + Var(") + _m_sub(_m_r("AUC"), _m_r("B")) + _m_r(") - 2Cov(") + _m_sub(_m_r("AUC"), _m_r("A")) + _m_r(", ") + _m_sub(_m_r("AUC"), _m_r("B")) + _m_r(")")),
    )
    _add_omml_equation(doc, eq_dl, "5")

    # =========================================================================
    # CHAPTER 4: EVALUATION RESULTS & ANALYSIS
    # =========================================================================
    _add_h1(doc, "4  评价结果与分析", page_break_before=True, bookmark=(bm_ids["_Toc_ch4"], "_Toc_ch4"))
    _add_h2(doc, "4.1  评价因子相关性检验与重要性评价", bookmark=(bm_ids["_Toc_4_1"], "_Toc_4_1"))
    _add_h3(doc, "4.1.1  评价因子 Pearson 相关性检验", bookmark=(bm_ids["_Toc_4_1_1"], "_Toc_4_1_1"))
    _add_body(doc, str(narrative.get("correlation_analysis") or ""))
    pearson_fig = (analytics.get("pearson") or {}).get("figure_path")
    if pearson_fig and Path(pearson_fig).is_file():
        fp = next_fig()
        _add_embedded_figure(
            doc,
            pearson_fig,
            f"图 {fp}  评价因子 Pearson 相关性检验热力图",
            f"Fig. {fp} Pearson Correlation Heatmap of Landslide Conditioning Factors",
            width_cm=13.8,
        )

    _add_h3(doc, "4.1.2  评价因子重要性与 SHAP 可解释性分析", bookmark=(bm_ids["_Toc_4_1_2"], "_Toc_4_1_2"))
    _add_body(doc, str(narrative.get("shap_analysis") or ""))
    shap_fig = (analytics.get("shap") or {}).get("figure_path")
    if shap_fig and Path(shap_fig).is_file():
        fs = next_fig()
        _add_embedded_figure(
            doc,
            shap_fig,
            f"图 {fs}  评价因子 SHAP 全局重要度排序与样本级蜂群归因分布",
            f"Fig. {fs} Global SHAP Feature Importance and Sample-Level Beeswarm Distribution",
            width_cm=15.0,
        )

    _add_h2(doc, "4.2  模型精度验证与概率校准", bookmark=(bm_ids["_Toc_4_2"], "_Toc_4_2"))
    _add_body(doc, str(narrative.get("validation_analysis") or ""))

    metrics = payload["model"]["metrics"]
    t_val = next_tbl()
    _add_table_caption(doc, f"表 {t_val}  空间交叉验证与概率校准精度指标", f"Table {t_val} Spatial Cross-Validation and Probability Calibration Metrics")
    m_rows = []
    for label, key in (
        ("ROC-AUC", "roc_auc"),
        ("平均精度 AP (PR-AUC)", "average_precision"),
        ("校准 Brier Score", "calibrated_brier"),
        ("校准 LogLoss", "calibrated_log_loss"),
        ("校准预期误差 ECE", "calibrated_ece"),
    ):
        v = metrics.get(key) or {}
        m_rows.append([label, _fmt_num(v.get("mean")), _fmt_num(v.get("std")), _fmt_num(v.get("min")), _fmt_num(v.get("max"))])
    _add_three_line_table(
        doc,
        ["评价指标", "均值", "标准差", "最小值", "最大值"],
        m_rows,
        [4.8, 2.7, 2.7, 2.6, 2.6],
        aligns=[WD_ALIGN_PARAGRAPH.LEFT, WD_ALIGN_PARAGRAPH.CENTER, WD_ALIGN_PARAGRAPH.CENTER, WD_ALIGN_PARAGRAPH.CENTER, WD_ALIGN_PARAGRAPH.CENTER],
    )

    for fig_item in payload.get("figures") or []:
        fpath = Path(fig_item["path"])
        if fpath.name == "01_validation_calibration.png" and fpath.is_file():
            fv = next_fig()
            _add_embedded_figure(doc, fpath, f"图 {fv}  空间交叉验证与概率校准诊断曲线", f"Fig. {fv} Spatial Cross-Validation and Probability Calibration Diagnostics", width_cm=14.8)
        elif fpath.name == "04_roc_pr_curves.png" and fpath.is_file():
            fr_fig = next_fig()
            _add_embedded_figure(doc, fpath, f"图 {fr_fig}  受试者工作特征（ROC）曲线与 PR 曲线", f"Fig. {fr_fig} Receiver Operating Characteristic (ROC) and Precision-Recall Curves", width_cm=14.6)

    # Optional multi-model comparison & DeLong test
    if has_multi:
        _add_h3(doc, "4.2.1  多模型对比与 DeLong 显著性检验", bookmark=(bm_ids["_Toc_4_2_1"], "_Toc_4_2_1"))
        t_mm = next_tbl()
        _add_table_caption(doc, f"表 {t_mm}  多模型空间交叉验证精度对比", f"Table {t_mm} Multi-Model Spatial Cross-Validation Accuracy Comparison")
        _add_three_line_table(
            doc,
            ["候选模型", "空间折均值 AUC±SD", "OOF ROC-AUC", "OOF PR-AUC", "OOF F1"],
            [[m["model_name"], f"{m['auc_mean']:.4f} ± {m['auc_std']:.4f}", f"{m['oof_roc_auc']:.4f}", f"{m['oof_pr_auc']:.4f}", f"{m['oof_f1']:.4f}"] for m in multi["models"]],
            [3.6, 3.8, 2.7, 2.7, 2.6],
        )
        if multi.get("roc_figure_path") and Path(multi["roc_figure_path"]).is_file():
            fm = next_fig()
            _add_embedded_figure(doc, multi["roc_figure_path"], f"图 {fm}  多模型空间交叉验证 ROC 曲线对比", f"Fig. {fm} Multi-Model ROC Curve Comparison", width_cm=13.5)
        if multi.get("delong_tests"):
            t_dl = next_tbl()
            _add_table_caption(doc, f"表 {t_dl}  多模型 ROC-AUC 差异 DeLong 显著性检验", f"Table {t_dl} Pairwise DeLong Significance Test of Model ROC-AUC")
            _add_three_line_table(
                doc,
                ["模型对比组合", "AUC 差值", "DeLong Z 值", "p 值", "显著性结论"],
                [
                    [
                        f"{d['label_a']} vs {d['label_b']}",
                        f"{d['auc_diff']:+.4f}",
                        f"{d['z_stat']:.3f}",
                        f"{d['p_value']:.4f}",
                        "极显著 (p<0.01)" if d["significant_001"] else ("显著 (p<0.05)" if d["significant_005"] else "不显著"),
                    ]
                    for d in multi["delong_tests"]
                ],
                [4.6, 2.4, 2.6, 2.4, 3.4],
            )

    _add_h2(doc, "4.3  易发性分区栅格统计与专题制图", bookmark=(bm_ids["_Toc_4_3"], "_Toc_4_3"))
    susc_text = str(narrative.get("susceptibility_analysis") or "")
    multi_rfr_rows = multi.get("raster_fr_rows") or []
    multi_rfr_stats = multi.get("model_raster_stats") or []
    if multi_rfr_stats and len(multi_rfr_stats) >= 2:
        parts = [
            f"{m['model_name']}高+极高易发区覆盖 {m['high_very_high_landslide_pct']:.2f}% 历史滑坡（极高区 FR={m['very_high_fr']:.3f}）"
            for m in multi_rfr_stats
        ]
        susc_text = (
            susc_text.rstrip()
            + " 同步采用相同的 45%/25%/15%/10%/5% 累计概率分位阈值规则对全部对比模型开展全研究区栅格分区统计对比："
            + "；".join(parts)
            + "。"
        )
    _add_body(doc, susc_text)

    rfr_rows = multi_rfr_rows if multi_rfr_rows else (rfr.get("rows") or [])
    if rfr_rows:
        t_rfr = next_tbl()
        _add_table_caption(doc, f"表 {t_rfr}  模型五级易发性栅格统计与频率比检验", f"Table {t_rfr} Raster Statistics and Frequency Ratio of Susceptibility Classes")
        # Build contiguous merge groups & inter-model dividers by model_name
        merge_groups: list[tuple[int, int]] = []
        group_bottoms: set[int] = set()
        g_start = 0
        for idx in range(1, len(rfr_rows) + 1):
            if idx == len(rfr_rows) or rfr_rows[idx]["model_name"] != rfr_rows[g_start]["model_name"]:
                merge_groups.append((g_start, idx - 1))
                if idx < len(rfr_rows):
                    group_bottoms.add(idx - 1)
                g_start = idx
        _add_three_line_table(
            doc,
            ["模型", "易发性等级", "滑坡栅格数", "滑坡占比 (%)", "分区栅格数", "分区占比 (%)", "频率比"],
            [
                [r["model_name"], r["class_label"], str(r["landslide_pixels"]), f"{r['landslide_pct']:.2f}", str(r["zone_pixels"]), f"{r['zone_pct']:.2f}", f"{r['fr']:.3f}"]
                for r in rfr_rows
            ],
            [2.4, 2.4, 2.2, 2.2, 2.2, 2.2, 1.8],
            aligns=[WD_ALIGN_PARAGRAPH.CENTER, WD_ALIGN_PARAGRAPH.CENTER, WD_ALIGN_PARAGRAPH.RIGHT, WD_ALIGN_PARAGRAPH.RIGHT, WD_ALIGN_PARAGRAPH.RIGHT, WD_ALIGN_PARAGRAPH.RIGHT, WD_ALIGN_PARAGRAPH.RIGHT],
            merge_col0_groups=merge_groups,
            group_bottom_rows=group_bottoms,
            font_size=9.0 if len(rfr_rows) > 5 else 9.5,
            row_pad_v=32 if len(rfr_rows) > 5 else 44,
        )

    model_en_labels = {
        "random_forest": "Random Forest, RF",
        "logistic_regression": "Logistic Regression, LR",
        "mlp": "Multilayer Perceptron, MLP",
        "xgboost": "XGBoost",
    }

    t_cls = next_tbl()
    if multi_rfr_stats and len(multi_rfr_stats) >= 2:
        primary_en = model_en_labels.get(model_id, str(model["name"]))
        _add_table_caption(
            doc,
            f"表 {t_cls}  主评价模型（{model['name']}）五级易发性面积与概率阈值区间",
            f"Table {t_cls} Area and Probability Thresholds of Primary Model ({primary_en})",
        )
    else:
        _add_table_caption(
            doc,
            f"表 {t_cls}  五级易发性面积与概率阈值区间",
            f"Table {t_cls} Area and Probability Thresholds of Five Susceptibility Levels",
        )
    _add_three_line_table(
        doc,
        ["等级", "易发性分区", "像元数", "面积 (km²)", "面积占比", "最低概率", "最高概率"],
        [
            [
                str(r.get("等级编号")),
                str(r.get("易发性等级")),
                str(r.get("像元数")),
                _fmt_num(r.get("面积_km2"), 2),
                str(r.get("面积占比_显示") or "—"),
                _fmt_num(r.get("最低概率"), 4),
                _fmt_num(r.get("最高概率"), 4),
            ]
            for r in payload["susceptibility"]["classes"]
        ],
        [1.3, 2.9, 2.1, 2.3, 2.1, 2.35, 2.35],
        aligns=[WD_ALIGN_PARAGRAPH.CENTER, WD_ALIGN_PARAGRAPH.CENTER, WD_ALIGN_PARAGRAPH.RIGHT, WD_ALIGN_PARAGRAPH.RIGHT, WD_ALIGN_PARAGRAPH.RIGHT, WD_ALIGN_PARAGRAPH.RIGHT, WD_ALIGN_PARAGRAPH.RIGHT],
    )

    multi_maps = [
        m
        for m in multi_rfr_stats
        if m.get("thematic_map_path") and Path(str(m["thematic_map_path"])).is_file()
    ]
    if len(multi_maps) >= 2:
        _add_body(
            doc,
            "为直观对比不同算法在全研究区的空间分区形态差异，依据完全一致的 45%/25%/15%/10%/5% 累计概率分位阈值规则与图面符号规范，分别绘制各对比模型的五级滑坡易发性专题图（如下各图）。总体来看，各模型均识别出沿主干河谷、低高程软岩斜坡及人类工程扰动带的高易发聚集特征；相比之下，随机森林（RF）对历史滑坡高发区边界的刻画更为紧致锐利，高+极高易发区空间聚集度更高，而逻辑回归（LR）与多层感知机（MLP）的空间过渡相对平缓，呈现大尺度宏观地形梯度主导的连续分布格局。",
        )
        for m_item in multi_maps:
            ft = next_fig()
            mid = str(m_item.get("model_id") or "")
            m_name = str(m_item.get("model_name") or mid)
            m_en = model_en_labels.get(mid, m_name)
            _add_embedded_figure(
                doc,
                m_item["thematic_map_path"],
                f"图 {ft}  {sa_name}{m_name}滑坡易发性分区专题图",
                f"Fig. {ft} Landslide Susceptibility Zoning Thematic Map ({m_en})",
                width_cm=14.8,
            )
    elif payload.get("map_image") and Path(payload["map_image"]).is_file():
        ft = next_fig()
        _add_embedded_figure(
            doc,
            payload["map_image"],
            f"图 {ft}  {sa_name}滑坡易发性分区专题图",
            f"Fig. {ft} Landslide Susceptibility Zoning Thematic Map",
            width_cm=15.0,
        )
    for fig_item in payload.get("figures") or []:
        fp = Path(fig_item["path"])
        if fp.name == "02_class_fractions.png" and fp.is_file():
            fc = next_fig()
            _add_embedded_figure(doc, fp, f"图 {fc}  五级易发性面积占比分布", f"Fig. {fc} Area Proportions of Five Susceptibility Levels", width_cm=13.6)

    # =========================================================================
    # CHAPTER 5: DUAL-MODE RISK ASSESSMENT & GOVERNANCE
    # =========================================================================
    _add_h1(doc, "5  地质灾害风险评价与管控（工程扩展章）", page_break_before=True, bookmark=(bm_ids["_Toc_ch5"], "_Toc_ch5"))
    if is_dual:
        _add_h2(doc, "5.1  区域综合风险评价实测结果（Risk = H × V）", bookmark=(bm_ids["_Toc_5_1"], "_Toc_5_1"))
        scenario_lbl = risk_real.get("scenario_label") or risk_real.get("scenario") or "典型降雨设防工况"
        formula = risk_real.get("formula") or "Risk = Hazard × Vulnerability"
        _add_body(
            doc,
            f"基于已接入的危险性与承灾体易损性空间数据，在「{scenario_lbl}」下按公式 {formula} 完成了区域综合风险评价。研究区平均危险性指数 {risk_real.get('mean_hazard', '—')}、平均易损性指数 {risk_real.get('mean_vulnerability', '—')}、平均综合风险指数 {risk_real.get('mean_risk_index', '—')}，其中高与极高风险区合计占比 {risk_real.get('high_and_very_high_risk_pct', '—')}%。",
        )
        c_stats = risk_real.get("class_stats") or []
        if c_stats:
            tr1 = next_tbl()
            _add_table_caption(doc, f"表 {tr1}  {scenario_lbl}综合风险分区面积统计", f"Table {tr1} Comprehensive Risk Zoning Area Statistics")
            _add_three_line_table(
                doc,
                ["风险等级", "像元数", "面积 (km²)", "面积占比 (%)"],
                [[str(c.get("label")), str(c.get("pixels")), f"{float(c.get('area_km2', 0)):.2f}", f"{float(c.get('ratio_pct', 0)):.2f}%"] for c in c_stats],
                [3.8, 3.6, 4.0, 4.0],
                aligns=[WD_ALIGN_PARAGRAPH.CENTER, WD_ALIGN_PARAGRAPH.RIGHT, WD_ALIGN_PARAGRAPH.RIGHT, WD_ALIGN_PARAGRAPH.RIGHT],
            )
        t_stats = risk_real.get("township_risk_stats") or []
        if t_stats:
            tr2 = next_tbl()
            _add_table_caption(doc, f"表 {tr2}  分行政单元综合风险与受威胁人口统计", f"Table {tr2} Township-Level Comprehensive Risk and Exposed Population")
            _add_three_line_table(
                doc,
                ["行政单元", "面积 (km²)", "平均风险指数", "高+极高风险占比", "高风险受威胁人口"],
                [
                    [str(t.get("name")), f"{float(t.get('area_km2', 0)):.2f}", f"{float(t.get('mean_risk_index', 0)):.3f}", f"{float(t.get('high_and_very_high_pct', 0)):.2f}%", str(t.get("estimated_high_risk_population", "—"))]
                    for t in t_stats[:12]
                ],
                [4.6, 2.5, 2.7, 2.9, 2.7],
                aligns=[WD_ALIGN_PARAGRAPH.LEFT, WD_ALIGN_PARAGRAPH.RIGHT, WD_ALIGN_PARAGRAPH.RIGHT, WD_ALIGN_PARAGRAPH.RIGHT, WD_ALIGN_PARAGRAPH.RIGHT],
            )
        _add_h2(doc, "5.2  危险性与易损性叠加矩阵及分级管控", bookmark=(bm_ids["_Toc_5_2"], "_Toc_5_2"))
        tr3 = next_tbl()
        _add_table_caption(doc, f"表 {tr3}  危险性与易损性四级风险叠加矩阵", f"Table {tr3} Four-Level Hazard-Vulnerability Risk Matrix")
        _add_risk_matrix(doc, payload["risk"]["matrix"])
        tr4 = next_tbl()
        _add_table_caption(doc, f"表 {tr4}  区域分级风险管控建议", f"Table {tr4} Tiered Geohazard Risk Governance Recommendations")
        _add_three_line_table(
            doc,
            ["风险管控对象", "建议管控措施"],
            [
                ["极高与高风险区", "优先实施工程治理、避险搬迁核查与 InSAR+GNSS+雨量计专业监测，强降雨预警时严格执行转移避险。"],
                ["中风险区与重点乡镇", "加强汛期群测群防动态巡查，规范切坡建房与工程开挖审批，动态更新隐患点台账。"],
                ["低与极低风险区", "结合国土空间规划落实一般性地质灾害防治要求，重大工程建设前按规范开展危险性评估。"],
            ],
            [4.4, 11.0],
            aligns=[WD_ALIGN_PARAGRAPH.LEFT, WD_ALIGN_PARAGRAPH.LEFT],
        )
    else:
        _add_h2(doc, "5.1  工程风险评价扩展接口说明", bookmark=(bm_ids["_Toc_5_1"], "_Toc_5_1"))
        _add_body(
            doc,
            "依据《地质灾害风险调查评价技术要求（1:50000）》，综合风险评价需在易发性成果基础上进一步接入连续降雨重现期或地震工况数据（危险性评价 H）及受威胁人员、房屋与基础设施调查数据（易损性评价 V），在统一空间网格上按四级矩阵叠加形成综合风险区划。当前数据仅覆盖易发性评价，后续导入承灾体图层后本章节将自动展开实测风险统计。",
        )
        trm = next_tbl()
        _add_table_caption(doc, f"表 {trm}  危险性与易损性四级风险叠加矩阵", f"Table {trm} Four-Level Hazard-Vulnerability Risk Matrix")
        _add_risk_matrix(doc, payload["risk"]["matrix"])

    # =========================================================================
    # CHAPTER 6: CONCLUSIONS, RECOMMENDATIONS & REFERENCES
    # =========================================================================
    _add_h1(doc, "6  结论与防灾建议", page_break_before=True, bookmark=(bm_ids["_Toc_ch6"], "_Toc_ch6"))
    for item in (narrative.get("conclusions") or []):
        _add_body(doc, str(item).replace("**", ""))

    if not is_dual:
        _add_body(
            doc,
            "局限性说明：当前阶段结果反映观测条件下的相对滑坡易发性，不等同于多年年均发生频率；后续补充多年降雨工况与承灾体调查数据后，可在本双模式引擎中无缝升级为区域综合风险区划。",
        )

    _add_h1(doc, "参考文献", bookmark=(bm_ids["_Toc_ref"], "_Toc_ref"))
    refs = [
        "[1] Breiman L. Random forests[J]. Machine Learning, 2001, 45(1): 5-32.",
        "[2] Lundberg S M, Lee S I. A unified approach to interpreting model predictions[C]//Advances in Neural Information Processing Systems (NeurIPS), 2017, 30: 4765-4774.",
        "[3] DeLong E R, DeLong D M, Clarke-Pearson D L. Comparing the areas under two or more correlated receiver operating characteristic curves: a nonparametric approach[J]. Biometrics, 1988, 44(3): 837-845.",
        "[4] Sun X, Xu W. Fast implementation of DeLong's algorithm for comparing the areas under correlated receiver operating characteristic curves[J]. IEEE Signal Processing Letters, 2014, 21(11): 1389-1393.",
        "[5] 中华人民共和国自然资源部. 地质灾害风险调查评价技术要求（1:50000）: DD 2019-08[S]. 北京: 中国标准出版社, 2019.",
    ]
    for ref in refs:
        p = doc.add_paragraph()
        p.paragraph_format.left_indent = Cm(0.74)
        p.paragraph_format.first_line_indent = Cm(-0.74)
        p.paragraph_format.line_spacing = 1.3
        p.paragraph_format.space_before = Pt(2)
        p.paragraph_format.space_after = Pt(2)
        r = p.add_run(ref)
        _set_run_font(r, size_pt=9.5, color=TEXT_DARK)

    # =========================================================================
    # APPENDIX: TRACEABILITY
    # =========================================================================
    _add_h1(doc, "附  录  运行参数与成果文件溯源", page_break_before=True, bookmark=(bm_ids["_Toc_app"], "_Toc_app"))
    _add_table_caption(doc, "表 A.1  数据来源、质量记录与评价状态", "Table A.1 Data Provenance, Quality Warnings, and Evaluation Status")
    _add_three_line_table(
        doc,
        ["记录项", "详细内容"],
        [
            ["参考坐标系", str(payload["project"]["crs"] or "未提供")],
            ["数据目录", str(payload["project"]["data_dir"] or "未提供")],
            ["滑坡编目栅格", str(payload["data"]["landslide_inventory"] or "未提供")],
            ["缺失评价因子", "、".join(payload["data"]["unavailable_features"]) or "无"],
            ["质量警告记录", "；".join(payload["data"]["quality_warnings"]) or "无"],
            ["易发性 / 风险状态", f"易发性：{payload['status']['susceptibility']}；危险性：{payload['status']['hazard']}；易损性：{payload['status']['vulnerability']}；风险：{payload['status']['risk']}"],
        ],
        [4.2, 11.2],
        aligns=[WD_ALIGN_PARAGRAPH.CENTER, WD_ALIGN_PARAGRAPH.LEFT],
        font_size=9.0,
    )
