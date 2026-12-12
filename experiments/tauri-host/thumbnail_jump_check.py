"""Jump immediately on mounting the 120-image seed.mjs --scroll gallery.

Each run uses a new Tauri profile and a private Windows desktop. Supply extracted
host EXEs, a synthetic seed and a new output directory. Omit --candidate for a smoke run.
"""
import argparse
import base64
from contextlib import contextmanager
import io
import json
from pathlib import Path
from statistics import median
from urllib.parse import parse_qs, unquote, urlsplit
import urllib.request

from PIL import Image, ImageStat
import psutil
from websockets.sync.client import connect

from paired_page import wait_for
from paired_run import sample
from small_lifecycle import digest
from thumbnail_scroll_check import fixture


# Install before the catalog arrives. Never wait for the initial thumbnails or
# change loading priority. Only call decode() after natural loading has finished.
INSTALL = r"""
performance.setResourceTimingBufferSize(2048);
window.thumbErrors = 0;
document.addEventListener('error', e => {
  if(e.target instanceof HTMLImageElement && e.target.src.includes('variant=thumbnail'))
    window.thumbErrors++;
}, true);
window.jump = async fraction => {
  const canvas = await new Promise(resolve => {
    const check = () => {
      const c = document.querySelector('.if-gallery-scroll .if-virtual-canvas[data-loaded="120"]');
      if(c?.querySelector('.if-gallery-card img')) {
        watch.disconnect();
        resolve(c);
      }
    };
    const watch = new MutationObserver(check);
    watch.observe(document,{childList:true,subtree:true,attributes:true,attributeFilter:['data-loaded']});
    check();
  });
  const view = canvas.closest('.if-gallery-scroll');
  const frame = () => new Promise(requestAnimationFrame);
  const target = () => Math.round((view.scrollHeight - view.clientHeight) * fraction);
  const images = [...canvas.querySelectorAll('.if-gallery-card img')];
  const ready = images.filter(i=>i.complete && i.naturalWidth).length;
  const initial = visible();
  const visibleReady = initial.filter(({img})=>img.complete && img.naturalWidth).length;
  const started = performance.now();
  view.scrollTop = target();
  function visible() {
    const bounds = view.getBoundingClientRect();
    const rows = [];
    for(const card of canvas.querySelectorAll('.if-gallery-card')) {
      const button = card.querySelector('.if-card-image-button');
      const b = button.getBoundingClientRect();
      const l=Math.ceil(Math.max(b.left,bounds.left)), t=Math.ceil(Math.max(b.top,bounds.top));
      const r=Math.floor(Math.min(b.right,bounds.right)), d=Math.floor(Math.min(b.bottom,bounds.bottom));
      if(l>=r || t>=d) continue;
      const img=button.querySelector('img');
      if(!img || button.querySelector('.if-placeholder')) throw Error('Missing visible thumbnail');
      rows.push({id:card.dataset.fileId,img,box:[l,t,r,d]});
    }
    return rows;
  }
  while(performance.now()-started < 8000) {
    await frame();
    if(view.scrollHeight<=view.clientHeight) throw Error('Expected scrollable gallery');
    if(Math.abs(view.scrollTop-target())>1) { view.scrollTop=target(); continue; }
    const rows = visible();
    if(!rows.length || rows.some(x=>!x.img.complete)) continue;
    if(rows.some(x=>!x.img.naturalWidth)) throw Error('Broken image');
    await Promise.all(rows.map(x=>x.img.decode()));
    const decoded=performance.now();
    await frame();
    await frame();
    const current=visible();
    if(Math.abs(view.scrollTop-target())>1 || rows.length!==current.length ||
       current.some((x,i)=>x.img!==rows[i].img || x.id!==rows[i].id)) continue;
    const framed=performance.now();
    const checks=current.map(({id,img,box})=>{
      const url=new URL(img.currentSrc);
      if(!img.isConnected || !img.complete || !img.naturalWidth ||
          decodeURIComponent(url.pathname.split('/').pop())!==id ||
          url.searchParams.get('variant')!=='thumbnail') throw Error('Stale image');
      return [id,url.searchParams.get('v'),img.naturalWidth,img.naturalHeight,box];
    });
    return {mounted:images.length,ready,started,origin:performance.timeOrigin,
            initial:initial.length,visibleReady,
            decodeMs:decoded-started,frameMs:framed-started,top:view.scrollTop,checks};
  }
  throw Error('No stable decoded viewport');
};
"""


