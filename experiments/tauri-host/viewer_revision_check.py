"""Exercise original versioning on a private desktop with a seed.mjs --large fixture.

Pass --tauri EXE --seed SEED --out NEW_DIRECTORY. Only the new run's catalog and
originals are changed. No real input, network access beyond loopback or clipboard.
"""
import argparse
import base64
from contextlib import closing
import io
import json
import os
from pathlib import Path
import re
import shutil
import sqlite3
import struct
from urllib.parse import urlsplit
import zlib

from PIL import Image, ImageStat

from media_check import digest, exclusive_identity, response
from paired_page import page_session, wait_for
from paired_run import clone_seed, sample


COLOR = (16, 204, 60)


def private_copy(seed, run):
    run.mkdir()
    clone_seed(seed, run)
    dimensions = [(6048,4032), (4096,3072), (5760,3840), (4096,4096)]
    expected = {Path(("囍","鱚")[i%2]) / f"{10203040+i}_p0.{('jpg','png')[i%2]}":size
                for i,size in enumerate(dimensions)}
    files = {}
    with closing(sqlite3.connect(run/"catalog/catalog.sqlite")) as db, db:
        db.execute("UPDATE roots SET path=?", (str(run/"images"),))
        for key, rel, size, width, height, modified, thumb in db.execute(
                "SELECT id,relative_path,bytes,width,height,mtime_ms,thumbnail_key FROM files").fetchall():
            name = Path(rel)
            if expected.pop(name, None) != (width,height) or modified or not 8*2**20 < size < 64*2**20:
                raise ValueError("Expected only the four synthetic --large files")
            src, dst = seed/"images"/name, run/"images"/name
            if src.resolve(strict=True) != src or src.stat().st_size != size:
                raise ValueError("Unexpected source")
            dst.parent.mkdir(parents=True, exist_ok=True)
            shutil.copy2(src, dst)
            if dst.samefile(src) or dst.resolve() != dst or dst.stat().st_nlink != 1:
                raise ValueError("Expected a separate copy")
            identity = wait_for(lambda:exclusive_identity(dst), bool, "copied file identity")
            db.execute("UPDATE files SET identity=? WHERE id=?", (identity,key))
            files[key] = dict(path=dst, source=src, sha=digest(src), identity=identity, name=rel,
                              version=f"0-{size}-{thumb}-", width=width, height=height)
        assert not expected
    return files


def replacement_png(file):
    """Insert private ancillary chunks before IEND, preserving the exact length."""
    stream = io.BytesIO()
    with Image.new("RGB", (file["width"],file["height"]), COLOR) as img:
        img.save(stream, "PNG")
    png = stream.getvalue()
    remaining = file["path"].stat().st_size - len(png)
    assert png[-8:-4] == b"IEND" and remaining >= 12
    stream.seek(-12, io.SEEK_END)
    while remaining:
        length = min(remaining, 1024*1024)
        if 0 < remaining-length < 12:
            length -= 12
        chunk = b"paDd" + bytes(length-12)
        stream.write(struct.pack(">I", length-12))
        stream.write(chunk)
        stream.write(struct.pack(">I", zlib.crc32(chunk)))
        remaining -= length
    stream.write(png[-12:])
    stream.seek(0)
    return stream


def overwrite(file, content):
    path = file["path"]
    before = path.stat()
    identity = lambda: exclusive_identity(path)
    assert wait_for(identity, bool, "before overwrite") == file["identity"]
    with path.open("r+b") as out:
        shutil.copyfileobj(content, out)
        assert out.tell() == before.st_size
    os.utime(path, ns=(before.st_atime_ns,before.st_mtime_ns))
    assert wait_for(identity, bool, "after overwrite") == file["identity"]
    assert path.stat().st_size == before.st_size and path.stat().st_mtime_ns == before.st_mtime_ns


