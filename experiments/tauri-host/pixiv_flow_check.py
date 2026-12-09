"""Check the Tauri Pixiv UI and queue with a private WebView2 and synthetic HTTP responses.

--public-artwork optionally runs one anonymous artwork request from the original
executable, without the offline fixture or any imported profile.
"""
import argparse
import base64
import json
from pathlib import Path
import shutil
import socket
import subprocess
import tempfile
import threading
import time
import urllib.request
from contextlib import contextmanager
from urllib.parse import urlsplit

from websockets.sync.client import connect
from websockets.exceptions import ConnectionClosed

from paired_page import page_session, wait_for
from paired_run import sample


@contextmanager
def private_run():
    directory = tempfile.TemporaryDirectory(prefix="image-finder-pixiv-flow-")
    try:
        yield directory.name
    finally:
        deadline = time.monotonic() + 12
        while True:
            try:
                directory.cleanup()
                break
            except OSError as error:
                if error.winerror not in (5, 32, 145) or time.monotonic() >= deadline:
                    raise
                time.sleep(.2)


def invoke(js, method, payload=None, timeout=10):
    args = json.dumps([method, payload or {}])
    js(f"""window.__flowResult = null; window.imageFinder.invoke(...{args}).then(
        v=>window.__flowResult={{ok:true,v}},e=>window.__flowResult={{ok:false,error:String(e)}}); true""")
    result = wait_for(lambda: js("window.__flowResult"), bool, method, timeout=timeout)
    if not result["ok"]:
        raise RuntimeError(f"{method}: {result['error']}")
    return result.get("v")


def button(js, label, scope="document"):
    script = f"""(() => {{const b=[...{scope}.querySelectorAll('button')].find(
        b=>!b.disabled && (b.getAttribute('aria-label') || b.textContent).trim() === {json.dumps(label)});
        if (b) b.click(); return !!b}})()"""
    wait_for(lambda: js(script), bool, label)


class SourceResponses(threading.Thread):
    def __init__(self, port):
        super().__init__(daemon=True)
        self.port = port
        self.stop_event = threading.Event()
        self.ready = threading.Event()
        self.cookie_requested = threading.Event()
        self.cookie_installed = threading.Event()
        self.seen = []
        self.requests_with_fixture_cookie = set()
        self.private_cookie_checks = []
        self.auth_response = "anonymous"
        self.failure = None

    def run(self):
        plain_http = urllib.request.build_opener(urllib.request.ProxyHandler({}))
        def endpoint():
            if self.stop_event.is_set():
                raise InterruptedError()
            try:
                with plain_http.open(f"http://127.0.0.1:{self.port}/json/version", timeout=.3) as r:
                    return json.load(r)["webSocketDebuggerUrl"]
            except OSError:
                return None
        try:
            with connect(wait_for(endpoint, bool, "private Pixiv CDP", timeout=25), proxy=None, close_timeout=.3) as ws:
                self.serve(ws)
        except (ConnectionClosed, InterruptedError):
            pass
        except Exception as e:
            self.failure = e

    def serve(self, ws):
        pending = {}
        next_id = 0
        def send(method, params, session=None, then=None):
            nonlocal next_id
            next_id += 1
            req = {"id":next_id, "method":method, "params":params}
            if session:
                req["sessionId"] = session
            if then:
                pending[next_id] = then
            ws.send(json.dumps(req))
        send("Target.setAutoAttach", {"autoAttach":True, "waitForDebuggerOnStart":True, "flatten":True,
                                      "filter":[{"type":"page","exclude":False}]})
        cookie_sent = False
        while not self.stop_event.is_set():
            if self.cookie_requested.is_set() and not cookie_sent:
                # The synthetic account exists only inside this expendable source-browser profile.
                send("Storage.setCookies", {"cookies":[{"name":"PHPSESSID", "value":"private-offline-fixture",
                     "domain":".pixiv.net","path":"/","secure":True,"httpOnly":True}]},
                     then=lambda _: self.cookie_installed.set())
                cookie_sent = True
            try:
                message = json.loads(ws.recv(timeout=.1))
            except TimeoutError:
                continue
            if "id" in message:
                completed = pending.pop(message["id"], None)
                if completed and "error" not in message:
                    completed(message["result"])
                continue
            event, p = message["method"], message["params"]
            if event == "Target.attachedToTarget":
                session = p["sessionId"]
                def resume(_, s=session):
                    send("Runtime.runIfWaitingForDebugger", {}, s)
                    self.ready.set()
                send("Fetch.enable", {"patterns":[{"urlPattern":"*", "requestStage":"Request"}]}, session, resume)
            if event == "Fetch.requestPaused":
                url = urlsplit(p["request"]["url"])
                if any(k.lower() == "cookie" and "PHPSESSID=private-offline-fixture" in v
                       for k, v in p["request"]["headers"].items()):
                    self.requests_with_fixture_cookie.add(url.path)
                code, headers, body = self.response(url)
                response = {"requestId":p["requestId"],"responseCode":code,
                            "responseHeaders":[{"name":k,"value":v} for k,v in headers.items()],
                            "body":base64.b64encode(body.encode()).decode()}
                session = message["sessionId"]
                if url.hostname == "www.pixiv.net" and url.path.startswith("/ajax/"):
                    def inspected(result, stage=self.seen[-1], s=session, answer=response):
                        present = any(c["name"] == "PHPSESSID" and c["value"] == "private-offline-fixture"
                                      for c in result["cookies"])
                        self.private_cookie_checks.append((stage, present))
                        send("Fetch.fulfillRequest", answer, s)
                    send("Network.getCookies", {"urls":[url.geturl()]}, session, inspected)
                else:
                    send("Fetch.fulfillRequest", response, session)

    def response(self, url):
        headers = {"Content-Type":"application/json; charset=utf-8", "Cache-Control":"no-store"}
        if url.hostname == "accounts.pixiv.net" and url.path == "/login":
            self.seen.append("login")
            return 200, {"Content-Type":"text/html; charset=utf-8"}, "<!doctype html><title>Offline Pixiv login</title>"
        if url.hostname == "www.pixiv.net" and url.path == "/ajax/user/self":
            self.seen.append(self.auth_response)
            if self.auth_response == "redirect":
                return 302, {**headers, "Location":"https://accounts.pixiv.net/login"}, ""
            if self.auth_response == "rate_limit":
                return 429, {**headers, "Retry-After":"20"}, "{}"
            account = None if self.auth_response == "anonymous" else {"id":"42","name":"Fixture"}
            return 200, headers, json.dumps({"lang":"zh","services":{},"userData":account})
        if url.hostname == "www.pixiv.net" and url.path.startswith("/ajax/illust/"):
            art = url.path.rsplit("/", 1)[1]
            if art == "10203040":
                self.seen.append("artwork-200")
                return 200, headers, json.dumps({"error":False, "body":{"illustId":art, "illustTitle":"Offline artwork",
                     "userId":"42","userName":"Fixture","pageCount":1,"tags":{"tags":[{"tag":"Fixture tag"}]}}})
            if art == "10203041":
                self.seen.append("artwork-429")
                return 429, {**headers,"Retry-After":"1800"}, "{}"
        return 404, headers, "{}"


