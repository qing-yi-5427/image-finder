"""Pair the shipped hosts' warm Pixiv status polling with a persistent private cookie.

Use --preview1 and --preview2 for the unpacked executables, --seed for the private
four-image seed and --out for the JSON report. Requires pywin32, websockets and psutil.
"""
import argparse
import hashlib
import json
import math
from pathlib import Path
from contextlib import closing
import shutil
import sqlite3
import statistics
import threading
import time
import uuid

import psutil
import win32service

from network_check import inspect_browser
from paired_page import page_session, wait_for
from paired_run import clone_seed, sample
from pixiv_flow_check import private_run


SAMPLES = 8
INTERVAL = 1.5
READ = """(async () => {
    const start = performance.now();
    const status = await window.imageFinder.invoke('network.status', {});
    return {ms:performance.now()-start, present:status.sessionPresent, open:status.loginWindowOpen,
            state:status.authState, checked:status.checkedAt};
})()"""


def status(js):
    result = js(READ)
    assert result["present"] and not result["open"], result
    return result


def warm(js, version):
    wait_for(lambda: js("typeof window.imageFinder?.invoke === 'function'"), bool, "renderer")
    result = status(js)
    if version == "preview2":
        def verified():
            row = status(js)
            return row if row["state"] == "network_error" and row["checked"] else None
        result = wait_for(verified, bool, "completed offline verification", timeout=25)
    else:
        assert result["state"] == "unknown" and result["checked"] is None
    time.sleep(INTERVAL)
    assert status(js)["checked"] == result["checked"]
    time.sleep(.3)
    return result["checked"]


class Sources(threading.Thread):
    """Sample descendants of the test's Node sidecar only."""
    def __init__(self, host_pid, profile):
        super().__init__(daemon=True)
        self.node = next(p for p in psutil.Process(host_pid).children() if p.name().lower() == "node.exe")
        self.path = str(profile).lower()
        self.helpers = set()
        self.browsers = set()
        self.done = threading.Event()
        self.ready = threading.Event()
        self.failure = None

    def run(self):
        classified = set()
        try:
            while not self.done.is_set():
                for process in self.node.children(recursive=True):
                    if process in classified:
                        continue
                    try:
                        args = process.cmdline()
                        if not args:
                            continue
                        name = process.name().lower()
                        if name == "image-finder-tauri-probe.exe" and "--pixiv-session" in args:
                            if not any(self.path == arg.lower() for arg in args):
                                raise ValueError("Unexpected source profile")
                            self.helpers.add(process)
                        elif name == "msedgewebview2.exe" and not any(a.startswith("--type=") for a in args):
                            if any(self.path in arg.lower() for arg in args):
                                self.browsers.add(process)
                        classified.add(process)
                    except (psutil.NoSuchProcess, psutil.AccessDenied):
                        continue
                self.ready.set()
                self.done.wait(.04)
        except Exception as e:
            self.failure = e
            self.ready.set()


def polling(port, mode, _desktop, pid, run, version, count=SAMPLES):
    with page_session(port, mode) as (js, _):
        checked = warm(js, version)
        tracker = Sources(pid, run / "profile" / "pixiv-webview")
        tracker.start()
        assert tracker.ready.wait(3)
        measured, starts = [], []
        start = time.monotonic()
        try:
            for i in range(count):
                time.sleep(max(0, start + i*INTERVAL - time.monotonic()))
                starts.append(round((time.monotonic() - start)*1000, 2))
                row = status(js)
                assert row["checked"] == checked
                measured.append(round(row["ms"], 3))
        finally:
            tracker.done.set()
            tracker.join(2)
        if tracker.failure:
            raise tracker.failure
        return {"version":version, "rendererMs":measured, "startOffsetsMs":starts,
                "sourceHelperStarts":len(tracker.helpers), "sourceBrowserStarts":len(tracker.browsers),
                "authState":row["state"]}


def cookie_db(profile):
    return profile / "EBWebView" / "Default" / "Network" / "Cookies"


def expiry_check(port, mode, _desktop, _pid, _run, expires):
    with page_session(port, mode) as (js, _):
        warm(js, "preview2")
        assert 0 < expires-time.time() < 60
        time.sleep(max(0, expires+.2-time.time()))
        after = js(READ)
        assert not after["present"] and not after["open"], after
        return {"validBeforeExpiry":True, "absentOnFirstPollAfterExpiry":True,
                "readAfterExpiryMs":round(after["ms"],3)}


