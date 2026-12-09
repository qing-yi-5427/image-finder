"""Observe native idle progress delivery and CPU with synthetic roots on a private Windows desktop."""
import argparse
import ctypes
from ctypes import wintypes
import hashlib
import json
from pathlib import Path
import time

import psutil
import win32api
import win32con
import win32gui

from desktop_check import main_window
from multiroot_startup_check import prepare
from paired_page import page_session, wait_for
from paired_run import sample


kernel = ctypes.WinDLL("kernel32", use_last_error=True)
cycles = kernel.QueryProcessCycleTime
cycles.argtypes = (wintypes.HANDLE, ctypes.POINTER(ctypes.c_ulonglong))
cycles.restype = wintypes.BOOL


def process_state(root):
    state = {}
    for proc in [root, *root.children(recursive=True)]:
        try:
            handle = win32api.OpenProcess(0x1000, False, proc.pid)
            try:
                counter = ctypes.c_ulonglong()
                if not cycles(int(handle), ctypes.byref(counter)):
                    raise ctypes.WinError(ctypes.get_last_error())
                times = proc.cpu_times()
                state[proc.pid] = (proc.name(), counter.value, times.user + times.system,
                                   proc.memory_info().private)
            finally:
                handle.Close()
        except psutil.NoSuchProcess:
            continue
    return state


def canonical(value):
    return json.dumps(value, ensure_ascii=False, sort_keys=True, separators=(",", ":")).encode("utf8")


def watch(ids, ticks, minimized):
    def observe(port, mode, desktop, pid, run):
        root = psutil.Process(pid)
        with page_session(port, mode) as (js, _):
            wait_for(lambda: js("document.querySelectorAll('.if-card-image-button').length"), lambda n: n == 4, "gallery")
            window = main_window(desktop, pid)
            if minimized:
                win32gui.ShowWindow(window, win32con.SW_MINIMIZE)
                assert win32gui.IsIconic(window)
            js("""window.listenTicks = n => new Promise(resolve => {
                const when = [], clocks = [], events = [];
                const offPower = imageFinder.onAppEvent(e => { if(e.type === 'power') events.push(e.status); });
                const offProgress = imageFinder.onProgress(p => {
                    when.push(performance.now()); clocks.push(p.at);
                    if (when.length === n) {
                        offProgress(); offPower();
                        window.observedTicks = {when, clocks, events, final:p};
                        resolve(true);
                    }
                });
            }); true""")
            js("listenTicks(2)")
            start = process_state(root)
            started = time.perf_counter()
            js(f"listenTicks({ticks})")
            seconds = time.perf_counter() - started
            end = process_state(root)
            data = js("window.observedTicks")
            assert sorted(data["clocks"]) == data["clocks"] and len(set(data["clocks"])) == ticks
            assert len(data["events"]) == ticks and all(e == {"enabled":False, "active":False, "error":None} for e in data["events"])
            progress = data["final"]
            assert [r["id"] for r in progress["roots"]] == ids
            assert progress["files"] == 4 and progress["local"]["scanPaused"] and progress["local"]["imagesPaused"]
            # Only the current event's wall-clock timestamp varies between otherwise identical seeds.
            progress.pop("at")
            data_size = len(canonical(progress))
            digest = hashlib.sha256(canonical(progress)).hexdigest()
            unchanged = start.keys() & end.keys()
            def cv(pids):
                return {"cycles":sum(end[k][1]-start[k][1] for k in pids),
                        "cpuMs":round(1000*sum(end[k][2]-start[k][2] for k in pids),3),
                        "endPrivateBytes":sum(end[k][3] for k in pids)}
            node = [k for k in unchanged if end[k][0].lower()=="node.exe"]
            assert pid in unchanged and len(node)==1
            gaps = [round(b-a,2) for a,b in zip(data["when"],data["when"][1:])]
            assert all(g>0 for g in gaps)
            return {"seconds":round(seconds,4),"gapsMs":gaps,"powerEvents":len(data["events"]),
                    "payloadSha256":digest,"payloadBytesWithoutTimestamp":data_size,
                    "host":cv([pid]),"backend":cv(node),"tree":cv(unchanged),
                    "newOrExitedPids":len(start.keys() ^ end.keys())}
    return observe


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    for key in ("baseline","candidate","seed","out"):
        parser.add_argument("--"+key, required=True, type=lambda s:Path(s).resolve())
    parser.add_argument("--pairs",type=int,default=3)
    parser.add_argument("--ticks",type=int,default=6)
    parser.add_argument("--counts",nargs="+",type=int,default=[1,100,500])
    parser.add_argument("--minimized",action="store_true")
    args=parser.parse_args()
    if args.pairs<1 or not (2<=args.ticks<=9) or any(n<1 for n in args.counts):
        parser.error("Use positive root counts and pairs, and 2 to 9 ticks")
    args.out.mkdir(parents=True,exist_ok=False)
    pool=[args.out / "roots" / f"图库-{i:04}" for i in range(1,max(args.counts))]
    for directory in pool: directory.mkdir(parents=True)
    rows=[]
    for pair in range(args.pairs):
        for n in args.counts:
            for build in (("baseline","candidate") if pair%2==0 else ("candidate","baseline")):
                run=args.out / f"{pair}-{n}-{build}"
                ids,_=prepare(args.seed,run,pool,n,False)
                row=sample("tauri",getattr(args,build),args.seed,run,scenario=watch(ids,args.ticks,args.minimized),
                           resume_test_profile=True)
                row.pop("closed_ms")
                row.update(pair=pair, roots=n, build=build)
                rows.append(row)
                with (args.out / "runs.jsonl").open("a",encoding="utf8") as handle:
                    print(json.dumps(row),file=handle)
                print(pair,n,build,round(row["host"]["cycles"]/1e6,2),flush=True)
    for n in args.counts:
        assert len({r["payloadSha256"] for r in rows if r["roots"]==n})==1, f"Payload mismatch at {n} roots"
    print(f"{len(rows)} verified private-window runs")


if __name__=="__main__":
    main()
