"""Check viewer artwork queries on extracted Tauri builds and a private seed.

Use --seed with the ordinary four-file seed.mjs fixture. Each host receives a
clone containing two files of one artwork, one of another, and one unbound file.
The test delays an actual service reply to check navigation under reordered IPC.
"""
import argparse
import base64
import hashlib
import io
import json
import sqlite3
from pathlib import Path

from PIL import Image, ImageChops
from paired_page import page_session, wait_for
from paired_run import clone_seed, sample


RECORD = """(() => {
    const previous = window.fetch.bind(window);
    const probe = window.viewerProbe = {calls: [], arm: null, ready: false, released: false};
    window.fetch = function(url, init) {
        const result = previous(url, init);
        if (String(url) !== 'http://ipc.localhost/dispatch' || !init?.body) return result;
        let data;
        try { data = JSON.parse(typeof init.body === 'string' ? init.body : new TextDecoder().decode(init.body)); }
        catch { return result; }
        const id = data.method === 'files.query' && data.payload?.filter?.artworkIds?.[0];
        if (!id) return result;
        probe.calls.push(id);
        if (probe.arm !== id) return result;
        probe.arm = null;
        const gate = new Promise(resolve => {probe.release = resolve});
        return result.then(async response => {
            probe.ready = true;
            await gate;
            probe.released = true;
            return response;
        });
    };
})()"""

VIEW = """(() => {
    const img = document.querySelector('.if-viewer-image-area img');
    if (!img?.complete || !img.naturalWidth) return null;
    const id = node => new URL(node.src).pathname.split('/').at(-1);
    const buttons = [...document.querySelectorAll('.if-viewer-strip button')];
    if (buttons.some(b => !b.querySelector('img')?.naturalWidth)) return null;
    const ids = items => items.map(b => id(b.querySelector('img')));
    return {id: id(img), strip: ids(buttons), active: ids(buttons.filter(b => b.classList.contains('active'))),
            title: document.querySelector('.if-viewer-title').innerText};
})()"""


def prepare(seed, run):
    run.mkdir()
    clone_seed(seed, run)
    with sqlite3.connect(run / "catalog/catalog.sqlite") as db:
        pairs = db.execute("SELECT id,artwork_id FROM files ORDER BY relative_path").fetchall()
        assert len(pairs) == 4 and len({g for _, g in pairs if g}) >= 3
        db.execute("UPDATE files SET artwork_id=?,page=1 WHERE id=?", (pairs[0][1], pairs[1][0]))
        db.execute("UPDATE files SET artwork_id=NULL,page=NULL WHERE id=?", (pairs[3][0],))


