import assert from "node:assert/strict";
import {
  access,
  mkdir,
  mkdtemp,
  readFile,
  realpath,
  rm,
  writeFile,
} from "node:fs/promises";
import { tmpdir } from "node:os";
import path from "node:path";
import { fileURLToPath } from "node:url";
import { _electron as electron } from "playwright-core";

// npm run package:preferences -- [path/to/packaged.exe]
const config = JSON.parse(
  await readFile(new URL("../package.json", import.meta.url), "utf8"),
);
const project = fileURLToPath(new URL("../", import.meta.url));
const [candidate, ...extra] = process.argv.slice(2);
assert.equal(extra.length, 0, "Expected at most one packaged executable path");
const executablePath = await realpath(
  candidate ??
    path.join(
      project,
      config.build.directories.output,
      "win-unpacked",
      "Image Finder.exe",
    ),
);
const temp = await realpath(tmpdir());
const root = await mkdtemp(
  path.join(temp, "image-finder-packaged-preferences-"),
);
const profile = path.join(root, "profile");
const catalog = path.join(root, "catalog");
let application;

try {
  const env = { ...process.env };
  for (const key of Object.keys(env)) {
    if (/^(?:IMAGE_FINDER_|ELECTRON_RUN_AS_NODE$|NODE_OPTIONS$)/i.test(key))
      delete env[key];
  }
  Object.assign(env, {
    APPDATA: path.join(root, "roaming"),
    LOCALAPPDATA: path.join(root, "local"),
    IMAGE_FINDER_AI_HOME: path.join(root, "ai"),
    IMAGE_FINDER_AI_BOOTSTRAP_DISABLED: "1",
    TEMP: root,
    TMP: root,
    TMPDIR: root,
  });
  await Promise.all(
    [
      profile,
      catalog,
      env.APPDATA,
      env.LOCALAPPDATA,
      env.IMAGE_FINDER_AI_HOME,
    ].map((dir) => mkdir(dir)),
  );
  const proxy = { mode: "custom", proxyRules: "127.0.0.1:9" };
  await writeFile(path.join(catalog, "network.json"), JSON.stringify(proxy));

  // One private profile survives all three launches, including normal app shutdowns.
  for (const [before, after] of [
    [false, true],
    [true, false],
    [false, null],
  ]) {
    application = await electron.launch({
      executablePath,
      cwd: root,
      args: [
        `--user-data-dir=${profile}`,
        `--data-dir=${catalog}`,
        "--start-paused",
        "--disable-background-networking",
      ],
      env,
    });
    const runtime = await application.evaluate(({ app }) => ({
      profile: app.getPath("userData"),
      executable: process.execPath,
      version: app.getVersion(),
      packaged: app.isPackaged,
    }));
    assert.equal(await realpath(runtime.profile), await realpath(profile));
    assert.equal(await realpath(runtime.executable), executablePath);
    assert.equal(runtime.packaged, true);
    assert.equal(runtime.version, config.version);

    const page = await application.firstWindow();
    await page.getByRole("button", { name: "设置", exact: true }).click();
    const displayedVersion = page
      .getByLabel("当前运行版本")
      .filter({ hasText: runtime.version });
    await displayedVersion.waitFor();
    assert.equal(
      await displayedVersion.innerText(),
      `Image Finder ${runtime.version}`,
    );
    assert.deepEqual(
      await page.evaluate(() => window.imageFinder.invoke("app.version", {})),
      {
        version: runtime.version,
        packaged: true,
      },
    );
    assert.deepEqual(
      await page.evaluate(() => window.imageFinder.invoke("library.list", {})),
      [],
    );
    const network = await page.evaluate(() =>
      window.imageFinder.invoke("network.status", {}),
    );
    assert.deepEqual(network.proxy, proxy);
    assert.equal(network.sessionPresent, false);

    const toggle = page.getByRole("switch", {
      name: "后台任务运行时防止电脑睡眠",
    });
    await page.waitForFunction(() =>
      document.querySelector("#settings-prevent-sleep:enabled"),
    );
    assert.equal(await toggle.isChecked(), before);
    const readPower = () =>
      page.evaluate(() => window.imageFinder.invoke("power.get", {}));
    assert.deepEqual(await readPower(), {
      enabled: before,
      active: false,
      error: null,
    });
    if (after !== null) {
      await toggle.setChecked(after);
      await page.waitForFunction(() =>
        document.querySelector("#settings-prevent-sleep:enabled"),
      );
      assert.deepEqual(await readPower(), {
        enabled: after,
        active: false,
        error: null,
      });
    }
    await application.close();
    application = undefined;
  }
  await access(path.join(catalog, "catalog.sqlite"));
  console.log(
    `Image Finder ${config.version}: packaged version and power preference passed across three starts.`,
  );
} finally {
  try {
    if (application) await application.close();
  } finally {
    assert.equal(path.dirname(root), temp);
    await rm(root, {
      recursive: true,
      force: true,
      maxRetries: 8,
      retryDelay: 200,
    });
  }
}
