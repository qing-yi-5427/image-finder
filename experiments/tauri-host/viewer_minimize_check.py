"""Private Windows viewer minimization test. No script GC or memory trimming.

Each launch walks the --large-walk gallery, then minimizes the actual host
with either a 100% original or the gallery open. Take snapshots while hidden.
After restoring, verify the same image, the pixels and navigation.
"""
import argparse
import base64
from contextlib import contextmanager
from functools import partial
import io
import json
from pathlib import Path
import time

import psutil
from PIL import Image, ImageChops, ImageStat
import win32con
import win32gui

from desktop_check import main_window
from large_gallery import memory, scenario
from paired_page import page_session, wait_for
from paired_run import sample
from small_lifecycle import digest
from viewer_frame_check import capture


def check(port, mode, desktop, pid, run, *, idle, quick, gallery, settle, observed):
    root=psutil.Process(pid)
    roles, cpu = {}, {}
    counters=[]
    started=None
    def snapshot(label):
        data=memory(root,roles,cpu)
        counters.append({"stage":label,"ms":None if started is None else round(1000*(time.perf_counter()-started),2),
                         "private":data["private"],"rss":data["working_set"],
                         "roles":data["groups"],"cpuMs":data["cpu_ms"]})

    with page_session(port,mode) as (js,cdp):
        wait_for(lambda:js("!!document.querySelector('.if-gallery-card img')?.naturalWidth"),bool,"gallery")
        hwnd=main_window(desktop,pid)
        view=js("[innerWidth,innerHeight,devicePixelRatio,visualViewport.scale]")
        ratio=view[2]
        assert not win32gui.IsIconic(hwnd)
        @contextmanager
        def current_session(port,mode):
            yield js,cdp

        def visible(js,cdp,file,begin):
            return capture(js,cdp,file,begin,pixel_ratio=ratio)

        result=scenario(port,mode,desktop,pid,run,long_walk=True,viewport=None,
                        session=current_session,observe_frame=visible)
        assert result["stable_tree"] and len(result["steps"])==23
        first,second = result["images"][:2]
        def action(name,item):
            now=time.perf_counter()
            js(f"window.flipForTiming({json.dumps(name)},{json.dumps(item)},false)")
            return visible(js,cdp,item,now)

        def button(name):
            owner = ".if-window-controls" if gallery else ".if-viewer"
            js(f"document.querySelector('{owner} button[aria-label="+json.dumps(name)+"]').click();true")

        # The square PNG in this seed has a higher-contrast thumbnail than
        # the first JPEG after downsampling. Check its ID and visible crop.
        square = next(image for image in result["images"] if image["width"] == image["height"])
        def pixels():
            if gallery:
                region=js("""(async id=>{
                  await new Promise(r=>requestAnimationFrame(()=>requestAnimationFrame(r)));
                  const card=[...document.querySelectorAll('.if-gallery-card')].find(n=>n.dataset.fileId===id);
                  const n=card.querySelector('img'), box=n.getBoundingClientRect();
                  if (card.dataset.fileId!==id || !n?.complete || !n.naturalWidth || n.naturalWidth!==n.naturalHeight ||
                      box.width<96 || box.height<96 || box.top<0 || box.bottom>innerHeight)
                    throw Error('gallery state changed');
                  return [Math.round(box.x+box.width/2)-48,Math.round(box.y+box.height/2)-48];
                })("""+json.dumps(square["id"])+")")
                return crop_image(region,96)
            region=js("""(async id=>{
              await new Promise(r=>requestAnimationFrame(()=>requestAnimationFrame(r)));
              const n=document.querySelector('.if-viewer-image-area img');
              if (!n?.complete || !new URL(n.currentSrc).pathname.endsWith('/'+id))
                throw Error('viewer state changed');
              const box=n.getBoundingClientRect();
              return [Math.round(box.x+box.width/2)-64,Math.round(box.y+box.height/2)-64,
                      n.naturalWidth,n.naturalHeight,box.width,box.height];
            })("""+json.dumps(first["id"])+")")
            assert region[2:4]==[first["width"],first["height"]] and region[4:]==region[2:4], region
            return crop_image(region,128)

        def crop_image(region,edge):
            clip={"x":region[0],"y":region[1],"scale":1,"width":edge,"height":edge}
            data=cdp("Page.captureScreenshot",{"clip":clip,"format":"png","fromSurface":True})
            with Image.open(io.BytesIO(base64.b64decode(data["data"]))) as image:
                assert image.size==(round(edge*ratio),)*2
                crop=image.convert("RGB")
                assert ImageStat.Stat(crop.convert("L")).stddev[0]>2
                return crop

        def restored():
            win32gui.PostMessage(hwnd,win32con.WM_SYSCOMMAND,win32con.SC_RESTORE,0)
            wait_for(lambda:win32gui.IsIconic(hwnd),lambda x:not x,"window restore")

        if not gallery:
            action("open",first)
            button("100% 原始尺寸")
        prior=pixels()
        tree=set(root.children(recursive=True))
        snapshot("before")
        button("最小化窗口")
        wait_for(lambda:win32gui.IsIconic(hwnd),bool,"titlebar minimize")
        started=time.perf_counter()
        for delay in sorted({.5,min(5,idle),idle}):
            time.sleep(max(0,delay-(time.perf_counter()-started)))
            assert win32gui.IsIconic(hwnd)
            snapshot(f"idle{delay:g}")
        # Restore from the OS, not through a hidden page.
        t=time.perf_counter()
        restored()
        native=round(1000*(time.perf_counter()-t),2)
        current=pixels()
        latency=round(1000*(time.perf_counter()-t),2)
        delta=ImageChops.difference(prior,current)
        max_delta=max(v[1] for v in delta.getextrema())
        mad=max(ImageStat.Stat(delta).mean)
        assert mad<.5, (max_delta,mad)
        snapshot("restored")
        if gallery:
            flip=action("open",first)
        else:
            flip=action("下一张",second)
            action("上一张",first)
        snapshot("navigated")
        # Preserve completed timings if a later stress check fails. Keep them
        # separate from successful rows and avoid I/O during the measured run.
        observed.update(viewport=view,gallery=gallery,settle=settle,stage=counters,
                        nativeRestoreMs=native,confirmedMs=latency,nextMs=flip["frameMs"],
                        maxChannelDelta=max_delta,meanChannelDelta=round(mad,6))
        for i in range(quick):
            # IsIconic can change before the window finishes its transition.
            # This delay is only for the follow-up stress test, after timing.
            if settle:
                time.sleep(settle)
            win32gui.PostMessage(hwnd,win32con.WM_SYSCOMMAND,win32con.SC_MINIMIZE,0)
            wait_for(lambda:win32gui.IsIconic(hwnd),bool,"system minimize")
            if settle:
                time.sleep(settle)
            restored()
        final=visible(js,cdp,first,time.perf_counter())
        assert tree==set(root.children(recursive=True)) and not win32gui.IsIconic(hwnd)
        assert js("[innerWidth,innerHeight,devicePixelRatio,visualViewport.scale]")==view
        snapshot("final")
        js("document.querySelector('.if-viewer-exit').click();true")
        wait_for(lambda: js("!document.querySelector('.if-viewer')"),bool,"gallery return")
        return dict(observed,quick=quick,lastCaptures=final["captures"],stable=True)


