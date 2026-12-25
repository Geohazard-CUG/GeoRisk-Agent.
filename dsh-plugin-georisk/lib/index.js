import { spawn } from "node:child_process";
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
      if (targetPath.endsWith(".png")) {
        headers["cache-control"] = "private, max-age=15";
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

  const geoStyle = `<style id="georisk-login-theme">
:root{
  --bg:#08100f;--bg2:#0e1a18;--surface:rgba(19,31,30,.92);--field:#0b1413;
  --ink:#ebf3f1;--muted:#8fa9a3;--line:#273b38;--ctl:#8fa9a3;--ctl-hover:#d6ebe6;
  --focus:#28b39f;--ring:rgba(40,179,159,.28);
  --danger:#ff8f9c;--danger-bg:rgba(234,84,103,.14);--danger-ring:rgba(234,84,103,.32);
  --btn:#28b39f;--btn-hover:#32c6b0;--btn-active:#1f9987;--btn-ink:#061412;
  --shadow:0 20px 60px rgba(0,0,0,.55),0 0 0 1px rgba(40,179,159,.12);
}
body{
  background:
    radial-gradient(900px 520px at 18% 12%,rgba(20,99,90,.28),transparent 60%),
    radial-gradient(760px 480px at 86% 85%,rgba(244,162,54,.11),transparent 60%),
    repeating-radial-gradient(circle at 22% 78%,transparent 0 28px,rgba(40,179,159,.045) 28px 29px),
    linear-gradient(160deg,#08100f 0%,#0d1917 55%,#091312 100%)!important;
  font-family:-apple-system,BlinkMacSystemFont,"PingFang SC","Hiragino Sans GB","Microsoft YaHei",sans-serif!important;
  color:var(--ink)!important;
}
.card{
  max-width:25.5rem!important;
  padding:2rem 2rem 1.75rem!important;
  border-radius:16px!important;
  backdrop-filter:blur(14px);
  border:1px solid #2b423e!important;
  box-shadow:var(--shadow)!important;
}
.head{border-bottom:1px solid #243835!important;padding-bottom:1.1rem!important}
.gr-brand{display:flex;align-items:center;gap:12px}
.gr-logo{
  width:40px;height:40px;border-radius:11px;flex-shrink:0;
  background:linear-gradient(135deg,#14635a,#1f8a7c);
  display:flex;align-items:center;justify-content:center;
  box-shadow:0 6px 18px rgba(20,99,90,.45);
}
.gr-name{margin:0;font-size:20px;font-weight:750;letter-spacing:-.015em;color:#f1faf8;line-height:1.2}
.gr-sub{margin:3px 0 0;font-size:12.5px;color:#8fa9a3}
.gr-pills{display:flex;flex-wrap:wrap;gap:6px;margin-top:12px}
.gr-pills span{
  font-size:11px;font-weight:600;padding:2px 8px;border-radius:999px;
  background:rgba(40,179,159,.12);color:#8be4d6;border:1px solid rgba(40,179,159,.24);
}
.hint{color:#8fa9a3!important;font-size:12.5px!important}
label{color:#c9ded9!important;font-size:12.5px!important;font-weight:600!important}
input[type=text],input[type=password]{
  background:#0a1312!important;border:1px solid #2c433f!important;color:#eef6f4!important;
  border-radius:9px!important;height:42px!important;
}
input[type=text]:focus,input[type=password]:focus{
  border-color:#28b39f!important;box-shadow:0 0 0 3px rgba(40,179,159,.2)!important;
}
button[type=submit]{
  height:42px!important;border-radius:9px!important;font-weight:700!important;font-size:14px!important;
  background:linear-gradient(135deg,#28b39f,#1d9685)!important;color:#051412!important;
  border:0!important;margin-top:1.25rem!important;letter-spacing:.02em;
}
button[type=submit]:hover{filter:brightness(1.07)}
.meta{border-top:1px solid #223532!important;padding-top:12px!important;margin-top:18px!important;color:#6f8a84!important}
.meta a{color:#7fa39c!important}
</style>`;

  const geoHead = `<div class="head">
  <div class="gr-brand">
    <div class="gr-logo" aria-hidden="true">
      <svg width="24" height="24" viewBox="0 0 28 28" fill="none">
        <path d="M4 21L10.8 10L15.4 16.5L18.6 12.5L24 21H4Z" fill="#e6f5f2"/>
        <circle cx="20" cy="8" r="2.6" fill="#f4a236"/>
      </svg>
    </div>
    <div>
      <h1 class="gr-name">GeoRisk-Agent</h1>
      <p class="gr-sub">地质灾害风险评估空间智能体</p>
    </div>
  </div>
  <div class="gr-pills">
    <span>知识问答</span><span>空间统计</span><span>风险评价</span><span>InSAR 滑坡识别</span>
  </div>
</div>`;

  let out = html
    .replace(/<title>[^<]*<\/title>/i, "<title>登录 · GeoRisk-Agent 地质灾害风险评估空间智能体</title>")
    .replace("</head>", `${geoStyle}\n</head>`)
    .replace(/<div class="head">[\s\S]*?<\/div>/, geoHead)
    .replace(/<a href="https:\/\/github\.com\/TecFancy\/dsh-auth-gate"[^>]*>[^<]*<\/a>/, "<span>GeoRisk-Agent v0.1 · 安全工作台</span>")
    .replace(/Use the credentials issued by this instance&#39;s owner\.|使用本实例所有者签发的凭据。/g, "请使用团队分配的 GeoRisk-Agent 账号密码登录。")
    .replace(/<label for="username">Username<\/label>/g, '<label for="username">账号</label>')
    .replace(/placeholder="Enter your username"/g, 'placeholder="输入用户名（如 yusong / chao）"')
    .replace(/<label for="password">Password<\/label>/g, '<label for="password">密码</label>')
    .replace(/placeholder="Enter your password"/g, 'placeholder="输入登录密码"')
    .replace(/<button type="submit">(?:Continue|继续)<\/button>/g, '<button type="submit">登录进入空间工作台</button>')
    .replace(/Signing in\.\.\./g, "正在验证登录…");

  return out;
}

function wrapLoginRouteTheme(ctx) {
  const exactMap = ctx.webServer && ctx.webServer.exact;
  if (!exactMap || typeof exactMap.get !== "function") return null;
  const route = exactMap.get("/auth/login");
  if (!route || typeof route.handler !== "function" || route.__georiskThemed) return null;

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
  return () => {
    route.handler = origHandler;
    delete route.__georiskThemed;
  };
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
          req.on("close", () => ac.abort());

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

            if (sub === "/sessions" && req.method === "GET") {
              const list = await ctx.sessionController.list({}, ac.signal);
              sendJson(res, 200, list);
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
