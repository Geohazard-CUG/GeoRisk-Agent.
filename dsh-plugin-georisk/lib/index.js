import { execFile, spawn } from "node:child_process";
import crypto from "node:crypto";
import fs from "node:fs";
import http from "node:http";
import path from "node:path";
import { fileURLToPath } from "node:url";
import zlib from "node:zlib";

const __dirname = path.dirname(fileURLToPath(import.meta.url));
const PLUGIN_ROOT = path.resolve(__dirname, "..");
const WORKBENCH_HTML_PATH = path.join(PLUGIN_ROOT, "assets", "workbench.html");
const MAP_HTML_PATH = path.join(PLUGIN_ROOT, "assets", "map.html");
const VENDOR_DIR = path.join(PLUGIN_ROOT, "assets", "vendor");

const VENDOR_MIMES = {
  ".js": "application/javascript; charset=utf-8",
  ".css": "text/css; charset=utf-8",
  ".woff2": "font/woff2",
  ".woff": "font/woff",
  ".ttf": "font/ttf",
  ".svg": "image/svg+xml",
  ".map": "application/json",
};
const vendorCache = new Map();

function sendVendorFile(req, res, relPath) {
  const cleanRel = relPath.replace(/^\/+/, "");
  if (!cleanRel || cleanRel.includes("..") || cleanRel.includes("\\")) {
    res.writeHead(400, { "Content-Type": "text/plain; charset=utf-8" });
    res.end("Bad path");
    return;
  }
  const abs = path.resolve(VENDOR_DIR, cleanRel);
  if (!abs.startsWith(VENDOR_DIR + path.sep) || !fs.existsSync(abs) || !fs.statSync(abs).isFile()) {
    res.writeHead(404, { "Content-Type": "text/plain; charset=utf-8" });
    res.end("Not found");
    return;
  }
  const ext = path.extname(abs).toLowerCase();
  const mime = VENDOR_MIMES[ext] || "application/octet-stream";
  const st = fs.statSync(abs);
  const stamp = `${st.mtimeMs}:${st.size}`;
  let entry = vendorCache.get(abs);
  if (!entry || entry.stamp !== stamp) {
    const raw = fs.readFileSync(abs);
    const compressible = ext === ".js" || ext === ".css" || ext === ".svg";
    const br = compressible
      ? zlib.brotliCompressSync(raw, { params: { [zlib.constants.BROTLI_PARAM_QUALITY]: 6 } })
      : null;
    const gz = compressible ? zlib.gzipSync(raw, { level: 6 }) : null;
    entry = { stamp, raw, br, gz, etag: `"v-${crypto.createHash("sha1").update(stamp).digest("hex").slice(0, 12)}"` };
    vendorCache.set(abs, entry);
  }
  if (req.headers["if-none-match"] === entry.etag) {
    res.writeHead(304, { ETag: entry.etag, "Cache-Control": "public, max-age=604800, immutable", Vary: "Accept-Encoding" });
    res.end();
    return;
  }
  const acceptEnc = String(req.headers["accept-encoding"] || "");
  if (entry.br && /\bbr\b/i.test(acceptEnc)) {
    res.writeHead(200, {
      "Content-Type": mime,
      "Content-Encoding": "br",
      "Content-Length": entry.br.length,
      ETag: entry.etag,
      "Cache-Control": "public, max-age=604800, immutable",
      Vary: "Accept-Encoding",
    });
    res.end(entry.br);
  } else if (entry.gz && /\bgzip\b/i.test(acceptEnc)) {
    res.writeHead(200, {
      "Content-Type": mime,
      "Content-Encoding": "gzip",
      "Content-Length": entry.gz.length,
      ETag: entry.etag,
      "Cache-Control": "public, max-age=604800, immutable",
      Vary: "Accept-Encoding",
    });
    res.end(entry.gz);
  } else {
    res.writeHead(200, {
      "Content-Type": mime,
      "Content-Length": entry.raw.length,
      ETag: entry.etag,
      "Cache-Control": "public, max-age=604800, immutable",
    });
    res.end(entry.raw);
  }
}

export const name = "georisk";
export const inject = ["webServer", "sessionController"];

function probeHealth(host, port) {
  return new Promise((resolve) => {
    const req = http.get({ host, port, path: "/api/health", timeout: 800 }, (res) => {
      res.resume();
      resolve(res.statusCode === 200);
    });
    req.on("error", () => resolve(false));
    req.on("timeout", () => {
      req.destroy();
      resolve(false);
    });
  });
}

const KEEP_ALIVE_AGENT = new http.Agent({
  keepAlive: true,
  maxSockets: 32,
  keepAliveMsecs: 30_000,
});

const htmlAssetCache = new Map();

function getCachedHtmlAsset(filePath) {
  const st = fs.statSync(filePath);
  const stamp = `${st.mtimeMs}:${st.size}`;
  const hit = htmlAssetCache.get(filePath);
  if (hit && hit.stamp === stamp) return hit;
  const raw = fs.readFileSync(filePath);
  const br = zlib.brotliCompressSync(raw, { params: { [zlib.constants.BROTLI_PARAM_QUALITY]: 6 } });
  const gz = zlib.gzipSync(raw, { level: 6 });
  const entry = { stamp, raw, br, gz, etag: `"${crypto.createHash("sha1").update(stamp).digest("hex").slice(0, 16)}"` };
  htmlAssetCache.set(filePath, entry);
  return entry;
}

function sendJson(res, status, payload, req = null) {
  const raw = Buffer.from(JSON.stringify(payload), "utf-8");
  const accept = req ? String(req.headers["accept-encoding"] || "") : "";
  if (raw.length > 1024 && /\bbr\b/i.test(accept)) {
    const br = zlib.brotliCompressSync(raw, { params: { [zlib.constants.BROTLI_PARAM_QUALITY]: 4 } });
    res.writeHead(status, {
      "Content-Type": "application/json; charset=utf-8",
      "Content-Encoding": "br",
      Vary: "Accept-Encoding",
      "Cache-Control": "no-store",
      "Content-Length": String(br.length),
    });
    res.end(br);
    return;
  }
  if (raw.length > 1024 && /\bgzip\b/i.test(accept)) {
    const gz = zlib.gzipSync(raw, { level: 4 });
    res.writeHead(status, {
      "Content-Type": "application/json; charset=utf-8",
      "Content-Encoding": "gzip",
      Vary: "Accept-Encoding",
      "Cache-Control": "no-store",
      "Content-Length": String(gz.length),
    });
    res.end(gz);
    return;
  }
  res.writeHead(status, {
    "Content-Type": "application/json; charset=utf-8",
    "Cache-Control": "no-store",
    "Content-Length": String(raw.length),
  });
  res.end(raw);
}

function sendHtmlCached(req, res, filePath) {
  const asset = getCachedHtmlAsset(filePath);
  const accept = String(req.headers["accept-encoding"] || "");
  const headers = {
    "Content-Type": "text/html; charset=utf-8",
    "Cache-Control": "no-cache",
    ETag: asset.etag,
    Vary: "Accept-Encoding",
  };
  if (req.headers["if-none-match"] === asset.etag) {
    res.writeHead(304, headers);
    res.end();
    return;
  }
  if (/\bbr\b/i.test(accept)) {
    headers["Content-Encoding"] = "br";
    headers["Content-Length"] = String(asset.br.length);
    res.writeHead(200, headers);
    res.end(asset.br);
    return;
  }
  if (/\bgzip\b/i.test(accept)) {
    headers["Content-Encoding"] = "gzip";
    headers["Content-Length"] = String(asset.gz.length);
    res.writeHead(200, headers);
    res.end(asset.gz);
    return;
  }
  headers["Content-Length"] = String(asset.raw.length);
  res.writeHead(200, headers);
  res.end(asset.raw);
}

function readBodyJson(req, maxBytes = 256 * 1024) {
  return new Promise((resolve, reject) => {
    const chunks = [];
    let total = 0;
    req.on("data", (chunk) => {
      total += chunk.length;
      if (total > maxBytes) {
        reject(new Error("Payload too large"));
        req.destroy();
        return;
      }
      chunks.push(chunk);
    });
    req.on("end", () => {
      try {
        const raw = Buffer.concat(chunks).toString("utf-8").trim();
        resolve(raw ? JSON.parse(raw) : {});
      } catch (err) {
        reject(new Error(`Invalid JSON: ${err.message}`));
      }
    });
    req.on("error", reject);
  });
}

function proxyToTileServer(req, res, host, port, targetPath, actor = null) {
  const fwdHeaders = { ...req.headers, host: `${host}:${port}` };
  delete fwdHeaders["x-georisk-user"];
  delete fwdHeaders["x-georisk-role"];
  fwdHeaders["x-georisk-auth-enforced"] = "1";
  if (actor && actor.authenticated && actor.name) {
    fwdHeaders["x-georisk-user"] = String(actor.name);
    fwdHeaders["x-georisk-role"] = String(actor.role || "user").toLowerCase() === "admin" ? "sys_admin" : "member";
  }
  const upstream = http.request(
    {
      host,
      port,
      path: targetPath,
      method: req.method,
      agent: KEEP_ALIVE_AGENT,
      headers: fwdHeaders,
    },
    (upRes) => {
      const headers = { ...upRes.headers };
      if (targetPath.includes(".png") || targetPath.includes(".webp")) {
        headers["cache-control"] = "private, max-age=3600";
      }
      res.writeHead(upRes.statusCode || 502, headers);
      upRes.pipe(res);
    }
  );
  upstream.on("error", (err) => {
    if (!res.headersSent) {
      sendJson(res, 502, {
        error: "georisk_tile_server_unavailable",
        message: `无法连接 georisk_core 空间服务 (${host}:${port})：${err.message}`,
      });
    } else if (!res.writableEnded) {
      res.destroy();
    }
  });
  res.on("close", () => {
    if (!res.writableEnded) upstream.destroy();
  });
  req.on("error", () => upstream.destroy());
  req.pipe(upstream);
}

function upsertEnvFile(envPath, updates) {
  let lines = [];
  if (fs.existsSync(envPath)) {
    lines = fs.readFileSync(envPath, "utf-8").split(/\r?\n/);
  }
  const seen = new Set();
  const next = lines.map((line) => {
    const m = line.match(/^([A-Za-z_][A-Za-z0-9_]*)=/);
    if (m && Object.prototype.hasOwnProperty.call(updates, m[1])) {
      seen.add(m[1]);
      return `${m[1]}=${updates[m[1]]}`;
    }
    return line;
  });
  for (const [k, v] of Object.entries(updates)) {
    if (!seen.has(k)) next.push(`${k}=${v}`);
  }
  const content = next.filter((l, i, arr) => i < arr.length - 1 || l !== "").join("\n") + "\n";
  fs.writeFileSync(envPath, content, { encoding: "utf-8", mode: 0o600 });
}

function extractEventPayload(frame) {
  if (!frame || typeof frame !== "object") return null;
  if (frame.type === "snapshot") {
    return {
      kind: "snapshot",
      cursor: frame.cursor,
      records: (frame.records || []).map((r) => r.event).filter(Boolean),
    };
  }
  if (frame.type === "event" && frame.event) {
    return { kind: "event", event: frame.event };
  }
  if (frame.type === "assistant-stream" && frame.frame) {
    return { kind: "stream", frame: frame.frame };
  }
  return null;
}

