"""Check large originals on a composited surface without requesting an extra decode.

Use a new --large seed and a new directory. Intended for the four deterministic
high-entropy images. Captures are examined in memory and never saved.
"""
import argparse
import base64
from functools import partial
import hashlib
import io
import json
from pathlib import Path
import time

import psutil
from PIL import Image, ImageStat

from large_gallery import scenario
from paired_run import sample


def capture(js, cdp, file, started, *, phases=False, skip_capture=False, pixel_ratio=1):
    # Give the compositor an opportunity to present, then require nonblank pixels.
    loaded = time.perf_counter()
    locate = """(async id => {
      await new Promise(resolve=>requestAnimationFrame(()=>requestAnimationFrame(resolve)));
      const n = document.querySelector('.if-viewer-image-area img');
      const uri = new URL(n.currentSrc);
      if(!n.complete || !n.naturalWidth || uri.searchParams.get('variant')!=='original' ||
         !uri.pathname.endsWith('/'+id)) throw Error('Stale image');
      const r=n.getBoundingClientRect();
      if(r.width < 128 || r.height < 128) throw Error('Missing viewport');
      return [Math.round(r.left+r.width/2)-64, Math.round(r.top+r.height/2)-64,
              Math.round(r.width), Math.round(r.height), n.decoding];
    })(""" + json.dumps(file["id"]) + ")"
    for attempt in range(1, 15):
        x, y, w, h, mode = js(locate)
        located = time.perf_counter()
        if skip_capture:
            # Diagnostic only. No claim that pixels were ready at this point.
            time.sleep(.08)
            return {"locatedMs":round((located-started)*1000,2),"captures":0,"size":[w,h]}
        clip = {"x":x, "y":y, "scale":1, "width":128, "height":128}
        image = cdp("Page.captureScreenshot", {"format":"png", "fromSurface":True, "clip":clip})
        elapsed = (time.perf_counter()-started)*1000
        with Image.open(io.BytesIO(base64.b64decode(image["data"]))) as screen:
            assert screen.size == (round(128*pixel_ratio),)*2, (screen.size,pixel_ratio)
            stats = ImageStat.Stat(screen.convert("L"))
            if 100 < stats.mean[0] < 155 and stats.stddev[0] > 2:
                stages = {}
                if phases:
                    stages = {"loadReplyMs":round((loaded-started)*1000,2),
                              "locatedMs":round((located-started)*1000,2)}
                return {"frameMs":round(elapsed,2), "captures":attempt, "size":[w,h], "decoding":mode,
                        **stages,
                        "pixels":hashlib.sha256(screen.convert("RGB").tobytes()).hexdigest()}
    raise AssertionError("Did not observe a nonblank image")


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    for key in ("baseline","candidate","electron","seed","out"):
        parser.add_argument("--"+key,type=lambda s: Path(s).resolve(),required=key not in ("candidate","electron"))
    parser.add_argument("--pairs",type=int,default=4)
    parser.add_argument("--long-walk", action="store_true",
                        help="Use the --large-walk seed. Visit 12 originals then reverse to the start.")
    parser.add_argument("--track-memory", action="store_true",
                        help="Keep the simultaneous memory samples for each step and after closing.")
    parser.add_argument("--reverse-hosts", action="store_true",
                        help="Rotate hosts in reverse order for a counterbalanced second batch.")
    args = parser.parse_args()
    if args.pairs < 1:
        parser.error("Use at least one measured pair.")
    args.out.mkdir(parents=True,exist_ok=False)
    hosts={k:getattr(args,k) for k in ("baseline","candidate","electron") if getattr(args,k)}
    names=list(hosts)
    if args.reverse_hosts:
        names.reverse()
    for pair in range(args.pairs+1):
        shift=pair%len(names)
        for name in names[shift:]+names[:shift]:
            mode = "electron" if name=="electron" else "tauri"
            psutil.cpu_percent()
            result=sample(mode,hosts[name],args.seed,args.out/f"{pair}-{name}",
                          scenario=partial(scenario, long_walk=args.long_walk, observe_frame=capture,
                                           track_memory=args.track_memory),
                          foreground_timing=True, expected_files=12 if args.long_walk else 4)
            machine = psutil.cpu_percent()
            assert result["stable_tree"]
            steps=result["steps"]
            path = [*range(12),*range(10,-1,-1)] if args.long_walk else [0,1,2,3,2,1,0,1,2,3]
            assert [s["index"] for s in steps] == path
            row={"host":name,"pair":pair,"machineCpuPercent":machine,"steps":steps,
                 "beforePrivate":result["before"]["private"],
                 "afterClosePrivate":result["after_close_500ms"]["private"],
                 "byRoleMs":result["group_cpu_ms"],"cpuMs":result["cpu_ms"],"peakPrivate":result["peak"]["private"],
                 "throughCloseCpuMs":result["after_close_500ms"]["cpu_ms"]}
            if args.track_memory:
                row["afterRoles"] = {k:v["private"] for k,v in result["after_close_500ms"]["groups"].items()}
                row["maxSampleGapMs"] = result["longest_sample_gap_ms"]
                row["sampleCount"] = result["memory_samples"]
            print(name,pair,machine,result["cpu_ms"],[int(s["frameMs"]) for s in steps],
                  [(s["captures"],s["pixels"][:4]) for s in steps],flush=True)
            with (args.out/"samples.jsonl").open("a",encoding="utf8") as out:
                print(json.dumps(row),file=out)


if __name__=="__main__":
    main()
