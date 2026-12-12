"""Measure full-size preview/flip/decode and process-tree memory on a --large seed.

Requires pywin32, websockets, and psutil. Pass existing unpacked executables and
a new output directory. Include the previous Tauri build with --buffered to
compare its whole-file response against the file-backed stream.
"""

import argparse
from functools import partial
import json
from pathlib import Path
import threading
import time

import psutil
from paired_page import page_session, wait_for
from paired_run import child_kind, sample


def memory(root, roles, cpu):
    private = rss = root_private = 0
    names = set()
    groups = {}
    for p in [root, *root.children(recursive=True)]:
        try:
            usage = p.memory_info()
            if p not in roles:
                name = p.name().lower()
                if p.pid == root.pid:
                    group = "host"
                else:
                    role = child_kind(p).split(".", 1)[-1]
                    group = "gpu" if role == "gpu-process" else role
                roles[p] = name, group
            name,group=roles[p]
            names.add(name)
            clocks=p.cpu_times()
            cpu[p]=clocks.user+clocks.system
            private += usage.private
            rss += usage.rss
            subtotal = groups.setdefault(group,{"private":0,"working_set":0})
            subtotal["private"] += usage.private
            subtotal["working_set"] += usage.rss
            if p.pid == root.pid:
                root_private = usage.private
        except (psutil.NoSuchProcess, psutil.AccessDenied):
            continue
    group_cpu = {}
    for proc, ticks in cpu.items():
        group = roles[proc][1]
        group_cpu[group] = group_cpu.get(group,0) + ticks*1000
    return {"private": private, "working_set": rss, "host_private": root_private, "groups": groups,
            "group_cpu_ms":group_cpu,
            "cpu_ms": round(1000*sum(cpu.values()), 2), "processes": sorted(names)}


