from __future__ import annotations

import json
import math
from pathlib import Path
from typing import Any

import numpy as np
import pandas as pd
from scipy import stats as sp_stats

from .config import GeoRiskSettings
from .project_store import ProjectStore

TABULAR_EXTS = {".csv", ".tsv", ".xlsx", ".xls", ".geojson", ".json"}

BUILTIN_ALIASES: dict[str, tuple[str, str]] = {
    "project:landslides": ("vectors/landslides.geojson", "研究区历史滑坡隐患点台账"),
    "project:townships": ("vectors/townships.geojson", "研究区乡镇行政区统计表"),
    "project:faults": ("vectors/faults.geojson", "研究区断裂带矢量属性表"),
    "project:insar_candidates": ("outputs/insar_candidates.geojson", "InSAR 形变异常滑坡靶区清单"),
    "project:model_comparison": ("outputs/model_comparison.csv", "易发性模型交叉验证对比表"),
}


def _safe_val(v: Any) -> Any:
    if v is None:
        return None
    if isinstance(v, (bool, np.bool_)):
        return bool(v)
    if isinstance(v, (int, np.integer)):
        return int(v)
    if isinstance(v, (float, np.floating)):
        fv = float(v)
        if not math.isfinite(fv):
            return None
        return round(fv, 6)
    if isinstance(v, (pd.Timestamp,)):
        if pd.isna(v):
            return None
        return v.isoformat(sep=" ", timespec="seconds").replace(" 00:00:00", "")
    try:
        if pd.isna(v):
            return None
    except Exception:
        pass
    if isinstance(v, (list, dict)):
        return v
    return str(v)


def _round_opt(v: Any, digits: int = 4) -> float | None:
    if v is None:
        return None
    try:
        fv = float(v)
    except (TypeError, ValueError):
        return None
    if not math.isfinite(fv):
        return None
    return round(fv, digits)


def _extract_centroid(geom: dict[str, Any] | None) -> tuple[float | None, float | None]:
    if not isinstance(geom, dict):
        return None, None
    gtype = geom.get("type")
    coords = geom.get("coordinates")
    if not coords:
        return None, None
    if gtype == "Point" and isinstance(coords, list) and len(coords) >= 2:
        return _round_opt(coords[0], 6), _round_opt(coords[1], 6)
    pts: list[tuple[float, float]] = []

    def _collect(obj: Any) -> None:
        if isinstance(obj, list) and len(obj) >= 2 and isinstance(obj[0], (int, float)) and isinstance(obj[1], (int, float)):
            pts.append((float(obj[0]), float(obj[1])))
        elif isinstance(obj, list):
            for item in obj:
                _collect(item)

    _collect(coords)
    if not pts:
        return None, None
    xs = [p[0] for p in pts]
    ys = [p[1] for p in pts]
    return _round_opt(sum(xs) / len(xs), 6), _round_opt(sum(ys) / len(ys), 6)


def _parse_col_list(raw: str | list[str] | None) -> list[str]:
    if raw is None:
        return []
    if isinstance(raw, list):
        return [str(x).strip() for x in raw if str(x).strip()]
    s = str(raw).strip()
    if not s:
        return []
    if s.startswith("["):
        try:
            parsed = json.loads(s)
            if isinstance(parsed, list):
                return [str(x).strip() for x in parsed if str(x).strip()]
        except Exception:
            pass
    return [part.strip() for part in s.split(",") if part.strip()]


