"""Check a full page of distinct WebP thumbnails on private Windows desktops.

Use backend/node.exe ../windows-shared-runtime/seed.mjs NEW_ABSOLUTE_SEED --scroll.
Pass paths to extracted desktop executables and a new output directory.
"""
import argparse
from contextlib import closing
import hashlib
import json
from pathlib import Path
import sqlite3
from statistics import median
import time

from PIL import Image
import psutil
from paired_page import page_session, wait_for
from paired_run import child_kind, sample
from small_lifecycle import digest


WALK = """async goal => {
  const view = document.querySelector('.if-gallery-scroll');
  const canvas = view.querySelector('.if-virtual-canvas');
  const frame = () => new Promise(requestAnimationFrame);
  const started = performance.now();
  view.scrollTop = goal;
  await frame();
  await frame();
  const rect = view.getBoundingClientRect();
  const cards = [...canvas.querySelectorAll('.if-gallery-card')].filter(card=>{
    const r=card.getBoundingClientRect();
    return r.bottom>rect.top && r.top<rect.bottom;
  });
  if(!cards.length || document.querySelector('.if-card-image-button .if-placeholder'))
    throw Error('Missing gallery images');
  const images=await Promise.all(cards.map(async card=>{
    const img=card.querySelector('img');
    await img.decode();
    const id=card.dataset.fileId;
    const url=new URL(img.src);
    if(!img.isConnected || !img.complete || !img.naturalWidth ||
       !url.pathname.endsWith('/'+id) || url.searchParams.get('variant')!=='thumbnail')
      throw Error('Stale thumbnail');
    return [id,url.searchParams.get('v'),img.naturalWidth,img.naturalHeight];
  }));
  return {images,top:view.scrollTop,bottom:view.scrollHeight-view.clientHeight,
          step:Math.floor(view.clientHeight*0.85),ms:performance.now()-started};
}"""


def fixture(seed):
    expected, sizes, hashes = {}, [], set()
    with closing(sqlite3.connect((seed/"catalog/catalog.sqlite").as_uri()+"?mode=ro", uri=True)) as db:
        for key, thumb in db.execute("SELECT id,thumbnail_key FROM files"):
            assert len(thumb) == 69 and thumb.endswith(".webp") and all(c in "0123456789abcdef" for c in thumb[:64])
            source = seed/"profile/.image-finder-cache"/thumb
            with Image.open(source) as img:
                expected[key] = (thumb, img.size)
            hashes.add(digest(source))
            sizes.append(source.stat().st_size)
    assert len(hashes) == len(expected) == 120 and max(sizes) <= 65536
    return expected, {"count":len(hashes), "totalBytes":sum(sizes), "min":min(sizes), "max":max(sizes),
                      "contentSha256":hashlib.sha256("".join(sorted(hashes)).encode()).hexdigest()}


