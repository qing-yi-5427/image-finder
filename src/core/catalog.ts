import {AUTO_NEW_SCHEMA} from "./auto-new-images.js";
import {dataPathExclusion} from "./data-path.js";
import {visibleFilesView,hasDotDirectory,excludedDirectorySql,excludedFileSql} from "./directory-policy.js";
import {removeExcludedDirectoryRecords} from "./directory-migration.js";
import {hideManagedDataDirectory} from "./managed-data.js";
import {
  AI_EFFECTIVE_SCHEMA,
  automaticCandidateSelect,
  WD_AUTO_GENERAL,
  WD_AUTO_CHARACTER,
  type AutoTagScope,
} from "./ai-effective.js";
import Database from "better-sqlite3";
import { DatabaseReadCache, databaseRevision } from "./database-read-cache.js";
import { mkdirSync, realpathSync } from "node:fs";
import { writeFile, realpath, lstat, mkdir, rm } from "node:fs/promises";
import path from "node:path";
import { hash, randomUUID } from "node:crypto";
import { supportsFavoritePatch, type FavoritePatch } from "../contracts.js";
import type {
  ArtworkPayload,
  FileItem,
  Filter,
  LibraryRoot,
  QueryRequest,
  QueryResult,
  TagCategory,
} from "../contracts.js";
import { safeResolve } from "./filesystem.js";
import { deltaE } from "./images.js";
import { directoryPath } from "../directory-path.js";

export const normalize = (s: string) =>
  /^[\x00-\x7f]*$/.test(s) ? s.trim().toLowerCase() : s.normalize("NFKC").trim().toLocaleLowerCase("und");
