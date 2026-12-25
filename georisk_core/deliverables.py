from __future__ import annotations

import json
import shutil
import time
from pathlib import Path
from typing import Any

from .project_store import ProjectStore


def parse_docx_blocks(docx_path: Path) -> list[dict[str, Any]]:
    """Extract headings, paragraphs, and tables from a Word .docx file."""
    blocks: list[dict[str, Any]] = []
    try:
        from docx import Document
        from docx.oxml.table import CT_Tbl
        from docx.oxml.text.paragraph import CT_P
        from docx.table import Table
        from docx.text.paragraph import Paragraph

        doc = Document(str(docx_path))
        for child in doc.element.body.iterchildren():
            if isinstance(child, CT_P):
                para = Paragraph(child, doc)
                txt = para.text.strip()
                if not txt:
                    continue
                style_name = (para.style.name or "").lower() if para.style else ""
                if "heading 1" in style_name or "title" in style_name:
                    blocks.append({"type": "h1", "text": txt})
                elif "heading 2" in style_name or "heading 3" in style_name:
                    blocks.append({"type": "h2", "text": txt})
                else:
                    blocks.append({"type": "p", "text": txt})
            elif isinstance(child, CT_Tbl):
                tbl = Table(child, doc)
                rows = [[cell.text.strip() for cell in row.cells] for row in tbl.rows]
                if rows:
                    blocks.append({"type": "table", "rows": rows[:40]})
            if len(blocks) >= 140:
                break
    except Exception as exc:
        blocks = [{"type": "p", "text": f"报告在线解析失败（可直接下载原文件查看）：{exc}"}]
    return blocks


FIGURE_LABELS = {
    "04_roc_pr_curves.png": "ROC / PR 验证曲线",
    "03_feature_importance.png": "致灾因子重要性排序",
    "02_class_fractions.png": "五级易发性面积占比",
    "01_validation_calibration.png": "概率校准与验证诊断",
}