def scenario(port, mode, desktop, pid, run, long_walk=False, *, settled=False, session=page_session,
             observe_frame=None, track_memory=False, prepare_viewer=None, viewport=(1184,761)):
    process = psutil.Process(pid)
    with session(port, mode) as (js, cdp):
        if viewport:
            cdp("Emulation.setDeviceMetricsOverride",
                {"width": viewport[0], "height": viewport[1], "deviceScaleFactor": 1, "mobile": False})
        file_count = 12 if long_walk else 4
        wait_for(lambda: js("""(() => { const grid=document.querySelector('.if-virtual-canvas');
            const imgs=grid?.querySelectorAll('.if-art img');
            return Number(grid?.dataset.total)===TOTAL && imgs.length>=4 && [...imgs].every(i=>i.naturalWidth>0) })()""".replace("TOTAL", str(file_count))),
                 bool, "decoded gallery")
        cards = js("""(async () => {
            const files=(await window.imageFinder.invoke("files.query",{})).items;
            const visible=[...document.querySelectorAll('.if-gallery-card')];
            const order=LONG_WALK ? files : visible.map(card=>files.find(f=>f.id===card.dataset.fileId));
            return order.map(f => {
              return {id:f.id, name:f.relativePath, bytes:f.bytes, width:f.width,height:f.height};
            });
        })()""".replace("LONG_WALK", json.dumps(long_walk)))
        if len(cards) != file_count or not all(x["bytes"] >= 10_000_000 for x in cards):
            raise ValueError(f"Expected the large {file_count}-file test fixture")
        js("""window.flipForTiming=async (action,file,forceDecode=true) => {
          const start=performance.now();
          window.flipStage='loading';
          let watch, timer;
          const image = new Promise((resolve,reject) => {
            const end=()=>{watch.disconnect();clearTimeout(timer);document.removeEventListener('load',check,true)};
            const check=()=>{
              const n=document.querySelector('.if-viewer-image-area img');
              if(n?.src.includes(file.id) && n.complete && n.naturalWidth===file.width && n.naturalHeight===file.height) {
                end(); resolve(n);
              }
            };
            watch=new MutationObserver(check);
            watch.observe(document.body,{childList:true,subtree:true,attributes:true,attributeFilter:['src']});
            document.addEventListener('load',check,true);
            timer=setTimeout(()=>{end();reject(Error('Original unavailable'))},8000);
          });
          if(action==='open') document.querySelector('.if-card-image-button').dispatchEvent(new MouseEvent('dblclick',{bubbles:true}));
          else document.querySelector('.if-viewer button[aria-label="'+action+'"]').click();
          const img=await image;
          if (!forceDecode) return performance.now()-start;
          window.flipStage='decoding';
          await img.decode();
          window.flipStage='decoded';
          return performance.now()-start;
        }; true""")
        if prepare_viewer is not None:
            prepare_viewer(js, cdp)
        if settled:
            # Earlier thumbnails can move startup CPU into the viewer window.
            time.sleep(.5)
        roles, cpu = {}, {}
        baseline = memory(process, roles, cpu)
        initial = set(cpu)
        readings = []
        stop = threading.Event()

        def record():
            while not stop.is_set():
                readings.append((time.perf_counter(), memory(process, roles, cpu)))
                stop.wait(.018)

        worker = threading.Thread(target=record, daemon=True)
        worker.start()
        steps = []
        boundaries = []
        try:
            path = [("open",0),("下一张",1),("下一张",2),("下一张",3),
                    ("上一张",2),("上一张",1),("上一张",0),("下一张",1),("下一张",2),("下一张",3)]
            if long_walk:
                path = [("open", 0)]
                path.extend(("下一张", n) for n in range(1, file_count))
                path.extend(("上一张", n) for n in reversed(range(file_count - 1)))
            for action, index in path:
                started = time.perf_counter()
                try:
                    elapsed = js(f"window.flipForTiming({json.dumps(action)}, {json.dumps(cards[index])},"
                                 f"{json.dumps(observe_frame is None)})")
                except (RuntimeError, TimeoutError) as error:
                    actual = js("""(()=>{const n=document.querySelector('.if-viewer-image-area img');
                                 return [window.flipStage,document.visibilityState,n?.src.split('?')[0].split('/').pop(),n?.naturalWidth,n?.naturalHeight]})()""")
                    raise RuntimeError(f"{mode} {action} step {len(steps)} expected {cards[index]['id']}, saw {actual}") from error
                if observe_frame is None:
                    steps.append({"index": index, "decode_ms": round(elapsed, 2)})
                else:
                    observed = observe_frame(js, cdp, cards[index], started)
                    steps.append({"index": index, "load_ms": round(elapsed, 2), **observed})
                if track_memory:
                    boundaries.append(time.perf_counter())
            js("document.querySelector('.if-viewer-exit').click(); true")
            wait_for(lambda: js("!document.querySelector('.if-viewer')"), bool, "viewer close")
            time.sleep(.5)
        finally:
            stop.set()
            worker.join()
        after = memory(process, roles, cpu)
        if track_memory:
            # Keep totals and their simultaneous contributors, not independent
            # per-process maxima. Use the same sampler as the regular timing run.
            cursor = 0
            for step, end in zip(steps, boundaries):
                start = cursor
                while cursor < len(readings) and readings[cursor][0] <= end:
                    cursor += 1
                window = readings[start:cursor]
                if not window:
                    raise RuntimeError("No memory sample during a viewer step")
                step["sampleCount"] = len(window)
                for key, sample in (("peak",max(window,key=lambda r:r[1]["private"])),
                                    ("last",window[-1])):
                    step[key] = {role: values["private"] for role,values in sample[1]["groups"].items()}
                    assert sum(step[key].values()) == sample[1]["private"]
        current = {process, *process.children(recursive=True)}
        peak = {key: max(r[key] for _, r in readings) for key in ("private", "working_set", "host_private")}
        groups = {k for _,r in readings for k in r["groups"]}
        group_peaks = {k: {metric:max(r["groups"].get(k,{}).get(metric,0) for _,r in readings)
                           for metric in ("private","working_set")} for k in sorted(groups)}
        names = sorted({name for _, r in readings for name in r["processes"]})
        if mode == "tauri" and not {"msedgewebview2.exe", "node.exe"}.issubset(set(n.lower() for n in names)):
            raise AssertionError(f"Incomplete WebView2 and Node process tree: {names}")
        return {"images": cards, "steps": steps, "before": baseline, "peak": peak,
                "stable_tree": initial == set(cpu) == current and
                               all(group != "unavailable" for _, group in roles.values()),
                "group_peaks":group_peaks, "cpu_ms":round(after["cpu_ms"]-baseline["cpu_ms"],2),
                "group_cpu_ms":{k:round(value-baseline["group_cpu_ms"].get(k,0),2)
                                for k,value in after["group_cpu_ms"].items()},
                "after_close_500ms": after, "processes": names, "memory_samples": len(readings),
                "longest_sample_gap_ms": round(max(b[0]-a[0] for a,b in zip(readings,readings[1:]))*1000,1)}


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    for name in ("seed", "electron", "stream", "buffered", "candidate", "out"):
        parser.add_argument("--"+name, type=lambda s: Path(s).resolve(), required=name not in ("buffered","candidate"))
    parser.add_argument("--pairs", type=int, default=3)
    parser.add_argument("--settled", action="store_true",
                        help="Wait another 500 ms after gallery readiness before measuring the viewer.")
    args=parser.parse_args()
    args.out.mkdir(parents=True, exist_ok=False)
    hosts=["electron","stream"]
    if args.buffered:
        hosts.append("buffered")
    if args.candidate:
        hosts.append("candidate")
    for pair in range(args.pairs+1):
        shift=pair%len(hosts)
        for host in hosts[shift:]+hosts[:shift]:
            mode="electron" if host=="electron" else "tauri"
            psutil.cpu_percent()
            result=sample(mode,getattr(args,host),args.seed,args.out/f"{pair}-{host}",
                          scenario=partial(scenario, settled=args.settled),foreground_timing=True)
            result.update(host=host,pair=pair,warmup=pair==0,settled=args.settled,
                          machine_cpu_percent=psutil.cpu_percent())
            with (args.out/"samples.jsonl").open("a",encoding="utf8") as records:
                print(json.dumps(result,ensure_ascii=False),file=records)
            print(pair,host,"first",result["steps"][0]["decode_ms"],"peak private",result["peak"]["private"],flush=True)


if __name__=="__main__":
    main()
