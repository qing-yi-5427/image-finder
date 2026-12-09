"""Compare two extracted Tauri hosts on startup with multiple private library roots.

Use --baseline P5_EXE --candidate EXE --seed FOUR_FILE_SEED --out NEW_DIRECTORY.
The normal watcher test runs without --start-paused. Each app receives its own
database and browser profile. The only shared inputs are synthetic images and
empty test directories. Requires the dependencies used by small_lifecycle.py.
"""
import argparse
import base64
import io
import json
import shutil
import sqlite3
import statistics
import time
import uuid
from pathlib import Path

import psutil
import win32api
import win32con
import win32process
from PIL import Image

from paired_page import page_session, wait_for
from paired_run import clone_seed, sample
from small_lifecycle import READY, digest


def database(run):
    return run / "catalog/catalog.sqlite"


def state(db):
    return json.loads(db.execute("SELECT value FROM local_state WHERE key='tasks'").fetchone()[0])


def prepare(seed, run, pool, count, watching):
    run.mkdir()
    clone_seed(seed, run)
    marker_dir = run / "watched-fixture"
    if watching:
        marker_dir.mkdir()
    with sqlite3.connect(database(run)) as db:
        root, created = db.execute("SELECT id,created_at FROM roots").fetchone()
        ids = [root]
        for i in range(1, count):
            rid = str(uuid.uuid5(uuid.NAMESPACE_URL, f"image-finder-multiroot-fixture/{i}"))
            directory = marker_dir if watching and i == count - 1 else pool[i - 1]
            db.execute("INSERT INTO roots(id,path,created_at) VALUES(?,?,?)", (rid, str(directory), created + i))
            ids.append(rid)
        assert db.execute("SELECT count(*) FROM local_cancelled_roots").fetchone() == (0,)
        saved = state(db)
        saved.update(scanPaused=not watching, imagesPaused=True, pendingRoots=[], activeRoot=None)
        db.execute("UPDATE local_state SET value=? WHERE key='tasks'", (json.dumps(saved),))
    return ids, marker_dir


def scene(seed, ids, marker_dir, watching, children):
    def measure(port, mode, desktop, pid, run):
        handle = win32api.OpenProcess(win32con.PROCESS_QUERY_INFORMATION, False, pid)
        try:
            created = win32process.GetProcessTimes(handle)["CreationTime"].timestamp() * 1000
        finally:
            handle.Close()
        with page_session(port, mode) as (js, cdp):
            attached = time.time_ns() / 1e6 - created
            cdp("Emulation.setDeviceMetricsOverride", {"width": 1184, "height": 761, "deviceScaleFactor": 1, "mobile": False})
            for retry in range(4):
                try:
                    gallery = js(READY)
                    break
                except RuntimeError as error:
                    if retry == 3 or "Execution context was destroyed" not in str(error):
                        raise
            screenshot = cdp("Page.captureScreenshot", {"format": "png", "fromSurface": True})
            screenshot_ms = time.time_ns() / 1e6 - created
            with Image.open(io.BytesIO(base64.b64decode(screenshot["data"]))) as image:
                rgb = image.convert("RGB")
                pixels = sorted(rgb.getpixel(tuple(center)) for center in gallery["centers"])
            expected_colors = [(20 + 40 * i, 55, 100) for i in range(4)]
            assert all(max(abs(x - y) for x, y in zip(pixel, expected)) <= 12
                       for pixel, expected in zip(pixels, expected_colors)), pixels
            with sqlite3.connect(database(run).as_uri() + "?mode=ro", uri=True) as db:
                expected_images = {r[0] for r in db.execute("SELECT id FROM files WHERE missing=0")}
            assert len(expected_images) == 4 and set(gallery["ids"]) == expected_images
            assert js("imageFinder.invoke('library.list',{}).then(rows=>rows.map(r=>r.id))") == ids
            cache = Path(js("imageFinder.invoke('cache.status',{}).then(s=>s.directory)")).resolve()
            assert cache.is_relative_to(run.resolve())
            status = js("imageFinder.invoke('local.status',{})")
            assert status["scanPaused"] == (not watching) and status["imagesPaused"]
            if watching:
                # Drain the initial scan before adding an image. A later discovery
                # can then only come from a watcher or another background reconcile.
                wait_for(lambda: js("imageFinder.invoke('local.status',{})"),
                         lambda s: not s["pendingRoots"] and not s["activeRoot"] and not s["running"],
                         "initial reconciliation completed", timeout=45)
                with sqlite3.connect(database(run).as_uri() + "?mode=ro", uri=True) as db:
                    assert db.execute("SELECT count(*) FROM roots WHERE last_scan_at IS NULL").fetchone() == (0,)
                shutil.copyfile(next((seed / "images").rglob("*.png")), marker_dir / "watch-probe.png")
                payload = json.dumps({"filter": {"rootIds": [ids[-1]]}, "limit": 10})
                found = wait_for(lambda: js(f"imageFinder.invoke('files.query',{payload}).then(r=>r.items)"),
                                 lambda rows: any(row["relativePath"] == "watch-probe.png" and not row["missing"] for row in rows),
                                 "new image in the watched root", timeout=15)
                assert len(found) == 1 and found[0]["rootId"] == ids[-1]
            else:
                assert status["pendingRoots"] == ids and status["activeRoot"] is None
            children.extend(psutil.Process(pid).children(recursive=True))
            return {"attach_ms": round(attached, 2), "decoded_ms": round(gallery["decoded_epoch"] - created, 2),
                    "two_frames_ms": round(gallery["after_frames_epoch"] - created, 2),
                    "screenshot_ms": round(screenshot_ms, 2), "watch_probe_indexed": watching,
                    "ready_at_attach_check": gallery["ready_at_attach_check"]}
    return measure


