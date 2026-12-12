"""Measure a real favorite/undo click after shallow and deep gallery pagination on private desktops."""
import argparse
import json
from pathlib import Path
import shutil
import sqlite3
import statistics

from catalog_page_check import seed_catalog
from paired_page import page_session, wait_for
from paired_run import sample


BOOTSTRAP = """
window.deep = {
  grid: () => document.querySelector('.if-virtual-canvas'),
  scroll: () => document.querySelector('.if-gallery-scroll'),
  card: () => document.querySelector('.if-gallery-card[data-file-id="probe-29995"]'),
  favorite: () => deep.card()?.querySelector('.if-card-favorite'),
  undo: () => [...document.querySelectorAll('.if-toast button')].find(b=>b.textContent.trim()==='撤销'),
  snap: () => {
    const grid = deep.grid(), scroll = deep.scroll(), focus = document.activeElement;
    const seen = [...grid.querySelectorAll('.if-gallery-card')].filter(el=>{
      const a=el.getBoundingClientRect(), b=scroll.getBoundingClientRect();
      return a.bottom>b.top && a.top<b.bottom;
    }).map(el=>el.dataset.fileId);
    return {total:+grid.dataset.total, loaded:+grid.dataset.loaded, top:scroll.scrollTop, seen,
            focus:focus?.getAttribute('aria-label') || focus?.tagName,
            selected:grid.querySelectorAll('[aria-pressed=true]').length};
  },
  arm: (favorite) => {
    const button=favorite ? deep.favorite() : deep.undo(), rect=button.getBoundingClientRect();
    const x=rect.x+rect.width/2, y=rect.y+rect.height/2;
    if(!button.contains(document.elementFromPoint(x,y))) throw Error('Button is not visible');
    deep.result=null;
    button.addEventListener('click', event=>{
      if(!event.isTrusted) throw Error('Expected native browser click');
      const start=performance.now(), marks={};
      const check=()=>{
        const now=performance.now()-start, toast=document.querySelector('.if-toast > span:not(.if-icon)')?.textContent;
        if(marks.icon===undefined && deep.favorite()?.classList.contains('active')===favorite) marks.icon=now;
        if(marks.toast===undefined && toast===(favorite ? '已为 1 张图片保存收藏状态' : '已撤销整理操作')) marks.toast=now;
        if(marks.icon!==undefined && marks.toast!==undefined) {
          observer.disconnect();
          requestAnimationFrame(()=>requestAnimationFrame(()=>{marks.frames=performance.now()-start;deep.result=marks;}));
        }
      };
      const observer=new MutationObserver(check);
      observer.observe(document.body,{subtree:true,attributes:true,childList:true,characterData:true});
      check();
    },{capture:true,once:true});
    return [x,y];
  },
  more: async (depth) => {
    // The product footer dispatches the real pagination request for each page.
    const started = performance.now();
    while(+deep.grid().dataset.loaded < depth) {
      const before=+deep.grid().dataset.loaded;
      await new Promise((ok,fail)=>{
        const observer=new MutationObserver(()=>{
          if(+deep.grid().dataset.loaded===before+120 && document.querySelector('.if-gallery-end button')) {
            clearTimeout(timer);observer.disconnect();ok();
          }
        });
        const timer=setTimeout(()=>{observer.disconnect();fail(Error('Page did not append'));},10000);
        observer.observe(deep.grid().parentElement.parentElement,{subtree:true,attributes:true,childList:true});
        document.querySelector('.if-gallery-end button').click();
      });
    }
    const pageMs = performance.now() - started;
    if(depth>120){
      const scroll=deep.scroll();
      scroll.scrollTop=Math.max(0,scroll.scrollHeight-scroll.clientHeight-2200);
      await new Promise(r=>requestAnimationFrame(()=>requestAnimationFrame(r)));
      if(!scroll.scrollTop||deep.card()) throw Error('Deep viewport did not advance');
      scroll.scrollTop=0;
    }
    return pageMs;
  }
};true"""

# Separate untimed diagnostic. Observe the normal renderer client's cleaned query payload and reply.
# JSON bytes are computed after the click completes. Electron transports structured clones.
OBSERVE = """
const baseEntries=Object.entries, baseCatch=Promise.prototype.catch;
Object.entries=function(value){
  if(deep.capture && value?.filter && typeof value.sort==='string' && Number.isInteger(value.offset))
    deep.capture.requests.push([value.offset,value.limit]);
  return baseEntries(value);
};
Promise.prototype.catch=function(handler){
  const promise=baseCatch.call(this,handler), sample=deep.capture;
  if(sample) promise.then(r=>{
    if(r?.total===30000 && Array.isArray(r.items) && r.items[0]?.relativePath && !sample.seen.has(r)){
      sample.seen.add(r);sample.results.push(r);
    }
  },()=>{});
  return promise;
};
deep.startCapture=()=>{deep.capture={requests:[],results:[],seen:new WeakSet()};return true;};
deep.endCapture=()=>{
  const probe=deep.capture;deep.capture=null;
  return {requests:probe.requests,replies:probe.results.map(r=>[
    r.items.length, new TextEncoder().encode(JSON.stringify(r)).length, r.items[0].id, r.items.at(-1).id])};
};true"""


