"""Break down first-window and scroll times in a disposable copy of a Tauri package.

Use the --scroll fixture from seed.mjs. The diagnostic copy sends Resource Timing
and Server Timing only to the application's own origin, and logs the offsets
and row counts of gallery queries on shutdown. No URL, token or ID is written
to the report. Use thumbnail_scroll_check.py for uninstrumented timings.
"""
import argparse
import json
from pathlib import Path
import shutil
from statistics import median
import time

import psutil
from media_cache_check import replace_once
from paired_page import page_session, wait_for
from paired_run import sample
from small_lifecycle import digest
from thumbnail_scroll_check import WALK, fixture


def trace_copy(exe, target):
    shutil.copytree(exe.parent, target, ignore=shutil.ignore_patterns("$PLUGINSDIR"))
    server = target/"backend/media-server.mjs"
    code = server.read_text(encoding="utf8")
    code = replace_once(code, "    const {handle, extension, info} = await openImage(id, variant);", """
    const then = performance.now();
    const {handle, extension, info} = await openImage(id, variant);
    res.setHeader("Timing-Allow-Origin", viewerOrigin);
    res.setHeader("Server-Timing", "lookup;dur=" + (performance.now()-then).toFixed(3));""")
    server.write_text(code, encoding="utf8")
    sidecar = target/"backend/sidecar.mjs"
    code = sidecar.read_text(encoding="utf8")
    code = replace_once(code, "const replies = new Set();", "const queries = [];\nconst replies = new Set();")
    code = replace_once(code, "    const result = await invoke(message);", """
    const start = performance.now();
    const result = await invoke(message);
    if (message.method === "files.query") {
      queries.push({offset:message.payload?.offset ?? 0, count:result.items.length,
                    ms:+(performance.now()-start).toFixed(3)});
    }""")
    code += '\nawait (await import("node:fs/promises")).writeFile("queries.json", JSON.stringify(queries));\n'
    sidecar.write_text(code, encoding="utf8")
    return target/exe.name


def stages(expected):
    traced = replace_once(WALK, "  await frame();\n  await frame();", """  await frame();
  const first = performance.now();
  await frame();
  const second = performance.now();""")
    traced = replace_once(traced, "return {images,top:", """return {images,started,first,second,
          finished:performance.now(),mounted:canvas.querySelectorAll('img').length,top:""")

    def scenario(port, mode, desktop, pid, run):
        created = psutil.Process(pid).create_time()
        with page_session(port, mode) as (js, cdp):
            cdp("Emulation.setDeviceMetricsOverride",
                {"width":1600,"height":1000,"deviceScaleFactor":1,"mobile":False})
            wait_for(lambda:js("document.querySelector('.if-virtual-canvas')?.dataset.loaded"),
                     lambda v:v=="120", "first page")
            origin = js("window.visit="+traced+"; performance.timeOrigin")
            loading = js("""[...document.querySelectorAll('.if-gallery-card img')].map(i=>i.loading)""")
            nav = origin - created*1000
            steps = []
            top = 0
            seen = set()
            visible = {}
            for index in range(60):
                step = js(f"visit({top})")
                for k, v, w, h in step["images"]:
                    thumb, size = expected[k]
                    assert thumb in v and (w,h)==size
                    visible.setdefault(k,index)
                    seen.add(k)
                steps.append({"start":round(nav+step["started"],2),
                              "frame1":round(step["first"]-step["started"],2),
                              "frame2":round(step["second"]-step["first"],2),
                              "afterFrames":round(step["finished"]-step["second"],2),
                              "end":round(nav+step["finished"],2),
                              "mounted":step["mounted"],"seen":len(seen)})
                if step["top"] >= step["bottom"]-1:
                    break
                top = min(step["top"]+step["step"],step["bottom"])
            assert seen==expected.keys()
            entries = js("""performance.getEntriesByType('resource').filter(e=>
                e.initiatorType==='img' && e.name.includes('variant=thumbnail')).map(e=>{
              const url=new URL(e.name);
              return {key:url.pathname.split('/').pop(), start:e.startTime, request:e.requestStart,
                      response:e.responseStart,end:e.responseEnd,status:e.responseStatus,
                      lookup:e.serverTiming.find(x=>x.name==='lookup')?.duration};
            })""")
            assert all(x["key"] in seen for x in entries)
            stats = []
            for i in range(len(steps)):
                group = [x for x in entries if visible[x["key"]]==i]
                values = [x for x in group if x["request"] and "lookup" in x and x["response"]]
                stats.append({
                    "firstVisibleAt":i, "requests":len(group), "withTiming":len(values),
                    "firstStart":round(nav+min(x["start"] for x in group),2) if group else None,
                    "lastEnd":round(nav+max(x["end"] for x in group),2) if group else None,
                    "queue":round(median(x["request"]-x["start"] for x in values),3) if values else None,
                    "ttfb":round(median(x["response"]-x["request"] for x in values),3) if values else None,
                    "lookup":round(median(x["lookup"] for x in values),3) if values else None,
                    "body":round(median(x["end"]-x["response"] for x in values),3) if values else None})
            return {"navigation":round(nav,2), "steps":steps, "requests":len(entries),
                    "firstModes":{s:loading.count(s) for s in sorted(set(loading))},
                    "distinct":len({x["key"] for x in entries}), "groups":stats}
    return scenario


def main():
    parser=argparse.ArgumentParser(description=__doc__)
    for key in ("baseline","candidate","seed","out"):
        parser.add_argument("--"+key,type=lambda p:Path(p).resolve(),required=key!="candidate")
    parser.add_argument("--pairs",type=int,default=4)
    args=parser.parse_args()
    if args.pairs<1:
        parser.error("Expected at least one measurement")
    args.out.mkdir(parents=True,exist_ok=False)
    expected, inputs = fixture(args.seed)
    report = {"fixture":inputs, "serverSha256":{}, "runs":[]}
    hosts={}
    for key in ("baseline","candidate"):
        exe = getattr(args,key)
        if exe:
            report["serverSha256"][key]=digest(exe.parent/"backend/media-server.mjs")
            hosts[key]=trace_copy(exe,args.out/key)
    for pair in range(args.pairs+1):
        for key in (hosts if pair%2 else reversed(hosts)):
            psutil.cpu_percent()
            run=args.out/f"{pair}-{key}"
            row=sample("tauri",hosts[key],args.seed,run,
                       scenario=stages(expected),expected_files=120,foreground_timing=True)
            row.pop("closed_ms")
            row.update(pair=pair,host=key,machineCpuPercent=psutil.cpu_percent())
            row["queries"]=json.loads((run/"queries.json").read_text(encoding="utf8"))
            print(key,pair,row["requests"],row["distinct"],row["steps"][0],row["groups"][0],flush=True)
            report["runs"].append(row)
            (args.out/"trace.json").write_text(json.dumps(report,indent=2),encoding="utf8")


if __name__=="__main__":
    main()