def launch(exe, seed, run, ids, marker_dir, watching):
    children = []
    result = sample("tauri", exe, seed, run, resume_test_profile=True, foreground_timing=True,
                    start_paused=not watching, scenario=scene(seed, ids, marker_dir, watching, children))
    _, alive = psutil.wait_procs(children, timeout=15)
    assert not alive, f"Private browser/service still running: {alive}"
    if not watching:
        with sqlite3.connect(database(run).as_uri() + "?mode=ro", uri=True) as db:
            saved = state(db)
            assert saved["pendingRoots"] == ids and saved["activeRoot"] is None and saved["scanPaused"]
    return result


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    for key in ("baseline", "candidate", "seed", "out"):
        parser.add_argument("--" + key, type=lambda s: Path(s).resolve(), required=True)
    parser.add_argument("--counts", type=int, nargs="+", default=[1, 100, 500])
    parser.add_argument("--watch-count", type=int, default=100)
    parser.add_argument("--pairs", type=int, default=4)
    for name in ("baseline", "candidate"):
        parser.add_argument(f"--{name}-installer", type=lambda s: Path(s).resolve(), help="Hash the original installer.")
    args = parser.parse_args()
    if min(args.counts) < 1 or args.watch_count < 2 or args.pairs < 1:
        parser.error("Set positive root and pair counts, with at least two roots for watcher verification.")
    args.out.mkdir(parents=True, exist_ok=False)
    pool = [args.out / "synthetic-dirs" / f"root-{i:04}" for i in range(1, max(*args.counts, args.watch_count))]
    for directory in pool:
        directory.mkdir(parents=True)
    exe = {"baseline": args.baseline, "candidate": args.candidate}
    hashes = {name: {"host": digest(path), "node": digest(path.parent / "backend/node.exe"),
                     "service": digest(path.parent / "backend/dist/src/core/local-tasks.js")}
              for name, path in exe.items()}
    for name in exe:
        installer = getattr(args, name + "_installer")
        if installer:
            hashes[name]["nsis"] = digest(installer)
    assert hashes["baseline"]["host"] == hashes["candidate"]["host"], "Expected the same native host in both arms"
    assert hashes["baseline"]["node"] == hashes["candidate"]["node"]
    rows = []
    cases = [(n, False) for n in args.counts] + [(args.watch_count, True)]
    for pair in range(args.pairs + 1):
        for idx, (size, watching) in enumerate(cases):
            phases = ("watch",) if watching else ("missing", "queued_reopen")
            for name in (("baseline", "candidate") if (pair + idx) % 2 == 0 else ("candidate", "baseline")):
                run = args.out / f"{pair}-{size}-{phases[0]}-{name}"
                ids, marker_dir = prepare(args.seed, run, pool, size, watching)
                for phase in phases:
                    result = launch(exe[name], args.seed, run, ids, marker_dir, watching)
                    result.update(pair=pair, roots=size, phase=phase, host=name)
                    with (args.out / "samples.jsonl").open("a", encoding="utf8") as f:
                        print(json.dumps(result), file=f)
                    print(pair, size, phase, name, result["decoded_ms"], flush=True)
                    if pair:
                        rows.append(result)
    fields = ["attach_ms", "decoded_ms", "two_frames_ms", "screenshot_ms"]
    columns = ["pair", "roots", "phase", "host", *fields]
    summary = []
    for size, phase in sorted({(r["roots"], r["phase"]) for r in rows}):
        cell = {"roots": size, "phase": phase}
        for name in exe:
            records = [r for r in rows if r["roots"] == size and r["phase"] == phase and r["host"] == name]
            cell[name] = {key: round(statistics.median(r[key] for r in records), 2) for key in fields}
        decoded = {name: {r["pair"]: r["decoded_ms"] for r in rows if r["roots"] == size
                          and r["phase"] == phase and r["host"] == name} for name in exe}
        differences = [decoded["candidate"][pair] - before for pair, before in decoded["baseline"].items()]
        cell["paired_decoded_delta_ms"] = round(statistics.median(differences), 2)
        cell["candidate_decoded_faster_pairs"] = sum(value < 0 for value in differences)
        summary.append(cell)
    evidence = {"hashes": hashes, "pairs": args.pairs, "medians_ms": summary, "run_columns": columns,
                "verified_measured_launches": len(rows), "verified_measured_watcher_discoveries": sum(r["watch_probe_indexed"] for r in rows),
                "already_ready_when_observer_first_checked": sum(r["ready_at_attach_check"] for r in rows),
                "runs": [[r[k] for k in columns] for r in rows],
                "method": "Counterbalanced real Windows hosts, one excluded warmup per cell. Four seeded PNGs in one root, remaining roots empty physical directories. Each arm gets a fresh SQLite catalog, private desktop, AppData and browser profile. All four thumbnail centers are viewport-hit-tested, images decoded, two frames requested, and a captured screenshot checked against four known colors. Timings start at Windows process creation. The screenshot includes CDP capture/encoding/transfer.",
                "queue_check": "Missing starts with scan paused and zero pending roots. Verify all ordered root IDs in the runtime and on-disk queue after normal exit. Reopen that same catalog/profile, verify identical complete queue again. This is a natural warm restart, not a queue-only comparison against a fresh browser profile.",
                "watch_check": "Fresh profile, no --start-paused, persisted scanPaused=false/imagesPaused=true. After startup timings, wait for all root scans to finish, then create a new PNG in a separate dedicated root and verify its indexed ID/path without manually scanning."}
    (args.out / "summary.json").write_text(json.dumps(evidence, indent=2) + "\n", encoding="utf8")


if __name__ == "__main__":
    main()
