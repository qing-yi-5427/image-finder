"""Read aggregate Chromium resource counters in the private 12-image test.

Collect the first detailed memory-infra sample after the viewer walk. Chromium
reports nested and sometimes overlapping categories. Do not add these numbers
or interpret them as measured VRAM. No trace contents are saved.
"""
import argparse
from contextlib import contextmanager
from functools import partial
import json
from pathlib import Path
import time

import psutil

from large_gallery import scenario
from paired_page import page_session, wait_for
from paired_run import child_kind, sample
from small_lifecycle import digest
from viewer_compositor_check import graphics
from viewer_frame_check import capture
from viewer_trace import read_stream


def categories(events, pid):
    detailed = [e for e in events if e.get("pid")==pid and e.get("ph")=="v"
                and e.get("args",{}).get("dumps",{}).get("level_of_detail")=="detailed"
                and "allocators" in e["args"]["dumps"]]
    if not detailed:
        raise RuntimeError("No detailed GPU sample in this runtime")
    event=min(detailed,key=lambda e:e["ts"])
    totals=event["args"]["dumps"]["allocators"]
    result={}
    for key in ("skia/gpu_resources","gpu/dawn","gpu/transfer_cache","gpu/transfer_memory",
                "gpu/shared_images","shared_memory","malloc"):
        if key not in totals:
            result[key]=None
            continue
        item=totals[key]["attrs"]["size"]
        assert item["units"]=="bytes"
        result[key]=int(item["value"],16)
    assert result["skia/gpu_resources"] and result["gpu/transfer_cache"]
    return {"firstType":event["name"],"samples":len(detailed),"resources":result}


def inspect(port,mode,desktop,pid,run,*,native):
    data={}
    stream={}
    @contextmanager
    def session(port,mode):
        def record(name,event):
            if name=="Tracing.tracingComplete":
                stream.update(event)
        with page_session(port,mode,on_event=record) as (js,cdp):
            data["dpr"]=js("devicePixelRatio") if native else 1
            yield js,cdp
            process,=[p for p in psutil.Process(pid).children(recursive=True)
                      if child_kind(p).endswith(".gpu-process")]
            data["gpuPrivate"]=process.memory_info().private
            cdp("Tracing.start",{"transferMode":"ReturnAsStream",
                                 "categories":"-*,disabled-by-default-memory-infra"})
            # Some versions include a detailed sample on start as well as
            # the requested sample. Report the earliest available one.
            cdp("Tracing.requestMemoryDump",{"levelOfDetail":"detailed","deterministic":False})
            time.sleep(.25)
            cdp("Tracing.end",{})
            wait_for(lambda:js("true") and stream.get("stream"),bool,"trace")
            assert not stream.get("dataLossOccurred")
            data.update(categories(read_stream(cdp,stream["stream"]),process.pid))
            data["graphics"]=graphics(port)
            data["viewport"]=js("[innerWidth,innerHeight,devicePixelRatio,visualViewport.scale]")
    def frame(js,cdp,file,started):
        return capture(js,cdp,file,started,pixel_ratio=data["dpr"])
    result=scenario(port,mode,desktop,pid,run,long_walk=True,session=session,
                    observe_frame=frame,viewport=None if native else (1184,761))
    assert result["stable_tree"] and len(result["steps"])==23
    data["captures"]=sum(s["captures"] for s in result["steps"])
    return data


def main():
    parser=argparse.ArgumentParser(description=__doc__)
    for k in ("tauri","electron","seed","out"):
        parser.add_argument("--"+k,required=True,type=lambda p:Path(p).resolve())
    parser.add_argument("--native",action="store_true")
    parser.add_argument("--pairs",type=int,default=2)
    args=parser.parse_args()
    if args.pairs<1:
        parser.error("Supply at least one round.")
    args.out.mkdir(parents=True,exist_ok=False)
    names=["tauri","classic","electron"]
    for pair in range(args.pairs):
        for label in names[::(-1 if pair%2 else 1)]:
            mode="electron" if label=="electron" else "tauri"
            exe=getattr(args,mode)
            data=sample(mode,exe,args.seed,args.out/f"{pair}-{label}",expected_files=12,
                        scenario=partial(inspect,native=args.native),foreground_timing=True,
                        test_without_graphite=label=="classic")
            data.pop("closed_ms")
            data.update(pair=pair,host=label,sha256=digest(exe))
            with (args.out/"samples.jsonl").open("a",encoding="utf8") as f:
                print(json.dumps(data),file=f)
            print(pair,label,data["firstType"],data["resources"],flush=True)


if __name__=="__main__":
    main()
