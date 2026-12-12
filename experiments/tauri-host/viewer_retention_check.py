"""Check the lifetime of the Tauri viewer's extra browser image references.

Run with the private --large-walk seed (12 files). GC is requested by CDP here
only, never during performance measurements. These are JS wrapper counts,
not measurements of the browser's decoded image cache.
"""
import argparse
from functools import partial
import json
from pathlib import Path
import time

from paired_page import page_session, wait_for
from paired_run import sample
from small_lifecycle import digest


WATCH = """(() => {
  const entries = [];
  const saved = window.Image;
  window.Image = new Proxy(saved, {construct(target, args, receiver) {
    const image = Reflect.construct(target, args, receiver);
    entries.push(new WeakRef(image));
    return image;
  }});
  window.viewRefs = () => {
    const images = entries.map(ref => ref.deref()).filter(i => i?.src?.includes('stamp='));
    return {created:entries.length, live:images.length,
            loaded:images.every(i=>i.complete && i.naturalWidth && !i.isConnected)};
  };
  window.endWatch = () => {window.Image=saved};
  return true;
})()"""


def check(port, mode, desktop, pid, run, *, scan=False):
    with page_session(port, mode) as (js, cdp):
        wait_for(lambda:js("""document.querySelector('.if-gallery-card img')?.naturalWidth"""), bool, "gallery")
        ids = js("window.imageFinder.invoke('files.query',{}).then(r=>r.items.map(i=>i.id))")
        assert len(ids) == len(set(ids)) == 12
        assert js(WATCH)
        current = -1
        def advance(index, created):
            nonlocal current
            if current < 0:
                js("document.querySelector('.if-card-image-button').dispatchEvent(new MouseEvent('dblclick',{bubbles:true}))")
            elif current > index:
                js("""document.querySelector('.if-viewer button[aria-label="上一张"]').click()""")
            else:
                js("""document.querySelector('.if-viewer button[aria-label="下一张"]').click()""")
            current = index
            wait_for(lambda:js("""(() => {
              const n = document.querySelector('.if-viewer-image-area img');
              if(!n?.complete || !n.naturalWidth) return null;
              const u=new URL(n.currentSrc);
              return u.searchParams.has("stamp") ? u.pathname.split("/").pop() : null;
            })()"""),lambda v: v == ids[index], "new viewer ID")
            wait_for(lambda:js("viewRefs()"), lambda v:v["created"]>=created and v["loaded"], "detached copies")
        def collect():
            cdp("HeapProfiler.collectGarbage",{})
            return js("viewRefs()")
        rows = []
        for n in range(7):
            advance(n,min(n+1,4))
            refs=collect()
            assert refs["created"]==min(n+1,4)
            if n<4:
                assert 1<=refs["live"]<=4
            else:
                assert not refs["live"]
            rows.append(refs["live"])
        reverse = []
        if scan:
            for index in [7,8,9,10,11,*range(10,-1,-1),1,0]:
                advance(index,4)
                refs = collect()
                assert refs["created"] == 4 and refs["live"] == 0
                reverse.append(refs["live"])
            advance(1,5)
        else:
            advance(5,5)
        assert collect()["live"]==1
        time.sleep(5.25)
        expired=wait_for(collect,lambda v:not v["live"],"idle release",timeout=3)
        assert js("!!document.querySelector('.if-viewer-image-area img')?.naturalWidth")
        advance(2 if scan else 6,6)
        assert collect()["live"]==1
        js("document.querySelector('.if-viewer-exit').click()")
        wait_for(lambda:js("!document.querySelector('.if-viewer')"),bool,"viewer closed")
        start=time.perf_counter()
        closed=wait_for(collect,lambda v:not v["live"],"close release",timeout=3)
        assert time.perf_counter()-start < 4
        js("endWatch()")
        recovery = {"scanLive":reverse,"liveInLoop":1} if scan else {"liveAfterReversal":1}
        return {"liveAfterEachOpen":rows,**recovery,"liveAfterIdle":expired["live"],
                "idleSeconds":5.25,"liveAfterExit":closed["live"],"created":closed["created"]}


def main():
    parser=argparse.ArgumentParser(description=__doc__)
    for key in ("tauri","seed","out"):
        parser.add_argument("--"+key, required=True,type=lambda p:Path(p).resolve())
    parser.add_argument("--scan",action="store_true",help="Expect retention to stay off during a full reverse scan.")
    args=parser.parse_args()
    args.out.mkdir(parents=True,exist_ok=False)
    info=sample("tauri",args.tauri,args.seed,args.out/"run",scenario=partial(check,scan=args.scan),
                expected_files=12,foreground_timing=True)
    info.pop("closed_ms")
    info["sha256"]=digest(args.tauri)
    (args.out/"summary.json").write_text(json.dumps(info,indent=2)+"\n",encoding="utf8")
    print(info)


if __name__ == "__main__":
    main()
