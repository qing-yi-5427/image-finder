import type { Catalog } from "./catalog.js";
import { directoryPath } from "../directory-path.js";
import { ALGORITHM_VERSION } from "./images.js";
import type { AutoTagScope } from "./ai-effective.js";
export type TaskKind =
  | "pixiv"
  | "wd"
  | "semantic"
  | "danbooru"
  | "sauce"
  | "local";
export interface TaskOverviewCard {
  kind: TaskKind;
  cancellable: number;
  label: string;
  coverage: { covered: number; total: number; automaticTagged?: number };
  progress: {
    total: number;
    processed: number;
    unit: "作品" | "图片";
    counts: Array<{ status: string; count: number }>;
  };
  paused: boolean;
  reason: string | null;
  lastError?: string | null;
  queueState?: "running" | "waiting" | "paused" | "blocked" | "idle";
}
export interface TaskOverview {
  scope: {
    rootId: string | null;
    relativePath: string;
    recursive: boolean;
    total: number;
    label: string;
  };
  executionScope: AutoTagScope | null;
  cards: TaskOverviewCard[];
}
type OverviewStates = { pixiv: any; ai: any; danbooru: any; sauce: any; local: any };

export function taskOverview(
  c: Catalog,
  scope: AutoTagScope | null,
  executionScope: AutoTagScope | null,
  states: OverviewStates,
): TaskOverview {
  // Counts and the decision that every file is in scope must use one SQLite snapshot.
  return c.db.transaction(() => readOverview(c, scope, executionScope, states))();
}

