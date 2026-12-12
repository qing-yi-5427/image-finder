"""Time private-profile startup, actual small-image viewing and normal shutdown.

Use the four-image seed.mjs fixture, two unpacked executables and a new output
directory. Requires pywin32, websockets, psutil and Pillow. Each launcher uses
its own catalog and browser profile, then restarts against that exact profile.
"""
import argparse
import base64
import hashlib
import io
import json
import math
import statistics
import time
from functools import partial
from pathlib import Path

import win32api
import win32con
import win32event
import win32gui
import win32process
import psutil
import pywintypes
from PIL import Image

from paired_interaction import measure
from paired_page import page_session
from paired_run import sample


READY = """(async () => {
    window.waitForGalleryTest = (read, message) => new Promise((resolve, reject) => {
        const observer = new MutationObserver(check);
        const timer = setTimeout(() => { stop(); reject(Error(message)); }, 8000);
        function stop() { observer.disconnect(); clearTimeout(timer); document.removeEventListener('load', check, true); }
        function check() { const value = read(); if (value) { stop(); resolve(value); } }
        observer.observe(document, {subtree:true,childList:true,attributes:true});
        document.addEventListener('load', check, true); check();
    });
    const ready = () => {
        const cards = [...document.querySelectorAll('.if-gallery-card[data-file-id]')];
        if (cards.length !== 4) return null;
        const images = cards.map(card => card.querySelector('.if-art img'));
        return images.every(img => {
            if (!img?.complete || !img.naturalWidth || !img.naturalHeight) return false;
            const r=img.getBoundingClientRect(), x=r.x+r.width/2, y=r.y+r.height/2;
            return r.width>0 && r.height>0 && x>=0 && y>=0 && x<innerWidth && y<innerHeight
                && img.closest('.if-gallery-card').contains(document.elementFromPoint(x,y));
        }) ? {images, cards} : null;
    };
    const found = ready();
    const {images, cards} = found || await waitForGalleryTest(ready, 'four visible thumbnails');
    await Promise.all(images.map(img => img.decode()));
    const decoded = performance.now();
    const frames = [], callbacks = [];
    await new Promise(r => requestAnimationFrame(t => {
        frames.push(performance.now()); callbacks.push(t);
        requestAnimationFrame(t2 => { frames.push(performance.now()); callbacks.push(t2); r(); });
    }));
    if (!ready()) throw Error('Thumbnails left the viewport');
    const checked = performance.now();
    return {decoded_epoch:performance.timeOrigin+decoded, after_frames_epoch:performance.timeOrigin+checked,
            origin:performance.timeOrigin, frame_gaps:[frames[0]-decoded,frames[1]-frames[0]],
            callback_delays:frames.map((ts,i)=>ts-callbacks[i]), checked:checked-frames[1],
            viewport:[innerWidth,innerHeight,devicePixelRatio], visibility:document.visibilityState,
            fcp:performance.getEntriesByName('first-contentful-paint')[0]?.startTime ?? null,
            ready_at_attach_check:!!found, ids:cards.map(c=>c.dataset.fileId), centers:images.map(img=>{
                const r=img.getBoundingClientRect(); return [Math.floor(r.x+r.width/2),Math.floor(r.y+r.height/2)];
            })};
})()"""

FIRST = """(async () => {
    const card=document.querySelector('.if-gallery-card'), id=card.dataset.fileId;
    const start=performance.now();
    card.querySelector('.if-card-image-button').dispatchEvent(new MouseEvent('dblclick',{bubbles:true}));
    const img=await waitForGalleryTest(() => {
        const img=document.querySelector('.if-viewer-image-area img[src*="variant=original"]');
        return img?.src.includes(id) && img.complete && img.naturalWidth && img;
    }, 'first original');
    await img.decode();
    const openMs=performance.now()-start, closing=performance.now();
    document.querySelector('.if-viewer-exit').click();
    await waitForGalleryTest(()=>!document.querySelector('.if-viewer'), 'first viewer close');
    return {id, width:img.naturalWidth, height:img.naturalHeight, openMs, closeMs:performance.now()-closing};
})()"""


def elapsed(start):
    return round(1000 * (time.perf_counter() - start), 3)


def child_kind(child):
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


