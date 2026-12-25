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

function sendJson(res, status, payload) {
  const body = Buffer.from(JSON.stringify(payload), "utf-8");
  res.writeHead(status, {
    "Content-Type": "application/json; charset=utf-8",
    "Cache-Control": "no-store",
    "Content-Length": String(body.length),
  });
  res.end(body);
}

function sendHtmlGzip(req, res, htmlBuffer) {
  const accept = String(req.headers["accept-encoding"] || "");
  if (accept.includes("gzip")) {
    const gz = zlib.gzipSync(htmlBuffer, { level: 6 });
    res.writeHead(200, {
      "Content-Type": "text/html; charset=utf-8",
      "Content-Encoding": "gzip",
      "Cache-Control": "no-cache",
      Vary: "Accept-Encoding",
      "Content-Length": String(gz.length),
    });
    res.end(gz);
    return;
  }
  res.writeHead(200, {
    "Content-Type": "text/html; charset=utf-8",
    "Cache-Control": "no-cache",
    "Content-Length": String(htmlBuffer.length),
  });
  res.end(htmlBuffer);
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

function proxyToTileServer(req, res, host, port, targetPath) {
  const upstream = http.request(
    {
      host,
      port,
      path: targetPath,
      method: req.method,
      headers: {
        ...req.headers,
        host: `${host}:${port}`,
      },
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
    }
  });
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
  --bg:#060A11;--bg2:#0B1220;--surface:rgba(10,15,24,.84);--field:rgba(15,23,42,.72);
  --ink:#F8FAFC;--muted:#94A3B8;--line:rgba(255,255,255,.11);--ctl:#94A3B8;--ctl-hover:#F8FAFC;
  --focus:#2DD4BF;--ring:rgba(45,212,191,.24);
  --danger:#FDA4AF;--danger-bg:rgba(244,63,94,.14);--danger-ring:rgba(244,63,94,.32);
  --btn:#0D9488;--btn-hover:#14B8A6;--btn-active:#0F766E;--btn-ink:#FFFFFF;
  --shadow:0 28px 80px rgba(0,0,0,.62),0 0 0 1px rgba(255,255,255,.08) inset;
  --card-border:rgba(255,255,255,.12);--head-line:rgba(255,255,255,.08);
  --label:#CBD5E1;--input-bg:rgba(15,23,42,.72);--input-border:rgba(255,255,255,.13);
  --meta:#64748B;--meta-link:#94A3B8;--toggle-bg:rgba(255,255,255,.07);--toggle-ink:#E2E8F0;
}
html[data-theme="light"]{
  --bg:#F1F5F9;--bg2:#E2E8F0;--surface:rgba(255,255,255,.88);--field:rgba(248,250,252,.96);
  --ink:#0F172A;--muted:#64748B;--line:rgba(15,23,42,.10);--ctl:#64748B;--ctl-hover:#0F172A;
  --focus:#0D9488;--ring:rgba(13,148,136,.18);
  --danger:#BE123C;--danger-bg:rgba(244,63,94,.08);--danger-ring:rgba(244,63,94,.24);
  --shadow:0 24px 60px rgba(15,23,42,.10),0 0 0 1px rgba(15,23,42,.06) inset;
  --card-border:rgba(15,23,42,.09);--head-line:rgba(15,23,42,.08);
  --label:#334155;--input-bg:#FFFFFF;--input-border:rgba(15,23,42,.14);
  --meta:#64748B;--meta-link:#475569;--toggle-bg:rgba(15,23,42,.05);--toggle-ink:#334155;
}
body{
  background:
    radial-gradient(920px 540px at 14% 12%,rgba(45,212,191,.16),transparent 62%),
    radial-gradient(760px 500px at 86% 86%,rgba(56,189,248,.13),transparent 60%),
    repeating-radial-gradient(ellipse 140% 90% at 24% 82%,transparent 0 32px,rgba(45,212,191,.035) 32px 33px),
    linear-gradient(155deg,#060A11 0%,#0A111D 52%,#060B12 100%)!important;
  font-family:"PingFang SC",-apple-system,BlinkMacSystemFont,"SF Pro Display","Hiragino Sans GB",sans-serif!important;
  color:var(--ink)!important;
  -webkit-font-smoothing:antialiased;
}
html[data-theme="light"] body{
  background:
    radial-gradient(920px 540px at 14% 12%,rgba(20,184,166,.12),transparent 62%),
    radial-gradient(760px 500px at 86% 86%,rgba(14,165,233,.11),transparent 60%),
    repeating-radial-gradient(ellipse 140% 90% at 24% 82%,transparent 0 32px,rgba(13,148,136,.045) 32px 33px),
    linear-gradient(155deg,#F8FAFC 0%,#EFF6FF 52%,#F1F5F9 100%)!important;
}
.card{
  position:relative;
  max-width:24.5rem!important;
  padding:2.2rem 2.1rem 1.85rem!important;
  border-radius:22px!important;
  background:var(--surface)!important;
  backdrop-filter:blur(24px) saturate(165%);
  -webkit-backdrop-filter:blur(24px) saturate(165%);
  border:1px solid var(--card-border)!important;
  box-shadow:var(--shadow)!important;
}
.head{border-bottom:1px solid var(--head-line)!important;padding-bottom:1.25rem!important;margin-bottom:1.2rem!important;display:flex;align-items:center;justify-content:space-between;gap:10px}
.gr-brand{display:flex;align-items:center;gap:13px}
.gr-orb{
  width:40px;height:40px;border-radius:50%;flex-shrink:0;
  background:radial-gradient(circle at 30% 30%,#5EEAD4,#0D9488 58%,#0369A1);
  box-shadow:0 0 24px rgba(45,212,191,.36),0 0 0 1px rgba(255,255,255,.22) inset;
  display:flex;align-items:center;justify-content:center;
  font-weight:900;font-size:17px;color:#FFFFFF;letter-spacing:-.04em;
}
.gr-name{margin:0;font-size:20px;font-weight:750;letter-spacing:-.02em;color:var(--ink);line-height:1.18}
.gr-sub{margin:3px 0 0;font-size:12.5px;color:var(--muted);letter-spacing:.01em}
.gr-theme-btn{
  appearance:none;border:1px solid var(--card-border);background:var(--toggle-bg);color:var(--toggle-ink);
  width:34px;height:34px;border-radius:50%;cursor:pointer;display:inline-flex;align-items:center;justify-content:center;
  font-size:15px;flex-shrink:0;transition:all .16s;
}
.gr-theme-btn:hover{border-color:var(--focus);color:var(--focus)}
.hint{color:var(--muted)!important;font-size:12.5px!important;margin-bottom:1.1rem!important}
label{color:var(--label)!important;font-size:12px!important;font-weight:600!important;letter-spacing:.02em}
input[type=text],input[type=password]{
  background:var(--input-bg)!important;border:1px solid var(--input-border)!important;color:var(--ink)!important;
  border-radius:12px!important;height:44px!important;font-size:14px!important;
  transition:border-color .18s,box-shadow .18s;
}
input[type=text]:focus,input[type=password]:focus{
  border-color:var(--focus)!important;box-shadow:0 0 0 3px var(--ring)!important;
}
button[type=submit]{
  height:44px!important;border-radius:12px!important;font-weight:700!important;font-size:14px!important;
  background:linear-gradient(135deg,#0D9488,#0284C7)!important;color:#FFFFFF!important;
  border:0!important;margin-top:1.35rem!important;letter-spacing:.02em;
  box-shadow:0 10px 28px rgba(13,148,136,.24)!important;
  transition:transform .14s,filter .14s;
}
button[type=submit]:hover{filter:brightness(1.06);transform:translateY(-1px)}
.meta{border-top:1px solid var(--head-line)!important;padding-top:13px!important;margin-top:20px!important;color:var(--meta)!important;font-size:11.5px!important}
.meta a{color:var(--meta-link)!important}
@media(max-width:640px){
  body{padding:16px!important;min-height:100dvh!important}
  .card{padding:1.65rem 1.4rem 1.45rem!important;border-radius:18px!important}
  input[type=text],input[type=password]{font-size:16px!important}
}
</style>`;

  const geoHead = `<div class="head">
  <div class="gr-brand">
    <div class="gr-orb" aria-hidden="true">G</div>
    <div>
      <h1 class="gr-name">GeoRisk-Agent</h1>
      <p class="gr-sub">空间地质灾害风险评估智能体</p>
    </div>
  </div>
  <button type="button" class="gr-theme-btn" id="grLoginThemeBtn" title="切换浅色/深色主题" aria-label="切换主题">◐</button>
</div>`;

  const themeScript = `<script>(function(){var b=document.getElementById("grLoginThemeBtn");if(!b)return;function sync(){var t=document.documentElement.getAttribute("data-theme")==="light"?"light":"dark";b.textContent=t==="light"?"☾":"☀";}sync();b.addEventListener("click",function(){var n=document.documentElement.getAttribute("data-theme")==="light"?"dark":"light";document.documentElement.setAttribute("data-theme",n);try{localStorage.setItem("georisk_theme",n);}catch(e){}sync();});})();</script>`;

  let out = html
    .replace(/<title>[^<]*<\/title>/i, "<title>登录 · GeoRisk-Agent 空间地质灾害智能体</title>")
    .replace("</head>", `${geoStyle}\n</head>`)
    .replace(/<div class="head">[\s\S]*?<\/div>/, geoHead)
    .replace("</body>", `${themeScript}\n</body>`)
    .replace(/<a href="https:\/\/github\.com\/TecFancy\/dsh-auth-gate"[^>]*>[^<]*<\/a>/, "<span>GeoRisk-Agent · Spatial Intelligence</span>")
    .replace(/Use the credentials issued by this instance&#39;s owner\.|使用本实例所有者签发的凭据。/g, "请使用团队账号登录空间工作台。")
    .replace(/<label for="username">Username<\/label>/g, '<label for="username">账号</label>')
    .replace(/placeholder="Enter your username"/g, 'placeholder="输入账号"')
    .replace(/<label for="password">Password<\/label>/g, '<label for="password">密码</label>')
    .replace(/placeholder="Enter your password"/g, 'placeholder="输入密码"')
    .replace(/<button type="submit">(?:Continue|继续)<\/button>/g, '<button type="submit">进入空间工作台</button>')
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
  const historyCache = new Map();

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

  function compactHistoryEvents(rawEvents) {
    const out = [];
    for (const ev of rawEvents) {
      if (!ev || typeof ev !== "object") continue;
      const t = ev.type;
      const ed = ev.data || ev;
      if (t === "user/message") {
        if (ed.synthetic || ed.internal || ed.source === "system") continue;
        if (ed.source && typeof ed.source === "object" && ed.source.kind && ed.source.kind !== "user") continue;
        out.push({ type: t, data: { content: ed.content, source: ed.source } });
      } else if (t === "tool/call") {
        const tn = ed.name || ed.toolCall?.name;
        if (tn) out.push({ type: t, data: { name: tn } });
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

  function readSessionHistoryFast(sessionId) {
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
        return resolve(cached.events);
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
        if (historyCache.size > 60) {
          const oldestKey = historyCache.keys().next().value;
          historyCache.delete(oldestKey);
        }
        historyCache.set(sessionId, { stamp, events });
        resolve(events);
      });
    });
  }

  function readSessionMeta() {
    try {
      if (!fs.existsSync(sessionMetaPath)) return {};
      const parsed = JSON.parse(fs.readFileSync(sessionMetaPath, "utf-8"));
      return parsed && typeof parsed === "object" ? parsed : {};
    } catch {
      return {};
    }
  }

  function writeSessionMeta(meta) {
    try {
      fs.mkdirSync(path.dirname(sessionMetaPath), { recursive: true });
      fs.writeFileSync(sessionMetaPath, JSON.stringify(meta, null, 2), { encoding: "utf-8", mode: 0o600 });
    } catch {
      // ignore non-critical metadata write failure
    }
  }

  // 1. Take over root `/` with the fast, dedicated GeoRisk-Agent Spatial Workbench
  //    (dsh-auth-gate wraps webServer.register, so `/` stays 100% password-gated!)
  ctx.effect(() =>
    ctx.webServer.register({
      kind: "exact",
      path: "/",
      handler: (req, res) => {
        const parsed = new URL(req.url || "/", "http://127.0.0.1");
        if (parsed.searchParams.has("token")) {
          // Strip launch token from browser address bar after dsh-auth-gate login redirect
          res.writeHead(302, {
            Location: "/",
            "Cache-Control": "no-store",
            "Referrer-Policy": "no-referrer",
          });
          res.end();
          return;
        }
        try {
          const html = fs.readFileSync(WORKBENCH_HTML_PATH);
          sendHtmlGzip(req, res, html);
        } catch (err) {
          res.writeHead(500, { "Content-Type": "text/plain; charset=utf-8" });
          res.end(`Failed to load workbench.html: ${err.message}`);
        }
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

        // Standalone map fallback
        if (pathname === "/georisk" || pathname === "/georisk/" || pathname === "/georisk/map" || pathname === "/georisk/map/") {
          try {
            const target = parsed.searchParams.get("standalone") === "1" ? MAP_HTML_PATH : WORKBENCH_HTML_PATH;
            sendHtmlGzip(req, res, fs.readFileSync(target));
          } catch (err) {
            res.writeHead(500, { "Content-Type": "text/plain; charset=utf-8" });
            res.end(`Failed to load map: ${err.message}`);
          }
          return;
        }

        // Proxy Python georisk_core spatial & KB HTTP API
        if (pathname.startsWith("/georisk/api/")) {
          const upstreamPath = pathname.slice("/georisk".length) + (parsed.search || "");
          proxyToTileServer(req, res, tileHost, tilePort, upstreamPath);
          return;
        }

        // In-process DSH Harness Session & Model Bridge
        if (pathname.startsWith("/georisk/dsh/")) {
          const sub = pathname.slice("/georisk/dsh".length);
          const ac = new AbortController();
          // IMPORTANT: In Node 18+, req emits 'close' as soon as POST body finishes reading.
          // Watch res 'close' before writableEnded so only genuine client disconnects abort.
          res.on("close", () => {
            if (!res.writableEnded) ac.abort();
          });

          try {
            if (sub === "/models" && req.method === "GET") {
              const catalog = await ctx.sessionController.modelCatalog();
              sendJson(res, 200, {
                catalog,
                hasDeepSeekKey: Boolean(process.env.DEEPSEEK_API_KEY),
                hasVlmKey: Boolean(process.env.GEORISK_VLM_API_KEY && process.env.GEORISK_VLM_BASE_URL),
                vlmModel: process.env.GEORISK_VLM_MODEL || "qwen-vl-max",
              });
              return;
            }

            if (sub === "/config" && req.method === "POST") {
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
              const catalog = await ctx.sessionController.modelCatalog();
              sendJson(res, 200, {
                ok: true,
                routableProviders: catalog.routableProviders || [],
                hasDeepSeekKey: Boolean(process.env.DEEPSEEK_API_KEY),
                hasVlmKey: Boolean(process.env.GEORISK_VLM_API_KEY && process.env.GEORISK_VLM_BASE_URL),
              });
              return;
            }

            if (sub === "/session-meta" && req.method === "GET") {
              sendJson(res, 200, { meta: readSessionMeta() });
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
              all[sid] = {
                ...prev,
                ...(typeof body.title === "string" ? { title: body.title.slice(0, 80) } : {}),
                ...(typeof body.projectId === "string" ? { projectId: body.projectId } : {}),
                ...(typeof body.dot === "string" ? { dot: body.dot } : {}),
                ...(body.lastPanel !== undefined ? { lastPanel: body.lastPanel } : {}),
                ...(body.lastDocId !== undefined ? { lastDocId: body.lastDocId } : {}),
                ...(typeof body.hidden === "boolean" ? { hidden: body.hidden } : {}),
                updatedAt: Date.now(),
              };
              writeSessionMeta(all);
              sendJson(res, 200, { ok: true, entry: all[sid] });
              return;
            }

            if (sub === "/sessions" && req.method === "GET") {
              const list = await ctx.sessionController.list({}, ac.signal);
              sendJson(res, 200, { ...list, meta: readSessionMeta() });
              return;
            }

            const historyMatch = sub.match(/^\/sessions\/([^/]+)\/history$/);
            if (historyMatch && req.method === "GET") {
              const sessionId = decodeURIComponent(historyMatch[1]);
              const fastEvents = await readSessionHistoryFast(sessionId);
              if (fastEvents !== null) {
                sendJson(res, 200, { sessionId, events: fastEvents, fast: true });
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
              sendJson(res, 200, created);
              return;
            }

            const promptMatch = sub.match(/^\/sessions\/([^/]+)\/prompt$/);
            if (promptMatch && req.method === "POST") {
              const sessionId = decodeURIComponent(promptMatch[1]);
              const body = await readBodyJson(req);
              const text = String(body.text || "").trim();
              if (!text) {
                sendJson(res, 400, { error: "empty_prompt", message: "请输入分析问题或指令" });
                return;
              }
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
              sendJson(res, 200, { ...receipt, requestId: reqId });
              return;
            }

            const cancelMatch = sub.match(/^\/sessions\/([^/]+)\/cancel$/);
            if (cancelMatch && req.method === "POST") {
              const sessionId = decodeURIComponent(cancelMatch[1]);
              const receipt = await ctx.sessionController.cancel({ sessionId });
              sendJson(res, 200, receipt);
              return;
            }

            const streamMatch = sub.match(/^\/sessions\/([^/]+)\/stream$/);
            if (streamMatch && req.method === "GET") {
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
