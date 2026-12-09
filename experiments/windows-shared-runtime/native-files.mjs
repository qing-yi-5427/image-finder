import { randomBytes } from "node:crypto";
import { createServer } from "node:net";

// Keep decoded originals off disk and large binary payloads off the JSON RPC
// channel. Only the host receives the short-lived loopback port and token.
async function sendImage(png, native) {
  const token = randomBytes(32).toString("hex");
  const peers = new Set();
  const server = createServer(socket => {
    peers.add(socket);
    socket.once("close", () => peers.delete(socket));
    socket.on("error", () => socket.destroy());
    socket.setTimeout(15000, () => socket.destroy());
    function authenticate() {
      const key = socket.read(64);
      if (!key) return;
      socket.off("readable", authenticate);
      if (key.equals(Buffer.from(token, "ascii"))) socket.end(png);
      else socket.destroy();
    }
    socket.on("readable", authenticate);
  });
  await new Promise((resolve, reject) => {
    server.once("error", reject);
    server.listen(0, "127.0.0.1", resolve);
  });
  try { await native("image", {port:server.address().port, token, size:png.length}); }
  finally {
    for (const socket of peers) socket.destroy();
    await new Promise(resolve => server.close(resolve));
  }
}

// Only the Rust host can resume these private file-operation continuations.
// FileActions retains the catalog checks, partial results and confirmation recheck.
export async function nativeFiles(service, moduleUrl) {
  const [{ FileActions }, { NativeFileDrag }, { validateInvocation, boundSourceUrl }] =
    await Promise.all(["electron/file-actions.js", "electron/file-drag.js", "bridge.js"].map(p => import(moduleUrl(p))));
  const invoke = (method, payload) => service.invoke(method, payload);
  const pending = new Map();
  let ticket = 0;
  let dragging = false;
  let closed = false;

  async function perform(method, payload, native) {
    if (method === "files.openSource" || method === "sauce.openCandidate") {
      let artworkId;
      if (method === "files.openSource") {
        artworkId = (await invoke("files.detail", { fileId: payload.fileId })).artworkId;
      } else {
        const items = await invoke("sauce.list", { limit: 500 });
        const item = items.find(v => v.fileId === payload.fileId);
        const candidate = item?.candidates.find(v => v.artworkId === payload.artworkId);
        if (!candidate) throw new Error("候选不存在");
        artworkId = candidate.artworkId;
      }
      await native("external", boundSourceUrl(artworkId));
      return;
    }
    if (method === "files.drag") {
      if (dragging) throw new Error("正在拖出文件，请稍后重试。");
      dragging = true;
      try {
        let delivery;
        const drag = new NativeFileDrag({
          resolve: async fileId => (await invoke("images.resolve", {fileId, variant:"original"})).path,
          start: paths => { delivery = native("drag", paths); },
        });
        const result = await drag.start(payload.fileIds);
        await delivery;
        return result;
      } finally { dragging = false; }
    }
    let reveal;
    const actions = new FileActions({
      invoke,
      // FileActions awaits this dependency and reports write failures for each ID.
      copyFiles: paths => native(payload.format === "paths" ? "paths" : "files", paths),
      copyImage: async original => {
        const { decodeClipboardImage } = await import(moduleUrl("electron/clipboard-image-decode.js"));
        await sendImage(await decodeClipboardImage(original), native);
      },
      openPath: async file => { try { await native("open", file); return ""; } catch (e) { return e.message; } },
      reveal: file => { reveal = native("reveal", file); },
      trash: file => native("trash", file),
      confirmTrash: (count, failed) => native("confirm", {count, failed}),
    });
    const result = await actions.run(method, method === "files.copy" ? {...payload, format:"files"} : payload);
    await reveal;
    return result;
  }

  return {
    start(method, payload) {
      validateInvocation(method, payload);
      let turn = Promise.withResolvers();
      const first = turn.promise;
      function native(action, argument) {
        if (closed) return Promise.reject(new Error("Host exited"));
        const token = ++ticket;
        const reply = Promise.withResolvers();
        pending.set(token, message => {
          turn = Promise.withResolvers();
          if (message.error) reply.reject(new Error(message.error));
          else reply.resolve(message.value);
          return turn.promise;
        });
        turn.resolve({ token, action, argument });
        return reply.promise;
      }
      perform(method, payload, native).then(value => turn.resolve({ value: value ?? null }), error => turn.reject(error));
      return first;
    },
    reply(message) {
      const resume = pending.get(message.token);
      if (!resume) throw new Error("Unknown file operation");
      pending.delete(message.token);
      return resume(message);
    },
    close() {
      closed = true;
      for (const resume of pending.values()) resume({error:"Host exited"}).catch(() => {});
      pending.clear();
    },
  };
}
