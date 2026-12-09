"""Exercise Tauri Pixiv proxy setup and an isolated WebView2 cookie jar without contacting Pixiv."""
import argparse
import ctypes as c
from ctypes import wintypes as w
import json
import msvcrt
import os
from pathlib import Path
import socket
import sqlite3
import subprocess
import tempfile
import time
import urllib.request

import win32con
import win32event
import win32process
from websockets.sync.client import connect

from paired_page import page_session, wait_for
from paired_run import sample


def inspect_browser(exe, run, desktop, mode, address, seed_cookie=False, cookie_lifetime_seconds=3600):
    """Use only this test's child, private desktop and private DevTools endpoint."""
    name = c.create_unicode_buffer(1024)
    size = w.DWORD()
    u = c.windll.user32
    u.GetUserObjectInformationW.argtypes = [w.HANDLE, c.c_int, c.c_void_p, w.DWORD, c.POINTER(w.DWORD)]
    if not u.GetUserObjectInformationW(int(desktop), 2, name, c.sizeof(name), c.byref(size)):
        raise c.WinError()
    profile = run / "profile" / "pixiv-webview"
    with socket.socket() as sock:
        sock.bind(("127.0.0.1", 0))
        port = sock.getsockname()[1]
    env = dict(os.environ)
    for key, directory in (("TEMP","tmp"),("TMP","tmp"),("APPDATA","roaming"),("LOCALAPPDATA","local")):
        env[key] = str(run / directory)
    env.pop("WEBVIEW2_USER_DATA_FOLDER", None)
    env["WEBVIEW2_ADDITIONAL_BROWSER_ARGUMENTS"] = f"--enable-automation --remote-debugging-address=127.0.0.1 --remote-debugging-port={port}"
    rd, wr = os.pipe()
    with os.fdopen(rd, "rb") as child_input, os.fdopen(wr, "wb") as input_, tempfile.TemporaryFile(dir=run) as output, tempfile.TemporaryFile(dir=run) as errors:
        info = win32process.STARTUPINFO()
        info.lpDesktop = name.value
        info.dwFlags = win32con.STARTF_USESTDHANDLES
        handles = [msvcrt.get_osfhandle(f.fileno()) for f in (child_input, output, errors)]
        for handle in handles:
            os.set_handle_inheritable(handle, True)
        info.hStdInput, info.hStdOutput, info.hStdError = handles
        args = [str(exe), "--pixiv-session", str(profile), mode, address]
        try:
            process, thread, _, _ = win32process.CreateProcess(str(exe), subprocess.list2cmdline(args), None, None,
                True, win32con.CREATE_NO_WINDOW, env, str(run), info)
        finally:
            for handle in handles:
                os.set_handle_inheritable(handle, False)
        try:
            http = urllib.request.build_opener(urllib.request.ProxyHandler({}))
            def target():
                try:
                    with http.open(f"http://127.0.0.1:{port}/json/list", timeout=.25) as reply:
                        return next((p["webSocketDebuggerUrl"] for p in json.load(reply) if p["type"]=="page" and p["url"]=="about:blank"), None)
                except OSError:
                    return None
            with connect(wait_for(target, bool, "private source browser"), proxy=None, close_timeout=.3) as ws:
                def command(method, params):
                    ws.send(json.dumps({"id":1,"method":method,"params":params}))
                    while True:
                        result = json.loads(ws.recv(5))
                        if "error" in result: raise AssertionError(result["error"])
                        if result.get("id") == 1: return result["result"]
                switches = command("Browser.getBrowserCommandLine", {})["arguments"]
                effective = [s for s in switches if s == "--no-proxy-server" or s.startswith("--proxy-server=")]
                expected = {"direct":["--no-proxy-server"], "system":[], "custom":["--proxy-server="+address]}[mode]
                assert effective == expected, (mode, effective)
                if seed_cookie:
                    assert command("Network.setCookie", {"name":"PHPSESSID","value":"invalid-offline-fixture",
                        "url":"https://www.pixiv.net/", "domain":".pixiv.net", "path":"/",
                        "httpOnly":True, "secure":True, "expires":time.time()+cookie_lifetime_seconds})["success"]
            input_.write(b"status\n")
            input_.close()
            if win32event.WaitForSingleObject(process, 10000) != win32event.WAIT_OBJECT_0:
                raise TimeoutError("Source profile did not close")
            assert win32process.GetExitCodeProcess(process) == 0
            output.seek(0)
            status = json.loads(output.read())
            assert status["sessionPresent"] == seed_cookie and not status["loginWindowOpen"]
        finally:
            if win32event.WaitForSingleObject(process, 0) == win32event.WAIT_TIMEOUT:
                win32process.TerminateProcess(process, 1)
            thread.Close()
            process.Close()


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    for key in ("seed", "exe", "out"):
        parser.add_argument("--"+key, required=True, type=lambda s: Path(s).resolve())
    args = parser.parse_args()
    def scenario(port, mode, desktop, _, run):
        with page_session(port, mode) as (js, cdp):
            wait_for(lambda: js("!!document.querySelector('.if-window-controls button')"), bool, "gallery")
            def api(method, payload=None):
                return js(f"window.imageFinder.invoke({json.dumps(method)}, {json.dumps(payload or {})})")
            assert api("network.status")["sessionPresent"] is False
            assert not (run / "profile" / "pixiv-webview").exists()
            invalid = js("window.imageFinder.invoke('network.configure',{mode:'custom',proxyRules:'bad address'}).then(()=>false,()=>true)")
            assert invalid
            for proxy in ({"mode":"direct"}, {"mode":"system"}, {"mode":"custom", "proxyRules":"socks5://127.0.0.1:9"}):
                assert api("network.configure", proxy)["proxy"] == proxy
                assert json.loads((run/"catalog"/"network.json").read_text(encoding="utf8")) == proxy
                inspect_browser(args.exe,run,desktop,proxy["mode"],proxy.get("proxyRules",""),seed_cookie=proxy["mode"]=="custom")
            actual = api("network.status")
            assert actual["sessionPresent"] and not actual["authenticationVerified"] and actual["authState"] == "unknown"
            assert "invalid-offline-fixture" not in json.dumps(actual)
            assert api("network.configure", {"mode":"direct"})["sessionPresent"]

            with sqlite3.connect(run/"catalog"/"catalog.sqlite") as db:
                db.execute("INSERT INTO jobs(id,artwork_id,status,updated_at) VALUES('source-test','10203040','failed',0)")
            js("document.querySelector('button[aria-label=\"查看后台任务\"]').click(); true")
            wait_for(lambda: js("[...document.querySelectorAll('summary')].some(e=>e.textContent.startsWith('Pixiv任务详情'))"), bool, "Pixiv task details")
            js("[...document.querySelectorAll('summary')].find(e=>e.textContent.startsWith('Pixiv任务详情')).click(); true")
            wait_for(lambda: js("!!document.querySelector('.if-job-row')"), bool, "real Pixiv row")
            js("document.querySelector('.if-job-row').scrollIntoView(); true")
            dimensions = wait_for(lambda: js("(()=>{const i=document.querySelector('.if-job-row img'); return i&&[i.naturalWidth,i.naturalHeight]})()"), lambda value: value and all(value), "Pixiv row thumbnail")
            return {"observedBrowserProxyModes":["direct","system","custom"], "syntheticSessionSurvivedProxyChange":True, "queueThumbnail":dimensions}
    print(json.dumps(sample("tauri", args.exe, args.seed, args.out, scenario=scenario)))


if __name__ == "__main__":
    main()
