import { spawn } from "node:child_process";
import { readFile, rename, writeFile, rm, stat } from "node:fs/promises";
import { randomUUID } from "node:crypto";
import path from "node:path";
import { createInterface } from "node:readline";
import { pathToFileURL } from "node:url";

const { validateProxySettings } = await import(pathToFileURL(path.join(
  path.dirname(process.execPath), "dist", "src", "core", "network-contract.js",
)));

class BrowserSession {
  constructor(host, directory, proxy) {
    const env = { ...process.env };
    // WebView2's process-wide overrides would merge the Pixiv cookie partition
    // or substitute the main window's proxy if inherited by the source host.
    delete env.WEBVIEW2_USER_DATA_FOLDER;
    delete env.WEBVIEW2_ADDITIONAL_BROWSER_ARGUMENTS;
    this.child = spawn(host, ["--pixiv-session", directory, proxy.mode, proxy.proxyRules ?? ""], {
      env, stdio: ["pipe", "pipe", "inherit"], windowsHide: true,
    });
    this.replies = createInterface({input: this.child.stdout, crlfDelay: Infinity})[Symbol.asyncIterator]();
    this.exited = new Promise(resolve => {
      this.child.once("error", resolve);
      this.child.once("exit", resolve);
    });
    this.child.stdin.on("error", () => {});
  }

  async status() {
    if (!this.child.stdin.writable) throw new Error("Pixiv 浏览器未响应");
    let timeout;
    try {
      this.child.stdin.write("status\n");
      const reply = await Promise.race([
        this.replies.next(),
        this.exited.then(() => { throw new Error("Pixiv 浏览器已退出"); }),
        new Promise((_, reject) => { timeout = setTimeout(() => reject(new Error("无法读取 Pixiv 浏览器会话")), 12000); }),
      ]);
      if (reply.done) throw new Error("Pixiv 浏览器已退出");
      const info = JSON.parse(reply.value);
      if (info.error || typeof info.sessionPresent !== "boolean") throw new Error("无法读取 Pixiv 浏览器会话");
      this.browserPid = info.browserPid;
      return info;
    } finally {
      clearTimeout(timeout);
    }
  }

  async close() {
    this.child.stdin.end();
    const timeout = setTimeout(() => this.child.kill(), 6000);
    try { await this.exited; } finally { clearTimeout(timeout); }
    // Chromium releases the profile after its WebView host exits. A new
    // browser with different proxy options must not attach to that process.
    const deadline = Date.now() + 2500;
    while (this.browserPid && Date.now() < deadline) {
      try { process.kill(this.browserPid, 0); } catch { break; }
      await new Promise(resolve => setTimeout(resolve, 25));
    }
  }
}

export class PixivSession {
  constructor(catalog, profile, host) {
    this.file = path.join(catalog, "network.json");
    this.profile = path.join(profile, "pixiv-webview");
    this.host = host;
    this.queue = Promise.resolve();
    this.proxy = null;
    this.browser = null;
    this.emptyStamp = undefined;
  }

  run(action) {
    const operation = this.queue.then(action);
    this.queue = operation.catch(() => {});
    return operation;
  }

  async load() {
    if (this.proxy) return;
    try {
      const value = JSON.parse(await readFile(this.file, "utf8"));
      validateProxySettings(value);
      this.proxy = value;
    } catch {
      this.proxy = {mode: "system"};
    }
  }

  async stopBrowser() {
    const previous = this.browser;
    this.browser = null;
    if (previous) await previous.close();
  }

  async cookieStamp() {
    try { await stat(this.profile); } catch (error) { if (error.code === "ENOENT") return null; throw error; }
    const folder = path.join(this.profile, "EBWebView", "Default", "Network");
    const stamps = await Promise.all(["Cookies", "Cookies-wal", "Cookies-journal"].map(async name => {
      try {
        const record = await stat(path.join(folder, name), {bigint: true});
        return record.size + ":" + record.mtimeNs + ":" + record.ino;
      } catch (error) { if (error.code === "ENOENT") return "-"; throw error; }
    }));
    return stamps.every(entry => entry === "-") ? undefined : stamps.join("|");
  }

  async snapshot(proxy, force = false) {
    const status = sessionPresent => ({ proxy, sessionPresent, loginWindowOpen: false,
      authenticationVerified: false, authState: "unknown", checkedAt: null, error: null });
    const before = await this.cookieStamp();
    // A never-created profile cannot contain a cookie. A previously inspected
    // empty store is safe to reuse until its files change. Only WebView2 reads
    // cookies; the main process checks filesystem metadata, never cookie values.
    if (!force && !this.browser && (before === null || (before !== undefined && before === this.emptyStamp))) {
      return status(false);
    }
    this.browser = new BrowserSession(this.host, this.profile, proxy);
    try {
      const source = await this.browser.status();
      await this.stopBrowser();
      this.emptyStamp = source.sessionPresent ? undefined : await this.cookieStamp();
      return status(source.sessionPresent);
    } finally {
      await this.stopBrowser();
    }
  }

  invoke(method, payload) {
    return this.run(async () => {
      await this.load();
      if (method === "network.status") return this.snapshot(this.proxy);
      validateProxySettings(payload);
      const changed = this.proxy.mode !== payload.mode || this.proxy.proxyRules !== payload.proxyRules;
      if (changed) await this.stopBrowser();
      const temp = this.file + "." + randomUUID() + ".tmp";
      try {
        const status = await this.snapshot(payload, true);
        await writeFile(temp, JSON.stringify(payload), {flag: "wx"});
        await rename(temp, this.file);
        this.proxy = { ...payload };
        return status;
      } catch (error) {
        if (changed) await this.stopBrowser();
        await rm(temp, {force: true}).catch(() => {});
        throw error;
      }
    });
  }

  close() { return this.run(() => this.stopBrowser()); }
}
