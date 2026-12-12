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
  Object.defineProperty(window, "imageFinder", {value: Object.freeze({
    invoke,
    onProgress: cb => subscribe(progress, cb),
    onAppEvent: cb => subscribe(events, cb),
  })});
})();
