"""Compare HTTP caching in private copies of a Tauri build.

Use an extracted host directory. Create --seed with its backend/node.exe
and ../windows-shared-runtime/seed.mjs ABSOLUTE_SEED --large (four images) or
--large-walk (twelve images). The long walk opens all twelve and navigates back.
--source-mib 40 simulates slow original reads; zero leaves transfer unthrottled.
The installed app, library and browser profiles are outside the test.
"""
import argparse
import hashlib
import json
import shutil
from functools import partial
from pathlib import Path

from large_gallery import scenario
from paired_run import sample


def replace_once(source, old, new):
    if source.count(old) != 1:
        raise ValueError("Unexpected version of the media server")
    return source.replace(old, new)


def cache_snapshot(run, seed, images):
    """Count only complete original files whose hashes match the synthetic source."""
    def digest(file):
        with file.open("rb") as stream:
            return hashlib.file_digest(stream, "sha256").digest()

    root = (seed / "images").resolve(strict=True)
    cache = run / "webview" / "EBWebView" / "Default" / "Cache"
    if not cache.is_dir():
        raise FileNotFoundError(cache)
    files = [file for file in cache.rglob("*") if file.is_file()]
    sizes = [image["bytes"] for image in images]
    found = {digest(file) for file in files if file.stat().st_size in sizes}
    matches = []
    for index, image in enumerate(images):
        source = (root / image["name"]).resolve(strict=True)
        if not source.is_relative_to(root):
            raise ValueError("Expected a private synthetic original")
        if digest(source) in found:
            matches.append(index)
    return {"cacheBytes": sum(file.stat().st_size for file in files), "cachedImages": matches}


def prepare(program, out, no_store, rate, trace=False):
    shutil.copytree(program, out, ignore=shutil.ignore_patterns("$PLUGINSDIR"))
    module = out / "backend/media-server.mjs"
    if not no_store and not rate and not trace:
        return
    body = module.read_text(encoding="utf-8")
    if no_store:
        body = replace_once(body, '"Cache-Control", "private, no-cache"',
                            '"Cache-Control", variant === "original" ? "private, no-store" : "private, no-cache"')
    if rate or trace:
        body = replace_once(body, "  const active = new Set();", "  const active = new Set();\n  const transfers = [];")
        body = replace_once(body, "    const {handle, extension, info}", """    if (variant === "original") {
      const row = {id, method:req.method, conditional:!!req.headers["if-none-match"],
                   range:!!req.headers.range, complete:false, status:null, bytes:null};
      transfers.push(row);
      res.once("finish", () => {
        row.complete = true;
        row.status = res.statusCode;
        row.bytes = req.method === "GET" && [200,206].includes(res.statusCode)
          ? Number(res.getHeader("Content-Length")) : 0;
      });
    }
    const {handle, extension, info}""")
        body = replace_once(body, "      await Promise.allSettled(active);", """      await Promise.allSettled(active);
      await (await import("node:fs/promises")).writeFile("transfers.json", JSON.stringify(transfers));""")
    if rate:
        body = 'import { Transform } from "node:stream";\n' + body
        stream = "await pipeline(input, res);"
        if stream not in body:
            # Older builds create the stream inline.
            legacy = "handle.createReadStream({...range, highWaterMark: 1024 * 1024})"
            body = replace_once(body, f"await pipeline({legacy}, res);", f"const input = {legacy};\n      {stream}")
        body = replace_once(body, stream, """if (variant === "original") {
        const throttle = new Transform({transform(chunk,encoding,callback) {
          const delay = Math.ceil(chunk.byteLength * 1000 / (RATE * 1024 * 1024));
          setTimeout(() => callback(null, chunk), Math.max(1, delay));
        }});
        await pipeline(input, throttle, res);
      } else { await pipeline(input, res); }""".replace("RATE", str(rate)))
    module.write_text(body, encoding="utf-8")


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    for name in ("program", "seed", "out", "electron"):
        parser.add_argument("--" + name, type=lambda s: Path(s).resolve(), required=name != "electron")
    parser.add_argument("--pairs", type=int, default=6)
    parser.add_argument("--source-mib", type=int, default=0)
    parser.add_argument("--long-walk", action="store_true")
    parser.add_argument("--trace-stock", action="store_true",
                        help="Record original responses in a private stock copy without changing cache policy or speed.")
    parser.add_argument("--compare-cache-mib", type=int,
                        help="Compare stock with one private browser cache limit. Trace both, keep HTTP policy.")
    args = parser.parse_args()
    compare = args.compare_cache_mib is not None
    if compare and (args.compare_cache_mib < 1 or args.trace_stock or args.electron or args.source_mib):
        parser.error("Use --compare-cache-mib with two unthrottled Tauri arms and a positive MiB count.")
    if args.pairs < 1 or args.source_mib < 0 or (args.source_mib and (args.electron or args.trace_stock)):
        parser.error("Use positive pairs and a nonnegative rate. Electron and --trace-stock require an unthrottled run.")
    args.out.mkdir(parents=True, exist_ok=False)
    hosts = {}
    if args.electron:
        hosts["electron"] = args.electron
    copies = ("stock",) if args.trace_stock or compare else ("stock", "candidate")
    for name in copies:
        directory = args.out / name
        prepare(args.program, directory, name == "candidate", args.source_mib, args.trace_stock or compare)
        hosts[name] = directory / "image-finder-tauri-probe.exe"
    if compare:
        hosts["limit"] = hosts["stock"]
    names = list(hosts)
    for pair in range(args.pairs + 1):
        shift = pair % len(names)
        for name in names[shift:] + names[:shift]:
            run = args.out / f"{pair}-{name}"
            cache_mib = args.compare_cache_mib if name == "limit" else None
            result = sample("electron" if name == "electron" else "tauri", hosts[name], args.seed, run,
                            scenario=partial(scenario, long_walk=args.long_walk), foreground_timing=True,
                            test_disk_cache_mib=cache_mib,
                            expected_files=12 if args.long_walk else 4)
            transfers = run / "transfers.json"
            if name != "electron" and (args.trace_stock or args.source_mib or compare):
                result["original_responses"] = json.loads(transfers.read_text(encoding="utf-8"))
            if compare:
                result["disk_cache_mib"] = cache_mib
            result.update(host=name, pair=pair, warmup=pair == 0, simulated_source_mib=args.source_mib)
            with (args.out / "samples.jsonl").open("a", encoding="utf-8") as stream:
                print(json.dumps(result, ensure_ascii=False), file=stream)
    if (args.trace_stock or compare) and not args.long_walk:
        summarize_cache(args.out, args.seed)


def summarize_cache(out, seed):
    # Hash after all timings to avoid warming the next launch's original files.
    snapshots = {}
    for line in (out / "samples.jsonl").read_text(encoding="utf-8").splitlines():
        result = json.loads(line)
        if result["host"] in ("stock", "limit") and not result["warmup"]:
            key = f"{int(result['pair'])}-{result['host']}"
            snapshots[key] = cache_snapshot(out / key, seed, result["images"])
    (out / "cache.json").write_text(json.dumps(snapshots, indent=2), encoding="utf-8")


if __name__ == "__main__":
    main()