def enqueue(js, artwork):
    assert invoke(js, "jobs.enqueue", {"artworkIds":[artwork], "priority":5}) == 1
    source = invoke(js, "jobs.list", {"limit":1})["source"]
    if source["paused"]:
        invoke(js, "jobs.resume")


def completed_job(js, artwork, timeout=45):
    def row():
        rows = invoke(js, "jobs.list", {"artworkId":artwork,"limit":1})["items"]
        return rows[0] if rows and rows[0]["status"] not in ("waiting", "running") else None
    return wait_for(row, bool, "Pixiv queue result", timeout=timeout)


def offline(port, mode, _desktop, _pid, _run, fixture):
    with page_session(port, mode) as (js, _):
        wait_for(lambda: js("typeof window.imageFinder?.invoke"), lambda v: v=="function", "renderer")
        assert not invoke(js, "network.status")["sessionPresent"]
        button(js, "设置")
        wait_for(lambda: js("""(() => {const b=document.querySelector('[aria-controls="settings-panel-sources"]');
            if(b)b.click(); return !!b})()"""), bool, "source settings")
        section = "document.querySelector('#settings-panel-sources')"
        button(js, "连接 Pixiv", section)
        wait_for(lambda: invoke(js, "network.status")["loginWindowOpen"], bool, "login window", 20)
        assert fixture.ready.wait(8), f"Source browser not attached: {fixture.failure}"
        anonymous = invoke(js, "network.verify", timeout=23)
        assert anonymous["authState"] == "unauthenticated" and not anonymous["sessionPresent"], anonymous
        fixture.auth_response = "authenticated"
        fixture.cookie_requested.set()
        assert fixture.cookie_installed.wait(5), "Unable to seed the synthetic login"
        auth = invoke(js, "network.verify", timeout=23)
        assert auth["sessionPresent"] and auth["authenticationVerified"] and auth["authState"] == "authenticated", auth
        enqueue(js, "10203040")
        first = completed_job(js, "10203040")
        assert first["status"] == "done" and first["title"] == "Offline artwork", first["status"]
        files = invoke(js, "files.query")["items"]
        assert any(f["title"] == "Offline artwork" and f["creatorName"] == "Fixture" for f in files)
        enqueue(js, "10203041")
        limited = completed_job(js, "10203041")
        assert limited["status"] == "retry_wait" and limited["nextRunAt"] > 1000*(time.time()+1750), limited["status"]
        source = invoke(js, "jobs.list", {"limit":1})["source"]
        assert source["paused"] and source["reason"].startswith("rate_limit")
        fixture.auth_response = "rate_limit"
        throttled = invoke(js, "network.verify", timeout=23)
        assert throttled["sessionPresent"] and throttled["error"]["code"] == "http", throttled
        fixture.auth_response = "redirect"
        start = time.monotonic()
        redirected = invoke(js, "network.verify", timeout=23)
        redirect_ms = round(1000 * (time.monotonic()-start))
        button(js, "退出登录", section)
        out = wait_for(lambda: invoke(js,"network.status"), lambda s: not s["sessionPresent"] and not s["loginWindowOpen"],
                       "logout cleared the private profile", 25)
        assert "fingerprint" not in out
        assert {"artwork-200","artwork-429","anonymous","authenticated","redirect","rate_limit"}.issubset(fixture.seen)
        assert {("anonymous", False), ("authenticated", True), ("artwork-200", True),
                ("artwork-429", True)}.issubset(fixture.private_cookie_checks)
        assert {"/ajax/user/self", "/ajax/illust/10203040", "/ajax/illust/10203041"}.issubset(
            fixture.requests_with_fixture_cookie)
        assert redirected["sessionPresent"] and redirected["authState"] == "unauthenticated", redirected
        return {"loginOpened":True,"verifiedFixture":True,"requestWindowsSharedCookieJar":True,
                "artworkMetadataSaved":True,"retryAfterSeconds":1800,
                "loginRedirectRecognized":True,"loginRedirectMs":redirect_ms,"loggedOut":True}


