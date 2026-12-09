import { spawn } from "node:child_process";
import { readFile, rename, writeFile, rm, stat } from "node:fs/promises";
import { randomUUID } from "node:crypto";
import path from "node:path";
import { createInterface } from "node:readline";
import { pathToFileURL } from "node:url";

const { validateProxySettings, officialArtworkURL, PIXIV_AUTH_URL } = await import(pathToFileURL(path.join(
  path.dirname(process.execPath), "dist", "src", "core", "network-contract.js",
)));
const { SourceAuthentication } = await import(pathToFileURL(path.join(
  path.dirname(process.execPath), "dist", "src", "core", "source-auth.js",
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
    this.pending = Promise.resolve();
  }

  command(line, maxMs = 12000) {
    const reply = this.pending.then(() => this.exchange(line, maxMs));
    this.pending = reply.catch(() => {});
    return reply;
  }

  async exchange(line, maxMs) {
    if (!this.child.stdin.writable) throw new Error("Pixiv 浏览器未响应");
    let timeout, received = false;
    try {
      this.child.stdin.write(line + "\n");
      const reply = await Promise.race([
        this.replies.next(),
        this.exited.then(() => { throw new Error("Pixiv 浏览器已退出"); }),
        new Promise((_, reject) => { timeout = setTimeout(() => reject(new Error("无法读取 Pixiv 浏览器会话")), maxMs); }),
      ]);
      if (reply.done) throw new Error("Pixiv 浏览器已退出");
      const info = JSON.parse(reply.value);
      received = true;
      if (info.error) throw new Error(info.error);
      if (line === "status") {
        if (typeof info.sessionPresent !== "boolean") throw new Error("无法读取 Pixiv 浏览器会话");
        this.browserPid = info.browserPid;
      }
      return info;
    } catch (error) {
      if (!received) this.child.kill();
      throw error;
    } finally {
      clearTimeout(timeout);
    }
  }

  async close() {
    this.child.stdin.end("close\n");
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
    this.pendingActions = 0;
    this.proxy = null;
    this.browser = null;
    this.inspectedStamp = undefined;
    this.inspectBy = 0;
    this.sessionOnly = false;
    this.fingerprint = null;
    this.loginOpen = false;
    this.verifyTimer = null;
    this.authentication = new SourceAuthentication({
      cookies: {get: async () => this.fingerprint ? [{value: this.fingerprint}] : []},
      fetch: (url, options) => this.fetchSource(url, options, true),
    });
  }

  run(action) {
    this.pendingActions++;
    const operation = this.queue.then(action).finally(() => { this.pendingActions--; });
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

  session(proxy = this.proxy) {
    if (this.closed) throw new Error("Pixiv 浏览器已退出");
    return this.browser ??= new BrowserSession(this.host, this.profile, proxy);
  }

  async fetchSource(url, options, auth = false) {
    if (!(auth ? url === PIXIV_AUTH_URL : officialArtworkURL(url))) throw new Error("Source URL denied");
    options?.signal?.throwIfAborted();
    try {
      const reply = await this.session().command("get " + url, auth ? 17000 : 32500);
      options?.signal?.throwIfAborted();
      const empty = [204, 205, 304].includes(reply.status);
      return new Response(empty ? null : reply.body, {status: reply.status, headers: reply.headers});
    } finally {
      this.inspectedStamp = undefined;
      if ((!this.loginOpen && !this.sessionOnly) || this.browser?.child.killed) await this.stopBrowser();
    }
  }

  request(url, options) {
    return this.run(async () => { await this.load(); return this.fetchSource(url, options); });
  }

  scheduleVerify() {
    clearTimeout(this.verifyTimer);
    this.verifyTimer = setTimeout(() => this.run(() => this.verify(false)).catch(() => {}), 500);
    this.verifyTimer.unref();
  }

  async snapshot(proxy, force = false) {
    const before = await this.cookieStamp();
    // The WebView owns cookie values. A settings poll can reuse its previous
    // answer until the store changes, a cookie expires or the deadline passes.
    if (!force && !this.browser && before === null) {
      this.fingerprint = null;
      return {...await this.authentication.syncSession(), proxy, loginWindowOpen: false};
    }
    if (!force && !this.browser && before !== undefined && before === this.inspectedStamp && Date.now() < this.inspectBy) {
      return {...this.authentication.snapshot(), proxy, loginWindowOpen: false};
    }
    try {
      const source = await this.session(proxy).command("status");
      this.loginOpen = source.loginWindowOpen;
      this.sessionOnly = source.sessionOnly;
      const changed = this.fingerprint !== source.fingerprint;
      this.fingerprint = source.fingerprint;
      const state = await this.authentication.syncSession();
      if (changed && source.sessionPresent) this.scheduleVerify();
      if (!this.loginOpen && !this.sessionOnly) {
        await this.stopBrowser();
        this.inspectedStamp = await this.cookieStamp();
        this.inspectBy = Math.min(Date.now() + 60000, source.expiresAt ? source.expiresAt * 1000 : Infinity);
      }
      return {...state, proxy, loginWindowOpen: this.loginOpen};
    } catch (error) {
      await this.stopBrowser();
      throw error;
    }
  }

  async verify(force) {
    await this.snapshot(this.proxy);
    const state = await this.authentication.verify(force);
    return {...state, proxy: this.proxy, loginWindowOpen: this.loginOpen};
  }

  invoke(method, payload) {
    // Settings and the task list poll this endpoint. A slow external
    // request must never hold their rendering behind its network timeout.
    if (method === "network.status" && this.pendingActions && this.proxy) {
      return Promise.resolve({...this.authentication.snapshot(), proxy: this.proxy, loginWindowOpen: this.loginOpen});
    }
    return this.run(async () => {
      await this.load();
      if (method === "network.status") return this.snapshot(this.proxy);
      if (method === "network.verify") return this.verify(true);
      if (method === "network.connect") {
        await this.session().command("status");
        const opened = await this.browser.command("connect");
        this.loginOpen = !!opened.opened;
        return opened;
      }
      if (method === "network.logout") {
        clearTimeout(this.verifyTimer);
        try {
          const browser = this.session();
          await browser.command("status");
          await browser.command("logout");
          this.loginOpen = false;
          await this.stopBrowser();
          this.inspectedStamp = undefined;
          this.sessionOnly = false;
          const cleared = await this.snapshot(this.proxy, true);
          if (cleared.sessionPresent) throw new Error("Pixiv 会话未清除");
          this.authentication.loggedOut();
          return {...this.authentication.snapshot(), proxy: this.proxy, loginWindowOpen: false};
        } catch (error) {
          await this.stopBrowser();
          this.authentication.reset();
          throw error;
        }
      }
      if (method !== "network.configure") throw new Error("Unknown Pixiv operation");
      validateProxySettings(payload);
      const changed = this.proxy.mode !== payload.mode || this.proxy.proxyRules !== payload.proxyRules;
      const reopen = changed && this.loginOpen;
      if (changed) { await this.stopBrowser(); this.loginOpen = false; }
      const temp = this.file + "." + randomUUID() + ".tmp";
      try {
        if (reopen) await this.session(payload).command("connect");
        const status = await this.snapshot(payload, true);
        await writeFile(temp, JSON.stringify(payload), {flag: "wx"});
        await rename(temp, this.file);
        this.proxy = { ...payload };
        if (changed) {
          this.authentication.reset();
          if (status.sessionPresent) this.scheduleVerify();
        }
        return {...status, ...this.authentication.snapshot()};
      } catch (error) {
        if (changed) await this.stopBrowser();
        await rm(temp, {force: true}).catch(() => {});
        throw error;
      }
    });
  }

  close() {
    this.closed = true;
    clearTimeout(this.verifyTimer);
    this.authentication.close();
    return this.stopBrowser();
  }
}
