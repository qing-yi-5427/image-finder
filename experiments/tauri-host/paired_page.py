"""Observe the same gallery operations in an isolated CDP target."""
import json
import time
import urllib.error
import urllib.request
from contextlib import contextmanager
from urllib.parse import urlsplit

from websockets.sync.client import connect


def wait_for(get_value, ready, stage, timeout=10):
    deadline = time.monotonic() + timeout
    value = None
    while time.monotonic() < deadline:
        value = get_value()
        if ready(value):
            return value
        time.sleep(0.018)
    raise TimeoutError(f"{stage}: {value!r}")


@contextmanager
def page_session(port, mode, *, on_event=None):
    http = urllib.request.build_opener(urllib.request.ProxyHandler({}))

    def target():
        try:
            with http.open(f"http://127.0.0.1:{port}/json/list", timeout=0.2) as reply:
                pages = json.load(reply)
        except (urllib.error.URLError, OSError, ValueError):
            return None
        for page in pages:
            if page.get("type") != "page":
                continue
            uri = urlsplit(page["url"])
            if ((mode == "electron" and uri.scheme == "file" and uri.path.endswith("/dist/renderer/index.html"))
                    or (mode == "tauri" and uri.hostname == "tauri.localhost")):
                return page["webSocketDebuggerUrl"]
        return None

    address = wait_for(target, bool, "app target")
    with connect(address, proxy=None, close_timeout=0.5, max_size=20_000_000) as ws:
        sequence = 0

        def cdp(method, params):
            nonlocal sequence
            sequence += 1
            ws.send(json.dumps({"id": sequence, "method": method, "params": params}))
            while True:
                response = json.loads(ws.recv(12))
                if response.get("id") == sequence:
                    if "error" in response:
                        raise RuntimeError(response["error"])
                    return response["result"]
                if on_event is not None and "method" in response:
                    on_event(response["method"], response.get("params", {}))

        def js(code):
            result = cdp("Runtime.evaluate", {"expression": code, "returnByValue": True, "awaitPromise": True})
            if "exceptionDetails" in result:
                raise RuntimeError(result["exceptionDetails"])
            return result["result"].get("value")

        yield js, cdp


def exercise(port, mode, started, measure_interactions=False):
    def elapsed():
        return round(1000 * (time.perf_counter() - started), 3)

    with page_session(port, mode) as (js, cdp):
        cdp("Emulation.setDeviceMetricsOverride", {"width": 1184, "height": 761, "deviceScaleFactor": 1, "mobile": False})
        gallery = wait_for(
            lambda: js("""(() => {
                const canvas = document.querySelector('.if-virtual-canvas');
                if (!canvas) return null;
                return { total: canvas.dataset.total, images: [...canvas.querySelectorAll('.if-art img')].map(i => [i.naturalWidth, i.naturalHeight]),
                         first: canvas.querySelector('[data-file-id]')?.dataset.fileId };
            })()"""),
            lambda r: r and r["total"] == "4" and len(r["images"]) == 4 and all(w and h for w, h in r["images"]),
            "four decoded thumbnails",
        )
        thumbnails_ms = elapsed()
        first_id = json.dumps(gallery["first"])
        detail_id = js(f"window.imageFinder.invoke('files.detail', {{fileId: {first_id}}}).then(item=>item.id)")
        if gallery["first"] != detail_id:
            raise AssertionError("Selected file and detail ID disagree")
        js("document.querySelector('.if-card-image-button').dispatchEvent(new MouseEvent('dblclick',{bubbles:true})); true")
        original = wait_for(
            lambda: js("""(() => { const n = document.querySelector('.if-viewer img[src*="variant=original"]');
                       return n && [n.naturalWidth,n.naturalHeight]; })()"""),
            lambda v: v and all(v), "decoded viewer original",
        )
        js("document.querySelector('.if-viewer-exit').click(); true")
        rejected = js(f"window.imageFinder.invoke('images.resolve',{{fileId:{first_id},variant:'original'}}).then(()=>false,()=>true)")
        if not rejected:
            raise AssertionError("Renderer received a privileged image-resolution response")
        preview_ms = elapsed()
        js("""[...document.querySelectorAll('button')].find(b=>(b.getAttribute('aria-label')||b.textContent).trim()==='设置').click(); true""")
        settings = wait_for(
            lambda: js("""({version:document.querySelector('[aria-label="当前运行版本"]')?.textContent,
                       categories:document.querySelectorAll('[aria-label="设置分类"] button').length})"""),
            lambda r: r.get("version") == "Image Finder 0.2.28" and r["categories"] == 4,
            "settings version",
        )
        report = {"thumbnails_ms": thumbnails_ms, "preview_ms": preview_ms, "settings_ms": elapsed(),
                  "gallery": gallery, "original": original, "settings": settings, "privileged_rejected": rejected}
        if measure_interactions:
            from paired_interaction import measure
            report["interactions"] = measure(js)
        return report
