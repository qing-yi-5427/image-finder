(() => {
  if (window.top !== window || location.hostname !== "tauri.localhost") return;
  const progress = new Set();
  const events = new Set();
  function subscribe(listeners, callback) {
    if (typeof callback !== "function") throw new Error("Callback required");
    listeners.add(callback);
    return () => listeners.delete(callback);
  }
  Object.defineProperty(window, "imageFinder", {value: Object.freeze({
    invoke: (method, payload = {}) => window.__TAURI_INTERNALS__.invoke("dispatch", {method, payload}),
    onProgress: cb => subscribe(progress, cb),
    onAppEvent: cb => subscribe(events, cb),
  })});
})();