def process_trace(handle, kind, created, closing):
    times = win32process.GetProcessTimes(handle)
    return {"role": kind, "start_ms": round(times["CreationTime"].timestamp() * 1000 - created, 3),
            "exit_ms": round(times["ExitTime"].timestamp() * 1000 - closing, 3)}


def scenario(port, mode, desktop, pid, run, *, trace=False, native_viewport=False):
    process = win32api.OpenProcess(win32con.PROCESS_QUERY_INFORMATION | win32con.SYNCHRONIZE, False, pid)
    descendants = []
    kinds = []
    try:
        created = win32process.GetProcessTimes(process)["CreationTime"].timestamp() * 1000
        with page_session(port, mode) as (js, cdp):
            attached = time.time_ns() / 1e6 - created
            if not native_viewport:
                cdp("Emulation.setDeviceMetricsOverride", {"width": 1184, "height": 761, "deviceScaleFactor": 1, "mobile": False})
            retries = 0
            while True:
                try:
                    gallery = js(READY)
                    break
                except RuntimeError as error:
                    if "Execution context was destroyed" not in str(error) or retries >= 3:
                        raise
                    retries += 1
            observed = time.time_ns() / 1e6 - created
            screenshot = cdp("Page.captureScreenshot", {"format": "png", "fromSurface": True})
            screenshot_received = time.time_ns() / 1e6 - created
            with Image.open(io.BytesIO(base64.b64decode(screenshot["data"]))) as image:
                rgb = image.convert("RGB")
                width, height, _ = gallery["viewport"]
                pixels = sorted(rgb.getpixel((round(x * rgb.width / width), round(y * rgb.height / height)))
                                for x, y in gallery["centers"])
            expected = [(20 + 40 * n, 55, 100) for n in range(4)]
            if any(max(abs(a - b) for a, b in zip(pixel, color)) > 12 for pixel, color in zip(pixels, expected)):
                raise AssertionError(f"Viewport did not paint the four fixture colors: {pixels}")
            first = js(FIRST)
            interactions = measure(js)
            cache = Path(js("imageFinder.invoke('cache.status',{}).then(r=>r.directory)")).resolve()
            assert cache.is_relative_to(run.resolve()), f"Unexpected cache outside private profile: {cache}"
        assert first["id"] == gallery["ids"][0] and set(gallery["ids"]) == {r["id"] for r in interactions}
        assert len(interactions) == 12 and all(96 <= r["dimensions"][0] <= 99 for r in interactions)
        windows = [h for h in desktop.EnumDesktopWindows() if win32process.GetWindowThreadProcessId(h)[1] == pid
                   and win32gui.IsWindowVisible(h) and win32gui.GetWindowText(h) == "Image Finder"]
        assert len(windows) == 1
        for child in psutil.Process(pid).children(recursive=True):
            try:
                access = win32con.SYNCHRONIZE | (0x1000 if trace else 0)  # PROCESS_QUERY_LIMITED_INFORMATION
                descendants.append(win32api.OpenProcess(access, False, child.pid))
                if trace:
                    kinds.append(child_kind(child))
            except pywintypes.error as error:
                if error.winerror != 87:
                    raise
        closing = time.time_ns() / 1e6
        close = time.perf_counter()
        win32gui.PostMessage(windows[0], win32con.WM_CLOSE, 0, 0)
        if win32event.WaitForSingleObject(process, 15000) != win32event.WAIT_OBJECT_0:
            raise TimeoutError("Main window did not exit")
        app_exit = elapsed(close)
        if descendants and win32event.WaitForMultipleObjects(descendants, True, 15000) != win32event.WAIT_OBJECT_0:
            raise TimeoutError("Child process remained active against the private profile")
        tree_exit = elapsed(close)
        result = {"closed_via_ui": True, "attach_ms": round(attached, 3), "navigation_retries": retries,
                "four_decoded_ms": round(gallery["decoded_epoch"] - created, 3),
                "four_after_frames_ms": round(gallery["after_frames_epoch"] - created, 3),
                "driver_received_ms": round(observed, 3), "ready_at_attach_check": gallery["ready_at_attach_check"],
                "screenshot_received_ms": round(screenshot_received, 3), "painted_colors": pixels,
                "first": first, "interactions": interactions, "app_exit_ms": app_exit, "tree_exit_ms": tree_exit,
                "cache_relative_to_private_run": str(cache.relative_to(run.resolve()))}
        if trace:
            fcp = gallery["fcp"]
            result["trace"] = {
                "viewport": gallery["viewport"], "visible": gallery["visibility"] == "visible",
                "navigation_ms": round(gallery["origin"] - created, 3),
                "first_contentful_paint_ms": None if fcp is None else round(gallery["origin"] + fcp - created, 3),
                "frame_gaps_ms": [round(ms, 3) for ms in gallery["frame_gaps"]],
                "callback_delays_ms": [round(ms, 3) for ms in gallery["callback_delays"]],
                "layout_check_ms": round(gallery["checked"], 3),
                "processes": [process_trace(process, "main", created, closing)] +
                    [process_trace(handle, kind, created, closing) for handle, kind in zip(descendants, kinds, strict=True)],
            }
        return result
    finally:
        for handle in descendants:
            handle.Close()
        process.Close()