def observe(expected, settled):
    def scenario(port, mode, desktop, pid, run):
        root = psutil.Process(pid)
        created = root.create_time()
        with page_session(port, mode) as (js, cdp):
            cdp("Emulation.setDeviceMetricsOverride",
                {"width":1600, "height":1000, "deviceScaleFactor":1, "mobile":False})
            wait_for(lambda:js("document.querySelector('.if-virtual-canvas')?.dataset.loaded"),
                     lambda v:v=="120", "full gallery page")
            js("window.visit="+WALK+"; true")
            clocks_before = {}
            if settled:
                wait_for(lambda:js("""(() => {
                  const cards=[...document.querySelectorAll('.if-gallery-card')];
                  return cards.length > 0 && cards.every(c=>c.querySelector('img')?.naturalWidth);
                })()"""), bool, "first window of thumbnails")
                time.sleep(0.5)
                for p in [root, *root.children(recursive=True)]:
                    c = p.cpu_times()
                    clocks_before[p] = c.user + c.system
            seen, elapsed = set(), []
            top = 0
            started = time.perf_counter()
            start_ms = 1000 * (time.time() - created)
            for _ in range(60):
                row = js(f"visit({top})")
                elapsed.append(round(row["ms"], 3))
                for key, version, width, height in row["images"]:
                    thumb, size = expected[key]
                    assert thumb in version and size == (width,height)
                    seen.add(key)
                if row["top"] >= row["bottom"] - 1:
                    break
                assert row["step"] > 0
                top = min(row["top"] + row["step"], row["bottom"])
            else:
                raise TimeoutError("Did not reach the end of the gallery")
            total = 1000 * (time.perf_counter() - started)
            assert seen == expected.keys(), f"Only {len(seen)} distinct visible thumbnails"
            cpu = {}
            processes = [root, *root.children(recursive=True)]
            if settled:
                assert set(processes) == clocks_before.keys(), "Process membership changed during scroll"
            for p in processes:
                role = "host" if p == root else child_kind(p)
                clocks = p.cpu_times()
                cpu[role] = cpu.get(role,0) + 1000*(clocks.user+clocks.system-clocks_before.get(p,0))
            assert "unavailable" not in cpu
            return {"walkMs":round(total,3), "startToWalkMs": round(start_ms,3),
                    "startToEndMs":round(start_ms+total,3), "stepsMs":elapsed, "seen":len(seen),
                    "treeMs":round(sum(cpu.values()),3), "cpuMs":dict(sorted(cpu.items()))}
    return scenario


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    for key in ("seed","baseline","candidate","electron","out"):
        parser.add_argument("--"+key, type=lambda s: Path(s).resolve(), required=key!="electron")
    parser.add_argument("--pairs",type=int,default=6)
    parser.add_argument("--reopen",action="store_true",
                        help="Reuse each host's own private profile after its first full walk in pair 0.")
    parser.add_argument("--settled",action="store_true",
                        help="Wait for mounted thumbnails, then 500 ms. Count CPU only for the walk.")
    args=parser.parse_args()
    if args.pairs < 1:
        parser.error("Expected at least one measured round")
    args.out.mkdir(parents=True,exist_ok=False)
    expected, inputs = fixture(args.seed)
    hosts = {"baseline":args.baseline, "candidate":args.candidate}
    if args.electron:
        hosts["electron"]=args.electron
    report = {
        "method":"Rotate hosts, exclude pair 0. " +
                 ("Reopen the preindexed profile used by the same host in pair 0. " if args.reopen else
                  "Fresh preindexed profiles. ") +
                 "Scroll 85% of client height per step "
                 "after loading 120 catalog entries. Check ID, thumbnail key, dimensions and decode every visible card "
                 "after two frame callbacks per step. Walk includes CDP. No physical display measurements. " +
                 ("Require mounted cards to have loaded images and wait another 500 ms. Count CPU from this point "
                  "to the end of the walk, across the same processes." if args.settled else
                  "CPU sums processes alive at the end, from process creation, including startup."),
        "inputs":inputs, "hosts":{k:digest(v) for k,v in hosts.items()}, "runs":[], "summary":{}}
    names = list(hosts)
    for pair in range(args.pairs+1):
        shift=pair%len(names)
        for name in names[shift:]+names[:shift]:
            mode = "electron" if name=="electron" else "tauri"
            psutil.cpu_percent()
            run = args.out/f"{0 if args.reopen else pair}-{name}"
            info = sample(mode,hosts[name],args.seed,run,scenario=observe(expected,args.settled),
                          expected_files=120,foreground_timing=True,resume_test_profile=args.reopen and pair>0)
            info.pop("closed_ms")
            info.update(pair=pair,host=name,machineCpuPercent=psutil.cpu_percent())
            print(pair,name,info["walkMs"],info["treeMs"],len(info["stepsMs"]),flush=True)
            report["runs"].append(info)
            with (args.out/"samples.jsonl").open("a",encoding="utf8") as out:
                print(json.dumps(info),file=out)
    for name in hosts:
        rows=[r for r in report["runs"] if r["host"]==name and r["pair"]]
        report["summary"][name]={k:round(median(r[k] for r in rows),3)
                                  for k in ("walkMs","startToWalkMs","startToEndMs","treeMs","machineCpuPercent")}
        if name != "electron":
            report["summary"][name]["nodeMs"]=median(r["cpuMs"]["node"] for r in rows)
    (args.out/"summary.json").write_text(json.dumps(report,indent=2)+"\n",encoding="utf8")


if __name__=="__main__":
    main()
