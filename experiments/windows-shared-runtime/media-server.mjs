import { createHmac, randomBytes } from "node:crypto";
import { createServer } from "node:http";
import { pipeline } from "node:stream/promises";

const viewerOrigin = "http://tauri.localhost";
const types = new Map(Object.entries({
  ".avif": "image/avif", ".gif": "image/gif", ".jpeg": "image/jpeg", ".jpg": "image/jpeg",
  ".png": "image/png", ".tif": "image/tiff", ".tiff": "image/tiff", ".webp": "image/webp",
}));

function byteRange(value, size) {
  const match = /^bytes=(\d*)-(\d*)$/.exec(value);
  if (!match || (!match[1] && !match[2]) || size === 0) return null;
  if (!match[1]) {
    const suffix = Number(match[2]);
    return Number.isSafeInteger(suffix) && suffix > 0 ? {start: Math.max(0, size - suffix), end: size - 1} : null;
  }
  const start = Number(match[1]);
  const end = match[2] ? Number(match[2]) : size - 1;
  if (!Number.isSafeInteger(start) || !Number.isSafeInteger(end) || start >= size || end < start) return null;
  return {start, end: Math.min(end, size - 1)};
}

function isFresh(headers, etag, lastModified) {
  const tags = headers["if-none-match"];
  if (tags !== undefined) {
    const current = etag.slice(2);
    return tags.split(",").some(entry => {
      const tag = entry.trim();
      return tag === "*" || tag.replace(/^W\//, "") === current;
    });
  }
  return Date.parse(headers["if-modified-since"]) >= Date.parse(lastModified);
}

/**
 * openImage authorizes an indexed ID and transfers ownership of an already open
 * file handle. No directory, filename or file bytes are taken from the request.
 */
export async function listenForImages(openImage) {
  const prefix = "/" + randomBytes(32).toString("hex") + "/image/";
  // Keep file identities private and scope reuse to this media service.
  // This is a change detector, never a substitute for opening the indexed file.
  const secret = randomBytes(32);
  function stamp(id, info) {
    const fields = [info.dev, info.ino, info.size, info.birthtimeNs, info.mtimeNs, info.ctimeNs];
    return createHmac("sha256", secret).update(fields.join(":") + ":" + id).digest("hex");
  }
  const active = new Set();
  let origin, authority;
  async function serve(req, res) {
    if (req.headers.host !== authority || req.headers.referer !== viewerOrigin + "/" ||
        req.headers["sec-fetch-dest"] !== "image" || !req.url?.startsWith(prefix)) {
      res.writeHead(404).end();
      return;
    }
    if (req.method !== "GET" && req.method !== "HEAD") {
      res.writeHead(405, {Allow: "GET, HEAD"}).end();
      return;
    }
    const url = new URL(req.url, origin);
    if (url.origin !== origin || !url.pathname.startsWith(prefix)) { res.writeHead(404).end(); return; }
    const id = decodeURIComponent(url.pathname.slice(prefix.length));
    if (!id || /[/\\\0]/.test(id)) { res.writeHead(404).end(); return; }
    const variant = url.searchParams.get("variant") === "original" ? "original" : "thumbnail";
    const {handle, extension, info} = await openImage(id, variant);
    try {
      if (res.destroyed) return;
      // Never put bytes from a changed file under a previous viewer URL.
      if (url.searchParams.has("stamp") &&
          (variant !== "original" || url.searchParams.get("stamp") !== stamp(id, info))) {
        res.writeHead(404, {"Cache-Control":"no-store"}).end();
        return;
      }
      const size = Number(info.size);
      if (!Number.isSafeInteger(size)) throw new Error("Unsupported file size");
      const lastModified = new Date(Number(info.mtimeNs / 1000000n)).toUTCString();
      // Metadata validators are weak. An If-Range entity tag therefore requires
      // the full representation; an unchanged HTTP date can select a byte range.
      const etag = `W/"${info.dev.toString(16)}-${info.ino.toString(16)}-${info.size.toString(16)}-${info.mtimeNs.toString(16)}-${info.ctimeNs.toString(16)}"`;
      res.setHeader("Cache-Control", "private, no-cache");
      res.setHeader("ETag", etag);
      res.setHeader("Last-Modified", lastModified);
      res.setHeader("Accept-Ranges", "bytes");
      res.setHeader("X-Content-Type-Options", "nosniff");
      res.setHeader("Referrer-Policy", "no-referrer");
      if (isFresh(req.headers, etag, lastModified)) { res.writeHead(304).end(); return; }
      let range;
      if (req.method === "GET" && req.headers.range &&
          (!req.headers["if-range"] || req.headers["if-range"] === lastModified)) {
        range = byteRange(req.headers.range, size);
        if (!range) { res.writeHead(416, {"Content-Range": `bytes */${size}`}).end(); return; }
      }
      res.setHeader("Content-Type", types.get(extension) ?? "application/octet-stream");
      const length = range ? range.end - range.start + 1 : size;
      res.setHeader("Content-Length", length);
      if (range) res.setHeader("Content-Range", `bytes ${range.start}-${range.end}/${size}`);
      res.writeHead(range ? 206 : 200);
      if (req.method === "HEAD" || !size) { res.end(); return; }
      // A small thumbnail fits in a single bounded response. A short read can
      // occur even on a regular file. Never send a partially filled buffer.
      if (variant === "thumbnail" && !range && size <= 64 * 1024) {
        const body = Buffer.allocUnsafeSlow(size);
        let offset = 0;
        while (offset < size) {
          const {bytesRead} = await handle.read(body, offset, size - offset, offset);
          if (!bytesRead) throw new Error("Incomplete thumbnail");
          offset += bytesRead;
        }
        res.end(body);
        return;
      }
      // Limit reads to the advertised extent even if the file grows in place.
      const input = handle.createReadStream({end: size - 1, ...range, highWaterMark: 1024 * 1024});
      input.once("end", () => {
        if (input.bytesRead !== length) res.destroy();
      });
      await pipeline(input, res);
    } finally {
      await handle.close();
    }
  }
  const server = createServer({maxHeaderSize: 8192, requestTimeout: 10000, headersTimeout: 5000},
    (req, res) => {
      const request = serve(req, res).catch(() => {
        if (!res.headersSent && !res.destroyed) res.writeHead(404).end();
        else res.destroy();
      });
      active.add(request);
      request.finally(() => active.delete(request));
    });
  server.maxConnections = 64;
  server.setTimeout(60_000, socket => socket.destroy());
  await new Promise((resolve, reject) => {
    server.once("error", reject);
    server.listen({host: "127.0.0.1", port: 0, exclusive: true}, resolve);
  });
  authority = "127.0.0.1:" + server.address().port;
  origin = "http://" + authority;
  return {
    origin, base: origin + prefix,
    async originalVersion(id) {
      const {handle, info} = await openImage(id, "original");
      try {
        return stamp(id, info);
      } finally {
        await handle.close();
      }
    },
    async close() {
      const closed = new Promise(resolve => server.close(resolve));
      server.closeAllConnections();
      await closed;
      await Promise.allSettled(active);
    },
  };
}
