"""Compare complete catalog replies and real UI pagination in a 30,000-entry private gallery."""
import argparse
import hashlib
import json
from pathlib import Path
import shutil
import sqlite3
import statistics

from paired_page import page_session, wait_for
from paired_run import clone_seed, sample


def seed_catalog(seed, template):
    template.mkdir()
    clone_seed(seed, template)
    with sqlite3.connect(template / "catalog/catalog.sqlite") as db:
        originals = db.execute("SELECT root_id,thumbnail_key,bytes,mtime_ms,width,height,format,feature_version "
                               "FROM files ORDER BY id").fetchall()
        assert len(originals) == 4 and all(row[1] for row in originals)
        db.executemany("""INSERT INTO files(root_id,thumbnail_key,bytes,mtime_ms,width,height,format,feature_version,
                          id,relative_path,added_at,favorite,rating) VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?)""", (
            (*originals[i % 4], f"probe-{i:05}", f"图集{i % 80:02}/作品-{i:05}.png",
             1900000000000 + i, int(i % 7 == 0), i % 6) for i in range(29_996)))
        assert db.execute("SELECT count(*) FROM files").fetchone() == (30_000,)


CASES = {
    "page120": ("files.query", {"offset": 120, "limit": 120}),
    "deep120": ("files.query", {"offset": 18_000, "limit": 120}),
    "page500": ("files.query", {"limit": 500}),
    "favorites": ("files.query", {"filter": {"favorite": True}, "limit": 120}),
    "text": ("files.query", {"filter": {"text": "作品-198"}, "limit": 120}),
    "detail": ("files.detail", {"fileId": "probe-10000"}),
}

def measure_search_input(js, cdp):
    # All synthetic files use added_at order, so verify the first row as well as the hit count.
    steps = [
        ("firstTerm", "作品-198", 100, "probe-19899"),
        ("narrowerTerm", "作品-1981", 10, "probe-19819"),
        ("broaderTerm", "作品-19", 1000, "probe-19999"),
        ("nearlyAll", "作品", 29_996, "probe-29995"),
        ("revisitTerm", "作品-198", 100, "probe-19899"),
    ]
    js("""window.prepareSearchMeasurement = (text, total, id) => {
      const input = document.querySelector('input[aria-label="全局搜索"]');
      input.focus();
      input.select();
      window.searchMeasurement = new Promise((resolve, reject) => {
        const timeout = setTimeout(() => { observer.disconnect(); reject(Error('Search result did not render')); }, 8000);
        let start;
        input.addEventListener('input', () => { start = performance.now(); }, { capture: true, once: true });
        const observer = new MutationObserver(() => {
          const grid = document.querySelector('.if-virtual-canvas');
          const first = grid?.querySelector('.if-gallery-card');
          if (start !== undefined && input.value === text && Number(grid?.dataset.total) === total &&
              first?.dataset.fileId === id) {
            observer.disconnect();
            clearTimeout(timeout);
            resolve(performance.now() - start);
          }
        });
        observer.observe(document.body, {subtree:true, childList:true, attributes:true});
      });
    }; true""")
    times = {}
    for name, term, total, first in steps:
        js(f"window.prepareSearchMeasurement({json.dumps(term)}, {total}, {json.dumps(first)}); true")
        cdp("Input.insertText", {"text": term})
        times[name] = round(js("window.searchMeasurement"), 3)
    return times


def inspect(port, mode, _desktop, _pid, _run):
    with page_session(port, mode) as (js, cdp):
        cdp("Emulation.setDeviceMetricsOverride", {"width":1184, "height":761, "deviceScaleFactor":1, "mobile":False})
        wait_for(lambda: js("""(() => {
          const grid=document.querySelector('.if-virtual-canvas');
          const images=[...(grid?.querySelectorAll('.if-art img')||[])];
          return grid?.dataset.total==='30000' && images.length>0 && images.every(i=>i.naturalWidth>0)
        })()"""), bool, "rendered private gallery", timeout=20)
        ui = js("""(async()=>{
          const grid=document.querySelector('.if-virtual-canvas'), before=Number(grid.dataset.loaded);
          const start=performance.now();
          const loaded=new Promise((resolve,reject)=>{
            const observer=new MutationObserver(()=>{
              if(Number(grid.dataset.loaded)>before){observer.disconnect();clearTimeout(timer);resolve();}
            });
            const timer=setTimeout(()=>{observer.disconnect();reject(Error('no next page'));},5000);
            observer.observe(grid,{attributes:true,attributeFilter:['data-loaded']});
          });
          document.querySelector('.if-gallery-end button').click();
          await loaded;
          return {before,after:Number(grid.dataset.loaded),ms:performance.now()-start};
        })()""")
        assert ui["after"] == ui["before"] + 120
        search_input = measure_search_input(js, cdp)
        js("""window.catalogPageProbe=async(method,payload)=>{
          const read=()=>window.imageFinder.invoke(method,payload);
          const canonical=v=>Array.isArray(v)?v.map(canonical):v&&typeof v==='object'?
            Object.fromEntries(Object.keys(v).sort().map(k=>[k,canonical(v[k])])):v;
          const stringify=result=>JSON.stringify(canonical(result));
          const first=await read(), expected=stringify(first), body=new TextEncoder().encode(expected);
          const hash=await crypto.subtle.digest('SHA-256',body);
          const ms=[];
          for(let i=0;i<9;++i){const start=performance.now();const result=await read();
            ms.push(performance.now()-start);
            if(stringify(result)!==expected)throw Error('Catalog reply changed');
          }
          return {signature:[...new Uint8Array(hash)].map(b=>b.toString(16).padStart(2,'0')).join(''),
            bytes:body.length,count:first.items?.length??1,total:first.total??1,ms};
        }; true""")
        results = {key: js(f"window.catalogPageProbe({json.dumps(method)},{json.dumps(payload)})")
                   for key, (method, payload) in CASES.items()}
        assert results["page120"]["count"] == results["deep120"]["count"] == 120
        assert results["page500"]["count"] == 500 and results["text"]["total"] == 100
        return {"ui":ui, "searchInputMs":search_input, "cases":results}


