// Usage: node scripts/perf-gallery.mjs <baseline dist> <candidate dist> [--browser]
// Both bundles are served from memory to a private headless browser context. All IPC and images are synthetic.
import assert from "node:assert/strict";
import { mkdtemp, readFile, rm } from "node:fs/promises";
import { dirname, resolve, join } from "node:path";
import { tmpdir } from "node:os";
import { pathToFileURL } from "node:url";
import { performance } from "node:perf_hooks";

const [base, candidate, option] = process.argv.slice(2);
if (!base || !candidate)
  throw new Error("Pass baseline and candidate dist directories");
const versions = [base, candidate];
const models = await Promise.all(
  versions.map((dir) => import(pathToFileURL(resolve(dir, "src/ui-model.js")))),
);
const files = Array.from({ length: 60000 }, (_, i) => ({
  id: String(i),
  width: ((i % 19) + 1) * 125,
  height: 900,
}));
const median = (values) =>
  [...values].sort((a, b) => a - b)[Math.floor(values.length / 2)];
for (const mode of option === "--ui-only" ? [] : ["rows", "masonry", "grid"]) {
  const layouts = models.map((model) =>
    model.layoutImages(files, 1280, 208, mode, 30),
  );
  const times = [[], []],
    totals = [];
  for (let round = 0; round < 6; round++) {
    for (const v of round % 2 ? [1, 0] : [0, 1]) {
      const geo = layouts[v],
        start = performance.now();
      let total = 0;
      for (let i = 0; i < 240; i++) {
        const top = (geo.height * i) / 240;
        const visible = v
          ? models[v].imagesInViewport(geo, top - 500, top + 1400)
          : geo.boxes.filter(
              (b) => b.y + b.height + 30 >= top - 500 && b.y <= top + 1400,
            );
        const first = v
          ? models[v].firstImageAt(geo, top)
          : geo.boxes.findIndex((b) => b.y + b.height + 30 >= top);
        total += first + visible.reduce((sum, b) => sum + Number(b.item.id), 0);
      }
      if (round) times[v].push(performance.now() - start);
      totals[v] = total;
    }
    assert.equal(totals[0], totals[1]);
  }
  console.log(
    JSON.stringify({
      workload: "viewport",
      mode,
      files: files.length,
      viewports: 240,
      baselineMs: median(times[0]),
      candidateMs: median(times[1]),
    }),
  );
}