class DataAnalysisService:
    """Safe, workspace-sandboxed tabular & geospatial attribute analysis engine."""

    def __init__(self, settings: GeoRiskSettings, store: ProjectStore) -> None:
        self.settings = settings
        self.store = store

    def _assert_inside_data_root(self, fp: Path) -> Path:
        resolved = fp.expanduser().resolve()
        root = self.settings.data_root.resolve()
        try:
            resolved.relative_to(root)
        except ValueError as exc:
            raise ValueError(f"仅允许分析 GeoRisk 工作区数据目录内的文件：{fp}") from exc
        if not resolved.is_file():
            raise FileNotFoundError(f"数据文件不存在：{fp}")
        return resolved

    def resolve_source(self, file_path: str, project_id: str | None = None) -> tuple[Path, str]:
        pdir = self.store.project_dir(project_id)
        raw = str(file_path or "").strip()
        if not raw:
            raise ValueError("请提供数据文件路径或项目数据集别名（如 project:landslides）")

        key = raw.lower()
        if key in BUILTIN_ALIASES:
            rel, label = BUILTIN_ALIASES[key]
            target = pdir / rel
            return self._assert_inside_data_root(target), label

        cand = Path(raw)
        if cand.is_absolute():
            rp = self._assert_inside_data_root(cand)
            return rp, rp.name

        # Search relative candidates inside project and data_root
        search_roots = [
            pdir / "outputs" / "chat_uploads",
            pdir / "outputs",
            pdir / "vectors",
            pdir,
            self.settings.data_root,
        ]
        for base in search_roots:
            direct = base / raw
            if direct.is_file():
                rp = self._assert_inside_data_root(direct)
                return rp, rp.name

        # Fallback: basename match inside chat_uploads & artifacts
        fname = Path(raw).name
        for folder in [pdir / "outputs" / "chat_uploads", pdir / "outputs" / "artifacts", self.settings.data_root / "kb"]:
            if not folder.exists():
                continue
            matches = sorted(
                (p for p in folder.rglob(fname) if p.is_file()),
                key=lambda p: p.stat().st_mtime,
                reverse=True,
            )
            if matches:
                rp = self._assert_inside_data_root(matches[0])
                return rp, rp.name

        raise FileNotFoundError(f"未找到数据文件：{raw}（可先调用 data_list_sources 查看可用数据源）")

    def list_sources(self, project_id: str | None = None) -> dict[str, Any]:
        pdir = self.store.project_dir(project_id)
        builtin: list[dict[str, Any]] = []
        for alias, (rel, desc) in BUILTIN_ALIASES.items():
            fp = pdir / rel
            if fp.is_file():
                builtin.append({
                    "alias": alias,
                    "description": desc,
                    "filename": fp.name,
                    "file_path": str(fp),
                    "size_bytes": fp.stat().st_size,
                })

        uploads: list[dict[str, Any]] = []
        up_dir = pdir / "outputs" / "chat_uploads"
        if up_dir.is_dir():
            for fp in sorted(up_dir.iterdir(), key=lambda p: p.stat().st_mtime, reverse=True):
                if fp.is_file() and fp.suffix.lower() in TABULAR_EXTS:
                    uploads.append({
                        "filename": fp.name,
                        "file_path": str(fp),
                        "ext": fp.suffix.lower(),
                        "size_bytes": fp.stat().st_size,
                    })
                if len(uploads) >= 25:
                    break

        return {
            "project_id": pdir.name,
            "builtin_sources": builtin,
            "uploaded_data_files": uploads,
        }

    def load_dataframe(self, fp: Path, sheet_name: str | None = None) -> tuple[pd.DataFrame, dict[str, Any]]:
        ext = fp.suffix.lower()
        meta: dict[str, Any] = {
            "file_path": str(fp),
            "filename": fp.name,
            "format": ext.lstrip("."),
            "size_bytes": fp.stat().st_size,
        }

        if ext in {".csv", ".tsv"}:
            sep = "\t" if ext == ".tsv" else None
            last_err: Exception | None = None
            df: pd.DataFrame | None = None
            for enc in ("utf-8-sig", "utf-8", "gb18030", "latin1"):
                try:
                    if sep is not None:
                        df = pd.read_csv(fp, sep=sep, encoding=enc)
                    else:
                        df = pd.read_csv(fp, sep=None, engine="python", encoding=enc)
                    meta["encoding"] = enc
                    break
                except Exception as exc:
                    last_err = exc
            if df is None:
                raise ValueError(f"无法读取 CSV/TSV 文件：{last_err}")
        elif ext in {".xlsx", ".xls"}:
            xls = pd.ExcelFile(fp)
            sheets = list(xls.sheet_names)
            target_sheet = sheet_name if (sheet_name and sheet_name in sheets) else (sheets[0] if sheets else 0)
            df = pd.read_excel(xls, sheet_name=target_sheet)
            meta["sheets"] = sheets
            meta["active_sheet"] = str(target_sheet)
        elif ext == ".geojson":
            raw = json.loads(fp.read_text(encoding="utf-8"))
            feats = raw.get("features") or []
            rows: list[dict[str, Any]] = []
            for f in feats:
                if not isinstance(f, dict):
                    continue
                props = dict(f.get("properties") or {})
                lon, lat = _extract_centroid(f.get("geometry"))
                if lon is not None and "_lon" not in props:
                    props["_lon"] = lon
                if lat is not None and "_lat" not in props:
                    props["_lat"] = lat
                rows.append(props)
            df = pd.DataFrame(rows)
            meta["feature_count"] = len(feats)
        elif ext == ".json":
            raw = json.loads(fp.read_text(encoding="utf-8"))
            if isinstance(raw, list):
                df = pd.DataFrame(raw)
            elif isinstance(raw, dict):
                if isinstance(raw.get("features"), list):
                    rows = [dict(f.get("properties") or {}) for f in raw["features"] if isinstance(f, dict)]
                    df = pd.DataFrame(rows)
                else:
                    found = None
                    for k in ("rows", "data", "records", "items"):
                        if isinstance(raw.get(k), list):
                            found = raw[k]
                            break
                    df = pd.DataFrame(found if found is not None else [raw])
            else:
                raise ValueError("JSON 数据格式不支持表格化")
        else:
            raise ValueError(f"暂不支持的数据文件格式：{ext}（支持 CSV / TSV / XLSX / GeoJSON / JSON）")

        # Clean column names
        df.columns = [str(c).strip() for c in df.columns]
        return df, meta

    def _infer_column_kind(self, s: pd.Series) -> tuple[str, pd.Series | None]:
        if pd.api.types.is_bool_dtype(s):
            return "categorical", None
        if pd.api.types.is_numeric_dtype(s):
            return "numeric", None
        if pd.api.types.is_datetime64_any_dtype(s):
            return "datetime", s
        non_null = s.dropna()
        if non_null.empty:
            return "text", None
        # Check if numeric stored as strings
        as_num = pd.to_numeric(non_null, errors="coerce")
        if as_num.notna().mean() >= 0.9:
            return "numeric", None
        # Check if datetime stored as strings (avoid treating plain short numbers/IDs as dates)
        sample = non_null.astype(str).head(40)
        looks_date = sample.str.contains(r"^\d{4}[-/年]\d{1,2}(?:[-/月]\d{1,2})?", regex=True).mean()
        if looks_date >= 0.7:
            parsed = pd.to_datetime(s, errors="coerce")
            if parsed.notna().sum() >= max(2, int(len(non_null) * 0.7)):
                return "datetime", parsed
        uniq = int(non_null.nunique(dropna=True))
        if uniq <= 25 or (len(non_null) >= 10 and uniq / len(non_null) <= 0.35):
            return "categorical", None
        return "text", None

    def profile(
        self,
        file_path: str,
        sheet_name: str | None = None,
        project_id: str | None = None,
    ) -> dict[str, Any]:
        fp, label = self.resolve_source(file_path, project_id=project_id)
        df, meta = self.load_dataframe(fp, sheet_name=sheet_name)
        meta["label"] = label
        n_rows = int(len(df))
        n_cols = int(len(df.columns))

        col_profiles: list[dict[str, Any]] = []
        num_cols: list[str] = []
        dt_cols: list[str] = []
        cat_cols: list[str] = []

        for col in df.columns:
            s = df[col]
            missing = int(s.isna().sum())
            kind, dt_parsed = self._infer_column_kind(s)
            info: dict[str, Any] = {
                "name": col,
                "kind": kind,
                "missing_count": missing,
                "missing_pct": round((missing / n_rows) * 100, 2) if n_rows else 0.0,
                "unique_count": int(s.nunique(dropna=True)),
            }
            if kind == "numeric":
                num_cols.append(col)
                ns = pd.to_numeric(s, errors="coerce").dropna()
                if not ns.empty:
                    info.update({
                        "min": _round_opt(ns.min()),
                        "p25": _round_opt(ns.quantile(0.25)),
                        "median": _round_opt(ns.median()),
                        "mean": _round_opt(ns.mean()),
                        "p75": _round_opt(ns.quantile(0.75)),
                        "max": _round_opt(ns.max()),
                        "std": _round_opt(ns.std(ddof=1) if len(ns) > 1 else 0.0),
                        "sum": _round_opt(ns.sum()),
                    })
            elif kind == "datetime":
                dt_cols.append(col)
                ds = (dt_parsed if dt_parsed is not None else pd.to_datetime(s, errors="coerce")).dropna()
                if not ds.empty:
                    info["min"] = _safe_val(ds.min())
                    info["max"] = _safe_val(ds.max())
                    info["span_days"] = int((ds.max() - ds.min()).days)
            elif kind == "categorical":
                cat_cols.append(col)
                vc = s.dropna().astype(str).value_counts().head(8)
                total_non_null = max(1, int(s.notna().sum()))
                info["top_values"] = [
                    {"value": str(k), "count": int(v), "pct": round(int(v) / total_non_null * 100, 1)}
                    for k, v in vc.items()
                ]
            col_profiles.append(info)

        suggestions: list[str] = []
        if dt_cols and num_cols:
            suggestions.append(
                f"检测到时间列（{dt_cols[0]}）与 {len(num_cols)} 个数值列，可用 timeseries 做多序列对比或双 Y 轴柱折组合图（如降雨量+位移）。"
            )
        if len(num_cols) >= 3:
            suggestions.append(
                f"检测到 {len(num_cols)} 个数值列，可用 correlation 计算相关性矩阵并绘制热力图，或用 regression 做双变量拟合。"
            )
        if cat_cols and num_cols:
            suggestions.append(
                f"检测到分类列（{', '.join(cat_cols[:3])}），可用 group_by 分组统计、distribution 分组箱线图，或用 dashboard 看板联动筛选。"
            )
        if num_cols:
            suggestions.append(f"可用 anomalies（IQR / MAD）检测关键数值列（如 {num_cols[0]}）的异常记录。")

        sample_rows = [
            {col: _safe_val(row[col]) for col in df.columns}
            for _, row in df.head(5).iterrows()
        ]

        return {
            "ok": True,
            "source": meta,
            "row_count": n_rows,
            "col_count": n_cols,
            "numeric_columns": num_cols,
            "datetime_columns": dt_cols,
            "categorical_columns": cat_cols,
            "columns": col_profiles,
            "sample_rows": sample_rows,
            "suggested_analyses": suggestions,
        }

    def _apply_filters(self, df: pd.DataFrame, filters: list[dict[str, Any]] | None) -> pd.DataFrame:
        if not filters:
            return df
        mask = pd.Series(True, index=df.index)
        for f in filters:
            if not isinstance(f, dict):
                continue
            col = str(f.get("col") or f.get("column") or "").strip()
            if col not in df.columns:
                raise ValueError(f"筛选列不存在：{col}（可用列：{', '.join(df.columns)}）")
            op = str(f.get("op") or "==").strip().lower()
            val = f.get("value")
            s = df[col]
            if op in {"==", "eq", "="}:
                if isinstance(val, (int, float)):
                    mask &= pd.to_numeric(s, errors="coerce") == float(val)
                else:
                    mask &= s.astype(str) == str(val)
            elif op in {"!=", "ne"}:
                if isinstance(val, (int, float)):
                    mask &= pd.to_numeric(s, errors="coerce") != float(val)
                else:
                    mask &= s.astype(str) != str(val)
            elif op in {">", "gt"}:
                mask &= pd.to_numeric(s, errors="coerce") > float(val)
            elif op in {">=", "gte"}:
                mask &= pd.to_numeric(s, errors="coerce") >= float(val)
            elif op in {"<", "lt"}:
                mask &= pd.to_numeric(s, errors="coerce") < float(val)
            elif op in {"<=", "lte"}:
                mask &= pd.to_numeric(s, errors="coerce") <= float(val)
            elif op == "in":
                vals = val if isinstance(val, list) else [v.strip() for v in str(val).split(",")]
                mask &= s.astype(str).isin([str(x) for x in vals])
            elif op == "not_in":
                vals = val if isinstance(val, list) else [v.strip() for v in str(val).split(",")]
                mask &= ~s.astype(str).isin([str(x) for x in vals])
            elif op == "contains":
                mask &= s.astype(str).str.contains(str(val), case=False, na=False, regex=False)
            elif op == "between":
                if not isinstance(val, (list, tuple)) or len(val) != 2:
                    raise ValueError(f"between 筛选需要 [lo, hi] 数组：{col}")
                ns = pd.to_numeric(s, errors="coerce")
                mask &= (ns >= float(val[0])) & (ns <= float(val[1]))
            else:
                raise ValueError(f"不支持的筛选运算符：{op}")
        return df.loc[mask].copy()

    def _check_col(self, df: pd.DataFrame, col: str) -> str:
        if col not in df.columns:
            raise ValueError(f"字段不存在：{col}（可用列：{', '.join(df.columns)}）")
        return col

    def analyze(
        self,
        file_path: str,
        operation: str,
        *,
        project_id: str | None = None,
        sheet_name: str | None = None,
        filters_json: str | None = None,
        group_by: str | None = None,
        metrics: str | None = None,
        time_col: str | None = None,
        value_cols: str | None = None,
        secondary_cols: str | None = None,
        freq: str | None = None,
        agg: str = "mean",
        rolling_window: int | None = None,
        x_col: str | None = None,
        y_col: str | None = None,
        group_col: str | None = None,
        degree: int = 1,
        cols: str | None = None,
        method: str = "pearson",
        value_col: str | None = None,
        bins: int = 12,
        threshold: float | None = None,
        id_col: str | None = None,
        select_cols: str | None = None,
        sort_by: str | None = None,
        descending: bool = True,
        limit: int = 100,
        max_points: int = 120,
    ) -> dict[str, Any]:
        fp, label = self.resolve_source(file_path, project_id=project_id)
        df_raw, meta = self.load_dataframe(fp, sheet_name=sheet_name)
        meta["label"] = label
        total_rows = int(len(df_raw))

        filters: list[dict[str, Any]] = []
        if filters_json:
            parsed = json.loads(filters_json) if isinstance(filters_json, str) else filters_json
            if isinstance(parsed, list):
                filters = parsed
            elif isinstance(parsed, dict):
                filters = [parsed]
        df = self._apply_filters(df_raw, filters)
        filtered_rows = int(len(df))

        op = str(operation or "").strip().lower()
        base: dict[str, Any] = {
            "ok": True,
            "operation": op,
            "source": {"filename": meta["filename"], "label": label},
            "total_rows": total_rows,
            "filtered_rows": filtered_rows,
            "filters_applied": filters,
        }

        if filtered_rows == 0:
            return {**base, "empty": True, "message": "筛选后无匹配数据行"}

        if op in {"group_by", "groupby", "summary", "pivot"}:
            return {**base, **self._op_group_by(df, group_by, metrics, sort_by, descending, limit)}
        if op in {"timeseries", "time_series", "trend"}:
            return {
                **base,
                **self._op_timeseries(df, time_col, value_cols, secondary_cols, freq, agg, rolling_window, max_points),
            }
        if op in {"correlation", "corr"}:
            return {**base, **self._op_correlation(df, cols, method)}
        if op in {"regression", "fit", "scatter"}:
            return {**base, **self._op_regression(df, x_col, y_col, group_col, degree, max_points)}
        if op in {"distribution", "dist", "histogram", "boxplot"}:
            return {**base, **self._op_distribution(df, value_col, group_col, bins)}
        if op in {"anomalies", "anomaly", "outliers"}:
            return {**base, **self._op_anomalies(df, value_col, method, threshold, group_col, id_col, limit)}
        if op in {"query", "table", "filter"}:
            return {**base, **self._op_query(df, select_cols, sort_by, descending, limit)}

        raise ValueError(
            f"不支持的 operation：{op}（支持 group_by / timeseries / correlation / regression / distribution / anomalies / query）"
        )

    def _op_group_by(
        self,
        df: pd.DataFrame,
        group_by: str | None,
        metrics: str | None,
        sort_by: str | None,
        descending: bool,
        limit: int,
    ) -> dict[str, Any]:
        gcols = [self._check_col(df, c) for c in _parse_col_list(group_by)]
        if not gcols:
            raise ValueError("group_by 操作需要指定至少一个分组列（group_by）")

        metric_specs: list[tuple[str, str, str]] = []  # (col, agg, out_name)
        if metrics:
            raw_m = str(metrics).strip()
            parsed_m = None
            if raw_m.startswith("["):
                try:
                    parsed_m = json.loads(raw_m)
                except Exception:
                    parsed_m = None
            if isinstance(parsed_m, list):
                for item in parsed_m:
                    if isinstance(item, dict):
                        c = self._check_col(df, str(item.get("col") or item.get("column")))
                        a = str(item.get("agg") or "mean").lower()
                        alias = str(item.get("alias") or f"{c}_{a}")
                        metric_specs.append((c, a, alias))
            else:
                for tok in _parse_col_list(metrics):
                    if ":" in tok:
                        c, a = tok.split(":", 1)
                        c = self._check_col(df, c.strip())
                        a = a.strip().lower()
                        metric_specs.append((c, a, f"{c}_{a}"))
                    else:
                        c = self._check_col(df, tok)
                        metric_specs.append((c, "mean", f"{c}_mean"))
        else:
            # Default: count + mean of first 3 numeric columns
            num_cols = [c for c in df.columns if c not in gcols and pd.to_numeric(df[c], errors="coerce").notna().mean() >= 0.7][:3]
            for nc in num_cols:
                metric_specs.append((nc, "mean", f"{nc}_mean"))

        work = df.copy()
        for c in gcols:
            work[c] = work[c].fillna("(空)").astype(str)
        for c, a, _ in metric_specs:
            if a != "count" and a != "nunique":
                work[c] = pd.to_numeric(work[c], errors="coerce")

        grouped = work.groupby(gcols, dropna=False, sort=False)
        res = grouped.size().reset_index(name="count")
        total_n = max(1, len(work))
        res["pct"] = (res["count"] / total_n * 100.0).round(2)

        agg_map = {
            "sum": lambda s: s.sum(),
            "mean": lambda s: s.mean(),
            "avg": lambda s: s.mean(),
            "median": lambda s: s.median(),
            "min": lambda s: s.min(),
            "max": lambda s: s.max(),
            "std": lambda s: s.std(ddof=1) if len(s.dropna()) > 1 else 0.0,
            "p90": lambda s: s.quantile(0.9),
            "p10": lambda s: s.quantile(0.1),
            "count": lambda s: s.count(),
            "nunique": lambda s: s.nunique(dropna=True),
        }
        for c, a, out_name in metric_specs:
            fn = agg_map.get(a)
            if fn is None:
                raise ValueError(f"不支持的聚合函数：{a}（支持 count/nunique/sum/mean/median/min/max/std/p90/p10）")
            vals = grouped[c].apply(fn).reset_index(name=out_name)
            res = res.merge(vals, on=gcols, how="left")

        if sort_by and sort_by in res.columns:
            res = res.sort_values(by=sort_by, ascending=not descending, kind="mergesort")
        else:
            res = res.sort_values(by="count", ascending=not descending, kind="mergesort")

        res = res.head(max(1, min(int(limit), 200)))
        rows = [{col: _safe_val(r[col]) for col in res.columns} for _, r in res.iterrows()]
        out: dict[str, Any] = {
            "group_by": gcols,
            "columns": list(res.columns),
            "rows": rows,
        }

        # If 2 group_by columns, also provide ready-to-render multi-series pivot for grouped/stacked bar
        if len(gcols) == 2:
            val_field = metric_specs[0][2] if metric_specs else "count"
            piv = res.pivot(index=gcols[0], columns=gcols[1], values=val_field).fillna(0)
            out["pivot_chart"] = {
                "labels": [str(x) for x in piv.index.tolist()],
                "value_field": val_field,
                "series": [
                    {"name": str(col), "data": [_round_opt(v, 3) or 0 for v in piv[col].tolist()]}
                    for col in piv.columns
                ],
            }
        return out

    def _op_timeseries(
        self,
        df: pd.DataFrame,
        time_col: str | None,
        value_cols: str | None,
        secondary_cols: str | None,
        freq: str | None,
        agg: str,
        rolling_window: int | None,
        max_points: int,
    ) -> dict[str, Any]:
        # Auto-pick time_col if omitted
        tcol = time_col
        if not tcol:
            for c in df.columns:
                kind, _ = self._infer_column_kind(df[c])
                if kind == "datetime":
                    tcol = c
                    break
        if not tcol:
            raise ValueError("timeseries 需要指定时间列 time_col")
        self._check_col(df, tcol)

        vcols = [self._check_col(df, c) for c in _parse_col_list(value_cols)]
        scols = [self._check_col(df, c) for c in _parse_col_list(secondary_cols)]
        if not vcols:
            vcols = [
                c for c in df.columns
                if c != tcol and c not in scols and pd.to_numeric(df[c], errors="coerce").notna().mean() >= 0.7
            ][:4]
        if not vcols:
            raise ValueError("timeseries 未找到有效的数值序列列 value_cols")

        all_cols = list(dict.fromkeys(vcols + scols))
        work = pd.DataFrame()
        work["_t"] = pd.to_datetime(df[tcol], errors="coerce")
        for c in all_cols:
            work[c] = pd.to_numeric(df[c], errors="coerce")
        work = work.dropna(subset=["_t"]).sort_values("_t")
        if work.empty:
            raise ValueError(f"时间列 {tcol} 无法解析有效日期")

        agg_fn = agg if agg in {"mean", "sum", "max", "min", "median"} else "mean"
        if freq:
            freq_norm = {"M": "ME", "Q": "QE", "Y": "YE"}.get(freq.upper(), freq)
            work = work.set_index("_t").resample(freq_norm).agg(agg_fn).dropna(how="all").reset_index()
        else:
            # Collapse duplicate timestamps cleanly
            if work["_t"].duplicated().any():
                work = work.groupby("_t", as_index=False)[all_cols].agg(agg_fn)

        if rolling_window and int(rolling_window) >= 2:
            rw = int(rolling_window)
            for c in vcols:
                work[c] = work[c].rolling(window=rw, min_periods=1).mean()

        # Compute exact full-resolution summary BEFORE any downsampling
        series_summary: dict[str, Any] = {}
        t_days = (work["_t"] - work["_t"].iloc[0]).dt.total_seconds() / 86400.0
        for c in all_cols:
            s = work[c].dropna()
            if s.empty:
                continue
            slope_per_30d = None
            valid_mask = work[c].notna()
            if int(valid_mask.sum()) >= 3 and t_days[valid_mask].nunique() >= 2:
                lr = sp_stats.linregress(t_days[valid_mask].to_numpy(dtype=float), work.loc[valid_mask, c].to_numpy(dtype=float))
                slope_per_30d = _round_opt(lr.slope * 30.0, 4)
            idx_min = s.idxmin()
            idx_max = s.idxmax()
            series_summary[c] = {
                "count": int(len(s)),
                "min": _round_opt(s.min()),
                "min_time": _safe_val(work.loc[idx_min, "_t"]),
                "max": _round_opt(s.max()),
                "max_time": _safe_val(work.loc[idx_max, "_t"]),
                "mean": _round_opt(s.mean()),
                "sum": _round_opt(s.sum()),
                "first": _round_opt(s.iloc[0]),
                "latest": _round_opt(s.iloc[-1]),
                "delta": _round_opt(s.iloc[-1] - s.iloc[0]),
                "trend_per_30d": slope_per_30d,
            }

        # Peak-preserving bucket downsampling if too many points for UI payload
        orig_points = len(work)
        cap = max(20, min(int(max_points), 300))
        downsampled = False
        if orig_points > cap:
            downsampled = True
            idxs = np.linspace(0, orig_points - 1, cap).round().astype(int)
            # Always keep global extrema of primary series
            extra = {0, orig_points - 1}
            for c in vcols[:2]:
                s = work[c]
                if s.notna().any():
                    extra.add(int(s.idxmin()) if isinstance(s.idxmin(), (int, np.integer)) else 0)
                    extra.add(int(s.idxmax()) if isinstance(s.idxmax(), (int, np.integer)) else 0)
            pos_map = {idx: pos for pos, idx in enumerate(work.index)}
            keep_pos = sorted(set(idxs.tolist()) | {pos_map[e] for e in extra if e in pos_map})
            work = work.iloc[keep_pos].reset_index(drop=True)

        # Compact date labels
        has_time_part = bool((work["_t"].dt.hour != 0).any() or (work["_t"].dt.minute != 0).any())
        fmt = "%Y-%m-%d %H:%M" if has_time_part else "%Y-%m-%d"
        labels = work["_t"].dt.strftime(fmt).tolist()

        return {
            "time_col": tcol,
            "original_points": orig_points,
            "returned_points": len(labels),
            "downsampled": downsampled,
            "labels": labels,
            "series": [
                {"name": c, "data": [_round_opt(v, 3) for v in work[c].tolist()]}
                for c in vcols
            ],
            "secondary_series": [
                {"name": c, "type": "bar", "data": [_round_opt(v, 3) for v in work[c].tolist()]}
                for c in scols
            ],
            "summary": series_summary,
        }

    def _op_correlation(self, df: pd.DataFrame, cols: str | None, method: str) -> dict[str, Any]:
        req_cols = [self._check_col(df, c) for c in _parse_col_list(cols)]
        if not req_cols:
            req_cols = [
                c for c in df.columns
                if pd.to_numeric(df[c], errors="coerce").notna().mean() >= 0.7
            ][:12]
        if len(req_cols) < 2:
            raise ValueError("correlation 至少需要 2 个数值列")

        num_df = pd.DataFrame({c: pd.to_numeric(df[c], errors="coerce") for c in req_cols})
        # Drop constant columns
        valid_cols = [c for c in req_cols if num_df[c].nunique(dropna=True) >= 2]
        if len(valid_cols) < 2:
            raise ValueError("可用于相关性计算的非常量数值列不足 2 个")

        m = "spearman" if str(method).lower() == "spearman" else "pearson"
        corr_df = num_df[valid_cols].corr(method=m)
        matrix = [
            [_round_opt(corr_df.iloc[i, j], 3) for j in range(len(valid_cols))]
            for i in range(len(valid_cols))
        ]

        pairs: list[dict[str, Any]] = []
        for i in range(len(valid_cols)):
            for j in range(i + 1, len(valid_cols)):
                ca, cb = valid_cols[i], valid_cols[j]
                sub = num_df[[ca, cb]].dropna()
                if len(sub) < 3:
                    continue
                if m == "spearman":
                    r_val, p_val = sp_stats.spearmanr(sub[ca], sub[cb])
                else:
                    r_val, p_val = sp_stats.pearsonr(sub[ca], sub[cb])
                pairs.append({
                    "col_a": ca,
                    "col_b": cb,
                    "r": _round_opt(r_val, 4),
                    "p_value": _round_opt(p_val, 6),
                    "n": int(len(sub)),
                })
        pairs.sort(key=lambda x: abs(x["r"] or 0.0), reverse=True)

        return {
            "method": m,
            "labels": valid_cols,
            "matrix": matrix,
            "top_pairs": pairs[:12],
        }

    def _op_regression(
        self,
        df: pd.DataFrame,
        x_col: str | None,
        y_col: str | None,
        group_col: str | None,
        degree: int,
        max_points: int,
    ) -> dict[str, Any]:
        if not x_col or not y_col:
            raise ValueError("regression 需要指定 x_col 与 y_col")
        self._check_col(df, x_col)
        self._check_col(df, y_col)
        gcol = self._check_col(df, group_col) if group_col else None

        work = pd.DataFrame({
            "x": pd.to_numeric(df[x_col], errors="coerce"),
            "y": pd.to_numeric(df[y_col], errors="coerce"),
        })
        if gcol:
            work["group"] = df[gcol].fillna("(空)").astype(str)
        # Optional label column (first non-numeric ID/name column)
        lbl_col = next(
            (c for c in df.columns if c not in {x_col, y_col, gcol} and df[c].dtype == object),
            None,
        )
        if lbl_col:
            work["label"] = df[lbl_col].astype(str)
        work = work.dropna(subset=["x", "y"])
        if len(work) < 3:
            raise ValueError("有效样本数不足 3 条，无法拟合回归")

        xs = work["x"].to_numpy(dtype=float)
        ys = work["y"].to_numpy(dtype=float)
        deg = 2 if int(degree) == 2 else 1

        x_min, x_max = float(xs.min()), float(xs.max())
        grid_x = np.linspace(x_min, x_max, 24 if deg == 2 else 2)

        if deg == 1:
            lr = sp_stats.linregress(xs, ys)
            slope = float(lr.slope)
            intercept = float(lr.intercept)
            r_val = float(lr.rvalue)
            r2 = r_val * r_val
            p_val = float(lr.pvalue)
            sign = "+" if intercept >= 0 else "-"
            eq = f"y = {slope:.4g}x {sign} {abs(intercept):.4g}"
            fit_line = [{"x": _round_opt(gx, 4), "y": _round_opt(slope * gx + intercept, 4)} for gx in grid_x]
            reg_meta: dict[str, Any] = {
                "degree": 1,
                "slope": _round_opt(slope, 5),
                "intercept": _round_opt(intercept, 5),
                "r": _round_opt(r_val, 4),
                "r2": _round_opt(r2, 4),
                "p_value": _round_opt(p_val, 6),
                "equation": eq,
            }
        else:
            coeffs = np.polyfit(xs, ys, 2)
            a, b, c = [float(v) for v in coeffs]
            pred = np.polyval(coeffs, xs)
            ss_res = float(np.sum((ys - pred) ** 2))
            ss_tot = float(np.sum((ys - np.mean(ys)) ** 2)) or 1e-12
            r2 = max(0.0, 1.0 - ss_res / ss_tot)
            eq = f"y = {a:.3g}x² + {b:.3g}x + {c:.3g}"
            fit_line = [{"x": _round_opt(gx, 4), "y": _round_opt(float(np.polyval(coeffs, gx)), 4)} for gx in grid_x]
            reg_meta = {
                "degree": 2,
                "coeffs": [_round_opt(a, 5), _round_opt(b, 5), _round_opt(c, 5)],
                "r2": _round_opt(r2, 4),
                "equation": eq,
            }

        # Deterministic sample if points exceed cap
        cap = max(30, min(int(max_points), 300))
        if len(work) > cap:
            step_idx = np.linspace(0, len(work) - 1, cap).round().astype(int)
            sample_df = work.sort_values("x").iloc[step_idx]
        else:
            sample_df = work

        points = []
        for _, r in sample_df.iterrows():
            pt: dict[str, Any] = {"x": _round_opt(r["x"], 4), "y": _round_opt(r["y"], 4)}
            if gcol:
                pt["group"] = str(r["group"])
            if lbl_col:
                pt["label"] = str(r["label"])
            points.append(pt)

        out: dict[str, Any] = {
            "x_col": x_col,
            "y_col": y_col,
            "n": int(len(work)),
            "regression": reg_meta,
            "fit_line": fit_line,
            "points": points,
        }
        if gcol:
            by_group: list[dict[str, Any]] = []
            for gname, gdf in work.groupby("group"):
                if len(gdf) >= 3 and gdf["x"].nunique() >= 2:
                    glr = sp_stats.linregress(gdf["x"].to_numpy(dtype=float), gdf["y"].to_numpy(dtype=float))
                    by_group.append({
                        "group": str(gname),
                        "n": int(len(gdf)),
                        "r": _round_opt(glr.rvalue, 4),
                        "r2": _round_opt(glr.rvalue ** 2, 4),
                        "slope": _round_opt(glr.slope, 5),
                        "p_value": _round_opt(glr.pvalue, 6),
                    })
            out["by_group"] = by_group
        return out

    def _op_distribution(
        self,
        df: pd.DataFrame,
        value_col: str | None,
        group_col: str | None,
        bins: int,
    ) -> dict[str, Any]:
        if not value_col:
            raise ValueError("distribution 需要指定数值列 value_col")
        self._check_col(df, value_col)
        s_all = pd.to_numeric(df[value_col], errors="coerce").dropna()
        if s_all.empty:
            raise ValueError(f"列 {value_col} 无有效数值")

        def _box_stats(s: pd.Series) -> dict[str, Any]:
            q1 = float(s.quantile(0.25))
            med = float(s.median())
            q3 = float(s.quantile(0.75))
            iqr = q3 - q1
            lo_fence = q1 - 1.5 * iqr
            hi_fence = q3 + 1.5 * iqr
            inliers = s[(s >= lo_fence) & (s <= hi_fence)]
            outliers = s[(s < lo_fence) | (s > hi_fence)].tolist()
            w_min = float(inliers.min()) if not inliers.empty else float(s.min())
            w_max = float(inliers.max()) if not inliers.empty else float(s.max())
            return {
                "n": int(len(s)),
                "min": _round_opt(w_min),
                "q1": _round_opt(q1),
                "median": _round_opt(med),
                "q3": _round_opt(q3),
                "max": _round_opt(w_max),
                "mean": _round_opt(s.mean()),
                "std": _round_opt(s.std(ddof=1) if len(s) > 1 else 0.0),
                "iqr": _round_opt(iqr),
                "outliers": [_round_opt(v) for v in outliers[:20]],
                "outlier_count": int(len(outliers)),
            }

        overall = _box_stats(s_all)
        overall["skewness"] = _round_opt(sp_stats.skew(s_all.to_numpy(dtype=float)), 4) if len(s_all) >= 3 else 0.0

        if group_col:
            self._check_col(df, group_col)
            work = pd.DataFrame({
                "g": df[group_col].fillna("(空)").astype(str),
                "v": pd.to_numeric(df[value_col], errors="coerce"),
            }).dropna(subset=["v"])
            groups = []
            for gname, gdf in work.groupby("g", sort=False):
                if gdf.empty:
                    continue
                groups.append({"label": str(gname), **_box_stats(gdf["v"])})
            groups.sort(key=lambda x: x["median"] if x["median"] is not None else 0.0, reverse=True)
            return {
                "value_col": value_col,
                "group_col": group_col,
                "overall": overall,
                "groups": groups[:20],
            }

        n_bins = max(3, min(int(bins), 30))
        counts, edges = np.histogram(s_all.to_numpy(dtype=float), bins=n_bins)
        total = max(1, len(s_all))
        hist = []
        for i in range(len(counts)):
            lo, hi = float(edges[i]), float(edges[i + 1])
            hist.append({
                "label": f"{lo:.3g}~{hi:.3g}",
                "start": _round_opt(lo, 4),
                "end": _round_opt(hi, 4),
                "count": int(counts[i]),
                "pct": round(int(counts[i]) / total * 100.0, 2),
            })
        return {
            "value_col": value_col,
            "overall": overall,
            "histogram": hist,
        }

    def _op_anomalies(
        self,
        df: pd.DataFrame,
        value_col: str | None,
        method: str,
        threshold: float | None,
        group_col: str | None,
        id_col: str | None,
        limit: int,
    ) -> dict[str, Any]:
        if not value_col:
            raise ValueError("anomalies 需要指定数值列 value_col")
        self._check_col(df, value_col)
        gcol = self._check_col(df, group_col) if group_col else None
        icol = self._check_col(df, id_col) if id_col else None

        m = str(method or "iqr").lower()
        if m not in {"iqr", "zscore", "mad"}:
            m = "iqr"
        thr = float(threshold) if threshold is not None else (1.5 if m == "iqr" else 2.5)

        work = df.copy()
        work["_val"] = pd.to_numeric(work[value_col], errors="coerce")
        work = work.dropna(subset=["_val"])
        if work.empty:
            raise ValueError(f"列 {value_col} 无有效数值")

        flagged_rows: list[dict[str, Any]] = []
        bounds_info: dict[str, Any] = {}

        def _detect(sub: pd.DataFrame, gname: str | None) -> None:
            vals = sub["_val"].to_numpy(dtype=float)
            if len(vals) < 4:
                return
            if m == "iqr":
                q1, q3 = float(np.percentile(vals, 25)), float(np.percentile(vals, 75))
                iqr = q3 - q1
                lo, hi = q1 - thr * iqr, q3 + thr * iqr
                scores = np.where(vals < lo, (lo - vals) / (iqr or 1.0), np.where(vals > hi, (vals - hi) / (iqr or 1.0), 0.0))
                is_out = (vals < lo) | (vals > hi)
            elif m == "mad":
                med = float(np.median(vals))
                mad = float(np.median(np.abs(vals - med))) or 1e-9
                scores = 0.6745 * np.abs(vals - med) / mad
                lo = med - thr * mad / 0.6745
                hi = med + thr * mad / 0.6745
                is_out = scores > thr
            else:  # zscore
                mu = float(np.mean(vals))
                sd = float(np.std(vals, ddof=1)) or 1e-9
                scores = np.abs(vals - mu) / sd
                lo, hi = mu - thr * sd, mu + thr * sd
                is_out = scores > thr

            b = {"lower_bound": _round_opt(lo), "upper_bound": _round_opt(hi), "n": int(len(vals)), "anomaly_count": int(is_out.sum())}
            if gname is None:
                bounds_info.update(b)
            else:
                bounds_info[gname] = b

            keep_cols = [c for c in df.columns if c != "_val"][:8]
            if icol and icol not in keep_cols:
                keep_cols.insert(0, icol)
            if value_col not in keep_cols:
                keep_cols.append(value_col)

            for pos in np.where(is_out)[0]:
                row = sub.iloc[int(pos)]
                v = float(vals[int(pos)])
                rec = {c: _safe_val(row[c]) for c in keep_cols}
                rec["_anomaly_score"] = _round_opt(float(scores[int(pos)]), 3)
                rec["_direction"] = "high" if v > hi else "low"
                flagged_rows.append(rec)

        if gcol:
            for gn, gdf in work.groupby(work[gcol].fillna("(空)").astype(str)):
                _detect(gdf, str(gn))
        else:
            _detect(work, None)

        flagged_rows.sort(key=lambda r: r.get("_anomaly_score") or 0.0, reverse=True)
        return {
            "value_col": value_col,
            "method": m,
            "threshold": thr,
            "bounds": bounds_info,
            "anomaly_count": len(flagged_rows),
            "anomaly_pct": round(len(flagged_rows) / max(1, len(work)) * 100.0, 2),
            "anomalies": flagged_rows[: max(1, min(int(limit), 100))],
        }

    def _op_query(
        self,
        df: pd.DataFrame,
        select_cols: str | None,
        sort_by: str | None,
        descending: bool,
        limit: int,
    ) -> dict[str, Any]:
        scols = [self._check_col(df, c) for c in _parse_col_list(select_cols)]
        work = df[scols].copy() if scols else df.copy()
        if sort_by and sort_by in work.columns:
            num_s = pd.to_numeric(work[sort_by], errors="coerce")
            if num_s.notna().mean() >= 0.8:
                work = work.assign(_sort=num_s).sort_values("_sort", ascending=not descending, kind="mergesort").drop(columns=["_sort"])
            else:
                work = work.sort_values(sort_by, ascending=not descending, kind="mergesort")

        summary: dict[str, Any] = {}
        for col in work.columns:
            ns = pd.to_numeric(work[col], errors="coerce").dropna()
            if len(ns) >= 1 and len(ns) / max(1, len(work)) >= 0.7:
                summary[col] = {
                    "count": int(len(ns)),
                    "sum": _round_opt(ns.sum()),
                    "mean": _round_opt(ns.mean()),
                    "median": _round_opt(ns.median()),
                    "min": _round_opt(ns.min()),
                    "max": _round_opt(ns.max()),
                }

        cap = max(1, min(int(limit), 200))
        sub = work.head(cap)
        rows = [{col: _safe_val(r[col]) for col in sub.columns} for _, r in sub.iterrows()]
        return {
            "columns": list(sub.columns),
            "returned_rows": len(rows),
            "summary": summary,
            "rows": rows,
        }
