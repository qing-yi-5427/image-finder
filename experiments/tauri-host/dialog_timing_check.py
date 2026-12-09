"""Time all eight native Windows picker routes from an extracted application on private desktops."""
import argparse
import hashlib
import json
from pathlib import Path
import statistics
import time

import win32con
import win32gui

from dialog_check import dialog_windows
from paired_page import page_session, wait_for
from paired_run import sample


METHODS = ("library.add", "library.relocate", "system.backup", "system.export",
           "system.restore", "sauce.importLedger", "cache.select", "ai.environmentSelect")


def scenario_for(pair):
    def observe(port, mode, desktop, pid, _run):
        with page_session(port, mode) as (js, _):
            wait_for(lambda: js("document.querySelectorAll('.if-card-image-button').length"),
                     lambda n: n == 4, "four gallery items")
            root = js("window.imageFinder.invoke('library.list').then(roots => roots[0].id)")
            assert root
            observations = {}
            for i in range(len(METHODS)):
                method = METHODS[(i + pair) % len(METHODS)]
                args = json.dumps([method, {"rootId": root} if method == "library.relocate" else {}])
                start = time.perf_counter()
                js(f"""window.pickerDone = window.imageFinder.invoke(...{args}).then(
                    value => ({{value}}), error => ({{error: String(error)}})); true""")
                deadline = start + 12
                while time.perf_counter() < deadline:
                    windows = dialog_windows(desktop, pid)
                    if len(windows) == 1:
                        cancel = win32gui.GetDlgItem(windows[0], win32con.IDCANCEL)
                        if cancel and win32gui.IsWindowVisible(cancel) and win32gui.IsWindowEnabled(cancel):
                            break
                    time.sleep(0.002)
                else:
                    raise TimeoutError(method)
                ready = time.perf_counter()
                observations[method] = {"openMs": round(1000 * (ready - start), 3),
                                        "ownerPresent": bool(win32gui.GetWindow(windows[0], win32con.GW_OWNER))}
                win32gui.PostMessage(cancel, win32con.BM_CLICK, 0, 0)
                result = js("window.pickerDone")
                observations[method]["cancelMs"] = round(1000 * (time.perf_counter() - ready), 3)
                assert result == {"value": None}, (method, result)
                assert not dialog_windows(desktop, pid)
            return {"pickers": observations}
    return observe


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    for key in ("baseline", "candidate", "seed", "out"):
        parser.add_argument("--" + key, type=lambda s: Path(s).resolve(), required=True)
    parser.add_argument("--pairs", type=int, default=6)
    parser.add_argument("--baseline-mode", choices=("tauri", "electron"), default="tauri")
    parser.add_argument("--candidate-first", action="store_true")
    args = parser.parse_args()
    if args.pairs < 1:
        parser.error("At least one measured pair is required")
    args.out.mkdir(parents=True, exist_ok=False)
    rows = []
    for pair in range(args.pairs + 1):
        order = ("baseline", "candidate") if pair % 2 == 0 else ("candidate", "baseline")
        for build in (reversed(order) if args.candidate_first else order):
            mode = args.baseline_mode if build == "baseline" else "tauri"
            result = sample(mode, getattr(args, build), args.seed, args.out / f"{pair}-{build}",
                            scenario=scenario_for(pair), foreground_timing=True)
            rows.append({"pair": pair, "build": build, **result["pickers"]})
            print(f"{build} pair {pair} complete", flush=True)
    def values(build, method, field):
        return [r[method][field] for r in rows if r["build"] == build and r["pair"] > 0]
    medians = {}
    for method in METHODS:
        medians[method] = {}
        for field in ("openMs", "cancelMs"):
            a, b = (values(build, method, field) for build in ("baseline", "candidate"))
            medians[method][field] = [round(statistics.median(data), 3)
                                      for data in (a, b, [new-old for old, new in zip(a, b)])]
    result = {"methods": METHODS, "measuredPairs": args.pairs, "baselineMode": args.baseline_mode,
              "candidateFirst": args.candidate_first,
              "executableSha256": {k: hashlib.sha256(getattr(args, k).read_bytes()).hexdigest()
                                   for k in ("baseline", "candidate")},
              "scope": "One fresh private desktop/profile per build and pair. Invocations use the real app bridge. "
                       "Open time runs from sending the renderer request until a visible native picker has a visible "
                       "enabled Cancel button (2 ms polling). Cancel time runs until the native button click resolves "
                       "the request to null. Pair 0 warms up; launch order alternates, method order rotates by pair. "
                       "Median columns: baseline, candidate, and candidate minus baseline within pairs.",
              "medians": medians, "rows": rows}
    (args.out / "result.json").write_text(json.dumps(result, indent=2) + "\n", encoding="utf8")


if __name__ == "__main__":
    main()
