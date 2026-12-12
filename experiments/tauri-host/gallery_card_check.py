"""Compare dense gallery selection in two extracted Windows Tauri builds.

python -B gallery_card_check.py --baseline P12.exe --candidate P13.exe --out NEW_DIR
Each sample gets a fresh, private desktop and profile. No native drag or clipboard use.
"""
import argparse
from contextlib import closing
import json
import os
from pathlib import Path
import sqlite3
import statistics
import subprocess

import psutil

from idle_progress_check import process_state
from paired_page import page_session, wait_for
from paired_run import sample
from small_lifecycle import digest

COUNT = 240
STEPS = 96


def seed_catalog(exe, out):
    script = Path(__file__).resolve().parents[1] / "windows-shared-runtime/seed.mjs"
    seed = out / "seed"
    env = {k: v for k, v in os.environ.items() if not k.upper().startswith(("NODE_", "ELECTRON_", "IMAGE_FINDER_"))}
    subprocess.run([exe.parent / "backend/node.exe", script, seed, "--cards"], cwd=out, env=env, check=True)
    with closing(sqlite3.connect(seed / "catalog/catalog.sqlite")) as db, db:
        db.execute("UPDATE files SET favorite=0")
        assert db.execute("SELECT COUNT(*) FROM files WHERE thumbnail_key IS NOT NULL").fetchone() == (COUNT,)
    return seed


SETUP = r"""(() => {
  const grid = () => document.querySelector('.if-virtual-canvas');
  const cards = () => [...grid().querySelectorAll('.if-gallery-card')];
  const card = i => cards()[i];
  const button = i => card(i).querySelector('.if-card-image-button');
  const pressed = i => button(i).getAttribute('aria-pressed') === 'true';
  const favorite = i => card(i).querySelector('.if-card-favorite');
  const undo = () => [...document.querySelectorAll('.if-toast button')].find(b => b.textContent.trim() === '撤销');
  const ids = () => cards().map(c => c.dataset.fileId);
  const active = () => cards().flatMap((c, i) => c.classList.contains('selected') ? [i] : []);
  const frames = () => new Promise(r => requestAnimationFrame(() => requestAnimationFrame(() => r(true))));
  // One DOM click per browser task. Check a committed single selection before
  // posting the next task. Avoid waiting a whole frame per click.
  async function selectMany(count, diagnose) {
    const nodes = cards(), size = nodes.length;
    const clicks = nodes.slice(0, 8).map(c => c.querySelector('.if-card-image-button'));
    const visible = new Set(nodes.map(c => c.dataset.fileId));
    const encode = window.encodeURIComponent, counts = [];
    let calls = 0;
    // Art constructs a thumbnail URL by encoding the card ID once per render.
    // No viewer is open. This counter runs only outside the timed samples.
    if (diagnose) window.encodeURIComponent = value => {
      if (visible.has(value)) calls++;
      return encode(value);
    };
    const channel = new MessageChannel();
    const started = performance.now();
    try {
      for (let n = 0; n < count; n++) {
        const current = clicks[n % clicks.length], prior = clicks[(n+7) % clicks.length];
        if (prior.getAttribute('aria-pressed') !== 'true') throw Error('Wrong prior selection');
        calls = 0;
        current.click();
        await new Promise(ok => { channel.port1.onmessage = ok; channel.port2.postMessage(null); });
        if (current.getAttribute('aria-pressed') !== 'true' || prior.getAttribute('aria-pressed') !== 'false'
            || grid().querySelectorAll('.if-gallery-card.selected').length !== 1)
          throw Error('Missed a selection commit');
        if (diagnose) counts.push(calls);
      }
      if (+grid().dataset.rendered !== size || nodes.some(n=>!n.isConnected)) throw Error('Grid changed');
      return {elapsedMs:performance.now()-started, cards:size, counts};
    } finally {
      channel.port1.close(); channel.port2.close();
      if (diagnose) window.encodeURIComponent = encode;
    }
  }
  // Only synthetic dragstart is dispatched. Capture the IDs at serialization
  // and replace them with an invalid empty list before the transport. Answer
  // files.drag locally; all other invocations keep the real transport.
  function drag(i) {
    const stringify = JSON.stringify, send = window.fetch;
    let observed, intercepted = 0;
    JSON.stringify = function(value, ...args) {
      const data = value?.cmd === 'dispatch' ? value.payload : value;
      if (data?.method === 'files.drag') {
        observed = [...data.payload.fileIds];
        data.payload.fileIds = [];
      }
      return stringify(value, ...args);
    };
    window.fetch = function(url, init) {
      if (url === 'http://ipc.localhost/dispatch') {
        const data = JSON.parse(typeof init.body === 'string' ? init.body : new TextDecoder().decode(init.body));
        if (data.method === 'files.drag') {
          intercepted++;
          return Promise.resolve(new Response('null',{headers:{'Content-Type':'application/json','Tauri-Response':'ok'}}));
        }
      }
      return send.apply(this, arguments);
    };
    try {
      const event = new DragEvent('dragstart', {bubbles:true, cancelable:true});
      button(i).dispatchEvent(event);
      if (!event.defaultPrevented || event.isTrusted || intercepted !== 1 || !observed)
        throw Error('Expected one intercepted synthetic drag');
      return observed;
    } finally {
      window.fetch = send; JSON.stringify = stringify;
    }
  }
  window.testCards = {grid, cards, ids, active, button, pressed, favorite, undo, frames, selectMany, drag};
  return ids();
})()"""