def report(rows, hosts, args):
    grouped = {host: [r for r in rows if r["host"] == host] for host in hosts}
    summary = {}
    for host, runs in grouped.items():
        medians = {
            case: round(statistics.median(ms for run in runs for ms in run["cases"][case]["ms"]), 3)
            for case in CASES
        }
        medians["loadMore"] = round(statistics.median(run["ui"]["ms"] for run in runs), 3)
        executable = getattr(args, host)
        with executable.open("rb") as exe:
            executable_hash = hashlib.file_digest(exe, "sha256").hexdigest()
        summary[host] = {"hostSha256": executable_hash, "medianMs": medians,
                         "searchInputMs": {key: round(statistics.median(run["searchInputMs"][key] for run in runs), 3)
                                           for key in runs[0]["searchInputMs"]}}
        backend = (executable.parent / "resources/app.asar" if host == "electron"
                   else executable.parent / "backend/dist/src/core/catalog.js")
        with backend.open("rb") as code:
            summary[host]["catalogArtifactSha256"] = hashlib.file_digest(code, "sha256").hexdigest()
    cases = {
        name: {key: value for key, value in case.items() if key != "ms"}
        for name, case in rows[0]["cases"].items()
    }
    return {
        "fixture": "30,000 catalog records using four existing thumbnails, in isolated profiles.",
        "method": ("Rotated host order. One warm-up per host excluded. Nine renderer-local calls per case "
                   "and one gallery load-more click per measured run. Each complete reply is compared. "
                   "UI search uses a browser input event and waits for the matching count and first file ID."),
        "measuredRounds": args.pairs,
        "hosts": summary,
        "cases": cases,
        "roundMedianMs": [
            {"host": run["host"], "round": run["pair"], "loadMore": round(run["ui"]["ms"], 3),
             "searchInputMs": run["searchInputMs"],
             **{name: round(statistics.median(case["ms"]), 3) for name, case in run["cases"].items()}}
            for run in rows
        ],
    }


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    for name in ("seed", "out", "electron", "tauri", "candidate"):
        parser.add_argument("--" + name, required=name != "candidate", type=lambda p: Path(p).resolve())
    parser.add_argument("--pairs", type=int, default=6)
    args = parser.parse_args()
    if args.pairs < 1:
        parser.error("At least one measured round is required")
    args.out.mkdir()
    template = args.out / "template"
    seed_catalog(args.seed, template)
    hosts = ["electron", "tauri"] + (["candidate"] if args.candidate else [])
    signatures, collected = {}, []
    for pair in range(args.pairs + 1):
        order = hosts[pair % len(hosts):] + hosts[:pair % len(hosts)]
        for host in order:
            run = args.out / f"{pair}-{host}"
            shutil.copytree(template, run)
            data = sample("electron" if host == "electron" else "tauri", getattr(args,host), args.seed, run,
                          resume_test_profile=True, scenario=inspect, foreground_timing=True)
            current = {key:case["signature"] for key, case in data["cases"].items()}
            if signatures and signatures != current:
                raise ValueError("Catalog replies differed")
            signatures = current
            data.update(pair=pair, host=host)
            if pair:
                collected.append(data)
            print(pair,host,{k:round(statistics.median(v["ms"]),2) for k,v in data["cases"].items()},flush=True)
    (args.out / "samples.json").write_text(json.dumps(collected,indent=2),encoding="utf-8")
    measurements = report(collected, hosts, args)
    (args.out / "measurements.json").write_text(json.dumps(measurements, indent=2) + "\n", encoding="utf-8")


if __name__ == "__main__":
    main()
