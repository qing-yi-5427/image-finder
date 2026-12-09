import {hasDotDirectory} from "./directory-policy.js";
import type { Stats } from "node:fs";
import { randomUUID } from "node:crypto";
import { readdir, realpath, stat } from "node:fs/promises";
import path from "node:path";
import type { Catalog } from "./catalog.js";
import type { LibraryRoot, ScanResult } from "../contracts.js";
import { userError } from "../user-errors.js";

const supported = new Set([
  ".jpg",
  ".jpeg",
  ".png",
  ".webp",
  ".avif",
  ".gif",
  ".tif",
  ".tiff",
]);
export function identifyArtwork(filename: string): {
  artworkId: string | null;
  page: number | null;
  candidateArtworkId: string | null;
} {
  const name = path.posix.parse(filename.replace(/\\/g, "/")).name;
  const match = /^([0-9]{5,12})_p([0-9]+)(?: \([1-9][0-9]*\))?$/.exec(name);
  if (match && Number.isSafeInteger(Number(match[2])))
    return {
      artworkId: match[1],
      page: Number(match[2]),
      candidateArtworkId: null,
    };
  return {
    artworkId: null,
    page: null,
    candidateArtworkId: /^[0-9]{5,12}$/.test(name) ? name : null,
  };
}
function contained(root: string, target: string) {
  const relative = path.relative(root, target);
  return (
    relative !== "" &&
    relative !== ".." &&
    !relative.startsWith(`..${path.sep}`) &&
    !path.isAbsolute(relative)
  );
}
/** Resolves only an indexed, regular original inside its real library root. */
export async function safeResolve(
  catalog: Catalog,
  fileId: string,
): Promise<string> {
  return (await resolveIndexedOriginal(catalog, fileId)).original;
}

export async function resolveIndexedOriginal(catalog: Catalog, fileId: string) {
  const indexed = catalog.db.prepare(
    "SELECT r.path rootPath,f.relative_path relativePath,f.bytes,f.mtime_ms mtimeMs,f.identity FROM files_visible f JOIN roots r ON r.id=f.root_id WHERE f.id=?",
  );
  type IndexedFile = { rootPath: string; relativePath: string; bytes: number; mtimeMs: number; identity: string | null };
  const file = indexed.get(fileId) as IndexedFile | undefined;
  if (!file) throw new Error("FILE_NOT_FOUND");
  if (
    path.isAbsolute(file.relativePath) ||
    !contained(
      path.resolve(file.rootPath),
      path.resolve(file.rootPath, file.relativePath),
    )
  )
    throw new Error("Unsafe original path");
  let actualRoot: string;
  try {
    actualRoot = await realpath(file.rootPath);
  } catch (error) {
    if (
      ["ENOENT", "ENOTDIR"].includes(
        (error as NodeJS.ErrnoException).code ?? "",
      )
    )
      throw new Error("原目录已离线，请检查磁盘连接，或在原目录页重新定位。");
    throw error;
  }
  let actualFile: string;
  try {
    actualFile = await realpath(path.resolve(file.rootPath, file.relativePath));
  } catch (error) {
    if (
      ["ENOENT", "ENOTDIR"].includes(
        (error as NodeJS.ErrnoException).code ?? "",
      )
    )
      throw new Error(
        "这张原图已不存在或已移动，请重新扫描目录确认；收藏、标签等整理信息仍保留。",
      );
    throw error;
  }
  if (!contained(actualRoot, actualFile))
    throw new Error("Original escapes library root");
  if (catalog.isManagedPath(actualFile))
    throw new Error("Data files are not originals");
  const info = await stat(actualFile);
  if (!info.isFile()) throw new Error("Original is not a regular file");
  const current = indexed.get(fileId) as IndexedFile | undefined;
  if (!current) throw new Error("FILE_NOT_FOUND");
  if (
    info.size !== file.bytes ||
    info.mtimeMs !== file.mtimeMs ||
    current.rootPath !== file.rootPath || current.relativePath !== file.relativePath ||
    current.bytes !== file.bytes || current.mtimeMs !== file.mtimeMs ||
    (current.identity && current.identity !== `${info.dev}:${info.ino}`)
  )
    throw new Error("Original no longer matches indexed file; rescan required");
  return { original: actualFile, before: info };
}

