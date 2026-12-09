"""Compare the released HTTP cache policy with a private no-store experiment.

Use an extracted Preview4 host directory. Create --seed with its backend/node.exe
and ../windows-shared-runtime/seed.mjs ABSOLUTE_SEED --large (four images) or
--large-walk (twelve images). The long walk opens all twelve and navigates back.
--source-mib 40 simulates slow original reads; zero leaves transfer unthrottled.
The installed app, library and browser profiles are outside the test.
"""
import argparse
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


def prepare(program, out, no_store, rate):
    shutil.copytree(program, out, ignore=shutil.ignore_patterns("$PLUGINSDIR"))
    module = out / "backend/media-server.mjs"
    if not no_store and not rate:
        return
    body = module.read_text(encoding="utf-8")
    if no_store:
        body = replace_once(body, '"Cache-Control", "private, no-cache"',
                            '"Cache-Control", variant === "original" ? "private, no-store" : "private, no-cache"')
    if rate:
        body = 'import { Transform } from "node:stream";\n' + body
        body = replace_once(body, "  const active = new Set();", "  const active = new Set();\n  const transfers = [];")
        body = replace_once(body, "    const {handle, extension, info}", """    if (variant === "original") {
      res.on("finish", () => transfers.push({status:res.statusCode, bytes:Number(res.getHeader("Content-Length") || 0)}));
    }
    const {handle, extension, info}""")
        stream = "await pipeline(handle.createReadStream({...range, highWaterMark: 1024 * 1024}), res);"
        body = replace_once(body, stream, """const input = handle.createReadStream({...range, highWaterMark: 1024 * 1024});
      if (variant === "original") {
        const throttle = new Transform({transform(chunk,encoding,callback) {
          const delay = Math.ceil(chunk.byteLength * 1000 / (RATE * 1024 * 1024));
          setTimeout(() => callback(null, chunk), Math.max(1, delay));
        }});
        await pipeline(input, throttle, res);
      } else { await pipeline(input, res); }""".replace("RATE", str(rate)))
        body = replace_once(body, "      await Promise.allSettled(active);", """      await Promise.allSettled(active);
      await (await import("node:fs/promises")).writeFile("transfers.json", JSON.stringify(transfers));""")
    module.write_text(body, encoding="utf-8")


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    for name in ("program", "seed", "out", "electron"):
        parser.add_argument("--" + name, type=lambda s: Path(s).resolve(), required=name != "electron")
    parser.add_argument("--pairs", type=int, default=6)
    parser.add_argument("--source-mib", type=int, default=0)
    parser.add_argument("--long-walk", action="store_true")
    args = parser.parse_args()
    if args.pairs < 1 or args.source_mib < 0 or (args.source_mib and args.electron):
        parser.error("Use a positive pair count, a nonnegative rate and only include Electron for the unthrottled run.")
    args.out.mkdir(parents=True, exist_ok=False)
    hosts = {}
    if args.electron:
        hosts["electron"] = args.electron
    for name in ("stock", "candidate"):
        directory = args.out / name
        prepare(args.program, directory, name == "candidate", args.source_mib)
        hosts[name] = directory / "image-finder-tauri-probe.exe"
    names = list(hosts)
    for pair in range(args.pairs + 1):
        shift = pair % len(names)
        for name in names[shift:] + names[:shift]:
            run = args.out / f"{pair}-{name}"
            result = sample("electron" if name == "electron" else "tauri", hosts[name], args.seed, run,
                            scenario=partial(scenario, long_walk=args.long_walk), foreground_timing=True,
                            expected_files=12 if args.long_walk else 4)
            transfers = run / "transfers.json"
            if transfers.exists():
                result["original_responses"] = json.loads(transfers.read_text(encoding="utf-8"))
            result.update(host=name, pair=pair, warmup=pair == 0, simulated_source_mib=args.source_mib)
            with (args.out / "samples.jsonl").open("a", encoding="utf-8") as stream:
                print(json.dumps(result, ensure_ascii=False), file=stream)


if __name__ == "__main__":
    main()
