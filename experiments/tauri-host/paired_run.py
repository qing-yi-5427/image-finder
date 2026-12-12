"""Paired Windows startup measurements. Requires pywin32 and websockets >= 15.

python paired_run.py --seed FOUR_IMAGE_SEED --electron UNPACKED_ELECTRON_EXE --tauri UNPACKED_TAURI_EXE --out NEW_DIRECTORY
The seed must use its own images/ as its only catalog root. Each launch gets its own clone and browser profile.
"""
import argparse
import json
import os
from pathlib import Path
import shutil
import socket
import sqlite3
import statistics
import subprocess
import time
import uuid

import win32con
import win32event
import win32gui
import win32process
import win32service

from paired_page import exercise


def child_kind(child):
    import psutil
    # Do not store paths, PIDs or command lines in measurement artifacts.
    try:
        name = child.name().lower()
        if name == "node.exe":
            return "node"
        if name == "conhost.exe":
            return "console"
        prefix = "webview2" if name == "msedgewebview2.exe" else "electron" if name == "image finder.exe" else "other"
        args = child.cmdline()
        kind = next((a[7:] for a in args if a.startswith("--type=")), "browser" if prefix == "webview2" else "child")
        if kind == "utility":
            subtype = next((a.split("=", 1)[1] for a in args if a.startswith("--utility-sub-type=")), "")
            if subtype:
                kind += "." + subtype.rsplit(".", 1)[-1]
        return prefix + "." + kind
    except (psutil.NoSuchProcess, psutil.AccessDenied):
        return "unavailable"


def browser_for_restart(pid):
    """Retain this launch's WebView2 process before reusing its profile on a new CDP port."""
    import psutil
    browser, = [p for p in psutil.Process(pid).children()
                if p.name().lower() == "msedgewebview2.exe" and
                not any(arg.startswith("--type=") for arg in p.cmdline())]
    return browser


def clone_seed(seed, run, expected_files=4):
    catalog = run / "catalog"
    catalog.mkdir()
    profile = run / "profile"
    profile.mkdir()
    uri = (seed / "catalog" / "catalog.sqlite").as_uri() + "?mode=ro"
    read = sqlite3.connect(uri, uri=True)
    copy = sqlite3.connect(catalog / "catalog.sqlite")
    try:
        roots = read.execute("SELECT path FROM roots").fetchall()
        if [Path(r[0]).resolve() for r in roots] != [(seed / "images").resolve()]:
            raise ValueError("Expected private seed/images as the only root")
        if read.execute("SELECT count(*) FROM files").fetchone() != (expected_files,):
            raise ValueError(f"Expected {expected_files} synthetic files")
        read.backup(copy)
    finally:
        copy.close()
        read.close()
    shutil.copytree(seed / "profile" / ".image-finder-cache", profile / ".image-finder-cache")
    (catalog / "network.json").write_text(json.dumps({"mode": "custom", "proxyRules": "127.0.0.1:9"}), encoding="utf8")


