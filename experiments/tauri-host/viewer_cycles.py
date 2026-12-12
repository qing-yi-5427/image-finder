"""Check repeated viewer cycles and idle memory on the same 12-file gallery.

Each launch uses a new isolated catalog and profile. Keep the same process
tree for all cycles, close only the viewer between them, and do not invoke
garbage collection. Record private bytes per role at simultaneous samples.
"""
import argparse
from functools import partial
import json
from pathlib import Path
import time

import psutil

from large_gallery import memory, scenario
from paired_run import sample
from small_lifecycle import digest
from viewer_frame_check import capture


def private(snapshot):
    return {k:v["private"] for k,v in snapshot["groups"].items()}


def cycles(port, mode, desktop, pid, run, *, count):
    root = psutil.Process(pid)
    rows = []
    for i in range(count):
        psutil.cpu_percent()
        result = scenario(port, mode, desktop, pid, run, long_walk=True, observe_frame=capture)
        machine = psutil.cpu_percent()
        assert result["stable_tree"]
        if i == 0:
            initial = set(root.children(recursive=True))
            images = result["images"]
            assert len({item["id"] for item in images}) == 12
        assert initial == set(root.children(recursive=True))
        assert result["images"] == images
        steps = result["steps"]
        assert [s["index"] for s in steps] == [*range(12),*range(10,-1,-1)]
        rows.append({"cycle":i+1, "machineCPU":machine, "before":private(result["before"]),
                     "after":private(result["after_close_500ms"]), "peak":result["peak"]["private"],
                     "cpuMs":result["cpu_ms"], "frameMs":[s["frameMs"] for s in steps],
                     "captures":[s["captures"] for s in steps]})
    start = time.perf_counter()
    idle = []
    for target in (5, 15):
        time.sleep(max(0, start+target-time.perf_counter()))
        snapshot = memory(root, {}, {})
        assert initial == set(root.children(recursive=True)) and "unavailable" not in snapshot["groups"]
        idle.append({"extraSeconds":round(time.perf_counter()-start,3),"private":private(snapshot)})
    return {"cycles":rows, "idle":idle}


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    for key in ("seed", "out", "baseline", "candidate", "electron"):
        parser.add_argument("--"+key, type=lambda s:Path(s).resolve(), required=key in ("seed","out"))
    parser.add_argument("--cycles",type=int,default=3)
    args=parser.parse_args()
    hosts={k:getattr(args,k) for k in ("baseline","candidate","electron") if getattr(args,k)}
    if not hosts or args.cycles < 2:
        parser.error("Supply a host and at least two cycles.")
    args.out.mkdir(parents=True,exist_ok=False)
    for name,exe in hosts.items():
        mode = "electron" if name=="electron" else "tauri"
        result=sample(mode,exe,args.seed,args.out/name,scenario=partial(cycles,count=args.cycles),
                      expected_files=12,foreground_timing=True)
        result.update(host=name,sha256=digest(exe))
        result.pop("closed_ms")
        with (args.out/"samples.jsonl").open("a",encoding="utf8") as out:
            print(json.dumps(result),file=out)
        print(name,[round(sum(r["after"].values())/1e6) for r in result["cycles"]],
              [round(sum(r["private"].values())/1e6) for r in result["idle"]],flush=True)


if __name__ == "__main__":
    main()