def setup_profile(exe, root, lifetime=3600):
    stage = root / "source-seed"
    stage.mkdir()
    for name in ("profile", "roaming", "local", "tmp"):
        (stage / name).mkdir()
    desktop = win32service.CreateDesktop("ImageFinderStatus-" + uuid.uuid4().hex, 0, 0x01FF, None)
    try:
        inspect_browser(exe, stage, desktop, "custom", "127.0.0.1:9",
                        seed_cookie=True, cookie_lifetime_seconds=lifetime)
    finally:
        desktop.CloseDesktop()
    profile = stage / "profile" / "pixiv-webview"
    with closing(sqlite3.connect(cookie_db(profile).as_uri()+"?mode=ro", uri=True)) as db:
        persistent, expires = db.execute("select is_persistent,expires_utc from cookies where name='PHPSESSID'").fetchone()
    expiry = expires/1_000_000-11644473600
    assert persistent and time.time() < expiry <= time.time()+lifetime
    # Preserve the WebView2 key and SQLite snapshot without unrelated browser cache files.
    minimum = root / "copy-source"
    cookie_db(minimum).parent.mkdir(parents=True)
    shutil.copy2(profile / "EBWebView" / "Local State", minimum / "EBWebView")
    read = sqlite3.connect(cookie_db(profile).as_uri()+"?mode=ro", uri=True)
    copy = sqlite3.connect(cookie_db(minimum))
    try:
        read.backup(copy)
    finally:
        copy.close()
        read.close()
    return minimum, expiry


def sustained(exe, seed):
    with private_run() as tmp:
        root = Path(tmp)
        source, _ = setup_profile(exe, root)
        run = root / "minute"
        run.mkdir()
        clone_seed(seed, run)
        shutil.copytree(source, run/"profile"/"pixiv-webview")
        result = sample("tauri", exe, seed, run, scenario=lambda *v: polling(*v, "preview2", count=44),
                        resume_test_profile=True, foreground_timing=True)
    result["meanMs"] = round(statistics.mean(result["rendererMs"]), 3)
    return result


def short_expiry(exe, seed):
    with private_run() as tmp:
        root = Path(tmp)
        source, expires = setup_profile(exe, root, lifetime=20)
        run = root / "expiry"
        run.mkdir()
        clone_seed(seed, run)
        shutil.copytree(source, run/"profile"/"pixiv-webview")
        return sample("tauri", exe, seed, run, scenario=lambda *v: expiry_check(*v, expires),
                      resume_test_profile=True, foreground_timing=True)


def main():
    p = argparse.ArgumentParser(description=__doc__)
    for name in ("preview1", "preview2", "seed", "out"):
        p.add_argument("--"+name, required=True, type=lambda s: Path(s).resolve())
    args = p.parse_args()
    results = []
    with private_run() as tmp:
        root = Path(tmp)
        profile, _ = setup_profile(args.preview2, root)
        def prepare(name):
            run = root/name
            run.mkdir()
            clone_seed(args.seed, run)
            shutil.copytree(profile, run/"profile"/"pixiv-webview")
            return run
        for pair, order in enumerate([("preview1","preview2"), ("preview2","preview1"), ("preview1","preview2")], 1):
            for version in order:
                result = sample("tauri", getattr(args, version), args.seed, prepare(f"{pair}-{version}"),
                                scenario=lambda *values: polling(*values, version), resume_test_profile=True,
                                foreground_timing=True)
                result["pair"] = pair
                results.append(result)
                print(json.dumps(result), flush=True)
    expiry = {**short_expiry(args.preview2, args.seed), "fixtureLifetimeSeconds":20}
    summaries = {}
    for version in ("preview1", "preview2"):
        subset = [r for r in results if r["version"] == version]
        times = sorted(x for r in subset for x in r["rendererMs"])
        summaries[version] = {"samples":len(times), "p50Ms":statistics.median(times),
            "p95Ms":times[math.ceil(len(times)*.95)-1], "sourceHelperStarts":sum(r["sourceHelperStarts"] for r in subset),
            "sourceBrowserStarts":sum(r["sourceBrowserStarts"] for r in subset)}
    report = {"hostSha256":{v:hashlib.sha256(getattr(args,v).read_bytes()).hexdigest() for v in summaries},
              "fixture":"Clones of the same private WebView2 profile key and SQLite cookie snapshot. A single synthetic persistent cookie expires in one hour.",
              "method":"Warm gallery renderer calling the settings page's network.status IPC every 1500 ms, login window closed. 3 paired runs of 8 polls per host. Elapsed time on the renderer clock. Median p50 and nearest-rank p95.",
              "network":"All source browsers use a non-listening loopback proxy. Preview1 reports unknown. Preview2 finishes its offline verification with network_error and a stable checkedAt before measurement.",
              "processSampling":"Every 40 ms on the test Node sidecar's subtree, matching the private source profile and counting unique helper and WebView2 browser processes. Excludes setup and verification.",
              "window":"Each round spans 10.5 seconds of warm status polls, within Preview2's 60-second inspection interval.",
              "summary":summaries, "expiryCheck":expiry, "runs":results,
              "preview2AcrossOneMinute":sustained(args.preview2, args.seed)}
    args.out.write_text(json.dumps(report, indent=2)+"\n", encoding="utf8")
    print(json.dumps(summaries), flush=True)


if __name__ == "__main__":
    main()