def click(js, cdp, target, modifiers=0, right=False, double=False):
    x, y = js(f"""(() => {{
      const b = ({target}), rect = b.getBoundingClientRect();
      const x = rect.x + rect.width/2, y = rect.y + rect.height/2;
      if (!b.contains(document.elementFromPoint(x,y))) throw Error('Occluded button: '+b.outerHTML);
      return [x,y];
    }})()""")
    for count in range(1, 3 if double else 2):
        for event in ("mousePressed", "mouseReleased"):
            cdp("Input.dispatchMouseEvent", dict(type=event, x=x, y=y, modifiers=modifiers,
                button="right" if right else "left", clickCount=count,
                buttons=(2 if right else 1) if event == "mousePressed" else 0))


def exercise(js, cdp, ids, run):
    def selected(*indices):
        wait_for(lambda: js("testCards.active()"), lambda v: v == list(indices), "selected IDs")
        assert js("testCards.ids()") == ids
        assert all(js(f"testCards.pressed({i})") for i in indices)

    def choose(i, **options):
        click(js, cdp, f"testCards.button({i})", **options)

    def menu(index, *indices):
        choose(index, right=True)
        label = f"文件操作，已选 {len(indices)} 个文件"
        wait_for(lambda: js("document.querySelector('.if-file-menu')?.getAttribute('aria-label')"),
                 lambda value: value == label, "menu selection")
        js("document.querySelector('.if-file-menu').dispatchEvent(new KeyboardEvent('keydown',{key:'Escape',bubbles:true}))")
        wait_for(lambda: js("!document.querySelector('.if-file-menu')"), bool, "menu dismissed")
        selected(*indices)

    def favorites(*indices):
        wait_for(lambda: js("testCards.cards().flatMap((c,i)=>testCards.favorite(i).classList.contains('active')?[i]:[])"),
                 lambda state: state == list(indices), "favorite icons")
        with closing(sqlite3.connect((run / "catalog/catalog.sqlite").as_uri()+"?mode=ro", uri=True)) as db:
            assert {r[0] for r in db.execute("SELECT id FROM files WHERE favorite=1")} == {ids[i] for i in indices}

    def undo():
        wait_for(lambda: js("!!testCards.undo()"), bool, "undo available")
        click(js, cdp, "testCards.undo()")
        wait_for(lambda: js("document.querySelector('.if-toast')?.textContent.includes('已撤销整理操作')"), bool, "undo")
        favorites()
        click(js, cdp, """document.querySelector('[aria-label="关闭提示"]')""")

    choose(0)
    selected(0)
    choose(2, modifiers=2)  # Ctrl
    selected(0, 2)
    choose(5, modifiers=10)  # Ctrl+Shift keeps the noncontiguous first item
    group = (0, 2, 3, 4, 5)
    selected(*group)
    menu(0, *group)
    assert js("testCards.drag(0)") == [ids[i] for i in group]
    choose(4, modifiers=8)  # Shift reuses the anchor at index 2
    selected(2, 3, 4)
    click(js, cdp, """[...document.querySelectorAll('.if-batchbar button')].find(b=>b.textContent.trim()==='收藏')""")
    favorites(2, 3, 4)
    undo()
    selected(2, 3, 4)
    menu(6, 6)
    assert js("testCards.drag(1)") == [ids[1]]
    selected(1)
    choose(3, modifiers=2)
    selected(1, 3)
    choose(1, modifiers=2)
    selected(3)
    click(js, cdp, "testCards.favorite(3)")
    favorites(3)
    undo()
    selected(3)
    choose(3, double=True)
    for idx, direction in [(3, None), (4, "下一张"), (3, "上一张")]:
        if direction:
            click(js, cdp, f"""document.querySelector('.if-viewer [aria-label="{direction}"]')""")
        wait_for(lambda: js("""(() => {
            const img = document.querySelector('.if-viewer-image-area img');
            return img?.complete && img.naturalWidth && new URL(img.src).pathname.split('/').at(-1);
        })()"""), lambda path: path == ids[idx], "viewer original")
        selected(idx)
    click(js, cdp, "document.querySelector('.if-viewer-exit')")
    wait_for(lambda: js("!document.querySelector('.if-viewer')"), bool, "viewer dismissed")
    choose(7)
    selected(7)
    return {"ctrlShift": True, "menus": [5, 1], "interceptedDragSizes": [5, 1],
            "favoriteAndUndo": [3, 1], "viewer": [3, 4, 3]}


