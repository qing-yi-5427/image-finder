// npm test -- [Node test flags] [compiled test paths or globs]
import assert from "node:assert/strict";
import { spawn } from "node:child_process";
import { once } from "node:events";
import { mkdir, mkdtemp, realpath, rm, writeFile } from "node:fs/promises";
import { tmpdir } from "node:os";
import path from "node:path";
import { fileURLToPath } from "node:url";
import { parseArgs } from "node:util";
import electron from "electron";

const project = fileURLToPath(new URL("../", import.meta.url));
const args = process.argv.slice(2);
// Recognize separate option values so a name pattern or a reporter is not
// mistaken for an explicit test file. Pass all flags through to Node itself.
const valueOptions = [
  "test-name-pattern",
  "test-skip-pattern",
  "test-concurrency",
  "test-timeout",
  "test-shard",
  "test-reporter",
  "test-reporter-destination",
  "test-rerun-failures",
  "test-coverage-branches",
  "test-coverage-exclude",
  "test-coverage-functions",
  "test-coverage-include",
  "test-coverage-lines",
  "test-global-setup",
  "test-isolation",
  "experimental-test-isolation",
  "test-random-seed",
  "import",
  "require",
];
const { positionals } = parseArgs({
  args,
  strict: false,
  allowPositionals: true,
  options: Object.fromEntries(
    valueOptions.map((name) => [name, { type: "string", multiple: true }]),
  ),
});
if (!positionals.length) args.push("dist/tests/*.test.js");

const tempBase = await realpath(tmpdir());
const root = await mkdtemp(path.join(tempBase, "image-finder-npm-test-"));
try {
  // Fake Python workers in the suite are CommonJS programs launched by Electron.
  // They must remain CommonJS even when TEMP belongs to a project with type: module.
  await writeFile(
    path.join(root, "package.json"),
    '{"private":true,"type":"commonjs"}\n',
  );
  const env = { ...process.env };
  for (const key of Object.keys(env)) {
    if (key.toUpperCase().startsWith("IMAGE_FINDER_")) delete env[key];
  }
  const dirs = {
    TEMP: root,
    TMP: root,
    TMPDIR: root,
    APPDATA: path.join(root, "roaming"),
    LOCALAPPDATA: path.join(root, "local"),
    XDG_CONFIG_HOME: path.join(root, "config"),
    XDG_DATA_HOME: path.join(root, "data"),
    XDG_CACHE_HOME: path.join(root, "cache"),
    IMAGE_FINDER_AI_HOME: path.join(root, "ai-runtime"),
    IMAGE_FINDER_DATA_DIR: path.join(root, "library"),
  };
  await Promise.all(
    [...new Set(Object.values(dirs))].map((dir) =>
      mkdir(dir, { recursive: true }),
    ),
  );
  Object.assign(env, dirs, {
    IMAGE_FINDER_AI_SCRIPTS: path.join(project, "scripts"),
    ELECTRON_RUN_AS_NODE: "1",
  });
  const child = spawn(electron, ["--test", ...args], {
    cwd: project,
    env,
    stdio: "inherit",
    windowsHide: true,
  });
  const stop = () => child.kill();
  process.once("SIGINT", stop);
  process.once("SIGTERM", stop);
  try {
    const [code] = await once(child, "close");
    process.exitCode = code ?? 1;
  } finally {
    process.removeListener("SIGINT", stop);
    process.removeListener("SIGTERM", stop);
  }
} finally {
  assert.equal(path.dirname(path.resolve(root)), tempBase);
  await rm(root, {
    recursive: true,
    force: true,
    maxRetries: 6,
    retryDelay: 150,
  });
}