def inspect(args, depth):
    def scenario(port, mode, desktop, pid, run):
        with page_session(port, mode) as (js, cdp), sqlite3.connect(
                (run/"catalog/catalog.sqlite").as_uri()+"?mode=ro", uri=True) as db:
            cdp("Emulation.setDeviceMetricsOverride", {"width":1184,"height":761,"deviceScaleFactor":1,"mobile":False})
            wait_for(lambda: js("document.querySelector('.if-virtual-canvas')?.dataset.total"), lambda v:v=="30000", "initial gallery")
            js(BOOTSTRAP)
            js(f"deep.more({depth}).then(ms=>{{deep.pageMs=ms;deep.ready=true;}},e=>deep.ready=String(e));true")
            ready=wait_for(lambda: js("deep.ready"), bool, "product pagination", timeout=120)
            assert ready is True, ready
            wait_for(lambda: js("!!deep.favorite() && deep.scroll().scrollTop===0 && deep.card().querySelector('img')?.naturalWidth>0"),bool,"same visible card")
            before=js("deep.snap()")
            assert before["top"]==0 and before["loaded"]==depth and before["seen"][0]=="probe-29995"
            def stored():
                return db.execute("SELECT count(*),sum(favorite),max(CASE WHEN id='probe-29995' THEN favorite END) FROM files").fetchone()
            count, favorites, value=stored()
            assert count==30000 and value==0
            rows=[]
            for iteration in range(args.repeats+2):  # One warmup and a separate diagnostic.
                diagnostic=iteration==args.repeats+1
                if diagnostic: js(OBSERVE)
                for favorite in (True,False):
                    if diagnostic: js("deep.startCapture()")
                    x,y=js(f"deep.arm({json.dumps(favorite)})")
                    cdp("Input.dispatchMouseEvent", {"type":"mouseMoved","x":x,"y":y})
                    for kind,buttons in (("mousePressed",1),("mouseReleased",0)):
                        cdp("Input.dispatchMouseEvent", {"type":kind,"x":x,"y":y,"button":"left","buttons":buttons,"clickCount":1})
                    marks=wait_for(lambda: js("deep.result"),bool,"favorite state and completion",timeout=20)
                    wire=js("deep.endCapture()") if diagnostic else None
                    if wire:
                        received=sorted((29995-int(first.split("-")[1]),count)
                                        for count,_bytes,first,_last in wire["replies"])
                        assert received==sorted(map(tuple,wire["requests"])), wire
                    after=js("deep.snap()")
                    assert all(after[k]==before[k] for k in ("total","loaded","top","seen","selected")),after
                    assert stored()==(count,favorites+int(favorite),int(favorite))
                    rows.append(dict(action="favorite" if favorite else "undo",iteration=iteration,
                                     kind="diagnostic" if diagnostic else "measured" if iteration else "warmup",
                                     ms=marks,focus=after["focus"],**({"ipc":wire} if diagnostic else {})))
            return dict(screen=before,samples=rows, paginationMs=js("deep.pageMs"))
    return scenario


def main():
    parser=argparse.ArgumentParser(description=__doc__)
    def absolute(value):
        return Path(value).resolve()
    for key in ("seed","out","tauri"):
        parser.add_argument("--"+key, type=absolute, required=True)
    baseline = parser.add_mutually_exclusive_group(required=True)
    baseline.add_argument("--electron", type=absolute)
    baseline.add_argument("--baseline-tauri", type=absolute)
    parser.add_argument("--depth",type=int,default=12000)
    parser.add_argument("--rounds",type=int,default=2)
    parser.add_argument("--repeats",type=int,default=3)
    args=parser.parse_args()
    assert 120<args.depth<29996 and args.depth%120==0 and args.repeats>0 and args.rounds>0
    args.out.mkdir()
    template=args.out/"template"
    seed_catalog(args.seed,template)
    with sqlite3.connect(template/"catalog/catalog.sqlite") as db:
        db.execute("UPDATE files SET favorite=0 WHERE id='probe-29995'")
    results=[]
    previous = "electron" if args.electron else "baseline_tauri"
    treatments=[(previous,120),("tauri",args.depth),("tauri",120),(previous,args.depth)]
    for round_id in range(args.rounds):
        for mode,depth in (reversed(treatments) if round_id%2 else treatments):
            directory=args.out/f"{round_id}-{mode}-{depth}"
            shutil.copytree(template,directory)
            result=sample("electron" if mode=="electron" else "tauri",getattr(args,mode),args.seed,directory,scenario=inspect(args,depth),
                          resume_test_profile=True,foreground_timing=True)
            result.update(host=mode,depth=depth,round=round_id)
            results.append(result)
            with (args.out/"raw.jsonl").open("a",encoding="utf8") as out:
                print(json.dumps(result,ensure_ascii=False),file=out)
            print(round_id,mode,depth,[round(r["ms"]["toast"],1) for r in result["samples"] if r["kind"]=="measured"],flush=True)
    summaries=[]
    for host,depth in treatments:
        runs=[r for r in results if r["host"]==host and r["depth"]==depth]
        for action in ("favorite","undo"):
            rows=[x for r in runs for x in r["samples"] if x["action"]==action]
            times=[x["ms"] for x in rows if x["kind"]=="measured"]
            ipc=[x["ipc"] for x in rows if x["kind"]=="diagnostic"]
            summaries.append(dict(host=host,depth=depth,action=action,n=len(times),
              median_ms={k:round(statistics.median(t[k] for t in times),3) for k in times[0]},
              requestCounts=[len(x["requests"]) for x in ipc],replyCounts=[len(x["replies"]) for x in ipc],
              replyRows=[sum(p[0] for p in x["replies"]) for x in ipc],
              replyJsonBytes=[sum(p[1] for p in x["replies"]) for x in ipc]))
    (args.out/"summary.json").write_text(json.dumps(summaries,indent=2)+"\n",encoding="utf8")


if __name__=="__main__":
    main()