def digest(file):
    with file.open("rb") as stream:
        return hashlib.file_digest(stream, "sha256").hexdigest()


def summarize(rows):
    def quant(values):
        values = sorted(values)
        return [round(statistics.median(values), 3), round(values[math.ceil(.95 * len(values)) - 1], 3)]

    fields = ("attach_ms", "four_decoded_ms", "four_after_frames_ms", "driver_received_ms",
              "screenshot_received_ms", "app_exit_ms", "tree_exit_ms")
    summary = {key: quant(r[key] for r in rows) for key in fields}
    summary["first_original_ms"] = quant(r["first"]["openMs"] for r in rows)
    summary["first_viewer_close_ms"] = quant(r["first"]["closeMs"] for r in rows)
    summary["remaining_first_original_ms"] = quant(a["openMs"] for r in rows for a in r["interactions"]
                                                  if a["cycle"] == 0 and a["id"] != r["first"]["id"])
    repeated = [a for r in rows for a in r["interactions"] if a["cycle"] > 0]
    summary["repeat_original_ms"] = quant(a["openMs"] for a in repeated)
    summary["repeat_viewer_close_ms"] = quant(a["closeMs"] for a in repeated)
    summary["ready_when_observer_first_checked"] = sum(r["ready_at_attach_check"] for r in rows)
    return summary