def sample(mode, executable, seed, run, measure_interactions=False, scenario=None, resume_test_profile=False,
           managed_ai=False, start_paused=True, foreground_timing=False, expected_files=4,
           test_disk_cache_mib=None, test_without_graphite=False):
    if not resume_test_profile:
        run.mkdir()
        clone_seed(seed, run, expected_files)
    elif not (run / "catalog" / "catalog.sqlite").is_file():
        raise ValueError("Expected the previous scenario's private catalog")
    env = {k: v for k, v in os.environ.items()
           if not k.upper().startswith(("IMAGE_FINDER_", "WEBVIEW2_"))
           and k.upper() not in {"ELECTRON_RUN_AS_NODE", "NODE_OPTIONS"}}
    for key, name in (("TEMP", "tmp"), ("TMP", "tmp"), ("APPDATA", "roaming"),
                      ("LOCALAPPDATA", "local"), ("IMAGE_FINDER_AI_HOME", "ai")):
        location = run / name
        location.mkdir(exist_ok=True)
        env[key] = str(location)
    env["IMAGE_FINDER_PROBE_AI_HOME"] = env["IMAGE_FINDER_AI_HOME"]
    env["IMAGE_FINDER_AI_BOOTSTRAP_DISABLED"] = "1"
    if managed_ai:
        for key in ("IMAGE_FINDER_AI_HOME", "IMAGE_FINDER_PROBE_AI_HOME", "IMAGE_FINDER_AI_BOOTSTRAP_DISABLED"):
            del env[key]
    env["IMAGE_FINDER_PROBE_DATA"] = str(run)
    with socket.socket() as sock:
        sock.bind(("127.0.0.1", 0))
        port = sock.getsockname()[1]
    common_flags = ["--disable-background-networking", "--proxy-server=127.0.0.1:9",
                    "--disable-component-update", "--remote-debugging-address=127.0.0.1", f"--remote-debugging-port={port}"]
    if foreground_timing:
        # Private desktops need to render frames even when the physical
        # desktop is occluding them. Use the same switches for both browsers.
        common_flags.extend(["--disable-backgrounding-occluded-windows", "--disable-background-timer-throttling",
                             "--disable-renderer-backgrounding", "--disable-features=CalculateNativeWinOcclusion"])
    if test_disk_cache_mib is not None:
        if mode != "tauri" or not isinstance(test_disk_cache_mib, int) or test_disk_cache_mib <= 0:
            raise ValueError("Expected a positive private WebView2 cache size in MiB")
        common_flags.append(f"--disk-cache-size={test_disk_cache_mib * 1024 * 1024}")
    if test_without_graphite:
        if mode != "tauri":
            raise ValueError("This diagnostic only applies to the private WebView2 process")
        common_flags.append("--disable-skia-graphite")
    env["WEBVIEW2_ADDITIONAL_BROWSER_ARGUMENTS"] = " ".join(common_flags)
    env["WEBVIEW2_USER_DATA_FOLDER"] = str(run / "webview")
    args = [str(executable)]
    if start_paused:
        args.append("--start-paused")
    if mode == "electron":
        args.extend([f"--user-data-dir={run / 'profile'}", f"--data-dir={run / 'catalog'}", *common_flags])
    name = "ImageFinderLab-" + uuid.uuid4().hex
    desktop = win32service.CreateDesktop(name, 0, 0x01FF, None)
    try:
        info = win32process.STARTUPINFO()
        info.lpDesktop = name
        start = time.perf_counter()
        process, thread, pid, _ = win32process.CreateProcess(
            str(executable), subprocess.list2cmdline(args), None, None, False,
            win32con.CREATE_NO_WINDOW, env, str(run), info,
        )
        try:
            result = (scenario(port, mode, desktop, pid, run) if scenario
                      else exercise(port, mode, start, measure_interactions))
            if not result.get("closed_via_ui"):
                windows = [h for h in desktop.EnumDesktopWindows() if win32process.GetWindowThreadProcessId(h)[1] == pid
                           and win32gui.GetWindowText(h) == "Image Finder" and win32gui.IsWindowVisible(h)]
                if len(windows) != 1:
                    raise RuntimeError("Expected one product window on the experiment desktop")
                win32gui.PostMessage(windows[0], win32con.WM_CLOSE, 0, 0)
            if win32event.WaitForSingleObject(process, 15000) != win32event.WAIT_OBJECT_0:
                raise TimeoutError("Normal close timed out")
            if win32process.GetExitCodeProcess(process) != 0:
                raise RuntimeError("Product exited unsuccessfully")
            result["closed_ms"] = round(1000 * (time.perf_counter() - start), 3)
            return result
        finally:
            if win32event.WaitForSingleObject(process, 0) == win32event.WAIT_TIMEOUT:
                win32process.TerminateProcess(process, 1)
                win32event.WaitForSingleObject(process, 5000)
            thread.Close()
            process.Close()
    finally:
        desktop.CloseDesktop()


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--measure-interactions", action="store_true",
                        help="After the settings measurement, instrument 12 actual open/close operations in the renderer")
    for key in ("seed", "electron", "tauri", "out"):
        parser.add_argument("--" + key, required=True, type=lambda v: Path(v).resolve())
    args = parser.parse_args()
    args.out.mkdir(parents=True, exist_ok=False)
    results = []
    for pair in range(7):
        order = ("electron", "tauri") if pair == 0 or pair % 2 else ("tauri", "electron")
        for mode in order:
            r = sample(mode, getattr(args, mode), args.seed, args.out / f"{pair}-{mode}", args.measure_interactions,
                       foreground_timing=True)
            r.update(mode=mode, pair=pair, warmup=not pair)
            print(json.dumps({k:v for k,v in r.items() if k.endswith("_ms") or k in ("pair","mode")}), flush=True)
            with (args.out / "samples.jsonl").open("a", encoding="utf8") as out:
                print(json.dumps(r, ensure_ascii=False), file=out)
            if pair: results.append(r)
    def signatures(rows):
        return {json.dumps([x["gallery"], x["original"], x["settings"], x["privileged_rejected"]], sort_keys=True) for x in rows}
    if len(signatures(results)) != 1:
        raise AssertionError("Product outputs differed across runs")
    medians = {mode: {key: round(statistics.median([r[key] for r in results if r["mode"] == mode]), 3)
                      for key in ("thumbnails_ms", "preview_ms", "settings_ms", "closed_ms")}
               for mode in ("electron", "tauri")}
    print(json.dumps(medians), flush=True)
    if args.measure_interactions:
        from paired_interaction import summarize
        for mode in ("electron", "tauri"):
            observations = [v for r in results if r["mode"] == mode for v in r["interactions"]]
            print(mode, "renderer-local medians", json.dumps(summarize(observations)), flush=True)


if __name__ == "__main__":
    main()
