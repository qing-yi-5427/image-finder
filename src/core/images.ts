import { createHash } from "node:crypto";
import { mkdir, stat, rename, rm, readdir } from "node:fs/promises";
import path from "node:path";
import sharp from "sharp";
import { resolveIndexedOriginal } from "./filesystem.js";
import type { Catalog } from "./catalog.js";
import type { ImageFeature } from "../contracts.js";

export const ALGORITHM_VERSION = "srgb-lab-1";
// Keep the predicate identical in the partial index and the pending-work query.
const pendingImage = `missing=0 AND processing_error IS NULL AND
  ((thumbnail_key IS NULL AND cache_evicted=0) OR feature_version IS NOT '${ALGORITHM_VERSION}')`;
const linearSrgb = Array.from({ length: 256 }, (_, value) => {
  const c = value / 255;
  return c <= 0.04045 ? c / 12.92 : ((c + 0.055) / 1.055) ** 2.4;
});

export function hexToLab(hex: string): [number, number, number] {
  if (!/^#[0-9a-f]{6}$/i.test(hex)) throw new Error("Invalid color");
  const rgb = Number.parseInt(hex.slice(1), 16);
  const r = linearSrgb[rgb >> 16], g = linearSrgb[(rgb >> 8) & 255], b = linearSrgb[rgb & 255];
  const f = (n: number) =>
    n > 216 / 24389 ? Math.cbrt(n) : (n * 24389) / 27 / 116 + 16 / 116;
  const x = f((r * 0.4124564 + g * 0.3575761 + b * 0.1804375) / 0.95047),
    y = f(r * 0.2126729 + g * 0.7151522 + b * 0.072175),
    z = f((r * 0.0193339 + g * 0.119192 + b * 0.9503041) / 1.08883);
  return [116 * y - 16, 500 * (x - y), 200 * (y - z)];
}
// Color filters compare the same target and palette entries across many rows.
const labColors = new Map<string, [number, number, number]>();
function cachedLab(hex: string): [number, number, number] {
  let value = labColors.get(hex);
  if (!value) {
    value = hexToLab(hex);
    if (labColors.size >= 4096) labColors.clear();
    labColors.set(hex, value);
  }
  return value;
}
export function deltaE(a: string, b: string): number {
  const x = cachedLab(a), y = cachedLab(b);
  return Math.hypot(x[0] - y[0], x[1] - y[1], x[2] - y[2]);
}
export function paletteSimilarity(
  palette: Array<{ hex: string; weight: number }>,
  hex: string,
): number {
  return palette.reduce(
    (sum, color) => sum + color.weight * Math.exp(-deltaE(color.hex, hex) / 20),
    0,
  );
}

/** Deterministic weighted RGB clustering of visible sRGB pixels. */
export function analyzePixels(
  data: Uint8Array,
  channels: number,
): Pick<ImageFeature, "palette" | "brightness" | "saturation" | "warmth"> {
  const bins = new Map<
    number,
    { r: number; g: number; b: number; weight: number }
  >();
  let weight = 0,
    brightness = 0,
    saturation = 0,
    warmth = 0;
  for (let i = 0; i < data.length; i += channels) {
    const alpha = channels === 4 ? data[i + 3] / 255 : 1;
    if (alpha < 0.1) continue;
    const r = data[i],
      g = data[i + 1],
      b = data[i + 2];
    const key = ((r >> 4) << 8) | ((g >> 4) << 4) | (b >> 4);
    let bin = bins.get(key);
    if (!bin) {
      bin = { r: 0, g: 0, b: 0, weight: 0 };
      bins.set(key, bin);
    }
    bin.r += r * alpha;
    bin.g += g * alpha;
    bin.b += b * alpha;
    bin.weight += alpha;
    weight += alpha;
    brightness += ((0.2126 * r + 0.7152 * g + 0.0722 * b) / 255) * alpha;
    const max = Math.max(r, g, b),
      min = Math.min(r, g, b),
      sat = max === 0 ? 0 : (max - min) / max;
    saturation += sat * alpha;
    warmth += ((r - b) / 255) * sat * alpha;
  }
  if (!weight)
    return { palette: [], brightness: 0, saturation: 0, warmth: "neutral" };
  const points = [...bins.values()]
    .map((p) => ({
      ...p,
      r: p.r / p.weight,
      g: p.g / p.weight,
      b: p.b / p.weight,
    }))
    .sort((a, b) => b.weight - a.weight);
  const centers = [[points[0].r, points[0].g, points[0].b]];
  const distanceSquared = (p: (typeof points)[number], c: number[]) =>
    (p.r - c[0]) ** 2 + (p.g - c[1]) ** 2 + (p.b - c[2]) ** 2;
  const nearest = new Float64Array(points.length).fill(Infinity);
  while (centers.length < Math.min(5, points.length)) {
    const newest = centers[centers.length - 1];
    let best = points[0], score = -1;
    for (let i = 0; i < points.length; i++) {
      const p = points[i];
      nearest[i] = Math.min(nearest[i], distanceSquared(p, newest));
      const d = nearest[i] * Math.sqrt(p.weight);
      if (d > score) {
        score = d;
        best = p;
      }
    }
    centers.push([best.r, best.g, best.b]);
  }
  let masses: number[] = [];
  for (let iteration = 0; iteration < 8; iteration++) {
    const sums = centers.map(() => [0, 0, 0, 0]);
    for (const p of points) {
      let best = 0, distance = Infinity;
      for (let j = 0; j < centers.length; j++) {
        const d = distanceSquared(p, centers[j]);
        if (d < distance) {
          distance = d;
          best = j;
        }
      }
      const sum = sums[best];
      sum[0] += p.r * p.weight;
      sum[1] += p.g * p.weight;
      sum[2] += p.b * p.weight;
      sum[3] += p.weight;
    }
    masses = sums.map((s) => s[3]);
    let unchanged = true;
    for (let j = 0; j < sums.length; j++) {
      if (!masses[j]) continue;
      for (let channel = 0; channel < 3; channel++) {
        const value = sums[j][channel] / masses[j];
        if (value !== centers[j][channel]) unchanged = false;
        centers[j][channel] = value;
      }
    }
    if (unchanged) break;
  }
  const palette = centers
    .map((c, i) => ({
      hex:
        "#" +
        c.map((v) => Math.round(v).toString(16).padStart(2, "0")).join(""),
      weight: masses[i] / weight,
    }))
    .filter((c) => c.weight > 0)
    .sort((a, b) => b.weight - a.weight);
  const sat = saturation / weight,
    tone = warmth / weight;
  return {
    palette,
    brightness: brightness / weight,
    saturation: sat,
    warmth:
      sat < 0.12 || Math.abs(tone) < 0.06
        ? "neutral"
        : tone > 0
          ? "warm"
          : "cool",
  };
}

export class ImageProcessor {
  private cacheSizeBytes: number | null = null;
  invalidateCacheSize() {
    this.cacheSizeBytes = null;
  }
  private active = new Set<string>();
  private decodingPixels = 0;
  private decoded = new Set<() => void>();
  // Dimensions from the header avoid running two large decodes together even
  // when a compressed original takes very little disk space.
  private async reserveDecode(width: number, height: number, signal?: AbortSignal) {
    const budget = 16 * 1024 * 1024;
    const pixels = Math.min(budget, width * height || budget);
    while (this.decodingPixels + pixels > budget) {
      await new Promise<void>(resolve => this.decoded.add(resolve));
    }
    if (signal?.aborted) throw new Error("LOCAL_TASK_CANCELLED");
    this.decodingPixels += pixels;
    return () => {
      this.decodingPixels -= pixels;
      for (const wake of this.decoded) wake();
      this.decoded.clear();
    };
  }
  constructor(
    private catalog: Catalog,
    private dataDir: string,
  ) {
    // Only unfinished rows need an entry. Include the feature revision in the
    // index name so a future algorithm can find every image requiring an upgrade.
    const revision = ALGORITHM_VERSION.replaceAll("-", "_");
    catalog.db.exec(`CREATE INDEX IF NOT EXISTS files_pending_image_${revision} ON files(mtime_ms) WHERE ${pendingImage}`);
  }
  async process(fileId: string, signal?:AbortSignal): Promise<ImageFeature> {
    if (this.active.has(fileId)) throw new Error("Image is already processing");
    this.active.add(fileId);
    try {
      return await this.processImage(fileId,signal);
    } finally {
      this.active.delete(fileId);
    }
  }
  private async processImage(fileId: string,signal?:AbortSignal): Promise<ImageFeature> {
    const { original, before } = await resolveIndexedOriginal(this.catalog, fileId);
    // Recently written and index-stale files must be rescanned or retried after settling.
    if (Date.now() - before.mtimeMs < 250)
      throw new Error("Original is not stable yet");
    const key =
      createHash("sha256")
        .update(`${fileId}:${before.size}:${before.mtimeMs}:${ALGORITHM_VERSION}`)
        .digest("hex") + ".webp";
    const cache = this.catalog.cacheDirectory;
    await mkdir(cache, { recursive: true });
    const temp = path.join(cache, `${key}.${process.pid}.tmp`);
    let releaseDecode: (() => void) | undefined;
    try {
      const image = sharp(original, {
        limitInputPixels: 268402689,
        sequentialRead: true,
      })
        .rotate()
        .toColourspace("srgb");
      const metadata = await image.metadata();
      releaseDecode = await this.reserveDecode(metadata.width, metadata.height, signal);
      const { data, info } = await image
        .clone()
        .resize(128, 128, { fit: "inside", withoutEnlargement: true })
        .ensureAlpha()
        .raw()
        .toBuffer({ resolveWithObject: true });
      const analysis = analyzePixels(data, info.channels);
      const thumbnail = await image
        .clone()
        .resize(480, 480, { fit: "inside", withoutEnlargement: true })
        .webp({ quality: 82 })
        .toFile(temp);
      const after = await stat(original);
      const current = this.catalog.db.prepare("SELECT bytes,mtime_ms,identity FROM files_visible WHERE id=?").get(fileId) as
        { bytes: number; mtime_ms: number; identity: string | null } | undefined;
      if (
        before.size !== after.size ||
        before.mtimeMs !== after.mtimeMs ||
        before.ino !== after.ino ||
        !current || current.bytes !== before.size || current.mtime_ms !== before.mtimeMs ||
        (current.identity !== null && current.identity !== `${after.dev}:${after.ino}`)
      )
        throw new Error("Original changed while processing");
      const swap =
        metadata.orientation !== undefined && metadata.orientation >= 5;
      const feature: ImageFeature = {
        width: (swap ? metadata.height : metadata.width)!,
        height: (swap ? metadata.width : metadata.height)!,
        format: metadata.format ?? path.extname(original).slice(1),
        thumbnailKey: key,
        ...analysis,
        algorithmVersion: ALGORITHM_VERSION,
      };
      if (!feature.width || !feature.height)
        throw new Error("Image dimensions unavailable");
      if(signal?.aborted)throw new Error('LOCAL_TASK_CANCELLED');
      let replacedBytes = 0;
      if (this.cacheSizeBytes !== null) {
        try { replacedBytes = (await stat(path.join(cache, key))).size; }
        catch (error) { if ((error as NodeJS.ErrnoException).code !== "ENOENT") throw error; }
      }
      await rename(temp, path.join(cache, key));
      if (this.cacheSizeBytes !== null)
        this.cacheSizeBytes += thumbnail.size - replacedBytes;
      if(signal?.aborted)throw new Error('LOCAL_TASK_CANCELLED');
      this.catalog.db.transaction(() => {
        this.catalog.db
          .prepare(
            "UPDATE files SET cache_evicted=0,width=?,height=?,format=?,thumbnail_key=?,feature_version=?,processing_error=NULL WHERE id=?",
          )
          .run(
            feature.width,
            feature.height,
            feature.format,
            key,
            ALGORITHM_VERSION,
            fileId,
          );
        this.catalog.db
          .prepare(
            `INSERT INTO features(file_id,palette_json,brightness,saturation,warmth,algorithm_version) VALUES(?,?,?,?,?,?) ON CONFLICT(file_id) DO UPDATE SET palette_json=excluded.palette_json,brightness=excluded.brightness,saturation=excluded.saturation,warmth=excluded.warmth,algorithm_version=excluded.algorithm_version`,
          )
          .run(
            fileId,
            JSON.stringify(feature.palette),
            feature.brightness,
            feature.saturation,
            feature.warmth,
            ALGORITHM_VERSION,
          );
      })();
      return feature;
    } finally {
      releaseDecode?.();
      await rm(temp, { force: true });
    }
  }
  async processPending(
    options: { limit?: number; signal?: AbortSignal } = {},
  ): Promise<{ processed: number; failed: number }> {
    const pending = this.catalog.db
      .prepare(
        `SELECT f.id FROM files_visible f JOIN roots r ON r.id=f.root_id WHERE ${pendingImage} AND NOT EXISTS(SELECT 1 FROM auto_new_images a WHERE a.file_id=f.id AND a.status='waiting') AND NOT EXISTS(SELECT 1 FROM local_cancelled_images x WHERE x.file_id=f.id AND x.bytes=f.bytes AND x.mtime_ms=f.mtime_ms) AND f.mtime_ms<=? AND r.status<>'offline' LIMIT ?`,
      )
      .all(
        Date.now() - 250,
        Math.max(0, options.limit ?? 100),
      ) as Array<{ id: string }>;
    let processed = 0, failed = 0, next = 0;
    const recordError = this.catalog.db.prepare("UPDATE files SET processing_error=? WHERE id=?");
    const worker = async () => {
      while (next < pending.length && !options.signal?.aborted) {
        const file = pending[next++];
        try {
          await this.process(file.id, options.signal);
          processed++;
        } catch (error) {
          if (options.signal?.aborted) break;
          failed++;
          recordError.run(String(error), file.id);
        }
      }
    };
    // Keep the remaining libuv capacity available for original-file reads and UI requests.
    const workers = Array.from({ length: Math.min(2, pending.length) }, worker);
    for (const result of await Promise.allSettled(workers))
      if (result.status === "rejected") throw result.reason;
    return { processed, failed };
  }
  retryFailed(fileIds?: string[]): number {
    if (fileIds)
      return this.catalog.db.transaction(() =>
        fileIds.reduce(
          (count, id) =>
            count +
            this.catalog.db
              .prepare(
                "UPDATE files SET processing_error=NULL,cache_evicted=0 WHERE id=? AND (processing_error IS NOT NULL OR cache_evicted=1)",
              )
              .run(id).changes,
          0,
        ),
      )();
    return this.catalog.db
      .prepare(
        "UPDATE files SET processing_error=NULL,cache_evicted=0 WHERE processing_error IS NOT NULL OR cache_evicted=1",
      )
      .run().changes;
  }
  async trimCache(
    maxBytes: number,
  ): Promise<{ removed: number; bytes: number; remainingBytes: number }> {
    if (!Number.isFinite(maxBytes) || maxBytes < 0)
      throw new Error("Invalid cache capacity");
    if (this.cacheSizeBytes !== null && this.cacheSizeBytes <= maxBytes)
      return { removed: 0, bytes: 0, remainingBytes: this.cacheSizeBytes };
    const directory = this.catalog.cacheDirectory;
    let names: string[];
    try {
      names = await readdir(directory);
    } catch (error) {
      if ((error as NodeJS.ErrnoException).code === "ENOENT")
        return { removed: 0, bytes: 0, remainingBytes: 0 };
      throw error;
    }
    const entries: Array<{ key: string; bytes: number; mtime: number }> = [];
    const keys = names.filter(key => /^[a-f0-9]{64}\.webp$/.test(key));
    for (let i = 0; i < keys.length; i += 32) {
      const batch = keys.slice(i, i + 32);
      const stats = await Promise.allSettled(batch.map(key => stat(path.join(directory, key))));
      for (let j = 0; j < batch.length; j++) {
        const found = stats[j];
        if (found.status === "rejected") {
          if ((found.reason as NodeJS.ErrnoException).code === "ENOENT") continue;
          throw found.reason;
        }
        if (found.value.isFile())
          entries.push({ key: batch[j], bytes: found.value.size, mtime: found.value.mtimeMs });
      }
    }
    let remainingBytes = entries.reduce((sum, e) => sum + e.bytes, 0),
      removed = 0,
      bytes = 0;
    if (remainingBytes <= maxBytes) {
      this.cacheSizeBytes = remainingBytes;
      return { removed, bytes, remainingBytes };
    }
    const references = this.catalog.db.prepare("SELECT id FROM files_visible WHERE thumbnail_key=?");
    const evict = this.catalog.db.prepare("UPDATE files SET thumbnail_key=NULL,cache_evicted=1 WHERE thumbnail_key=?");
    for (const entry of entries.sort((a, b) => a.mtime - b.mtime)) {
      if (remainingBytes <= maxBytes) break;
      if (this.active.size) {
        const files = references.all(entry.key) as Array<{ id: string }>;
        if (files.some(file => this.active.has(file.id))) continue;
      }
      await rm(path.join(directory, entry.key), { force: true });
      evict.run(entry.key);
      removed++;
      bytes += entry.bytes;
      remainingBytes -= entry.bytes;
    }
    this.cacheSizeBytes = remainingBytes;
    return { removed, bytes, remainingBytes };
  }
}