def public_read(port, mode, _desktop, _pid, _run, artwork):
    with page_session(port, mode) as (js, _):
        wait_for(lambda: js("typeof window.imageFinder?.invoke"), lambda x:x=="function", "renderer")
        state = invoke(js, "network.configure", {"mode":"system"}, timeout=20)
        assert not state["sessionPresent"]
        enqueue(js, artwork)
        job = completed_job(js, artwork, 52)
        invoke(js, "jobs.pause")
        return {"anonymousPublicJob":job["status"], "metadataReceived":bool(job["title"]),
                "attempts":job["attempts"], "error":job["lastError"]}


def reopen(port, mode, _desktop, _pid, _run):
    with page_session(port, mode) as (js, _):
        wait_for(lambda: js("typeof window.imageFinder?.invoke"), lambda value: value == "function", "renderer")
        state = invoke(js, "network.status")
        assert not state["sessionPresent"] and not state["loginWindowOpen"]
        assert invoke(js, "jobs.list", {"artworkId":"10203040","limit":1})["items"][0]["title"] == "Offline artwork"
        return {"logoutPersisted":True,"artworkPersisted":True}


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--exe", required=True, type=lambda v: Path(v).resolve())
    parser.add_argument("--public-artwork", type=str)
    parser.add_argument("--public-only", action="store_true")
    args = parser.parse_args()
    if args.public_only and not args.public_artwork:
        parser.error("--public-only requires --public-artwork")
    with private_run() as tmp:
        root = Path(tmp).resolve()
        seed = root / "seed"
        backend = args.exe.parent / "backend"
        generator = Path(__file__).resolve().parents[1] / "windows-shared-runtime" / "seed.mjs"
        subprocess.run([backend/"node.exe", generator, seed], capture_output=True, check=True)
        if not args.public_only:
            instrumented = root / "offline-app"
            instrumented.mkdir()
            exe = Path(shutil.copy2(args.exe, instrumented))
            shutil.copytree(backend, instrumented/"backend")
            with socket.socket() as sock:
                sock.bind(("127.0.0.1",0))
                port = sock.getsockname()[1]
            launcher = instrumented / "backend" / "pixiv-session.mjs"
            body = launcher.read_text(encoding="utf8")
            key = "delete env.WEBVIEW2_ADDITIONAL_BROWSER_ARGUMENTS;"
            assert body.count(key)==1
            launcher.write_text(body.replace(key, f'env.WEBVIEW2_ADDITIONAL_BROWSER_ARGUMENTS = "--remote-debugging-address=127.0.0.1 --remote-debugging-port={port}";'), encoding="utf8")
            fixture = SourceResponses(port)
            fixture.start()
            try:
                print(json.dumps(sample("tauri",exe,seed,root/"offline",scenario=lambda *args: offline(*args, fixture))), flush=True)
            finally:
                fixture.stop_event.set()
                fixture.join(3)
            print(json.dumps(sample("tauri",exe,seed,root/"offline",scenario=reopen, resume_test_profile=True)), flush=True)
        if args.public_artwork:
            print(json.dumps(sample("tauri",args.exe,seed,root/"public",scenario=lambda *params: public_read(*params, args.public_artwork))))


if __name__ == "__main__":
    main()