class DeliverablesService:
    """Separates live tool drafts from formally adopted, versioned project deliverables."""

    def __init__(self, store: ProjectStore) -> None:
        self.store = store

    def _registry_path(self, project_id: str) -> Path:
        out = self.store.project_dir(project_id) / "outputs"
        out.mkdir(parents=True, exist_ok=True)
        return out / "deliverables_registry.json"

    def _adopted_root(self, project_id: str) -> Path:
        root = self.store.project_dir(project_id) / "outputs" / "adopted"
        root.mkdir(parents=True, exist_ok=True)
        return root

    def _read_registry(self, project_id: str) -> dict[str, Any]:
        rp = self._registry_path(project_id)
        if not rp.is_file():
            return {"adopted": []}
        try:
            data = json.loads(rp.read_text(encoding="utf-8"))
            if isinstance(data, dict) and isinstance(data.get("adopted"), list):
                return data
        except json.JSONDecodeError:
            pass
        return {"adopted": []}

    def _write_registry(self, project_id: str, data: dict[str, Any]) -> None:
        rp = self._registry_path(project_id)
        tmp = rp.with_suffix(".json.tmp")
        tmp.write_text(json.dumps(data, ensure_ascii=False, indent=2), encoding="utf-8")
        tmp.replace(rp)

    def find_latest_report(self, project_id: str) -> Path | None:
        pdir = self.store.project_dir(project_id)
        reports_dir = pdir / "outputs" / "susceptibility_run" / "reports"
        if not reports_dir.is_dir():
            return None
        preferred = reports_dir / "地质灾害评价报告.docx"
        if preferred.is_file():
            return preferred
        docx_files = sorted(reports_dir.glob("*.docx"), key=lambda p: p.stat().st_mtime, reverse=True)
        return docx_files[0] if docx_files else None

    def _scan_drafts(self, project_id: str) -> list[dict[str, Any]]:
        pdir = self.store.project_dir(project_id)
        drafts: list[dict[str, Any]] = []

        report_docx = self.find_latest_report(project_id)
        if report_docx is not None:
            st = report_docx.stat()
            drafts.append({
                "source_key": "report_docx",
                "id": "report_docx",
                "name": report_docx.name,
                "kind": "report",
                "kind_label": "评估报告",
                "summary": f"Word 评价报告（{max(1, round(st.st_size / 1024))} KB）",
                "updated_at": int(st.st_mtime),
                "fingerprint": f"report:{int(st.st_mtime)}:{st.st_size}",
                "download_url": f"/georisk/api/projects/{project_id}/report-download",
                "action": "report",
            })

        cand_path = pdir / "outputs" / "insar_candidates.geojson"
        if cand_path.is_file():
            st = cand_path.stat()
            fc = json.loads(cand_path.read_text(encoding="utf-8"))
            feats = fc.get("features", [])
            conf = sum(1 for f in feats if (f.get("properties") or {}).get("review_status") == "confirmed")
            pend = sum(1 for f in feats if (f.get("properties") or {}).get("review_status", "pending") == "pending")
            drafts.append({
                "source_key": "insar_candidates",
                "id": "insar_candidates",
                "name": "InSAR 活动滑坡复核台账.geojson",
                "kind": "inventory",
                "kind_label": "隐患台账",
                "summary": f"共 {len(feats)} 处候选靶区（已确认 {conf} 处 · 待复核 {pend} 处）",
                "updated_at": int(st.st_mtime),
                "fingerprint": f"insar:{int(st.st_mtime)}:{st.st_size}:{conf}",
                "download_url": f"/georisk/api/projects/{project_id}/geojson/output%3Ainsar_candidates",
                "action": "dossier",
            })

        stats_path = pdir / "outputs" / "last_stats_roi.geojson"
        if stats_path.is_file():
            st = stats_path.stat()
            drafts.append({
                "source_key": "last_stats_roi",
                "id": "last_stats_roi",
                "name": "多 GIS 联合空间统计区.geojson",
                "kind": "inventory",
                "kind_label": "空间统计",
                "summary": "最近一次多图层联合空间统计边界与汇总结果",
                "updated_at": int(st.st_mtime),
                "fingerprint": f"stats:{int(st.st_mtime)}:{st.st_size}",
                "download_url": f"/georisk/api/projects/{project_id}/geojson/output%3Alast_stats_roi",
                "action": "stats",
            })

        ov_dir = pdir / "outputs" / "overlays"
        if ov_dir.is_dir():
            pngs = sorted(ov_dir.glob("*.png"))
            if pngs:
                ov_names = [p.stem for p in pngs]
                latest_ts = max(int(p.stat().st_mtime) for p in pngs)
                drafts.append({
                    "source_key": "spatial_overlays",
                    "id": "spatial_overlays",
                    "name": "专题空间栅格图层组",
                    "kind": "layer",
                    "kind_label": "专题图层",
                    "summary": "已发布图层：" + " / ".join(ov_names),
                    "updated_at": latest_ts,
                    "fingerprint": f"overlays:{latest_ts}:{','.join(ov_names)}",
                    "download_url": None,
                    "action": "map",
                })
        return drafts

    def list_deliverables(self, project_id: str) -> dict[str, Any]:
        reg = self._read_registry(project_id)
        adopted_list: list[dict[str, Any]] = reg.get("adopted", [])
        drafts = self._scan_drafts(project_id)

        adopted_by_source: dict[str, dict[str, Any]] = {
            item["source_key"]: item for item in adopted_list if item.get("source_key")
        }
        enriched_drafts = []
        for d in drafts:
            rec = adopted_by_source.get(d["source_key"])
            latest_ver = rec["versions"][-1] if rec and rec.get("versions") else None
            enriched_drafts.append({
                **d,
                "already_adopted": bool(latest_ver and latest_ver.get("fingerprint") == d["fingerprint"]),
                "latest_version": latest_ver["version"] if latest_ver else 0,
            })

        # Decorate adopted version download/preview URLs dynamically
        decorated_adopted = []
        for item in adopted_list:
            did = item["deliverable_id"]
            versions = []
            for v in item.get("versions", []):
                ver = int(v["version"])
                v_copy = {
                    **v,
                    "download_url": (
                        f"/georisk/api/projects/{project_id}/deliverables/adopted/{did}/v{ver}/download"
                        if v.get("primary_file")
                        else None
                    ),
                    "preview_url": (
                        f"/georisk/api/projects/{project_id}/deliverables/adopted/{did}/v{ver}/preview"
                        if item.get("kind") == "report"
                        else None
                    ),
                }
                versions.append(v_copy)
            if versions:
                decorated_adopted.append({
                    **item,
                    "versions": list(reversed(versions)),  # newest first
                    "latest_version": versions[-1]["version"],
                    "updated_at": versions[-1]["adopted_at"],
                })

        return {
            "project_id": project_id,
            "drafts": enriched_drafts,
            "adopted": decorated_adopted,
            # Backwards-compatible flat list for existing callers
            "deliverables": enriched_drafts,
        }

    def adopt_draft(
        self,
        project_id: str,
        *,
        source_key: str,
        title: str | None = None,
        note: str = "",
        adopted_by: str = "unknown",
        session_id: str | None = None,
    ) -> dict[str, Any]:
        drafts = {d["source_key"]: d for d in self._scan_drafts(project_id)}
        draft = drafts.get(source_key)
        if not draft:
            raise FileNotFoundError(f"当前研究区暂无可采纳的产出：{source_key}")

        pdir = self.store.project_dir(project_id)
        reg = self._read_registry(project_id)
        adopted_list: list[dict[str, Any]] = reg.setdefault("adopted", [])

        existing = next((x for x in adopted_list if x.get("source_key") == source_key), None)
        if existing is None:
            existing = {
                "deliverable_id": source_key,
                "source_key": source_key,
                "title": (title or draft["name"]).strip() or draft["name"],
                "kind": draft["kind"],
                "kind_label": draft["kind_label"],
                "action": draft["action"],
                "versions": [],
            }
            adopted_list.append(existing)
        elif title and title.strip():
            existing["title"] = title.strip()

        next_ver = max((int(v.get("version", 0)) for v in existing["versions"]), default=0) + 1
        snap_dir = self._adopted_root(project_id) / existing["deliverable_id"] / f"v{next_ver}"
        snap_dir.mkdir(parents=True, exist_ok=True)

        primary_file: str | None = None
        extra_files: list[str] = []

        if source_key == "report_docx":
            src_docx = self.find_latest_report(project_id)
            if src_docx is None:
                raise FileNotFoundError("未找到 Word 评价报告文件")
            shutil.copy2(src_docx, snap_dir / src_docx.name)
            primary_file = src_docx.name
            eval_json = pdir / "outputs" / "susceptibility_run" / "reports" / "evaluation_summary.json"
            if eval_json.is_file():
                shutil.copy2(eval_json, snap_dir / "evaluation_summary.json")
                extra_files.append("evaluation_summary.json")
            fig_dir = pdir / "outputs" / "susceptibility_run" / "figures"
            if fig_dir.is_dir():
                snap_figs = snap_dir / "figures"
                snap_figs.mkdir(parents=True, exist_ok=True)
                for fn in FIGURE_LABELS:
                    fp = fig_dir / fn
                    if fp.is_file():
                        shutil.copy2(fp, snap_figs / fn)
                        extra_files.append(f"figures/{fn}")
        elif source_key == "insar_candidates":
            src = pdir / "outputs" / "insar_candidates.geojson"
            shutil.copy2(src, snap_dir / "insar_candidates.geojson")
            primary_file = "insar_candidates.geojson"
            rev = pdir / "outputs" / "landslide_reviews.json"
            if rev.is_file():
                shutil.copy2(rev, snap_dir / "landslide_reviews.json")
                extra_files.append("landslide_reviews.json")
        elif source_key == "last_stats_roi":
            src = pdir / "outputs" / "last_stats_roi.geojson"
            shutil.copy2(src, snap_dir / "last_stats_roi.geojson")
            primary_file = "last_stats_roi.geojson"
        elif source_key == "spatial_overlays":
            ov_dir = pdir / "outputs" / "overlays"
            manifest = []
            for p in sorted(ov_dir.glob("*.json")):
                shutil.copy2(p, snap_dir / p.name)
                manifest.append(p.stem)
            (snap_dir / "layers_manifest.json").write_text(
                json.dumps({"layers": manifest, "captured_at": int(time.time())}, ensure_ascii=False, indent=2),
                encoding="utf-8",
            )
            primary_file = "layers_manifest.json"

        ver_record = {
            "version": next_ver,
            "version_label": f"v{next_ver}",
            "note": (note or "").strip() or f"采纳为正式成果 v{next_ver}",
            "summary": draft["summary"],
            "fingerprint": draft["fingerprint"],
            "adopted_by": adopted_by,
            "adopted_at": int(time.time()),
            "session_id": session_id,
            "primary_file": primary_file,
            "extra_files": extra_files,
        }
        existing["versions"].append(ver_record)
        self._write_registry(project_id, reg)
        return {
            "ok": True,
            "deliverable_id": existing["deliverable_id"],
            "title": existing["title"],
            "version": ver_record,
        }

    def _version_dir(self, project_id: str, deliverable_id: str, version: int) -> tuple[dict[str, Any], dict[str, Any], Path]:
        reg = self._read_registry(project_id)
        item = next((x for x in reg.get("adopted", []) if x.get("deliverable_id") == deliverable_id), None)
        if not item:
            raise FileNotFoundError(f"已采纳成果不存在：{deliverable_id}")
        ver_rec = next((v for v in item.get("versions", []) if int(v.get("version", 0)) == int(version)), None)
        if not ver_rec:
            raise FileNotFoundError(f"版本不存在：{deliverable_id} v{version}")
        snap_dir = self._adopted_root(project_id) / deliverable_id / f"v{int(version)}"
        if not snap_dir.is_dir():
            raise FileNotFoundError("归档快照目录缺失")
        return item, ver_rec, snap_dir

    def preview_adopted_report(self, project_id: str, deliverable_id: str, version: int) -> dict[str, Any]:
        item, ver_rec, snap_dir = self._version_dir(project_id, deliverable_id, version)
        primary = ver_rec.get("primary_file")
        docx_path = (snap_dir / primary) if primary else None
        blocks = parse_docx_blocks(docx_path) if docx_path and docx_path.is_file() else []
        eval_path = snap_dir / "evaluation_summary.json"
        evaluation = json.loads(eval_path.read_text(encoding="utf-8")) if eval_path.is_file() else None
        figures = []
        fig_dir = snap_dir / "figures"
        if fig_dir.is_dir():
            for fn, label in FIGURE_LABELS.items():
                fp = fig_dir / fn
                if fp.is_file():
                    figures.append({
                        "filename": fn,
                        "label": label,
                        "url": f"/georisk/api/projects/{project_id}/deliverables/adopted/{deliverable_id}/v{version}/figures/{fn}",
                    })
        return {
            "exists": bool(docx_path and docx_path.is_file()),
            "is_adopted": True,
            "deliverable_id": deliverable_id,
            "version": int(version),
            "version_label": ver_rec.get("version_label", f"v{version}"),
            "adopted_by": ver_rec.get("adopted_by"),
            "adopted_at": ver_rec.get("adopted_at"),
            "note": ver_rec.get("note", ""),
            "filename": f"{item['title']} ({ver_rec.get('version_label', f'v{version}')})",
            "updated_at": ver_rec.get("adopted_at"),
            "download_url": f"/georisk/api/projects/{project_id}/deliverables/adopted/{deliverable_id}/v{version}/download",
            "blocks": blocks,
            "evaluation": evaluation,
            "figures": figures,
        }

    def get_adopted_primary_file(self, project_id: str, deliverable_id: str, version: int) -> tuple[Path, str]:
        _, ver_rec, snap_dir = self._version_dir(project_id, deliverable_id, version)
        primary = ver_rec.get("primary_file")
        if not primary:
            raise FileNotFoundError("该版本无可下载文件")
        fp = (snap_dir / primary).resolve()
        if not str(fp).startswith(str(snap_dir.resolve())) or not fp.is_file():
            raise FileNotFoundError("归档文件不存在")
        stem = fp.stem
        dl_name = f"{stem}_v{int(version)}{fp.suffix}"
        return fp, dl_name

    def get_adopted_figure(self, project_id: str, deliverable_id: str, version: int, filename: str) -> Path:
        if "/" in filename or "\\" in filename or ".." in filename:
            raise ValueError("非法文件名")
        _, _, snap_dir = self._version_dir(project_id, deliverable_id, version)
        fp = (snap_dir / "figures" / filename).resolve()
        if not fp.is_file():
            raise FileNotFoundError("归档图表不存在")
        return fp

    def delete_adopted_version(self, project_id: str, deliverable_id: str, version: int) -> dict[str, Any]:
        reg = self._read_registry(project_id)
        adopted_list = reg.get("adopted", [])
        item = next((x for x in adopted_list if x.get("deliverable_id") == deliverable_id), None)
        if not item:
            raise FileNotFoundError(f"已采纳成果不存在：{deliverable_id}")
        before = len(item.get("versions", []))
        item["versions"] = [v for v in item.get("versions", []) if int(v.get("version", 0)) != int(version)]
        if len(item["versions"]) == before:
            raise FileNotFoundError(f"版本不存在：{deliverable_id} v{version}")
        snap_dir = self._adopted_root(project_id) / deliverable_id / f"v{int(version)}"
        if snap_dir.is_dir():
            shutil.rmtree(snap_dir, ignore_errors=True)
        if not item["versions"]:
            reg["adopted"] = [x for x in adopted_list if x.get("deliverable_id") != deliverable_id]
        self._write_registry(project_id, reg)
        return {"ok": True, "deliverable_id": deliverable_id, "deleted_version": int(version)}