# Hold one real IPC reply at a time after it reaches the page. Never synthesize
# a version. Watch the DOM during validation and after a superseding flip.
INSTALL = r"""
(() => {
  const ids = [...document.querySelectorAll('.if-gallery-card')].map(c=>c.dataset.fileId);
  const query = sel => document.querySelector('.if-viewer-image-area '+sel);
  const state = {calls:0, stale:0, pending:false, held:false, delivered:0};
  const send = window.fetch;
  window.fetch = async function(url, init) {
    if(url !== 'http://ipc.localhost/dispatch') return send.apply(this,arguments);
    const data = JSON.parse(typeof init.body==='string' ? init.body : new TextDecoder().decode(init.body));
    if(data.method!=='viewer.originalVersion') return send.apply(this,arguments);
    const id = data.payload.fileId;
    const ticket = ++state.calls;
    state.index = ids.indexOf(id);
    state.pending = true;
    const reply = await send.apply(this, arguments);
    if(state.hold) {
      state.hold = false;
      state.response = reply;
      state.previousStamp = await reply.clone().json();
      state.held = true;
      await new Promise(done => state.release = done);
      state.held = false;
    }
    if(ticket===state.calls) state.pending = false;
    return reply;
  };
  function check() {
    const img = query('img');
    if(state.guarded && (img!==state.guarded.img || img?.src!==state.guarded.src ||
        img?.currentSrc!==state.guarded.src || query('.if-placeholder'))) state.stale++;
    if(!img) return;
    const url = new URL(img.src);
    if(state.pending || !url.pathname.endsWith('/'+ids[state.index]) ||
       url.searchParams.get('variant')!=='original' ||
       !/^[0-9a-f]{64}$/.test(url.searchParams.get('stamp'))) state.stale++;
  }
  const observer = new MutationObserver(check);
  observer.observe(document.body,{subtree:true,childList:true,attributes:true,attributeFilter:['src']});
  window.revision = {state,query,
    ready(i,reverse) {
      // In parallel builds, a response may arrive before files.detail.
      const position = document.querySelector('.if-viewer-title small')?.textContent;
      return state.held && state.pending && position?.startsWith((i+1)+' /') &&
             !!query(reverse+':enabled') && !query('img') && !query('.if-placeholder');
    },
    async release() {
      if(!state.held || state.pending) throw Error('Expected a superseded validation');
      const img=query('img');
      state.guarded={img,src:img.currentSrc};
      state.release();
      const start=performance.now();
      while(state.held || !state.response.bodyUsed) {
        if(performance.now()-start>4000) throw Error('Held IPC reply was not consumed');
        await new Promise(requestAnimationFrame);
      }
      for(let frame=0;frame<4;frame++) {
        await new Promise(requestAnimationFrame);
        check();
      }
      state.delivered++;
      state.guarded=null;
      state.response=null;
      if(state.stale) throw Error('Late reply replaced the current original');
      return true;
    },
    open(i) {
      document.querySelectorAll('.if-card-image-button')[i]
        .dispatchEvent(new MouseEvent('dblclick',{bubbles:true}));
    },
    async inspect(i) {
      const img = query('img');
      if(state.pending || state.index!==i || !img?.complete || !img.naturalWidth) return null;
      await img.decode();
      await new Promise(requestAnimationFrame);
      await new Promise(requestAnimationFrame);
      check();
      if(img!==query('img') || !img.isConnected || state.stale) throw Error('Stale image in viewer');
      const url = new URL(img.currentSrc), rect=img.getBoundingClientRect();
      if(!url.pathname.endsWith('/'+ids[i]) || url.href!==img.src || !rect.width || !rect.height)
        throw Error('Unexpected original');
      return {stamp:url.searchParams.get('stamp'), version:url.searchParams.get('v'),
              width:img.naturalWidth,height:img.naturalHeight,
              center:[Math.floor(rect.x+rect.width/2),Math.floor(rect.y+rect.height/2)]};
    },
    stop() { observer.disconnect(); window.fetch=send; return [state.calls,state.stale,state.delivered]; }
  };
  return ids;
})()
"""


