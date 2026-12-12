"""Distinguish original loading, two frame callbacks and screenshot overhead.

Use a new directory and a --large (or --large-walk) synthetic seed. All
ordinary measurements require a nonblank viewport crop. --long compares the
12-file walk with a no-screenshot diagnostic that cannot prove visual readiness.
"""
import argparse
from functools import partial
import json
from pathlib import Path
import time

import psutil

from large_gallery import scenario
from paired_run import sample
from small_lifecycle import digest
from viewer_frame_check import capture


def run(mode, exe, seed, folder, label, pair, long):
    details = {}

    def prepare(js, cdp):
        if label in ("normal", "noCrop"):
            return
        start = time.perf_counter()
        if label == "primed":
            # Both hosts see the same 500 ms between gallery readiness and
            # viewer start. Only this control takes a prior gallery screenshot.
            clip = {"x":528, "y":316, "scale":1, "width":128, "height":128}
            image = cdp("Page.captureScreenshot",{"clip":clip,"format":"png","fromSurface":True})
            assert image["data"]
            details["galleryCropMs"] = round(1000*(time.perf_counter()-start),2)
        time.sleep(max(0, .5 - (time.perf_counter()-start)))
        details["waitMs"] = round(1000*(time.perf_counter()-start),2)

    psutil.cpu_percent()
    result = sample(mode,exe,seed,folder,expected_files=12 if long else 4,foreground_timing=True,
                    scenario=partial(scenario,long_walk=long,prepare_viewer=prepare,track_memory=True,
                                     observe_frame=partial(capture,phases=True,skip_capture=label=="noCrop")))
    load = psutil.cpu_percent()
    assert result["stable_tree"]
    steps = result["steps"]
    assert [s["index"] for s in steps] == ([*range(12),*range(10,-1,-1)] if long else [0,1,2,3,2,1,0,1,2,3])
    if label != "noCrop":
        assert all(s["captures"] == 1 for s in steps)
    snapshot = result["after_close_500ms"]
    return dict(host=mode,pair=pair,label=label,sha256=digest(exe),machineCPU=load,
                steps=steps,cpuMs=result["cpu_ms"],byRole=result["group_cpu_ms"],
                before=result["before"]["private"],peak=result["peak"]["private"],
                peakByRole=result["group_peaks"],after=snapshot["private"],
                afterRoles={key:value["private"] for key,value in snapshot["groups"].items()},**details)


def main():
    parser=argparse.ArgumentParser(description=__doc__)
    for key in ("tauri","electron","seed","out"):
        parser.add_argument("--"+key,type=lambda v:Path(v).resolve(),required=True)
    parser.add_argument("--pairs",type=int,default=3)
    parser.add_argument("--long",action="store_true")
    args=parser.parse_args()
    if args.pairs<1:
        parser.error("Supply at least one measured round.")
    args.out.mkdir(parents=True,exist_ok=False)
    labels=["normal","noCrop"] if args.long else ["normal","settled","primed"]
    hosts={"tauri":args.tauri,"electron":args.electron}
    for pair in range(args.pairs+1):
        offset = pair%len(labels)
        for i,label in enumerate(labels[offset:]+labels[:offset]):
            for mode in list(hosts)[::(-1 if (pair+i)%2 else 1)]:
                row=run(mode,hosts[mode],args.seed,args.out/f"{pair}-{label}-{mode}",label,pair,args.long)
                with (args.out/"samples.jsonl").open("a",encoding="utf8") as out:
                    print(json.dumps(row),file=out)
                print(pair,label,mode,row["machineCPU"],round(row["peak"]/1e6),round(row["after"]/1e6),
                      round(row["cpuMs"]),[round(s["locatedMs"]) for s in row["steps"][:4]],flush=True)


if __name__=="__main__":
    main()