def report(all_rows, baseline, tauri, pairs, installer=None, baseline_name="electron"):
    rows = [r for r in all_rows if r["pair"]]
    assert len(rows) == 4 * pairs and len(all_rows) == 4 * (pairs + 1)
    hashes = {baseline_name: digest(baseline), "tauri": digest(tauri), "sidecar_node": digest(tauri.parent / "backend/node.exe")}
    if installer is not None:
        hashes["tauri_nsis"] = digest(installer)
    colors = sorted({tuple(tuple(p) for p in row["painted_colors"]) for row in all_rows})
    fields = ["pair", "host", "profile", "attach_ms", "four_decoded_ms", "four_after_frames_ms", "screenshot_received_ms",
              "app_exit_ms", "tree_exit_ms", "first_open_ms", "first_viewer_close_ms", "navigation_retries"]
    samples = []
    for row in rows:
        row = {**row, "first_open_ms": round(row["first"]["openMs"], 3),
               "first_viewer_close_ms": round(row["first"]["closeMs"], 3)}
        samples.append([row[key] for key in fields])
    return {"sha256": hashes, "pairs": pairs,
            "pixel_checks": {"launches_passed_including_warmup": len(all_rows), "distinct_painted_color_sets": colors},
            "method": {
                "profiles": "One four-launch warmup excluded, then alternate host order per pair. Each host first opens a fresh browser/user profile cloned from the same preindexed four-image seed, exits, then starts with those same app/catalog/browser directories. All previously observed children must exit before reopening. New profile does not imply cold OS file cache.",
                "isolation": "Separate Windows desktops, user data, AppData, settings, catalog, WebView2 and temp directories per host/pair. Synthetic 96x64 to 99x67 PNGs, prepared thumbnail cache, paused background jobs, AI bootstrap disabled, common foreground-rendering switches, private CDP on loopback.",
                "startup": "Windows process creation (GetProcessTimes, millisecond precision) to CDP page attach, four decoded, viewport-hit-tested thumbnails, two animation frames, and receipt of a viewport PNG. Actual four center pixels match the four fixture colors (lossy thumbnail tolerance 12/255). Attach includes application initialization, page discovery/poll and CDP connection; it is not pure transport overhead. PNG receipt additionally includes capture, encoding and transport. These private desktop timestamps are not physical display measurements.",
                "viewer": "After the verified gallery screenshot, double-click the first card without a preceding files.detail request; validate original ID and await img.decode(). Close ends at DOM disappearance. paired_interaction.py next opens all four once, then twice more, with an explicit detail read before each open. Those open samples use natural size plus complete, not img.decode(). Three previously unseen originals/launch and eight repeat opens/launch.",
                "exit": "WM_CLOSE on the actual main window after viewing, to signaled primary process handle and separately to every descendant captured just before close. Idle viewer exit check; active-work shutdown is a different workload.",
                "statistics": "All time measurements in milliseconds. Each distribution is [p50, nearest-rank p95]. With six launches per host/profile the lifecycle p95 is the observed maximum. Viewer repeat/remaining-first percentiles pool actions, not per-launch medians."},
            "run_columns": fields, "runs": samples,
            "measurements": {mode: {profile: summarize([r for r in rows if r["host"] == mode and r["profile"] == profile])
                                    for profile in ("new", "reopened")} for mode in (baseline_name, "tauri")}}


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    for key in ("seed", "tauri", "out"):
        parser.add_argument("--" + key, type=lambda s: Path(s).resolve(), required=True)
    previous = parser.add_mutually_exclusive_group(required=True)
    previous.add_argument("--electron", type=lambda s: Path(s).resolve())
    previous.add_argument("--baseline-tauri", type=lambda s: Path(s).resolve())
    parser.add_argument("--installer", type=lambda s: Path(s).resolve(), help="Include the delivered NSIS SHA-256.")
    parser.add_argument("--pairs", type=int, default=6)
    parser.add_argument("--trace", action="store_true", help="Record startup phases and per-role process exit times.")
    parser.add_argument("--native-viewport", action="store_true", help="Leave window viewport and device scale unchanged.")
    args = parser.parse_args()
    if args.pairs < 1:
        parser.error("Use a positive pair count.")
    args.out.mkdir(parents=True, exist_ok=False)
    baseline_name = "baseline_tauri" if args.baseline_tauri else "electron"
    observe = partial(scenario, trace=args.trace, native_viewport=args.native_viewport)
    rows = []
    for pair in range(args.pairs + 1):
        order = (baseline_name, "tauri") if not pair or pair % 2 else ("tauri", baseline_name)
        for host in order:
            mode = "electron" if host == "electron" else "tauri"
            run = args.out / f"{pair}-{host}"
            for profile in ("new", "reopened"):
                if args.trace:
                    psutil.cpu_percent(interval=None)
                row = sample(mode, getattr(args, host), args.seed, run, scenario=observe,
                             resume_test_profile=profile == "reopened", foreground_timing=True)
                if args.trace:
                    row["trace"]["machine_cpu_percent"] = psutil.cpu_percent(interval=None)
                row.update(pair=pair, host=host, profile=profile)
                with (args.out / "samples.jsonl").open("a", encoding="utf8") as stream:
                    print(json.dumps(row), file=stream)
                rows.append(row)
                print(pair, host, profile, row["four_decoded_ms"], row["app_exit_ms"], flush=True)
    result = report(rows, getattr(args, baseline_name), args.tauri, args.pairs, args.installer, baseline_name)
    result["nativeViewport"] = args.native_viewport
    if args.trace:
        result["method"]["trace"] = (
            "Trace rows align one to one with measured runs. Process start and navigation are ms from host creation. "
            "Process exit uses GetProcessTimes relative to posting WM_CLOSE, millisecond precision. Handles are "
            "captured just before closing. Exit timestamps can precede handle notification. app_exit_ms and "
            "tree_exit_ms use monotonic time to actual signaled handles. Frame gaps are from four-image decode to "
            "the first requestAnimationFrame entry, then to the second. Callback delays use browser timestamps. "
            "The layout check follows the second callback. A missing FCP means the browser had not reported one yet. "
            "CPU percent averages the whole machine through one launch, all interactions, and shutdown."
        )
        result["trace"] = [row["trace"] for row in rows if row["pair"]]
    (args.out / "summary.json").write_text(json.dumps(result, indent=2) + "\n", encoding="utf8")


if __name__ == "__main__":
    main()
