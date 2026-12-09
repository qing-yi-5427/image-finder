"""Compare catalog request latency and host threads on isolated Tauri builds (needs psutil)."""
import argparse
import json
import os
from pathlib import Path
from statistics import median

import psutil

from paired_page import page_session, wait_for
from paired_run import sample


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
