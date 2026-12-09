import {hasDotDirectory} from "./directory-policy.js";
import { readdir, realpath } from "node:fs/promises";
import path from "node:path";
import type { Catalog } from "./catalog.js";
import type { DirectoryItem } from "../contracts.js";
import { directoryPath } from "../directory-path.js";
import { canonicalPath } from "./data-path.js";
import { DatabaseReadCache } from "./database-read-cache.js";

type Child = { name: string; imageCount: number; hasChildren: number };
const directoryOrder = new Intl.Collator("zh-CN", { numeric: true });
const indexCache = new WeakMap<Catalog, DatabaseReadCache<string, Child[]>>();

/** Aggregate in SQLite; only immediate children cross IPC, including offline folders. */
export async function directories(
  catalog: Catalog,
  rootId: string,
  relative = "",
  offset = 0,
  limit = 200,
) {
  const root = catalog.getRoot(rootId);
  const relativePath = directoryPath(relative);
  if(hasDotDirectory(root.path)||hasDotDirectory(relativePath))throw new Error("INVALID_DIRECTORY_SCOPE");
  const requested = path.join(root.path, ...relativePath.split("/"));
  const excluded = catalog.managedPathExclusion();
  if (excluded(requested))
    throw new Error("INVALID_DIRECTORY_SCOPE");
  const prefix = relativePath ? relativePath + "/" : "";
  // Each prefix range uses the existing (root_id,relative_path) unique index.
  // Deep expansion reads that subtree, rather than rescanning every file in its root.
  const windowsPrefix = prefix.replace(/\//g, "\\");
  const source = prefix
    ? `
    SELECT relative_path,missing FROM files_visible WHERE root_id=? AND relative_path>=? AND relative_path<?
    UNION ALL
    SELECT relative_path,missing FROM files_visible WHERE root_id=? AND relative_path>=? AND relative_path<?
  `
    : "SELECT relative_path,missing FROM files_visible WHERE root_id=?";
  const sourceArgs = prefix
    ? [
        rootId,
        prefix,
        prefix.slice(0, -1) + "0",
        rootId,
        windowsPrefix,
        windowsPrefix.slice(0, -1) + "]",
      ]
    : [rootId];
  let cache = indexCache.get(catalog);
  if (!cache) {
    cache = new DatabaseReadCache(catalog.db);
    indexCache.set(catalog, cache);
  }
  const indexed = cache.get(JSON.stringify([rootId, relativePath]), () => catalog.db
    .prepare(
      `
    WITH descendants AS (
      SELECT substr(replace(relative_path, char(92), '/'), ?) AS tail, missing
      FROM (${source})
    ), children AS (
      SELECT substr(tail,1,instr(tail,'/')-1) AS name, missing,
        CASE WHEN instr(substr(tail,instr(tail,'/')+1),'/')>0 THEN 1 ELSE 0 END AS nested
      FROM descendants WHERE instr(tail,'/')>0
    ) SELECT name,sum(CASE WHEN missing=0 THEN 1 ELSE 0 END) AS imageCount,max(nested) AS hasChildren FROM children GROUP BY name
  `,
    )
    .all(Array.from(prefix).length + 1, ...sourceArgs) as Child[]);
  const rows = new Map(indexed.map(row => [row.name, { ...row, hasChildren: !!row.hasChildren }]));
  const regularChildren = new Set<string>();
  let resolvedDirectory: string | undefined;
  let directoryAbsent = false;
  // Empty folders are browsable too. Resolve the real path before reading so a
  // junction within the source cannot expose an unrelated disk directory.
  try {
    const actualRoot = await realpath(root.path);
    const target = relativePath ? await realpath(requested) : actualRoot;
    resolvedDirectory = target;
    const within = path.relative(actualRoot, target);
    if (
      within === ".." ||
      within.startsWith(".." + path.sep) ||
      path.isAbsolute(within)
    )
      throw new Error("INVALID_DIRECTORY_SCOPE");
    for (const entry of await readdir(target, { withFileTypes: true })) {
      if (!entry.isSymbolicLink()) regularChildren.add(entry.name);
      if (
        entry.isDirectory() &&
        !entry.name.startsWith(".") &&
        !entry.isSymbolicLink() &&
        !rows.has(entry.name)
      )
        rows.set(entry.name, {
          name: entry.name,
          imageCount: 0,
          hasChildren: true,
        });
    }
  } catch (error) {
    if ((error as Error).message === "INVALID_DIRECTORY_SCOPE") throw error;
    // An absent parent has no real child links. Resolve its surviving ancestors once.
    directoryAbsent = ["ENOENT", "ENOTDIR"].includes((error as NodeJS.ErrnoException).code ?? "");
    if (directoryAbsent) resolvedDirectory = canonicalPath(requested);
  }
  const children = [...rows.values()].filter(({name}) => {
    const child = path.join(requested, name);
    const real = resolvedDirectory && (directoryAbsent || regularChildren.has(name))
      ? path.join(resolvedDirectory, name) : undefined;
    return !excluded(child, real);
  }).sort((a, b) => directoryOrder.compare(a.name, b.name));
  const items: DirectoryItem[] = children.slice(offset, offset + limit).map(row => ({
    ...row,
    rootId,
    relativePath: prefix + row.name,
    path: path.join(requested, row.name),
  }));
  return { items, total: children.length, offset, limit };
}