def scenario(check_queries):
    def measure(port, mode, desktop, pid, run):
        with page_session(port, mode) as (js, cdp):
            wait_for(lambda: js("!!document.querySelector('.if-card-image-button')"), bool, "initial gallery")
            cdp("Emulation.setDeviceMetricsOverride", {"width": 1184, "height": 761, "deviceScaleFactor": 1, "mobile": False})
            ids = wait_for(lambda: js("[...document.querySelectorAll('.if-gallery-card')].map(n=>n.dataset.fileId)"),
                           lambda v: len(v) == 4, "four gallery cards")
            with sqlite3.connect((run / "catalog/catalog.sqlite").as_uri() + "?mode=ro", uri=True) as db:
                artworks = dict(db.execute("SELECT id,artwork_id FROM files"))
            expected = {}
            for artwork in set(artworks.values()) - {None}:
                expected[artwork] = js("imageFinder.invoke('files.query'," + json.dumps({
                    "filter": {"artworkIds": [artwork]}, "sort": "name", "limit": 500,
                }) + ").then(p=>p.items.map(f=>f.id))")
            js(RECORD)

            def flip(action, index):
                if action == "open":
                    js(f"document.querySelectorAll('.if-card-image-button')[{index}].dispatchEvent(new MouseEvent('dblclick',{{bubbles:true}}));true")
                else:
                    selector = '.if-viewer button[aria-label="' + action + '"]'
                    js("document.querySelector(" + json.dumps(selector) + ").click();true")

            def settled(index):
                fid = ids[index]
                strip = expected.get(artworks[fid], [])
                if len(strip) < 2:
                    strip = []
                return wait_for(lambda: js(VIEW),
                                lambda row: row and row["id"] == fid and row["strip"] == strip
                                and row["active"] == ([fid] if strip else []), "ordered strip and active original")

            def frame():
                js("new Promise(r=>requestAnimationFrame(()=>requestAnimationFrame(r)))")

            states = []
            for i, position in enumerate((0, 1, 2, 3, 2, 1, 0)):
                before = js("viewerProbe.calls.length")
                flip("open" if not i else "下一张" if i < 4 else "上一张", position)
                state = settled(position)
                frame()
                calls = js(f"viewerProbe.calls.slice({before})")
                if check_queries:
                    assert all(group == artworks[ids[position]] for group in calls), (state, calls)
                box = js("""(() => {
                    const el = document.querySelector('.if-viewer-strip') || document.querySelector('.if-viewer-image-area img');
                    const r = el.getBoundingClientRect();
                    return {x:r.x, y:r.y, width:r.width, height:r.height, scale:1};
                })()""")
                png = base64.b64decode(cdp("Page.captureScreenshot", {"format": "png", "clip": box})["data"])
                with Image.open(io.BytesIO(png)) as image:
                    rgb = image.convert("RGB")
                    rgb.save(run / f"step-{i}.png")
                    state["pixel_sha256"] = hashlib.sha256(rgb.tobytes()).hexdigest()
                states.append({**state, "queries": calls})
            js("document.querySelector('.if-viewer-exit').click();true")
            wait_for(lambda: js("!document.querySelector('.if-viewer')"), bool, "viewer closed")
            query_count = sum(len(s["queries"]) for s in states)
            assert query_count == js("viewerProbe.calls.length")

            group = next(g for g, members in expected.items() if len(members) == 2)
            start = next(i for i, fid in enumerate(ids) if artworks[fid] == group)
            target = next(i for i, fid in enumerate(ids) if artworks[fid] is None)
            js(f"viewerProbe.arm={json.dumps(group)}")
            flip("open", start)
            wait_for(lambda: js("viewerProbe.ready"), bool, "delayed artwork reply")
            direction = 1 if target > start else -1
            for i in range(start + direction, target + direction, direction):
                flip("下一张" if direction == 1 else "上一张", i)
                wait_for(lambda: js(VIEW), lambda v: v and v["id"] == ids[i], "navigate while old artwork reply waits")
            js("viewerProbe.release();true")
            wait_for(lambda: js("viewerProbe.released"), bool, "out-of-order reply delivered")
            frame()
            race = settled(target)
            assert not race["strip"]
            return {"states": states, "query_count": query_count, "late_reply": race,
                    "cases": {"artworks": artworks, "expected_sorted_ids": expected}}
    return measure


def compare(out, rows):
    diffs = []
    for i, (base, candidate) in enumerate(zip(rows[0]["states"], rows[1]["states"])):
        for key in ("id", "title", "strip", "active"):
            assert base[key] == candidate[key], (key, base, candidate)
        with Image.open(out / "baseline" / f"step-{i}.png") as a, Image.open(out / "candidate" / f"step-{i}.png") as b:
            assert a.size == b.size
            diff = ImageChops.difference(a, b)
            red, green, blue = diff.split()
            max_diff = ImageChops.lighter(ImageChops.lighter(red, green), blue)
            diffs.append({"changed_pixels": a.width * a.height - max_diff.histogram()[0],
                          "max_channel_delta": max(hi for _, hi in diff.getextrema())})
    return diffs


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    for name in ("baseline", "candidate", "seed", "out"):
        parser.add_argument("--" + name, type=lambda v: Path(v).resolve(), required=True)
    args = parser.parse_args()
    args.out.mkdir(parents=True, exist_ok=False)
    rows = []
    for name in ("baseline", "candidate"):
        run = args.out / name
        prepare(args.seed, run)
        rows.append(sample("tauri", getattr(args, name), args.seed, run, resume_test_profile=True,
                           scenario=scenario(name == "candidate"), foreground_timing=True))
    diffs = compare(args.out, rows)
    (args.out / "evidence.json").write_text(json.dumps({"runs": rows, "screenshots": diffs}, indent=2), encoding="utf8")


if __name__ == "__main__":
    main()