@contextmanager
def monitored_page(port, requests, expected):
    # paired_page.page_session consumes unsolicited notifications. This variant
    # retains only sanitized thumbnail request outcomes, never the media URL.
    http = urllib.request.build_opener(urllib.request.ProxyHandler({}))

    def target():
        try:
            with http.open(f"http://127.0.0.1:{port}/json/list", timeout=0.2) as reply:
                for page in json.load(reply):
                    if page["type"] == "page" and urlsplit(page["url"]).hostname == "tauri.localhost":
                        return page["webSocketDebuggerUrl"]
        except (OSError, ValueError):
            return None

    def record(event, params):
        token = params.get("requestId")
        if event == "Network.requestWillBeSent":
            url = urlsplit(params["request"]["url"])
            query = parse_qs(url.query)
            if query.get("variant") == ["thumbnail"]:
                key = unquote(url.path.rsplit("/", 1)[-1])
                assert key in expected and expected[key][0] in query["v"][0], "Invalid request"
                requests[token] = {"key":key, "result":"pending", "cache":False}
        elif token in requests:
            row = requests[token]
            if event == "Network.requestServedFromCache":
                row["cache"] = True
            elif event == "Network.responseReceived":
                reply = params["response"]
                row["status"] = reply["status"]
                row["cache"] |= reply.get("fromDiskCache", False)
            elif event == "Network.loadingFailed":
                row["result"] = "cancelled" if params.get("canceled") else "failed"
            elif event == "Network.loadingFinished":
                row["result"] = "finished" if row.get("status") == 200 else "failed"

    with connect(wait_for(target, bool, "Tauri page"), proxy=None, close_timeout=0.5, max_size=20_000_000) as ws:
        serial = 0

        def cdp(method, params=None):
            nonlocal serial
            serial += 1
            ws.send(json.dumps({"method":method, "id":serial, "params":params or {}}))
            while True:
                message = json.loads(ws.recv(12))
                if message.get("id") == serial:
                    if "error" in message:
                        raise RuntimeError(message["error"]["message"])
                    return message["result"]
                record(message.get("method"), message.get("params", {}))

        def js(code):
            params = {"expression":code, "returnByValue":True, "awaitPromise":True}
            try:
                reply = cdp("Runtime.evaluate", params)
            except RuntimeError as exc:
                # WebView2 can publish the target during the initial navigation.
                if not code.startswith(INSTALL) or requests or "Execution context was destroyed" not in str(exc):
                    raise
                reply = cdp("Runtime.evaluate", params)
            if "exceptionDetails" in reply:
                raise RuntimeError(reply["exceptionDetails"].get("exception", {}).get("description", "JS error"))
            return reply["result"]["value"]

        cdp("Network.enable")
        cdp("Emulation.setDeviceMetricsOverride",
            {"width":1600, "height":1000, "deviceScaleFactor":1, "mobile":False})
        yield js, cdp


def check_frame(cdp, checks, expected):
    # Each synthetic image has high-entropy pixels. Verify the center of every
    # clipped visible region on the composited surface, including partial rows.
    data = cdp("Page.captureScreenshot", {"format":"jpeg", "quality":85, "fromSurface":True})["data"]
    with Image.open(io.BytesIO(base64.b64decode(data))) as screen:
        assert screen.size == (1600,1000)
        seen = set()
        for key, version, width, height, (l,t,r,d) in checks:
            assert key in expected and key not in seen, "Unexpected visible ID"
            seen.add(key)
            thumb, size = expected[key]
            assert thumb in version and size == (width,height), "Wrong key or dimensions"
            x, y = (l+r)//2, (t+d)//2
            patch = screen.crop((max(l,x-28), max(t,y-20), min(r,x+28), min(d,y+20)))
            assert ImageStat.Stat(patch.convert("L")).stddev[0] > 5, f"Blank region {l,t,r,d}"
        assert seen
        return seen


