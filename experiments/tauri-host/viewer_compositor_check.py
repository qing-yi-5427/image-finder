"""Attribute large-image memory in private Electron and WebView2 test profiles.

Use --large-walk unless --short is supplied. The optional Chromium switch is
scoped to a single test child. Check the actual Skia backend after every walk.
"""
import argparse
from contextlib import contextmanager
from functools import partial
import json
from pathlib import Path
from urllib.parse import urlsplit
from urllib.request import build_opener, ProxyHandler

import psutil
from websockets.sync.client import connect

from large_gallery import scenario
from paired_page import page_session
from paired_run import sample
from small_lifecycle import digest
from viewer_frame_check import capture


def graphics(port):
    opener = build_opener(ProxyHandler({}))
    with opener.open(f"http://127.0.0.1:{port}/json/version", timeout=5) as f:
        version = json.load(f)
    address = version["webSocketDebuggerUrl"]
    parsed = urlsplit(address)
    if parsed.scheme != "ws" or parsed.hostname not in {"127.0.0.1","localhost"} or parsed.port != port:
        raise ValueError("Unexpected private browser endpoint")
    with connect(address, proxy=None, close_timeout=1) as conn:
        conn.send(json.dumps({"id":1, "method":"SystemInfo.getInfo"}))
        reply = json.loads(conn.recv(8))
        assert reply["id"] == 1
    gpu = reply["result"]["gpu"]
    aux = gpu["auxAttributes"]
    features = gpu["featureStatus"]
    return dict(browser=version["Browser"],backend=aux["skiaBackendType"],display=aux["displayType"],
                renderer=aux["glRenderer"],sandboxed=aux["sandboxed"],graphite=features["skia_graphite"],
                compositor=features["gpu_compositing"],raster=features["rasterization"])


def walk(port, mode, desktop, pid, run, *, short, viewport):
    obs = {}

    @contextmanager
    def session(port, mode):
        with page_session(port, mode) as (js, cdp):
            obs["native"] = js("[innerWidth,innerHeight,devicePixelRatio,visualViewport.scale]")
            yield js, cdp
            obs["viewport"] = js("[innerWidth,innerHeight,devicePixelRatio,visualViewport.scale]")
            obs["graphics"] = graphics(port)

    def frame(js, cdp, file, started):
        ratio = 1 if viewport else obs["native"][2]
        return capture(js,cdp,file,started,pixel_ratio=ratio)

    result = scenario(port,mode,desktop,pid,run,long_walk=not short,observe_frame=frame,
                      track_memory=True,viewport=viewport,session=session)
    assert result["stable_tree"]
    steps = result["steps"]
    assert [s["index"] for s in steps] == ([0,1,2,3,2,1,0,1,2,3] if short else [*range(12),*range(10,-1,-1)])
    if viewport:
        assert all(abs(a-b)<1e-6 for a,b in zip(obs["viewport"],[*viewport,1,1]))
    return {**obs,"steps":steps, "images":[[Path(f["name"]).suffix.lower(),f["width"],f["height"],f["bytes"]]
                                          for f in result["images"]],
            "before":result["before"]["private"],"peak":result["peak"]["private"],
            "after":result["after_close_500ms"]["private"],
            "afterRoles":{k:v["private"] for k,v in result["after_close_500ms"]["groups"].items()},
            "cpuMs":result["cpu_ms"], "byRoleMs":result["group_cpu_ms"],
            "longestGap":result["longest_sample_gap_ms"]}


def main():
    parser=argparse.ArgumentParser(description=__doc__)
    for key in ("tauri","electron","seed","out"):
        parser.add_argument("--"+key,required=key!="electron",type=lambda p:Path(p).resolve())
    parser.add_argument("--short",action="store_true")
    group=parser.add_mutually_exclusive_group()
    group.add_argument("--native",action="store_true")
    group.add_argument("--match-css",action="store_true",help="1600 by 1000 CSS pixels with DPR 1")
    parser.add_argument("--pairs",type=int,default=3)
    parser.add_argument("--reverse",action="store_true")
    args=parser.parse_args()
    if args.pairs<1:
        parser.error("At least one measured round is required.")
    args.out.mkdir(parents=True,exist_ok=False)
    order=["tauri","classic"]+(["electron"] if args.electron else [])
    if args.reverse:
        order.reverse()
    viewport=None if args.native else (1600,1000) if args.match_css else (1184,761)
    check=partial(walk,short=args.short,viewport=viewport)
    for pair in range(args.pairs+1):
        off=pair%len(order)
        for label in order[off:]+order[:off]:
            mode="electron" if label=="electron" else "tauri"
            exe=getattr(args,mode)
            psutil.cpu_percent()
            r=sample(mode,exe,args.seed,args.out/f"{pair}-{label}",scenario=check,
                     expected_files=4 if args.short else 12,foreground_timing=True,
                     test_without_graphite=label=="classic")
            r.pop("closed_ms")
            r.update(host=label,pair=pair,machineCPU=psutil.cpu_percent(),sha256=digest(exe))
            gpu=r["graphics"]
            assert gpu["compositor"] == gpu["raster"] == "enabled"
            if label=="classic" and gpu["graphite"].startswith("enabled"):
                raise AssertionError("Graphite is still active in the diagnostic arm")
            with (args.out/"samples.jsonl").open("a",encoding="utf8") as f:
                print(json.dumps(r),file=f)
            print(pair,label,gpu["backend"],r["machineCPU"],round(r["peak"]/1e6),
                  round(r["afterRoles"]["gpu"]/1e6),round(r["cpuMs"]),
                  round(sum(s["frameMs"] for s in r["steps"])),flush=True)


if __name__=="__main__":
    main()
