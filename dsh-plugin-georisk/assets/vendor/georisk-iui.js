/* GeoRisk Intelligent UI (Generative Streaming UI Engine)
 * Safe, zero-eval, streaming-resilient interactive components for geohazard analysis.
 * Supports both Browser (window.GeoRiskIUI) and Node.js (module.exports) for unit testing.
 */
(function (root, factory) {
  if (typeof module === "object" && module.exports) {
    module.exports = factory();
  } else {
    root.GeoRiskIUI = factory();
  }
})(typeof globalThis !== "undefined" ? globalThis : this, function () {
  "use strict";

  const PALETTE = {
    teal: "#0D9488",
    sky: "#0284C7",
    amber: "#D97706",
    rose: "#E11D48",
    emerald: "#10B981",
    indigo: "#6366F1",
    slate: "#64748B",
  };
  const SERIES_COLORS = ["#0D9488", "#0284C7", "#D97706", "#E11D48", "#8B5CF6", "#10B981", "#F97316", "#64748B"];
  const SUSCEPT_COLORS = {
    "极低": "#10B981",
    "低": "#22C55E",
    "中": "#EAB308",
    "高": "#F97316",
    "极高": "#E11D48",
    "极低易发": "#10B981",
    "低易发": "#22C55E",
    "中易发": "#EAB308",
    "高易发": "#F97316",
    "极高易发": "#E11D48",
  };

  function escHtml(s) {
    return String(s ?? "")
      .replace(/&/g, "&amp;")
      .replace(/</g, "&lt;")
      .replace(/>/g, "&gt;")
      .replace(/"/g, "&quot;")
      .replace(/'/g, "&#39;");
  }

  function hashStr(str) {
    let h = 2166136261 >>> 0;
    for (let i = 0; i < str.length; i++) {
      h ^= str.charCodeAt(i);
      h = Math.imul(h, 16777619) >>> 0;
    }
    return "iui_" + h.toString(36);
  }

  function fmtNum(v, digits) {
    const n = Number(v);
    if (!Number.isFinite(n)) return "—";
    if (typeof digits === "number" && digits >= 0 && digits <= 6) {
      return n.toFixed(digits);
    }
    const abs = Math.abs(n);
    if (abs >= 1000) return Math.round(n).toLocaleString("zh-CN");
    if (abs >= 100) return Number(n.toFixed(1)).toString();
    if (abs >= 10) return Number(n.toFixed(2)).toString();
    return Number(n.toFixed(3)).toString();
  }

  /* =========================================================================
   * 1. ZERO-EVAL SANDBOXED MATH EXPRESSION EVALUATOR
   * Supports: + - * / % ^ ( ) ? : || && == != <= >= < > !, vars, math funcs
   * ========================================================================= */
  const SAFE_FUNCS = Object.freeze({
    abs: (x) => Math.abs(x),
    sqrt: (x) => Math.sqrt(x),
    round: (x, d = 0) => {
      const f = Math.pow(10, Math.min(8, Math.max(0, Math.trunc(d || 0))));
      return Math.round(x * f) / f;
    },
    floor: (x) => Math.floor(x),
    ceil: (x) => Math.ceil(x),
    min: (...xs) => Math.min(...xs),
    max: (...xs) => Math.max(...xs),
    pow: (a, b) => Math.pow(a, b),
    log: (x) => Math.log(x),
    ln: (x) => Math.log(x),
    log10: (x) => Math.log10(x),
    exp: (x) => Math.exp(x),
    sin: (x) => Math.sin(x),
    cos: (x) => Math.cos(x),
    tan: (x) => Math.tan(x),
    rad: (deg) => (deg * Math.PI) / 180,
    deg: (rad) => (rad * 180) / Math.PI,
    clamp: (x, lo, hi) => Math.min(hi, Math.max(lo, x)),
  });
  const SAFE_CONSTS = Object.freeze({ PI: Math.PI, E: Math.E });

  function tokenizeExpr(expr) {
    const src = String(expr || "");
    const toks = [];
    let i = 0;
    while (i < src.length) {
      const ch = src[i];
      if (/\s/.test(ch)) { i++; continue; }
      const two = src.slice(i, i + 2);
      if (two === "<=" || two === ">=" || two === "==" || two === "!=" || two === "&&" || two === "||" || two === "**") {
        toks.push({ t: "op", v: two === "**" ? "^" : two });
        i += 2;
        continue;
      }
      if ("+-*/%^()?:,<>!".includes(ch)) {
        toks.push({ t: ch === "(" || ch === ")" || ch === "," ? ch : "op", v: ch });
        i++;
        continue;
      }
      if (/[0-9.]/.test(ch)) {
        let j = i;
        while (j < src.length && /[0-9.]/.test(src[j])) j++;
        if (j < src.length && (src[j] === "e" || src[j] === "E")) {
          j++;
          if (src[j] === "+" || src[j] === "-") j++;
          while (j < src.length && /[0-9]/.test(src[j])) j++;
        }
        const num = Number(src.slice(i, j));
        if (!Number.isFinite(num)) throw new Error("Invalid number");
        toks.push({ t: "num", v: num });
        i = j;
        continue;
      }
      if (/[A-Za-z_]/.test(ch)) {
        let j = i;
        while (j < src.length && /[A-Za-z0-9_]/.test(src[j])) j++;
        toks.push({ t: "id", v: src.slice(i, j) });
        i = j;
        continue;
      }
      throw new Error("Unexpected token: " + ch);
    }
    return toks;
  }

  function evalSafeExpr(expr, vars) {
    try {
      const toks = tokenizeExpr(expr);
      let pos = 0;
      const scope = vars && typeof vars === "object" ? vars : {};
      const peek = () => toks[pos] || null;
      const consume = () => toks[pos++];

      function parseTernary() {
        let cond = parseOr();
        if (peek()?.t === "op" && peek().v === "?") {
          consume();
          const a = parseTernary();
          if (peek()?.t !== "op" || peek().v !== ":") throw new Error("Expected :");
          consume();
          const b = parseTernary();
          return cond ? a : b;
        }
        return cond;
      }
      function parseOr() {
        let left = parseAnd();
        while (peek()?.t === "op" && peek().v === "||") {
          consume();
          const right = parseAnd();
          left = (left || right) ? 1 : 0;
        }
        return left;
      }
      function parseAnd() {
        let left = parseCompare();
        while (peek()?.t === "op" && peek().v === "&&") {
          consume();
          const right = parseCompare();
          left = (left && right) ? 1 : 0;
        }
        return left;
      }
      function parseCompare() {
        let left = parseAdd();
        while (peek()?.t === "op" && ["<", "<=", ">", ">=", "==", "!="].includes(peek().v)) {
          const op = consume().v;
          const right = parseAdd();
          if (op === "<") left = left < right ? 1 : 0;
          else if (op === "<=") left = left <= right ? 1 : 0;
          else if (op === ">") left = left > right ? 1 : 0;
          else if (op === ">=") left = left >= right ? 1 : 0;
          else if (op === "==") left = Math.abs(left - right) < 1e-12 ? 1 : 0;
          else if (op === "!=") left = Math.abs(left - right) >= 1e-12 ? 1 : 0;
        }
        return left;
      }
      function parseAdd() {
        let left = parseMul();
        while (peek()?.t === "op" && (peek().v === "+" || peek().v === "-")) {
          const op = consume().v;
          const right = parseMul();
          left = op === "+" ? left + right : left - right;
        }
        return left;
      }
      function parseMul() {
        let left = parsePower();
        while (peek()?.t === "op" && (peek().v === "*" || peek().v === "/" || peek().v === "%")) {
          const op = consume().v;
          const right = parsePower();
          if (op === "*") left = left * right;
          else if (op === "/") left = right === 0 ? NaN : left / right;
          else left = right === 0 ? NaN : left % right;
        }
        return left;
      }
      function parsePower() {
        let left = parseUnary();
        if (peek()?.t === "op" && peek().v === "^") {
          consume();
          const right = parsePower();
          left = Math.pow(left, right);
        }
        return left;
      }
      function parseUnary() {
        if (peek()?.t === "op" && peek().v === "-") { consume(); return -parseUnary(); }
        if (peek()?.t === "op" && peek().v === "+") { consume(); return +parseUnary(); }
        if (peek()?.t === "op" && peek().v === "!") { consume(); return parseUnary() ? 0 : 1; }
        return parsePrimary();
      }
      function parsePrimary() {
        const tok = peek();
        if (!tok) throw new Error("Unexpected end");
        if (tok.t === "num") { consume(); return tok.v; }
        if (tok.t === "(") {
          consume();
          const val = parseTernary();
          if (peek()?.t !== ")") throw new Error("Missing )");
          consume();
          return val;
        }
        if (tok.t === "id") {
          const name = consume().v;
          if (peek()?.t === "(") {
            consume();
            const args = [];
            if (peek()?.t !== ")") {
              args.push(parseTernary());
              while (peek()?.t === ",") { consume(); args.push(parseTernary()); }
            }
            if (peek()?.t !== ")") throw new Error("Missing ) in call");
            consume();
            if (!Object.prototype.hasOwnProperty.call(SAFE_FUNCS, name)) {
              throw new Error("Disallowed function: " + name);
            }
            return SAFE_FUNCS[name](...args);
          }
          if (Object.prototype.hasOwnProperty.call(scope, name)) {
            const n = Number(scope[name]);
            return Number.isFinite(n) ? n : NaN;
          }
          if (Object.prototype.hasOwnProperty.call(SAFE_CONSTS, name)) {
            return SAFE_CONSTS[name];
          }
          return NaN;
        }
        throw new Error("Bad primary token");
      }

      const out = parseTernary();
      if (pos !== toks.length) throw new Error("Trailing tokens");
      return Number.isFinite(out) ? out : NaN;
    } catch {
      return NaN;
    }
  }

  /* =========================================================================
   * 2. STREAMING-RESILIENT FENCE PREPROCESSOR
   * Extracts closed ```georisk-ui blocks and turns unclosed trailing blocks
   * into live shimmer skeletons so raw JSON never flashes in chat.
   * ========================================================================= */
  function parseLenientJson(raw) {
    const cleaned = String(raw || "")
      .trim()
      .replace(/^\uFEFF/, "")
      .replace(/,\s*([}\]])/g, "$1");
    if (!cleaned) return null;
    try {
      const obj = JSON.parse(cleaned);
      return obj && typeof obj === "object" ? obj : null;
    } catch {
      return null;
    }
  }

  function preprocessMarkdown(rawMd, opts) {
    const streaming = Boolean(opts && opts.streaming);
    const lines = String(rawMd || "").split("\n");
    const out = [];
    const slots = [];
    let i = 0;
    while (i < lines.length) {
      const line = lines[i];
      const openM = line.match(/^\s*```(?:georisk-ui|georisk_ui|json-ui)\s*$/i);
      if (!openM) {
        out.push(line);
        i++;
        continue;
      }
      // Find matching closing fence
      let j = i + 1;
      let closed = false;
      const bodyLines = [];
      while (j < lines.length) {
        if (/^\s*```\s*$/.test(lines[j])) {
          closed = true;
          break;
        }
        bodyLines.push(lines[j]);
        j++;
      }
      const rawJson = bodyLines.join("\n").trim();
      if (closed) {
        const spec = parseLenientJson(rawJson);
        if (spec) {
          const idx = slots.length;
          const hash = hashStr(rawJson);
          slots.push({ idx, hash, spec, streaming: false });
          out.push(`\n<div class="iui-slot" data-iui-idx="${idx}" data-iui-hash="${hash}"></div>\n`);
        } else {
          // Graceful fallback: hide ugly JSON noise if broken, show concise inline note
          out.push(`\n> *（交互卡片解析失败，已保留正文说明）*\n`);
        }
        i = j + 1;
      } else {
        // Still streaming an unclosed georisk-ui block: extract progressive preview metadata & fields
        const idx = slots.length;
        const partialTitle = (rawJson.match(/"title"\s*:\s*"([^"\n]{1,60})/) || [])[1] || "";
        const partialSubtitle = (rawJson.match(/"subtitle"\s*:\s*"([^"\n]{1,80})/) || [])[1] || "";
        const partialType = (rawJson.match(/"type"\s*:\s*"([^"\n]{1,24})/) || [])[1] || "";
        const partialItems = [];
        const kvRe = /"label"\s*:\s*"([^"\n]{1,30})"\s*,\s*"value"\s*:\s*(?:"([^"\n]{1,24})"|(-?\d+(?:\.\d+)?))/g;
        let km;
        while ((km = kvRe.exec(rawJson)) && partialItems.length < 4) {
          partialItems.push({ label: km[1], value: km[2] ?? km[3] ?? "" });
        }
        if (!partialItems.length) {
          const inpRe = /"id"\s*:\s*"[^"]+"\s*,\s*"label"\s*:\s*"([^"\n]{1,24})"/g;
          let im;
          while ((im = inpRe.exec(rawJson)) && partialItems.length < 4) {
            partialItems.push({ label: im[1], value: "滑块" });
          }
        }
        const typeLabelMap = {
          metrics: "核心指标卡",
          chart: "交互式分析图表",
          compare: "对照分析卡",
          calculator: "参数试算器",
          candidates: "滑坡靶区复核卡",
          table: "交互数据表",
          dashboard: "多维联动看板",
          actions: "地图协同动作",
          card: "交互视图",
        };
        const hint = partialTitle || typeLabelMap[partialType] || "交互式视图";
        slots.push({ idx, hash: `skel_${idx}`, streaming: true, hint, subtitle: partialSubtitle, partialItems });
        out.push(`\n<div class="iui-slot iui-slot-skel" data-iui-idx="${idx}" data-iui-hash="skel_${idx}"></div>\n`);
        if (!streaming) {
          // If stream already ended with an unclosed fence, try parsing leniently once
          const salvaged = parseLenientJson(rawJson);
          if (salvaged) {
            slots[idx] = { idx, hash: hashStr(rawJson), spec: salvaged, streaming: false };
          }
        }
        break;
      }
    }
    return { markdown: out.join("\n"), slots };
  }

  /* =========================================================================
   * 3. INTERACTIVE COMPONENT RENDERERS
   * ========================================================================= */
  function toneColor(tone, label, idx) {
    if (tone && PALETTE[tone]) return PALETTE[tone];
    if (label && SUSCEPT_COLORS[label]) return SUSCEPT_COLORS[label];
    return SERIES_COLORS[(idx || 0) % SERIES_COLORS.length];
  }

  /* =========================================================================
   * 3. ANALYSIS HELPERS (CSV/PNG EXPORT, OLS REGRESSION, AGGREGATION)
   * ========================================================================= */
  function safeFileSlug(name, fallback) {
    const s = String(name || fallback || "georisk_data")
      .replace(/[\\/:*?"<>|\s]+/g, "_")
      .replace(/^_+|_+$/g, "")
      .slice(0, 48);
    return s || fallback || "georisk_data";
  }

  function downloadCsv(filename, headers, rows) {
    if (typeof document === "undefined" || typeof Blob === "undefined") return;
    const escCell = (v) => {
      const s = v == null ? "" : String(v);
      return /[",\r\n]/.test(s) ? `"${s.replace(/"/g, '""')}"` : s;
    };
    const lines = [];
    if (Array.isArray(headers) && headers.length) {
      lines.push(headers.map(escCell).join(","));
    }
    for (const r of rows || []) {
      lines.push((Array.isArray(r) ? r : []).map(escCell).join(","));
    }
    const blob = new Blob(["\uFEFF" + lines.join("\r\n")], { type: "text/csv;charset=utf-8;" });
    const url = URL.createObjectURL(blob);
    const a = document.createElement("a");
    a.href = url;
    a.download = `${safeFileSlug(filename, "georisk_data")}.csv`;
    document.body.appendChild(a);
    a.click();
    a.remove();
    setTimeout(() => URL.revokeObjectURL(url), 1000);
  }

  function exportSvgAsPng(svgEl, title, filename) {
    if (typeof document === "undefined" || !svgEl) return;
    const cs = getComputedStyle(document.documentElement);
    const cssVal = (name, fb) => (cs.getPropertyValue(name) || "").trim() || fb;
    const isDark = document.documentElement.getAttribute("data-theme") === "dark";
    const bg = isDark ? "#10131B" : "#FFFFFF";
    const ink = cssVal("--ink", isDark ? "#F1F5F9" : "#0F172A");
    const ink3 = cssVal("--ink-3", isDark ? "#94A3B8" : "#64748B");
    const ink4 = cssVal("--ink-4", isDark ? "#64748B" : "#94A3B8");
    const borderSoft = cssVal("--border-soft", isDark ? "rgba(255,255,255,0.08)" : "rgba(15,23,42,0.08)");
    const rose = cssVal("--rose", "#E11D48");
    const accent = cssVal("--accent", "#0D9488");

    const vb = (svgEl.getAttribute("viewBox") || "0 0 520 240").split(/\s+/).map(Number);
    const svgW = vb[2] || 520;
    const svgH = vb[3] || 240;
    const padX = 24;
    const padTop = title ? 44 : 20;
    const padBot = 28;
    const scale = 2;

    const clone = svgEl.cloneNode(true);
    clone.setAttribute("xmlns", "http://www.w3.org/2000/svg");
    clone.setAttribute("width", String(svgW));
    clone.setAttribute("height", String(svgH));
    // Inline essential font & var styles so standalone SVG renders identically
    const styleNode = document.createElementNS("http://www.w3.org/2000/svg", "style");
    styleNode.textContent = `
      text { font-family: -apple-system, BlinkMacSystemFont, "PingFang SC", "Noto Sans SC", sans-serif; }
      .iui-ax-txt { font-size: 10px; font-weight: 500; fill: ${ink4}; }
      .iui-thr-txt { font-size: 10px; font-weight: 600; fill: ${rose}; }
      .iui-hm-lbl { font-size: 10px; font-weight: 600; fill: ${ink3}; }
      .iui-hm-val { font-size: 10px; font-weight: 700; }
    `;
    clone.insertBefore(styleNode, clone.firstChild);

    let xml = new XMLSerializer().serializeToString(clone);
    const varMap = {
      "var(--border-soft)": borderSoft,
      "var(--bg-elev)": bg,
      "var(--bg-soft)": isDark ? "#171C28" : "#F8FAFC",
      "var(--ink)": ink,
      "var(--ink-3)": ink3,
      "var(--ink-4)": ink4,
      "var(--accent)": accent,
      "var(--rose)": rose,
    };
    for (const [k, v] of Object.entries(varMap)) {
      xml = xml.split(k).join(v);
    }

    const svgBlob = new Blob([xml], { type: "image/svg+xml;charset=utf-8" });
    const url = URL.createObjectURL(svgBlob);
    const img = new Image();
    img.onload = () => {
      const canvas = document.createElement("canvas");
      canvas.width = (svgW + padX * 2) * scale;
      canvas.height = (svgH + padTop + padBot) * scale;
      const ctx = canvas.getContext("2d");
      if (!ctx) { URL.revokeObjectURL(url); return; }
      ctx.scale(scale, scale);
      ctx.fillStyle = bg;
      ctx.fillRect(0, 0, svgW + padX * 2, svgH + padTop + padBot);
      if (title) {
        ctx.fillStyle = ink;
        ctx.font = '700 14px -apple-system, BlinkMacSystemFont, "PingFang SC", sans-serif';
        ctx.fillText(String(title).slice(0, 56), padX, 28);
      }
      ctx.drawImage(img, padX, padTop, svgW, svgH);
      ctx.fillStyle = ink4;
      ctx.font = '500 10px -apple-system, BlinkMacSystemFont, "PingFang SC", sans-serif';
      ctx.fillText("GeoRisk · 数据分析导出", padX, svgH + padTop + 18);
      URL.revokeObjectURL(url);
      const a = document.createElement("a");
      a.href = canvas.toDataURL("image/png");
      a.download = `${safeFileSlug(filename || title, "georisk_chart")}.png`;
      document.body.appendChild(a);
      a.click();
      a.remove();
    };
    img.onerror = () => URL.revokeObjectURL(url);
    img.src = url;
  }

  function computeOls(points) {
    const pts = (points || []).filter((p) => Number.isFinite(p.x) && Number.isFinite(p.y));
    const n = pts.length;
    if (n < 2) return null;
    let sx = 0, sy = 0;
    for (const p of pts) { sx += p.x; sy += p.y; }
    const mx = sx / n, my = sy / n;
    let sxx = 0, syy = 0, sxy = 0;
    for (const p of pts) {
      const dx = p.x - mx, dy = p.y - my;
      sxx += dx * dx; syy += dy * dy; sxy += dx * dy;
    }
    if (sxx <= 1e-12) return null;
    const slope = sxy / sxx;
    const intercept = my - slope * mx;
    const r = syy > 1e-12 ? sxy / Math.sqrt(sxx * syy) : 0;
    const r2 = r * r;
    const sign = intercept >= 0 ? "+" : "-";
    const equation = `y = ${fmtNum(slope, 3)}x ${sign} ${fmtNum(Math.abs(intercept), 3)}`;
    return { slope, intercept, r, r2, equation };
  }

  function parseNumericLoose(v) {
    if (typeof v === "number") return Number.isFinite(v) ? v : NaN;
    if (v == null || typeof v === "boolean") return NaN;
    const s = String(v).trim().replace(/,/g, "");
    if (!s) return NaN;
    if (!/^-?\d+(?:\.\d+)?(?:\s*[%°℃])?$/.test(s)) return NaN;
    const n = parseFloat(s);
    return Number.isFinite(n) ? n : NaN;
  }

  function aggNumbers(nums, agg) {
    const valid = nums.filter((n) => Number.isFinite(n));
    const a = String(agg || "mean").toLowerCase();
    if (a === "count") return valid.length;
    if (!valid.length) return NaN;
    if (a === "sum") return valid.reduce((s, x) => s + x, 0);
    if (a === "mean" || a === "avg") return valid.reduce((s, x) => s + x, 0) / valid.length;
    if (a === "min") return Math.min(...valid);
    if (a === "max") return Math.max(...valid);
    if (a === "median") {
      const sorted = [...valid].sort((x, y) => x - y);
      const mid = Math.floor(sorted.length / 2);
      return sorted.length % 2 ? sorted[mid] : (sorted[mid - 1] + sorted[mid]) / 2;
    }
    return valid.reduce((s, x) => s + x, 0) / valid.length;
  }

  function niceBounds(vals, includeZero) {
    const clean = vals.filter((v) => Number.isFinite(v));
    if (!clean.length) return { min: 0, max: 1 };
    let lo = Math.min(...clean);
    let hi = Math.max(...clean);
    if (includeZero) {
      if (lo > 0) lo = 0;
      if (hi < 0) hi = 0;
    }
    if (Math.abs(hi - lo) < 1e-9) {
      const pad = Math.abs(lo) > 1 ? Math.abs(lo) * 0.15 : 1;
      lo -= pad;
      hi += pad;
    } else {
      const pad = (hi - lo) * 0.08;
      if (!includeZero || lo < 0) lo -= pad;
      if (!includeZero || hi > 0) hi += pad;
    }
    return { min: lo, max: hi };
  }

  function fmtAxis(v) {
    const n = Number(v);
    if (!Number.isFinite(n)) return "";
    if (Math.abs(n) < 1e-9) return "0";
    const abs = Math.abs(n);
    if (abs >= 1000) return Math.round(n).toLocaleString("zh-CN");
    if (abs >= 10) return Number(n.toFixed(1)).toString();
    return Number(n.toFixed(2)).toString();
  }

  function makeToolBtn(label, onClick, title) {
    const btn = document.createElement("button");
    btn.type = "button";
    btn.className = "iui-tool-btn";
    btn.textContent = label;
    if (title) btn.title = title;
    btn.addEventListener("click", onClick);
    return btn;
  }

  function renderMetricsBlock(blk) {
    const items = Array.isArray(blk.items) ? blk.items : [];
    const el = document.createElement("div");
    el.className = "iui-metrics";
    if (items.length <= 2) el.style.gridTemplateColumns = `repeat(${Math.max(1, items.length)}, minmax(0, 1fr))`;
    else if (items.length === 3) el.style.gridTemplateColumns = "repeat(3, minmax(0, 1fr))";

    el.innerHTML = items.map((it) => {
      const tone = it.tone && PALETTE[it.tone] ? it.tone : "";
      const valCls = tone ? ` style="color:var(--${tone === "teal" ? "accent-ink" : tone})"` : "";
      return `
        <div class="iui-kpi">
          <div class="iui-kpi-top">
            <span class="iui-kpi-lbl">${escHtml(it.label || "")}</span>
            ${it.delta ? `<span class="iui-pill t-${escHtml(it.deltaTone || tone || "neutral")}">${escHtml(it.delta)}</span>` : ""}
          </div>
          <div class="iui-kpi-val"${valCls}>${escHtml(it.value ?? "—")}${it.unit ? `<small>${escHtml(it.unit)}</small>` : ""}</div>
          ${it.sub ? `<div class="iui-kpi-sub">${escHtml(it.sub)}</div>` : ""}
        </div>`;
    }).join("");
    return el;
  }

  function renderChartBlock(blk) {
    const rawKind = String(blk.chartType || blk.variant || "bar").toLowerCase();
    const hasMultiSeries = Array.isArray(blk.series) && blk.series.length > 0;
    const hasSecondary = Array.isArray(blk.secondarySeries) && blk.secondarySeries.length > 0;
    const kind = (rawKind === "line" && hasSecondary) ? "combo" : rawKind;

    const wrap = document.createElement("div");
    wrap.className = "iui-chart";
    const chartTitle = blk.title || "";

    /* ---- 1. HEATMAP (Correlation / Sensitivity Matrix) ---- */
    if (kind === "heatmap") {
      const matrix = Array.isArray(blk.matrix) ? blk.matrix : [];
      const yLabels = Array.isArray(blk.yLabels) ? blk.yLabels : (Array.isArray(blk.labels) ? blk.labels : []);
      const xLabels = Array.isArray(blk.xLabels) ? blk.xLabels : (Array.isArray(blk.labels) ? blk.labels : []);
      if (!matrix.length || !xLabels.length || !yLabels.length) {
        wrap.innerHTML = `<div class="iui-empty">暂无热力图矩阵数据</div>`;
        return wrap;
      }
      const flat = matrix.flat().map(Number).filter(Number.isFinite);
      const hasNeg = flat.some((v) => v < 0);
      const minV = Number.isFinite(Number(blk.min)) ? Number(blk.min) : (hasNeg ? -1 : Math.min(...flat, 0));
      const maxV = Number.isFinite(Number(blk.max)) ? Number(blk.max) : (hasNeg ? 1 : Math.max(...flat, 1));
      const digits = typeof blk.digits === "number" ? blk.digits : 2;
      const unit = blk.unit || "";

      const nR = yLabels.length, nC = xLabels.length;
      const cellW = Math.max(42, Math.min(72, Math.floor(380 / Math.max(1, nC))));
      const cellH = Math.max(30, Math.min(44, Math.floor(260 / Math.max(1, nR))));
      const padL = Math.min(110, Math.max(66, Math.max(...yLabels.map((s) => String(s).length)) * 9 + 14));
      const padT = 32;
      const padR = 14;
      const padB = 18;
      const W = padL + nC * cellW + padR;
      const H = padT + nR * cellH + padB;

      const cellFill = (v) => {
        if (!Number.isFinite(v)) return { bg: "var(--bg-soft)", fg: "var(--ink-4)" };
        if (hasNeg) {
          const norm = Math.max(-1, Math.min(1, v / Math.max(Math.abs(minV), Math.abs(maxV), 1e-6)));
          const a = Math.abs(norm);
          if (norm >= 0) {
            return {
              bg: `rgba(13, 148, 136, ${(0.08 + a * 0.78).toFixed(2)})`,
              fg: a > 0.56 ? "#FFFFFF" : "var(--ink)",
            };
          }
          return {
            bg: `rgba(225, 29, 72, ${(0.08 + a * 0.78).toFixed(2)})`,
            fg: a > 0.56 ? "#FFFFFF" : "var(--ink)",
          };
        }
        const t = Math.max(0, Math.min(1, (v - minV) / Math.max(maxV - minV, 1e-6)));
        return {
          bg: `rgba(13, 148, 136, ${(0.08 + t * 0.80).toFixed(2)})`,
          fg: t > 0.58 ? "#FFFFFF" : "var(--ink)",
        };
      };

      wrap.innerHTML = `
        <div class="iui-chart-head">
          <span class="iui-line-readout">悬停单元格查看精确相关性 / 数值</span>
          <div class="iui-chart-tools"></div>
        </div>
        <div class="iui-svg-scroll">
          <svg viewBox="0 0 ${W} ${H}" class="iui-hm-svg" style="max-width:${W}px">
            ${xLabels.map((xl, c) => `
              <text x="${(padL + c * cellW + cellW / 2).toFixed(1)}" y="${padT - 10}" text-anchor="middle" class="iui-hm-lbl" data-hm-col="${c}">${escHtml(String(xl).slice(0, 10))}</text>
            `).join("")}
            ${yLabels.map((yl, r) => `
              <text x="${padL - 8}" y="${(padT + r * cellH + cellH / 2 + 3.5).toFixed(1)}" text-anchor="end" class="iui-hm-lbl" data-hm-row="${r}">${escHtml(String(yl).slice(0, 12))}</text>
            `).join("")}
            ${yLabels.map((yl, r) => xLabels.map((xl, c) => {
              const rawV = matrix[r] ? Number(matrix[r][c]) : NaN;
              const { bg, fg } = cellFill(rawV);
              const x = padL + c * cellW + 1.5;
              const y = padT + r * cellH + 1.5;
              return `
                <g class="iui-hm-cell" data-r="${r}" data-c="${c}">
                  <rect x="${x.toFixed(1)}" y="${y.toFixed(1)}" width="${(cellW - 3).toFixed(1)}" height="${(cellH - 3).toFixed(1)}" rx="5" fill="${bg}"/>
                  <text x="${(x + (cellW - 3) / 2).toFixed(1)}" y="${(y + (cellH - 3) / 2 + 3.5).toFixed(1)}" text-anchor="middle" class="iui-hm-val" fill="${fg}">${Number.isFinite(rawV) ? escHtml(rawV.toFixed(digits)) : "—"}</text>
                </g>`;
            }).join("")).join("")}
          </svg>
        </div>
        <div class="iui-hm-scale">
          <span>${escHtml(fmtNum(minV, digits))}${escHtml(unit)}</span>
          <i class="iui-hm-bar ${hasNeg ? "is-div" : "is-seq"}"></i>
          <span>${escHtml(fmtNum(maxV, digits))}${escHtml(unit)}</span>
        </div>`;

      const readout = wrap.querySelector(".iui-line-readout");
      const svgEl = wrap.querySelector("svg");
      const tools = wrap.querySelector(".iui-chart-tools");
      tools.appendChild(makeToolBtn("PNG", () => exportSvgAsPng(svgEl, chartTitle || "矩阵热力图", "georisk_heatmap"), "导出 PNG 图片"));
      tools.appendChild(makeToolBtn("CSV", () => {
        const hdr = ["指标", ...xLabels];
        const csvRows = yLabels.map((yl, r) => [yl, ...(matrix[r] || [])]);
        downloadCsv(chartTitle || "heatmap", hdr, csvRows);
      }, "导出矩阵 CSV"));

      wrap.querySelectorAll(".iui-hm-cell").forEach((g) => {
        const r = Number(g.dataset.r), c = Number(g.dataset.c);
        const val = matrix[r] ? Number(matrix[r][c]) : NaN;
        const show = () => {
          wrap.querySelectorAll(".iui-hm-cell").forEach((n) => n.classList.toggle("is-hi", n === g));
          wrap.querySelectorAll("[data-hm-row]").forEach((n) => n.classList.toggle("is-hi", Number(n.dataset.hmRow) === r));
          wrap.querySelectorAll("[data-hm-col]").forEach((n) => n.classList.toggle("is-hi", Number(n.dataset.hmCol) === c));
          readout.innerHTML = `<b>${escHtml(yLabels[r])}</b> × <b>${escHtml(xLabels[c])}</b> = <strong style="color:${val < 0 ? PALETTE.rose : PALETTE.teal}">${Number.isFinite(val) ? escHtml(val.toFixed(digits)) : "—"}${escHtml(unit)}</strong>`;
        };
        g.addEventListener("mouseenter", show);
        g.addEventListener("click", show);
      });
      return wrap;
    }

    /* ---- 2. SCATTER PLOT + REGRESSION FIT + GROUP LEGEND ---- */
    if (kind === "scatter") {
      const rawPts = Array.isArray(blk.points) ? blk.points : (Array.isArray(blk.data) ? blk.data : []);
      const points = rawPts.map((p, idx) => ({
        x: Number(p.x),
        y: Number(p.y),
        label: p.label != null ? String(p.label) : (p.name != null ? String(p.name) : `#${idx + 1}`),
        group: p.group != null ? String(p.group) : "全部样本",
      })).filter((p) => Number.isFinite(p.x) && Number.isFinite(p.y));

      if (!points.length) {
        wrap.innerHTML = `<div class="iui-empty">暂无散点数据</div>`;
        return wrap;
      }

      const groups = [...new Set(points.map((p) => p.group))];
      const hiddenGroups = new Set();
      const xLabel = blk.xLabel || "X";
      const yLabel = blk.yLabel || "Y";
      const xUnit = blk.xUnit || "";
      const yUnit = blk.yUnit || blk.unit || "";

      const renderScatter = () => {
        const visPts = points.filter((p) => !hiddenGroups.has(p.group));
        const activePts = visPts.length ? visPts : points;
        const xb = niceBounds(activePts.map((p) => p.x), false);
        const yb = niceBounds(activePts.map((p) => p.y), false);

        // Regression info: prefer explicit spec when all groups visible, else recompute OLS on visible points
        let reg = (hiddenGroups.size === 0 && blk.regression) ? blk.regression : null;
        let fitLine = (hiddenGroups.size === 0 && Array.isArray(blk.fitLine) && blk.fitLine.length >= 2) ? blk.fitLine : null;
        if (!fitLine && (blk.fit !== false)) {
          const ols = reg && Number.isFinite(reg.slope) && Number.isFinite(reg.intercept) ? reg : computeOls(activePts);
          if (ols) {
            reg = reg || ols;
            const xMinP = Math.min(...activePts.map((p) => p.x));
            const xMaxP = Math.max(...activePts.map((p) => p.x));
            fitLine = [
              { x: xMinP, y: ols.slope * xMinP + ols.intercept },
              { x: xMaxP, y: ols.slope * xMaxP + ols.intercept },
            ];
          }
        }

        const W = 500, H = 232, padL = 52, padR = 18, padT = 22, padB = 38;
        const plotW = W - padL - padR, plotH = H - padT - padB;
        const xOf = (v) => padL + ((v - xb.min) / Math.max(xb.max - xb.min, 1e-9)) * plotW;
        const yOf = (v) => padT + (1 - (v - yb.min) / Math.max(yb.max - yb.min, 1e-9)) * plotH;
        const yTicks = [yb.max, (yb.max + yb.min) / 2, yb.min];
        const xTicks = [xb.min, (xb.min + xb.max) / 2, xb.max];

        const fitPath = fitLine
          ? fitLine.map((fp, i) => `${i === 0 ? "M" : "L"}${xOf(fp.x).toFixed(1)},${yOf(fp.y).toFixed(1)}`).join(" ")
          : "";

        wrap.innerHTML = `
          <div class="iui-chart-head">
            <span class="iui-line-readout">${reg && reg.equation ? `拟合：<b>${escHtml(reg.equation)}</b>${Number.isFinite(Number(reg.r2)) ? ` · <b>R² = ${Number(reg.r2).toFixed(3)}</b>` : ""}` : "悬停散点查看精确坐标"}</span>
            <div class="iui-chart-tools"></div>
          </div>
          ${groups.length > 1 ? `
            <div class="iui-legend-pills">
              ${groups.map((g, gi) => {
                const col = toneColor(null, g, gi);
                const off = hiddenGroups.has(g);
                return `<button type="button" class="iui-leg-pill${off ? " is-off" : ""}" data-sc-grp="${escHtml(g)}"><i style="background:${col}"></i>${escHtml(g)}</button>`;
              }).join("")}
            </div>` : ""}
          <svg viewBox="0 0 ${W} ${H}" class="iui-line-svg">
            <text x="${padL}" y="12" text-anchor="start" class="iui-ax-txt">${escHtml(yLabel)}${yUnit ? ` (${escHtml(yUnit)})` : ""}</text>
            ${yTicks.map((tv) => {
              const ty = yOf(tv).toFixed(1);
              return `<line x1="${padL}" y1="${ty}" x2="${W - padR}" y2="${ty}" stroke="var(--border-soft)" stroke-dasharray="3 3"/>
                <text x="${padL - 7}" y="${Number(ty) + 3.5}" text-anchor="end" class="iui-ax-txt">${escHtml(fmtAxis(tv))}</text>`;
            }).join("")}
            ${xTicks.map((tv) => {
              const tx = xOf(tv).toFixed(1);
              return `<line x1="${tx}" y1="${padT}" x2="${tx}" y2="${padT + plotH}" stroke="var(--border-soft)" stroke-dasharray="2 4"/>
                <text x="${tx}" y="${padT + plotH + 14}" text-anchor="middle" class="iui-ax-txt">${escHtml(fmtAxis(tv))}</text>`;
            }).join("")}
            <text x="${(padL + plotW / 2).toFixed(1)}" y="${H - 5}" text-anchor="middle" class="iui-ax-txt">${escHtml(xLabel)}${xUnit ? ` (${escHtml(xUnit)})` : ""}</text>
            ${fitPath ? `<path d="${fitPath}" fill="none" stroke="${PALETTE.rose}" stroke-width="2" stroke-dasharray="6 4" opacity="0.9"/>` : ""}
            ${visPts.map((p, idx) => {
              const gi = groups.indexOf(p.group);
              const col = toneColor(null, p.group, gi);
              return `<g class="iui-sc-pt" data-sc-idx="${idx}">
                <circle cx="${xOf(p.x).toFixed(1)}" cy="${yOf(p.y).toFixed(1)}" r="9" fill="transparent"/>
                <circle class="iui-sc-dot" cx="${xOf(p.x).toFixed(1)}" cy="${yOf(p.y).toFixed(1)}" r="4.2" fill="${col}" fill-opacity="0.82" stroke="var(--bg-elev)" stroke-width="1.3"/>
              </g>`;
            }).join("")}
          </svg>`;

        const svgEl = wrap.querySelector("svg");
        const readout = wrap.querySelector(".iui-line-readout");
        const tools = wrap.querySelector(".iui-chart-tools");
        tools.appendChild(makeToolBtn("PNG", () => exportSvgAsPng(svgEl, chartTitle || `${xLabel} vs ${yLabel}`, "georisk_scatter"), "导出 PNG 图片"));
        tools.appendChild(makeToolBtn("CSV", () => {
          downloadCsv(chartTitle || "scatter", ["label", "group", xLabel, yLabel], visPts.map((p) => [p.label, p.group, p.x, p.y]));
        }, "导出散点 CSV"));

        wrap.querySelectorAll("[data-sc-grp]").forEach((btn) => {
          btn.addEventListener("click", () => {
            const g = btn.dataset.scGrp;
            if (hiddenGroups.has(g)) hiddenGroups.delete(g);
            else if (groups.length - hiddenGroups.size > 1) hiddenGroups.add(g);
            renderScatter();
          });
        });
        wrap.querySelectorAll("[data-sc-idx]").forEach((g) => {
          const p = visPts[Number(g.dataset.scIdx)];
          const show = () => {
            wrap.querySelectorAll(".iui-sc-pt").forEach((n) => n.classList.toggle("is-hi", n === g));
            readout.innerHTML = `<b>${escHtml(p.label)}</b>${groups.length > 1 ? ` (${escHtml(p.group)})` : ""} · ${escHtml(xLabel)}: <strong>${escHtml(fmtNum(p.x))}${escHtml(xUnit)}</strong> · ${escHtml(yLabel)}: <strong style="color:var(--accent-ink)">${escHtml(fmtNum(p.y))}${escHtml(yUnit)}</strong>`;
          };
          g.addEventListener("mouseenter", show);
          g.addEventListener("click", show);
        });
      };
      renderScatter();
      return wrap;
    }

    /* ---- 3. BOXPLOT (Grouped Distribution Quartiles & Outliers) ---- */
    if (kind === "boxplot") {
      const groups = (Array.isArray(blk.groups) ? blk.groups : (Array.isArray(blk.data) ? blk.data : [])).map((g, idx) => ({
        label: String(g.label ?? g.name ?? `#${idx + 1}`),
        n: Number(g.n ?? 0),
        min: Number(g.min),
        q1: Number(g.q1),
        median: Number(g.median),
        q3: Number(g.q3),
        max: Number(g.max),
        mean: Number.isFinite(Number(g.mean)) ? Number(g.mean) : null,
        outliers: Array.isArray(g.outliers) ? g.outliers.map(Number).filter(Number.isFinite) : [],
        color: g.color || toneColor(g.tone, String(g.label ?? ""), idx),
      })).filter((g) => Number.isFinite(g.min) && Number.isFinite(g.q1) && Number.isFinite(g.median) && Number.isFinite(g.q3) && Number.isFinite(g.max));

      if (!groups.length) {
        wrap.innerHTML = `<div class="iui-empty">暂无箱线图分布数据</div>`;
        return wrap;
      }
      const unit = blk.unit || "";
      const allV = groups.flatMap((g) => [g.min, g.max, ...g.outliers]);
      const yb = niceBounds(allV, false);
      const W = 500, H = 220, padL = 48, padR = 16, padT = 18, padB = 34;
      const plotW = W - padL - padR, plotH = H - padT - padB;
      const yOf = (v) => padT + (1 - (v - yb.min) / Math.max(yb.max - yb.min, 1e-9)) * plotH;
      const stepX = plotW / Math.max(1, groups.length);
      const boxW = Math.max(18, Math.min(44, stepX * 0.44));
      const yTicks = [yb.max, (yb.max + yb.min) / 2, yb.min];

      wrap.innerHTML = `
        <div class="iui-chart-head">
          <span class="iui-line-readout">悬停分组箱体查看中位数、四分位距与异常值</span>
          <div class="iui-chart-tools"></div>
        </div>
        <svg viewBox="0 0 ${W} ${H}" class="iui-line-svg">
          ${yTicks.map((tv) => {
            const ty = yOf(tv).toFixed(1);
            return `<line x1="${padL}" y1="${ty}" x2="${W - padR}" y2="${ty}" stroke="var(--border-soft)" stroke-dasharray="3 3"/>
              <text x="${padL - 7}" y="${Number(ty) + 3.5}" text-anchor="end" class="iui-ax-txt">${escHtml(fmtNum(tv))}</text>`;
          }).join("")}
          ${groups.map((g, idx) => {
            const cx = padL + stepX * idx + stepX / 2;
            const yMin = yOf(g.min), yQ1 = yOf(g.q1), yMed = yOf(g.median), yQ3 = yOf(g.q3), yMax = yOf(g.max);
            const topY = Math.min(yQ1, yQ3), boxH = Math.max(2, Math.abs(yQ1 - yQ3));
            const capW = boxW * 0.55;
            return `
              <g class="iui-box-grp" data-bx="${idx}">
                <rect x="${(cx - stepX * 0.45).toFixed(1)}" y="${padT}" width="${(stepX * 0.9).toFixed(1)}" height="${plotH}" fill="transparent"/>
                <line x1="${cx.toFixed(1)}" y1="${yMax.toFixed(1)}" x2="${cx.toFixed(1)}" y2="${yMin.toFixed(1)}" stroke="${g.color}" stroke-width="1.6" opacity="0.8"/>
                <line x1="${(cx - capW / 2).toFixed(1)}" y1="${yMax.toFixed(1)}" x2="${(cx + capW / 2).toFixed(1)}" y2="${yMax.toFixed(1)}" stroke="${g.color}" stroke-width="1.8"/>
                <line x1="${(cx - capW / 2).toFixed(1)}" y1="${yMin.toFixed(1)}" x2="${(cx + capW / 2).toFixed(1)}" y2="${yMin.toFixed(1)}" stroke="${g.color}" stroke-width="1.8"/>
                <rect class="iui-box-rect" x="${(cx - boxW / 2).toFixed(1)}" y="${topY.toFixed(1)}" width="${boxW.toFixed(1)}" height="${boxH.toFixed(1)}" rx="4" fill="${g.color}" fill-opacity="0.22" stroke="${g.color}" stroke-width="1.8"/>
                <line x1="${(cx - boxW / 2).toFixed(1)}" y1="${yMed.toFixed(1)}" x2="${(cx + boxW / 2).toFixed(1)}" y2="${yMed.toFixed(1)}" stroke="${g.color}" stroke-width="2.6"/>
                ${g.mean !== null ? `<polygon points="${cx.toFixed(1)},${(yOf(g.mean) - 4).toFixed(1)} ${(cx + 4).toFixed(1)},${yOf(g.mean).toFixed(1)} ${cx.toFixed(1)},${(yOf(g.mean) + 4).toFixed(1)} ${(cx - 4).toFixed(1)},${yOf(g.mean).toFixed(1)}" fill="var(--bg-elev)" stroke="${g.color}" stroke-width="1.6"/>` : ""}
                ${g.outliers.map((ov) => `<circle cx="${cx.toFixed(1)}" cy="${yOf(ov).toFixed(1)}" r="3" fill="${PALETTE.rose}" opacity="0.85"/>`).join("")}
                <text x="${cx.toFixed(1)}" y="${H - 10}" text-anchor="middle" class="iui-ax-txt">${escHtml(g.label.slice(0, 10))}</text>
              </g>`;
          }).join("")}
        </svg>`;

      const svgEl = wrap.querySelector("svg");
      const readout = wrap.querySelector(".iui-line-readout");
      const tools = wrap.querySelector(".iui-chart-tools");
      tools.appendChild(makeToolBtn("PNG", () => exportSvgAsPng(svgEl, chartTitle || "分组分布箱线图", "georisk_boxplot"), "导出 PNG 图片"));
      tools.appendChild(makeToolBtn("CSV", () => {
        downloadCsv(chartTitle || "boxplot", ["分组", "样本数", "下须", "Q1", "中位数", "Q3", "上须", "均值", "异常值数"],
          groups.map((g) => [g.label, g.n, g.min, g.q1, g.median, g.q3, g.max, g.mean ?? "", g.outliers.length]));
      }, "导出箱线统计 CSV"));

      wrap.querySelectorAll("[data-bx]").forEach((el) => {
        const g = groups[Number(el.dataset.bx)];
        const show = () => {
          wrap.querySelectorAll(".iui-box-grp").forEach((n) => n.classList.toggle("is-hi", n === el));
          readout.innerHTML = `<b>${escHtml(g.label)}</b>${g.n ? ` (n=${g.n})` : ""} · 中位 <strong>${escHtml(fmtNum(g.median))}${escHtml(unit)}</strong> · Q1~Q3: ${escHtml(fmtNum(g.q1))}~${escHtml(fmtNum(g.q3))}${g.mean !== null ? ` · 均值 ${escHtml(fmtNum(g.mean))}` : ""}${g.outliers.length ? ` · <span style="color:var(--rose)">异常 ${g.outliers.length} 个</span>` : ""}`;
        };
        el.addEventListener("mouseenter", show);
        el.addEventListener("click", show);
      });
      return wrap;
    }

    /* ---- 4. MULTI-SERIES LINE & DUAL-Y-AXIS COMBO CHART (With Legend, Crosshair, Range Zoom) ---- */
    if (kind === "line" || kind === "multi-line" || kind === "area" || kind === "combo") {
      let labels = Array.isArray(blk.labels) ? blk.labels.map(String) : [];
      const allSeries = [];
      if (hasMultiSeries) {
        blk.series.forEach((s, idx) => {
          allSeries.push({
            name: String(s.name ?? s.label ?? `序列 ${idx + 1}`),
            type: String(s.type || "line").toLowerCase(),
            axis: String(s.axis || "left").toLowerCase() === "right" ? "right" : "left",
            unit: s.unit != null ? String(s.unit) : (String(s.axis || "").toLowerCase() === "right" ? (blk.yRightUnit || "") : (blk.yLeftUnit || blk.unit || "")),
            color: s.color || toneColor(s.tone, String(s.name || ""), idx),
            dashed: Boolean(s.dashed),
            data: Array.isArray(s.data) ? s.data.map((v) => (v == null ? NaN : Number(v))) : [],
          });
        });
      } else if (Array.isArray(blk.data) && blk.data.length) {
        labels = blk.data.map((d, idx) => String(d.label ?? d.name ?? `#${idx + 1}`));
        allSeries.push({
          name: blk.seriesName || blk.title || "观测值",
          type: "line",
          axis: "left",
          unit: blk.unit || blk.yLeftUnit || "",
          color: toneColor(blk.tone, "", 0),
          dashed: false,
          data: blk.data.map((d) => Number(d.value ?? d.y ?? NaN)),
          subs: blk.data.map((d) => (d.sub ? String(d.sub) : "")),
        });
      }
      if (hasSecondary) {
        blk.secondarySeries.forEach((s, idx) => {
          allSeries.push({
            name: String(s.name ?? s.label ?? `副轴 ${idx + 1}`),
            type: String(s.type || "bar").toLowerCase(),
            axis: "right",
            unit: s.unit != null ? String(s.unit) : (blk.yRightUnit || ""),
            color: s.color || toneColor(s.tone || "sky", String(s.name || ""), allSeries.length + idx),
            dashed: Boolean(s.dashed),
            data: Array.isArray(s.data) ? s.data.map((v) => (v == null ? NaN : Number(v))) : [],
          });
        });
      }
      if (!labels.length && allSeries.length) {
        labels = allSeries[0].data.map((_, i) => `#${i + 1}`);
      }
      if (!labels.length || !allSeries.length) {
        wrap.innerHTML = `<div class="iui-empty">暂无时序图表数据</div>`;
        return wrap;
      }

      const totalN = labels.length;
      let startIdx = 0;
      let endIdx = totalN - 1;
      const hiddenSeries = new Set();
      const thresholds = [];
      if (blk.threshold && Number.isFinite(Number(blk.threshold.value))) thresholds.push(blk.threshold);
      if (Array.isArray(blk.thresholds)) {
        blk.thresholds.forEach((t) => { if (t && Number.isFinite(Number(t.value))) thresholds.push(t); });
      }

      const renderMulti = () => {
        const subLabels = labels.slice(startIdx, endIdx + 1);
        const visSeries = allSeries.filter((_, si) => !hiddenSeries.has(si));
        const leftSeries = visSeries.filter((s) => s.axis !== "right");
        const rightSeries = visSeries.filter((s) => s.axis === "right");
        const hasRight = rightSeries.length > 0;

        const leftVals = leftSeries.flatMap((s) => s.data.slice(startIdx, endIdx + 1)).filter(Number.isFinite);
        thresholds.forEach((t) => { if (String(t.axis || "left") !== "right") leftVals.push(Number(t.value)); });
        const rightVals = rightSeries.flatMap((s) => s.data.slice(startIdx, endIdx + 1)).filter(Number.isFinite);
        thresholds.forEach((t) => { if (String(t.axis || "left") === "right") rightVals.push(Number(t.value)); });

        const lb = niceBounds(leftVals, leftSeries.some((s) => s.type === "bar"));
        const rb = hasRight ? niceBounds(rightVals, rightSeries.some((s) => s.type === "bar")) : null;

        const W = 520, H = 228, padL = 50, padR = hasRight ? 50 : 18, padT = 22, padB = 30;
        const plotW = W - padL - padR, plotH = H - padT - padB;
        const n = subLabels.length;
        // Bar series (typically right-axis rainfall or left-axis bars)
        const barSeries = visSeries.filter((s) => s.type === "bar");
        const lineSeries = visSeries.filter((s) => s.type !== "bar");
        const xInset = barSeries.length ? 14 : 6;
        const innerW = Math.max(40, plotW - xInset * 2);
        const xOf = (i) => padL + xInset + (n <= 1 ? innerW / 2 : (i / (n - 1)) * innerW);
        const yLeft = (v) => padT + (1 - (v - lb.min) / Math.max(lb.max - lb.min, 1e-9)) * plotH;
        const yRight = (v) => padT + (1 - (v - rb.min) / Math.max(rb.max - rb.min, 1e-9)) * plotH;

        const lTicks = [lb.max, (lb.max + lb.min) / 2, lb.min];
        const rTicks = rb ? [rb.max, (rb.max + rb.min) / 2, rb.min] : [];

        const singleBandW = n > 1 ? Math.max(3, Math.min(18, (innerW / n) * 0.58)) : 24;
        const eachBarW = barSeries.length ? Math.max(2, singleBandW / barSeries.length) : 0;

        const barSvg = barSeries.map((s, bi) => {
          const yFn = s.axis === "right" && rb ? yRight : yLeft;
          const zeroY = yFn(Math.max((s.axis === "right" && rb ? rb.min : lb.min), Math.min(0, (s.axis === "right" && rb ? rb.max : lb.max))));
          return subLabels.map((_, i) => {
            const v = s.data[startIdx + i];
            if (!Number.isFinite(v)) return "";
            const yv = yFn(v);
            const top = Math.min(yv, zeroY);
            const h = Math.max(1.5, Math.abs(zeroY - yv));
            const x = xOf(i) - singleBandW / 2 + bi * eachBarW;
            return `<rect class="iui-ts-bar" data-xi="${i}" x="${x.toFixed(1)}" y="${top.toFixed(1)}" width="${Math.max(2, eachBarW - 1).toFixed(1)}" height="${h.toFixed(1)}" rx="2" fill="${escHtml(s.color)}" fill-opacity="0.34" stroke="${escHtml(s.color)}" stroke-opacity="0.55" stroke-width="0.8"/>`;
          }).join("");
        }).join("");

        const lineSvg = lineSeries.map((s, li) => {
          const yFn = s.axis === "right" && rb ? yRight : yLeft;
          let pathD = "";
          let areaD = "";
          let started = false;
          let firstX = null, lastX = null;
          const dots = [];
          for (let i = 0; i < n; i++) {
            const v = s.data[startIdx + i];
            if (!Number.isFinite(v)) { started = false; continue; }
            const px = xOf(i), py = yFn(v);
            pathD += `${started ? " L" : "M"}${px.toFixed(1)},${py.toFixed(1)}`;
            if (firstX === null) firstX = px;
            lastX = px;
            started = true;
            if (n <= 45) {
              dots.push(`<circle class="iui-ts-dot" data-xi="${i}" cx="${px.toFixed(1)}" cy="${py.toFixed(1)}" r="2.8" fill="var(--bg-elev)" stroke="${escHtml(s.color)}" stroke-width="1.8"/>`);
            }
          }
          const gradId = `ig_${hashStr(s.name + li + startIdx + endIdx)}`;
          const showArea = lineSeries.length === 1 && !barSeries.length && firstX !== null;
          if (showArea) {
            areaD = `${pathD} L${lastX.toFixed(1)},${(padT + plotH).toFixed(1)} L${firstX.toFixed(1)},${(padT + plotH).toFixed(1)} Z`;
          }
          return `
            ${showArea ? `<defs><linearGradient id="${gradId}" x1="0" y1="0" x2="0" y2="1"><stop offset="0%" stop-color="${escHtml(s.color)}" stop-opacity="0.22"/><stop offset="100%" stop-color="${escHtml(s.color)}" stop-opacity="0.01"/></linearGradient></defs><path d="${areaD}" fill="url(#${gradId})"/>` : ""}
            <path d="${pathD}" fill="none" stroke="${escHtml(s.color)}" stroke-width="2.15" ${s.dashed ? 'stroke-dasharray="5 4"' : ""} stroke-linecap="round" stroke-linejoin="round"/>
            ${dots.join("")}`;
        }).join("");

        const thrSvg = thresholds.map((t) => {
          const isR = String(t.axis || "left") === "right" && rb;
          const ty = (isR ? yRight : yLeft)(Number(t.value));
          if (ty < padT - 4 || ty > padT + plotH + 4) return "";
          const col = t.color || PALETTE.rose;
          return `<line x1="${padL}" y1="${ty.toFixed(1)}" x2="${W - padR}" y2="${ty.toFixed(1)}" stroke="${escHtml(col)}" stroke-width="1.3" stroke-dasharray="5 4"/>
            <text x="${W - padR - 2}" y="${Math.max(12, ty - 4).toFixed(1)}" text-anchor="end" class="iui-thr-txt" style="fill:${escHtml(col)}">${escHtml(t.label || "阈值")} (${escHtml(fmtNum(t.value))})</text>`;
        }).join("");

        const isZoomed = startIdx > 0 || endIdx < totalN - 1;
        wrap.innerHTML = `
          <div class="iui-chart-head">
            <span class="iui-line-readout">移动光标查看多序列同步读数</span>
            <div class="iui-chart-tools"></div>
          </div>
          ${allSeries.length > 1 ? `
            <div class="iui-legend-pills">
              ${allSeries.map((s, si) => {
                const off = hiddenSeries.has(si);
                const tag = s.axis === "right" ? "右轴" : (hasRight ? "左轴" : "");
                return `<button type="button" class="iui-leg-pill${off ? " is-off" : ""}" data-ts-ser="${si}">
                  <i class="${s.type === "bar" ? "is-bar" : ""}" style="background:${escHtml(s.color)}"></i>
                  ${escHtml(s.name)}${s.unit ? ` (${escHtml(s.unit)})` : ""}${tag ? `<small>${tag}</small>` : ""}
                </button>`;
              }).join("")}
            </div>` : ""}
          <svg viewBox="0 0 ${W} ${H}" class="iui-line-svg">
            ${lTicks.map((tv) => {
              const ty = yLeft(tv).toFixed(1);
              return `<line x1="${padL}" y1="${ty}" x2="${W - padR}" y2="${ty}" stroke="var(--border-soft)" stroke-dasharray="3 3"/>
                <text x="${padL - 7}" y="${Number(ty) + 3.5}" text-anchor="end" class="iui-ax-txt">${escHtml(fmtAxis(tv))}</text>`;
            }).join("")}
            ${rTicks.map((tv) => {
              const ty = yRight(tv).toFixed(1);
              return `<text x="${W - padR + 7}" y="${Number(ty) + 3.5}" text-anchor="start" class="iui-ax-txt" style="fill:${escHtml(rightSeries[0]?.color || PALETTE.sky)}">${escHtml(fmtAxis(tv))}</text>`;
            }).join("")}
            ${blk.yLeftLabel ? `<text x="${padL}" y="11" text-anchor="start" class="iui-ax-txt">${escHtml(blk.yLeftLabel)}</text>` : ""}
            ${hasRight && blk.yRightLabel ? `<text x="${W - padR}" y="11" text-anchor="end" class="iui-ax-txt" style="fill:${escHtml(rightSeries[0]?.color || PALETTE.sky)}">${escHtml(blk.yRightLabel)}</text>` : ""}
            ${barSvg}
            ${lineSvg}
            ${thrSvg}
            <line class="iui-xhair" x1="-10" y1="${padT}" x2="-10" y2="${padT + plotH}" stroke="var(--ink-4)" stroke-width="1" stroke-dasharray="3 3" opacity="0"/>
            <g class="iui-xhair-dots"></g>
            ${subLabels.map((lbTxt, i) => {
              if (n <= 7 || i === 0 || i === n - 1 || i % Math.ceil(n / 5) === 0) {
                return `<text x="${xOf(i).toFixed(1)}" y="${H - 8}" text-anchor="middle" class="iui-ax-txt">${escHtml(lbTxt)}</text>`;
              }
              return "";
            }).join("")}
            <rect class="iui-hover-plane" x="${padL}" y="${padT}" width="${plotW}" height="${plotH}" fill="transparent" style="cursor:crosshair"/>
          </svg>
          ${totalN >= 8 ? `
            <div class="iui-zoom-bar">
              <span class="iui-zoom-lbl">区间缩放：<b>${escHtml(subLabels[0])}</b> ~ <b>${escHtml(subLabels[n - 1])}</b> (${n}/${totalN})</span>
              <div class="iui-zoom-sliders">
                <input type="range" class="iui-zoom-rng" data-z="start" min="0" max="${totalN - 2}" value="${startIdx}" aria-label="起始位置">
                <input type="range" class="iui-zoom-rng" data-z="end" min="1" max="${totalN - 1}" value="${endIdx}" aria-label="结束位置">
              </div>
            </div>` : ""}`;

        const svgEl = wrap.querySelector("svg");
        const readout = wrap.querySelector(".iui-line-readout");
        const xhair = wrap.querySelector(".iui-xhair");
        const xDots = wrap.querySelector(".iui-xhair-dots");
        const hoverPlane = wrap.querySelector(".iui-hover-plane");
        const tools = wrap.querySelector(".iui-chart-tools");

        if (isZoomed) {
          tools.appendChild(makeToolBtn("重置缩放", () => { startIdx = 0; endIdx = totalN - 1; renderMulti(); }, "恢复完整时间范围"));
        }
        tools.appendChild(makeToolBtn("PNG", () => exportSvgAsPng(svgEl, chartTitle || "时序分析图", "georisk_timeseries"), "导出 PNG 图片"));
        tools.appendChild(makeToolBtn("CSV", () => {
          const hdr = ["时间/横轴", ...visSeries.map((s) => s.unit ? `${s.name}(${s.unit})` : s.name)];
          const csvRows = subLabels.map((lbTxt, i) => [lbTxt, ...visSeries.map((s) => {
            const v = s.data[startIdx + i];
            return Number.isFinite(v) ? v : "";
          })]);
          downloadCsv(chartTitle || "timeseries", hdr, csvRows);
        }, "导出当前区间 CSV"));

        wrap.querySelectorAll("[data-ts-ser]").forEach((btn) => {
          btn.addEventListener("click", () => {
            const si = Number(btn.dataset.tsSer);
            if (hiddenSeries.has(si)) hiddenSeries.delete(si);
            else if (allSeries.length - hiddenSeries.size > 1) hiddenSeries.add(si);
            renderMulti();
          });
        });

        wrap.querySelectorAll(".iui-zoom-rng").forEach((inp) => {
          inp.addEventListener("input", () => {
            const val = Number(inp.value);
            if (inp.dataset.z === "start") {
              startIdx = Math.min(val, endIdx - 2);
              if (startIdx < 0) startIdx = 0;
            } else {
              endIdx = Math.max(val, startIdx + 2);
              if (endIdx > totalN - 1) endIdx = totalN - 1;
            }
            renderMulti();
          });
        });

        const showAt = (i) => {
          const clamped = Math.max(0, Math.min(n - 1, i));
          const gx = xOf(clamped);
          xhair.setAttribute("x1", gx.toFixed(1));
          xhair.setAttribute("x2", gx.toFixed(1));
          xhair.setAttribute("opacity", "0.75");
          const parts = [`<b>${escHtml(subLabels[clamped])}</b>`];
          const dotParts = [];
          visSeries.forEach((s) => {
            const v = s.data[startIdx + clamped];
            if (!Number.isFinite(v)) return;
            parts.push(`<span class="iui-rd-item"><i style="background:${escHtml(s.color)}"></i>${escHtml(s.name)} <strong>${escHtml(fmtNum(v))}${escHtml(s.unit)}</strong></span>`);
            if (s.type !== "bar") {
              const py = (s.axis === "right" && rb ? yRight : yLeft)(v);
              dotParts.push(`<circle cx="${gx.toFixed(1)}" cy="${py.toFixed(1)}" r="4.6" fill="${escHtml(s.color)}" stroke="var(--bg-elev)" stroke-width="2"/>`);
            }
          });
          xDots.innerHTML = dotParts.join("");
          readout.innerHTML = parts.join(" ");
        };

        if (hoverPlane) {
          const handleMove = (ev) => {
            const rect = svgEl.getBoundingClientRect();
            if (!rect.width) return;
            const relX = ((ev.clientX - rect.left) / rect.width) * W;
            const frac = (relX - (padL + xInset)) / Math.max(innerW, 1);
            const idx = Math.round(frac * (n - 1));
            showAt(idx);
          };
          hoverPlane.addEventListener("mousemove", handleMove);
          hoverPlane.addEventListener("click", handleMove);
          hoverPlane.addEventListener("mouseleave", () => {
            xhair.setAttribute("opacity", "0");
            xDots.innerHTML = "";
          });
        }
      };
      renderMulti();
      return wrap;
    }

    /* ---- 5. MULTI-SERIES GROUPED / STACKED BAR CHART ---- */
    if ((kind === "bar" || kind === "grouped-bar" || kind === "stacked-bar") && hasMultiSeries) {
      const labels = Array.isArray(blk.labels) ? blk.labels.map(String) : [];
      const allSeries = blk.series.map((s, idx) => ({
        name: String(s.name ?? s.label ?? `组 ${idx + 1}`),
        color: s.color || toneColor(s.tone, String(s.name || ""), idx),
        unit: s.unit != null ? String(s.unit) : (blk.unit || ""),
        data: Array.isArray(s.data) ? s.data.map((v) => Number(v ?? 0)) : [],
      }));
      if (!labels.length || !allSeries.length) {
        wrap.innerHTML = `<div class="iui-empty">暂无多系列柱图数据</div>`;
        return wrap;
      }
      let stacked = kind === "stacked-bar" || Boolean(blk.stacked);
      const hiddenSeries = new Set();

      const renderMultiBar = () => {
        const visSeries = allSeries.filter((_, si) => !hiddenSeries.has(si));
        const n = labels.length;
        let valsForBounds = [];
        if (stacked) {
          for (let i = 0; i < n; i++) {
            let posSum = 0, negSum = 0;
            visSeries.forEach((s) => {
              const v = s.data[i] || 0;
              if (v >= 0) posSum += v; else negSum += v;
            });
            valsForBounds.push(posSum, negSum);
          }
        } else {
          valsForBounds = visSeries.flatMap((s) => s.data);
        }
        const yb = niceBounds(valsForBounds, true);
        const W = 520, H = 220, padL = 48, padR = 16, padT = 16, padB = 34;
        const plotW = W - padL - padR, plotH = H - padT - padB;
        const yOf = (v) => padT + (1 - (v - yb.min) / Math.max(yb.max - yb.min, 1e-9)) * plotH;
        const zeroY = yOf(Math.max(yb.min, Math.min(0, yb.max)));
        const bandW = plotW / Math.max(1, n);
        const groupW = Math.min(54, bandW * 0.68);
        const yTicks = [yb.max, (yb.max + yb.min) / 2, yb.min];

        const barsSvg = labels.map((lbTxt, i) => {
          const cx = padL + bandW * i + bandW / 2;
          let inner = "";
          if (stacked) {
            let accPos = 0, accNeg = 0;
            visSeries.forEach((s) => {
              const v = s.data[i] || 0;
              if (v === 0) return;
              const y0 = v >= 0 ? yOf(accPos) : yOf(accNeg);
              const y1 = v >= 0 ? yOf(accPos + v) : yOf(accNeg + v);
              if (v >= 0) accPos += v; else accNeg += v;
              inner += `<rect x="${(cx - groupW / 2).toFixed(1)}" y="${Math.min(y0, y1).toFixed(1)}" width="${groupW.toFixed(1)}" height="${Math.max(1.5, Math.abs(y1 - y0)).toFixed(1)}" rx="2.5" fill="${escHtml(s.color)}" opacity="0.88"/>`;
            });
          } else {
            const subW = Math.max(4, groupW / Math.max(1, visSeries.length));
            visSeries.forEach((s, si) => {
              const v = s.data[i] || 0;
              const yv = yOf(v);
              const x = cx - groupW / 2 + si * subW;
              inner += `<rect x="${x.toFixed(1)}" y="${Math.min(yv, zeroY).toFixed(1)}" width="${Math.max(3, subW - 2).toFixed(1)}" height="${Math.max(1.5, Math.abs(zeroY - yv)).toFixed(1)}" rx="2.5" fill="${escHtml(s.color)}" opacity="0.88"/>`;
            });
          }
          return `
            <g class="iui-mbar-grp" data-mbi="${i}">
              <rect x="${(cx - bandW * 0.45).toFixed(1)}" y="${padT}" width="${(bandW * 0.9).toFixed(1)}" height="${plotH}" fill="transparent"/>
              ${inner}
              <text x="${cx.toFixed(1)}" y="${H - 10}" text-anchor="middle" class="iui-ax-txt">${escHtml(lbTxt.slice(0, 10))}</text>
            </g>`;
        }).join("");

        wrap.innerHTML = `
          <div class="iui-chart-head">
            <span class="iui-line-readout">悬停分类查看各组对比数值</span>
            <div class="iui-chart-tools"></div>
          </div>
          <div class="iui-legend-pills">
            ${allSeries.map((s, si) => `
              <button type="button" class="iui-leg-pill${hiddenSeries.has(si) ? " is-off" : ""}" data-mb-ser="${si}">
                <i class="is-bar" style="background:${escHtml(s.color)}"></i>${escHtml(s.name)}
              </button>`).join("")}
          </div>
          <svg viewBox="0 0 ${W} ${H}" class="iui-line-svg">
            ${yTicks.map((tv) => {
              const ty = yOf(tv).toFixed(1);
              return `<line x1="${padL}" y1="${ty}" x2="${W - padR}" y2="${ty}" stroke="var(--border-soft)" stroke-dasharray="3 3"/>
                <text x="${padL - 6}" y="${Number(ty) + 3.5}" text-anchor="end" class="iui-ax-txt">${escHtml(fmtNum(tv))}</text>`;
            }).join("")}
            <line x1="${padL}" y1="${zeroY.toFixed(1)}" x2="${W - padR}" y2="${zeroY.toFixed(1)}" stroke="var(--border)" stroke-width="1"/>
            ${barsSvg}
          </svg>`;

        const svgEl = wrap.querySelector("svg");
        const readout = wrap.querySelector(".iui-line-readout");
        const tools = wrap.querySelector(".iui-chart-tools");
        tools.appendChild(makeToolBtn(stacked ? "切换分组" : "切换堆叠", () => { stacked = !stacked; renderMultiBar(); }));
        tools.appendChild(makeToolBtn("PNG", () => exportSvgAsPng(svgEl, chartTitle || "多系列对比柱图", "georisk_bar"), "导出 PNG 图片"));
        tools.appendChild(makeToolBtn("CSV", () => {
          const hdr = ["分类", ...visSeries.map((s) => s.name)];
          downloadCsv(chartTitle || "bar", hdr, labels.map((lb, i) => [lb, ...visSeries.map((s) => s.data[i] ?? "")]));
        }, "导出 CSV"));

        wrap.querySelectorAll("[data-mb-ser]").forEach((btn) => {
          btn.addEventListener("click", () => {
            const si = Number(btn.dataset.mbSer);
            if (hiddenSeries.has(si)) hiddenSeries.delete(si);
            else if (allSeries.length - hiddenSeries.size > 1) hiddenSeries.add(si);
            renderMultiBar();
          });
        });
        wrap.querySelectorAll("[data-mbi]").forEach((g) => {
          const i = Number(g.dataset.mbi);
          const show = () => {
            const parts = [`<b>${escHtml(labels[i])}</b>`];
            visSeries.forEach((s) => {
              parts.push(`<span class="iui-rd-item"><i style="background:${escHtml(s.color)}"></i>${escHtml(s.name)} <strong>${escHtml(fmtNum(s.data[i]))}${escHtml(s.unit)}</strong></span>`);
            });
            readout.innerHTML = parts.join(" ");
          };
          g.addEventListener("mouseenter", show);
          g.addEventListener("click", show);
        });
      };
      renderMultiBar();
      return wrap;
    }

    /* ---- 6. SINGLE-SERIES DATA NORMALIZATION (Donut, Histogram, Ranked Bar) ---- */
    const data = Array.isArray(blk.data) ? blk.data.map((d, idx) => ({
      label: String(d.label ?? d.name ?? `#${idx + 1}`),
      value: Number(d.value ?? d.count ?? d.y ?? 0),
      unit: d.unit != null ? String(d.unit) : (blk.unit || ""),
      sub: d.sub ? String(d.sub) : (d.pct != null ? `${d.pct}%` : ""),
      color: d.color || toneColor(d.tone, String(d.label ?? d.name ?? ""), idx),
      idx,
    })) : [];
    if (!data.length) {
      wrap.innerHTML = `<div class="iui-empty">暂无图表数据</div>`;
      return wrap;
    }

    if (kind === "histogram") {
      const maxV = Math.max(...data.map((d) => d.value), 1);
      const W = 500, H = 200, padL = 42, padR = 14, padT = 16, padB = 34;
      const plotW = W - padL - padR, plotH = H - padT - padB;
      const bw = plotW / data.length;
      const yOf = (v) => padT + (1 - v / (maxV * 1.1)) * plotH;
      const col = toneColor(blk.tone || "teal", "", 0);

      wrap.innerHTML = `
        <div class="iui-chart-head">
          <span class="iui-line-readout">悬停柱体查看区间频数分布</span>
          <div class="iui-chart-tools"></div>
        </div>
        <svg viewBox="0 0 ${W} ${H}" class="iui-line-svg">
          ${[maxV, maxV / 2, 0].map((tv) => {
            const ty = yOf(tv).toFixed(1);
            return `<line x1="${padL}" y1="${ty}" x2="${W - padR}" y2="${ty}" stroke="var(--border-soft)" stroke-dasharray="3 3"/>
              <text x="${padL - 6}" y="${Number(ty) + 3.5}" text-anchor="end" class="iui-ax-txt">${escHtml(fmtNum(tv))}</text>`;
          }).join("")}
          ${data.map((d, idx) => {
            const x = padL + idx * bw + 1;
            const y = yOf(d.value);
            const h = Math.max(1.5, padT + plotH - y);
            return `<g class="iui-hist-bin" data-hi="${idx}">
              <rect x="${x.toFixed(1)}" y="${y.toFixed(1)}" width="${Math.max(2, bw - 2).toFixed(1)}" height="${h.toFixed(1)}" rx="3" fill="${col}" fill-opacity="0.72"/>
              ${(data.length <= 8 || idx === 0 || idx === data.length - 1 || idx % Math.ceil(data.length / 5) === 0)
                ? `<text x="${(x + bw / 2).toFixed(1)}" y="${H - 10}" text-anchor="middle" class="iui-ax-txt">${escHtml(d.label)}</text>` : ""}
            </g>`;
          }).join("")}
        </svg>`;
      const svgEl = wrap.querySelector("svg");
      const readout = wrap.querySelector(".iui-line-readout");
      const tools = wrap.querySelector(".iui-chart-tools");
      tools.appendChild(makeToolBtn("PNG", () => exportSvgAsPng(svgEl, chartTitle || "分布直方图", "georisk_hist"), "导出 PNG 图片"));
      tools.appendChild(makeToolBtn("CSV", () => {
        downloadCsv(chartTitle || "histogram", ["区间", "频数", "说明"], data.map((d) => [d.label, d.value, d.sub]));
      }, "导出 CSV"));
      wrap.querySelectorAll("[data-hi]").forEach((g) => {
        const d = data[Number(g.dataset.hi)];
        const show = () => {
          wrap.querySelectorAll(".iui-hist-bin").forEach((n) => n.classList.toggle("is-hi", n === g));
          readout.innerHTML = `区间 <b>${escHtml(d.label)}</b> · 频数 <strong style="color:var(--accent-ink)">${escHtml(fmtNum(d.value))}${escHtml(d.unit)}</strong>${d.sub ? ` (${escHtml(d.sub)})` : ""}`;
        };
        g.addEventListener("mouseenter", show);
        g.addEventListener("click", show);
      });
      return wrap;
    }

    if (kind === "donut" || kind === "pie") {
      const total = data.reduce((s, d) => s + Math.max(0, d.value), 0) || 1;
      const r = 52;
      const circ = 2 * Math.PI * r;
      let offset = 0;
      const segs = data.map((d) => {
        const frac = Math.max(0, d.value) / total;
        const dash = frac * circ;
        const seg = { ...d, frac, dash, offset };
        offset += dash;
        return seg;
      });
      const defaultCenterVal = blk.centerValue != null ? String(blk.centerValue) : `${fmtNum(total)}${blk.unit || ""}`;
      const defaultCenterLbl = blk.centerLabel || "总计";

      wrap.innerHTML = `
        <div class="iui-chart-head" style="justify-content:flex-end;margin-bottom:4px">
          <div class="iui-chart-tools"></div>
        </div>
        <div class="iui-donut-wrap">
          <div class="iui-donut-svg-box">
            <svg viewBox="0 0 140 140" class="iui-donut-svg" aria-label="${escHtml(chartTitle || "分布图")}">
              <circle cx="70" cy="70" r="${r}" fill="none" stroke="var(--border-soft)" stroke-width="18"></circle>
              ${segs.map((s, k) => `
                <circle class="iui-donut-seg" data-seg="${k}" cx="70" cy="70" r="${r}" fill="none"
                  stroke="${escHtml(s.color)}" stroke-width="18"
                  stroke-dasharray="${s.dash.toFixed(2)} ${(circ - s.dash).toFixed(2)}"
                  stroke-dashoffset="${(-s.offset).toFixed(2)}"
                  transform="rotate(-90 70 70)"></circle>`).join("")}
            </svg>
            <div class="iui-donut-center">
              <strong class="iui-dc-val">${escHtml(defaultCenterVal)}</strong>
              <span class="iui-dc-lbl">${escHtml(defaultCenterLbl)}</span>
            </div>
          </div>
          <div class="iui-donut-legend">
            ${segs.map((s, k) => {
              const hideDupVal = s.unit.trim() === "%" && Math.abs(total - 100) < 1.5;
              return `
              <button type="button" class="iui-leg-row" data-seg="${k}">
                <span class="iui-leg-dot" style="background:${escHtml(s.color)}"></span>
                <span class="iui-leg-name">${escHtml(s.label)}</span>
                ${hideDupVal ? "" : `<span class="iui-leg-val">${escHtml(fmtNum(s.value))}${escHtml(s.unit)}</span>`}
                <span class="iui-leg-pct">${(s.frac * 100).toFixed(1)}%</span>
              </button>`;
            }).join("")}
          </div>
        </div>`;

      const svgEl = wrap.querySelector("svg");
      const tools = wrap.querySelector(".iui-chart-tools");
      tools.appendChild(makeToolBtn("PNG", () => exportSvgAsPng(svgEl, chartTitle || "占比分布图", "georisk_donut"), "导出 PNG 图片"));
      tools.appendChild(makeToolBtn("CSV", () => {
        downloadCsv(chartTitle || "donut", ["类别", "数值", "占比(%)"], segs.map((s) => [s.label, s.value, (s.frac * 100).toFixed(2)]));
      }, "导出 CSV"));

      const valEl = wrap.querySelector(".iui-dc-val");
      const lblEl = wrap.querySelector(".iui-dc-lbl");
      const setActive = (k) => {
        wrap.querySelectorAll("[data-seg]").forEach((n) => {
          const hit = k !== null && Number(n.dataset.seg) === k;
          n.classList.toggle("is-hi", hit);
          n.classList.toggle("is-dim", k !== null && !hit);
        });
        if (k === null) {
          valEl.textContent = defaultCenterVal;
          lblEl.textContent = defaultCenterLbl;
        } else {
          const s = segs[k];
          valEl.textContent = `${(s.frac * 100).toFixed(1)}%`;
          lblEl.textContent = `${s.label} · ${fmtNum(s.value)}${s.unit}`;
        }
      };
      wrap.querySelectorAll("[data-seg]").forEach((n) => {
        const k = Number(n.dataset.seg);
        n.addEventListener("mouseenter", () => setActive(k));
        n.addEventListener("focus", () => setActive(k));
        n.addEventListener("mouseleave", () => setActive(null));
        n.addEventListener("blur", () => setActive(null));
        n.addEventListener("click", () => setActive(k));
      });
      return wrap;
    }

    // Default: interactive ranked horizontal bar chart with sort toggle + CSV export
    let sortDesc = Boolean(blk.sort === "desc");
    const renderBars = () => {
      const rows = sortDesc ? [...data].sort((a, b) => b.value - a.value) : [...data];
      const maxVal = Math.max(...rows.map((r) => Math.abs(r.value)), 1e-9);
      wrap.innerHTML = `
        <div class="iui-chart-bar-hd">
          <span class="iui-chart-note">${escHtml(blk.subtitle || `共 ${data.length} 项`)}</span>
          <div class="iui-chart-tools">
            ${data.length > 2 ? `<button type="button" class="iui-mini-toggle" data-toggle-sort>${sortDesc ? "按原序" : "按数值降序"}</button>` : ""}
          </div>
        </div>
        <div class="iui-bars">
          ${rows.map((r) => {
            const pct = Math.max(2, Math.min(100, (Math.abs(r.value) / maxVal) * 100));
            return `
              <div class="iui-bar-item">
                <div class="iui-bar-top">
                  <span class="iui-bar-lbl">${escHtml(r.label)}${r.sub ? `<small>${escHtml(r.sub)}</small>` : ""}</span>
                  <strong class="iui-bar-val">${escHtml(fmtNum(r.value))}${escHtml(r.unit)}</strong>
                </div>
                <div class="iui-bar-track">
                  <div class="iui-bar-fill" style="width:${pct.toFixed(1)}%;background:${escHtml(r.color)}"></div>
                </div>
              </div>`;
          }).join("")}
        </div>`;
      wrap.querySelector(".iui-chart-tools")?.appendChild(
        makeToolBtn("CSV", () => downloadCsv(chartTitle || "ranked_bar", ["类别", "数值", "单位", "说明"], rows.map((r) => [r.label, r.value, r.unit, r.sub])), "导出 CSV")
      );
      wrap.querySelector("[data-toggle-sort]")?.addEventListener("click", () => {
        sortDesc = !sortDesc;
        renderBars();
      });
    };
    renderBars();
    return wrap;
  }

  function renderCompareBlock(blk, host) {
    const rows = Array.isArray(blk.rows) ? blk.rows : [];
    const leftLabel = blk.leftLabel || "规范要求";
    const rightLabel = blk.rightLabel || "当前实测";
    const wrap = document.createElement("div");
    wrap.className = "iui-compare";
    const statusMap = {
      ok: { text: "合规", cls: "t-teal" },
      pass: { text: "合规", cls: "t-teal" },
      warn: { text: "需关注", cls: "t-amber" },
      risk: { text: "超标", cls: "t-rose" },
      fail: { text: "超标", cls: "t-rose" },
      info: { text: "参考", cls: "t-sky" },
    };
    wrap.innerHTML = rows.map((r, idx) => {
      const st = statusMap[String(r.status || "").toLowerCase()] || (r.statusLabel ? { text: r.statusLabel, cls: "t-sky" } : null);
      return `
        <div class="iui-cmp-row">
          <div class="iui-cmp-hd">
            <b>${escHtml(r.topic || r.label || `条目 ${idx + 1}`)}</b>
            <div class="iui-cmp-hd-r">
              ${st ? `<span class="iui-pill ${st.cls}">${escHtml(r.statusLabel || st.text)}</span>` : ""}
              ${r.cite ? `<button type="button" class="iui-cite-btn" data-cite-idx="${idx}">${escHtml(typeof r.cite === "string" ? r.cite : (r.cite.label || r.cite.filename || "查看原文"))}</button>` : ""}
            </div>
          </div>
          <div class="iui-cmp-cols">
            <div class="iui-cmp-col"><span>${escHtml(leftLabel)}</span><p>${escHtml(r.left ?? "—")}</p></div>
            <div class="iui-cmp-col"><span>${escHtml(rightLabel)}</span><p>${escHtml(r.right ?? "—")}</p></div>
          </div>
          ${r.note ? `<div class="iui-cmp-note">${escHtml(r.note)}</div>` : ""}
        </div>`;
    }).join("");
    wrap.querySelectorAll("[data-cite-idx]").forEach((btn) => {
      btn.addEventListener("click", () => {
        const r = rows[Number(btn.dataset.citeIdx)];
        if (r && r.cite && host && typeof host.openDoc === "function") {
          host.openDoc(r.cite);
        }
      });
    });
    return wrap;
  }

  function evalThresholdBadge(val, thresholds) {
    if (!Number.isFinite(val) || !Array.isArray(thresholds)) return null;
    for (const th of thresholds) {
      let ok = true;
      if (th.lt !== undefined && !(val < Number(th.lt))) ok = false;
      if (th.lte !== undefined && !(val <= Number(th.lte))) ok = false;
      if (th.gt !== undefined && !(val > Number(th.gt))) ok = false;
      if (th.gte !== undefined && !(val >= Number(th.gte))) ok = false;
      if (ok) return { label: th.label || "", tone: th.tone || "neutral" };
    }
    return null;
  }

  function buildOutputGaugeHtml(val, outputDef) {
    if (!Number.isFinite(val)) return "";
    let g = outputDef.gauge && typeof outputDef.gauge === "object" ? outputDef.gauge : null;
    // Auto-derive a crisp threshold scale when 2+ threshold bounds exist (e.g. Fs < 1.05 / < 1.15 / >= 1.15)
    if (!g && Array.isArray(outputDef.thresholds) && outputDef.thresholds.length >= 2) {
      const cuts = [];
      for (const th of outputDef.thresholds) {
        const b = th.lt ?? th.lte ?? th.gt ?? th.gte;
        if (b !== undefined && Number.isFinite(Number(b))) cuts.push(Number(b));
      }
      const uniq = [...new Set(cuts)].sort((a, b) => a - b);
      if (uniq.length >= 1) {
        const loCut = uniq[0];
        const hiCut = uniq[uniq.length - 1];
        const span = Math.max(hiCut - loCut, Math.abs(loCut) * 0.35, 0.3);
        const min = Math.max(0, Number((loCut - span * 1.4).toFixed(2)));
        const max = Number((hiCut + span * 2.2).toFixed(2));
        const zones = [];
        for (const th of outputDef.thresholds) {
          const upper = th.lt ?? th.lte;
          if (upper !== undefined && Number.isFinite(Number(upper))) {
            zones.push({ to: Number(upper), tone: th.tone || "amber" });
          }
        }
        const lastTone = outputDef.thresholds[outputDef.thresholds.length - 1]?.tone || "teal";
        zones.sort((a, b) => a.to - b.to);
        zones.push({ to: max, tone: lastTone });
        g = { min, max, zones, markers: uniq.map((m) => ({ value: m, label: String(m) })) };
      }
    }
    if (!g || !Number.isFinite(Number(g.min)) || !Number.isFinite(Number(g.max)) || Number(g.max) <= Number(g.min)) return "";

    const min = Number(g.min);
    const max = Number(g.max);
    const range = max - min;
    const pctOf = (v) => Math.max(0, Math.min(100, ((Number(v) - min) / range) * 100));
    const curPct = pctOf(val);

    let prev = min;
    const zones = Array.isArray(g.zones) && g.zones.length
      ? g.zones
      : [{ to: max, tone: "teal" }];
    const segsHtml = zones.map((z) => {
      const end = Math.min(max, Math.max(prev, Number(z.to ?? max)));
      const w = ((end - prev) / range) * 100;
      prev = end;
      if (w <= 0) return "";
      const col = PALETTE[z.tone] || PALETTE.teal;
      return `<span class="iui-gauge-seg" style="width:${w.toFixed(2)}%;background:${col}"></span>`;
    }).join("");

    const markers = Array.isArray(g.markers) ? g.markers : [];
    const markersHtml = markers.map((mk) => {
      const p = pctOf(mk.value);
      return `<span class="iui-gauge-tick" style="left:${p.toFixed(2)}%"><i>${escHtml(mk.label ?? fmtNum(mk.value))}</i></span>`;
    }).join("");

    return `
      <div class="iui-gauge" aria-hidden="true">
        <div class="iui-gauge-bar">
          ${segsHtml}
          ${markersHtml}
          <span class="iui-gauge-pin" style="left:${curPct.toFixed(2)}%"></span>
        </div>
        <div class="iui-gauge-ends"><span>${escHtml(fmtNum(min))}</span><span>${escHtml(fmtNum(max))}</span></div>
      </div>`;
  }

  function renderCalculatorBlock(blk, host) {
    const inputs = Array.isArray(blk.inputs) ? blk.inputs : [];
    const outputs = Array.isArray(blk.outputs) ? blk.outputs : [];
    const presets = Array.isArray(blk.presets) ? blk.presets : [];
    const state = {};
    const defaults = {};
    for (const inp of inputs) {
      const def = inp.default !== undefined ? Number(inp.default) : Number(inp.min ?? 0);
      state[inp.id] = Number.isFinite(def) ? def : 0;
      defaults[inp.id] = state[inp.id];
    }

    const wrap = document.createElement("div");
    wrap.className = "iui-calc";

    const presetsHtml = presets.length ? `
      <div class="iui-presets">
        <span class="iui-presets-lbl">工况预设</span>
        <div class="iui-presets-row">
          ${presets.map((p, idx) => `<button type="button" class="iui-preset-btn" data-preset-idx="${idx}">${escHtml(p.label || `工况 ${idx + 1}`)}</button>`).join("")}
        </div>
      </div>` : "";

    const sliderPct = (val, min, max) => {
      const span = max - min;
      return span > 0 ? Math.max(0, Math.min(100, ((val - min) / span) * 100)) : 0;
    };

    const inputsHtml = inputs.map((inp) => {
      if (inp.kind === "choice" && Array.isArray(inp.options)) {
        return `
          <div class="iui-calc-fld">
            <div class="iui-calc-fhd"><span>${escHtml(inp.label || inp.id)}</span></div>
            <div class="iui-choice-row" data-choice-id="${escHtml(inp.id)}">
              ${inp.options.map((o) => {
                const v = Number(o.value);
                const act = Math.abs(v - state[inp.id]) < 1e-9;
                return `<button type="button" class="iui-choice-btn${act ? " active" : ""}" data-val="${escHtml(v)}">${escHtml(o.label)}</button>`;
              }).join("")}
            </div>
          </div>`;
      }
      const min = Number(inp.min ?? 0);
      const max = Number(inp.max ?? 100);
      const step = Number(inp.step ?? ((max - min) / 100 || 1));
      const pct = sliderPct(state[inp.id], min, max);
      return `
        <div class="iui-calc-fld">
          <div class="iui-calc-fhd">
            <span>${escHtml(inp.label || inp.id)}</span>
            <strong class="iui-calc-read" data-read-id="${escHtml(inp.id)}">${escHtml(fmtNum(state[inp.id]))}${escHtml(inp.unit || "")}</strong>
          </div>
          <input type="range" class="iui-slider" data-input-id="${escHtml(inp.id)}"
            style="--pct:${pct.toFixed(1)}%"
            min="${min}" max="${max}" step="${step}" value="${state[inp.id]}">
          <div class="iui-slider-ticks"><span>${escHtml(fmtNum(min))}${escHtml(inp.unit || "")}</span><span>${escHtml(fmtNum(max))}${escHtml(inp.unit || "")}</span></div>
        </div>`;
    }).join("");

    wrap.innerHTML = `
      ${presetsHtml}
      <div class="iui-calc-grid">
        <div class="iui-calc-inputs">${inputsHtml}</div>
        <div class="iui-calc-outputs"></div>
      </div>
      <div class="iui-calc-foot">
        <button type="button" class="iui-mini-toggle" data-calc-reset>恢复默认参数</button>
        ${blk.applyPrompt ? `<button type="button" class="ghost-btn primary" style="height:29px;font-size:11.8px" data-calc-apply>${escHtml(blk.applyLabel || "按当前参数向 GeoRisk 发起复算")}</button>` : ""}
      </div>`;

    const outBox = wrap.querySelector(".iui-calc-outputs");
    const syncPresetHighlight = () => {
      wrap.querySelectorAll("[data-preset-idx]").forEach((btn) => {
        const p = presets[Number(btn.dataset.presetIdx)];
        const vals = p && p.values && typeof p.values === "object" ? p.values : null;
        const match = Boolean(vals) && Object.entries(vals).every(([k, v]) => Math.abs((state[k] ?? NaN) - Number(v)) < 1e-6);
        btn.classList.toggle("active", match);
      });
    };
    const syncControlUi = (id) => {
      const inp = inputs.find((x) => x.id === id);
      if (!inp) return;
      const sl = wrap.querySelector(`[data-input-id="${CSS.escape(id)}"]`);
      if (sl) {
        const min = Number(inp.min ?? 0);
        const max = Number(inp.max ?? 100);
        sl.value = String(state[id]);
        sl.style.setProperty("--pct", `${sliderPct(state[id], min, max).toFixed(1)}%`);
      }
      const rd = wrap.querySelector(`[data-read-id="${CSS.escape(id)}"]`);
      if (rd) rd.textContent = `${fmtNum(state[id])}${inp.unit || ""}`;
      const row = wrap.querySelector(`[data-choice-id="${CSS.escape(id)}"]`);
      if (row) {
        row.querySelectorAll(".iui-choice-btn").forEach((b) =>
          b.classList.toggle("active", Math.abs(Number(b.dataset.val) - state[id]) < 1e-9)
        );
      }
    };
    const recompute = () => {
      outBox.innerHTML = outputs.map((o) => {
        const val = evalSafeExpr(o.expr, state);
        const th = evalThresholdBadge(val, o.thresholds);
        const tone = (th && th.tone) || o.tone || "teal";
        const colorVar = tone === "teal" ? "accent-ink" : (PALETTE[tone] ? tone : "ink");
        const gaugeHtml = buildOutputGaugeHtml(val, o);
        return `
          <div class="iui-calc-out">
            <div class="iui-calc-out-top">
              <span>${escHtml(o.label || "")}</span>
              ${th && th.label ? `<span class="iui-pill t-${escHtml(tone)}">${escHtml(th.label)}</span>` : ""}
            </div>
            <div class="iui-calc-out-val" style="color:var(--${escHtml(colorVar)})">${escHtml(fmtNum(val, o.digits))}${o.unit ? `<small>${escHtml(o.unit)}</small>` : ""}</div>
            ${gaugeHtml}
            ${o.formula ? `<div class="iui-calc-formula">${escHtml(o.formula)}</div>` : ""}
          </div>`;
      }).join("");
      syncPresetHighlight();
    };

    wrap.querySelectorAll("[data-preset-idx]").forEach((btn) => {
      btn.addEventListener("click", () => {
        const p = presets[Number(btn.dataset.presetIdx)];
        if (!p || !p.values) return;
        for (const [k, v] of Object.entries(p.values)) {
          if (Object.prototype.hasOwnProperty.call(state, k) && Number.isFinite(Number(v))) {
            state[k] = Number(v);
            syncControlUi(k);
          }
        }
        recompute();
      });
    });

    wrap.querySelectorAll("[data-input-id]").forEach((sl) => {
      const id = sl.dataset.inputId;
      sl.addEventListener("input", () => {
        state[id] = Number(sl.value);
        syncControlUi(id);
        recompute();
      });
    });

    wrap.querySelectorAll("[data-choice-id]").forEach((row) => {
      const id = row.dataset.choiceId;
      row.querySelectorAll(".iui-choice-btn").forEach((btn) => {
        btn.addEventListener("click", () => {
          state[id] = Number(btn.dataset.val);
          syncControlUi(id);
          recompute();
        });
      });
    });

    wrap.querySelector("[data-calc-reset]")?.addEventListener("click", () => {
      for (const inp of inputs) {
        state[inp.id] = defaults[inp.id];
        syncControlUi(inp.id);
      }
      recompute();
    });

    wrap.querySelector("[data-calc-apply]")?.addEventListener("click", () => {
      if (!host || typeof host.sendPrompt !== "function") return;
      const prompt = String(blk.applyPrompt || "").replace(/\{\{\s*([A-Za-z0-9_]+)\s*\}\}/g, (_, k) =>
        Object.prototype.hasOwnProperty.call(state, k) ? fmtNum(state[k]) : ""
      );
      if (prompt.trim()) host.sendPrompt(prompt.trim());
    });

    recompute();
    return wrap;
  }

  function renderCandidatesBlock(blk, host) {
    const rawItems = Array.isArray(blk.items) ? blk.items : [];
    const wrap = document.createElement("div");
    wrap.className = "iui-cands";

    const statusMeta = (st) => {
      if (st === "confirmed") return { text: "已确认隐患", cls: "t-rose" };
      if (st === "rejected") return { text: "已标误报", cls: "t-amber" };
      return { text: "待复核", cls: "t-sky" };
    };

    const items = rawItems.map((it) => {
      const id = String(it.candidate_id || it.id || "");
      const live = host && typeof host.getLiveCandidate === "function" ? host.getLiveCandidate(id) : null;
      return { ...(live || {}), ...it, candidate_id: id, review_status: (live && live.review_status) || it.review_status || "pending" };
    });

    const projectId = (host && typeof host.getProjectId === "function" && host.getProjectId()) || "demo_zigui";

    wrap.innerHTML = items.map((c, idx) => {
      const st = statusMeta(c.review_status);
      const chipUrl = c.chip_filename ? `/georisk/api/projects/${encodeURIComponent(projectId)}/chips/${encodeURIComponent(c.chip_filename)}?v=2` : "";
      return `
        <div class="iui-cand-card" data-cand-idx="${idx}" data-cand-id="${escHtml(c.candidate_id)}">
          <div class="iui-cand-hd">
            <div class="iui-cand-id">
              <strong>${escHtml(c.candidate_id)}</strong>
              ${c.peak_vel_mm_yr != null ? `<span class="iui-cand-vel">${escHtml(c.peak_vel_mm_yr)} mm/yr</span>` : ""}
            </div>
            <span class="iui-pill ${st.cls}" data-cand-status>${st.text}</span>
          </div>
          ${chipUrl ? `<img class="iui-cand-chip" src="${escHtml(chipUrl)}" alt="${escHtml(c.candidate_id)} 对比切片" loading="lazy" data-chip-zoom="${escHtml(chipUrl)}">` : ""}
          <div class="iui-cand-meta">
            ${c.area_km2 != null ? `<span>面积 <b>${escHtml(c.area_km2)}</b> km²</span>` : ""}
            ${c.mean_slope_deg != null ? `<span>坡度 <b>${escHtml(c.mean_slope_deg)}°</b></span>` : ""}
            ${c.vlm_confidence != null ? `<span>置信度 <b>${Math.round(Number(c.vlm_confidence) * 100)}%</b></span>` : ""}
          </div>
          ${c.vlm_summary || c.summary ? `<div class="iui-cand-sum">${escHtml(c.vlm_summary || c.summary)}</div>` : ""}
          <div class="iui-cand-acts">
            <button type="button" class="iui-act-btn" data-cand-act="locate">地图定位</button>
            <button type="button" class="iui-act-btn is-confirm" data-cand-act="confirmed">确认隐患</button>
            <button type="button" class="iui-act-btn is-reject" data-cand-act="rejected">标为误报</button>
          </div>
        </div>`;
    }).join("");

    wrap.querySelectorAll("[data-chip-zoom]").forEach((img) => {
      img.addEventListener("click", () => {
        if (host && typeof host.openLightbox === "function") host.openLightbox(img.dataset.chipZoom);
      });
    });

    wrap.querySelectorAll(".iui-cand-card").forEach((card) => {
      const cid = card.dataset.candId;
      const badgeEl = card.querySelector("[data-cand-status]");
      card.querySelectorAll("[data-cand-act]").forEach((btn) => {
        btn.addEventListener("click", async () => {
          const act = btn.dataset.candAct;
          if (act === "locate") {
            if (host && typeof host.locateCandidate === "function") host.locateCandidate(cid);
            return;
          }
          if (host && typeof host.reviewCandidate === "function") {
            btn.disabled = true;
            const ok = await host.reviewCandidate(cid, act);
            btn.disabled = false;
            if (ok && badgeEl) {
              const st = statusMeta(act);
              badgeEl.className = `iui-pill ${st.cls}`;
              badgeEl.textContent = st.text;
            }
          }
        });
      });
    });

    return wrap;
  }

  function renderTableBlock(blk, host) {
    const rawCols = Array.isArray(blk.columns) ? blk.columns : [];
    const rows = Array.isArray(blk.rows) ? blk.rows : [];
    const cols = rawCols.length
      ? rawCols.map((c) => (typeof c === "string" ? { key: c, label: c } : { key: c.key || c.label || "", label: c.label || c.key || "" }))
      : (rows[0] && !Array.isArray(rows[0]) ? Object.keys(rows[0]).map((k) => ({ key: k, label: k })) : []);

    const getCell = (row, ci) => (Array.isArray(row) ? row[ci] : row[cols[ci]?.key]);

    // Classify columns for numeric summary / bars & categorical quick-filter chips
    const colMeta = cols.map((c, ci) => {
      const vals = rows.map((r) => getCell(r, ci));
      const nums = vals.map(parseNumericLoose);
      const validNums = nums.filter(Number.isFinite);
      const isNum = rows.length >= 2 && validNums.length >= Math.ceil(rows.length * 0.75);
      const strVals = vals.map((v) => String(v ?? "").trim()).filter(Boolean);
      const uniq = [...new Set(strVals)];
      const isCat = !isNum && rows.length >= 4 && uniq.length >= 2 && uniq.length <= 8 && uniq.length <= Math.ceil(rows.length * 0.65);
      return {
        ...c,
        ci,
        isNum,
        maxAbs: validNums.length ? Math.max(...validNums.map(Math.abs), 1e-9) : 1,
        isCat,
        uniq,
      };
    });

    const explicitFilterCols = Array.isArray(blk.filterColumns) ? blk.filterColumns : null;
    const catFilters = (explicitFilterCols
      ? colMeta.filter((m) => explicitFilterCols.includes(m.key) || explicitFilterCols.includes(m.label))
      : colMeta.filter((m) => m.isCat)
    ).slice(0, 2);
    const numCols = colMeta.filter((m) => m.isNum);

    const wrap = document.createElement("div");
    wrap.className = "iui-tbl-wrap";
    let query = "";
    let sortCol = -1;
    let sortDir = 1;
    const activeCats = {}; // ci -> value or ""
    let showNumFilter = false;
    let numFilterCol = numCols[0]?.ci ?? -1;
    let numFilterOp = ">=";
    let numFilterVal = "";

    const render = () => {
      const nfNum = parseNumericLoose(numFilterVal);
      const hasNumCond = numFilterCol >= 0 && numFilterVal !== "" && Number.isFinite(nfNum);

      let view = rows.filter((r) => {
        for (const [ciStr, expected] of Object.entries(activeCats)) {
          if (!expected) continue;
          if (String(getCell(r, Number(ciStr)) ?? "").trim() !== expected) return false;
        }
        if (hasNumCond) {
          const v = parseNumericLoose(getCell(r, numFilterCol));
          if (!Number.isFinite(v)) return false;
          if (numFilterOp === ">=" && !(v >= nfNum)) return false;
          if (numFilterOp === ">" && !(v > nfNum)) return false;
          if (numFilterOp === "<=" && !(v <= nfNum)) return false;
          if (numFilterOp === "<" && !(v < nfNum)) return false;
        }
        if (query) {
          const cells = cols.map((_, ci) => getCell(r, ci));
          if (!cells.some((v) => String(v ?? "").toLowerCase().includes(query))) return false;
        }
        return true;
      });

      if (sortCol >= 0) {
        view = [...view].sort((a, b) => {
          const va = getCell(a, sortCol);
          const vb = getCell(b, sortCol);
          const na = parseNumericLoose(va);
          const nb = parseNumericLoose(vb);
          if (Number.isFinite(na) && Number.isFinite(nb)) return (na - nb) * sortDir;
          return String(va ?? "").localeCompare(String(vb ?? ""), "zh-CN") * sortDir;
        });
      }

      const isFiltered = Boolean(query || hasNumCond || Object.values(activeCats).some(Boolean));
      const headCells = colMeta.map((m) => {
        const mark = sortCol === m.ci ? (sortDir > 0 ? " ↑" : " ↓") : "";
        return `<th class="${m.isNum ? "is-num" : ""}" data-sort-col="${m.ci}">${escHtml(m.label)}${mark}</th>`;
      }).join("");

      const showBars = blk.bars !== false && rows.length >= 4;
      const bodyRows = view.map((r) => `
        <tr>${colMeta.map((m) => {
          const raw = getCell(r, m.ci);
          if (m.isNum && showBars) {
            const nv = parseNumericLoose(raw);
            if (Number.isFinite(nv)) {
              const pct = Math.min(100, Math.max(4, (Math.abs(nv) / m.maxAbs) * 100));
              const toneCls = nv < 0 ? "is-neg" : "is-pos";
              return `<td class="is-num"><div class="iui-cell-bar"><i class="${toneCls}" style="width:${pct.toFixed(1)}%"></i><span>${escHtml(raw)}</span></div></td>`;
            }
          }
          return `<td class="${m.isNum ? "is-num" : ""}">${escHtml(raw ?? "—")}</td>`;
        }).join("")}</tr>`).join("");

      // Live summary footer on filtered view
      const showFooter = blk.summary !== false && view.length >= 2 && numCols.length > 0;
      const footRow = showFooter ? `
        <tfoot><tr>${colMeta.map((m, idx) => {
          if (idx === 0) return `<td><b>汇总 (${view.length})</b></td>`;
          if (!m.isNum) return `<td></td>`;
          const nums = view.map((r) => parseNumericLoose(getCell(r, m.ci))).filter(Number.isFinite);
          if (!nums.length) return `<td>—</td>`;
          const mu = aggNumbers(nums, "mean");
          const sum = aggNumbers(nums, "sum");
          const med = aggNumbers(nums, "median");
          const lo = aggNumbers(nums, "min");
          const hi = aggNumbers(nums, "max");
          const tip = `均值 ${fmtNum(mu)} | 中位数 ${fmtNum(med)} | 合计 ${fmtNum(sum)} | 范围 ${fmtNum(lo)}~${fmtNum(hi)}`;
          return `<td class="is-num" title="${escHtml(tip)}"><small>均</small> ${escHtml(fmtNum(mu))}</td>`;
        }).join("")}</tr></tfoot>` : "";

      const searchEl = wrap.querySelector(".iui-tbl-search");
      const numValEl = wrap.querySelector(".iui-num-val");
      const activeEl = document.activeElement;
      const focusTarget = activeEl === searchEl ? "search" : (activeEl === numValEl ? "numVal" : null);
      const caret = focusTarget && activeEl ? activeEl.selectionStart : null;

      wrap.innerHTML = `
        <div class="iui-tbl-bar">
          <div class="iui-tbl-bar-l">
            ${rows.length >= 3 ? `<input type="search" class="iui-tbl-search" placeholder="搜索表格…" value="${escHtml(query)}">` : ""}
            <span>${view.length} / ${rows.length} 条</span>
          </div>
          <div class="iui-chart-tools">
            ${numCols.length && rows.length >= 3 ? `<button type="button" class="iui-tool-btn${showNumFilter || hasNumCond ? " is-on" : ""}" data-toggle-nf>数值筛选</button>` : ""}
            ${isFiltered ? `<button type="button" class="iui-tool-btn" data-reset-tbl>重置</button>` : ""}
            <button type="button" class="iui-tool-btn" data-exp-csv>CSV</button>
            ${isFiltered && host && typeof host.askFollowUp === "function" ? `<button type="button" class="iui-tool-btn is-accent" data-ask-sub>追问筛选结果</button>` : ""}
          </div>
        </div>
        ${catFilters.length ? `
          <div class="iui-tbl-chips">
            ${catFilters.map((cf) => `
              <div class="iui-chip-grp">
                <span class="iui-chip-lbl">${escHtml(cf.label)}</span>
                <button type="button" class="iui-chip${!activeCats[cf.ci] ? " active" : ""}" data-cf-ci="${cf.ci}" data-cf-val="">全部</button>
                ${cf.uniq.map((u) => `<button type="button" class="iui-chip${activeCats[cf.ci] === u ? " active" : ""}" data-cf-ci="${cf.ci}" data-cf-val="${escHtml(u)}">${escHtml(u)}</button>`).join("")}
              </div>`).join("")}
          </div>` : ""}
        ${showNumFilter && numCols.length ? `
          <div class="iui-num-bar">
            <select class="iui-num-sel" data-nf-col>
              ${numCols.map((m) => `<option value="${m.ci}"${m.ci === numFilterCol ? " selected" : ""}>${escHtml(m.label)}</option>`).join("")}
            </select>
            <select class="iui-num-sel is-op" data-nf-op>
              ${[">=", ">", "<=", "<"].map((op) => `<option value="${op}"${op === numFilterOp ? " selected" : ""}>${op}</option>`).join("")}
            </select>
            <input type="number" step="any" class="iui-num-val" placeholder="输入阈值…" value="${escHtml(numFilterVal)}">
          </div>` : ""}
        <div class="iui-tbl-scroll">
          <table class="iui-tbl">
            <thead><tr>${headCells}</tr></thead>
            <tbody>${bodyRows || `<tr><td colspan="${Math.max(1, cols.length)}" style="text-align:center;color:var(--ink-4)">无匹配条目</td></tr>`}</tbody>
            ${footRow}
          </table>
        </div>`;

      const newSearch = wrap.querySelector(".iui-tbl-search");
      const newNumVal = wrap.querySelector(".iui-num-val");
      if (focusTarget === "search" && newSearch) {
        newSearch.focus();
        try { if (caret !== null) newSearch.setSelectionRange(caret, caret); } catch {}
      } else if (focusTarget === "numVal" && newNumVal) {
        newNumVal.focus();
      }

      newSearch?.addEventListener("input", () => { query = newSearch.value.trim().toLowerCase(); render(); });
      wrap.querySelector("[data-toggle-nf]")?.addEventListener("click", () => { showNumFilter = !showNumFilter; render(); });
      wrap.querySelector("[data-nf-col]")?.addEventListener("change", (e) => { numFilterCol = Number(e.target.value); render(); });
      wrap.querySelector("[data-nf-op]")?.addEventListener("change", (e) => { numFilterOp = e.target.value; render(); });
      newNumVal?.addEventListener("input", () => { numFilterVal = newNumVal.value.trim(); render(); });
      wrap.querySelector("[data-reset-tbl]")?.addEventListener("click", () => {
        query = ""; numFilterVal = "";
        Object.keys(activeCats).forEach((k) => delete activeCats[k]);
        render();
      });
      wrap.querySelector("[data-exp-csv]")?.addEventListener("click", () => {
        downloadCsv(blk.title || "table_export", cols.map((c) => c.label), view.map((r) => cols.map((_, ci) => getCell(r, ci))));
      });
      wrap.querySelector("[data-ask-sub]")?.addEventListener("click", () => {
        const conds = [];
        for (const [ciStr, val] of Object.entries(activeCats)) {
          if (val) conds.push(`${cols[Number(ciStr)]?.label}=${val}`);
        }
        if (hasNumCond) conds.push(`${cols[numFilterCol]?.label} ${numFilterOp} ${numFilterVal}`);
        if (query) conds.push(`关键词“${query}”`);
        host.askFollowUp(`请针对当前筛选出的 ${view.length} 条记录（条件：${conds.join("，")}）做进一步特征归纳与风险研判。`);
      });
      wrap.querySelectorAll("[data-cf-ci]").forEach((btn) => {
        btn.addEventListener("click", () => {
          const ci = btn.dataset.cfCi;
          activeCats[ci] = btn.dataset.cfVal || "";
          render();
        });
      });
      wrap.querySelectorAll("[data-sort-col]").forEach((th) => {
        th.addEventListener("click", () => {
          const ci = Number(th.dataset.sortCol);
          if (sortCol === ci) sortDir *= -1;
          else { sortCol = ci; sortDir = -1; }
          render();
        });
      });
    };
    render();
    return wrap;
  }

  /* =========================================================================
   * 4. CROSS-FILTERING INTERACTIVE DASHBOARD BLOCK
   * ========================================================================= */
  function renderDashboardBlock(blk, host) {
    const rows = Array.isArray(blk.rows) ? blk.rows : [];
    const wrap = document.createElement("div");
    wrap.className = "iui-dash";
    if (!rows.length) {
      wrap.innerHTML = `<div class="iui-empty">暂无看板数据</div>`;
      return wrap;
    }

    const filters = Array.isArray(blk.filters) ? blk.filters : [];
    const kpis = Array.isArray(blk.kpis) ? blk.kpis : [];
    const charts = Array.isArray(blk.charts) ? blk.charts : [];
    const tableCfg = blk.table || null;

    // Initialize filter states
    const state = {};
    filters.forEach((f, idx) => {
      const key = f.col || f.column;
      if (!key) return;
      const kind = String(f.kind || f.type || "chips").toLowerCase();
      if (kind === "min" || kind === "max") {
        const nums = rows.map((r) => parseNumericLoose(r[key])).filter(Number.isFinite);
        const lo = nums.length ? Math.floor(Math.min(...nums)) : 0;
        const hi = nums.length ? Math.ceil(Math.max(...nums)) : 100;
        state[idx] = { kind, col: key, min: f.min ?? lo, max: f.max ?? hi, step: f.step ?? (hi - lo > 20 ? 1 : 0.5), value: f.default ?? (kind === "min" ? lo : hi) };
      } else {
        const uniq = [...new Set(rows.map((r) => String(r[key] ?? "").trim()).filter(Boolean))];
        state[idx] = { kind, col: key, options: uniq, value: f.default || "" };
      }
    });

    const getFiltered = () => rows.filter((r) => {
      for (const st of Object.values(state)) {
        if (st.kind === "min") {
          const v = parseNumericLoose(r[st.col]);
          if (Number.isFinite(v) && v < Number(st.value)) return false;
        } else if (st.kind === "max") {
          const v = parseNumericLoose(r[st.col]);
          if (Number.isFinite(v) && v > Number(st.value)) return false;
        } else if (st.value) {
          if (String(r[st.col] ?? "").trim() !== st.value) return false;
        }
      }
      return true;
    });

    const isAnyFilterActive = () => Object.values(state).some((st) => {
      if (st.kind === "min") return Number(st.value) > Number(st.min);
      if (st.kind === "max") return Number(st.value) < Number(st.max);
      return Boolean(st.value);
    });

    const buildDerivedChartSpec = (ch, filtered) => {
      const ct = String(ch.chartType || "bar").toLowerCase();
      if (ct === "scatter" && ch.x && ch.y) {
        return {
          type: "chart",
          chartType: "scatter",
          title: ch.title || "",
          xLabel: ch.xLabel || ch.x,
          yLabel: ch.yLabel || ch.y,
          xUnit: ch.xUnit || "",
          yUnit: ch.yUnit || ch.unit || "",
          fit: ch.fit !== false,
          points: filtered.map((r, i) => ({
            x: parseNumericLoose(r[ch.x]),
            y: parseNumericLoose(r[ch.y]),
            group: ch.groupBy ? String(r[ch.groupBy] ?? "其他") : "全部",
            label: ch.labelCol ? String(r[ch.labelCol] ?? `#${i + 1}`) : `#${i + 1}`,
          })).filter((p) => Number.isFinite(p.x) && Number.isFinite(p.y)),
        };
      }
      // Group-based aggregation for donut / bar / line
      const gCol = ch.groupBy || ch.x;
      const agg = String(ch.agg || (ch.col ? "mean" : "count")).toLowerCase();
      const map = new Map();
      filtered.forEach((r) => {
        const k = String(r[gCol] ?? "(空)");
        if (!map.has(k)) map.set(k, []);
        map.get(k).push(ch.col ? parseNumericLoose(r[ch.col]) : 1);
      });
      const data = [...map.entries()].map(([label, vals]) => ({
        label,
        value: agg === "count" ? vals.length : Number((aggNumbers(vals, agg) || 0).toFixed(2)),
        unit: ch.unit || "",
      }));
      if (ct === "bar") data.sort((a, b) => Math.abs(b.value) - Math.abs(a.value));
      return {
        type: "chart",
        chartType: ct,
        title: ch.title || "",
        unit: ch.unit || "",
        centerLabel: ch.centerLabel || "筛选命中",
        centerValue: ch.centerValue,
        data,
      };
    };

    const renderDash = () => {
      const filtered = getFiltered();
      wrap.innerHTML = "";

      // Filter control strip
      const bar = document.createElement("div");
      bar.className = "iui-dash-bar";
      const barTop = document.createElement("div");
      barTop.className = "iui-dash-top";
      barTop.innerHTML = `<span class="iui-dash-cnt">已联动筛选：<b>${filtered.length}</b> / ${rows.length} 条记录</span>`;
      const topTools = document.createElement("div");
      topTools.className = "iui-chart-tools";
      if (isAnyFilterActive()) {
        topTools.appendChild(makeToolBtn("重置筛选", () => {
          Object.values(state).forEach((st) => {
            if (st.kind === "min") st.value = st.min;
            else if (st.kind === "max") st.value = st.max;
            else st.value = "";
          });
          renderDash();
        }));
      }
      topTools.appendChild(makeToolBtn("导出筛选 CSV", () => {
        const keys = Object.keys(rows[0] || {});
        downloadCsv(blk.title || "dashboard_filtered", keys, filtered.map((r) => keys.map((k) => r[k] ?? "")));
      }));
      barTop.appendChild(topTools);
      bar.appendChild(barTop);

      if (filters.length) {
        const fWrap = document.createElement("div");
        fWrap.className = "iui-dash-filters";
        filters.forEach((f, idx) => {
          const st = state[idx];
          if (!st) return;
          const item = document.createElement("div");
          item.className = "iui-dash-flt";
          if (st.kind === "min" || st.kind === "max") {
            const pct = ((Number(st.value) - st.min) / Math.max(st.max - st.min, 1e-9)) * 100;
            item.innerHTML = `
              <div class="iui-dash-flt-hd">
                <span>${escHtml(f.label || st.col)}</span>
                <strong>${escHtml(fmtNum(st.value))}${escHtml(f.unit || "")}</strong>
              </div>
              <input type="range" class="iui-slider" min="${st.min}" max="${st.max}" step="${st.step}" value="${st.value}" style="--pct:${pct.toFixed(1)}%">`;
            const inp = item.querySelector("input");
            inp.addEventListener("input", () => {
              st.value = Number(inp.value);
              renderDash();
            });
          } else {
            item.innerHTML = `
              <span class="iui-chip-lbl">${escHtml(f.label || st.col)}</span>
              <div class="iui-dash-chips">
                <button type="button" class="iui-chip${!st.value ? " active" : ""}" data-dv="">全部</button>
                ${st.options.map((opt) => `<button type="button" class="iui-chip${st.value === opt ? " active" : ""}" data-dv="${escHtml(opt)}">${escHtml(opt)}</button>`).join("")}
              </div>`;
            item.querySelectorAll("[data-dv]").forEach((btn) => {
              btn.addEventListener("click", () => {
                st.value = btn.dataset.dv || "";
                renderDash();
              });
            });
          }
          fWrap.appendChild(item);
        });
        bar.appendChild(fWrap);
      }
      wrap.appendChild(bar);

      // Linked KPI strip
      if (kpis.length) {
        const kpiItems = kpis.map((k) => {
          const agg = String(k.agg || (k.col ? "mean" : "count")).toLowerCase();
          let val;
          if (agg === "count") {
            val = filtered.length;
          } else {
            const nums = filtered.map((r) => parseNumericLoose(r[k.col])).filter(Number.isFinite);
            val = aggNumbers(nums, agg);
          }
          return {
            label: k.label || k.col || "指标",
            value: Number.isFinite(val) ? fmtNum(val, k.digits) : "—",
            unit: k.unit || "",
            tone: k.tone || "teal",
            sub: k.sub || "",
          };
        });
        wrap.appendChild(renderMetricsBlock({ items: kpiItems }));
      }

      // Linked Charts Grid
      if (charts.length) {
        const grid = document.createElement("div");
        grid.className = `iui-dash-grid${charts.length === 1 ? " is-single" : ""}`;
        charts.forEach((ch) => {
          const panel = document.createElement("div");
          panel.className = "iui-dash-panel";
          if (ch.title) {
            const h = document.createElement("div");
            h.className = "iui-dash-panel-hd";
            h.textContent = ch.title;
            panel.appendChild(h);
          }
          panel.appendChild(renderChartBlock(buildDerivedChartSpec(ch, filtered)));
          grid.appendChild(panel);
        });
        wrap.appendChild(grid);
      }

      // Optional linked exploration table
      if (tableCfg) {
        const cols = Array.isArray(tableCfg.columns) ? tableCfg.columns : Object.keys(rows[0] || {});
        const cap = Number(tableCfg.limit) || 20;
        wrap.appendChild(renderTableBlock({
          title: blk.title || "看板明细",
          columns: cols,
          rows: filtered.slice(0, cap),
          filterColumns: [],
          bars: tableCfg.bars !== false,
          summary: tableCfg.summary !== false,
        }, host));
      }
    };
    renderDash();
    return wrap;
  }

  function renderActionsBlock(blk, host) {
    const items = Array.isArray(blk.items) ? blk.items : [];
    const wrap = document.createElement("div");
    wrap.className = "iui-actions";
    wrap.innerHTML = items.map((a, idx) =>
      `<button type="button" class="ghost-btn${a.primary ? " primary" : ""}" style="height:30px;font-size:12px" data-act-idx="${idx}">${escHtml(a.label || "执行")}</button>`
    ).join("");
    wrap.querySelectorAll("[data-act-idx]").forEach((btn) => {
      btn.addEventListener("click", () => {
        const a = items[Number(btn.dataset.actIdx)];
        if (a && host && typeof host.runAction === "function") host.runAction(a);
      });
    });
    return wrap;
  }

  function renderSingleBlock(blk, host) {
    if (!blk || typeof blk !== "object") return null;
    const t = String(blk.type || "").toLowerCase();
    if (t === "metrics" || t === "kpi") return renderMetricsBlock(blk);
    if (t === "chart") return renderChartBlock(blk);
    if (t === "compare" || t === "comparison") return renderCompareBlock(blk, host);
    if (t === "calculator" || t === "simulator") return renderCalculatorBlock(blk, host);
    if (t === "candidates" || t === "review") return renderCandidatesBlock(blk, host);
    if (t === "table") return renderTableBlock(blk, host);
    if (t === "dashboard" || t === "board") return renderDashboardBlock(blk, host);
    if (t === "actions") return renderActionsBlock(blk, host);
    return null;
  }

  function buildWidgetElement(slot, host) {
    if (slot.streaming) {
      const sk = document.createElement("div");
      sk.className = "iui-card iui-skeleton";
      sk.dataset.iuiHash = slot.hash;
      const items = Array.isArray(slot.partialItems) ? slot.partialItems : [];
      const previewChips = items.length
        ? `<div class="iui-skel-chips">${items.map((x) => `<span class="iui-skel-chip"><b>${escHtml(x.label)}</b>${x.value ? `<i>${escHtml(x.value)}</i>` : ""}</span>`).join("")}</div>`
        : `<div class="iui-skel-bars"><span></span><span></span><span></span></div>`;
      sk.innerHTML = `
        <div class="iui-skel-hd">
          <span class="iui-skel-dot"></span>
          <div style="min-width:0">
            <div>正在构建 · ${escHtml(slot.hint || "交互视图")}…</div>
            ${slot.subtitle ? `<div style="font-size:11px;color:var(--ink-4);font-weight:450;margin-top:1px">${escHtml(slot.subtitle)}</div>` : ""}
          </div>
        </div>
        ${previewChips}`;
      return sk;
    }

    const spec = slot.spec || {};
    const card = document.createElement("div");
    card.className = "iui-card";
    card.dataset.iuiHash = slot.hash;

    const expandSvg = `<svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round"><polyline points="15 3 21 3 21 9"/><polyline points="9 21 3 21 3 15"/><line x1="21" y1="3" x2="14" y2="10"/><line x1="3" y1="21" x2="10" y2="14"/></svg>`;
    const canExpand = Boolean(host && typeof host.expandCard === "function");

    if (spec.title || spec.badge || spec.subtitle || canExpand) {
      const hd = document.createElement("div");
      hd.className = `iui-card-hd${(!spec.title && !spec.badge && !spec.subtitle) ? " is-minimal" : ""}`;
      hd.innerHTML = `
        <div class="iui-card-hd-l">
          ${spec.title ? `<b>${escHtml(spec.title)}</b>` : ""}
          ${spec.subtitle ? `<span>${escHtml(spec.subtitle)}</span>` : ""}
        </div>
        <div class="iui-card-hd-r">
          ${spec.badge ? `<span class="iui-pill t-${escHtml(spec.badgeTone || "teal")}">${escHtml(spec.badge)}</span>` : ""}
          ${canExpand ? `<button type="button" class="iui-expand-btn" title="展开大屏查看" aria-label="展开大屏查看">${expandSvg}</button>` : ""}
        </div>`;
      if (canExpand) {
        hd.querySelector(".iui-expand-btn")?.addEventListener("click", () => host.expandCard(card));
      }
      card.appendChild(hd);
    }

    const body = document.createElement("div");
    body.className = "iui-card-bd";
    const blocks = Array.isArray(spec.blocks) ? spec.blocks : [spec];
    let renderedCount = 0;
    for (const blk of blocks) {
      const node = renderSingleBlock(blk, host);
      if (node) {
        if (blocks.length > 1 && blk && blk.title) {
          const sh = document.createElement("div");
          sh.className = `iui-sub-hd${renderedCount > 0 ? " has-div" : ""}`;
          sh.textContent = blk.title;
          body.appendChild(sh);
        }
        body.appendChild(node);
        renderedCount++;
      }
    }
    if (!renderedCount) return null;
    card.appendChild(body);
    return card;
  }

  /* Mount into container while preserving already-mounted interactive widgets across streaming updates */
  function mountInto(container, slots, host, existingWidgetsByHash) {
    if (!container || !Array.isArray(slots) || !slots.length) return;
    const prev = existingWidgetsByHash instanceof Map ? existingWidgetsByHash : new Map();
    container.querySelectorAll(".iui-slot").forEach((slotEl) => {
      const idx = Number(slotEl.dataset.iuiIdx);
      const slot = slots[idx];
      if (!slot) return;
      if (!slot.streaming && prev.has(slot.hash)) {
        slotEl.replaceWith(prev.get(slot.hash));
        prev.delete(slot.hash);
        return;
      }
      const el = buildWidgetElement(slot, host);
      if (el) slotEl.replaceWith(el);
      else slotEl.remove();
    });
  }

  function snapshotMountedWidgets(container) {
    const map = new Map();
    if (!container) return map;
    container.querySelectorAll(".iui-card[data-iui-hash]:not(.iui-skeleton)").forEach((el) => {
      map.set(el.dataset.iuiHash, el);
    });
    return map;
  }

  return {
    evalSafeExpr,
    computeOls,
    aggNumbers,
    preprocessMarkdown,
    mountInto,
    snapshotMountedWidgets,
    buildWidgetElement,
  };
});
