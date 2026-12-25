import { spawn } from "node:child_process";
import fs from "node:fs";
import http from "node:http";
import path from "node:path";
import { fileURLToPath } from "node:url";

const __dirname = path.dirname(fileURLToPath(import.meta.url));
const PLUGIN_ROOT = path.resolve(__dirname, "..");
const MAP_HTML_PATH = path.join(PLUGIN_ROOT, "assets", "map.html");

export const name = "georisk";
export const inject = ["webServer"];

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
      res.writeHead(upRes.statusCode || 502, upRes.headers);
      upRes.pipe(res);
    }
  );
  upstream.on("error", (err) => {
    if (!res.headersSent) {
      res.writeHead(502, { "Content-Type": "application/json; charset=utf-8" });
    }
    res.end(
      JSON.stringify({
        error: "georisk_tile_server_unavailable",
        message: `无法连接 georisk_core 空间服务 (${host}:${port})：${err.message}`,
      })
    );
  });
  req.pipe(upstream);
}

export async function apply(ctx, config = {}) {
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

  ctx.effect(() =>
    ctx.webServer.register({
      kind: "prefix",
      path: "/georisk",
      handler: (req, res) => {
        const parsed = new URL(req.url || "/georisk/map", "http://127.0.0.1");
        const pathname = parsed.pathname;

        if (pathname === "/georisk" || pathname === "/georisk/" || pathname === "/georisk/map" || pathname === "/georisk/map/") {
          try {
            const html = fs.readFileSync(MAP_HTML_PATH, "utf-8");
            res.writeHead(200, {
              "Content-Type": "text/html; charset=utf-8",
              "Cache-Control": "no-cache",
            });
            res.end(html);
          } catch (err) {
            res.writeHead(500, { "Content-Type": "text/plain; charset=utf-8" });
            res.end(`Failed to load map.html: ${err.message}`);
          }
          return;
        }

        if (pathname.startsWith("/georisk/api/")) {
          const upstreamPath = pathname.slice("/georisk".length) + (parsed.search || "");
          proxyToTileServer(req, res, tileHost, tilePort, upstreamPath);
          return;
        }

        res.writeHead(404, { "Content-Type": "application/json; charset=utf-8" });
        res.end(JSON.stringify({ error: "not_found", path: pathname }));
      },
    })
  );
}