def pixels(cdp, view):
    reply = cdp("Page.captureScreenshot", {"format":"png","fromSurface":True})
    with Image.open(io.BytesIO(base64.b64decode(reply["data"]))) as screen:
        x,y = view["center"]
        assert 16 < x < screen.width-16 and 16 < y < screen.height-16
        patch = screen.crop((x-16,y-16,x+16,y+16)).convert("RGB")
        return [round(x) for x in ImageStat.Stat(patch).mean]


def check_endpoint(endpoint, key, view, changed=False):
    target = endpoint.path + key + "?variant=original&v=" + view["version"] + "&stamp=" + view["stamp"]
    with response(endpoint.port, target, {"If-None-Match":"*"}, method="HEAD") as reply:
        assert reply.status == (404 if changed else 304)
        if changed:
            assert reply.getheader("Cache-Control") == "no-store"


def exercise(js, cdp, files, db):
    cdp("Emulation.setDeviceMetricsOverride", {"width":1184,"height":761,"deviceScaleFactor":1,"mobile":False})
    wait_for(lambda:js("""(() => {
        const imgs=[...document.querySelectorAll('.if-gallery-card img')];
        return imgs.length===4 && imgs.every(i=>i.complete && i.naturalWidth);
    })()"""), bool, "private gallery")
    ids = js(INSTALL)
    assert len(ids)==4 and set(ids)==files.keys()
    endpoint = urlsplit(js("window.imageFinderMediaBase"))
    assert endpoint.hostname == "127.0.0.1" and endpoint.path.endswith("/image/")
    ordered = [files[key] for key in ids]
    index = next(i for i in range(1,4) if ordered[i]["path"].suffix == ".png")
    file = ordered[index]
    path = file["path"]
    current = None
    calls = 0

    def show(i, retry=False, fail=False, delay_stamp=None):
        nonlocal current, calls
        if retry:
            assert current == i
            action = "revision.query('.if-placeholder').click()"
        elif current is None:
            action = f"revision.open({i})"
        else:
            assert abs(i-current)==1
            button = ".live-prev" if i < current else ".live-next"
            action = f"revision.query('{button}').click()"
        current = i
        calls += 1
        js(("revision.state.hold=true;" if delay_stamp else "")+action+"; true")
        wait_for(lambda:js("[revision.state.calls, revision.state.index]"),
                 lambda r:r==[calls,i], "one fresh version request")
        if delay_stamp:
            reverse = ".live-next" if button==".live-prev" else ".live-prev"
            wait_for(lambda:js(f"revision.ready({i},'{reverse}')"), bool, "new viewer while validation held")
            assert js("revision.state.previousStamp")==delay_stamp
            return
        if fail:
            wait_for(lambda:js("!!revision.query('.if-placeholder[title]') && !revision.query('img')"),
                     bool, "retry without stale original")
            return
        view = wait_for(lambda:js(f"revision.inspect({i})"), bool, "decoded checked original")
        assert re.fullmatch("[0-9a-f]{64}",view["stamp"])
        assert view["version"] == ordered[i]["version"] + ("1" if retry else "0")
        assert all(view[k]==ordered[i][k] for k in ("width","height"))
        return view

    first = [show(i) for i in range(4)]
    assert len({v["stamp"] for v in first})==4
    for i,view in enumerate(first):
        check_endpoint(endpoint, ids[i], view)
    for i in (2,1,0,1,2,3):
        assert show(i)["stamp"] == first[i]["stamp"]
    for i in range(2,index-2,-1):
        assert show(i)["stamp"] == first[i]["stamp"]

    # Revisit a cached original while the file, then its indexed path, is unavailable.
    moved = path.with_suffix(".away")
    wait_for(lambda:exclusive_identity(path), bool, "original released")
    path.rename(moved)
    try:
        show(index, fail=True)
    finally:
        moved.rename(path)
    show(index, retry=True)
    show(index-1)
    with db:
        db.execute("UPDATE files SET relative_path=? WHERE id=?", ("missing-revision.png",ids[index]))
    try:
        show(index, fail=True)
    finally:
        with db:
            db.execute("UPDATE files SET relative_path=? WHERE id=?", (file["name"],ids[index]))
    show(index, retry=True)

    show(index-1)
    old = show(index)
    prior = pixels(cdp, old)
    assert max(abs(a-b) for a,b in zip(prior,COLOR)) > 50
    check_endpoint(endpoint, ids[index], old)
    neighbor = show(index-1)
    # Hold A's old fingerprint, flip to B, then visit A again after an
    # in-place replacement. Matching by ID alone would accept a stale reply.
    show(index, delay_stamp=old["stamp"])
    assert show(index-1)["stamp"] == neighbor["stamp"]
    try:
        with replacement_png(file) as content:
            overwrite(file, content)
        check_endpoint(endpoint, ids[index], old, changed=True)
        updated = show(index)
        assert updated["version"] == old["version"] and updated["stamp"] != old["stamp"]
        check_endpoint(endpoint, ids[index], updated)
        after = pixels(cdp, updated)
        assert max(abs(a-b) for a,b in zip(after,COLOR)) < 6, "Stale composited pixels"
        assert js("revision.release()")
        assert js(f"revision.inspect({index})")["stamp"] == updated["stamp"]
        assert pixels(cdp, updated)==after
        assert show(index-1)["stamp"] == neighbor["stamp"]
        assert show(index)["stamp"] == updated["stamp"]
        assert pixels(cdp, updated)==after

        # Reverse direction while the previous validation is still in flight.
        show(index-1, delay_stamp=neighbor["stamp"])
        active = show(index)
        assert active["stamp"] == updated["stamp"]
        assert js("revision.release()")
        assert js(f"revision.inspect({index})")["stamp"] == updated["stamp"]
        assert pixels(cdp, active) == after
        assert js("revision.stop()")==[calls,0,2]
        js("document.querySelector('.if-viewer-exit').click(); true")
        wait_for(lambda:js("!document.querySelector('.if-viewer')"), bool, "viewer closed")
    finally:
        with file["source"].open("rb") as original:
            overwrite(file, original)
    return {"versionCalls":calls, "stableOriginals":4, "failedVisits":2, "retrySuccess":2,
            "staleImages":0, "sameSizeIdentityMtimeAndDimensions":True, "staleStampRejected":True,
            "replacementStampChanged":True, "centerRgbBefore":prior, "centerRgbAfter":after,
            "lateRepliesConsumed":2, "differentIdReplyIgnored":True, "sameIdOldStampIgnored":True}


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    for key in ("tauri","seed","out"):
        parser.add_argument("--"+key, required=True, type=lambda s:Path(s).resolve())
    args = parser.parse_args()
    if args.out.is_relative_to(args.seed) or args.seed.is_relative_to(args.out):
        parser.error("Provide a separate new output directory")
    args.out.mkdir(parents=True, exist_ok=False)
    run = args.out/"run"
    files = private_copy(args.seed, run)
    catalog = run/"catalog/catalog.sqlite"

    def scenario(port, mode, desktop, pid, directory):
        assert directory == run
        with page_session(port,mode) as (js,cdp), closing(sqlite3.connect(catalog)) as db:
            return exercise(js, cdp, files, db)

    info = sample("tauri", args.tauri, args.seed, run, scenario=scenario,
                  resume_test_profile=True, foreground_timing=True)
    info.pop("closed_ms")
    with closing(sqlite3.connect(catalog)) as db:
        assert db.execute("PRAGMA integrity_check").fetchall()==[("ok",)]
        assert db.execute("SELECT path FROM roots").fetchall()==[(str(run/"images"),)]
        for key, file in files.items():
            assert db.execute("SELECT relative_path,identity FROM files WHERE id=?", (key,)).fetchone()==(
                file["name"],file["identity"])
            assert digest(file["source"])==digest(file["path"])==file["sha"]
    info.update(sha256=digest(args.tauri), restoredOriginals=4, integrity="ok")
    report = json.dumps(info,indent=2)
    (args.out/"summary.json").write_text(report+"\n",encoding="utf8")
    print(report)


if __name__=="__main__":
    main()