const id = () => randomUUID();
const clamp = (
  n: number | undefined,
  min: number,
  max: number,
  fallback: number,
) => Math.max(min, Math.min(max, n ?? fallback));
export class Catalog {
  // SQLite's data_version is comparable only within one connection.
  private readonly connectionId = randomUUID();
  revision(value = databaseRevision(this.db)) {
    return `${this.connectionId}:${value.local}:${value.external}`;
  }
  cacheDirectory: string;
  managedPathExclusion(){return dataPathExclusion(this.dataDir, this.cacheDirectory);}
  isManagedPath(target:string){return this.managedPathExclusion()(target);}
  private readonly statsCounts: DatabaseReadCache<null, {files: number; features: number}>;
  private readonly keywordIds: DatabaseReadCache<string, string | null>;
  private readonly countCache: DatabaseReadCache<string, number>;
  private aiScores: Map<string, number> | null = null;
  readonly db: Database.Database;
  readonly dataDir: string;
  readonly dataDirectoryWarning:string|null;
  readonly directoryMigration:{removed:number;backup:string|null};
  constructor(dataDir: string) {
    this.dataDir = path.resolve(dataDir);
    this.cacheDirectory=path.join(this.dataDir,"thumbnails");
    mkdirSync(this.dataDir, { recursive: true });
    this.dataDirectoryWarning=hideManagedDataDirectory(this.dataDir);
    this.db = new Database(path.join(this.dataDir, "catalog.sqlite"));
    this.countCache = new DatabaseReadCache(this.db);
    this.keywordIds = new DatabaseReadCache(this.db);
    this.statsCounts = new DatabaseReadCache(this.db);
    this.db.function("normalize_text", { deterministic: true }, (value) =>
      normalize(String(value ?? "")),
    );
    // Keep hot palette distances across repeated pages. The serialized palette, target and threshold
    // completely determine the distance, including after a rescan, restore, or external write.
    const paletteDistances = new Map<string, {target: string; threshold: number; distance: number}>();
    this.db.function(
      "palette_distance",
      { deterministic: true },
      (palette, hex, minWeight) => {
        if (!palette) return null;
        const json = String(palette), target = String(hex), threshold = Number(minWeight);
        const previous = paletteDistances.get(json);
        if (previous?.target === target && previous.threshold === threshold) return previous.distance;
        let distance = 1000;
        for (const color of JSON.parse(json)) {
          if (color.weight >= threshold) distance = Math.min(distance, deltaE(target, color.hex));
        }
        // Five-colour palettes are small; oversized imported records can still be searched.
        if (previous || (paletteDistances.size < 4096 && json.length <= 512))
          paletteDistances.set(json, {target, threshold, distance});
        return distance;
      },
    );
    this.db.pragma("journal_mode = WAL");
    this.db.pragma("synchronous = NORMAL");
    this.db.pragma("foreign_keys = ON");
    this.db.pragma("busy_timeout = 5000");
    this.db.function(
      "ai_similarity",
      (fileId) => this.aiScores?.get(String(fileId)) ?? null,
    );
    // The jobs and coverage queries independently verify the same on-disk fingerprints.
    const fingerprints = new Map<string, string>();
    this.db.function("ai_fingerprint", { deterministic: true }, (id, bytes, mtime) => {
      const input = `${id}:${bytes}:${mtime}`;
      const cached = fingerprints.get(input);
      if (cached !== undefined) return cached;
      const digest = hash("sha256", input, "hex");
      if (input.length <= 256) {
        if (fingerprints.size >= 8192) fingerprints.clear();
        fingerprints.set(input, digest);
      }
      return digest;
    });
    this.db.exec(`
  CREATE TABLE IF NOT EXISTS roots(id TEXT PRIMARY KEY,path TEXT NOT NULL UNIQUE,status TEXT NOT NULL DEFAULT 'online',created_at INTEGER NOT NULL,last_scan_at INTEGER);
  CREATE TABLE IF NOT EXISTS files(id TEXT PRIMARY KEY,root_id TEXT NOT NULL REFERENCES roots(id) ON DELETE CASCADE,relative_path TEXT NOT NULL,bytes INTEGER NOT NULL,mtime_ms REAL NOT NULL,identity TEXT,added_at INTEGER NOT NULL,last_seen_scan TEXT,missing INTEGER NOT NULL DEFAULT 0,artwork_id TEXT,page INTEGER,candidate_artwork_id TEXT,favorite INTEGER NOT NULL DEFAULT 0,rating INTEGER NOT NULL DEFAULT 0,width INTEGER,height INTEGER,format TEXT,thumbnail_key TEXT,feature_version TEXT,processing_error TEXT,UNIQUE(root_id,relative_path));
  CREATE TABLE IF NOT EXISTS creators(id TEXT PRIMARY KEY,name TEXT NOT NULL);
  CREATE TABLE IF NOT EXISTS artworks(id TEXT PRIMARY KEY,title TEXT NOT NULL,creator_id TEXT NOT NULL REFERENCES creators(id),page_count INTEGER NOT NULL,published_at TEXT,fetched_at INTEGER NOT NULL);
  CREATE TABLE IF NOT EXISTS organization_undo(id TEXT PRIMARY KEY,scope_json TEXT NOT NULL,before_json TEXT NOT NULL,after_json TEXT NOT NULL);
  CREATE TABLE IF NOT EXISTS tag_undo(id TEXT PRIMARY KEY,scope_json TEXT NOT NULL,before_json TEXT NOT NULL,after_json TEXT NOT NULL);
  CREATE TABLE IF NOT EXISTS tags(id TEXT PRIMARY KEY,name TEXT NOT NULL,category TEXT NOT NULL);
  CREATE TABLE IF NOT EXISTS ai_reviews(file_id TEXT NOT NULL REFERENCES files(id) ON DELETE CASCADE,tag TEXT NOT NULL,action TEXT NOT NULL,tag_id TEXT REFERENCES tags(id),created_at INTEGER NOT NULL,PRIMARY KEY(file_id,tag));
  CREATE TABLE IF NOT EXISTS ai_lexicon(tag TEXT PRIMARY KEY,display_name TEXT NOT NULL);
  CREATE TABLE IF NOT EXISTS tag_aliases(alias_key TEXT PRIMARY KEY,alias TEXT NOT NULL,tag_id TEXT NOT NULL REFERENCES tags(id) ON DELETE CASCADE);
  CREATE TABLE IF NOT EXISTS artwork_tags(artwork_id TEXT NOT NULL REFERENCES artworks(id) ON DELETE CASCADE,tag_id TEXT NOT NULL REFERENCES tags(id),raw_name TEXT NOT NULL,translation TEXT,PRIMARY KEY(artwork_id,raw_name));
  CREATE TABLE IF NOT EXISTS danbooru_tags(file_id TEXT NOT NULL REFERENCES files(id) ON DELETE CASCADE,raw_name TEXT NOT NULL,tag_id TEXT NOT NULL REFERENCES tags(id),category TEXT NOT NULL,post_id INTEGER NOT NULL,PRIMARY KEY(file_id,raw_name));
  CREATE INDEX IF NOT EXISTS danbooru_tags_tag ON danbooru_tags(tag_id,file_id);
  CREATE TABLE IF NOT EXISTS local_cancelled_images(file_id TEXT PRIMARY KEY REFERENCES files(id) ON DELETE CASCADE,bytes INTEGER NOT NULL,mtime_ms REAL NOT NULL);
  CREATE TABLE IF NOT EXISTS local_cancelled_roots(root_id TEXT PRIMARY KEY REFERENCES roots(id) ON DELETE CASCADE);
  CREATE TRIGGER IF NOT EXISTS danbooru_invalidate_changed_file AFTER UPDATE OF bytes,mtime_ms,identity ON files WHEN OLD.bytes<>NEW.bytes OR OLD.mtime_ms<>NEW.mtime_ms OR OLD.identity IS NOT NEW.identity BEGIN DELETE FROM danbooru_tags WHERE file_id=NEW.id; END;
  CREATE TABLE IF NOT EXISTS file_tag_overrides(file_id TEXT NOT NULL REFERENCES files(id) ON DELETE CASCADE,tag_id TEXT NOT NULL REFERENCES tags(id),action TEXT NOT NULL CHECK(action IN ('add','exclude')),PRIMARY KEY(file_id,tag_id));
  CREATE TABLE IF NOT EXISTS collections(id TEXT PRIMARY KEY,name TEXT NOT NULL,kind TEXT NOT NULL CHECK(kind IN ('normal','smart')),filter_json TEXT,created_at INTEGER NOT NULL);
  CREATE TABLE IF NOT EXISTS collection_items(collection_id TEXT NOT NULL REFERENCES collections(id) ON DELETE CASCADE,file_id TEXT NOT NULL REFERENCES files(id) ON DELETE CASCADE,PRIMARY KEY(collection_id,file_id));
  CREATE TABLE IF NOT EXISTS jobs(id TEXT PRIMARY KEY,artwork_id TEXT NOT NULL UNIQUE,status TEXT NOT NULL,attempts INTEGER NOT NULL DEFAULT 0,priority INTEGER NOT NULL DEFAULT 0,next_run_at INTEGER NOT NULL DEFAULT 0,last_error TEXT,updated_at INTEGER NOT NULL);
  CREATE TABLE IF NOT EXISTS source_state(source TEXT PRIMARY KEY,paused INTEGER NOT NULL DEFAULT 0,pause_until INTEGER NOT NULL DEFAULT 0,reason TEXT);
  CREATE TABLE IF NOT EXISTS source_snapshots(id TEXT PRIMARY KEY,artwork_id TEXT NOT NULL,fetched_at INTEGER NOT NULL,raw_json TEXT NOT NULL);
  CREATE TABLE IF NOT EXISTS features(file_id TEXT PRIMARY KEY REFERENCES files(id) ON DELETE CASCADE,palette_json TEXT NOT NULL,brightness REAL NOT NULL,saturation REAL NOT NULL,warmth TEXT NOT NULL,algorithm_version TEXT NOT NULL);
  CREATE INDEX IF NOT EXISTS files_root ON files(root_id,missing); CREATE INDEX IF NOT EXISTS files_identity ON files(root_id,identity,bytes,mtime_ms); CREATE INDEX IF NOT EXISTS files_artwork ON files(artwork_id); CREATE INDEX IF NOT EXISTS files_added ON files(added_at DESC,id); CREATE INDEX IF NOT EXISTS files_dimensions ON files(height,width);
  CREATE INDEX IF NOT EXISTS artwork_tags_tag ON artwork_tags(tag_id,artwork_id); CREATE INDEX IF NOT EXISTS overrides_tag ON file_tag_overrides(tag_id,file_id,action); CREATE INDEX IF NOT EXISTS jobs_ready ON jobs(status,next_run_at,priority);
  CREATE INDEX IF NOT EXISTS files_visible_scope ON files(root_id,missing) WHERE NOT ${excludedFileSql("relative_path")};
  CREATE INDEX IF NOT EXISTS files_thumbnail_key ON files(thumbnail_key) WHERE thumbnail_key IS NOT NULL;
  CREATE INDEX IF NOT EXISTS files_unformatted ON files(root_id) WHERE format IS NULL;
  CREATE INDEX IF NOT EXISTS files_gallery_name ON files(relative_path COLLATE NOCASE,id);
  CREATE INDEX IF NOT EXISTS files_gallery_rating ON files(rating DESC,id);
  CREATE INDEX IF NOT EXISTS files_gallery_pixels ON files((width*height) DESC,id);
  CREATE INDEX IF NOT EXISTS files_gallery_favorites ON files(added_at DESC,id) WHERE favorite=1;
  CREATE INDEX IF NOT EXISTS files_directory_path ON files(root_id,replace(relative_path,char(92),'/') COLLATE NOCASE);
  CREATE INDEX IF NOT EXISTS artworks_creator ON artworks(creator_id,id);
  CREATE INDEX IF NOT EXISTS tag_aliases_tag ON tag_aliases(tag_id);
  CREATE INDEX IF NOT EXISTS tags_name ON tags(name,id);
  CREATE INDEX IF NOT EXISTS ai_reviews_accepted_tag ON ai_reviews(tag_id,file_id) WHERE action='accept';
  CREATE INDEX IF NOT EXISTS collection_items_file ON collection_items(file_id);
  PRAGMA user_version=1;`);
    this.db.exec(AUTO_NEW_SCHEMA);
    this.db.exec(visibleFilesView());
    this.db.exec("DROP VIEW IF EXISTS ai_auto_effective;DROP VIEW IF EXISTS ai_valid_runs;");
    this.db.exec(AI_EFFECTIVE_SCHEMA);
    if (
      !(this.db.pragma("table_info(files)") as any[]).some(
        (x) => x.name === "cache_evicted",
      )
    )
      this.db.exec(
        "ALTER TABLE files ADD COLUMN cache_evicted INTEGER NOT NULL DEFAULT 0",
      );
    this.db.exec(
      "UPDATE files SET format=CASE WHEN lower(relative_path) LIKE '%.jpg' OR lower(relative_path) LIKE '%.jpeg' THEN 'jpeg' WHEN lower(relative_path) LIKE '%.png' THEN 'png' ELSE format END WHERE format IS NULL AND (lower(relative_path) LIKE '%.jpg' OR lower(relative_path) LIKE '%.jpeg' OR lower(relative_path) LIKE '%.png')",
    );
    this.directoryMigration=removeExcludedDirectoryRecords(this.db,this.dataDir);
  }
  close() {
    if (this.db.open) this.db.close();
  }
  roots(): LibraryRoot[] {
    return this.db
      .prepare(
        `SELECT id,path,status,created_at createdAt,last_scan_at lastScanAt FROM roots WHERE NOT ${excludedDirectorySql("path")} ORDER BY created_at`,
      )
      .all() as LibraryRoot[];
  }
  getRoot(rootId: string): LibraryRoot {
    const r = this.db.prepare(`SELECT id,path,status,created_at createdAt,last_scan_at lastScanAt
      FROM roots WHERE id=? AND NOT ${excludedDirectorySql("path")}`).get(rootId) as LibraryRoot | undefined;
    if (!r) throw new Error("ROOT_NOT_FOUND");
    return r;
  }
  validateRoot(directory: string, exceptId?: string) {
    const canonical = (value: string) => {
      try {
        return realpathSync(value);
      } catch {
        return path.resolve(value);
      }
    };
    const target = canonical(directory);
    if(hasDotDirectory(path.resolve(directory))||hasDotDirectory(target))throw new Error("EXCLUDED_DIRECTORY");
    const overlaps = (a: string, b: string) => {
      const rel = path.relative(a, b);
      return (
        !path.isAbsolute(rel) &&
        rel !== ".." &&
        !rel.startsWith(".." + path.sep)
      );
    };
    const data = canonical(this.dataDir);
    // A source may contain the data directory; scanning explicitly excludes it.
    // The data directory itself (or its descendants) cannot become a source.
    if (overlaps(data, target)||overlaps(canonical(this.cacheDirectory),target)) throw new Error("SOURCE_DATA_OVERLAP");
    for (const root of this.roots()) {
      if (
        root.id !== exceptId &&
        (overlaps(canonical(root.path), target) ||
          overlaps(target, canonical(root.path)))
      )
        throw new Error("ROOT_OVERLAP");
    }
    return target;
  }
  addRoot(directory: string): LibraryRoot {
    const existing = this.roots().find(
      (x) =>
        path.resolve(x.path).toLowerCase() ===
        path.resolve(directory).toLowerCase(),
    );
    if (existing) return existing;
    directory = this.validateRoot(directory);
    const rootId = id();
    this.db
      .prepare("INSERT INTO roots(id,path,created_at) VALUES(?,?,?)")
      .run(rootId, path.resolve(directory), Date.now());
    return this.getRoot(rootId);
  }
  removeRoot(rootId: string) {
    this.db.prepare("DELETE FROM roots WHERE id=?").run(rootId);
  }
  async resolveOriginal(fileId: string) {
    return safeResolve(this, fileId);
  }
  private visibleByRoot() {
    // Root-first counting can use the partial (root_id,missing) index without evaluating paths per file.
    return ` FROM roots r CROSS JOIN files f ON f.root_id=r.id
      WHERE NOT ${excludedDirectorySql("r.path")} AND NOT ${excludedFileSql("f.relative_path")}`;
  }
  private selectSql(from = "files_visible f", extra = "") {
    return `SELECT f.id,f.root_id rootId,f.relative_path relativePath,f.bytes,f.mtime_ms mtimeMs,f.added_at addedAt,f.missing,f.artwork_id artworkId,f.page,f.candidate_artwork_id candidateArtworkId,f.favorite,f.rating,f.width,f.height,f.format,f.thumbnail_key thumbnailKey,a.title,c.name creatorName,z.palette_json paletteJson${extra} FROM ${from} LEFT JOIN artworks a ON a.id=f.artwork_id LEFT JOIN creators c ON c.id=a.creator_id LEFT JOIN features z ON z.file_id=f.id`;
  }
  private mapFile(row: any): FileItem {
    const { paletteJson, ...rest } = row;
    return {
      ...rest,
      missing: !!rest.missing,
      favorite: !!rest.favorite,
      ...(paletteJson ? { palette: JSON.parse(paletteJson) } : {}),
    };
  }
  getFile(fileId: string): FileItem {
    const row = this.db.prepare(this.selectSql() + " WHERE f.id=?").get(fileId);
    if (!row) throw new Error("FILE_NOT_FOUND");
    return this.mapFile(row);
  }
  detail(fileId: string) {
    const file = this.getFile(fileId);
    const row = this.db
      .prepare(
        "SELECT processing_error,feature_version,cache_evicted FROM files_visible WHERE id=?",
      )
      .get(fileId) as any;
    const source = this.db
      .prepare(
        "SELECT a.*,c.name creator_name FROM artworks a JOIN creators c ON c.id=a.creator_id WHERE a.id=?",
      )
      .get(file.artworkId) as any;
    const tags = (this.db.prepare(`
      WITH applicable(tag_id) AS (
        SELECT tag_id FROM artwork_tags WHERE artwork_id=?
        UNION SELECT tag_id FROM file_tag_overrides WHERE file_id=?
      )
      SELECT t.id,t.name,t.category,o.action override,
        (SELECT json_group_array(alias) FROM tag_aliases WHERE tag_id=t.id) aliasJson,
        (SELECT json_group_array(json_object('name',raw_name,'translation',translation))
           FROM artwork_tags WHERE artwork_id=? AND tag_id=t.id) sourceJson
      FROM applicable x CROSS JOIN tags t ON t.id=x.tag_id
      LEFT JOIN file_tag_overrides o ON o.file_id=? AND o.tag_id=t.id
      ORDER BY t.rowid`).all(file.artworkId, fileId, file.artworkId, fileId) as any[]).map(
      ({aliasJson, sourceJson, ...tag}) => {
        const rawSource = JSON.parse(sourceJson);
        const inherited = rawSource.length > 0;
        return {
          ...tag, inherited, effective: tag.override !== "exclude" && (inherited || tag.override === "add"),
          aliases: JSON.parse(aliasJson), rawSource,
        };
      },
    );
    return {
      ...file,
      root: this.getRoot(file.rootId),
      tags,
      processing: {
        status: row.processing_error
          ? "error"
          : file.thumbnailKey
            ? "ready"
            : row.cache_evicted
              ? "evicted"
              : "pending",
        error: row.processing_error,
        algorithmVersion: row.feature_version,
      },
      source: source
        ? {
            id: source.id,
            title: source.title,
            creatorId: source.creator_id,
            creatorName: source.creator_name,
            pageCount: source.page_count,
            publishedAt: source.published_at,
            fetchedAt: source.fetched_at,
            url: "https://www.pixiv.net/artworks/" + source.id,
          }
        : null,
    };
  }
  private requireVisibleFiles(idsJson: string) {
    const missing = this.db.prepare(`SELECT 1 FROM json_each(?) requested
      WHERE NOT EXISTS (SELECT 1 FROM files_visible f WHERE f.id=requested.value) LIMIT 1`).get(idsJson);
    if (missing) throw new Error("FILE_NOT_FOUND");
  }
  private setFileField(fileIds: string[], field: "favorite" | "rating", value: number) {
    if (!fileIds.length) return 0;
    const ids = JSON.stringify(fileIds);
    return this.db.transaction(() => {
      this.requireVisibleFiles(ids);
      this.db.prepare(`UPDATE files SET ${field}=? WHERE id IN (SELECT value FROM json_each(?))`).run(value, ids);
      return fileIds.length;
    })();
  }
  setFavorite(fileIds: string[], value: boolean) {
    return this.setFileField(fileIds, "favorite", +value);
  }
  setRating(fileIds: string[], rating: number) {
    if (!Number.isInteger(rating) || rating < 0 || rating > 5)
      throw new Error("INVALID_RATING");
    return this.setFileField(fileIds, "rating", rating);
  }
  enableAutomaticTags(scope: AutoTagScope) {
    this.getRoot(scope.rootId);
    const relative = directoryPath(scope.relativePath);
    return this.db.transaction(() => {
      this.db
        .prepare(
          "INSERT INTO ai_auto_scopes VALUES(?,?,?,?,?) ON CONFLICT(root_id,relative_path) DO UPDATE SET recursive=excluded.recursive,general_threshold=excluded.general_threshold,character_threshold=excluded.character_threshold",
        )
        .run(
          scope.rootId,
          relative,
          scope.recursive ? 1 : 0,
          WD_AUTO_GENERAL,
          WD_AUTO_CHARACTER,
        );
      return {
        scope: { ...scope, relativePath: relative },
        generalThreshold: WD_AUTO_GENERAL,
        characterThreshold: WD_AUTO_CHARACTER,
        registeredTags: this.registerAutomaticTags(),
      };
    })();
  }
  registerAutomaticTags(fileId?: string) {
    const automaticRows = this.db
      .prepare(automaticCandidateSelect(!!fileId))
      .all(...(fileId ? [fileId] : [])) as any[];
    const rows = [
      ...new Map(
        automaticRows.map((row) => [
          row.tag,
          { tag: row.tag, category: row.category },
        ]),
      ).values(),
    ];
    const ids = new Map<string, string>();
    let created = 0;
    for (const row of rows) {
      const key = this.db
        .prepare("SELECT tag_id FROM ai_tag_keys WHERE tag=?")
        .get(row.tag) as any;
      const alias = this.db
        .prepare(
          "SELECT tag_id FROM tag_aliases WHERE alias_key=normalize_text(?)",
        )
        .get(row.tag) as any;
      let tagId = key?.tag_id ?? alias?.tag_id;
      if (!tagId) {
        tagId = this.createTag(
          row.tag,
          row.category === "character" ? "character" : "content",
        );
        created++;
      }
      this.db
        .prepare("INSERT OR IGNORE INTO ai_tag_keys VALUES(?,?)")
        .run(row.tag, tagId);
      ids.set(row.tag, tagId);
      const translated = this.db
        .prepare("SELECT display_name FROM ai_lexicon WHERE tag=?")
        .get(row.tag) as any;
      if (translated && /[一-龥]/.test(translated.display_name)) {
        const taken = this.db
          .prepare(
            "SELECT tag_id FROM tag_aliases WHERE alias_key=normalize_text(?)",
          )
          .get(translated.display_name) as any;
        if (!taken || taken.tag_id === tagId)
          this.addAlias(tagId, translated.display_name);
      }
    }
    if (fileId)
      this.db
        .prepare("DELETE FROM ai_automatic_tags WHERE file_id=?")
        .run(fileId);
    else this.db.prepare("DELETE FROM ai_automatic_tags").run();
    const save = this.db.prepare(
      "INSERT INTO ai_automatic_tags VALUES(?,?,?,?,?,?,?,?,?) ON CONFLICT(file_id,tag) DO UPDATE SET tag_id=excluded.tag_id,category=excluded.category,score=excluded.score,input_fingerprint=excluded.input_fingerprint,model_version=excluded.model_version,bytes=excluded.bytes,mtime_ms=excluded.mtime_ms",
    );
    for (const r of automaticRows)
      save.run(
        r.file_id,
        r.tag,
        ids.get(r.tag),
        r.category,
        r.score,
        r.input_fingerprint,
        r.model_version,
        r.bytes,
        r.mtime_ms,
      );
    return created;
  }
  /** Drive selective filters from tag indexes, applying exclusions to each source tag. */
  private effectiveTagFiles() {
    return `WITH selected(tag_id) AS MATERIALIZED (SELECT value FROM json_each(?)), related(file_id,tag_id) AS (
      SELECT f.id,at.tag_id FROM selected s CROSS JOIN artwork_tags at ON at.tag_id=s.tag_id CROSS JOIN files f ON f.artwork_id=at.artwork_id
      UNION ALL SELECT o.file_id,o.tag_id FROM selected s CROSS JOIN file_tag_overrides o ON o.tag_id=s.tag_id AND o.action='add'
      UNION ALL SELECT d.file_id,d.tag_id FROM selected s CROSS JOIN danbooru_tags d ON d.tag_id=s.tag_id
      UNION ALL SELECT a.file_id,a.tag_id FROM selected s CROSS JOIN ai_auto_effective a ON a.tag_id=s.tag_id
      UNION ALL SELECT r.file_id,r.tag_id FROM selected s CROSS JOIN ai_reviews r ON r.tag_id=s.tag_id AND r.action='accept'
    ) SELECT file_id FROM related x WHERE NOT EXISTS (
      SELECT 1 FROM file_tag_overrides o WHERE o.file_id=x.file_id AND o.tag_id=x.tag_id AND o.action='exclude'
    )`;
  }
  private textFiles() {
    // Printable ASCII and these unified Han ranges are NFKC-stable. In this alphabet
    // JS trim removes only spaces and und lowercase changes only ASCII capitals.
    const searchable = (column: string) => `CASE WHEN ${column} GLOB '*[^ -~㐀-䶿一-鿿]*'
      THEN normalize_text(${column}) ELSE lower(trim(${column})) END`;
    // Each string is normalized once per source row, independent of how many files inherit it.
    return `WITH
      translated AS MATERIALIZED (SELECT tag FROM ai_lexicon WHERE ${searchable("display_name")} LIKE ? ESCAPE '\\'),
      matching AS MATERIALIZED (
        SELECT tag_id FROM tag_aliases WHERE alias_key LIKE ? ESCAPE '\\'
        UNION SELECT k.tag_id FROM translated x CROSS JOIN ai_tag_keys k ON k.tag=x.tag
        UNION SELECT d.tag_id FROM translated x JOIN danbooru_tags d ON d.raw_name=x.tag
      ), related(file_id,tag_id) AS (
        SELECT r.file_id,r.tag_id FROM translated x JOIN ai_reviews r ON r.tag=x.tag WHERE r.tag_id IS NOT NULL AND r.action='accept'
        UNION ALL SELECT f.id,a.tag_id FROM matching m CROSS JOIN artwork_tags a ON a.tag_id=m.tag_id CROSS JOIN files f ON f.artwork_id=a.artwork_id
        UNION ALL SELECT o.file_id,o.tag_id FROM matching m CROSS JOIN file_tag_overrides o ON o.tag_id=m.tag_id WHERE o.action='add'
        UNION ALL SELECT r.file_id,r.tag_id FROM matching m CROSS JOIN ai_reviews r ON r.tag_id=m.tag_id WHERE r.action='accept'
        UNION ALL SELECT d.file_id,d.tag_id FROM matching m CROSS JOIN danbooru_tags d ON d.tag_id=m.tag_id
        UNION ALL SELECT a.file_id,a.tag_id FROM matching m CROSS JOIN ai_auto_effective a ON a.tag_id=m.tag_id
      )
      SELECT file_id FROM related r WHERE NOT EXISTS (
        SELECT 1 FROM file_tag_overrides o WHERE o.file_id=r.file_id AND o.tag_id=r.tag_id AND o.action='exclude'
      )
      UNION ALL SELECT id FROM files WHERE ${searchable("relative_path")} LIKE ? ESCAPE '\\'
      UNION ALL SELECT f.id FROM artworks a CROSS JOIN files f ON f.artwork_id=a.id WHERE ${searchable("a.title")} LIKE ? ESCAPE '\\'
      UNION ALL SELECT f.id FROM creators c CROSS JOIN artworks a ON a.creator_id=c.id CROSS JOIN files f ON f.artwork_id=a.id
        WHERE ${searchable("c.name")} LIKE ? ESCAPE '\\'`;
  }
  private keywordFilter(pattern: string) {
    const sql = this.textFiles();
    const args = Array<string>(5).fill(pattern);
    const direct = {sql: `f.id IN (${sql})`, args};
    if (this.db.inTransaction) return direct;
    const ids = this.keywordIds.get(pattern, () => {
      // Reuse selective matches across count, pagination, filters and sort order.
      // Broad terms still stream directly through SQLite, without retaining the whole library.
      const result: string[] = [];
      let chars = 2;
      for (const id of this.db.prepare("SELECT DISTINCT file_id FROM (" + sql + ")")
        .pluck().iterate(...args)) {
        const encoded = JSON.stringify(id);
        chars += encoded.length + 1;
        if (chars > 128 * 1024 || result.length === 2048) return null;
        result.push(encoded);
      }
      return "[" + result.join(",") + "]";
    });
    return ids === null
      ? direct
      : {sql: "f.id IN (SELECT value FROM json_each(?))", args: [ids]};
  }
  private readQuery(req: QueryRequest, mode: "ids"): string[];
  private readQuery(req: QueryRequest, mode: "all" | "page"): QueryResult;
  private readQuery(req: QueryRequest, mode: "ids" | "all" | "page"): QueryResult | string[] {
    const filters: Filter[] = [];
    const expand = (f: Filter, seen = new Set<string>()) => {
      const copy = { ...f };
      if (f.collectionId) {
        if (seen.has(f.collectionId)) throw new Error("COLLECTION_CYCLE");
        const collection = this.db
          .prepare("SELECT * FROM collections WHERE id=?")
          .get(f.collectionId) as any;
        if (collection?.kind === "smart") {
          seen.add(f.collectionId);
          delete copy.collectionId;
          expand(JSON.parse(collection.filter_json), seen);
        }
      }
      filters.push(copy);
    };
    expand(req.filter ?? {});
    const where: string[] = [];
    let countArtwork = false, countFeatures = false;
    if (this.aiScores) where.push("ai_similarity(f.id) IS NOT NULL");
    const args: any[] = [];
    const add = (sql: string, ...values: any[]) => {
      where.push(sql);
      args.push(...values);
    };
    const list = (col: string, values: string[] | undefined) => {
      if (values?.length)
        add(`${col} IN (${values.map(() => "?").join(",")})`, ...values);
    };
    for (const filter of filters) {
      list("f.root_id", filter.rootIds);
      if (filter.directory) {
        const scope = directoryPath(filter.directory.relativePath);
        add("f.root_id=?", filter.directory.rootId);
        if (scope)
          add(
            "replace(f.relative_path,char(92),'/') LIKE ? ESCAPE '\\'",
            scope.replace(/[\\%_]/g, "\\$&") + "/%",
          );
      }
      list(
        "f.format",
        filter.formats?.map((x) => x.toLowerCase()),
      );
      list("f.artwork_id", filter.artworkIds);
      list("a.creator_id", filter.creatorIds);
      if (filter.creatorIds?.length || filter.publishedAfter !== undefined || filter.publishedBefore !== undefined) countArtwork = true;
      if (filter.favorite !== undefined) add("f.favorite=?", +filter.favorite);
      if (filter.missing !== undefined) add("f.missing=?", +filter.missing);
      for (const [key, col, op] of [
        ["ratingMin", "f.rating", ">="],
        ["ratingMax", "f.rating", "<="],
        ["widthMin", "f.width", ">="],
        ["widthMax", "f.width", "<="],
        ["heightMin", "f.height", ">="],
        ["heightMax", "f.height", "<="],
        ["bytesMin", "f.bytes", ">="],
        ["bytesMax", "f.bytes", "<="],
        ["pixelsMin", "(f.width*f.height)", ">="],
        ["pixelsMax", "(f.width*f.height)", "<="],
        ["addedAfter", "f.added_at", ">="],
        ["publishedAfter", "a.published_at", ">="],
        ["publishedBefore", "a.published_at", "<="],
      ] as const) {
        if (filter[key] !== undefined) add(`${col}${op}?`, filter[key]);
      }
      if (filter.orientation === "portrait") add("f.height>f.width");
      if (filter.orientation === "landscape") add("f.width>f.height");
      if (filter.orientation === "square") add("f.width=f.height");
      if (filter.aspect !== undefined)
        add(
          "ABS(1.0*f.width/NULLIF(f.height,0)-?)<=?",
          filter.aspect,
          filter.aspectTolerance ?? 0.03,
        );
      if (filter.text) {
        const t = "%" + normalize(filter.text).replace(/[\\%_]/g, "\\$&") + "%";
        // Whitespace normalizes to an empty substring and matches every path.
        if (t !== "%%") {
          const keyword = this.keywordFilter(t);
          add(keyword.sql, ...keyword.args);
        }
      }
      for (const group of filter.tags ?? []) {
        if (!group.ids.length) continue;
        const groups = group.mode === "all" ? group.ids.map(id => [id]) : [group.ids];
        for (const ids of groups)
          add(`f.id IN (${this.effectiveTagFiles()})`, JSON.stringify(ids));
      }
      if (filter.excludeTagIds?.length)
        add(`f.id NOT IN (${this.effectiveTagFiles()})`, JSON.stringify(filter.excludeTagIds));
      if (filter.collectionId)
        add(
          "f.id IN (SELECT file_id FROM collection_items WHERE collection_id=?)",
          filter.collectionId,
        );
      if (filter.unorganized)
        add(
          `f.favorite=0 AND f.rating=0 AND NOT EXISTS(SELECT 1 FROM file_tag_overrides o WHERE o.file_id=f.id) AND NOT EXISTS(SELECT 1 FROM collection_items ci WHERE ci.file_id=f.id)`,
        );
      if (filter.enrichmentStatus?.length)
        add(
          `EXISTS(SELECT 1 FROM jobs j WHERE j.artwork_id=f.artwork_id AND j.status IN (${filter.enrichmentStatus.map(() => "?").join(",")}))`,
          ...filter.enrichmentStatus,
        );
      if (filter.tone) {
        countFeatures = true;
        const t = filter.tone;
        if (t.warmth) add("z.warmth=?", t.warmth);
        for (const [key, col, op] of [
          ["brightnessMin", "z.brightness", ">="],
          ["brightnessMax", "z.brightness", "<="],
          ["saturationMin", "z.saturation", ">="],
          ["saturationMax", "z.saturation", "<="],
        ] as const)
          if (t[key] !== undefined) add(`${col}${op}?`, t[key]);
      }
    }
    const offset = clamp(req.offset, 0, 1e9, 0),
      limit = clamp(req.limit, 1, mode === "page" ? 500 : 1e9, 100);
    let colorOrder = "NULL";
    for (const filter of filters) {
      if (!filter.color) continue;
      const color = filter.color;
      if (!/^#[0-9a-f]{6}$/i.test(color.hex)) throw new Error("INVALID_COLOR");
      // Skip crossing from SQLite into JS for files with no analysed palette.
      const distance = `CASE WHEN z.palette_json IS NOT NULL THEN palette_distance(z.palette_json, '${color.hex}', ${clamp(color.minWeight, 0, 1, 0.08)}) END`;
      if (color.restrict !== false) {
        countFeatures = true;
        add(`(${distance}<=${clamp(color.tolerance, 0, 200, 35)}${color.includeUnanalyzed ? " OR z.file_id IS NULL" : ""})`);
      }
      if (req.sort === "color" && !this.aiScores) colorOrder = distance;
    }

    const from = (features: boolean) => " FROM files_visible f"
      + (countArtwork ? " LEFT JOIN artworks a ON a.id=f.artwork_id" : "")
      + (features ? " LEFT JOIN features z ON z.file_id=f.id" : "");
    const conditions = where.length ? " WHERE " + where.join(" AND ") : "";
    const sources = from(countFeatures || colorOrder !== "NULL") + conditions;
    const sorts = {
      added_desc: ["f.added_at", "DESC"], name: ["f.relative_path", "COLLATE NOCASE"],
      rating_desc: ["f.rating", "DESC"], pixels_desc: ["(f.width*f.height)", "DESC"],
      color: [colorOrder, "ASC NULLS LAST"],
    };
    const [sortKey, direction] = this.aiScores ? ["ai_similarity(f.id)", "DESC"] : sorts[req.sort ?? "added_desc"];
    const order = (value: string, id: string) => sortKey === "NULL" ? id : `${value} ${direction},${id}`;
    const pageOrder = order("sortKey", "id");
    if (mode === "ids")
      return this.db.prepare("SELECT f.id" + sources + " ORDER BY " + order(sortKey, "f.id")).pluck().all(...args) as string[];

    if (mode === "all") {
      const items = this.db.prepare(this.selectSql() + conditions + " ORDER BY " + order(sortKey, "f.id"))
        .all(...args).map(row => this.mapFile(row));
      return {items, total: items.length, offset, limit};
    }
    const sortProjection = `SELECT f.id,${sortKey} sortKey`;
    let pageSql = sortProjection + sources + " ORDER BY " + order(sortKey, "f.id");
    let metadata = this.aiScores ? ",p.sortKey semanticScore" : "";
    let prefixPage: string | undefined;
    let prefixMetadata = "";
    if (req.stackArtworks) {
      // Rank narrow keys only. Resolve artwork/creator/palette and local counts for the selected page.
      const groupKey = "COALESCE(f.artwork_id,f.id)";
      const matches = sortProjection + `,${groupKey} stackKey` + sources;
      const window = `PARTITION BY stackKey ORDER BY ${pageOrder}`;
      const ranked = `SELECT id,sortKey,COUNT(*) OVER (PARTITION BY stackKey) matchedCount,
        ROW_NUMBER() OVER (${window}) stackRow FROM (${matches})`;
      pageSql = `SELECT * FROM (${ranked}) WHERE stackRow=1 ORDER BY ${pageOrder}`;
      metadata += `,${colorOrder !== "NULL" ? "p.sortKey" : "NULL"} colorDistance,p.stackRow,
        CASE WHEN f.artwork_id IS NULL THEN 1 ELSE
          (SELECT COUNT(*) FROM files_visible local WHERE local.artwork_id=f.artwork_id) END localCount`;

      // In a sorted prefix the first member of every observed group is its global representative.
      // For ordinary gallery pages try a bounded prefix before sorting the whole library.
      const firstPageRows = offset + limit;
      const plainGallery = !this.aiScores && filters.length === 1 && Object.keys(filters[0]).every(key => key === "missing");
      if (plainGallery && firstPageRows <= 1024) {
        const prefix = matches + " ORDER BY " + order(sortKey, "f.id") + ` LIMIT ${4 * firstPageRows}`;
        prefixPage = `SELECT * FROM (SELECT id,sortKey,stackKey,ROW_NUMBER() OVER (${window}) stackRow
          FROM (${prefix})) WHERE stackRow=1 ORDER BY ${pageOrder}`;
        const missing = req.filter?.missing === undefined ? "" : ` AND peer.missing=${+req.filter.missing}`;
        // An unlinked file's id may equal another file's artwork id. It belongs to the same stack.
        prefixMetadata = metadata + `,(
          (SELECT COUNT(*) FROM files_visible peer WHERE peer.artwork_id=p.stackKey${missing}) +
          (SELECT COUNT(*) FROM files_visible peer WHERE peer.id=p.stackKey AND peer.artwork_id IS NULL${missing})
        ) matchedCount`;
      }
      metadata += ",p.matchedCount";
    }
    const readPage = (sql: string, extra: string) => {
      const page = `WITH page AS MATERIALIZED (${sql} LIMIT ? OFFSET ?) `;
      const projection = this.selectSql("page p CROSS JOIN files f ON f.id=p.id", extra);
      return this.db.prepare(page + projection + " ORDER BY " + order("p.sortKey", "p.id"))
        .all(...args, limit, offset).map(row => this.mapFile(row));
    };
    let items = prefixPage ? readPage(prefixPage, prefixMetadata) : undefined;
    if (!items || items.length < limit) items = readPage(pageSql, metadata);
    // A partial final page already establishes the total, including an empty first page.
    let total = offset + items.length;
    if (items.length === limit || (items.length === 0 && offset > 0)) {
      const broad = !where.length || (where.length === 1 && where[0] === "f.missing=?");
      const countSources = broad ? this.visibleByRoot() + (where.length ? " AND " + where[0] : "")
        : from(countFeatures) + conditions;
      const countSql = "SELECT COUNT(" + (req.stackArtworks ? "DISTINCT COALESCE(f.artwork_id,f.id)" : "*")
        + ")" + countSources;
      const count = () => this.db.prepare(countSql).pluck().get(...args) as number;
      total = this.aiScores ? count() : this.countCache.get(JSON.stringify([countSql, args]), count);
    }
    return { items, total, offset, limit };
  }
  private stableKeywordRead<T>(filter: Filter | undefined, read: () => T): T {
    if (this.db.inTransaction || !(filter?.text || filter?.collectionId)) return read();
    // An external WAL writer can commit between collecting IDs and fetching their rows.
    // In that case redo the whole read in one SQLite snapshot, bypassing cross-call caches.
    const {external} = databaseRevision(this.db);
    const value = read();
    return databaseRevision(this.db).external === external ? value : this.db.transaction(read)();
  }
  query(req: QueryRequest = {}): QueryResult {
    if (req.favoriteSnapshot && !this.db.inTransaction && !this.aiScores && supportsFavoritePatch(req)) {
      // Keep the normal count cache. A racing WAL commit invalidates the proof for this page.
      const revision = this.revision();
      const page = this.readQuery(req, "page");
      if (this.revision() === revision) return { ...page, revision };
      return this.db.transaction(() => this.readQuery(req, "page"))();
    }
    return this.stableKeywordRead(req.filter, () => this.readQuery(req, "page"));
  }
  queryFileIds(filter: Filter): string[] {
    return this.stableKeywordRead(filter, () => this.readQuery({filter}, "ids"));
  }
  rankedQuery(req: QueryRequest, scores: Map<string, number>): QueryResult {
    this.aiScores = scores;
    try {
      return this.query(req);
    } finally {
      this.aiScores = null;
    }
  }
  queryAll(req: QueryRequest): import("../contracts.js").FileItem[] {
    return this.stableKeywordRead(req.filter, () =>
      this.readQuery({ ...req, offset: 0, limit: 1e9, stackArtworks: false }, "all").items);
  }
  authors(
    search = "",
    offset = 0,
    limit = 100,
  ): import("../api.js").AuthorDto[] {
    return this.db
      .prepare(
        `WITH page AS MATERIALIZED (
          SELECT id,name,normalize_text(name) sortName FROM creators
          WHERE instr(normalize_text(name),?)>0 ORDER BY sortName,id LIMIT ? OFFSET ?
        ) SELECT p.id,p.name,(SELECT count(*) FROM artworks a CROSS JOIN files_visible f ON f.artwork_id=a.id
          WHERE a.creator_id=p.id) usageCount FROM page p ORDER BY p.sortName,p.id`,
      )
      .all(
        normalize(search),
        clamp(limit, 1, 500, 100),
        clamp(offset, 0, 1e9, 0),
      ) as import("../api.js").AuthorDto[];
  }
  deleteCollection(collectionId: string) {
    this.db.prepare("DELETE FROM collections WHERE id=?").run(collectionId);
  }
  tags(search = "", offset = 0, limit = 100, category?: TagCategory) {
    return this.db
      .prepare(
        `WITH page AS MATERIALIZED(SELECT t.* FROM tags t WHERE (? IS NULL OR t.category=?) AND EXISTS (SELECT 1 FROM tag_aliases al WHERE al.tag_id=t.id AND instr(al.alias_key,?)>0) ORDER BY t.name,t.id LIMIT ? OFFSET ?), effective AS (SELECT f.id file_id,at.tag_id FROM page p CROSS JOIN artwork_tags at ON at.tag_id=p.id CROSS JOIN files_visible f ON f.artwork_id=at.artwork_id UNION SELECT o.file_id,o.tag_id FROM page p JOIN file_tag_overrides o ON o.tag_id=p.id WHERE o.action='add' UNION SELECT r.file_id,r.tag_id FROM page p JOIN ai_reviews r ON r.tag_id=p.id WHERE r.action='accept' UNION SELECT d.file_id,d.tag_id FROM page p JOIN danbooru_tags d ON d.tag_id=p.id UNION SELECT a.file_id,a.tag_id FROM page p CROSS JOIN ai_auto_effective a ON a.tag_id=p.id), counts AS (SELECT e.tag_id,COUNT(DISTINCT e.file_id) n FROM effective e CROSS JOIN files_visible visible ON visible.id=e.file_id LEFT JOIN file_tag_overrides o ON o.file_id=e.file_id AND o.tag_id=e.tag_id AND o.action='exclude' WHERE o.file_id IS NULL GROUP BY e.tag_id) SELECT t.*,(SELECT json_group_array(alias) FROM tag_aliases al WHERE al.tag_id=t.id) aliasesJson,COALESCE(counts.n,0) usageCount FROM page t LEFT JOIN counts ON counts.tag_id=t.id ORDER BY t.name,t.id`,
      )
      .all(
        category ?? null,
        category ?? null,
        normalize(search),
        clamp(limit, 1, 500, 100),
        clamp(offset, 0, 1e9, 0),
      )
      .map((r: any) => {
        const { aliasesJson, ...rest } = r;
        return { ...rest, aliases: JSON.parse(aliasesJson) };
      });
  }
  createTag(
    name: string,
    category: TagCategory = "uncategorized",
    aliases: string[] = [],
  ): string {
    return this.db.transaction(() => {
      const key = normalize(name);
      if (!key) throw new Error("EMPTY_TAG");
      if (
        this.db.prepare("SELECT 1 FROM tag_aliases WHERE alias_key=?").get(key)
      )
        throw new Error("ALIAS_CONFLICT");
      const tagId = id();
      this.db
        .prepare("INSERT INTO tags VALUES(?,?,?)")
        .run(tagId, name.trim(), category);
      for (const alias of new Set([name, ...aliases]))
        this.addAlias(tagId, alias);
      return tagId;
    })();
  }
  addAlias(tagId: string, alias: string) {
    const key = normalize(alias);
    if (!key) throw new Error("EMPTY_ALIAS");
    const existing = this.db
      .prepare("SELECT tag_id FROM tag_aliases WHERE alias_key=?")
      .get(key) as any;
    if (existing && existing.tag_id !== tagId)
      throw new Error("ALIAS_CONFLICT");
    this.db
      .prepare("INSERT OR IGNORE INTO tag_aliases VALUES(?,?,?)")
      .run(key, alias.trim(), tagId);
  }
  updateTag(tagId: string, changes: { name?: string; category?: TagCategory }) {
    this.db.transaction(() => {
      if (changes.name) {
        this.addAlias(tagId, changes.name);
        this.db
          .prepare("UPDATE tags SET name=? WHERE id=?")
          .run(changes.name.trim(), tagId);
      }
      if (changes.category)
        this.db
          .prepare("UPDATE tags SET category=? WHERE id=?")
          .run(changes.category, tagId);
    })();
  }
  overrideTags(
    fileIds: string[],
    tagIds: string[],
    action: "add" | "exclude" | "clear",
  ) {
    return this.db.transaction(() => {
      const files = JSON.stringify(fileIds), tags = JSON.stringify(tagIds);
      this.requireVisibleFiles(files);
      if (action === "clear") {
        this.db.prepare(`DELETE FROM file_tag_overrides WHERE file_id IN (SELECT value FROM json_each(?))
          AND tag_id IN (SELECT value FROM json_each(?))`).run(files,tags);
      } else {
        this.db.prepare(`INSERT INTO file_tag_overrides(file_id,tag_id,action)
          SELECT f.value,t.value,? FROM json_each(?) f CROSS JOIN json_each(?) t WHERE true
          ON CONFLICT(file_id,tag_id) DO UPDATE SET action=excluded.action`).run(action,files,tags);
      }
      return fileIds.length;
    })();
  }
  mergePreview(fromId: string, toId: string) {
    if (fromId === toId) throw new Error("SAME_TAG");
    for (const tagId of [fromId, toId])
      if (!this.db.prepare("SELECT 1 FROM tags WHERE id=?").get(tagId))
        throw new Error("TAG_NOT_FOUND");
    return {
      fromId,
      toId,
      files: this.query({ filter: { tags: [{ ids: [fromId] }] }, limit: 1 })
        .total,
      aliases: this.db
        .prepare("SELECT alias FROM tag_aliases WHERE tag_id=?")
        .all(fromId),
      overrideConflicts: this.db
        .prepare(
          "SELECT COUNT(*) n FROM file_tag_overrides a JOIN file_tag_overrides b ON a.file_id=b.file_id WHERE a.tag_id=? AND b.tag_id=? AND a.action!=b.action",
        )
        .get(fromId, toId),
    };
  }
  private organizationSnapshot(scope: {
    fileIds: string[];
    favorite: boolean;
    rating: boolean;
    tagIds: string[];
    createdTagIds: string[];
    collectionId?: string;
  }) {
    const ids = JSON.stringify(scope.fileIds);
    const files = this.db.prepare(`SELECT f.id,f.favorite,f.rating FROM json_each(?) ids
      CROSS JOIN files_visible f ON f.id=ids.value ORDER BY ids.key`).all(ids) as
        {id: string; favorite: number; rating: number}[];
    if (files.length !== scope.fileIds.length) throw new Error("FILE_NOT_FOUND");

    // Old undo records store ordered JSON. Preserve field and array order for conflict detection.
    return {
      files: files.map(file => ({
        id: file.id,
        ...(scope.favorite ? {favorite: !!file.favorite} : {}),
        ...(scope.rating ? {rating: file.rating} : {}),
      })),
      overrides: scope.tagIds.length ? this.db.prepare(`
        SELECT f.value fileId,t.value tagId,o.action FROM json_each(?) f CROSS JOIN json_each(?) t
        LEFT JOIN file_tag_overrides o ON o.file_id=f.value AND o.tag_id=t.value
        ORDER BY f.key,t.key`).all(ids,JSON.stringify(scope.tagIds)) : [],
      ...(scope.collectionId ? {
        collection: this.db.prepare("SELECT id,kind,created_at FROM collections WHERE id=?").get(scope.collectionId) ?? null,
        members: (this.db.prepare(`SELECT ids.value fileId,
          EXISTS(SELECT 1 FROM collection_items ci WHERE ci.collection_id=? AND ci.file_id=ids.value) member
          FROM json_each(?) ids ORDER BY ids.key`).all(scope.collectionId,ids) as {fileId:string;member:number}[])
          .map(row => ({fileId:row.fileId, member:!!row.member})),
      } : {}),
      created: scope.createdTagIds.length
        ? this.tagSnapshot({
            tagIds: scope.createdTagIds,
            collectionIds: [],
            relations: true,
          })
        : null,
    };
  }
  private favoritePatch(before: ReturnType<typeof databaseRevision>, fileId: string, favorite: boolean): FavoritePatch | undefined {
    const after = databaseRevision(this.db);
    // Both direct writes succeeded. An additional trigger/FK write invalidates a one-card patch.
    if (after.local !== before.local + 2 || after.external !== before.external) return;
    return { fileId, favorite, before: this.revision(before), after: this.revision(after) };
  }
  applyOrganization(
    request: import("../api.js").MethodMap["organization.apply"]["request"],
  ) {
    const prove = request.favoriteSnapshot && !this.db.inTransaction && request.fileIds.length === 1 &&
      request.favorite !== undefined && request.rating === undefined && !request.collection && !request.tags?.length;
    const write = this.db.transaction(() => {
      const revision = prove ? databaseRevision(this.db) : undefined;
      const fileIds = [...new Set(request.fileIds)];
      this.requireVisibleFiles(JSON.stringify(fileIds));
      if (
        request.collection &&
        (
          this.db
            .prepare("SELECT kind FROM collections WHERE id=?")
            .get(request.collection.collectionId) as any
        )?.kind !== "normal"
      )
        throw new Error("NORMAL_COLLECTION_REQUIRED");
      const createdTagIds: string[] = [];
      const tags = (request.tags ?? []).map((change) => {
        let tagId = change.tagId;
        if (change.name !== undefined) {
          tagId = (
            this.db
              .prepare("SELECT tag_id FROM tag_aliases WHERE alias_key=?")
              .get(normalize(change.name)) as any
          )?.tag_id;
          if (!tagId) {
            tagId = this.createTag(change.name);
            createdTagIds.push(tagId);
          }
        }
        if (
          !tagId ||
          !this.db.prepare("SELECT 1 FROM tags WHERE id=?").get(tagId)
        )
          throw new Error("TAG_NOT_FOUND");
        return { tagId, mode: change.mode };
      });
      const scope = {
        fileIds,
        ...(request.collection
          ? { collectionId: request.collection.collectionId }
          : {}),
        favorite: request.favorite !== undefined,
        rating: request.rating !== undefined,
        tagIds: [...new Set(tags.map((t) => t.tagId))],
        createdTagIds,
      };
      const before = this.organizationSnapshot(scope);
      let wroteFile = false;
      if (request.favorite !== undefined) {
        this.setFavorite(fileIds, request.favorite);
        if (prove) wroteFile = this.db.prepare("SELECT changes()").pluck().get() === 1;
      }
      if (request.rating !== undefined) this.setRating(fileIds, request.rating);
      for (const change of tags)
        this.overrideTags(
          fileIds,
          [change.tagId],
          change.mode === "inherit" ? "clear" : change.mode,
        );
      if (request.collection)
        this.collectionItems(
          request.collection.collectionId,
          fileIds,
          request.collection.mode === "remove",
        );
      const undoId = id();
      const after = this.organizationSnapshot(scope);
      const undoRow = this.db
        .prepare("INSERT INTO organization_undo VALUES(?,?,?,?)")
        .run(
          undoId,
          JSON.stringify(scope),
          JSON.stringify(before),
          JSON.stringify(after),
        );
      const favoritePatch = revision && wroteFile && undoRow.changes === 1
        ? this.favoritePatch(revision, fileIds[0], after.files[0].favorite!) : undefined;
      return favoritePatch ? { undoId, favoritePatch } : { undoId };
    });
    return prove ? write.immediate() : write();
  }
  undoOrganization(undoId: string, favoriteSnapshot = false) {
    const prove = favoriteSnapshot && !this.db.inTransaction;
    const write = this.db.transaction(() => {
      const revision = prove ? databaseRevision(this.db) : undefined;
      const record = this.db
        .prepare("SELECT * FROM organization_undo WHERE id=?")
        .get(undoId) as any;
      if (!record) throw new Error("UNDO_NOT_FOUND");
      const scope = JSON.parse(record.scope_json);
      let current: unknown;
      try {
        current = this.organizationSnapshot(scope);
      } catch {
        throw new Error("UNDO_CONFLICT");
      }
      if (JSON.stringify(current) !== record.after_json)
        throw new Error("UNDO_CONFLICT");
      // New smart rules referencing a newly created tag must not become dangling.
      for (const row of this.db
        .prepare("SELECT filter_json FROM collections WHERE kind='smart'")
        .all() as any[]) {
        const filter = JSON.parse(row.filter_json);
        if (
          scope.createdTagIds.some(
            (tagId: string) =>
              (filter.excludeTagIds ?? []).includes(tagId) ||
              (filter.tags ?? []).some((g: any) => g.ids.includes(tagId)),
          )
        )
          throw new Error("UNDO_CONFLICT");
      }
      const before = JSON.parse(record.before_json);
      if (scope.collectionId) {
        const members = before.members as { fileId: string; member: boolean }[];
        for (const remove of [false,true])
          this.collectionItems(scope.collectionId, members.filter(row => row.member !== remove).map(row => row.fileId), remove);
      }
      const fields = (["favorite","rating"] as const).filter(field => scope[field]);
      let fileChanges = 0;
      if (fields.length) {
        const updates = fields.map(field => `${field}=row.value ->> '$.${field}'`);
        fileChanges = this.db.prepare(`UPDATE files SET ${updates.join(",")} FROM json_each(?) row
          WHERE files.id=row.value ->> '$.id'`).run(JSON.stringify(before.files)).changes;
      }
      if (before.overrides.length) {
        const overrides = JSON.stringify(before.overrides);
        this.db.prepare(`DELETE FROM file_tag_overrides WHERE (file_id,tag_id) IN
          (SELECT value ->> '$.fileId',value ->> '$.tagId' FROM json_each(?))`).run(overrides);
        this.db.prepare(`INSERT INTO file_tag_overrides
          SELECT value ->> '$.fileId',value ->> '$.tagId',value ->> '$.action' FROM json_each(?)
          WHERE value ->> '$.action' IS NOT NULL`).run(overrides);
      }
      for (const tagId of scope.createdTagIds)
        this.db.prepare("DELETE FROM tags WHERE id=?").run(tagId);
      const undoRow = this.db.prepare("DELETE FROM organization_undo WHERE id=?").run(undoId);
      if (revision && scope.fileIds.length === 1 && scope.favorite && !scope.rating && !scope.collectionId &&
          !scope.tagIds.length && !scope.createdTagIds.length && fileChanges === 1 && undoRow.changes === 1 &&
          before.files.length === 1 && before.files[0].id === scope.fileIds[0] && typeof before.files[0].favorite === "boolean") {
        const favoritePatch = this.favoritePatch(revision, before.files[0].id, before.files[0].favorite);
        if (favoritePatch) return { favoritePatch };
      }
    });
    return prove ? write.immediate() : write();
  }
  private tagSnapshot(scope: {
    tagIds: string[];
    collectionIds: string[];
    relations: boolean;
  }) {
    const q = scope.tagIds.map(() => "?").join(",");
    const snapshot: Record<string, any[]> = {
      tags: this.db
        .prepare(`SELECT * FROM tags WHERE id IN (${q}) ORDER BY id`)
        .all(...scope.tagIds),
    };
    if (scope.relations) {
      for (const table of [
        "tag_aliases",
        "artwork_tags",
        "file_tag_overrides",
        "ai_reviews",
        "ai_tag_keys",
        "ai_automatic_tags",
        "danbooru_tags",
      ])
        snapshot[table] = this.db
          .prepare(
            `SELECT * FROM ${table} WHERE tag_id IN (${q}) ORDER BY rowid`,
          )
          .all(...scope.tagIds)
          .sort((a, b) => JSON.stringify(a).localeCompare(JSON.stringify(b)));
      snapshot.collections = scope.collectionIds.map(
        (id) =>
          this.db
            .prepare("SELECT id,filter_json FROM collections WHERE id=?")
            .get(id) ?? null,
      );
    }
    return snapshot;
  }
  private recordTagUndo(
    scope: { tagIds: string[]; collectionIds: string[]; relations: boolean },
    before: unknown,
  ) {
    const undoId = id();
    this.db
      .prepare("INSERT INTO tag_undo VALUES(?,?,?,?)")
      .run(
        undoId,
        JSON.stringify(scope),
        JSON.stringify(before),
        JSON.stringify(this.tagSnapshot(scope)),
      );
    return { undoId };
  }
  classifyTags(tagIds: string[], category: TagCategory) {
    return this.db.transaction(() => {
      const scope = {
        tagIds: [...new Set(tagIds)],
        collectionIds: [],
        relations: false,
      };
      const before = this.tagSnapshot(scope);
      if (!scope.tagIds.length || before.tags.length !== scope.tagIds.length)
        throw new Error("TAG_NOT_FOUND");
      for (const tagId of scope.tagIds) this.updateTag(tagId, { category });
      return this.recordTagUndo(scope, before);
    })();
  }
  undoTags(undoId: string) {
    this.db.transaction(() => {
      const record = this.db
        .prepare("SELECT * FROM tag_undo WHERE id=?")
        .get(undoId) as any;
      if (!record) throw new Error("UNDO_NOT_FOUND");
      const scope = JSON.parse(record.scope_json);
      const current = this.tagSnapshot(scope);
      if (
        !Object.hasOwn(JSON.parse(record.after_json), "ai_automatic_tags") &&
        !current.ai_automatic_tags?.length
      )
        delete current.ai_automatic_tags;
      if (
        !Object.hasOwn(JSON.parse(record.after_json), "ai_tag_keys") &&
        !current.ai_tag_keys?.length
      )
        delete current.ai_tag_keys;
      if (
        !Object.hasOwn(JSON.parse(record.after_json), "danbooru_tags") &&
        !current.danbooru_tags?.length
      )
        delete current.danbooru_tags;
      if (
        !Object.hasOwn(JSON.parse(record.after_json), "ai_reviews") &&
        !current.ai_reviews?.length
      )
        delete current.ai_reviews;
      if (JSON.stringify(current) !== record.after_json)
        throw new Error("UNDO_CONFLICT");
      const before = JSON.parse(record.before_json);
      const q = scope.tagIds.map(() => "?").join(",");
      if (scope.relations) {
        for (const table of [
          "tag_aliases",
          "artwork_tags",
          "file_tag_overrides",
          "ai_reviews",
          "ai_tag_keys",
          "ai_automatic_tags",
          "danbooru_tags",
        ])
          this.db
            .prepare(`DELETE FROM ${table} WHERE tag_id IN (${q})`)
            .run(...scope.tagIds);
      }
      for (const row of before.tags)
        this.db
          .prepare(
            "INSERT INTO tags VALUES(?,?,?) ON CONFLICT(id) DO UPDATE SET name=excluded.name,category=excluded.category",
          )
          .run(row.id, row.name, row.category);
      if (scope.relations) {
        for (const table of [
          "tag_aliases",
          "artwork_tags",
          "file_tag_overrides",
          "ai_reviews",
          "ai_tag_keys",
          "ai_automatic_tags",
          "danbooru_tags",
        ]) {
          for (const row of before[table] ?? []) {
            const columns = Object.keys(row);
            this.db
              .prepare(
                `INSERT INTO ${table} (${columns.join(",")}) VALUES(${columns.map(() => "?").join(",")})`,
              )
              .run(...Object.values(row));
          }
        }
        for (const row of before.collections)
          this.db
            .prepare("UPDATE collections SET filter_json=? WHERE id=?")
            .run(row.filter_json, row.id);
      }
      this.db.prepare("DELETE FROM tag_undo WHERE id=?").run(undoId);
    })();
  }
  mergeTags(fromId: string, toId: string) {
    const preview = this.mergePreview(fromId, toId);
    return this.db.transaction(() => {
      const collectionIds = (
        this.db
          .prepare("SELECT id,filter_json FROM collections WHERE kind='smart'")
          .all() as any[]
      )
        .filter((row) => {
          const rule = JSON.parse(row.filter_json);
          return (
            (rule.tags ?? []).some((g: any) => g.ids.includes(fromId)) ||
            (rule.excludeTagIds ?? []).includes(fromId)
          );
        })
        .map((row) => row.id);
      const scope = { tagIds: [fromId, toId], collectionIds, relations: true };
      const before = this.tagSnapshot(scope);
      this.db
        .prepare("UPDATE tag_aliases SET tag_id=? WHERE tag_id=?")
        .run(toId, fromId);
      this.db
        .prepare("UPDATE artwork_tags SET tag_id=? WHERE tag_id=?")
        .run(toId, fromId);
      this.db
        .prepare("UPDATE danbooru_tags SET tag_id=? WHERE tag_id=?")
        .run(toId, fromId);
      this.db
        .prepare("UPDATE ai_automatic_tags SET tag_id=? WHERE tag_id=?")
        .run(toId, fromId);
      this.db
        .prepare("UPDATE ai_tag_keys SET tag_id=? WHERE tag_id=?")
        .run(toId, fromId);
      this.db
        .prepare("UPDATE ai_reviews SET tag_id=? WHERE tag_id=?")
        .run(toId, fromId);
      this.db
        .prepare(
          `INSERT INTO file_tag_overrides SELECT file_id,?,action FROM file_tag_overrides WHERE tag_id=? ON CONFLICT(file_id,tag_id) DO UPDATE SET action=CASE WHEN action='exclude' OR excluded.action='exclude' THEN 'exclude' ELSE 'add' END`,
        )
        .run(toId, fromId);
      this.db
        .prepare("DELETE FROM file_tag_overrides WHERE tag_id=?")
        .run(fromId);
      for (const collection of this.db
        .prepare("SELECT id,filter_json FROM collections WHERE kind='smart'")
        .all() as any[]) {
        if (!collectionIds.includes(collection.id)) continue;
        const rule = JSON.parse(collection.filter_json);
        for (const group of rule.tags ?? [])
          group.ids = [
            ...new Set(group.ids.map((x: string) => (x === fromId ? toId : x))),
          ];
        if (rule.excludeTagIds)
          rule.excludeTagIds = [
            ...new Set(
              rule.excludeTagIds.map((x: string) => (x === fromId ? toId : x)),
            ),
          ];
        this.db
          .prepare("UPDATE collections SET filter_json=? WHERE id=?")
          .run(JSON.stringify(rule), collection.id);
      }
      this.db.prepare("DELETE FROM tags WHERE id=?").run(fromId);
      return { ...preview, ...this.recordTagUndo(scope, before) };
    })();
  }
  applyArtwork(payload: ArtworkPayload) {
    if (
      !/^\d{5,12}$/.test(payload.id) ||
      !Number.isInteger(payload.pageCount) ||
      payload.pageCount < 1 ||
      payload.pageCount > 10000 ||
      !payload.creator.id ||
      !payload.title ||
      !Array.isArray(payload.tags)
    )
      throw new Error("INVALID_ARTWORK");
    if (
      this.db
        .prepare("SELECT 1 FROM files_visible WHERE artwork_id=? AND page>=?")
        .get(payload.id, payload.pageCount)
    )
      throw new Error("PAGE_OUT_OF_RANGE");
    this.db.transaction(() => {
      this.db
        .prepare(
          "INSERT INTO creators VALUES(?,?) ON CONFLICT(id) DO UPDATE SET name=excluded.name",
        )
        .run(payload.creator.id, payload.creator.name);
      this.db
        .prepare(
          "INSERT INTO artworks VALUES(?,?,?,?,?,?) ON CONFLICT(id) DO UPDATE SET title=excluded.title,creator_id=excluded.creator_id,page_count=excluded.page_count,published_at=excluded.published_at,fetched_at=excluded.fetched_at",
        )
        .run(
          payload.id,
          payload.title,
          payload.creator.id,
          payload.pageCount,
          payload.publishedAt,
          Date.now(),
        );
      this.db
        .prepare("DELETE FROM artwork_tags WHERE artwork_id=?")
        .run(payload.id);
      for (const tag of payload.tags) {
        const existing = this.db
          .prepare("SELECT tag_id FROM tag_aliases WHERE alias_key=?")
          .get(normalize(tag.name)) as any;
        const tagId = existing?.tag_id ?? this.createTag(tag.name);
        this.db
          .prepare("INSERT OR REPLACE INTO artwork_tags VALUES(?,?,?,?)")
          .run(payload.id, tagId, tag.name, tag.translation ?? null);
      }
      this.db
        .prepare("INSERT INTO source_snapshots VALUES(?,?,?,?)")
        .run(id(), payload.id, Date.now(), JSON.stringify(payload.raw));
    })();
  }
  collections() {
    return this.db
      .prepare(
        "SELECT id,name,kind,filter_json filterJson,created_at createdAt FROM collections ORDER BY created_at",
      )
      .all()
      .map((r: any) => {
        const { filterJson, ...rest } = r;
        return { ...rest, filter: filterJson ? JSON.parse(filterJson) : null };
      });
  }
  createCollection(name: string, kind: "normal" | "smart", filter?: Filter) {
    const collectionId = id();
    if (kind === "smart" && !filter) throw new Error("SMART_FILTER_REQUIRED");
    this.db
      .prepare("INSERT INTO collections VALUES(?,?,?,?,?)")
      .run(
        collectionId,
        name,
        kind,
        filter ? JSON.stringify(filter) : null,
        Date.now(),
      );
    return collectionId;
  }
  updateCollection(
    collectionId: string,
    changes: { name?: string; filter?: Filter },
  ) {
    if (changes.filter?.collectionId === collectionId)
      throw new Error("COLLECTION_CYCLE");
    if (changes.name)
      this.db
        .prepare("UPDATE collections SET name=? WHERE id=?")
        .run(changes.name, collectionId);
    if (changes.filter)
      this.db
        .prepare(
          "UPDATE collections SET filter_json=? WHERE id=? AND kind='smart'",
        )
        .run(JSON.stringify(changes.filter), collectionId);
  }
  collectionItems(collectionId: string, fileIds: string[], remove = false) {
    const row = this.db
      .prepare("SELECT kind FROM collections WHERE id=?")
      .get(collectionId) as any;
    if (row?.kind !== "normal") throw new Error("NORMAL_COLLECTION_REQUIRED");
    const ids = JSON.stringify(fileIds);
    if (remove) {
      this.db.prepare("DELETE FROM collection_items WHERE collection_id=? AND file_id IN (SELECT value FROM json_each(?))")
        .run(collectionId,ids);
    } else {
      this.db.prepare("INSERT OR IGNORE INTO collection_items SELECT ?,value FROM json_each(?)").run(collectionId,ids);
    }
  }
  private async safeOutput(destination: string) {
    if (!path.isAbsolute(destination))
      throw new Error("ABSOLUTE_OUTPUT_REQUIRED");
    const parent = await realpath(path.dirname(destination));
    const target = path.join(parent, path.basename(destination));
    const inside = (base: string) => {
      const rel = path.relative(base, target);
      return (
        rel === "" ||
        (!rel.startsWith(".." + path.sep) &&
          rel !== ".." &&
          !path.isAbsolute(rel))
      );
    };
    for (const root of this.roots()) {
      let actual = root.path;
      try {
        actual = await realpath(root.path);
      } catch {}
      if (inside(actual)) throw new Error("SOURCE_OUTPUT_FORBIDDEN");
    }
    if (
      inside(this.cacheDirectory) ||
      ["catalog.sqlite", "catalog.sqlite-wal", "catalog.sqlite-shm"].some(
        (name) =>
          target.toLowerCase() === path.join(this.dataDir, name).toLowerCase(),
      )
    )
      throw new Error("CATALOG_OUTPUT_FORBIDDEN");
    try {
      await lstat(target);
      throw new Error("OUTPUT_EXISTS");
    } catch (error: any) {
      if (error.code !== "ENOENT") throw error;
    }
    return target;
  }
  async backup(destination: string) {
    const target = await this.safeOutput(destination);
    await this.db.backup(target);
    return target;
  }
  async restore(source: string) {
    const incoming = new Database(source, {
      readonly: true,
      fileMustExist: true,
    });
    const tables = [
      "roots",
      "files",
      "creators",
      "artworks",
      "tags",
      "tag_aliases",
      "artwork_tags",
      "file_tag_overrides",
      "collections",
      "collection_items",
      "features",
      "jobs",
      "source_snapshots",
      "source_state",
    ];
    const temp = path.join(this.dataDir, "restore-" + id() + ".sqlite");
    const aiTables = (
      this.db
        .prepare(
          "SELECT name FROM sqlite_master WHERE type='table' AND (name GLOB 'ai_*' OR name GLOB 'danbooru_*' OR name GLOB 'local_cancelled_*' OR name GLOB 'auto_new_*')",
        )
        .all() as any[]
    )
      .map((row) => String(row.name))
      .filter((name) => (/^(ai|danbooru)_[a-z_]+$/.test(name)||['local_cancelled_images','local_cancelled_roots','auto_new_roots','auto_new_images'].includes(name)));
    try {
      if (
        incoming.pragma("integrity_check", { simple: true }) !== "ok" ||
        incoming.pragma("user_version", { simple: true }) !== 1
      )
        throw new Error("INVALID_BACKUP");
      for (const table of tables)
        incoming.prepare("SELECT * FROM " + table + " LIMIT 0").all();
      await incoming.backup(temp);
      this.db.prepare("ATTACH DATABASE ? AS incoming").run(temp);
      try {
        this.db.transaction(() => {
          this.db.exec("DELETE FROM tag_undo;DELETE FROM organization_undo");
          for (const table of aiTables) this.db.exec("DELETE FROM " + table);
          for (const table of [...tables].reverse())
            this.db.exec("DELETE FROM " + table);
          for (const table of tables)
            this.db.exec(
              "INSERT INTO " + table + " SELECT * FROM incoming." + table,
            );
          for (const table of aiTables)
            if (
              incoming
                .prepare(
                  "SELECT 1 FROM sqlite_master WHERE type='table' AND name=?",
                )
                .get(table)
            )
              this.db.exec(
                "INSERT INTO " + table + " SELECT * FROM incoming." + table,
              );
          if (aiTables.includes("ai_jobs"))
            this.db.exec(
              "UPDATE ai_jobs SET status='waiting' WHERE status='running'",
            );
          this.db.exec(
            "UPDATE jobs SET status='waiting' WHERE status='running';UPDATE files SET thumbnail_key=NULL,cache_evicted=0",
          );
        })();
      } finally {
        this.db.exec("DETACH DATABASE incoming");
      }
      removeExcludedDirectoryRecords(this.db,this.dataDir);
      return this.stats();
    } finally {
      incoming.close();
      await rm(temp, { force: true });
    }
  }

  async export(destination: string) {
    const target = await this.safeOutput(destination);
    const tables = [
      "roots",
      "files",
      "creators",
      "artworks",
      "tags",
      "tag_aliases",
      "artwork_tags",
      "file_tag_overrides",
      "collections",
      "collection_items",
      "features",
      "jobs",
      "source_snapshots",
    ];
    for (const row of this.db
      .prepare(
        "SELECT name FROM sqlite_master WHERE type='table' AND (name GLOB 'ai_*' OR name GLOB 'danbooru_*' OR name GLOB 'local_cancelled_*' OR name GLOB 'auto_new_*')",
      )
      .all() as any[])
      if ((/^(ai|danbooru)_[a-z_]+$/.test(row.name)||['local_cancelled_images','local_cancelled_roots','auto_new_roots','auto_new_images'].includes(row.name))) tables.push(row.name);
    const snapshot = this.db.transaction(() =>
      Object.fromEntries(
        tables.map((t) => [t, this.db.prepare("SELECT * FROM " + t).all()]),
      ),
    )();
    await writeFile(
      target,
      JSON.stringify(
        {
          format: "image-finder-export",
          version: 1,
          exportedAt: new Date().toISOString(),
          ...snapshot,
        },
        null,
        2,
      ),
      { encoding: "utf8", flag: "wx" },
    );
    return target;
  }
  stats() {
    const counts = this.statsCounts.get(null, () => ({
      files: this.db.prepare("SELECT COUNT(*)" + this.visibleByRoot()).pluck().get() as number,
      features: this.db.prepare("SELECT COUNT(*) FROM features z CROSS JOIN files_visible f ON f.id=z.file_id").pluck().get() as number,
    }));
    return {
      ...counts,
      roots: this.roots(),
      jobs: this.db
        .prepare("SELECT status,COUNT(*) count FROM jobs GROUP BY status")
        .all(),
    };
  }
}
