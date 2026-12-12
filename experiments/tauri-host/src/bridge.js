(() => {
  if (window.top !== window || location.origin !== "http://tauri.localhost") return;
  let opening;
  let ready = false;
  function invoke(method, payload = {}) {
    const api = window.__TAURI_INTERNALS__;
    if (ready || method === "window.control") return api.invoke("dispatch", {method, payload});
    // Resolve the host-only endpoint once per document, before any catalog
    // result can cause an image to render. Keep it out of the HTML and cache.
    opening ??= api.invoke("image_base").then(value => {
      Object.defineProperty(window, "imageFinderMediaBase", {value});
      ready = true;
    }).catch(error => {
      opening = undefined;
      throw error;
    });
    return opening.then(() => api.invoke("dispatch", {method, payload}));
  }
  const progress = new Set();
  const events = new Set();
  const channels = new Map([[progress, "image-finder-progress"], [events, "image-finder-app-event"]]);
  // Keep one native listener per event for the lifetime of this document.
  const listening = new Set();
  function subscribe(listeners, callback) {
    if (typeof callback !== "function") throw new Error("Callback required");
    listeners.add(callback);
    if (!listening.has(listeners)) {
      listening.add(listeners);
      const api = window.__TAURI_INTERNALS__;
      const handler = api.transformCallback(({payload}) => {
        for (const notify of Array.from(listeners)) notify(payload);
      });
      api.invoke("plugin:event|listen", {
        event: channels.get(listeners), target: {kind: "WebviewWindow", label: "main"}, handler,
      }).catch(error => {
        api.unregisterCallback(handler);
        listening.delete(listeners);
        console.error("Desktop event subscription failed", error);
      });
    }
    return () => listeners.delete(callback);
  }
  // Keep only browser resources, never detached React trees. A new viewer
  // navigation always validates the original before assigning its URL.
  const recent = new Map();
  const visits = new Set();
  let repeatsNeeded = 0;
  let expiry;
  function clearOriginals() {
    clearTimeout(expiry);
    recent.clear();
    visits.clear();
    repeatsNeeded = 0;
  }
  const originals = Object.freeze({
    version: fileId => invoke("viewer.originalVersion", {fileId}),
    clear: clearOriginals,
    remember(img, bytes) {
      const src = img.currentSrc;
      if (!img.isConnected || !img.complete || !src || !src.startsWith(window.imageFinderMediaBase) ||
          !Number.isSafeInteger(bytes) || bytes <= 0) return;
      const pixels = img.naturalWidth * img.naturalHeight;
      if (!pixels || pixels > 32 * 1024 * 1024 || bytes > 64 * 1024 * 1024) return;
      clearTimeout(expiry);
      expiry = setTimeout(clearOriginals, 5000);
      // A long walk straight back through the gallery is still a scan. The
      // first revisit starts a fresh window. Wait for a repeat within that
      // window before retaining images again. Short loops never suspend.
      if (visits.has(src)) {
        visits.clear();
        if (repeatsNeeded) repeatsNeeded--;
      }
      visits.add(src);
      if (visits.size > 4) {
        visits.delete(visits.values().next().value);
        recent.clear();
        repeatsNeeded = 2;
      }
      if (repeatsNeeded) return;
      const hit = recent.get(src);
      recent.delete(src);
      const image = hit?.image ?? new Image();
      if (!hit) image.src = src;
      recent.set(src, {image, bytes, pixels});
      let count = 0, total = 0, area = 0;
      for (const [key, item] of [...recent].reverse()) {
        total += item.bytes;
        area += item.pixels;
        if (++count > 4 || total > 144 * 1024 * 1024 || area > 80 * 1024 * 1024) recent.delete(key);
      }
    },
  });
  Object.defineProperty(window, "imageFinder", {value: Object.freeze({
    originals,
    invoke,
    onProgress: cb => subscribe(progress, cb),
    onAppEvent: cb => subscribe(events, cb),
  })});
})();