if (option === "--browser" || option === "--ui-only") {
  const tempRoot = resolve(tmpdir());
  const testTemp = await mkdtemp(join(tempRoot, "image-finder-gallery-perf-"));
  const priorTemp = [process.env.TEMP, process.env.TMP, process.env.TMPDIR];
  process.env.TEMP = process.env.TMP = process.env.TMPDIR = testTemp;
  let browser;
  try {
    const { chromium } = await import("playwright-core");
    browser = await chromium.launch({
      executablePath:
        process.env.IMAGE_FINDER_TEST_BROWSER ||
        "C:/Program Files (x86)/Microsoft/Edge/Application/msedge.exe",
      headless: true,
      args: ["--disable-gpu"],
    });
    let priorVisibleIds;
    for (const dir of versions) {
      const page = await browser.newPage({
        viewport: { width: 1280, height: 900 },
        reducedMotion: "reduce",
      });
      page.setDefaultTimeout(8000);
      const errors = [];
      try {
        page.on("pageerror", (error) => errors.push(error.message));
        await page.route("**/*", async (route) => {
          const url = new URL(route.request().url());
          if (url.origin !== "http://gallery.test") return route.abort();
          if (url.pathname.startsWith("/pixel/"))
            return route.fulfill({
              contentType: "image/svg+xml",
              body: '<svg xmlns="http://www.w3.org/2000/svg" width="64" height="64"><rect width="64" height="64" fill="#adc"/></svg>',
            });
          const pathname =
            url.pathname === "/" ? "index.html" : url.pathname.slice(1);
          const ext = pathname.split(".").at(-1);
          const contentType = {
            html: "text/html; charset=utf-8",
            js: "text/javascript",
            css: "text/css",
            png: "image/png",
          }[ext];
          if (!contentType) return route.abort();
          let body = await readFile(join(dir, "renderer", pathname));
          if (ext === "js")
            body = body
              .toString()
              .replaceAll("image-finder://image/", "/pixel/");
          await route.fulfill({ contentType, body });
        });
        const count = 10080;
        await page.addInitScript((count) => {
          const items = Array.from({ length: count }, (_, i) => ({
            id: String(i),
            rootId: "synthetic",
            relativePath: i + ".jpg",
            bytes: 100,
            mtimeMs: 1,
            addedAt: 1,
            missing: false,
            artworkId: String(10000 + (i % 400)),
            page: null,
            candidateArtworkId: null,
            favorite: false,
            rating: 0,
            width: ((i % 19) + 1) * 125,
            height: 900,
            format: "jpg",
            thumbnailKey: "ok",
            title: i + ".jpg",
            creatorName: null,
          }));
          const filesById = new Map(items.map((item) => [item.id, item]));
          const root = {
            id: "synthetic",
            path: "SYNTHETIC",
            status: "online",
            createdAt: 1,
            lastScanAt: 1,
          };
          const stats = {
            files: count,
            features: count,
            jobs: [],
            roots: [root],
            local: { running: false },
          };
          const listeners = new Set();
          window.fixtureProgress = () => {
            for (const listener of listeners) listener(structuredClone(stats));
          };
          window.favoriteFixtureFile = () => {
            filesById.get("2").favorite = true;
            stats.catalogRevision = "changed-with-same-counts";
            window.fixtureProgress();
          };
          window.insertFixtureFile = () => {
            const added = { ...items[0], id: "new-entry" };
            items.unshift(added);
            filesById.set(added.id, added);
            stats.files++;
            for (const listener of listeners) listener(structuredClone(stats));
          };
          window.holdNextDetail = () => {
            window.detailBarrier = new Promise((resolve) => {
              window.releaseDetail = resolve;
            });
          };
          let releaseQuery;
          window.holdNextQuery = () => {
            const pending = new Promise((resolve) => {
              releaseQuery = resolve;
            });
            window.queryBarrier = pending;
            window.releaseQuery = () => releaseQuery();
          };
          window.priorityResults = [];
          window.perfCalls = { pages: 0, detail: 0 };
          window.imageFinder = {
            onProgress: (fn) => {
              listeners.add(fn);
              return () => listeners.delete(fn);
            },
            onAppEvent: () => () => {},
            invoke: async (method, payload) => {
              // A real IPC response is delivered on a later host turn.
              await new Promise((resolve) => setTimeout(resolve, 0));
              if (method === "files.query") {
                window.perfCalls.pages++;
                const offset = payload.offset ?? 0,
                  limit = payload.limit ?? 120;
                const rows = payload.filter?.favorite
                  ? items.filter((item) => item.favorite)
                  : payload.filter?.artworkIds
                    ? items.filter((item) =>
                        payload.filter.artworkIds.includes(item.artworkId),
                      )
                    : items;
                const result = {
                  items: structuredClone(rows.slice(offset, offset + limit)),
                  total: rows.length,
                  limit,
                  offset,
                };
                if (window.queryBarrier) {
                  const barrier = window.queryBarrier;
                  window.queryBarrier = null;
                  window.queryHeld = true;
                  await barrier;
                  window.queryHeld = false;
                }
                return result;
              }
              if (
                method === "files.artworkIds" ||
                method === "jobs.enqueueFiles"
              ) {
                const artworkIds = [
                  ...new Set(
                    payload.fileIds
                      .map((id) => filesById.get(id)?.artworkId)
                      .filter(Boolean),
                  ),
                ];
                if (method === "files.artworkIds") return artworkIds;
                window.priorityResults.push(artworkIds);
                return artworkIds.length;
              }
              if (method === "jobs.enqueue") {
                window.priorityResults.push(payload.artworkIds);
                return payload.artworkIds.length;
              }
              if (method === "files.detail") {
                window.perfCalls.detail++;
                if (window.detailBarrier) {
                  const barrier = window.detailBarrier;
                  window.detailBarrier = null;
                  window.detailHeld = true;
                  await barrier;
                  window.detailHeld = false;
                }
                return {
                  ...filesById.get(payload.fileId),
                  root,
                  tags: [],
                  source: null,
                  processing: { status: "ready", error: null },
                };
              }
              if (method === "system.stats") return stats;
              if (method === "ai.status")
                return {
                  config: {},
                  models: [],
                  queues: [],
                  install: { running: false },
                  maintenance: false,
                };
              if (method === "ai.candidates")
                return { run: null, candidates: [] };
              if (method === "library.list") return [root];
              return [];
            },
          };
        }, count);
        await page.goto("http://gallery.test/");
        await page.locator(".if-gallery-card").first().waitFor();
        const session = await page.context().newCDPSession(page);
        await session.send("Performance.enable");
        const metrics = async () =>
          Object.fromEntries(
            (await session.send("Performance.getMetrics")).metrics.map((x) => [
              x.name,
              x.value,
            ]),
          );
        const before = await metrics();
        await page.evaluate(async (count) => {
          const scroller = document.querySelector(".if-gallery-scroll"),
            canvas = document.querySelector(".if-virtual-canvas");
          const start = performance.now();
          while (Number(canvas.dataset.loaded) < count) {
            if (performance.now() - start > 40000)
              throw Error("Paging stalled at " + canvas.dataset.loaded);
            scroller.scrollTop = scroller.scrollHeight;
            await new Promise(requestAnimationFrame);
          }
        }, count);
        const loaded = await metrics();
        await page.keyboard.press("Control+a");
        await page.waitForFunction(
          () =>
            document.querySelectorAll(".if-gallery-card.selected").length > 0,
        );
        const visibleIds = await page.evaluate(async () => {
          const scroll = document.querySelector(".if-gallery-scroll");
          scroll.scrollTop = Math.floor(scroll.scrollHeight * 0.9);
          for (let i = 0; i < 180; i++) {
            scroll.scrollTop -= 13;
            await new Promise(requestAnimationFrame);
          }
          await new Promise(requestAnimationFrame);
          return [...document.querySelectorAll(".if-gallery-card")].map(
            (el) => el.dataset.fileId,
          );
        });
        const after = await metrics();
        assert(visibleIds.length > 0 && visibleIds.length < 200);
        assert.equal(
          await page.locator(".if-gallery-card.selected").count(),
          visibleIds.length,
        );
        const calls = await page.evaluate(() => window.perfCalls);
        await page.getByRole("button", { name: "优先补全" }).click();
        await page.waitForFunction(() => window.priorityResults.length === 1);
        assert.deepEqual(
          await page.evaluate(() => window.priorityResults[0]),
          Array.from({ length: 400 }, (_, i) => String(10000 + i)),
        );
        // Exercise hit testing at the current scroll position and the real preview/details route.
        const scroller = page.locator(".if-gallery-scroll");
        const bounds = await scroller.boundingBox();
        await page.mouse.move(
          bounds.x + bounds.width / 2,
          bounds.y + bounds.height / 2,
        );
        await page.keyboard.down("Control");
        await page.mouse.wheel(0, -100);
        await page.keyboard.up("Control");
        await page.waitForFunction(
          () =>
            document.querySelector(".if-gallery-scroll").dataset
              .thumbnailSize === "218",
        );
        const card = page.locator(".if-card-image-button").nth(3);
        await card.dblclick();
        await page.getByRole("dialog", { name: "图片详情" }).waitFor();
        await page.keyboard.press("Escape");
        await page
          .getByRole("dialog", { name: "图片详情" })
          .waitFor({ state: "hidden" });
        // A background insertion must preserve the current scroll until the explicit update.
        await page.evaluate(() => window.insertFixtureFile());
        await page.getByRole("button", { name: "点击更新结果" }).click();
        await page
          .locator('.if-gallery-card[data-file-id="new-entry"]')
          .waitFor();

        // Delay a real route request, navigate again, then deliver the older result last.
        await page.evaluate(() => window.holdNextQuery());
        await page.getByRole("button", { name: "收藏", exact: true }).click();
        await page.waitForFunction(() => window.queryHeld);
        await page
          .getByRole("button", { name: "全部图片", exact: true })
          .click();
        await page
          .locator('.if-gallery-card[data-file-id="new-entry"]')
          .waitFor();
        await page.evaluate(() => window.releaseQuery());
        await page.waitForFunction(() => !window.queryHeld);
        await page.evaluate(
          () =>
            new Promise((resolve) =>
              requestAnimationFrame(() => requestAnimationFrame(resolve)),
            ),
        );
        assert.equal(
          await page.locator(".if-virtual-canvas").getAttribute("data-total"),
          String(count + 1),
        );
        await page
          .locator('.if-gallery-card[data-file-id="2"] .if-card-image-button')
          .click();
        await page.getByRole("button", { name: "优先补全" }).click();
        await page.waitForFunction(() => window.priorityResults.length === 2);
        assert.deepEqual(await page.evaluate(() => window.priorityResults[1]), [
          "10002",
        ]);
        // A slow original selection must not replace the subsequent preview.
        await page.evaluate(() => window.holdNextDetail());
        await page
          .locator('.if-gallery-card[data-file-id="1"] .if-card-image-button')
          .dblclick();
        await page.waitForFunction(() => window.detailHeld);
        await page
          .locator('.if-gallery-card[data-file-id="2"] .if-card-image-button')
          .dblclick();
        await page.waitForFunction(
          () =>
            document.querySelector(".if-viewer-title strong")?.textContent ===
            "2.jpg",
        );
        await page.evaluate(() => window.releaseDetail());
        await page.waitForFunction(() => !window.detailHeld);
        await page.evaluate(
          () =>
            new Promise((resolve) =>
              requestAnimationFrame(() => requestAnimationFrame(resolve)),
            ),
        );
        assert.equal(
          await page.locator(".if-viewer-title strong").textContent(),
          "2.jpg",
        );
        if (dir === candidate) {
          await page.keyboard.press("Escape");
          await page.getByRole("button", { name: "收藏", exact: true }).click();
          await page.getByText("暂时没有匹配的图片", { exact: true }).waitFor();
          const before = await page.evaluate(() => window.perfCalls.pages);
          await page.evaluate(() => window.favoriteFixtureFile());
          await page.locator('.if-gallery-card[data-file-id="2"]').waitFor();
          assert.equal(
            await page.locator(".if-virtual-canvas").getAttribute("data-total"),
            "1",
          );
          const refreshed = await page.evaluate(() => window.perfCalls.pages);
          assert(refreshed > before);
          await page.evaluate(async () => {
            window.fixtureProgress();
            await new Promise((resolve) => setTimeout(resolve, 1800));
            window.fixtureProgress();
          });
          assert.equal(
            await page.evaluate(() => window.perfCalls.pages),
            refreshed,
          );
        }
        assert.deepEqual(errors, []);
        if (!priorVisibleIds) priorVisibleIds = visibleIds;
        else assert.deepEqual(visibleIds, priorVisibleIds);
        console.log(
          JSON.stringify({
            workload: "headless-gallery",
            dir,
            count,
            calls,
            visible: visibleIds.length,
            pagingCpuMs: (loaded.TaskDuration - before.TaskDuration) * 1000,
            scrollCpuMs: (after.TaskDuration - loaded.TaskDuration) * 1000,
            pagingScriptMs:
              (loaded.ScriptDuration - before.ScriptDuration) * 1000,
            scrollScriptMs:
              (after.ScriptDuration - loaded.ScriptDuration) * 1000,
          }),
        );
      } catch (error) {
        console.error(
          dir,
          errors,
          await page.evaluate(() => ({
            loaded:
              document.querySelector(".if-virtual-canvas")?.dataset.loaded,
            total: document.querySelector(".if-virtual-canvas")?.dataset.total,
            top: document.querySelector(".if-gallery-scroll")?.scrollTop,
            ids: [...document.querySelectorAll(".if-gallery-card")]
              .slice(0, 4)
              .map((el) => el.dataset.fileId),
            notices: document.querySelector(".if-notice")?.textContent,
            requests: window.perfCalls,
            body: document.body.textContent.slice(-300),
          })),
        );
        throw error;
      } finally {
        await page.close();
      }
    }
  } finally {
    try {
      await browser?.close();
    } finally {
      ["TEMP", "TMP", "TMPDIR"].forEach((key, i) => {
        if (priorTemp[i] === undefined) delete process.env[key];
        else process.env[key] = priorTemp[i];
      });
      assert.equal(dirname(resolve(testTemp)), tempRoot);
      await rm(testTemp, {
        recursive: true,
        force: true,
        maxRetries: 5,
        retryDelay: 100,
      });
    }
  }
}