export class Scanner {
  constructor(private catalog: Catalog, private hooks: {observed?:(rootId:string,fileId:string,isNew:boolean,bytes:number,mtimeMs:number)=>void;scanned?:(rootId:string,result:ScanResult)=>void} = {}) {}
  async scan(
    rootId: string,
    options: {
      limit?: number;
      signal?: AbortSignal;
      onProgress?: (result: ScanResult) => void;
    } = {},
  ): Promise<ScanResult> {
    const started = Date.now();
    const result: ScanResult = {
      discovered: 0,
      added: 0,
      changed: 0,
      missing: 0,
      errors: [],
      complete: true,
      elapsedMs: 0,
    };
    const root = this.catalog.getRoot(rootId);
    const excluded = this.catalog.managedPathExclusion();
    if(hasDotDirectory(root.path))throw new Error("EXCLUDED_DIRECTORY");
    if (excluded(root.path))
      throw new Error("SOURCE_DATA_OVERLAP");
    const scanId = randomUUID();
    try {
      if (!(await stat(root.path)).isDirectory())
        throw new Error("原目录不是文件夹，请重新定位。");
    } catch (error) {
      this.catalog.db
        .prepare("UPDATE roots SET status='offline' WHERE id=?")
        .run(rootId);
      return {
        ...result,
        complete: false,
        errors: [
          `原目录无法访问，请检查磁盘连接或重新定位。${userError(error)}`,
        ],
        elapsedMs: Date.now() - started,
      };
    }
    const db = this.catalog.db;
    type Previous = {
      rowid: number;
      id: string;
      bytes: number;
      mtime_ms: number;
      identity: string | null;
      missing: number;
    };
    const existing = db.prepare(
      "SELECT rowid,id,bytes,mtime_ms,identity,missing FROM files WHERE root_id=? AND relative_path=?",
    );
    const byIdentity = db.prepare(
      "SELECT id,relative_path FROM files_visible WHERE root_id=? AND identity=? AND bytes=? AND mtime_ms=? LIMIT 2",
    );
    const insert = db.prepare(
      "INSERT INTO files(id,root_id,relative_path,bytes,mtime_ms,identity,added_at,last_seen_scan,artwork_id,page,candidate_artwork_id,format) VALUES(?,?,?,?,?,?,?,?,?,?,?,?)",
    );
    const move = db.prepare(
      "UPDATE files SET relative_path=?,artwork_id=?,page=?,candidate_artwork_id=? WHERE id=?",
    );
    const changed = db.prepare(
      "UPDATE files SET bytes=?,mtime_ms=?,identity=?,missing=0,width=NULL,height=NULL,thumbnail_key=NULL,feature_version=NULL,processing_error=NULL,cache_evicted=0 WHERE id=?",
    );
    const clearFeatures = db.prepare("DELETE FROM features WHERE file_id=?");
    const foundAgain = db.prepare("UPDATE files SET missing=0 WHERE id=?");
    // A scan-local rowid set avoids rewriting every unchanged file and its indexes.
    // Incomplete scans discard their set without marking anything missing.
    const observedRows = "scan_observed_" + scanId.replaceAll("-", "");
    db.exec(
      "CREATE TEMP TABLE " + observedRows + "(file_rowid INTEGER PRIMARY KEY)",
    );
    const queue = [root.path];
    const limit =
      options.limit === undefined ? Infinity : Math.max(0, options.limit);
    try {
      const seen = db.prepare(
        "INSERT OR IGNORE INTO " + observedRows + " VALUES(?)",
      );
      type Candidate = { id: string; relative_path: string };
      type Sample = {
        relative: string;
        info: Stats;
        identity: string;
        old?: Previous;
        candidate?: Candidate;
        priorGone?: boolean;
      };
      const singleCandidate = (identity: string, info: Stats) => {
        if (info.nlink !== 1 || info.ino === 0) return;
        const matches = byIdentity.all(
          rootId,
          identity,
          info.size,
          info.mtimeMs,
        ) as Candidate[];
        if (matches.length === 1) return matches[0];
      };
      const inspect = (
        paths: string[],
        samples: PromiseSettledResult<Stats>[],
      ) =>
        samples.map((sample, i): Sample | undefined => {
          if (sample.status === "rejected") return;
          const info = sample.value;
          const relative = path.relative(root.path, paths[i]);
          const identity = info.dev + ":" + info.ino;
          const old = existing.get(rootId, relative) as Previous | undefined;
          const candidate = old ? undefined : singleCandidate(identity, info);
          return { relative, info, identity, old, candidate };
        });
      const indexFile = (sample: Sample, probed: boolean) => {
        const { relative, info, identity, candidate } = sample;
        // Re-read rows after yielding for potentially slow original-path lookups.
        let old = probed
          ? (existing.get(rootId, relative) as Previous | undefined)
          : sample.old;
        if (!old && candidate && sample.priorGone) {
          const current = singleCandidate(identity, info);
          if (
            current?.id === candidate.id &&
            current.relative_path === candidate.relative_path
          ) {
            old = existing.get(rootId, candidate.relative_path) as Previous;
            const source = identifyArtwork(relative);
            move.run(
              relative,
              source.artworkId,
              source.page,
              source.candidateArtworkId,
              old.id,
            );
          }
        }
        if (!old) {
          const source = identifyArtwork(relative);
          const fileId = randomUUID();
          const ext = path.extname(relative).slice(1).toLowerCase();
          const inserted = insert.run(
            fileId,
            rootId,
            relative,
            info.size,
            info.mtimeMs,
            identity,
            Date.now(),
            scanId,
            source.artworkId,
            source.page,
            source.candidateArtworkId,
            ext === "jpg" ? "jpeg" : ext,
          );
          seen.run(inserted.lastInsertRowid);
          result.added++;
          this.hooks.observed?.(rootId, fileId, true, info.size, info.mtimeMs);
        } else {
          seen.run(old.rowid);
          if (
            old.bytes !== info.size ||
            old.mtime_ms !== info.mtimeMs ||
            old.identity !== identity
          ) {
            changed.run(info.size, info.mtimeMs, identity, old.id);
            clearFeatures.run(old.id);
            result.changed++;
            this.hooks.observed?.(
              rootId,
              old.id,
              false,
              info.size,
              info.mtimeMs,
            );
          } else if (old.missing) {
            foundAgain.run(old.id);
          }
        }
      };
      const writeBatch = (
        paths: string[],
        samples: PromiseSettledResult<Stats>[],
        indexed: (Sample | undefined)[],
        probed: boolean,
      ) => {
        for (let i = 0; i < paths.length; i++) {
          if (options.signal?.aborted || result.discovered >= limit)
            return false;
          const sample = samples[i];
          try {
            if (sample.status === "rejected") throw sample.reason;
            indexFile(indexed[i]!, probed);
            result.discovered++;
            if (result.discovered % 128 === 0)
              options.onProgress?.({
                ...result,
                errors: [...result.errors],
                elapsedMs: Date.now() - started,
              });
          } catch (error) {
            result.errors.push(
              "无法读取图片 " + paths[i] + "：" + userError(error),
            );
            result.complete = false;
          }
        }
        return true;
      };
      const prepareBatch = db.transaction(
        (paths: string[], samples: PromiseSettledResult<Stats>[]) => {
          const indexed = inspect(paths, samples);
          const moves = indexed.filter(
            (entry): entry is Sample & { candidate: Candidate } =>
              !!entry?.candidate,
          );
          return {
            indexed,
            moves,
            complete:
              moves.length > 0 || writeBatch(paths, samples, indexed, false),
          };
        },
      );
      const writeProbed = db.transaction(writeBatch);
      outer: while (queue.length) {
        if (options.signal?.aborted) {
          result.complete = false;
          break;
        }
        const directory = queue.pop()!;
        if (excluded(directory)) continue;
        let entries;
        try {
          entries = await readdir(directory, { withFileTypes: true });
        } catch (error) {
          result.errors.push(
            "无法读取子目录 " + directory + "：" + userError(error),
          );
          result.complete = false;
          continue;
        }
        // Bound filesystem work and release the SQLite writer between batches.
        for (let offset = 0; offset < entries.length; ) {
          const step = Math.min(
            64,
            Math.max(1, Math.ceil(limit - result.discovered)),
          );
          const chunk = entries.slice(offset, offset + step);
          offset += chunk.length;
          const paths: string[] = [];
          for (const entry of chunk) {
            if (entry.isSymbolicLink()) continue;
            if (entry.isDirectory() && !entry.name.startsWith("."))
              queue.push(path.join(directory, entry.name));
            if (
              entry.isFile() &&
              supported.has(path.extname(entry.name).toLowerCase())
            )
              paths.push(path.join(directory, entry.name));
          }
          if (!paths.length) continue;
          if (options.signal?.aborted || result.discovered >= limit) {
            result.complete = false;
            break outer;
          }
          const samples = await Promise.allSettled(
            paths.map((file) => stat(file)),
          );
          const batch = prepareBatch(paths, samples);
          if (batch.moves.length) {
            // Probe all candidate predecessors without holding the SQLite writer
            // or blocking IPC while a removable/network source responds.
            await Promise.all(
              batch.moves.map(async (entry) => {
                try {
                  await stat(
                    path.join(root.path, entry.candidate.relative_path),
                  );
                } catch (error) {
                  entry.priorGone =
                    (error as NodeJS.ErrnoException).code === "ENOENT";
                }
              }),
            );
            batch.complete = writeProbed(paths, samples, batch.indexed, true);
          }
          if (!batch.complete) {
            result.complete = false;
            break outer;
          }
        }
      }
      if (result.complete && !options.signal?.aborted) {
        result.missing = db
          .prepare(
            "UPDATE files SET missing=1 WHERE root_id=? AND missing=0 AND rowid NOT IN (SELECT file_rowid FROM " +
              observedRows +
              ")",
          )
          .run(rootId).changes;
      } else {
        result.complete = false;
      }
    } finally {
      db.exec("DROP TABLE " + observedRows);
    }
    this.catalog.db
      .prepare("UPDATE roots SET status=?,last_scan_at=? WHERE id=?")
      .run(result.complete ? "online" : "partial", Date.now(), rootId);
    result.elapsedMs = Date.now() - started;
    this.hooks.scanned?.(rootId,result);
    return result;
  }
  async relocateRoot(rootId: string, newPath: string): Promise<LibraryRoot> {
    const root = this.catalog.getRoot(rootId);
    let target: string;
    try {
      target = await realpath(newPath);
      if (!(await stat(target)).isDirectory())
        throw new Error("所选位置不是文件夹，请重新选择原目录。");
    } catch (error) {
      if (
        ["ENOENT", "ENOTDIR"].includes(
          (error as NodeJS.ErrnoException).code ?? "",
        )
      )
        throw new Error(
          "所选目录当前不可用，请检查磁盘连接或文件夹位置后重试。",
        );
      throw error;
    }
    this.catalog.validateRoot(target, rootId);
    const duplicate = this.catalog.db
      .prepare("SELECT id FROM roots WHERE path=? AND id<>?")
      .get(target, rootId);
    if (duplicate) throw new Error("Directory is already indexed");
    // Re-selecting the same canonical directory is a reconnect, not a migration.
    // A stale missing=0 row must not block reconciliation of that directory.
    let previous = path.resolve(root.path);
    try {
      previous = await realpath(root.path);
    } catch (error) {
      if (
        !["ENOENT", "ENOTDIR"].includes(
          (error as NodeJS.ErrnoException).code ?? "",
        )
      )
        throw error;
    }
    const sameRoot = path.relative(previous, target) === "";
    if (!sameRoot && contained(previous, target))
      throw new Error(
        `当前关联的是 ${root.path}；所选 ${target} 是它的子文件夹。请选原目录根文件夹，重新定位用于关联整个原目录移动后的新位置。原有索引已保留。`,
      );
    for(const row of this.catalog.db.prepare("SELECT relative_path FROM files WHERE root_id=?").all(rootId) as any[])if(String(row.relative_path).replace(/\\/g,"/").split("/").some(p=>p===".."))throw new Error("路径超出原目录");
    // Require three matches (or every not-yet-missing row in a smaller library).
    // Read bounded batches before awaiting filesystem I/O; never retain an active
    // SQLite cursor while another service operation can use the connection.
    const count = this.catalog.db
      .prepare("SELECT COUNT(*) n FROM files_visible WHERE root_id=? AND missing=0")
      .get(rootId) as { n: number };
    const required = Math.min(3, count.n);
    const batch = this.catalog.db.prepare(
      "SELECT relative_path,bytes,mtime_ms FROM files_visible WHERE root_id=? AND missing=0 AND (? IS NULL OR relative_path>?) ORDER BY relative_path LIMIT 128",
    );
    let after: string | null = null;
    let matched = 0;
    while (!sameRoot && matched < 20) {
      const samples = batch.all(rootId, after, after) as Array<{
        relative_path: string;
        bytes: number;
        mtime_ms: number;
      }>;
      if (!samples.length) break;
      after = samples.at(-1)!.relative_path;
      for (const sample of samples) {
        const candidate = path.resolve(target, sample.relative_path);
        if (
          path.isAbsolute(sample.relative_path) ||
          !contained(target, candidate)
        )
          throw new Error(
            "索引中的图片路径超出原目录，无法安全关联。原有索引已保留。",
          );
        let actual: string;
        let info: Awaited<ReturnType<typeof stat>>;
        try {
          actual = await realpath(candidate);
          if (!contained(target, actual))
            throw new Error(
              "所选目录中的图片链接指向目录外，无法安全关联。原有索引已保留。",
            );
          info = await stat(actual);
        } catch (error) {
          if (
            ["ENOENT", "ENOTDIR"].includes(
              (error as NodeJS.ErrnoException).code ?? "",
            )
          )
            continue;
          throw error;
        }
        if (
          !info.isFile() ||
          info.size !== sample.bytes ||
          info.mtimeMs !== sample.mtime_ms
        )
          throw new Error(
            `所选目录与原索引不匹配（${sample.relative_path}）。请确认选择了原目录；原有索引已保留。`,
          );
        matched++;
        if (matched === 20) break;
      }
    }
    if (!sameRoot && (required === 0 || matched < required))
      throw new Error(
        `无法确认这是原目录：找到 ${matched} 张匹配图片，至少需要 ${required || 1} 张。请检查所选目录及原文件；原有索引已保留。`,
      );
    this.catalog.db
      .prepare("UPDATE roots SET path=?,status='partial' WHERE id=?")
      .run(target, rootId);
    return this.catalog.getRoot(rootId);
  }
}
