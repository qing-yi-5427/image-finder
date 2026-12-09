(() => {
  if (window.top !== window || location.origin !== 'https://app.image-finder.test') return;
  const pending = new Map();
  const progress = new Set();
  const events = new Set();
  let sequence = 0;
  chrome.webview.addEventListener('message', ({ data }) => {
    if (data.type === 'progress') { for (const callback of progress) callback(data.value); return; }
    if (data.type === 'app-event') { for (const callback of events) callback(data.value); return; }
    const request = pending.get(data.id);
    if (!request) return;
    pending.delete(data.id);
    if (typeof data.error === 'string') request.reject(new Error(data.error));
    else request.resolve(data.result);
  });
  function subscribe(target, fn) {
    if (typeof fn !== 'function') throw new Error('Callback required');
    target.add(fn); return () => target.delete(fn);
  }
  Object.defineProperty(window, 'imageFinder', { value: Object.freeze({
    invoke(method, payload = {}) {
      return new Promise((resolve, reject) => {
        const id = ++sequence;
        const data = JSON.stringify({ id, method, payload });
        pending.set(id, {resolve, reject});
        chrome.webview.postMessage('rpcjson:' + data);
      });
    },
    onProgress(fn) { return subscribe(progress, fn); },
    onAppEvent(fn) { return subscribe(events, fn); }
  }) });
})();
