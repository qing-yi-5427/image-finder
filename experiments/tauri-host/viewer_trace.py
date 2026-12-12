"""Attribute viewer work to individual flips in a synthetic --large profile."""
import argparse
import base64
from contextlib import contextmanager
from functools import partial
import json
from pathlib import Path

import psutil

from large_gallery import scenario
from media_cache_check import prepare
from viewer_frame_check import capture
from paired_page import page_session, wait_for
from paired_run import sample
from small_lifecycle import digest


def read_stream(cdp, handle):
    chunks = []
    try:
        while True:
            block = cdp("IO.read", {"handle": handle, "size": 1024**2})
            chunks.append(base64.b64decode(block["data"]) if block.get("base64Encoded")
                          else block["data"].encode())
            if block["eof"]:
                return json.loads(b"".join(chunks))["traceEvents"]
    finally:
        cdp("IO.close", {"handle": handle})


def trace_session(report):
    @contextmanager
    def session(port, mode):
        stream = {}
        responses = []
        def record(method, event):
            if method == "Tracing.tracingComplete":
                stream.update(event)
            if method == "Network.responseReceived" and "variant=original" in event["response"]["url"]:
                r = event["response"]
                responses.append({"status":r["status"], "disk":r.get("fromDiskCache",False)})
        with page_session(port, mode, on_event=record) as (js, cdp):
            def observe(code):
                if code.startswith("window.flipForTiming="):
                    cdp("Network.enable", {})
                    cdp("Tracing.start", {
                        "transferMode":"ReturnAsStream",
                        "categories":"-*,devtools.timeline,blink.user_timing,disabled-by-default-devtools.timeline,disabled-by-default-devtools.timeline.frame"})
                    code = code.replace("window.flipStage='loading';","performance.mark('flip-begin'); window.flipStage='loading';")
                    code = code.replace("const img=await image;", "const img=await image; performance.mark('flip-loaded');")
                    code = code.replace("window.flipStage='decoded';","performance.mark('flip-decoded'); window.flipStage='decoded';")
                return js(code)
            yield observe, cdp
            cdp("Tracing.end", {})
            wait_for(lambda: js("true") and stream.get("stream"), bool, "trace")
            assert not stream.get("dataLossOccurred")
            events = read_stream(cdp, stream["stream"])
            def stamps(name):
                return sorted(r["ts"] for r in events if r["name"] == name)
            starts, loaded = stamps("flip-begin"), stamps("flip-loaded")
            assert len(starts) == len(loaded) == 10
            assert all(r["status"] == 200 for r in responses)
            report["browserResponses"] = len(responses)
            report["browserDiskSignals"] = sum(r["disk"] for r in responses)
            report["timing"] = []
            # A decode can overlap a later step. Attribute by start and do
            # not add nested events, e.g. Decode Image and ImageDecodeTask.
            spans = [r for r in events if r.get("dur",0) and r["name"] in ("Decode Image","PaintImage")]
            for i, start in enumerate(starts):
                end = starts[i+1] if i+1<len(starts) else float("inf")
                assert start <= loaded[i] < end
                active = [r for r in spans if start <= r["ts"] < end]
                decodes = [round(r["dur"]/1000,2) for r in active if r["name"] == "Decode Image"]
                report["timing"].append({"loadedMs":round((loaded[i]-start)/1000,2),
                    "decodesMs":decodes, "paints":sum(r["name"]=="PaintImage" for r in active)})
    return session


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    for key in ("baseline","candidate","seed","out"):
        parser.add_argument("--"+key,type=lambda s:Path(s).resolve(),required=key!="candidate")
    parser.add_argument("--pairs",type=int,default=1)
    parser.add_argument("--screens",action="store_true",help="Check composited pixels instead of calling img.decode().")
    args = parser.parse_args()
    if args.pairs < 1:
        parser.error("Use at least one pair")
    args.out.mkdir(parents=True,exist_ok=False)
    hosts = {name:getattr(args,name) for name in ("baseline","candidate") if getattr(args,name)}
    for name,exe in hosts.items():
        prepare(exe.parent, args.out/name, False, 0, trace=True)
    for pair in range(args.pairs):
        for name in (hosts if pair%2==0 else reversed(hosts)):
            exe = hosts[name]
            run = args.out/f"{pair}-{name}"
            report = {"host":name, "pair":pair, "sha256":digest(exe),
                      "screens":args.screens,"serverSha256":digest(exe.parent/"backend/media-server.mjs")}
            psutil.cpu_percent()
            inspect = partial(scenario, session=trace_session(report), observe_frame=capture if args.screens else None)
            result = sample("tauri",args.out/name/exe.name,args.seed,run,scenario=inspect,foreground_timing=True)
            assert result["stable_tree"]
            report.update(machineCpuPercent=psutil.cpu_percent(), treeMs=result["cpu_ms"])
            lookup = {item["id"]:n for n,item in enumerate(result["images"])}
            transfers = json.loads((run/"transfers.json").read_text(encoding="utf8"))
            assert all(t["complete"] and t["status"] in (200,304) for t in transfers)
            report["responses"] = [[lookup[t["id"]],t["status"],t["bytes"]] for t in transfers]
            for step, frame in zip(result["steps"],report["timing"],strict=True):
                frame.update(index=step["index"],elapsedMs=step["frameMs" if args.screens else "decode_ms"])
            print(name, pair, len(transfers), sum(t["bytes"] for t in transfers),
                  [len(x["decodesMs"]) for x in report["timing"]], flush=True)
            with (args.out/"trace.jsonl").open("a",encoding="utf8") as stream:
                print(json.dumps(report),file=stream)


if __name__ == "__main__":
    main()
