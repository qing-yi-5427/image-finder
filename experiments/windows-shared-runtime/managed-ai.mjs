import path from "node:path";
import { existsSync } from "node:fs";
import { randomUUID } from "node:crypto";

// Profile selection and storage protection match the Electron host. The catalog
// service supplies the existing environment inspector, migrator and cleanup gate.
export async function openAiStorage(program, profile, catalog, preferenceFile, moduleUrl) {
  const { AiEnvironment, isOwnedAiHome, markManagedAiHome, syncBundledAiResources } = await import(moduleUrl("electron/ai-environment.js"));
  const { readAiHomePreferences } = await import(moduleUrl("electron/ai-preferences.js"));
  const preferences = await readAiHomePreferences(preferenceFile);
  const defaultHome = path.join(profile, "ai-runtime");
  const inherited = process.env.IMAGE_FINDER_PROBE_AI_HOME;
  let managed = inherited ? defaultHome : (preferences.directory ?? defaultHome);
  let warning = inherited ? null : preferences.configurationError;
  if (inherited) {
    process.env.IMAGE_FINDER_AI_HOME = inherited;
  } else {
    const bundled = path.join(program, "ai-runtime");
    const offline = ["models/wd/model.onnx", "models/wd/selected_tags.csv", "models/semantic/image.onnx",
      "models/semantic/text.onnx", "models/semantic/vocab.txt", "models-ready.json"].every(
      name => existsSync(path.join(bundled, name))) &&
      ["python/python.exe", "python/cpython-3.12.13-windows-x86_64-none/python.exe"].some(
        name => existsSync(path.join(bundled, name)));
    const home = preferences.directory ?? (offline ? bundled : defaultHome);
    process.env.IMAGE_FINDER_AI_HOME = home;
    if (preferences.directory && !await isOwnedAiHome(home)) {
      process.env.IMAGE_FINDER_AI_BOOTSTRAP_DISABLED = "1";
      warning = "配置的 AI 环境位置不可用或管理标记无效，未自动切换或写入其他目录；请检查原位置，重新连接后重启应用。";
    }
    if (home !== bundled && process.env.IMAGE_FINDER_AI_BOOTSTRAP_DISABLED !== "1") {
      try {
        await syncBundledAiResources(bundled, home);
        if (!preferences.directory) await markManagedAiHome(home, defaultHome);
      } catch {
        process.env.IMAGE_FINDER_AI_BOOTSTRAP_DISABLED = "1";
        warning = "AI 环境目录不可写或资源不可用，已保留当前配置；请检查磁盘与目录权限后重启应用。";
      }
    }
  }
  const maintaining = Symbol("AI environment maintenance");
  let maintenance = null;
  return {
    check(method) {
      if (maintenance === null) return;
      if (method.startsWith("ai.") && !["ai.status", "ai.progress", "ai.environment"].includes(method))
        throw new Error("AI 环境正在维护，请稍后重试");
      if (method === "library.add" || method === "library.relocate") throw new Error("AI 环境正在维护，请稍后调整图库目录");
    },
    beginSelection() {
      this.check("ai.environmentSelect");
      maintenance = randomUUID();
      return maintenance;
    },
    async finishSelection(service, token, selectedFolder) {
      if (typeof token !== "string" || token !== maintenance) throw new Error("AI 环境选择请求已失效");
      // Consume the token before awaiting validation, disk access or migration.
      maintenance = maintaining;
      try {
        const folder = await selectedFolder();
        if (folder === null) return null;
        const selected = await service.invoke("ai.configureHome", {directory: path.join(folder, ".image-finder-ai")});
        managed = process.env.IMAGE_FINDER_AI_HOME = selected.directory;
        warning = selected.warning;
        return selected;
      } finally { maintenance = null; }
    },
    async environment(service, clear) {
      if (clear) maintenance = maintaining;
      let prepared = false;
      try {
        const state = await service.invoke("ai.status", {});
        const paths = (await service.invoke("library.list", {})).map(root => root.path);
        const environment = new AiEnvironment(state.home, managed, catalog);
        const info = await environment.inspect(paths);
        if (!clear) return {...info, error: [info.error, warning].filter(Boolean).join("；") || null};
        if (!info.cleanupSupported) throw new Error(info.error ?? "AI 环境不支持清理");
        await service.invoke("ai.prepareCleanup", {});
        prepared = true;
        return await environment.clear(paths);
      } finally {
        try { if (prepared) await service.invoke("ai.finishCleanup", {}); }
        finally { if (clear) maintenance = null; }
      }
    },
  };
}
