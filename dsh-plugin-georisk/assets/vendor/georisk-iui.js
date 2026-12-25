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
          chart: "交互式图表",
          compare: "对照分析卡",
          calculator: "参数试算器",
          candidates: "滑坡靶区复核卡",
          table: "交互数据表",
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
    const kind = String(blk.chartType || blk.variant || "bar").toLowerCase();
    const data = Array.isArray(blk.data) ? blk.data.map((d, idx) => ({
      label: String(d.label ?? d.name ?? `#${idx + 1}`),
      value: Number(d.value ?? d.y ?? 0),
      unit: d.unit != null ? String(d.unit) : (blk.unit || ""),
      sub: d.sub ? String(d.sub) : "",
      color: d.color || toneColor(d.tone, String(d.label ?? d.name ?? ""), idx),
      idx,
    })) : [];
    const wrap = document.createElement("div");
    wrap.className = "iui-chart";
    if (!data.length) {
      wrap.innerHTML = `<div class="iui-empty">暂无图表数据</div>`;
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
        <div class="iui-donut-wrap">
          <div class="iui-donut-svg-box">
            <svg viewBox="0 0 140 140" class="iui-donut-svg" aria-label="${escHtml(blk.title || "分布图")}">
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

    if (kind === "line") {
      const W = 460, H = 180, padL = 42, padR = 16, padT = 16, padB = 30;
      const vals = data.map((d) => d.value);
      const thrVal = blk.threshold && Number.isFinite(Number(blk.threshold.value)) ? Number(blk.threshold.value) : null;
      const allVals = thrVal !== null ? [...vals, thrVal] : vals;
      let minV = Math.min(...allVals);
      let maxV = Math.max(...allVals);
      if (minV === maxV) { minV -= 1; maxV += 1; }
      const span = maxV - minV;
      const plotW = W - padL - padR;
      const plotH = H - padT - padB;
      const xOf = (idx) => padL + (data.length === 1 ? plotW / 2 : (idx / (data.length - 1)) * plotW);
      const yOf = (v) => padT + (1 - (v - minV) / span) * plotH;
      const pts = data.map((d, idx) => ({ ...d, x: xOf(idx), y: yOf(d.value) }));
      const linePath = pts.map((p, idx) => `${idx === 0 ? "M" : "L"}${p.x.toFixed(1)},${p.y.toFixed(1)}`).join(" ");
      const areaPath = `${linePath} L${pts[pts.length - 1].x.toFixed(1)},${(padT + plotH).toFixed(1)} L${pts[0].x.toFixed(1)},${(padT + plotH).toFixed(1)} Z`;
      const strokeCol = toneColor(blk.tone, "", 0);
      const gradId = "ig_" + hashStr(JSON.stringify(vals) + (blk.title || ""));
      const ticks = [maxV, minV + span / 2, minV];
      const thrY = thrVal !== null ? yOf(thrVal) : null;

      wrap.innerHTML = `
        <div class="iui-line-head">
          <span class="iui-line-readout">悬停数据点查看精确数值</span>
          ${blk.unit ? `<span class="iui-line-unit">单位：${escHtml(blk.unit)}</span>` : ""}
        </div>
        <svg viewBox="0 0 ${W} ${H}" class="iui-line-svg">
          <defs>
            <linearGradient id="${gradId}" x1="0" y1="0" x2="0" y2="1">
              <stop offset="0%" stop-color="${escHtml(strokeCol)}" stop-opacity="0.24"/>
              <stop offset="100%" stop-color="${escHtml(strokeCol)}" stop-opacity="0.01"/>
            </linearGradient>
          </defs>
          ${ticks.map((tv) => {
            const ty = yOf(tv).toFixed(1);
            return `<line x1="${padL}" y1="${ty}" x2="${W - padR}" y2="${ty}" stroke="var(--border-soft)" stroke-dasharray="3 3"/>
              <text x="${padL - 6}" y="${Number(ty) + 3.5}" text-anchor="end" class="iui-ax-txt">${escHtml(fmtNum(tv))}</text>`;
          }).join("")}
          ${thrY !== null ? `
            <line x1="${padL}" y1="${thrY.toFixed(1)}" x2="${W - padR}" y2="${thrY.toFixed(1)}" stroke="${PALETTE.rose}" stroke-width="1.3" stroke-dasharray="5 4"/>
            <text x="${W - padR - 2}" y="${Math.max(12, thrY - 5).toFixed(1)}" text-anchor="end" class="iui-thr-txt">${escHtml(blk.threshold.label || "警戒阈值")} (${escHtml(fmtNum(thrVal))}${escHtml(blk.unit || "")})</text>
          ` : ""}
          <path d="${areaPath}" fill="url(#${gradId})"/>
          <path d="${linePath}" fill="none" stroke="${escHtml(strokeCol)}" stroke-width="2.2" stroke-linecap="round" stroke-linejoin="round"/>
          ${pts.map((p, idx) => `
            <g class="iui-pt" data-pt="${idx}">
              <circle cx="${p.x.toFixed(1)}" cy="${p.y.toFixed(1)}" r="10" fill="transparent"/>
              <circle class="iui-pt-dot" cx="${p.x.toFixed(1)}" cy="${p.y.toFixed(1)}" r="3.6" fill="var(--bg-elev)" stroke="${escHtml(strokeCol)}" stroke-width="2"/>
            </g>`).join("")}
          ${pts.filter((_, idx) => pts.length <= 7 || idx === 0 || idx === pts.length - 1 || idx % Math.ceil(pts.length / 5) === 0).map((p) =>
            `<text x="${p.x.toFixed(1)}" y="${H - 8}" text-anchor="middle" class="iui-ax-txt">${escHtml(p.label)}</text>`
          ).join("")}
        </svg>`;

      const readout = wrap.querySelector(".iui-line-readout");
      wrap.querySelectorAll("[data-pt]").forEach((g) => {
        const idx = Number(g.dataset.pt);
        const p = pts[idx];
        const show = () => {
          wrap.querySelectorAll(".iui-pt").forEach((x) => x.classList.toggle("is-hi", x === g));
          readout.innerHTML = `<b>${escHtml(p.label)}</b> · <strong style="color:${escHtml(strokeCol)}">${escHtml(fmtNum(p.value))}${escHtml(p.unit)}</strong>${p.sub ? ` · ${escHtml(p.sub)}` : ""}`;
        };
        g.addEventListener("mouseenter", show);
        g.addEventListener("click", show);
      });
      return wrap;
    }

    // Default: interactive ranked horizontal bar chart with sort toggle
    let sortDesc = Boolean(blk.sort === "desc");
    const renderBars = () => {
      const rows = sortDesc ? [...data].sort((a, b) => b.value - a.value) : [...data];
      const maxVal = Math.max(...rows.map((r) => Math.abs(r.value)), 1e-9);
      wrap.innerHTML = `
        ${data.length > 2 ? `
          <div class="iui-chart-bar-hd">
            <span class="iui-chart-note">${escHtml(blk.subtitle || `共 ${data.length} 项`)}</span>
            <button type="button" class="iui-mini-toggle" data-toggle-sort>${sortDesc ? "按原序" : "按数值降序"}</button>
          </div>` : ""}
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

  function renderTableBlock(blk) {
    const cols = Array.isArray(blk.columns) ? blk.columns : [];
    const rows = Array.isArray(blk.rows) ? blk.rows : [];
    const wrap = document.createElement("div");
    wrap.className = "iui-tbl-wrap";
    let query = "";
    let sortCol = -1;
    let sortDir = 1;

    const render = () => {
      let view = rows.filter((r) => {
        if (!query) return true;
        const cells = Array.isArray(r) ? r : cols.map((c) => r[c.key || c]);
        return cells.some((v) => String(v ?? "").toLowerCase().includes(query));
      });
      if (sortCol >= 0) {
        view = [...view].sort((a, b) => {
          const va = Array.isArray(a) ? a[sortCol] : a[cols[sortCol]?.key || cols[sortCol]];
          const vb = Array.isArray(b) ? b[sortCol] : b[cols[sortCol]?.key || cols[sortCol]];
          const na = parseFloat(String(va ?? "").replace(/[^\d.-]/g, ""));
          const nb = parseFloat(String(vb ?? "").replace(/[^\d.-]/g, ""));
          if (Number.isFinite(na) && Number.isFinite(nb)) return (na - nb) * sortDir;
          return String(va ?? "").localeCompare(String(vb ?? ""), "zh-CN") * sortDir;
        });
      }
      const headCells = cols.map((c, ci) => {
        const lbl = typeof c === "string" ? c : (c.label || c.key || "");
        const mark = sortCol === ci ? (sortDir > 0 ? " ↑" : " ↓") : "";
        return `<th data-sort-col="${ci}">${escHtml(lbl)}${mark}</th>`;
      }).join("");

      const bodyRows = view.map((r) => {
        const cells = Array.isArray(r) ? r : cols.map((c) => r[c.key || c]);
        return `<tr>${cells.map((v) => `<td>${escHtml(v ?? "—")}</td>`).join("")}</tr>`;
      }).join("");

      const searchEl = wrap.querySelector(".iui-tbl-search");
      const caret = searchEl ? searchEl.selectionStart : null;
      wrap.innerHTML = `
        ${rows.length >= 4 ? `<div class="iui-tbl-bar"><input type="search" class="iui-tbl-search" placeholder="筛选表格条目…" value="${escHtml(query)}"><span>${view.length} / ${rows.length} 条</span></div>` : ""}
        <div class="iui-tbl-scroll">
          <table class="iui-tbl">
            <thead><tr>${headCells}</tr></thead>
            <tbody>${bodyRows || `<tr><td colspan="${Math.max(1, cols.length)}" style="text-align:center;color:var(--ink-4)">无匹配条目</td></tr>`}</tbody>
          </table>
        </div>`;
      const newSearch = wrap.querySelector(".iui-tbl-search");
      if (newSearch) {
        if (caret !== null && document.activeElement !== newSearch) {
          newSearch.focus();
          try { newSearch.setSelectionRange(caret, caret); } catch {}
        }
        newSearch.addEventListener("input", () => { query = newSearch.value.trim().toLowerCase(); render(); });
      }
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
    if (t === "table") return renderTableBlock(blk);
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
    preprocessMarkdown,
    mountInto,
    snapshotMountedWidgets,
    buildWidgetElement,
  };
});