def main():
    parser=argparse.ArgumentParser(description=__doc__)
    for name in ("baseline","candidate","seed","out"):
        parser.add_argument("--"+name,type=lambda p: Path(p).resolve(),required=name!="candidate")
    parser.add_argument("--idle",type=float,default=15)
    parser.add_argument("--quick",type=int,default=3)
    parser.add_argument("--settle",type=float,default=0,help="Seconds between follow-up OS commands, after timing.")
    parser.add_argument("--pairs",type=int,default=4)
    parser.add_argument("--foreground-timing",action="store_true")
    parser.add_argument("--gallery",action="store_true",help="Minimize the gallery and check its first thumbnail.")
    args=parser.parse_args()
    if args.idle<.5 or args.pairs<0 or args.quick<0 or args.settle<0:
        parser.error("Invalid idle time or test count")
    args.out.mkdir(parents=True,exist_ok=False)
    hosts={h:getattr(args,h) for h in ("baseline","candidate") if getattr(args,h)}
    for pair in range(args.pairs+1):
        for label in (hosts if pair%2==0 else reversed(hosts)):
            exe=hosts[label]
            psutil.cpu_percent()
            observed={}
            try:
                r=sample("tauri",exe,args.seed,args.out/f"{pair}-{label}",expected_files=12,
                         scenario=partial(check,idle=args.idle,quick=args.quick,gallery=args.gallery,
                                          settle=args.settle,observed=observed),
                         foreground_timing=args.foreground_timing)
            except Exception as error:
                if observed:
                    observed.update(pair=pair,host=label,sha256=digest(exe),error=type(error).__name__)
                    with (args.out/"incomplete.jsonl").open("a",encoding="utf8") as f:
                        print(json.dumps(observed),file=f)
                raise
            r.pop("closed_ms")
            r.update(pair=pair,host=label,machineCPU=psutil.cpu_percent(),sha256=digest(exe))
            with (args.out/"samples.jsonl").open("a",encoding="utf8") as f:
                print(json.dumps(r),file=f)
            print(pair,label,r["machineCPU"],r["confirmedMs"],r["nextMs"],
                  [(s["stage"],round(s["private"]/1e6),round(s["rss"]/1e6)) for s in r["stage"]],flush=True)


if __name__=="__main__":
    main()