function decorateGeoRiskLoginHtml(html) {
  if (!html || !html.includes("</head>") || !html.includes('<div class="head">')) return html;

  const geoStyle = `<script>(function(){try{var t=localStorage.getItem("georisk_theme");if(t!=="light"&&t!=="dark"){t=window.matchMedia&&window.matchMedia("(prefers-color-scheme: light)").matches?"light":"dark";}document.documentElement.setAttribute("data-theme",t);}catch(e){}})();</script>
<style id="georisk-login-theme">
:root{
  --bg:#070A10;--bg2:#0D131F;--surface:rgba(13,18,28,.86);--field:rgba(15,23,42,.72);
  --ink:#F8FAFC;--muted:#8E9BB0;--line:rgba(255,255,255,.10);--ctl:#94A3B8;--ctl-hover:#F8FAFC;
  --focus:#2DD4BF;--ring:rgba(45,212,191,.22);
  --danger:#FDA4AF;--danger-bg:rgba(244,63,94,.14);--danger-ring:rgba(244,63,94,.32);
  --btn:#14B8A6;--btn-hover:#2DD4BF;--btn-active:#0D9488;--btn-ink:#042F2E;
  --shadow:0 32px 90px rgba(0,0,0,.64),0 0 0 1px rgba(255,255,255,.07) inset;
  --card-border:rgba(255,255,255,.11);--head-line:rgba(255,255,255,.08);
  --label:#CBD5E1;--input-bg:rgba(15,23,42,.78);--input-border:rgba(255,255,255,.12);
  --meta:#64748B;--meta-link:#94A3B8;--toggle-bg:rgba(255,255,255,.06);--toggle-ink:#E2E8F0;
  --pill-bg:rgba(45,212,191,.10);--pill-border:rgba(45,212,191,.22);--pill-ink:#5EEAD4;
  --topo-stroke:rgba(45,212,191,.11);
}
html[data-theme="light"]{
  --bg:#F4F6F9;--bg2:#E8EDF4;--surface:rgba(255,255,255,.92);--field:rgba(248,250,252,.98);
  --ink:#0F172A;--muted:#64748B;--line:rgba(15,23,42,.09);--ctl:#64748B;--ctl-hover:#0F172A;
  --focus:#0D9488;--ring:rgba(13,148,136,.16);
  --danger:#BE123C;--danger-bg:rgba(244,63,94,.08);--danger-ring:rgba(244,63,94,.24);
  --btn:#0F172A;--btn-hover:#1E293B;--btn-active:#020617;--btn-ink:#FFFFFF;
  --shadow:0 24px 64px -12px rgba(15,23,42,.12),0 2px 6px rgba(15,23,42,.04),0 0 0 1px rgba(255,255,255,.8) inset;
  --card-border:rgba(15,23,42,.085);--head-line:rgba(15,23,42,.075);
  --label:#334155;--input-bg:#FFFFFF;--input-border:rgba(15,23,42,.13);
  --meta:#64748B;--meta-link:#475569;--toggle-bg:rgba(15,23,42,.045);--toggle-ink:#334155;
  --pill-bg:rgba(13,148,136,.075);--pill-border:rgba(13,148,136,.18);--pill-ink:#0F766E;
  --topo-stroke:rgba(13,148,136,.12);
}
@keyframes grFloatIn{from{opacity:0;transform:translateY(10px) scale(.985)}to{opacity:1;transform:translateY(0) scale(1)}}
body{
  position:relative;overflow-x:hidden;
  background:
    radial-gradient(880px 520px at 14% 12%,rgba(45,212,191,.13),transparent 62%),
    radial-gradient(760px 480px at 88% 88%,rgba(14,165,233,.11),transparent 60%),
    linear-gradient(155deg,#070A10 0%,#0B111C 52%,#06090F 100%)!important;
  font-family:"PingFang SC",-apple-system,BlinkMacSystemFont,"SF Pro Display","Hiragino Sans GB",sans-serif!important;
  color:var(--ink)!important;
  -webkit-font-smoothing:antialiased;
}
html[data-theme="light"] body{
  background:
    radial-gradient(900px 520px at 12% 10%,rgba(13,148,136,.09),transparent 60%),
    radial-gradient(760px 480px at 88% 88%,rgba(2,132,199,.08),transparent 60%),
    linear-gradient(155deg,#F8FAFC 0%,#F1F5F9 52%,#EEF2F6 100%)!important;
}
.gr-topo-bg{
  position:fixed;inset:0;width:100%;height:100%;pointer-events:none;z-index:0;opacity:.85;
}
main{position:relative;z-index:1}
.card{
  position:relative;z-index:1;
  max-width:27rem!important;
  padding:2.15rem 2.1rem 1.8rem!important;
  border-radius:22px!important;
  background:var(--surface)!important;
  backdrop-filter:blur(28px) saturate(160%);
  -webkit-backdrop-filter:blur(28px) saturate(160%);
  border:1px solid var(--card-border)!important;
  box-shadow:var(--shadow)!important;
  animation:grFloatIn .36s cubic-bezier(.16,1,.3,1);
}
.head{border-bottom:1px solid var(--head-line)!important;padding-bottom:1.15rem!important;margin-bottom:1.1rem!important;display:flex;align-items:center;justify-content:space-between;gap:10px}
.gr-brand{display:flex;align-items:center;gap:13px}
.gr-orb{
  width:40px;height:40px;border-radius:11px;flex-shrink:0;
  display:flex;align-items:center;justify-content:center;
}
.gr-name{margin:0;font-size:20px;font-weight:780;letter-spacing:-.03em;color:var(--ink);line-height:1.15}
.gr-sub{margin:3px 0 0;font-size:12.2px;color:var(--muted);letter-spacing:.005em}
.gr-caps{display:flex;flex-wrap:wrap;gap:5px;margin:0 0 1.15rem}
.gr-cap{
  font-size:10.6px;font-weight:600;padding:3px 7.5px;border-radius:999px;white-space:nowrap;
  background:var(--pill-bg);border:1px solid var(--pill-border);color:var(--pill-ink);
  letter-spacing:.005em;
}
.gr-theme-btn{
  appearance:none;border:1px solid var(--card-border);background:var(--toggle-bg);color:var(--toggle-ink);
  width:34px;height:34px;border-radius:10px;cursor:pointer;display:inline-flex;align-items:center;justify-content:center;
  font-size:15px;flex-shrink:0;transition:all .16s;
}
.gr-theme-btn:hover{border-color:var(--focus);color:var(--focus);transform:scale(1.04)}
.hint{color:var(--muted)!important;font-size:12.2px!important;margin-bottom:1.05rem!important}
label{color:var(--label)!important;font-size:12px!important;font-weight:620!important;letter-spacing:.01em}
input[type=text],input[type=password]{
  background:var(--input-bg)!important;border:1px solid var(--input-border)!important;color:var(--ink)!important;
  border-radius:11px!important;height:43px!important;font-size:14px!important;
  transition:border-color .16s,box-shadow .16s,background .16s;
}
input[type=text]:focus,input[type=password]:focus{
  border-color:var(--focus)!important;box-shadow:0 0 0 3.5px var(--ring)!important;
}
button[type=submit]{
  height:44px!important;border-radius:11px!important;font-weight:680!important;font-size:14px!important;
  background:var(--btn)!important;color:var(--btn-ink)!important;
  border:0!important;margin-top:1.3rem!important;letter-spacing:.01em;
  box-shadow:0 8px 24px -4px rgba(15,23,42,.22)!important;
  transition:transform .14s cubic-bezier(.22,1,.36,1),background .14s,box-shadow .14s;
}
button[type=submit]:hover{background:var(--btn-hover)!important;transform:translateY(-1px);box-shadow:0 12px 28px -4px rgba(13,148,136,.28)!important}
button[type=submit]:active{transform:translateY(0) scale(.99)}
.meta{border-top:1px solid var(--head-line)!important;padding-top:13px!important;margin-top:20px!important;color:var(--meta)!important;font-size:11.5px!important}
.meta a{color:var(--meta-link)!important}
@media(max-width:640px){
  body{padding:16px!important;min-height:100dvh!important}
  .card{padding:1.65rem 1.4rem 1.45rem!important;border-radius:18px!important}
  input[type=text],input[type=password]{font-size:16px!important}
}
</style>`;

  const topoSvg = `<svg class="gr-topo-bg" viewBox="0 0 1440 900" preserveAspectRatio="xMidYMid slice" fill="none" aria-hidden="true">
  <g stroke="var(--topo-stroke)" stroke-width="1.1">
    <path d="M-80 760C120 690 280 540 520 570C760 600 920 790 1180 740C1320 712 1420 640 1520 610"/>
    <path d="M-80 680C150 610 310 470 550 510C790 550 950 720 1210 660C1350 628 1440 560 1520 525"/>
    <path d="M-80 600C180 530 350 400 590 450C830 500 990 650 1240 580C1370 544 1460 480 1520 445"/>
    <path d="M-60 220C160 160 320 260 510 210C700 160 880 70 1140 130C1300 168 1420 220 1520 200"/>
    <path d="M-60 140C190 80 350 185 550 135C740 88 920 10 1180 70C1330 104 1440 150 1520 135"/>
    <ellipse cx="220" cy="720" rx="220" ry="120"/>
    <ellipse cx="220" cy="720" rx="150" ry="82"/>
    <ellipse cx="220" cy="720" rx="84" ry="46"/>
    <ellipse cx="1220" cy="180" rx="210" ry="118"/>
    <ellipse cx="1220" cy="180" rx="138" ry="76"/>
    <ellipse cx="1220" cy="180" rx="72" ry="40"/>
  </g>
</svg>`;

  const geoFavicon = `<link rel="icon" type="image/svg+xml" href="data:image/svg+xml,%3Csvg xmlns='http://www.w3.org/2000/svg' viewBox='0 0 32 32' fill='none'%3E%3Cdefs%3E%3ClinearGradient id='g' x1='2' y1='2' x2='30' y2='30' gradientUnits='userSpaceOnUse'%3E%3Cstop offset='0%25' stop-color='%230D9488'/%3E%3Cstop offset='100%25' stop-color='%230284C7'/%3E%3C/linearGradient%3E%3C/defs%3E%3Crect width='32' height='32' rx='8.5' fill='url(%23g)'/%3E%3Ccircle cx='13.5' cy='7.8' r='1.75' fill='%23fff'/%3E%3Cpath d='M6.5 21.5L13.5 11.5L17.8 17.4L21.3 13.2L25.5 21.5' stroke='%23fff' stroke-width='2.2' stroke-linecap='round' stroke-linejoin='round'/%3E%3Cpath d='M8.5 25.2C13.2 23.5 18.8 23.5 23.5 25.2' stroke='%23fff' stroke-opacity='.58' stroke-width='1.8' stroke-linecap='round'/%3E%3C/svg%3E">`;

  const geoHead = `<div class="head">
  <div class="gr-brand">
    <div class="gr-orb" aria-hidden="true">
      <svg width="38" height="38" viewBox="0 0 32 32" fill="none">
        <defs><linearGradient id="grLoginGrad" x1="2" y1="2" x2="30" y2="30" gradientUnits="userSpaceOnUse"><stop offset="0%" stop-color="#0D9488"/><stop offset="100%" stop-color="#0284C7"/></linearGradient></defs>
        <rect width="32" height="32" rx="9" fill="url(#grLoginGrad)"/>
        <circle cx="13.5" cy="7.8" r="1.75" fill="#FFFFFF"/>
        <path d="M6.5 21.5L13.5 11.5L17.8 17.4L21.3 13.2L25.5 21.5" stroke="#FFFFFF" stroke-width="2.2" stroke-linecap="round" stroke-linejoin="round"/>
        <path d="M8.5 25.2C13.2 23.5 18.8 23.5 23.5 25.2" stroke="#FFFFFF" stroke-opacity="0.58" stroke-width="1.8" stroke-linecap="round"/>
      </svg>
    </div>
    <div>
      <h1 class="gr-name">GeoRisk</h1>
      <p class="gr-sub">地质灾害风险智能分析平台</p>
    </div>
  </div>
  <button type="button" class="gr-theme-btn" id="grLoginThemeBtn" title="切换浅色/深色主题" aria-label="切换主题"></button>
</div>
<div class="gr-caps" aria-hidden="true">
  <span class="gr-cap">多源空间统计</span>
  <span class="gr-cap">易发性建模</span>
  <span class="gr-cap">InSAR 靶区复核</span>
  <span class="gr-cap">规范自动报告</span>
</div>`;

  const themeScript = `<script>(function(){var b=document.getElementById("grLoginThemeBtn");if(!b)return;var moon='<svg width="16" height="16" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.9" stroke-linecap="round" stroke-linejoin="round"><path d="M21 12.79A9 9 0 1 1 11.21 3 7 7 0 0 0 21 12.79z"/></svg>';var sun='<svg width="16" height="16" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.9" stroke-linecap="round" stroke-linejoin="round"><circle cx="12" cy="12" r="4"/><path d="M12 2v2M12 20v2M4.93 4.93l1.41 1.41M17.66 17.66l1.41 1.41M2 12h2M20 12h2M6.34 17.66l-1.41 1.41M19.07 4.93l-1.41 1.41"/></svg>';function sync(){var t=document.documentElement.getAttribute("data-theme")==="light"?"light":"dark";b.innerHTML=t==="light"?moon:sun;}sync();b.addEventListener("click",function(){var n=document.documentElement.getAttribute("data-theme")==="light"?"dark":"light";document.documentElement.setAttribute("data-theme",n);try{localStorage.setItem("georisk_theme",n);}catch(e){}sync();});})();</script>`;

  let out = html
    .replace(/<title>[^<]*<\/title>/i, "<title>登录 · GeoRisk</title>")
    .replace("</head>", `${geoFavicon}\n${geoStyle}\n</head>`)
    .replace(/<body([^>]*)>/i, `<body$1>\n${topoSvg}`)
    .replace(/<div class="head">[\s\S]*?<\/div>/, geoHead)
    .replace("</body>", `${themeScript}\n</body>`)
    .replace(/<a href="https:\/\/github\.com\/TecFancy\/dsh-auth-gate"[^>]*>[^<]*<\/a>/, "<span>GeoRisk · Spatial Intelligence</span>")
    .replace(/Use the credentials issued by this instance&#39;s owner\.|使用本实例所有者签发的凭据。/g, "请使用团队账号登录 GeoRisk。")
    .replace(/<label for="username">(?:Username|用户名)<\/label>/g, '<label for="username">账号</label>')
    .replace(/placeholder="(?:Enter your username|输入用户名)"/g, 'placeholder="输入团队账号"')
    .replace(/<label for="password">Password<\/label>/g, '<label for="password">密码</label>')
    .replace(/<label for="current">Current password<\/label>/gi, '<label for="current">当前密码</label>')
    .replace(/<label for="new">New password<\/label>/gi, '<label for="new">新密码</label>')
    .replace(/<label for="confirm">Confirm new password<\/label>/gi, '<label for="confirm">确认新密码</label>')
    .replace(/placeholder="Enter your password"/g, 'placeholder="输入密码"')
    .replace(/<button type="submit">(?:Continue|继续)<\/button>/g, '<button type="submit">进入工作台</button>')
    .replace(/Signing in\.\.\./g, "正在验证…");

  return out;
}

function wrapLoginRouteTheme(ctx) {
  const exactMap = ctx.webServer && ctx.webServer.exact;
  if (!exactMap || typeof exactMap.get !== "function") return null;
  const undos = [];
  for (const routePath of ["/auth/login", "/auth/password"]) {
    const route = exactMap.get(routePath);
    if (!route || typeof route.handler !== "function" || route.__georiskThemed) continue;
    const origHandler = route.handler;
    const wrappedHandler = (req, res) => {
      const origEnd = res.end.bind(res);
      const origWrite = res.write.bind(res);
      const chunks = [];
      let buffering = false;

      res.write = (chunk, encoding, cb) => {
        const ct = String(res.getHeader("content-type") || "");
        if (ct.includes("text/html")) {
          buffering = true;
          chunks.push(Buffer.isBuffer(chunk) ? chunk : Buffer.from(String(chunk), typeof encoding === "string" ? encoding : "utf-8"));
          if (typeof encoding === "function") encoding();
          else if (typeof cb === "function") cb();
          return true;
        }
        return origWrite(chunk, encoding, cb);
      };

      res.end = (chunk, encoding, cb) => {
        const ct = String(res.getHeader("content-type") || "");
        if (buffering || ct.includes("text/html")) {
          if (chunk !== undefined && chunk !== null && typeof chunk !== "function") {
            chunks.push(Buffer.isBuffer(chunk) ? chunk : Buffer.from(String(chunk), typeof encoding === "string" ? encoding : "utf-8"));
          }
          const html = Buffer.concat(chunks).toString("utf-8");
          const themed = decorateGeoRiskLoginHtml(html);
          const buf = Buffer.from(themed, "utf-8");
          try {
            res.removeHeader("content-length");
          } catch {}
          return origEnd(buf, typeof chunk === "function" ? chunk : typeof encoding === "function" ? encoding : cb);
        }
        return origEnd(chunk, encoding, cb);
      };

      return origHandler(req, res);
    };

    route.handler = wrappedHandler;
    route.__georiskThemed = true;
    undos.push(() => {
      route.handler = origHandler;
      delete route.__georiskThemed;
    });
  }
  return undos.length ? () => undos.forEach((fn) => fn()) : null;
}

export async function apply(ctx, config = {}) {
  // Apply GeoRisk dark topographic theme to /auth/login once routes settle
  const timer = setTimeout(() => {
    const undo = wrapLoginRouteTheme(ctx);
    if (undo) ctx.effect(() => undo);
  }, 50);
  ctx.effect(() => () => clearTimeout(timer));
  const immediateUndo = wrapLoginRouteTheme(ctx);
  if (immediateUndo) ctx.effect(() => immediateUndo);
  const repoRoot = path.resolve(
    config.repoRoot || process.env.GEORISK_REPO_ROOT || path.resolve(PLUGIN_ROOT, "..")
  );
  const pythonBin =
    config.pythonBin ||
    process.env.GEORISK_PYTHON ||
    path.join(repoRoot, ".venv", "bin", "python");
  const tileHost = config.tileHost || process.env.GEORISK_TILE_HOST || "127.0.0.1";
  const tilePort = Number(config.tilePort || process.env.GEORISK_TILE_PORT || 18765);
  const autoSpawn = config.autoSpawnTileServer !== false;

  let child = null;
  if (autoSpawn) {
    const alreadyUp = await probeHealth(tileHost, tilePort);
    if (!alreadyUp && fs.existsSync(pythonBin)) {
      child = spawn(pythonBin, ["-m", "georisk_core.tile_server"], {
        cwd: repoRoot,
        env: {
          ...process.env,
          GEORISK_REPO_ROOT: repoRoot,
          GEORISK_TILE_HOST: tileHost,
          GEORISK_TILE_PORT: String(tilePort),
        },
        stdio: "ignore",
      });
      ctx.effect(() => () => {
        if (child && !child.killed) {
          try {
            child.kill("SIGTERM");
          } catch {
            // ignore shutdown race
          }
        }
      });
    }
  }

  const dshHome = process.env.DSH_HOME || path.join(repoRoot, ".dsh");
  const sessionMetaPath = path.join(dshHome, "georisk-sessions-meta.json");
  const costConfigPath = path.join(dshHome, "georisk-cost-config.json");
  const manageUsersScript = path.join(repoRoot, "scripts", "manage-users.sh");
  const historyCache = new Map();
  const actorCache = new Map();
  const actorInflight = new Map();
  const usageReportCache = new Map();
  const tileMemCache = new Map();
  const tileInflight = new Map();
  const TILE_MEM_LIMIT = 360;
  const tileDiskDir = path.join(dshHome, "tile-cache");
  let sessionMetaCache = { stamp: "", data: {} };

  const BASEMAP_UPSTREAMS = {
    light: [
      (z, x, y) => `https://server.arcgisonline.com/ArcGIS/rest/services/World_Topo_Map/MapServer/tile/${z}/${y}/${x}`,
      (z, x, y) => `https://server.arcgisonline.com/ArcGIS/rest/services/Canvas/World_Light_Gray_Base/MapServer/tile/${z}/${y}/${x}`,
      (z, x, y) => `https://tile.openstreetmap.org/${z}/${x}/${y}.png`,
    ],
    satellite: [
      (z, x, y) => `https://server.arcgisonline.com/ArcGIS/rest/services/World_Imagery/MapServer/tile/${z}/${y}/${x}`,
    ],
    terrain: [
      (z, x, y) => `https://server.arcgisonline.com/ArcGIS/rest/services/World_Shaded_Relief/MapServer/tile/${z}/${y}/${x}`,
      (z, x, y) => `https://server.arcgisonline.com/ArcGIS/rest/services/World_Topo_Map/MapServer/tile/${z}/${y}/${x}`,
    ],
    dark: [
      (z, x, y) => `https://server.arcgisonline.com/ArcGIS/rest/services/Canvas/World_Dark_Gray_Base/MapServer/tile/${z}/${y}/${x}`,
      (z, x, y) => `https://server.arcgisonline.com/ArcGIS/rest/services/World_Imagery/MapServer/tile/${z}/${y}/${x}`,
    ],
  };

  function touchTileMem(key, val) {
    tileMemCache.delete(key);
    tileMemCache.set(key, val);
    while (tileMemCache.size > TILE_MEM_LIMIT) {
      tileMemCache.delete(tileMemCache.keys().next().value);
    }
  }

  async function fetchBasemapTileCached(bm, z, x, y) {
    const providers = BASEMAP_UPSTREAMS[bm];
    if (!providers) return null;
    const key = `${bm}/${z}/${x}/${y}`;
    const mem = tileMemCache.get(key);
    if (mem) {
      touchTileMem(key, mem);
      return mem;
    }
    const diskPath = path.join(tileDiskDir, bm, String(z), String(x), `${y}.tile`);
    try {
      if (fs.existsSync(diskPath)) {
        const buf = fs.readFileSync(diskPath);
        if (buf.length > 64) {
          const ct = buf[0] === 0x89 && buf[1] === 0x50 ? "image/png" : buf[0] === 0xff && buf[1] === 0xd8 ? "image/jpeg" : "image/webp";
          const entry = { buf, ct, etag: `"t-${crypto.createHash("sha1").update(key).digest("hex").slice(0, 12)}"` };
          touchTileMem(key, entry);
          return entry;
        }
      }
    } catch {
      // fall through to network fetch
    }
    if (tileInflight.has(key)) return tileInflight.get(key);
    const p = (async () => {
      for (const mkUrl of providers) {
        const ctrl = new AbortController();
        const timer = setTimeout(() => ctrl.abort(), 4500);
        try {
          const resp = await fetch(mkUrl(z, x, y), {
            signal: ctrl.signal,
            headers: { "User-Agent": "GeoRisk-Workbench/2.0" },
          });
          if (!resp.ok) continue;
          const ab = await resp.arrayBuffer();
          const buf = Buffer.from(ab);
          if (buf.length < 64) continue;
          const ct = resp.headers.get("content-type") || (buf[0] === 0x89 ? "image/png" : "image/jpeg");
          const entry = { buf, ct, etag: `"t-${crypto.createHash("sha1").update(key).digest("hex").slice(0, 12)}"` };
          touchTileMem(key, entry);
          try {
            fs.mkdirSync(path.dirname(diskPath), { recursive: true });
            fs.writeFile(diskPath, buf, () => {});
          } catch {}
          return entry;
        } catch {
          // try next fallback provider
        } finally {
          clearTimeout(timer);
        }
      }
      return null;
    })();
    tileInflight.set(key, p);
    try {
      return await p;
    } finally {
      tileInflight.delete(key);
    }
  }

  function fetchTileJson(targetPath, actor = null) {
    return new Promise((resolve) => {
      const hdrs = {
        accept: "application/json",
        "x-georisk-auth-enforced": "1",
      };
      if (actor && actor.authenticated && actor.name) {
        hdrs["x-georisk-user"] = String(actor.name);
        hdrs["x-georisk-role"] = String(actor.role || "user").toLowerCase() === "admin" ? "sys_admin" : "member";
      }
      const reqUp = http.get(
        {
          host: tileHost,
          port: tilePort,
          path: targetPath,
          agent: KEEP_ALIVE_AGENT,
          timeout: 8000,
          headers: hdrs,
        },
        (upRes) => {
          const chunks = [];
          upRes.on("data", (c) => chunks.push(c));
          upRes.on("end", () => {
            if ((upRes.statusCode || 500) >= 400) return resolve(null);
            try {
              resolve(JSON.parse(Buffer.concat(chunks).toString("utf-8") || "null"));
            } catch {
              resolve(null);
            }
          });
        }
      );
      reqUp.on("error", () => resolve(null));
      reqUp.on("timeout", () => {
        reqUp.destroy();
        resolve(null);
      });
    });
  }

  const DEFAULT_COST_CONFIG = {
    currency: "CNY",
    pricing: {
      default: { inputPerM: 2.0, cacheReadPerM: 0.2, outputPerM: 3.0 },
      "deepseek-chat": { inputPerM: 2.0, cacheReadPerM: 0.2, outputPerM: 3.0 },
      "deepseek-flash": { inputPerM: 2.0, cacheReadPerM: 0.2, outputPerM: 3.0 },
      "deepseek-reasoner": { inputPerM: 4.0, cacheReadPerM: 1.0, outputPerM: 16.0 },
    },
    monthlyBudgetCny: 0,
    dailyUserLimitCny: 0,
    warnRatio: 0.8,
    enforceHardLimit: false,
    perUserLimits: {},
  };

  function readCostConfig() {
    try {
      if (!fs.existsSync(costConfigPath)) return JSON.parse(JSON.stringify(DEFAULT_COST_CONFIG));
      const raw = JSON.parse(fs.readFileSync(costConfigPath, "utf-8"));
      return {
        ...DEFAULT_COST_CONFIG,
        ...raw,
        pricing: { ...DEFAULT_COST_CONFIG.pricing, ...(raw.pricing || {}) },
        perUserLimits: { ...(raw.perUserLimits || {}) },
      };
    } catch {
      return JSON.parse(JSON.stringify(DEFAULT_COST_CONFIG));
    }
  }

  function writeCostConfig(cfgObj) {
    fs.mkdirSync(path.dirname(costConfigPath), { recursive: true });
    const tmp = `${costConfigPath}.tmp`;
    fs.writeFileSync(tmp, JSON.stringify(cfgObj, null, 2), { encoding: "utf-8", mode: 0o600 });
    fs.renameSync(tmp, costConfigPath);
    usageReportCache.clear();
  }

  function priceForModel(costCfg, modelName) {
    const m = String(modelName || "").toLowerCase();
    const table = costCfg.pricing || DEFAULT_COST_CONFIG.pricing;
    if (table[m]) return table[m];
    if (m.includes("reasoner") || m.includes("r1")) return table["deepseek-reasoner"] || table.default;
    if (m.includes("flash")) return table["deepseek-flash"] || table.default;
    return table.default || DEFAULT_COST_CONFIG.pricing.default;
  }

  function calcTokenCost(costCfg, modelName, { inputTokens = 0, cacheReadTokens = 0, outputTokens = 0 }) {
    const p = priceForModel(costCfg, modelName);
    const inCost = (inputTokens / 1e6) * Number(p.inputPerM || 0);
    const cacheCost = (cacheReadTokens / 1e6) * Number(p.cacheReadPerM || 0);
    const outCost = (outputTokens / 1e6) * Number(p.outputPerM || 0);
    const savedByCache = (cacheReadTokens / 1e6) * Math.max(0, Number(p.inputPerM || 0) - Number(p.cacheReadPerM || 0));
    return {
      costCny: inCost + cacheCost + outCost,
      savedCny: savedByCache,
    };
  }

  function fetchLocalAuthEndpoint(req, authPath) {
    return new Promise((resolve) => {
      const port = req.socket?.localPort || Number(process.env.GEORISK_WEB_PORT || 18780);
      const localReq = http.get(
        {
          host: "127.0.0.1",
          port,
          path: authPath,
          agent: KEEP_ALIVE_AGENT,
          timeout: 5000,
          headers: {
            cookie: req.headers.cookie || "",
            accept: "application/json",
          },
        },
        (localRes) => {
          const chunks = [];
          localRes.on("data", (c) => chunks.push(c));
          localRes.on("end", () => {
            try {
              const json = JSON.parse(Buffer.concat(chunks).toString("utf-8") || "{}");
              resolve({ status: localRes.statusCode || 500, data: json });
            } catch {
              resolve({ status: localRes.statusCode || 500, data: {} });
            }
          });
        }
      );
      localReq.on("error", () => resolve({ status: 500, data: {} }));
      localReq.on("timeout", () => {
        localReq.destroy();
        resolve({ status: 504, data: {} });
      });
    });
  }

  async function resolveActor(req, { bypassCache = false } = {}) {
    const cookie = String(req.headers.cookie || "");
    if (!cookie) return { authenticated: false, name: "", role: "user", disabled: false };
    const key = crypto.createHash("sha256").update(cookie).digest("hex").slice(0, 24);
    const now = Date.now();
    if (!bypassCache) {
      const hit = actorCache.get(key);
      if (hit && now - hit.ts < 60000) return hit.actor;
      const inflight = actorInflight.get(key);
      if (inflight) return inflight;
    }
    const p = (async () => {
      let resAuth = await fetchLocalAuthEndpoint(req, "/auth/status");
      if (resAuth.status >= 500) {
        await new Promise((r) => setTimeout(r, 80));
        resAuth = await fetchLocalAuthEndpoint(req, "/auth/status");
      }
      const { status, data } = resAuth;
      const actor =
        status === 200 && data && data.authenticated
          ? {
              authenticated: true,
              name: String(data.name || ""),
              role: String(data.role || "user").toLowerCase(),
              disabled: Boolean(data.disabled),
            }
          : { authenticated: false, name: "", role: "user", disabled: false };
      // Only cache positive authentication results; never poison cache on transient errors or unauthenticated states
      if (actor.authenticated) {
        if (actorCache.size > 200) actorCache.clear();
        actorCache.set(key, { ts: Date.now(), actor });
      } else {
        actorCache.delete(key);
      }
      return actor;
    })();
    if (!bypassCache) actorInflight.set(key, p);
    try {
      return await p;
    } finally {
      if (!bypassCache) actorInflight.delete(key);
    }
  }

  function runManageUsers(args, stdinText = null) {
    return new Promise((resolve, reject) => {
      const childProc = spawn(manageUsersScript, args, {
        cwd: repoRoot,
        env: { ...process.env, GEORISK_DSH_HOME: dshHome },
        stdio: ["pipe", "pipe", "pipe"],
      });
      let out = "";
      let err = "";
      childProc.stdout.on("data", (c) => { out += c.toString("utf-8"); });
      childProc.stderr.on("data", (c) => { err += c.toString("utf-8"); });
      childProc.on("error", reject);
      childProc.on("close", (code) => {
        if (code === 0) resolve({ stdout: out.trim(), stderr: err.trim() });
        else reject(new Error((err || out || `退出码 ${code}`).trim()));
      });
      if (stdinText !== null) {
        childProc.stdin.write(stdinText);
      }
      childProc.stdin.end();
    });
  }

  function canAccessSession(actor, sessionId, allMeta) {
    if (!actor || !actor.authenticated || actor.disabled) return false;
    if (actor.role === "admin") return true;
    const owner = allMeta?.[sessionId]?.owner;
    return Boolean(owner && owner === actor.name);
  }

  function findSessionLogFile(sessionId) {
    if (!sessionId || !/^[A-Za-z0-9._-]+$/.test(sessionId)) return null;
    const sessionsRoot = path.join(dshHome, "sessions");
    if (!fs.existsSync(sessionsRoot)) return null;
    try {
      for (const slug of fs.readdirSync(sessionsRoot)) {
        const candidate = path.join(sessionsRoot, slug, sessionId, "session.v4.jsonl.zstd");
        if (fs.existsSync(candidate)) return candidate;
      }
    } catch {
      return null;
    }
    return null;
  }

  function extractArtifactFromToolResult(ed) {
    if (!ed || typeof ed !== "object") return null;
    const chunks = [];
    if (typeof ed.output === "string") chunks.push(ed.output);
    if (typeof ed.result === "string") chunks.push(ed.result);
    if (typeof ed.content === "string") chunks.push(ed.content);
    const arr = Array.isArray(ed.content)
      ? ed.content
      : Array.isArray(ed.result?.content)
      ? ed.result.content
      : Array.isArray(ed.output?.content)
      ? ed.output.content
      : [];
    for (const b of arr) {
      if (b && typeof b.text === "string") chunks.push(b.text);
    }
    for (const raw of chunks) {
      if (!raw || !raw.includes("artifact_id")) continue;
      try {
        const parsed = JSON.parse(raw);
        const art = parsed?.artifact && parsed.artifact.artifact_id
          ? parsed.artifact
          : parsed?.artifact_id
          ? parsed
          : null;
        if (art && art.artifact_id) {
          const ver = parsed?.version || (Array.isArray(art.versions) ? art.versions[0] : null) || {};
          return {
            artifact_id: art.artifact_id,
            project_id: art.project_id || "",
            title: art.title || art.filename || art.artifact_id,
            kind: art.kind || "document",
            kind_label: art.kind_label || "分析文档",
            filename: ver.filename || art.filename || "",
            version: Number(ver.version || art.current_version || 1),
            version_label: ver.version_label || art.version_label || `v${ver.version || art.current_version || 1}`,
            note: ver.note || art.latest_note || "",
            description: art.description || "",
            download_url: ver.download_url || art.download_url || "",
            preview_url: ver.preview_url || art.preview_url || "",
          };
        }
      } catch {
        // ignore non-json chunks
      }
    }
    return null;
  }

  function compactHistoryEvents(rawEvents) {
    const out = [];
    for (const ev of rawEvents) {
      if (!ev || typeof ev !== "object") continue;
      const t = ev.type;
      const ed = ev.data || ev;
      if (t === "user/message") {
        if (ed.synthetic || ed.internal || ed.source === "system") continue;
        if (ed.source && typeof ed.source === "object" && ed.source.kind && ed.source.kind !== "user") continue;
        const cleanText = (s) =>
          s
            .replace(/^\[\[GEORISK_PROJECT:[^\]]+\]\]\s*/g, "")
            .replace(/\n?\[\[GEORISK_ATT_CTX_START\]\][\s\S]*?\[\[GEORISK_ATT_CTX_END\]\]\s*/g, "");
        const cleanContent = Array.isArray(ed.content)
          ? ed.content.map((b) =>
              b && b.type === "text" && typeof b.text === "string"
                ? { ...b, text: cleanText(b.text) }
                : b
            )
          : typeof ed.content === "string"
          ? cleanText(ed.content)
          : ed.content;
        out.push({ type: t, data: { content: cleanContent, source: ed.source } });
      } else if (t === "tool/call") {
        const tn = ed.name || ed.toolCall?.name;
        if (tn) out.push({ type: t, data: { name: tn } });
      } else if (t === "tool/result") {
        const extracted = extractArtifactFromToolResult(ed);
        if (extracted) {
          out.push({ type: "artifact/declared", data: extracted });
        }
      } else if (t === "assistant/message") {
        const raw = ed.content || ed.message?.content;
        if (Array.isArray(raw)) {
          const slim = [];
          for (const b of raw) {
            if (!b || typeof b !== "object") continue;
            if (b.type === "text" && typeof b.text === "string" && b.text) {
              slim.push({ type: "text", text: b.text });
            } else if ((b.type === "tool_use" || b.type === "tool-call" || b.type === "tool_call") && b.name) {
              slim.push({ type: "tool_use", name: b.name });
            }
          }
          if (slim.length) out.push({ type: t, data: { content: slim } });
        } else if (typeof raw === "string" && raw) {
          out.push({ type: t, data: { content: raw } });
        }
      }
    }
    return out;
  }

  function extractUsageFromRawEvents(rawEvents) {
    let model = "deepseek-flash";
    let inputTokens = 0;
    let cacheReadTokens = 0;
    let cacheWriteTokens = 0;
    let outputTokens = 0;
    let totalTokens = 0;
    let steps = 0;
    let turns = 0;
    let firstTs = 0;
    let lastTs = 0;
    const daily = {};

    for (const ev of rawEvents) {
      if (!ev || typeof ev !== "object") continue;
      const ts = Number(ev.time || 0);
      if (ts > 0) {
        if (!firstTs || ts < firstTs) firstTs = ts;
        if (ts > lastTs) lastTs = ts;
      }
      const ed = ev.data || ev;
      if (ev.type === "request/header" && ed?.header?.config?.model) {
        model = String(ed.header.config.model);
      } else if (ev.type === "request/context" && ed?.model) {
        model = String(ed.model);
      } else if (ev.type === "turn/start") {
        turns++;
      } else if (ev.type === "assistant/message" && ed?.usage) {
        const u = ed.usage;
        const inp = Number(u.inputTokens || 0);
        const cr = Number(u.cacheReadTokens || 0);
        const cw = Number(u.cacheWriteTokens || 0);
        const out = Number(u.outputTokens || 0);
        const tot = Number(u.totalTokens || inp + cr + cw + out);
        inputTokens += inp;
        cacheReadTokens += cr;
        cacheWriteTokens += cw;
        outputTokens += out;
        totalTokens += tot;
        steps++;
        if (ts > 0) {
          const day = new Date(ts + 8 * 3600_000).toISOString().slice(0, 10);
          const b = daily[day] || (daily[day] = { inputTokens: 0, cacheReadTokens: 0, outputTokens: 0, totalTokens: 0, steps: 0 });
          b.inputTokens += inp;
          b.cacheReadTokens += cr;
          b.outputTokens += out;
          b.totalTokens += tot;
          b.steps++;
        }
      }
    }
    const promptDenom = inputTokens + cacheReadTokens;
    const cacheHitRate = promptDenom > 0 ? cacheReadTokens / promptDenom : 0;
    return {
      model,
      turns,
      steps,
      inputTokens,
      cacheReadTokens,
      cacheWriteTokens,
      outputTokens,
      totalTokens,
      cacheHitRate,
      firstTs,
      lastTs,
      daily,
    };
  }

  function readSessionLogParsed(sessionId) {
    return new Promise((resolve) => {
      const logFile = findSessionLogFile(sessionId);
      if (!logFile) return resolve(null);
      let stat;
      try {
        stat = fs.statSync(logFile);
      } catch {
        return resolve(null);
      }
      const stamp = `${stat.mtimeMs}:${stat.size}`;
      const cached = historyCache.get(sessionId);
      if (cached && cached.stamp === stamp) {
        return resolve(cached);
      }
      execFile("zstd", ["-dc", logFile], { maxBuffer: 25 * 1024 * 1024 }, (err, stdout) => {
        if (err) return resolve(null);
        const rawEvents = [];
        for (const line of String(stdout || "").split("\n")) {
          if (!line.trim()) continue;
          try {
            rawEvents.push(JSON.parse(line));
          } catch {
            // skip malformed line
          }
        }
        const events = compactHistoryEvents(rawEvents);
        const usage = extractUsageFromRawEvents(rawEvents);
        const entry = { stamp, events, usage };
        if (historyCache.size > 120) {
          const oldestKey = historyCache.keys().next().value;
          historyCache.delete(oldestKey);
        }
        historyCache.set(sessionId, entry);
        resolve(entry);
      });
    });
  }

  function listAllSessionIdsOnDisk() {
    const sessionsRoot = path.join(dshHome, "sessions");
    const ids = new Set();
    if (!fs.existsSync(sessionsRoot)) return [];
    try {
      for (const slug of fs.readdirSync(sessionsRoot)) {
        const slugDir = path.join(sessionsRoot, slug);
        if (!fs.statSync(slugDir).isDirectory()) continue;
        for (const sid of fs.readdirSync(slugDir)) {
          if (fs.existsSync(path.join(slugDir, sid, "session.v4.jsonl.zstd"))) {
            ids.add(sid);
          }
        }
      }
    } catch {
      // ignore read errors
    }
    return [...ids];
  }

  function getUsageSignature() {
    let count = 0;
    let maxMtime = 0;
    let totalSize = 0;
    const sessionsRoot = path.join(dshHome, "sessions");
    try {
      if (fs.existsSync(sessionsRoot)) {
        for (const slug of fs.readdirSync(sessionsRoot)) {
          const slugDir = path.join(sessionsRoot, slug);
          if (!fs.statSync(slugDir).isDirectory()) continue;
          for (const sid of fs.readdirSync(slugDir)) {
            const fp = path.join(slugDir, sid, "session.v4.jsonl.zstd");
            if (fs.existsSync(fp)) {
              const st = fs.statSync(fp);
              count++;
              totalSize += st.size;
              if (st.mtimeMs > maxMtime) maxMtime = st.mtimeMs;
            }
          }
        }
      }
    } catch {}
    let metaStamp = "0";
    let costStamp = "0";
    try { if (fs.existsSync(sessionMetaPath)) { const s = fs.statSync(sessionMetaPath); metaStamp = `${s.mtimeMs}:${s.size}`; } } catch {}
    try { if (fs.existsSync(costConfigPath)) { const s = fs.statSync(costConfigPath); costStamp = `${s.mtimeMs}:${s.size}`; } } catch {}
    return `${count}:${totalSize}:${Math.floor(maxMtime)}|${metaStamp}|${costStamp}`;
  }

  async function computeUsageReport(actor, { days = 30, forceGlobal = false } = {}) {
    const isAdminGlobal = forceGlobal || actor.role === "admin";
    const cacheKey = `${isAdminGlobal ? "G" : `U:${actor.name}`}:${days}`;
    const sig = getUsageSignature();
    const cached = usageReportCache.get(cacheKey);
    if (cached && cached.sig === sig && Date.now() - cached.ts < 30000) {
      return cached.report;
    }
    const costCfg = readCostConfig();
    const allMeta = readSessionMeta();
    const sids = listAllSessionIdsOnDisk();
    const parsedList = await Promise.all(
      sids.map(async (sid) => ({ sid, parsed: await readSessionLogParsed(sid) }))
    );

    const nowMs = Date.now();
    const tzNow = new Date(nowMs + 8 * 3600_000);
    const todayStr = tzNow.toISOString().slice(0, 10);
    const monthPrefix = todayStr.slice(0, 7);
    const cutoffDay = new Date(nowMs + 8 * 3600_000 - Math.max(1, days - 1) * 86400_000).toISOString().slice(0, 10);

    const totals = {
      todayCostCny: 0,
      monthCostCny: 0,
      totalCostCny: 0,
      savedCny: 0,
      inputTokens: 0,
      cacheReadTokens: 0,
      outputTokens: 0,
      totalTokens: 0,
      sessions: 0,
      steps: 0,
    };
    const dailyMap = {};
    const byUser = {};
    const byProject = {};
    const sessionRows = [];

    for (const { sid, parsed } of parsedList) {
      if (!parsed || !parsed.usage || parsed.usage.totalTokens === 0) continue;
      const meta = allMeta[sid] || {};
      const owner = meta.owner || "历史会话";
      if (!isAdminGlobal && meta.owner !== actor.name) continue;

      const u = parsed.usage;
      const { costCny, savedCny } = calcTokenCost(costCfg, u.model, u);
      let sTodayCost = 0;
      let sMonthCost = 0;

      for (const [day, db] of Object.entries(u.daily || {})) {
        const dc = calcTokenCost(costCfg, u.model, db);
        if (day === todayStr) sTodayCost += dc.costCny;
        if (day.startsWith(monthPrefix)) sMonthCost += dc.costCny;
        if (day >= cutoffDay) {
          const dm = dailyMap[day] || (dailyMap[day] = { day, costCny: 0, totalTokens: 0, steps: 0 });
          dm.costCny += dc.costCny;
          dm.totalTokens += db.totalTokens;
          dm.steps += db.steps;
        }
      }

      totals.todayCostCny += sTodayCost;
      totals.monthCostCny += sMonthCost;
      totals.totalCostCny += costCny;
      totals.savedCny += savedCny;
      totals.inputTokens += u.inputTokens;
      totals.cacheReadTokens += u.cacheReadTokens;
      totals.outputTokens += u.outputTokens;
      totals.totalTokens += u.totalTokens;
      totals.sessions++;
      totals.steps += u.steps;

      const ur = byUser[owner] || (byUser[owner] = {
        user: owner,
        sessions: 0,
        inputTokens: 0,
        cacheReadTokens: 0,
        outputTokens: 0,
        totalTokens: 0,
        todayCostCny: 0,
        monthCostCny: 0,
        totalCostCny: 0,
      });
      ur.sessions++;
      ur.inputTokens += u.inputTokens;
      ur.cacheReadTokens += u.cacheReadTokens;
      ur.outputTokens += u.outputTokens;
      ur.totalTokens += u.totalTokens;
      ur.todayCostCny += sTodayCost;
      ur.monthCostCny += sMonthCost;
      ur.totalCostCny += costCny;

      const pid = meta.projectId || "unassigned";
      const pr = byProject[pid] || (byProject[pid] = { projectId: pid, sessions: 0, totalTokens: 0, totalCostCny: 0 });
      pr.sessions++;
      pr.totalTokens += u.totalTokens;
      pr.totalCostCny += costCny;

      sessionRows.push({
        sessionId: sid,
        title: meta.title || `会话 ${sid.replace(/^session-/, "").slice(0, 8)}`,
        owner,
        projectId: pid,
        model: u.model,
        turns: u.turns,
        steps: u.steps,
        inputTokens: u.inputTokens,
        cacheReadTokens: u.cacheReadTokens,
        outputTokens: u.outputTokens,
        totalTokens: u.totalTokens,
        cacheHitRate: u.cacheHitRate,
        costCny,
        lastTs: u.lastTs,
      });
    }

    const promptDenom = totals.inputTokens + totals.cacheReadTokens;
    totals.cacheHitRate = promptDenom > 0 ? totals.cacheReadTokens / promptDenom : 0;

    const dailySeries = Object.values(dailyMap).sort((a, b) => a.day.localeCompare(b.day));
    const userRows = Object.values(byUser)
      .map((u) => ({
        ...u,
        cacheHitRate: u.inputTokens + u.cacheReadTokens > 0 ? u.cacheReadTokens / (u.inputTokens + u.cacheReadTokens) : 0,
      }))
      .sort((a, b) => b.totalCostCny - a.totalCostCny);
    const projectRows = Object.values(byProject).sort((a, b) => b.totalCostCny - a.totalCostCny);
    sessionRows.sort((a, b) => (b.lastTs || 0) - (a.lastTs || 0));

    const myTodayCost = byUser[actor.name]?.todayCostCny || 0;
    const myDailyLimit = Number(costCfg.perUserLimits?.[actor.name] ?? costCfg.dailyUserLimitCny ?? 0);

    const report = {
      scope: isAdminGlobal ? "global" : "personal",
      todayStr,
      monthPrefix,
      totals,
      daily: dailySeries,
      byUser: isAdminGlobal ? userRows : userRows.filter((u) => u.user === actor.name),
      byProject: projectRows,
      sessions: sessionRows.slice(0, 40),
      budget: {
        monthlyBudgetCny: Number(costCfg.monthlyBudgetCny || 0),
        dailyUserLimitCny: Number(costCfg.dailyUserLimitCny || 0),
        myDailyLimitCny: myDailyLimit,
        myTodayCostCny: myTodayCost,
        warnRatio: Number(costCfg.warnRatio || 0.8),
        enforceHardLimit: Boolean(costCfg.enforceHardLimit),
      },
      pricing: costCfg.pricing,
    };
    if (usageReportCache.size > 32) usageReportCache.clear();
    usageReportCache.set(cacheKey, { sig, ts: Date.now(), report });
    return report;
  }

  function makeSmartFallbackTitle(userText, attachments) {
    const raw = String(userText || "")
      .replace(/^\[\[GEORISK_PROJECT:[^\]]+\]\]\s*/g, "")
      .replace(/\[\[GEORISK_ATTS:\[[\s\S]*?\]\]\]\s*/g, "")
      .replace(/\n?\[\[GEORISK_ATT_CTX_START\]\][\s\S]*?\[\[GEORISK_ATT_CTX_END\]\]\s*/g, "")
      .replace(/\s+/g, " ")
      .trim();
    if (!raw || /^请分析我上传的附件[。！!]?$/.test(raw)) {
      const firstAtt = Array.isArray(attachments) && attachments[0];
      const fn = String(firstAtt?.filename || "").trim();
      if (fn) {
        const stem = fn.replace(/\.[^.]{1,8}$/, "");
        return (stem.length >= 2 ? stem : fn).slice(0, 20);
      }
      return "新对话";
    }
    let s = raw
      .replace(/^(?:请问|麻烦你?|请你?|帮我|帮忙|给我|可以直接|直接|能否|试着)+/g, "")
      .replace(/^(?:给我|帮我|直接|简要|简单|快速)?(?:做一个|做个|生成一份|生成一个|列出|查询|检索|基于|针对)/g, "")
      .replace(/^[，,：:、\s]+/, "")
      .trim();
    if (s.length < 4) s = raw;
    // Prefer cutting cleanly at first sentence/clause boundary if long
    const maxLen = 20;
    if (s.length > maxLen) {
      const punctCut = s.slice(0, maxLen + 2).search(/[，,。！？；;：:]/);
      if (punctCut >= 6 && punctCut <= maxLen) {
        s = s.slice(0, punctCut);
      } else {
        let cut = s.slice(0, maxLen);
        // Avoid slicing an ASCII token (like T/CAGHP or DZ_T_0261) mid-word
        if (/[A-Za-z0-9/_-]$/.test(cut) && /^[A-Za-z0-9/_-]/.test(s.slice(maxLen))) {
          const trimmed = cut.replace(/[A-Za-z0-9/_-]+$/, "").trim();
          if (trimmed.length >= 5) cut = trimmed;
        }
        s = cut;
      }
    }
    // Balance dangling opening quotes/brackets
    if ((s.match(/《/g) || []).length > (s.match(/》/g) || []).length) s = s.replace(/《[^》]*$/, (m) => m.slice(1));
    s = s.replace(/[，,。、：:；;！？!?\-_\s]+$/, "").trim();
    return s || raw.slice(0, 18);
  }

  function sanitizeAiTitle(raw) {
    let t = String(raw || "")
      .replace(/[\r\n]+/g, " ")
      .replace(/^["'“”‘’《》【】\[\]\s*#-]+/, "")
      .replace(/["'“”‘’《》【】\[\]\s。，,！？!?.：:；;]+$/, "")
      .replace(/\s+/g, " ")
      .trim();
    if (t.length > 26) t = t.slice(0, 26).replace(/[，,。、：:\s]+$/, "").trim();
    return t;
  }

  async function generateAiSessionTitle({ userText = "", assistantText = "", attachments = [] }) {
    const fallback = makeSmartFallbackTitle(userText, attachments);
    const apiKey = String(process.env.DEEPSEEK_API_KEY || "").trim();
    if (!apiKey) return { title: fallback, source: "fallback" };
    const cleanUser = String(userText || "")
      .replace(/^\[\[GEORISK_PROJECT:[^\]]+\]\]\s*/g, "")
      .replace(/\[\[GEORISK_ATTS:\[[\s\S]*?\]\]\]\s*/g, "")
      .replace(/\n?\[\[GEORISK_ATT_CTX_START\]\][\s\S]*?\[\[GEORISK_ATT_CTX_END\]\]\s*/g, "")
      .trim()
      .slice(0, 400);
    const cleanAsst = String(assistantText || "")
      .replace(/```georisk-ui[\s\S]*?```/gi, "[交互卡片]")
      .replace(/\s+/g, " ")
      .trim()
      .slice(0, 500);
    const attNames = Array.isArray(attachments) ? attachments.map((a) => a?.filename).filter(Boolean).slice(0, 3) : [];
    if (!cleanUser && !cleanAsst && !attNames.length) return { title: fallback, source: "fallback" };

    const baseUrl = String(process.env.DEEPSEEK_BASE_URL || "https://api.deepseek.com").replace(/\/+$/, "");
    const endpoint = baseUrl.endsWith("/v1") ? `${baseUrl}/chat/completions` : `${baseUrl}/chat/completions`;
    const ctrl = new AbortController();
    const timer = setTimeout(() => ctrl.abort(), 8000);
    try {
      const resp = await fetch(endpoint, {
        method: "POST",
        headers: {
          "Content-Type": "application/json",
          Authorization: `Bearer ${apiKey}`,
        },
        body: JSON.stringify({
          model: "deepseek-chat",
          temperature: 0.2,
          max_tokens: 32,
          messages: [
            {
              role: "system",
              content:
                "你是专业地质灾害平台 GeoRisk 的对话标题提炼器。请根据用户提问与助手回复，提炼一个简洁、准确、易扫读的中文短标题（6～16字）。要求：1) 保留关键专有名词（如 T/CAGHP、DZ/T 0261、InSAR、秭归等）；2) 去掉“请/帮我/给我/如何”等冗余口语；3) 严禁引号、书名号外框或句末标点；4) 只输出标题本身，不要任何解释。",
            },
            {
              role: "user",
              content: [
                attNames.length ? `附件：${attNames.join("、")}` : "",
                cleanUser ? `用户提问：${cleanUser}` : "",
                cleanAsst ? `助手回复摘要：${cleanAsst}` : "",
              ].filter(Boolean).join("\n"),
            },
          ],
        }),
        signal: ctrl.signal,
      });
      if (!resp.ok) return { title: fallback, source: "fallback" };
      const data = await resp.json();
      const rawTitle = data?.choices?.[0]?.message?.content || "";
      const title = sanitizeAiTitle(rawTitle);
      if (title.length >= 2) return { title, source: "ai" };
      return { title: fallback, source: "fallback" };
    } catch {
      return { title: fallback, source: "fallback" };
    } finally {
      clearTimeout(timer);
    }
  }

  function readSessionMeta() {
    try {
      if (!fs.existsSync(sessionMetaPath)) return {};
      const st = fs.statSync(sessionMetaPath);
      const stamp = `${st.mtimeMs}:${st.size}`;
      if (sessionMetaCache.stamp === stamp) return { ...sessionMetaCache.data };
      const parsed = JSON.parse(fs.readFileSync(sessionMetaPath, "utf-8"));
      const clean = parsed && typeof parsed === "object" ? parsed : {};
      sessionMetaCache = { stamp, data: clean };
      return { ...clean };
    } catch {
      return {};
    }
  }

  function writeSessionMeta(meta) {
    try {
      fs.mkdirSync(path.dirname(sessionMetaPath), { recursive: true });
      const tmp = `${sessionMetaPath}.tmp`;
      fs.writeFileSync(tmp, JSON.stringify(meta, null, 2), { encoding: "utf-8", mode: 0o600 });
      fs.renameSync(tmp, sessionMetaPath);
      sessionMetaCache = { stamp: "", data: {} };
    } catch {
      // ignore non-critical metadata write failure
    }
  }

  let sessionListCache = { ts: 0, list: null, inflight: null };
  function invalidateSessionListCache() {
    sessionListCache = { ts: 0, list: null, inflight: null };
  }
  // IMPORTANT: Never tie a shared server-side cache promise to a single caller's AbortSignal,
  // otherwise a page refresh cancelling request #1 poisons request #2 with AbortError.
  async function listSessionsCached() {
    const now = Date.now();
    if (sessionListCache.list && now - sessionListCache.ts < 5000) {
      return sessionListCache.list;
    }
    if (sessionListCache.inflight) return sessionListCache.inflight;
    const runOnce = () => {
      const intAc = new AbortController();
      const timer = setTimeout(() => intAc.abort(), 12000);
      return ctx.sessionController.list({}, intAc.signal).finally(() => clearTimeout(timer));
    };
    const p = (async () => {
      try {
        const res = await runOnce();
        sessionListCache = { ts: Date.now(), list: res, inflight: null };
        return res;
      } catch (firstErr) {
        await new Promise((r) => setTimeout(r, 120));
        try {
          const res = await runOnce();
          sessionListCache = { ts: Date.now(), list: res, inflight: null };
          return res;
        } catch (err) {
          sessionListCache.inflight = null;
          throw err || firstErr;
        }
      }
    })();
    sessionListCache.inflight = p;
    return p;
  }

  let modelCatalogCache = { ts: 0, data: null, inflight: null };
  function invalidateModelCatalogCache() {
    modelCatalogCache = { ts: 0, data: null, inflight: null };
  }
  async function modelCatalogCached({ maxWaitMs = 0 } = {}) {
    const now = Date.now();
    if (modelCatalogCache.data && now - modelCatalogCache.ts < 60000) {
      return modelCatalogCache.data;
    }
    if (!modelCatalogCache.inflight) {
      modelCatalogCache.inflight = ctx.sessionController
        .modelCatalog()
        .then((res) => {
          modelCatalogCache = { ts: Date.now(), data: res, inflight: null };
          return res;
        })
        .catch(() => {
          modelCatalogCache.inflight = null;
          return modelCatalogCache.data || { routableProviders: process.env.DEEPSEEK_API_KEY ? ["deepseek-api-key"] : [] };
        });
    }
    const fallback = modelCatalogCache.data || {
      routableProviders: process.env.DEEPSEEK_API_KEY ? ["deepseek-api-key"] : [],
    };
    if (maxWaitMs > 0) {
      return Promise.race([
        modelCatalogCache.inflight,
        new Promise((resolve) => setTimeout(() => resolve(fallback), maxWaitMs)),
      ]);
    }
    return modelCatalogCache.inflight;
  }

  // 1. Register clean SPA entry routes for the GeoRisk-Agent Spatial Workbench
  //    (dsh-auth-gate wraps webServer.register, so every route stays 100% password-gated
  //     and supports deep-link ?next=... return after sign-in!)
  function serveWorkbenchShell(req, res) {
    const parsed = new URL(req.url || "/", "http://127.0.0.1");
    if (parsed.searchParams.has("token")) {
      parsed.searchParams.delete("token");
      const cleanLoc = parsed.pathname + (parsed.search ? parsed.search : "");
      res.writeHead(302, {
        Location: cleanLoc || "/",
        "Cache-Control": "no-store",
        "Referrer-Policy": "no-referrer",
      });
      res.end();
      return;
    }
    try {
      sendHtmlCached(req, res, WORKBENCH_HTML_PATH);
    } catch (err) {
      res.writeHead(500, { "Content-Type": "text/plain; charset=utf-8" });
      res.end(`Failed to load workbench.html: ${err.message}`);
    }
  }

  ctx.effect(() =>
    ctx.webServer.register({
      kind: "exact",
      path: "/",
      handler: serveWorkbenchShell,
    })
  );

  for (const spaPrefix of ["/p", "/chat", "/map", "/data", "/kb", "/artifacts", "/settings", "/cost"]) {
    ctx.effect(() =>
      ctx.webServer.register({
        kind: "prefix",
        path: spaPrefix,
        handler: serveWorkbenchShell,
      })
    );
  }

  // Legacy /deliverables -> /artifacts redirect
  ctx.effect(() =>
    ctx.webServer.register({
      kind: "prefix",
      path: "/deliverables",
      handler: (req, res) => {
        const parsed = new URL(req.url || "/deliverables", "http://127.0.0.1");
        const suffix = parsed.pathname.slice("/deliverables".length);
        const dest = `/artifacts${suffix}${parsed.search || ""}`;
        res.writeHead(302, { Location: dest, "Cache-Control": "no-store" });
        res.end();
      },
    })
  );

  // 2. Register /georisk/* routes (spatial API proxy + in-process DSH Harness bridge)
  ctx.effect(() =>
    ctx.webServer.register({
      kind: "prefix",
      path: "/georisk",
      handler: async (req, res) => {
        const parsed = new URL(req.url || "/georisk/map", "http://127.0.0.1");
        const pathname = parsed.pathname;

        // Legacy /georisk/ & /georisk/map redirects (preserve ?standalone=1 map fallback)
        if (pathname === "/georisk" || pathname === "/georisk/") {
          parsed.searchParams.delete("token");
          const dest = `/${parsed.search || ""}`;
          res.writeHead(302, { Location: dest, "Cache-Control": "no-store" });
          res.end();
          return;
        }
        if (pathname === "/georisk/map" || pathname === "/georisk/map/") {
          if (parsed.searchParams.get("standalone") === "1") {
            try {
              sendHtmlCached(req, res, MAP_HTML_PATH);
            } catch (err) {
              res.writeHead(500, { "Content-Type": "text/plain; charset=utf-8" });
              res.end(`Failed to load map: ${err.message}`);
            }
            return;
          }
          parsed.searchParams.delete("token");
          const dest = `/map${parsed.search || ""}`;
          res.writeHead(302, { Location: dest, "Cache-Control": "no-store" });
          res.end();
          return;
        }

        // Local bundled vendor static assets (marked, katex, jszip, docx-preview)
        if (pathname.startsWith("/georisk/vendor/")) {
          sendVendorFile(req, res, pathname.slice("/georisk/vendor/".length));
          return;
        }

        // Fast Server-Side Basemap Tile Proxy (Memory + Disk LRU Cache -> <2ms in China!)
        const tileMatch = pathname.match(/^\/georisk\/tiles\/(light|satellite|terrain|dark)\/(\d{1,2})\/(\d+)\/(\d+)\.(?:png|jpg|webp)$/);
        if (tileMatch && req.method === "GET") {
          const [, bm, zStr, xStr, yStr] = tileMatch;
          const z = Number(zStr), x = Number(xStr), y = Number(yStr);
          if (z < 0 || z > 19 || x < 0 || y < 0 || x >= (1 << z) || y >= (1 << z)) {
            res.writeHead(400); res.end(); return;
          }
          const entry = await fetchBasemapTileCached(bm, z, x, y);
          if (!entry) {
            res.writeHead(502, { "Cache-Control": "no-store" });
            res.end();
            return;
          }
          if (req.headers["if-none-match"] === entry.etag) {
            res.writeHead(304, { ETag: entry.etag, "Cache-Control": "public, max-age=2592000, immutable" });
            res.end();
            return;
          }
          res.writeHead(200, {
            "Content-Type": entry.ct,
            "Content-Length": entry.buf.length,
            ETag: entry.etag,
            "Cache-Control": "public, max-age=2592000, immutable",
          });
          res.end(entry.buf);
          return;
        }

        // Proxy Python georisk_core spatial & KB HTTP API with verified actor headers
        if (pathname.startsWith("/georisk/api/")) {
          const actor = await resolveActor(req);
          const upstreamPath = pathname.slice("/georisk".length) + (parsed.search || "");
          proxyToTileServer(req, res, tileHost, tilePort, upstreamPath, actor);
          return;
        }

        // In-process DSH Harness Session, Admin & Model Bridge
        if (pathname.startsWith("/georisk/dsh/")) {
          const sub = pathname.slice("/georisk/dsh".length);
          const ac = new AbortController();
          // IMPORTANT: In Node 18+, req emits 'close' as soon as POST body finishes reading.
          // Watch res 'close' before writableEnded so only genuine client disconnects abort.
          res.on("close", () => {
            if (!res.writableEnded) ac.abort();
          });

          try {
            const actor = await resolveActor(req, { bypassCache: sub.startsWith("/admin/") || sub === "/config" });
            if (!actor.authenticated || actor.disabled) {
              sendJson(res, 401, { error: "unauthorized", message: "请先登录" });
              return;
            }

            if (sub === "/bootstrap" && req.method === "GET") {
              const reqProj = (parsed.searchParams.get("project") || "").trim();
              const scopeParam = parsed.searchParams.get("scope");
              // Return scope=all by default for admins so client has both mine & team views in 1 RTT without a second /sessions call
              const scope = actor.role === "admin" && scopeParam !== "mine" ? "all" : "mine";
              const usagePromise = computeUsageReport(actor, { days: 30 }).catch(() => null);
              const [catalog, sessionsRes, usageRep, projectsData] = await Promise.all([
                modelCatalogCached({ maxWaitMs: 1200 }).catch(() => ({
                  routableProviders: process.env.DEEPSEEK_API_KEY ? ["deepseek-api-key"] : [],
                })),
                listSessionsCached()
                  .then((list) => ({ ok: true, list }))
                  .catch(() => ({ ok: false, list: null })),
                Promise.race([
                  usagePromise,
                  new Promise((resolve) => setTimeout(() => resolve(null), 800)),
                ]),
                fetchTileJson("/api/projects", actor),
              ]);
              const allMeta = readSessionMeta();
              const sessionsOk = Boolean(sessionsRes && sessionsRes.ok && sessionsRes.list);
              const rawItems = sessionsOk ? (sessionsRes.list.sessions || sessionsRes.list.items || []) : [];
              const filteredSessions = sessionsOk
                ? rawItems.filter((item) => {
                    const sid = item.sessionId || item.id;
                    const m = allMeta[sid] || {};
                    if (m.hidden) return false;
                    if (scope === "all") return true;
                    if (m.owner) return m.owner === actor.name;
                    return actor.role === "admin";
                  })
                : [];
              const visibleMeta = {};
              if (sessionsOk) {
                for (const item of filteredSessions) {
                  const sid = item.sessionId || item.id;
                  if (allMeta[sid]) visibleMeta[sid] = allMeta[sid];
                }
              }
              const projectsOk = Boolean(projectsData && Array.isArray(projectsData.projects));
              const plist = projectsOk ? projectsData.projects : [];
              let activePid = "";
              if (plist.length) {
                const matched = reqProj
                  ? plist.find((p) => p.project_id === reqProj || (p.slug && p.slug.toLowerCase() === reqProj.toLowerCase()))
                  : null;
                if (matched) activePid = matched.project_id;
                else if (projectsData.active_project && plist.some((p) => p.project_id === projectsData.active_project)) activePid = projectsData.active_project;
                else activePid = plist[0].project_id;
              }
              let layers = null, reportStatus = null, kbDocs = null, kbLibraries = null, deliverables = null, eventsData = null;
              if (activePid) {
                const enc = encodeURIComponent(activePid);
                [layers, reportStatus, kbDocs, kbLibraries, deliverables, eventsData] = await Promise.all([
                  fetchTileJson(`/api/projects/${enc}/layers`, actor),
                  fetchTileJson(`/api/projects/${enc}/report-status`, actor),
                  fetchTileJson(`/api/kb/documents?project_id=${enc}`, actor),
                  fetchTileJson(`/api/kb/libraries?project_id=${enc}`, actor),
                  fetchTileJson(`/api/projects/${enc}/artifacts?page=1&page_size=20&sort=updated_desc`, actor),
                  fetchTileJson(`/api/projects/${enc}/events?since=0`, actor),
                ]);
              } else {
                [kbDocs, kbLibraries] = await Promise.all([
                  fetchTileJson("/api/kb/documents", actor),
                  fetchTileJson("/api/kb/libraries", actor),
                ]);
              }
              const evList = (eventsData && eventsData.events) || [];
              sendJson(res, 200, {
                actor: {
                  name: actor.name,
                  role: actor.role,
                  isSysAdmin: actor.role === "admin",
                },
                models: {
                  catalog,
                  hasDeepSeekKey: Boolean(process.env.DEEPSEEK_API_KEY),
                  hasVlmKey: Boolean(process.env.GEORISK_VLM_API_KEY && process.env.GEORISK_VLM_BASE_URL),
                  vlmModel: process.env.GEORISK_VLM_MODEL || "qwen-vl-max",
                  canEditConfig: actor.role === "admin",
                },
                projectsOk,
                projects: projectsOk ? projectsData : null,
                activeProjectId: activePid,
                layers,
                reportStatus,
                kbDocs: (kbDocs && kbDocs.documents) || [],
                kbLibraries: (kbLibraries && kbLibraries.libraries) || [],
                deliverables: deliverables || { items: [], total: 0, page: 1, page_size: 20, total_pages: 1, authors: [] },
                lastEventSeq: evList.length ? evList[evList.length - 1].seq : 0,
                sessionsOk,
                sessions: sessionsOk
                  ? {
                      sessions: filteredSessions,
                      items: filteredSessions,
                      meta: visibleMeta,
                      scope,
                    }
                  : null,
                usageSummary: usageRep ? {
                  monthCostCny: Number(usageRep.totals?.monthCostCny || 0),
                  todayCostCny: Number(usageRep.totals?.todayCostCny || 0),
                } : null,
              }, req);
              return;
            }

            if (sub === "/models" && req.method === "GET") {
              const catalog = await modelCatalogCached();
              sendJson(res, 200, {
                catalog,
                hasDeepSeekKey: Boolean(process.env.DEEPSEEK_API_KEY),
                hasVlmKey: Boolean(process.env.GEORISK_VLM_API_KEY && process.env.GEORISK_VLM_BASE_URL),
                vlmModel: process.env.GEORISK_VLM_MODEL || "qwen-vl-max",
                canEditConfig: actor.role === "admin",
              });
              return;
            }

            if (sub === "/config" && req.method === "POST") {
              if (actor.role !== "admin") {
                sendJson(res, 403, { error: "forbidden", message: "仅管理员可修改全局模型与视觉配置" });
                return;
              }
              const body = await readBodyJson(req);
              const envUpdates = {};
              const creds = ctx.get?.("credentials");

              if (typeof body.deepseekApiKey === "string" && body.deepseekApiKey.trim()) {
                const key = body.deepseekApiKey.trim();
                process.env.DEEPSEEK_API_KEY = key;
                envUpdates.DEEPSEEK_API_KEY = key;
                if (creds && typeof creds.set === "function") {
                  try {
                    await creds.set("DEEPSEEK_API_KEY", key);
                  } catch {
                    // fallback to .env + process.env
                  }
                }
              }
              if (typeof body.vlmApiKey === "string" && body.vlmApiKey.trim()) {
                process.env.GEORISK_VLM_API_KEY = body.vlmApiKey.trim();
                envUpdates.GEORISK_VLM_API_KEY = body.vlmApiKey.trim();
              }
              if (typeof body.vlmBaseUrl === "string" && body.vlmBaseUrl.trim()) {
                process.env.GEORISK_VLM_BASE_URL = body.vlmBaseUrl.trim();
                envUpdates.GEORISK_VLM_BASE_URL = body.vlmBaseUrl.trim();
              }
              if (typeof body.vlmModel === "string" && body.vlmModel.trim()) {
                process.env.GEORISK_VLM_MODEL = body.vlmModel.trim();
                envUpdates.GEORISK_VLM_MODEL = body.vlmModel.trim();
              }
              if (Object.keys(envUpdates).length > 0) {
                upsertEnvFile(path.join(repoRoot, ".env"), envUpdates);
              }
              invalidateModelCatalogCache();
              const catalog = await modelCatalogCached();
              sendJson(res, 200, {
                ok: true,
                routableProviders: catalog.routableProviders || [],
                hasDeepSeekKey: Boolean(process.env.DEEPSEEK_API_KEY),
                hasVlmKey: Boolean(process.env.GEORISK_VLM_API_KEY && process.env.GEORISK_VLM_BASE_URL),
              });
              return;
            }

            // ===== COST TELEMETRY, BUDGETS & CSV EXPORT =====
            if (sub === "/usage" && req.method === "GET") {
              const days = Math.min(365, Math.max(1, Number(parsed.searchParams.get("days") || 30)));
              const report = await computeUsageReport(actor, { days });
              sendJson(res, 200, report, req);
              return;
            }

            if (sub === "/usage/export.csv" && req.method === "GET") {
              const days = Math.min(365, Math.max(1, Number(parsed.searchParams.get("days") || 30)));
              const report = await computeUsageReport(actor, { days });
              const escCsv = (v) => `"${String(v ?? "").replace(/"/g, '""')}"`;
              const header = ["会话ID", "对话标题", "成员账号", "研究区", "模型", "步数", "输入Tokens", "缓存命中Tokens", "输出Tokens", "总Tokens", "缓存命中率", "费用(CNY)", "最近活跃"];
              const lines = [header.map(escCsv).join(",")];
              for (const s of report.sessions || []) {
                lines.push([
                  s.sessionId,
                  s.title,
                  s.owner,
                  s.projectId,
                  s.model,
                  s.steps,
                  s.inputTokens,
                  s.cacheReadTokens,
                  s.outputTokens,
                  s.totalTokens,
                  `${(s.cacheHitRate * 100).toFixed(1)}%`,
                  s.costCny.toFixed(4),
                  s.lastTs ? new Date(s.lastTs).toISOString() : "",
                ].map(escCsv).join(","));
              }
              const csvBuf = Buffer.from("\uFEFF" + lines.join("\n"), "utf-8");
              res.writeHead(200, {
                "Content-Type": "text/csv; charset=utf-8",
                "Content-Disposition": `attachment; filename="georisk-cost-${report.todayStr}.csv"`,
                "Cache-Control": "no-store",
                "Content-Length": String(csvBuf.length),
              });
              res.end(csvBuf);
              return;
            }

            if (sub === "/admin/cost-config" && req.method === "GET") {
              if (actor.role !== "admin") {
                sendJson(res, 403, { error: "forbidden", message: "仅管理员可查看预算与单价配置" });
                return;
              }
              sendJson(res, 200, readCostConfig(), req);
              return;
            }

            if (sub === "/admin/cost-config" && req.method === "POST") {
              if (actor.role !== "admin") {
                sendJson(res, 403, { error: "forbidden", message: "仅管理员可修改预算与单价配置" });
                return;
              }
              const body = await readBodyJson(req);
              const cur = readCostConfig();
              const next = {
                ...cur,
                ...(body.monthlyBudgetCny !== undefined ? { monthlyBudgetCny: Math.max(0, Number(body.monthlyBudgetCny) || 0) } : {}),
                ...(body.dailyUserLimitCny !== undefined ? { dailyUserLimitCny: Math.max(0, Number(body.dailyUserLimitCny) || 0) } : {}),
                ...(body.warnRatio !== undefined ? { warnRatio: Math.min(0.99, Math.max(0.1, Number(body.warnRatio) || 0.8)) } : {}),
                ...(typeof body.enforceHardLimit === "boolean" ? { enforceHardLimit: body.enforceHardLimit } : {}),
              };
              if (body.pricing && typeof body.pricing === "object") {
                next.pricing = { ...cur.pricing };
                for (const [k, v] of Object.entries(body.pricing)) {
                  if (v && typeof v === "object") {
                    next.pricing[k] = {
                      inputPerM: Math.max(0, Number(v.inputPerM) || 0),
                      cacheReadPerM: Math.max(0, Number(v.cacheReadPerM) || 0),
                      outputPerM: Math.max(0, Number(v.outputPerM) || 0),
                    };
                  }
                }
              }
              writeCostConfig(next);
              sendJson(res, 200, { ok: true, config: next }, req);
              return;
            }

            // ===== ACTIVE USER DIRECTORY (for project owners to assign team members; non-secret only) =====
            if (sub === "/users/directory" && req.method === "GET") {
              try {
                const yamlPath = path.join(dshHome, "auth", "users.yaml");
                const users = [];
                if (fs.existsSync(yamlPath)) {
                  const text = fs.readFileSync(yamlPath, "utf-8");
                  let cur = null;
                  for (const rawLine of text.split(/\r?\n/)) {
                    const line = rawLine.replace(/\s+#.*$/, "");
                    const mName = line.match(/^\s*-\s*name\s*:\s*["']?([^"'\s]+)["']?/);
                    const mKey = !mName && line.match(/^\s{2}([A-Za-z0-9][A-Za-z0-9._-]{1,31})\s*:\s*$/);
                    if (mName) {
                      if (cur && cur.name && !cur.disabled) users.push({ username: cur.name, role: cur.role });
                      cur = { name: mName[1], role: "member", disabled: false };
                    } else if (mKey) {
                      if (cur && cur.name && !cur.disabled) users.push({ username: cur.name, role: cur.role });
                      cur = { name: mKey[1], role: "member", disabled: false };
                    } else if (cur) {
                      const mRole = line.match(/^\s*role\s*:\s*["']?([A-Za-z0-9_-]+)["']?/);
                      const mDis = line.match(/^\s*disabled\s*:\s*(true|false)/i);
                      if (mRole) cur.role = mRole[1].toLowerCase() === "admin" ? "sys_admin" : "member";
                      if (mDis) cur.disabled = mDis[1].toLowerCase() === "true";
                    }
                  }
                  if (cur && cur.name && !cur.disabled) users.push({ username: cur.name, role: cur.role });
                }
                if (!users.some((u) => u.username === actor.name) && actor.name) {
                  users.push({ username: actor.name, role: actor.role === "admin" ? "sys_admin" : "member" });
                }
                sendJson(res, 200, { users });
              } catch (err) {
                sendJson(res, 200, { users: actor.name ? [{ username: actor.name, role: actor.role === "admin" ? "sys_admin" : "member" }] : [] });
              }
              return;
            }

            // ===== ADMIN USER MANAGEMENT (admin-only, backed by official dsh-auth-gate) =====
            if (sub === "/admin/users" && req.method === "GET") {
              if (actor.role !== "admin") {
                sendJson(res, 403, { error: "forbidden", message: "仅管理员可查看用户列表" });
                return;
              }
              const upstream = await fetchLocalAuthEndpoint(req, "/auth/users");
              sendJson(res, upstream.status, upstream.data);
              return;
            }

            if (sub === "/admin/users" && req.method === "POST") {
              if (actor.role !== "admin") {
                sendJson(res, 403, { error: "forbidden", message: "仅管理员可创建用户" });
                return;
              }
              const body = await readBodyJson(req);
              const username = String(body.username || "").trim();
              const password = String(body.password || "");
              const role = body.role === "admin" ? "admin" : "user";
              if (!/^[A-Za-z0-9][A-Za-z0-9._-]{1,31}$/.test(username)) {
                sendJson(res, 400, { error: "invalid_username", message: "账号仅允许字母/数字/._-，长度 2~32 位" });
                return;
              }
              if (password.length < 14) {
                sendJson(res, 400, { error: "weak_password", message: "密码需至少 14 位，并包含大写、小写、数字与符号" });
                return;
              }
              try {
                const args = ["user", "add", username, "--password-stdin"];
                if (role === "admin") args.push("--admin");
                await runManageUsers(args, `${password}\n`);
                actorCache.clear();
                sendJson(res, 200, { ok: true, username, role });
              } catch (err) {
                sendJson(res, 400, { error: "create_user_failed", message: err.message });
              }
              return;
            }

            const roleMatch = sub.match(/^\/admin\/users\/([^/]+)\/role$/);
            if (roleMatch && req.method === "POST") {
              if (actor.role !== "admin") {
                sendJson(res, 403, { error: "forbidden", message: "仅管理员可调整角色" });
                return;
              }
              const target = decodeURIComponent(roleMatch[1]);
              const body = await readBodyJson(req);
              const nextRole = body.role === "admin" ? "admin" : "user";
              if (target === actor.name && nextRole !== "admin") {
                sendJson(res, 400, { error: "self_demote_blocked", message: "不能撤销当前登录管理员自身的权限" });
                return;
              }
              try {
                await runManageUsers(["user", "role", target, nextRole]);
                actorCache.clear();
                sendJson(res, 200, { ok: true, username: target, role: nextRole });
              } catch (err) {
                sendJson(res, 400, { error: "role_update_failed", message: err.message });
              }
              return;
            }

            const statusMatch = sub.match(/^\/admin\/users\/([^/]+)\/status$/);
            if (statusMatch && req.method === "POST") {
              if (actor.role !== "admin") {
                sendJson(res, 403, { error: "forbidden", message: "仅管理员可启停账号" });
                return;
              }
              const target = decodeURIComponent(statusMatch[1]);
              const body = await readBodyJson(req);
              const disabled = Boolean(body.disabled);
              if (target === actor.name && disabled) {
                sendJson(res, 400, { error: "self_disable_blocked", message: "不能禁用当前正在使用的管理员账号" });
                return;
              }
              try {
                await runManageUsers(["user", disabled ? "disable" : "enable", target]);
                actorCache.clear();
                sendJson(res, 200, { ok: true, username: target, disabled });
              } catch (err) {
                sendJson(res, 400, { error: "status_update_failed", message: err.message });
              }
              return;
            }

            const pwdMatch = sub.match(/^\/admin\/users\/([^/]+)\/password$/);
            if (pwdMatch && req.method === "POST") {
              if (actor.role !== "admin") {
                sendJson(res, 403, { error: "forbidden", message: "仅管理员可重置他人密码" });
                return;
              }
              const target = decodeURIComponent(pwdMatch[1]);
              const body = await readBodyJson(req);
              const password = String(body.password || "");
              if (target === actor.name) {
                sendJson(res, 400, { error: "use_self_password", message: "修改本人密码请使用左下角「修改登录密码」" });
                return;
              }
              if (password.length < 14) {
                sendJson(res, 400, { error: "weak_password", message: "新密码需至少 14 位，并包含大写、小写、数字与符号" });
                return;
              }
              try {
                await runManageUsers(["user", "passwd", target, "--password-stdin"], `${password}\n`);
                actorCache.clear();
                sendJson(res, 200, { ok: true, username: target });
              } catch (err) {
                sendJson(res, 400, { error: "reset_password_failed", message: err.message });
              }
              return;
            }

            if (sub === "/session-meta" && req.method === "GET") {
              const all = readSessionMeta();
              const visible = {};
              for (const [sid, entry] of Object.entries(all)) {
                if (actor.role === "admin" || entry.owner === actor.name) visible[sid] = entry;
              }
              sendJson(res, 200, { meta: visible });
              return;
            }

            if (sub === "/session-meta" && req.method === "POST") {
              const body = await readBodyJson(req);
              const sid = String(body.sessionId || "").trim();
              if (!sid) {
                sendJson(res, 400, { error: "missing_session_id" });
                return;
              }
              const all = readSessionMeta();
              const prev = all[sid] || {};
              if (prev.owner && prev.owner !== actor.name && actor.role !== "admin") {
                sendJson(res, 403, { error: "forbidden", message: "无权修改其他成员的会话" });
                return;
              }
              const shouldTouch = body.touch === true || !prev.updatedAt;
              let nextProjectId = prev.projectId;
              if (typeof body.projectId === "string" && body.projectId.trim()) {
                const incomingPid = body.projectId.trim();
                // Prevent a pre-bootstrap URL slug (e.g. "zigui") from overwriting a canonical project ID ("proj_...")
                const prevIsCanonical = typeof prev.projectId === "string" && prev.projectId.startsWith("proj_");
                const incomingIsCanonical = incomingPid.startsWith("proj_");
                if (!prevIsCanonical || incomingIsCanonical) {
                  nextProjectId = incomingPid;
                }
              }
              all[sid] = {
                ...prev,
                owner: prev.owner || actor.name,
                ...(typeof body.title === "string" ? { title: body.title.trim().slice(0, 80) } : {}),
                ...(typeof body.titleLocked === "boolean" ? { titleLocked: body.titleLocked } : {}),
                ...(typeof body.titleSource === "string" ? { titleSource: body.titleSource } : {}),
                ...(nextProjectId ? { projectId: nextProjectId } : {}),
                ...(typeof body.dot === "string" ? { dot: body.dot } : {}),
                ...(body.lastPanel !== undefined ? { lastPanel: body.lastPanel } : {}),
                ...(body.lastDocId !== undefined ? { lastDocId: body.lastDocId } : {}),
                ...(body.lastArtifactId !== undefined ? { lastArtifactId: body.lastArtifactId } : {}),
                ...(typeof body.hidden === "boolean" ? { hidden: body.hidden } : {}),
                updatedAt: shouldTouch ? Date.now() : prev.updatedAt,
              };
              writeSessionMeta(all);
              if (shouldTouch || typeof body.hidden === "boolean") invalidateSessionListCache();
              sendJson(res, 200, { ok: true, entry: all[sid] });
              return;
            }

            const autoTitleMatch = sub.match(/^\/sessions\/([^/]+)\/auto-title$/);
            if (autoTitleMatch && req.method === "POST") {
              const sid = decodeURIComponent(autoTitleMatch[1]);
              const all = readSessionMeta();
              const prev = all[sid] || {};
              if (prev.owner && prev.owner !== actor.name && actor.role !== "admin") {
                sendJson(res, 403, { error: "forbidden", message: "无权修改其他成员的会话" });
                return;
              }
              const body = await readBodyJson(req);
              const force = Boolean(body.force);
              if (prev.titleLocked && !force) {
                sendJson(res, 200, { ok: true, skipped: "locked", title: prev.title || "", source: prev.titleSource || "user" });
                return;
              }
              let userText = typeof body.userText === "string" ? body.userText : "";
              let assistantText = typeof body.assistantText === "string" ? body.assistantText : "";
              const attachments = Array.isArray(body.attachments) ? body.attachments : [];

              // When regenerating title from sidebar on an existing session, inspect first turn from session events
              if (!userText && !assistantText) {
                try {
                  const evRes = await ctx.sessionController.getEvents({ sessionId: sid, limit: 40 }, ac.signal);
                  const evs = evRes?.events || evRes?.items || [];
                  const pickText = (c) => (typeof c === "string" ? c : Array.isArray(c) ? c.map((b) => (typeof b === "string" ? b : (b?.type === "text" ? (b.text || "") : ""))).join("") : "");
                  for (const ev of evs) {
                    const ed = ev.data || ev;
                    if (!userText && (ev.type === "user/message" || ev.type === "prompt/received" || (ev.type === "turn/start" && ed.content))) {
                      if (ed.synthetic || ed.internal || ed.source === "system") continue;
                      const t = pickText(ed.content || ed.message?.content || ed.text).trim();
                      if (t && !/^Current runtime context\./i.test(t)) userText = t;
                    } else if (!assistantText && ev.type === "assistant/message") {
                      const t = pickText(ed.content || ed.message?.content).trim();
                      if (t) assistantText = t;
                    }
                    if (userText && assistantText) break;
                  }
                } catch {}
              }
              if (!userText && !assistantText && prev.title) userText = prev.title;

              const gen = await generateAiSessionTitle({ userText, assistantText, attachments });
              const freshAll = readSessionMeta();
              const freshPrev = freshAll[sid] || prev;
              if (freshPrev.titleLocked && !force) {
                sendJson(res, 200, { ok: true, skipped: "locked", title: freshPrev.title || "", source: freshPrev.titleSource || "user" });
                return;
              }
              freshAll[sid] = {
                ...freshPrev,
                owner: freshPrev.owner || actor.name,
                title: gen.title,
                titleSource: gen.source,
                titleLocked: false,
                updatedAt: freshPrev.updatedAt || Date.now(),
              };
              writeSessionMeta(freshAll);
              sendJson(res, 200, { ok: true, title: gen.title, source: gen.source, entry: freshAll[sid] });
              return;
            }

            if (sub === "/sessions" && req.method === "GET") {
              const scope = parsed.searchParams.get("scope") === "all" && actor.role === "admin" ? "all" : "mine";
              const projectFilter = (parsed.searchParams.get("projectId") || "").trim();
              const list = await listSessionsCached();
              const allMeta = readSessionMeta();
              const rawItems = list.sessions || list.items || [];
              const filtered = rawItems.filter((item) => {
                const sid = item.sessionId || item.id;
                const m = allMeta[sid] || {};
                if (m.hidden) return false;
                if (projectFilter && m.projectId && m.projectId !== projectFilter) return false;
                if (scope === "all") return true;
                if (m.owner) return m.owner === actor.name;
                // Legacy unowned sessions stay visible only to admin
                return actor.role === "admin";
              });
              const visibleMeta = {};
              for (const item of filtered) {
                const sid = item.sessionId || item.id;
                if (allMeta[sid]) visibleMeta[sid] = allMeta[sid];
              }
              sendJson(res, 200, {
                ...list,
                sessions: filtered,
                items: filtered,
                meta: visibleMeta,
                scope,
                actor: { name: actor.name, role: actor.role },
              }, req);
              return;
            }

            const historyMatch = sub.match(/^\/sessions\/([^/]+)\/history$/);
            if (historyMatch && req.method === "GET") {
              const sessionId = decodeURIComponent(historyMatch[1]);
              const allMeta = readSessionMeta();
              if (!canAccessSession(actor, sessionId, allMeta)) {
                sendJson(res, 403, { error: "forbidden", message: "无权查看该会话" });
                return;
              }
              const parsedLog = await readSessionLogParsed(sessionId);
              if (parsedLog !== null) {
                const costCfg = readCostConfig();
                const { costCny, savedCny } = calcTokenCost(costCfg, parsedLog.usage.model, parsedLog.usage);
                sendJson(res, 200, {
                  sessionId,
                  events: parsedLog.events,
                  usage: { ...parsedLog.usage, costCny, savedCny },
                  fast: true,
                }, req);
                return;
              }
              const histAc = new AbortController();
              const timer = setTimeout(() => histAc.abort(), 4500);
              let snapshotRecords = [];
              try {
                const iterable = ctx.sessionController.follow(
                  {
                    address: { kind: "session", sessionId },
                    assistantStream: false,
                    maxMessages: 80,
                  },
                  histAc.signal
                );
                for await (const frame of iterable) {
                  if (frame && frame.type === "snapshot") {
                    snapshotRecords = compactHistoryEvents(
                      (frame.records || []).map((r) => r.event).filter(Boolean)
                    );
                    histAc.abort();
                    break;
                  }
                }
              } catch {
                // expected abort right after snapshot
              } finally {
                clearTimeout(timer);
              }
              sendJson(res, 200, { sessionId, events: snapshotRecords, fast: false });
              return;
            }

            if (sub === "/sessions" && req.method === "POST") {
              const body = await readBodyJson(req);
              const created = await ctx.sessionController.create({
                cwd: repoRoot,
                agentPreset: body.agentPreset || "georisk",
              });
              const sid = created.sessionId || created.id;
              if (sid) {
                const all = readSessionMeta();
                all[sid] = {
                  ...(all[sid] || {}),
                  owner: actor.name,
                  projectId: typeof body.projectId === "string" ? body.projectId.trim() : "",
                  updatedAt: Date.now(),
                };
                writeSessionMeta(all);
                invalidateSessionListCache();
              }
              sendJson(res, 200, created);
              return;
            }

            const promptMatch = sub.match(/^\/sessions\/([^/]+)\/prompt$/);
            if (promptMatch && req.method === "POST") {
              const sessionId = decodeURIComponent(promptMatch[1]);
              const allMeta = readSessionMeta();
              if (!canAccessSession(actor, sessionId, allMeta)) {
                sendJson(res, 403, { error: "forbidden", message: "无权操作该会话" });
                return;
              }
              const body = await readBodyJson(req);
              const rawText = String(body.text || "").trim();
              const attachments = Array.isArray(body.attachments) ? body.attachments.slice(0, 8) : [];
              if (!rawText && !attachments.length) {
                sendJson(res, 400, { error: "empty_prompt", message: "请输入分析问题或上传附件" });
                return;
              }
              // Hard budget enforcement gate when enabled by admin
              const costCfg = readCostConfig();
              if (costCfg.enforceHardLimit && (costCfg.monthlyBudgetCny > 0 || costCfg.dailyUserLimitCny > 0)) {
                const usageSnap = await computeUsageReport(actor, { days: 31, forceGlobal: true });
                if (costCfg.monthlyBudgetCny > 0 && usageSnap.totals.monthCostCny >= costCfg.monthlyBudgetCny) {
                  sendJson(res, 402, {
                    error: "monthly_budget_exceeded",
                    message: `团队本月费用已达 ¥${usageSnap.totals.monthCostCny.toFixed(2)}（上限 ¥${costCfg.monthlyBudgetCny.toFixed(2)}），请联系管理员在「成本」中调整预算。`,
                  });
                  return;
                }
                const userLimit = Number(costCfg.perUserLimits?.[actor.name] ?? costCfg.dailyUserLimitCny ?? 0);
                const userToday = (usageSnap.byUser.find((u) => u.user === actor.name)?.todayCostCny) || 0;
                if (userLimit > 0 && userToday >= userLimit) {
                  sendJson(res, 402, {
                    error: "daily_limit_exceeded",
                    message: `您的今日用量已达 ¥${userToday.toFixed(2)}（日限额 ¥${userLimit.toFixed(2)}），请联系管理员调高限额或明日再试。`,
                  });
                  return;
                }
              }
              const projectId = typeof body.projectId === "string" && body.projectId.trim() ? body.projectId.trim() : "";
              const projectName = typeof body.projectName === "string" && body.projectName.trim() ? body.projectName.trim() : projectId;
              try {
                const ctxFile = path.join(repoRoot, "data", "projects", ".active_context.json");
                const sessionTitle = allMeta?.[sessionId]?.title || rawText.replace(/\s+/g, " ").slice(0, 50);
                fs.writeFileSync(
                  ctxFile,
                  JSON.stringify(
                    {
                      project_id: projectId,
                      project_name: projectName || "",
                      session_id: sessionId,
                      session_title: sessionTitle,
                      actor: actor.name || "Agent",
                      actor_role: actor.role === "admin" ? "sys_admin" : "member",
                      updated_at: Math.floor(Date.now() / 1000),
                    },
                    null,
                    2
                  ),
                  "utf-8"
                );
              } catch {
                // ignore best-effort context sync
              }
              const userPromptText = rawText || "请分析我上传的附件。";
              let attMarker = "";
              let attAgentCtx = "";
              if (attachments.length) {
                const displayAtts = attachments.map((a) => ({
                  filename: a.filename,
                  kind: a.kind,
                  mime_type: a.mime_type,
                  size_bytes: a.size_bytes,
                  url: a.url,
                  poster_url: a.poster_url || "",
                }));
                attMarker = `[[GEORISK_ATTS:${JSON.stringify(displayAtts)}]]\n`;
                const ctxLines = ["[[GEORISK_ATT_CTX_START]]", "用户本次随消息上传了以下附件："];
                for (const a of attachments) {
                  const kbSz = Math.max(1, Math.round((Number(a.size_bytes) || 0) / 1024));
                  ctxLines.push(`- 文件名：${a.filename}（类型：${a.kind}，${kbSz} KB，本地路径：${a.local_path || "未知"}）`);
                  if (a.kind === "image" && a.local_path) {
                    ctxLines.push(`  说明：这是用户上传的照片，如需看图请调用 mcp__georisk__media_analyze_attachment(file_path="${a.local_path}")。`);
                  } else if (a.kind === "video") {
                    const kfs = Array.isArray(a.keyframes) ? a.keyframes : [];
                    if (kfs.length) {
                      ctxLines.push(`  已提取视频关键帧（可用 media_analyze_attachment 逐帧看图）：${kfs.map((k) => k.local_path).join(", ")}`);
                    } else {
                      ctxLines.push(`  说明：这是视频文件（未能提取关键帧）。`);
                    }
                  } else if (a.local_path && /\.(csv|tsv|xlsx|xls|geojson|json)$/i.test(String(a.filename || a.local_path))) {
                    ctxLines.push(`  说明：这是结构化数据文件，严禁凭文本摘录心算统计！请先调用 mcp__georisk__data_profile(file_path="${a.local_path}") 查看完整字段与统计概览，再使用 mcp__georisk__data_analyze 完成聚合、时序/双轴、相关性、回归、分布或异常检测实算。`);
                  } else if (a.extracted_text) {
                    ctxLines.push(`  文档内容摘录：\n${String(a.extracted_text).slice(0, 8000)}`);
                  }
                }
                ctxLines.push("[[GEORISK_ATT_CTX_END]]");
                attAgentCtx = `\n\n${ctxLines.join("\n")}`;
              }
              const prefix = projectId ? `[[GEORISK_PROJECT:${projectId}|${projectName}]]\n` : "";
              const text = `${prefix}${attMarker}${userPromptText}${attAgentCtx}`;
              const reqId = `gr_${crypto.randomUUID()}`;
              const receipt = await ctx.sessionController.prompt(
                {
                  requestId: reqId,
                  sessionId,
                  mode: "queue",
                  content: [{ type: "text", text }],
                  clientTimeZone: "Asia/Shanghai",
                },
                ac.signal
              );
              const freshMeta = readSessionMeta();
              freshMeta[sessionId] = {
                ...(freshMeta[sessionId] || {}),
                owner: freshMeta[sessionId]?.owner || actor.name,
                ...(projectId ? { projectId } : {}),
                updatedAt: Date.now(),
              };
              writeSessionMeta(freshMeta);
              invalidateSessionListCache();
              sendJson(res, 200, { ...receipt, requestId: reqId });
              return;
            }

            const cancelMatch = sub.match(/^\/sessions\/([^/]+)\/cancel$/);
            if (cancelMatch && req.method === "POST") {
              const sessionId = decodeURIComponent(cancelMatch[1]);
              const allMeta = readSessionMeta();
              if (!canAccessSession(actor, sessionId, allMeta)) {
                sendJson(res, 403, { error: "forbidden" });
                return;
              }
              const receipt = await ctx.sessionController.cancel({ sessionId });
              sendJson(res, 200, receipt);
              return;
            }

            const streamMatch = sub.match(/^\/sessions\/([^/]+)\/stream$/);
            if (streamMatch && req.method === "GET") {
              const streamSid = decodeURIComponent(streamMatch[1]);
              const allMeta = readSessionMeta();
              if (!canAccessSession(actor, streamSid, allMeta)) {
                sendJson(res, 403, { error: "forbidden" });
                return;
              }
              const sessionId = decodeURIComponent(streamMatch[1]);
              res.writeHead(200, {
                "Content-Type": "text/event-stream; charset=utf-8",
                "Cache-Control": "no-cache, no-transform",
                Connection: "keep-alive",
                "X-Accel-Buffering": "no",
              });
              res.write(`data: ${JSON.stringify({ kind: "ready", sessionId })}\n\n`);

              const heartbeat = setInterval(() => {
                if (!res.writableEnded) res.write(": keepalive\n\n");
              }, 15000);

              try {
                const iterable = ctx.sessionController.follow(
                  {
                    address: { kind: "session", sessionId },
                    assistantStream: true,
                    maxMessages: 40,
                  },
                  ac.signal
                );
                for await (const frame of iterable) {
                  if (ac.signal.aborted || res.writableEnded) break;
                  const payload = extractEventPayload(frame);
                  if (payload) {
                    res.write(`data: ${JSON.stringify(payload)}\n\n`);
                  }
                }
              } catch (err) {
                if (!ac.signal.aborted && !res.writableEnded) {
                  res.write(`data: ${JSON.stringify({ kind: "error", message: String(err?.message || err) })}\n\n`);
                }
              } finally {
                clearInterval(heartbeat);
                if (!res.writableEnded) res.end();
              }
              return;
            }
          } catch (err) {
            if (!res.headersSent) {
              sendJson(res, 500, {
                error: "dsh_bridge_error",
                message: String(err?.message || err),
              });
            }
            return;
          }
        }

        sendJson(res, 404, { error: "not_found", path: pathname });
      },
    })
  );
}
