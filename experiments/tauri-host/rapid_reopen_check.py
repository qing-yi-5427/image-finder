"""Reopen one catalog as soon as the host exits, without a debugger or a new desktop.

Use disposable copies of the backend to observe completed thumbnail streams.
The host executables and their UI remain unmodified. This does not measure paint.
"""
import argparse
from contextlib import closing
import json
import os
from pathlib import Path
import shutil
import sqlite3
import time
import uuid

import psutil
import pywintypes
import win32api
import win32con
import win32event
import win32gui
import win32process
import win32service

from paired_run import clone_seed
from small_lifecycle import digest


def application_window(desktop, pid):
    win32api.SetLastError(0)
    try:
        windows = desktop.EnumDesktopWindows()
    except pywintypes.error as error:
        if error.winerror:
            raise
        windows = []
    for hwnd in windows:
        if win32process.GetWindowThreadProcessId(hwnd)[1] != pid or not win32gui.IsWindowVisible(hwnd):
            continue
        if win32gui.GetClassName(hwnd) == "#32770":
            raise RuntimeError("Unexpected startup dialog")
        if win32gui.GetWindowText(hwnd) == "Image Finder":
            return hwnd
    return None


def check(exe, seed, run, count):
    run.mkdir()
    clone_seed(seed, run)
    with closing(sqlite3.connect((run/"catalog/catalog.sqlite").as_uri()+"?mode=ro", uri=True)) as db:
        expected = {row[0] for row in db.execute("SELECT id FROM files")}
    assert len(expected) == 4
    backend = run / "backend"
    shutil.copytree(exe.parent / "backend", backend)
    source = backend / "media-server.mjs"
    body = source.read_text(encoding="utf8")
    marker = 'const {handle, extension, info} = await openImage(id, variant);'
    assert body.count(marker) == 1
    source.write_text("import {appendFileSync} from 'node:fs';\n" + body.replace(marker, marker + """
      if (variant === "thumbnail" && req.method === "GET") res.once("finish", () => {
        if (res.statusCode === 200 && Number(res.getHeader("Content-Length")) > 0)
          appendFileSync("served-" + process.env.REOPEN_INDEX + "-" + process.pid, id + "\\n");
      });"""), encoding="utf8")
    env = {k:v for k,v in os.environ.items() if not k.upper().startswith(("IMAGE_FINDER_","WEBVIEW2_"))
           and k.upper() not in ("NODE_OPTIONS","ELECTRON_RUN_AS_NODE")}
    for k,v in (("APPDATA","roaming"),("LOCALAPPDATA","local"),("TEMP","tmp"),("TMP","tmp"),
                ("IMAGE_FINDER_AI_HOME","ai"),("IMAGE_FINDER_PROBE_AI_HOME","ai"),("WEBVIEW2_USER_DATA_FOLDER","webview")):
        (run / v).mkdir(exist_ok=True)
        env[k] = str(run / v)
    env.update(IMAGE_FINDER_PROBE_DATA=str(run), IMAGE_FINDER_PROBE_RUNTIME=str(backend),
               IMAGE_FINDER_AI_BOOTSTRAP_DISABLED="1",
               WEBVIEW2_ADDITIONAL_BROWSER_ARGUMENTS="--disable-background-networking --proxy-server=127.0.0.1:9 --disable-component-update")
    startup = win32process.STARTUPINFO()
    startup.lpDesktop = "ImageFinderReopen-" + uuid.uuid4().hex
    desktop = win32service.CreateDesktop(startup.lpDesktop, 0, 0x01ff, None)
    browsers = []
    records = []
    stopped = None
    try:
        for index in range(count):
            env["REOPEN_INDEX"] = str(index)
            still_running = sum(win32event.WaitForSingleObject(h, 0) == win32event.WAIT_TIMEOUT for h in browsers)
            started = time.perf_counter()
            process, thread, pid, _ = win32process.CreateProcess(
                str(exe), f'"{exe}" --start-paused', None, None, False, win32con.CREATE_NO_WINDOW, env, str(run), startup)
            try:
                log = None
                hwnd = None
                while time.perf_counter() - started < 20:
                    if win32event.WaitForSingleObject(process, 15) != win32event.WAIT_TIMEOUT:
                        raise RuntimeError(f"Launch {index} exited before loading")
                    hwnd = application_window(desktop, pid)
                    if not hwnd:
                        continue
                    if log is None:
                        workers = [p for p in psutil.Process(pid).children() if Path(p.exe()) == backend/"node.exe"]
                        if len(workers) == 1:
                            log = run / f"served-{index}-{workers[0].pid}"
                    if log and log.exists() and set(log.read_text().splitlines()) == expected:
                        break
                else:
                    raise TimeoutError(f"Launch {index} did not serve the four private thumbnails")
                for child in psutil.Process(pid).children():
                    if child.name().lower() == "msedgewebview2.exe" and not any(x.startswith("--type=") for x in child.cmdline()):
                        browsers.append(win32api.OpenProcess(win32con.SYNCHRONIZE, False, child.pid))
                records.append({"launch":index, "beforeLaunchLiveBrowsers":still_running,
                                "afterPreviousExitMs":None if stopped is None else round((started-stopped)*1000,3),
                                "distinctThumbnails":len(expected)})
                win32gui.PostMessage(hwnd, win32con.WM_CLOSE, 0, 0)
                if win32event.WaitForSingleObject(process, 15000) != win32event.WAIT_OBJECT_0:
                    raise TimeoutError("Normal close failed")
                stopped = time.perf_counter()
                assert win32process.GetExitCodeProcess(process) == 0
            finally:
                if win32event.WaitForSingleObject(process, 0) == win32event.WAIT_TIMEOUT:
                    win32process.TerminateProcess(process, 1)
                    win32event.WaitForSingleObject(process, 5000)
                thread.Close()
                process.Close()
        assert browsers and win32event.WaitForMultipleObjects(browsers, True, 15000) == win32event.WAIT_OBJECT_0
        with closing(sqlite3.connect((run/"catalog/catalog.sqlite").as_uri()+"?mode=ro", uri=True)) as db:
            assert db.execute("PRAGMA quick_check").fetchall() == [("ok",)]
            assert {row[0] for row in db.execute("SELECT id FROM files")} == expected
        return {"hostSha256":digest(exe), "observedServerSha256":digest(source), "runs":records, "catalogIntact":True}
    finally:
        for handle in browsers:
            handle.Close()
        desktop.CloseDesktop()


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    for field in ("exe","seed","out"):
        parser.add_argument("--"+field, type=lambda v:Path(v).resolve(), required=True)
    parser.add_argument("--count", type=int, default=8)
    args = parser.parse_args()
    if not 2 <= args.count <= 32:
        parser.error("Use two to 32 launches")
    result = check(args.exe, args.seed, args.out, args.count)
    (args.out/"result.json").write_text(json.dumps(result, indent=2)+"\n", encoding="utf8")
    print("Verified", len(result["runs"]), "launches with the same profile, catalog and desktop.")