function readOverview(
  c: Catalog, scope: AutoTagScope | null, executionScope: AutoTagScope | null, states: OverviewStates,
): TaskOverview {
  let where = "f.missing=0";
  const args: any[] = [];
  let label = "全库";
  let relative = "";
  if (scope) {
    const root = c.getRoot(scope.rootId);
    relative = directoryPath(scope.relativePath);
    where += " AND f.root_id=?";
    args.push(root.id);
    if (relative) {
      // The NOCASE range seeks the directory index. The final check preserves
      // case-sensitive scope matching even for catalogs imported from Linux.
      const normalized = "replace(f.relative_path,char(92),'/')";
      where += ` AND ${normalized} COLLATE NOCASE>=? AND ${normalized} COLLATE NOCASE<? AND substr(${normalized},1,?)=?`;
      args.push(relative + "/", relative + "0", Array.from(relative).length + 1, relative + "/");
    }
    if (!scope.recursive) {
      where +=
        " AND instr(substr(replace(f.relative_path,char(92),'/'),?),'/')=0";
      args.push(relative ? Array.from(relative).length + 2 : 1);
    }
    label =
      root.path +
      (relative ? " / " + relative : "") +
      (scope.recursive ? "（含子目录）" : "（不含子目录）");
  }
  // Bind one immutable scope CTE to every metric; viewing cannot mutate any queue.
  const prefix = `WITH scoped AS (SELECT f.* FROM files_visible f WHERE ${where}) `;
  const count = (sql: string, ...extra: any[]) =>
    total === 0 ? 0 : Number((c.db.prepare(prefix + sql).get(...args, ...extra) as any)?.n ?? 0);
  const groups = (sql: string, ...extra: any[]) =>
    total === 0 ? [] : c.db.prepare(prefix + sql).all(...args, ...extra) as Array<{
      status: string;
      count: number;
    }>;
  // These counters share the same file and cancellation identities, so read them together.
  const localMetrics = c.db.prepare(prefix + `
    SELECT count(*) AS total,
      count(*) FILTER (WHERE artwork_id IS NOT NULL AND EXISTS (SELECT 1 FROM artworks a WHERE a.id=measured.artwork_id)) AS pixivCovered,
      count(*) FILTER (WHERE covered) AS localCovered,
      count(*) FILTER (WHERE failed) AS localFailed,
      count(*) FILTER (WHERE cancelled) AS localCancelled,
      count(*) FILTER (WHERE covered AND NOT cancelled) AS localReady
    FROM (SELECT f.artwork_id,
      (f.processing_error IS NOT NULL) AS failed,
      (z.algorithm_version IS ? AND f.feature_version IS ? AND f.processing_error IS NULL) AS covered,
      (x.file_id IS NOT NULL AND f.processing_error IS NULL AND
        ((f.thumbnail_key IS NULL AND f.cache_evicted=0) OR f.feature_version IS NOT ?)) AS cancelled
      FROM scoped f LEFT JOIN features z ON z.file_id=f.id
      LEFT JOIN local_cancelled_images x ON x.file_id=f.id AND x.bytes=f.bytes AND x.mtime_ms=f.mtime_ms) measured
  `).get(...args, ALGORITHM_VERSION, ALGORITHM_VERSION, ALGORITHM_VERSION) as
    {total: number; pixivCovered: number; localCovered: number; localFailed: number; localCancelled: number; localReady: number};
  const {total, localCovered, localFailed, localCancelled, localReady} = localMetrics;
  // Queue tables can contain jobs outside a selected directory. When the scope
  // includes all catalog rows, a primary-key membership check suffices.
  const allFiles = total === c.db.prepare("SELECT count(*) FROM files").pluck().get();
  const jobFiles = allFiles ? "files" : "scoped";
  // ai_valid_runs and ai_auto_effective already enforce visible, present files.
  const restrictAi = !!scope && !allFiles;
  const terminal = new Set([
    "done",
    "no_match",
    "unavailable",
    "failed",
    "error",
    "cancelled",
    "confirmed",
    "rejected",
    "review",
    "no_source",
    "ready",
  ]);
  const card = (
    kind: TaskKind,
    label: string,
    covered: number,
    counts: Array<{ status: string; count: number }>,
    paused: boolean,
    reason: string | null,
    unit: "作品" | "图片" = "图片",
  ): TaskOverviewCard => ({
    kind,
    cancellable: Number((c.db.prepare(kind==='pixiv'?"SELECT count(*) n FROM jobs WHERE status IN ('waiting','retry_wait','running')":kind==='wd'||kind==='semantic'?"SELECT count(*) n FROM ai_jobs WHERE kind=? AND status IN ('waiting','running')":kind==='local'?"SELECT 0 n":`SELECT count(*) n FROM ${kind}_jobs WHERE status IN ('waiting','running')`).get(...(kind==='wd'||kind==='semantic'?[kind]:[])) as any)?.n??0),
    label,
    coverage: { covered, total },
    progress: {
      total: counts.reduce((s, r) => s + r.count, 0),
      processed: counts
        .filter((r) => terminal.has(r.status))
        .reduce((s, r) => s + r.count, 0),
      unit,
      counts,
    },
    paused,
    reason,
  });
  const pixiv = card(
    "pixiv",
    "Pixiv 信息补全",
    localMetrics.pixivCovered,
    groups(
      "SELECT j.status,count(*) count FROM jobs j WHERE EXISTS(SELECT 1 FROM scoped f WHERE f.artwork_id=j.artwork_id) GROUP BY j.status",
    ),
    !!states.pixiv.paused,
    states.pixiv.reason,
    "作品",
  );
  const aiCard = (kind: "wd" | "semantic", label: string) => {
    const state = states.ai.queues.find((q: any) => q.kind === kind);
    const runScope = restrictAi ? " JOIN scoped f ON f.id=r.file_id" : "";
    const vectors = kind === "semantic"
      ? " JOIN ai_vectors v ON v.file_id=r.file_id AND v.model_version=r.model_version AND v.dimension=512 AND length(v.vector)=2048"
      : "";
    const valid = "SELECT count(*) n FROM ai_valid_runs r" + runScope + vectors + " WHERE r.kind=?";
    const result = card(
      kind,
      label,
      count(valid, kind),
      groups(
        `SELECT j.status,count(*) count FROM ai_jobs j JOIN ${jobFiles} f ON f.id=j.file_id WHERE j.kind=? GROUP BY j.status`,
        kind,
      ),
      !!state?.paused,
      state?.blockingError ?? null,
    );
    result.lastError = state?.lastError ?? null;
    result.queueState = state?.blockingError ? "blocked" : state?.paused ? "paused" : state?.activeFileId || state?.counts?.running ? "running" : state?.counts?.waiting ? "waiting" : "idle";
    return result;
  };
  const wd = aiCard("wd", "WD 自动标签");
  wd.coverage.automaticTagged = count(
    `SELECT count(DISTINCT ae.file_id) n FROM ai_auto_effective ae
     ${restrictAi ? "JOIN scoped f ON f.id=ae.file_id" : ""}
     WHERE NOT EXISTS(SELECT 1 FROM file_tag_overrides o WHERE o.file_id=ae.file_id AND o.tag_id=ae.tag_id AND o.action='exclude')`,
  );
  const semantic = aiCard("semantic", "中文语义索引");
  const dan = card(
    "danbooru",
    "Danbooru 精确匹配",
    count(
      "SELECT count(*) n FROM scoped f JOIN danbooru_jobs j ON j.file_id=f.id WHERE j.status='done' AND j.bytes=f.bytes AND j.mtime_ms=f.mtime_ms AND EXISTS(SELECT 1 FROM danbooru_tags t WHERE t.file_id=f.id)",
    ),
    groups(
      `SELECT j.status,count(*) count FROM danbooru_jobs j JOIN ${jobFiles} f ON f.id=j.file_id GROUP BY j.status`,
    ),
    !!states.danbooru.paused,
    states.danbooru.reason,
  );
  const sauce = card(
    "sauce",
    "SauceNAO 来源识别",
    count(
      "SELECT count(*) n FROM scoped f JOIN sauce_jobs j ON j.file_id=f.id WHERE j.status='confirmed' AND f.artwork_id IS NOT NULL",
    ),
    groups(
      `SELECT j.status,count(*) count FROM sauce_jobs j JOIN ${jobFiles} f ON f.id=j.file_id GROUP BY j.status`,
    ),
    !!states.sauce.paused,
    states.sauce.reason,
  );
  const local = card(
    "local",
    "本地图片处理",
    localCovered,
    [
      { status: "ready", count: localReady },
      { status: "failed", count: localFailed },
      { status: "cancelled", count: localCancelled },
      {
        status: "waiting",
        count: Math.max(0, total - localReady - localFailed-localCancelled),
      },
    ],
    !!states.local.imagesPaused,
    states.local.lastError ?? null,
  );
  local.cancellable=(states.local.images?.pending??0)+new Set([...(states.local.pendingRoots??[]),...(states.local.activeRoot?[states.local.activeRoot]:[])]).size;
  return {
    scope: {
      rootId: scope?.rootId ?? null,
      relativePath: relative,
      recursive: scope?.recursive ?? true,
      total,
      label,
    },
    executionScope,
    cards: [pixiv, wd, semantic, dan, sauce, local],
  };
}
