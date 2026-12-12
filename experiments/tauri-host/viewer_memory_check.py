"""Compare the two packaged viewers with and without the P15 retention images.

Run on a private, 12-file --large-walk catalog. The diagnostic control replaces
only the src setter of detached Image() instances in the P15 test page. The
original in the viewer, its version check and browser cache are left intact.
"""
import argparse
from contextlib import contextmanager
from functools import partial
import json
from pathlib import Path

import psutil

from large_gallery import scenario
from paired_page import page_session, wait_for
from paired_run import sample
from small_lifecycle import digest
from viewer_frame_check import capture


NO_PINS = """(() => {
  const ImageConstructor = window.Image;
  const descriptor = Object.getOwnPropertyDescriptor(HTMLImageElement.prototype, 'src');
  let count = 0;
  window.Image = new Proxy(ImageConstructor, {construct(target,args,receiver) {
    const image = Reflect.construct(target,args,receiver);
    Object.defineProperty(image,'src',{get: descriptor.get, set(value) {
      if (!this.isConnected && value.startsWith(window.imageFinderMediaBase) &&
          new URL(value).searchParams.has('stamp')) { ++count; return; }
      descriptor.set.call(this,value);
    }});
    return image;
  }});
  window.restoreImages = () => { window.Image = ImageConstructor; return count; };
  return true;
})()"""


def measure(label, exe, seed, folder, pair, long_walk):
    bypassed = 0

    @contextmanager
    def session(port, mode):
        nonlocal bypassed
        with page_session(port, mode) as (js, cdp):
            wait_for(lambda:js("!!document.querySelector('.if-gallery-card img')?.naturalWidth"),bool,"gallery")
            if label == "unpinned":
                assert js(NO_PINS)
            yield js, cdp
            if label == "unpinned":
                bypassed = js("restoreImages()")
                assert bypassed > 0

    psutil.cpu_percent()
    data = sample("tauri",exe,seed,folder,foreground_timing=True,expected_files=12 if long_walk else 4,
                  scenario=partial(scenario, long_walk=long_walk, session=session, track_memory=True,
                                   observe_frame=capture))
    load = psutil.cpu_percent()
    assert data["stable_tree"]
    steps = data["steps"]
    expected = [*range(12),*range(10,-1,-1)] if long_walk else [0,1,2,3,2,1,0,1,2,3]
    assert [s["index"] for s in steps] == expected

    def sizes(snapshot):
        return {role:r["private"] for role,r in data[snapshot]["groups"].items()}

    return dict(host=label,pair=pair,skipped=bypassed,steps=steps,peak=data["peak"]["private"],
                cpuMs=data["cpu_ms"],cpuByRole=data["group_cpu_ms"],machineCPU=load,
                before=sizes("before"),after=sizes("after_close_500ms"),sha256=digest(exe),
                samples=data["memory_samples"],longestGap=data["longest_sample_gap_ms"])


def main():
    parser=argparse.ArgumentParser(description=__doc__)
    for key in ("prior","current","seed","out"):
        parser.add_argument("--"+key,required=True,type=lambda p:Path(p).resolve())
    parser.add_argument("--pairs",type=int,default=3)
    parser.add_argument("--short",action="store_true",help="Four original --large images")
    args=parser.parse_args()
    if args.pairs < 1:
        parser.error("Supply at least one measured round.")
    args.out.mkdir(parents=True,exist_ok=False)
    hosts={"prior":args.prior,"current":args.current,"unpinned":args.current}
    names=list(hosts)
    for pair in range(args.pairs+1):
        offset=pair%len(names)
        for label in names[offset:]+names[:offset]:
            row=measure(label,hosts[label],args.seed,args.out/f"{pair}-{label}",pair,not args.short)
            with (args.out/"samples.jsonl").open("a",encoding="utf8") as out:
                print(json.dumps(row),file=out)
            print(pair,label,row["skipped"],row["machineCPU"],round(row["peak"]/1e6),
                  round(sum(row["after"].values())/1e6),round(sum(s["frameMs"] for s in row["steps"])),
                  round(row["cpuMs"]),flush=True)


if __name__ == "__main__":
    main()