def scenario(port, mode, desktop, pid, run):
    with page_session(port, mode) as (js, cdp):
        cdp("Emulation.setDeviceMetricsOverride", {"width": 2304, "height": 1296, "deviceScaleFactor": 1, "mobile": False})
        wait_for(lambda: js("!!document.querySelector('.if-gallery-card')"), bool, "initial page")
        # These values are also available in the normal display menu.
        js("""localStorage.setItem('image-finder.thumb','140');
              localStorage.setItem('image-finder.layout','"grid"');true""")
        cdp("Page.reload", {})
        def ready():
            try:
                return js("""(() => {
                  const grid = document.querySelector('.if-virtual-canvas');
                  return grid && +grid.dataset.rendered >= 120 && +grid.dataset.loaded === 240 &&
                    [...grid.querySelectorAll('img')].every(n => n.complete && n.naturalWidth);
                })()""")
            except RuntimeError as error:
                if "Execution context was destroyed" not in str(error):
                    raise
        wait_for(ready, bool, "dense thumbnails", timeout=20)
        ids = js(SETUP)
        assert len(set(ids)) == len(ids) >= 120
        actions = exercise(js, cdp, ids, run)
        js("testCards.frames()")
        js("testCards.selectMany(24, false)")
        js("testCards.frames()")
        diagnostic = js("testCards.selectMany(16, true)")
        js("testCards.frames()")
        root = psutil.Process(pid)
        renderers = {p.pid for p in root.children(recursive=True)
                     if p.name().lower() == "msedgewebview2.exe" and "--type=renderer" in p.cmdline()}
        assert renderers
        cdp("Performance.enable", {})

        def metrics():
            return {x["name"]: x["value"] for x in cdp("Performance.getMetrics", {})["metrics"]}

        psutil.cpu_percent()
        start = process_state(root)
        before = metrics()
        timed = js(f"testCards.selectMany({STEPS}, false)")
        js("testCards.frames()")
        after = metrics()
        end = process_state(root)
        load = psutil.cpu_percent()
        assert start.keys() == end.keys() and renderers <= start.keys()
        assert js("testCards.active()") == [7] and js("testCards.ids()") == ids

        def cpu_ms(pids):
            return round(1000 * sum(end[k][2] - start[k][2] for k in pids), 3)

        return {"actions": actions, "cards": timed["cards"], "diagnostic": diagnostic["counts"], "machineCpuPct": load,
                "clickMs": round(timed["elapsedMs"], 3),
                "taskMs": round(1000 * (after["TaskDuration"] - before["TaskDuration"]), 3),
                "rendererCpuMs": cpu_ms(renderers), "treeCpuMs": cpu_ms(start),
                "rendererCycles": sum(end[k][1] - start[k][1] for k in renderers)}


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    for arg in ("baseline", "candidate", "out"):
        parser.add_argument("--" + arg, type=lambda v: Path(v).resolve(), required=True)
    parser.add_argument("--pairs", type=int, default=6)
    args = parser.parse_args()
    if args.pairs < 1:
        parser.error("Use a positive pair count")
    args.out.mkdir(parents=True, exist_ok=False)
    seed = seed_catalog(args.baseline, args.out)
    hosts = {"baseline": args.baseline, "candidate": args.candidate}
    rows = []
    for pair in range(args.pairs + 1):
        for host in (hosts if pair % 2 else reversed(hosts)):
            row = sample("tauri", hosts[host], seed, args.out / f"{pair}-{host}", scenario=scenario,
                         expected_files=COUNT, foreground_timing=True)
            row.pop("closed_ms")
            row.update(pair=pair, host=host)
            rows.append(row)
            print(pair, host, row["cards"], row["diagnostic"], row["taskMs"], row["rendererCpuMs"], flush=True)
            with (args.out / "samples.jsonl").open("a", encoding="utf8") as stream:
                print(json.dumps(row), file=stream)
    assert len({r["cards"] for r in rows}) == 1
    metrics = ("clickMs", "taskMs", "rendererCpuMs", "treeCpuMs", "rendererCycles")
    result = {"pairs": args.pairs, "clicksPerSample": STEPS, "files": COUNT,
              "viewport": [2304, 1296, 1], "layout": "grid", "thumbnailSize": 140,
              "sha256": {name: digest(exe) for name, exe in hosts.items()},
              "method": "Warmup pair 0 excluded. Alternate baseline/candidate order. After functional checks, "
                        "each run warms 24 selections. Diagnostic counts thumbnail URL constructions per click "
                        "over 16 separate clicks. Timed clicks use DOM click and one MessageChannel task per "
                        "committed selection; clickMs ends on the last check. CPU and CDP TaskDuration include "
                        "two final animation frames. CPU includes user and kernel time in stable processes. "
                        "No physical screen timings or native drag. File IDs are checked before and after "
                        "multi-select, right-click, synthetic drag, favorite/undo and gallery navigation.",
              "runs": rows, "summary": {}}
    for key in metrics:
        b, c = [[r[key] for r in rows if r["pair"] and r["host"] == name] for name in hosts]
        delta = [y-x for x,y in zip(b, c, strict=True)]
        result["summary"][key] = {"baseline": statistics.median(b), "candidate": statistics.median(c),
                                  "pairedDelta": round(statistics.median(delta), 3), "lower": sum(d < 0 for d in delta)}
    (args.out / "result.json").write_text(json.dumps(result, indent=2)+"\n", encoding="utf8")


if __name__ == "__main__":
    main()
