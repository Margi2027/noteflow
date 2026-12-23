// Minimal production server for the built React app, using only Node's
// standard library (no npm packages):
//   - serves files from dist/, falling back to index.html for SPA routes
//   - proxies /api, /health, /docs and /openapi.json to the FastAPI backend
import http from "node:http";
import { createReadStream } from "node:fs";
import { stat } from "node:fs/promises";
import path from "node:path";

const PORT = Number(process.env.PORT || 8080);
const ROOT = path.resolve(process.env.STATIC_DIR || "dist");
const BACKEND = new URL(process.env.BACKEND_URL || "http://backend:8000");

const TYPES = {
  ".html": "text/html; charset=utf-8",
  ".js": "text/javascript; charset=utf-8",
  ".css": "text/css; charset=utf-8",
  ".json": "application/json",
  ".svg": "image/svg+xml",
  ".png": "image/png",
  ".jpg": "image/jpeg",
  ".jpeg": "image/jpeg",
  ".gif": "image/gif",
  ".ico": "image/x-icon",
  ".webp": "image/webp",
  ".woff": "font/woff",
  ".woff2": "font/woff2",
  ".txt": "text/plain; charset=utf-8",
  ".map": "application/json",
};

function isBackendPath(p) {
  return p === "/api" || p.startsWith("/api/") || p === "/health" ||
    p.startsWith("/docs") || p === "/openapi.json";
}

function proxy(req, res) {
  const clientIp = req.socket.remoteAddress || "";
  const forwardedFor = req.headers["x-forwarded-for"];
  const upstream = http.request({
    hostname: BACKEND.hostname,
    port: BACKEND.port || 80,
    method: req.method,
    path: req.url,
    headers: {
      ...req.headers,
      "x-real-ip": clientIp,
      "x-forwarded-for": forwardedFor ? `${forwardedFor}, ${clientIp}` : clientIp,
      "x-forwarded-proto": req.headers["x-forwarded-proto"] || "http",
    },
  }, (upRes) => {
    res.writeHead(upRes.statusCode || 502, upRes.headers);
    upRes.pipe(res);
  });

  upstream.on("error", () => {
    if (!res.headersSent) res.writeHead(502, { "content-type": "text/plain" });
    res.end("Bad gateway");
  });
  req.pipe(upstream);
}

async function findFile(urlPath) {
  const file = path.join(ROOT, urlPath);
  if (file !== ROOT && !file.startsWith(ROOT + path.sep)) return null; // no ../
  const st = await stat(file).catch(() => null);
  if (st?.isFile()) return { file, size: st.size };
  if (st?.isDirectory()) return findFile(path.join(urlPath, "index.html"));
  return null;
}

async function serveStatic(req, res) {
  if (req.method !== "GET" && req.method !== "HEAD") {
    res.writeHead(405, { allow: "GET, HEAD" });
    return res.end();
  }

  let urlPath;
  try {
    urlPath = decodeURIComponent(new URL(req.url, "http://localhost").pathname);
  } catch {
    res.writeHead(400);
    return res.end();
  }

  // A missing /assets/ file is a real 404 (old build), not an app route.
  const found = (await findFile(urlPath)) ||
    (urlPath.startsWith("/assets/") ? null : await findFile("/index.html"));
  if (!found) {
    res.writeHead(404);
    return res.end("Not found");
  }

  res.writeHead(200, {
    "content-type": TYPES[path.extname(found.file).toLowerCase()] || "application/octet-stream",
    "content-length": found.size,
    // Vite puts a content hash in every file name under /assets/, so those can
    // be cached for a year; index.html must always be fetched fresh.
    "cache-control": urlPath.startsWith("/assets/")
      ? "public, max-age=31536000, immutable"
      : "no-cache",
  });
  if (req.method === "HEAD") return res.end();
  createReadStream(found.file).pipe(res);
}

const server = http.createServer((req, res) => {
  const pathname = (req.url || "/").split("?")[0];
  if (isBackendPath(pathname)) return proxy(req, res);
  serveStatic(req, res).catch(() => {
    if (!res.headersSent) res.writeHead(500);
    res.end();
  });
});

server.listen(PORT, () => {
  console.log(`frontend listening on :${PORT}, backend ${BACKEND.origin}`);
});

// Docker / Kubernetes stop: finish in-flight requests, then exit.
for (const signal of ["SIGTERM", "SIGINT"]) {
  process.on(signal, () => {
    server.close(() => process.exit(0));
    setTimeout(() => process.exit(0), 10000).unref();
  });
}
