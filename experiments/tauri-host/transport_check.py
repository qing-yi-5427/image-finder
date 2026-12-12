"""Compare catalog request latency and host threads on isolated Tauri builds (needs psutil)."""
import argparse
import json
import os
import sqlite3
import uuid
from pathlib import Path
from statistics import median

import psutil

from paired_page import page_session, wait_for
from paired_run import clone_seed, sample


def exercise(port, mode, desktop, pid, run):
    process = psutil.Process(pid)
    results = {}
    with page_session(port, mode) as (js, _):
        ids = wait_for(lambda: js("[...document.querySelectorAll('.if-gallery-card[data-file-id]')].map(c=>c.dataset.fileId)"),
                       lambda v: len(v) == 4, "four cards")
        results["threads_before"] = process.num_threads()
        for width in (1, 8, 32):
            labels = json.dumps(ids)
            values = js(f"""(async () => {{
                const ids = {labels}, width = {width}, samples = [];
                for (let round = -2; round < 24; ++round) {{
                    const start = performance.now();
                    await Promise.all(Array.from({{length:width}}, async (_,i) => {{
                        const id = ids[(round+2+i)%ids.length];
                        const item = await window.imageFinder.invoke('files.detail',{{fileId:id}});
                        if (item.id !== id) throw Error('Mismatched reply');
                    }}));
                    if (round >= 0) samples.push(performance.now()-start);
                }}
                return samples;
            }})()""")
            results[str(width)] = round(median(values), 3)
            results[f"threads_after_{width}"] = process.num_threads()
        results["host_peak_private_bytes"] = process.memory_info().peak_pagefile
    return results


def check_bulk(exe, seed, run):
    """Exercise a large request and a reply larger than the reusable read buffer."""
    run.mkdir()
    clone_seed(seed, run)
    catalog = run / "catalog/catalog.sqlite"
    ids = [str(uuid.UUID(int=i)) for i in range(1, 2001)]
    prefix = "图库/🌿/" * 96
    with sqlite3.connect(catalog) as db:
        source = db.execute("SELECT root_id,thumbnail_key,bytes,mtime_ms,width,height,format,feature_version "
                            "FROM files LIMIT 1").fetchone()
        db.executemany("""INSERT INTO files(root_id,thumbnail_key,bytes,mtime_ms,width,height,format,feature_version,
                          id,relative_path,added_at,rating) VALUES (?,?,?,?,?,?,?,?,?,?,?,?)""",
                       ((*source, file_id, prefix + file_id + ".png", 1900000000000 + i, i % 6)
                        for i, file_id in enumerate(ids)))
        db.commit()  # The launched service must see the fixture on its own connection.
        before = db.execute("SELECT id,rating FROM files ORDER BY id").fetchall()

        def scenario(port, mode, desktop, pid, directory):
            with page_session(port, mode) as (js, _):
                wait_for(lambda: js("document.querySelector('.if-virtual-canvas')?.dataset.total"),
                         lambda total: total == "2004", "bulk fixture")
                page = js("imageFinder.invoke('files.query',{limit:500})")
                assert [item["id"] for item in page["items"]] == list(reversed(ids[-500:]))
                assert all(item["relativePath"] == prefix + item["id"] + ".png" for item in page["items"])
                size = len(json.dumps(page, ensure_ascii=False, separators=(",", ":")).encode())
                assert size > 256 * 1024
                detail = js(f"imageFinder.invoke('files.detail',{{fileId:'{ids[0]}'}})")
                assert detail["id"] == ids[0]
                request = json.dumps({"fileIds": ids, "rating": 4}, separators=(",", ":"))
                result = js(f"imageFinder.invoke('organization.apply',{request})")
                assert set(result) == {"undoId"}
                ratings = dict(db.execute("SELECT id,rating FROM files"))
                assert all(ratings[file_id] == 4 for file_id in ids)
                js(f"imageFinder.invoke('organization.undo',{json.dumps(result)})")
                assert db.execute("SELECT id,rating FROM files ORDER BY id").fetchall() == before
                return {"ratedAndRestored": len(ids), "requestBytes": len(request), "pageBytes": size}

        return sample("tauri", exe, seed, run, scenario=scenario, resume_test_profile=True)


def check_disconnect(port, mode, desktop, pid, run):
    host = psutil.Process(pid)
    expected = Path(host.exe()).parent / "backend" / "node.exe"
    with page_session(port, mode) as (js, _):
        identifier = wait_for(lambda: js("document.querySelector('.if-gallery-card')?.dataset.fileId"),
                              bool, "file ID")
        children = [p for p in host.children() if Path(p.exe()) == expected
                    and f"--catalog={run / 'catalog'}" in p.cmdline()]
        if len(children) != 1 or Path(children[0].cwd()) != run:
            raise RuntimeError("Missing isolated catalog process")
        child = children[0]
        child.suspend()
        try:
            js(f"""window.pendingReplies = Promise.allSettled(Array.from({{length:64}}, () =>
                window.imageFinder.invoke('files.detail', {{fileId:{json.dumps(identifier)}}})));
                true""")
            child.terminate()
        finally:
            if child.is_running():
                try:
                    child.resume()
                except (psutil.NoSuchProcess, psutil.AccessDenied):
                    pass
        rejected = js("window.pendingReplies.then(rows => rows.filter(r=>r.status==='rejected').length)")
        assert rejected == 64
        assert js("window.imageFinder.invoke('library.list').then(()=>false,()=>true)")
    return {"rejected": rejected}


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    for name in ("baseline", "candidate", "seed", "output"):
        parser.add_argument(name, type=lambda p: Path(p).resolve())
    parser.add_argument("--candidate-workers", type=int)
    parser.add_argument("--check-disconnect", action="store_true")
    parser.add_argument("--check-bulk", action="store_true")
    args = parser.parse_args()
    args.output.mkdir()
    results = []
    for pair in range(7):
        order = ("baseline", "candidate") if pair % 2 == 0 else ("candidate", "baseline")
        for key in order:
            previous = os.environ.get("TOKIO_WORKER_THREADS")
            try:
                if key == "candidate" and args.candidate_workers:
                    os.environ["TOKIO_WORKER_THREADS"] = str(args.candidate_workers)
                row = sample("tauri", getattr(args, key), args.seed, args.output / f"{pair}-{key}", scenario=exercise)
            finally:
                if previous is None:
                    os.environ.pop("TOKIO_WORKER_THREADS", None)
                else:
                    os.environ["TOKIO_WORKER_THREADS"] = previous
            if pair:
                results.append(dict(pair=pair, build=key, **row))
    (args.output / "samples.json").write_text(json.dumps(results, indent=2), encoding="utf8")
    for build in ("baseline", "candidate"):
        rows = [r for r in results if r["build"] == build]
        print(build, {k: median(r[k] for r in rows) for k in rows[0] if k not in ("pair", "build")})
    if args.check_disconnect:
        print(sample("tauri", args.candidate, args.seed, args.output / "disconnect", scenario=check_disconnect))
    if args.check_bulk:
        print(check_bulk(args.candidate, args.seed, args.output / "bulk"))
