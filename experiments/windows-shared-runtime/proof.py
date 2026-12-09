import base64, json, socket, urllib.request
from websockets.sync.client import connect


def loopback():
    s = socket.socket()
    s.bind(("127.0.0.1", 0))
    p = s.getsockname()[1]
    s.close()
    return p


def proof(port, run, desktop, user32, pi):
    import time, ctypes as c
    from ctypes import wintypes as w

    for _ in range(150):
        try:
            data = json.loads(
                urllib.request.urlopen(
                    f"http://127.0.0.1:{port}/json/list", timeout=0.2
                ).read()
            )
            page = next(
                x
                for x in data
                if x["url"] in {
                    "https://app.image-finder.test/index.html",
                    "http://tauri.localhost/",
                    "http://tauri.localhost/index.html",
                }
            )
            break
        except Exception:
            time.sleep(0.06)
    else:
        raise TimeoutError("WebView target on private port")
    with connect(
        page["webSocketDebuggerUrl"],
        proxy=None,
        open_timeout=3,
        close_timeout=0.5,
        max_size=20_000_000,
    ) as ws:
        sequence = 0

        def cmd(method, params):
            nonlocal sequence
            sequence += 1
            pkt = {"id": sequence, "method": method, "params": params}
            ws.send(json.dumps(pkt))
            while True:
                response = json.loads(ws.recv(12))
                if response.get("id") == sequence:
                    if "error" in response:
                        raise ValueError(response["error"])
                    return response["result"]

        def js(text):
            r = cmd(
                "Runtime.evaluate",
                {"expression": text, "returnByValue": True, "awaitPromise": True},
            )
            if "exceptionDetails" in r:
                raise ValueError(str(r["exceptionDetails"]))
            return r["result"]["value"]

        result = js("""(async()=>{const wait=async fn=>{for(let i=0;i<100;i++){const r=fn();if(r)return r;await new Promise(r=>setTimeout(r,40));}throw Error('gallery timeout');};const c=await wait(()=>document.querySelector('.if-virtual-canvas[data-total="4"]'));
    const imgs=await wait(()=>{const a=[...c.querySelectorAll('.if-art img')];return a.length===4&&a.every(n=>n.naturalWidth>0)&&a;});const id=c.querySelector('[data-file-id]').dataset.fileId;const item=await window.imageFinder.invoke('files.detail',{fileId:id});
    const original=new Image();original.src=imgs[0].src.replace('variant=thumbnail','variant=original');await original.decode();
    let rejected=false;try{await window.imageFinder.invoke('images.resolve',{fileId:id,variant:'original'});}catch{rejected=true;}
    if(!rejected||item.id!==id)throw Error('path boundary');return {total:c.dataset.total,srcOrigin:location.origin,thumbnails:imgs.map(i=>[i.naturalWidth,i.naturalHeight]),original:[original.naturalWidth,original.naturalHeight],detailId:id,rejected};})()""")
        for section in ("gallery", "settings"):
            if section == "settings":
                result["settings"] = js(
                    """(async()=>{[...document.querySelectorAll('button')].find(b=>(b.getAttribute('aria-label')||b.textContent).trim()==='设置').click();for(let i=0;i<100;i++){const n=document.querySelector('[aria-label="当前运行版本"]');if(n?.textContent==='Image Finder 0.2.28'){return {version:n.textContent,categories:document.querySelectorAll('[aria-label="设置分类"] button').length};}await new Promise(r=>setTimeout(r,20));}throw Error('version timeout');})()"""
                )
            (run / (section + ".png")).write_bytes(
                base64.b64decode(
                    cmd("Page.captureScreenshot", {"format": "png"})["data"]
                )
            )
    enum = c.WINFUNCTYPE(w.BOOL, w.HWND, w.LPARAM)
    found = []

    @enum
    def visit(h, _):
        who = w.DWORD()
        user32.GetWindowThreadProcessId(h, c.byref(who))
        title = c.create_unicode_buffer(200)
        user32.GetWindowTextW(h, title, 200)
        if (
            who.value == pi.dwProcessId
            and title.value == "Image Finder"
            and user32.IsWindowVisible(h)
        ):
            found.append(h)
        return True

    user32.EnumDesktopWindows.argtypes = [w.HANDLE, enum, w.LPARAM]
    user32.EnumDesktopWindows(desktop, visit, 0)
    if len(found) != 1:
        raise RuntimeError("Expected one product window on alternate desktop")
    result["verifiedHwnd"] = found[0]
    (run / "report.json").write_text(
        json.dumps(result, ensure_ascii=False, indent=2), encoding="utf8"
    )
    user32.PostMessageW.argtypes = [w.HWND, w.UINT, w.WPARAM, w.LPARAM]
    user32.PostMessageW(found[0], 0x10, 0, 0)