def observe(expected, first, signatures):
    other = "bottom" if first == "middle" else "middle"
    fractions = {"top":0,"middle":0.5,"bottom":1}

    def scenario(port, mode, desktop, pid, run):
        created = psutil.Process(pid).create_time()*1000
        requests, steps = {}, []
        with monitored_page(port, requests, expected) as (js, cdp):
            for pos in (first, other, "top", other, first, "top"):
                row = js(("" if steps else INSTALL) + f"jump({fractions[pos]})")
                start = row.pop("origin") + row.pop("started") - created
                if not steps:
                    assert row["visibleReady"] < row["initial"], "Missed the initial load"
                    initial = {"mountedBeforeJump":row["mounted"], "readyBeforeJump":row["ready"],
                               "visibleBeforeJump":row["initial"], "visibleReadyBeforeJump":row["visibleReady"]}
                seen = check_frame(cdp, row.pop("checks"), expected)
                assert signatures.setdefault(pos,seen) == seen, "Viewport contents changed"
                steps.append({"position":pos, "visible":len(seen),
                              "launchToJumpMs":round(start,3), "launchToFrameMs":round(start+row["frameMs"],3),
                              "requests":len(requests), "decodeMs":round(row["decodeMs"],3),
                              "frameMs":round(row["frameMs"],3), "top":row["top"]})
            assert len({s["top"] for s in steps}) == 3, "Did not reach three distinct positions"

            def complete():
                js("true")  # drain notifications and allow any pending off-screen loads to finish
                return requests and all(r["result"]!="pending" for r in requests.values())

            wait_for(complete, bool, "thumbnail requests")
            timing = js("""(() => {
              const resources=performance.getEntriesByType('resource').filter(e=>e.name.includes('variant=thumbnail'));
              return {resources:resources.length, distinctResources:new Set(resources.map(r=>r.name)).size,
                      imageErrors:window.thumbErrors};
            })()""")
            values = list(requests.values())
            unique = len({r["key"] for r in values})
            totals = {state:sum(r["result"] == state for r in values)
                      for state in ("finished","cancelled","failed")}
            assert not totals["failed"] and not timing["imageErrors"], "Thumbnail errors"
            assert len(values) >= timing["resources"], "CDP attached late"
            return {"first":first, **initial,
                    "firstFrameMs":steps[0]["frameMs"], "firstDecodeMs":steps[0]["decodeMs"],
                    "launchToFirstDecodeMs":round(steps[0]["launchToJumpMs"]+steps[0]["decodeMs"],3),
                    "launchToFirstFrameMs":steps[0]["launchToFrameMs"], "steps":steps,
                    "requests":len(values), "unique":unique, "repeated":len(values)-unique,
                    "cacheSignals":sum(r["cache"] for r in values), **timing, **totals}
    return scenario


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    for key in ("baseline","candidate","seed","out"):
        parser.add_argument("--"+key, type=lambda v:Path(v).resolve(), required=key!="candidate")
    parser.add_argument("--pairs",type=int,default=4)
    args = parser.parse_args()
    if args.pairs < 1:
        parser.error("Expected at least one measured pair per starting position")
    args.out.mkdir(parents=True,exist_ok=False)
    expected, inputs = fixture(args.seed)
    hosts = {"baseline":args.baseline}
    if args.candidate:
        hosts["candidate"] = args.candidate
    report = {
        "method":"Rotate hosts per pair. Exclude pair 0. Fresh preindexed profile for each first jump. "
                 "Jump on gallery mount before all initial images load. Verify every clipped visible thumbnail's "
                 "ID, key, dimensions and decode. Frame times end after two further animation frames, before "
                 "compositor screenshot and blank checks. Later launch times include preceding checks. "
                 "CDP requests include cache hits and cancellations. Resource Timing counted separately. "
                 "Neither measures wire transfers. CPU percent is system-wide over the sample.",
        "inputs":inputs, "hosts":{name:digest(path) for name,path in hosts.items()},
        "runs":[], "summary":{}}
    signatures = {}
    for pair in range(args.pairs+1):
        for first in ("middle","bottom"):
            for name in (hosts if pair%2 else reversed(hosts)):
                psutil.cpu_percent()
                info = sample("tauri", hosts[name], args.seed, args.out/f"{pair}-{first}-{name}",
                              scenario=observe(expected, first, signatures), expected_files=120, foreground_timing=True)
                info.pop("closed_ms")
                info.update(pair=pair,host=name,machineCpuPercent=psutil.cpu_percent())
                report["runs"].append(info)
                print(pair,first,name,info["firstFrameMs"],info["launchToFirstFrameMs"],
                      info["requests"],info["cancelled"],info["machineCpuPercent"],flush=True)
                with (args.out/"samples.jsonl").open("a",encoding="utf8") as out:
                    print(json.dumps(info),file=out)
    fields = ("firstDecodeMs","firstFrameMs","launchToFirstDecodeMs","launchToFirstFrameMs","requests","unique","repeated",
              "cancelled","cacheSignals","resources","machineCpuPercent")
    for name in hosts:
        report["summary"][name] = {}
        for first in ("middle","bottom"):
            rows = [r for r in report["runs"] if r["pair"] and r["host"]==name and r["first"]==first]
            report["summary"][name][first] = {k:round(median(r[k] for r in rows),3) for k in fields}
    (args.out/"summary.json").write_text(json.dumps(report,indent=2)+"\n",encoding="utf8")


if __name__ == "__main__":
    main()
