"""Replay real gallery responses on Windows, using the host's locked release profile.

python -B measure.py --backend EXTRACTED_P10/backend --seed FOUR_IMAGE_SEED --out NEW_DIR
Requires the Windows test dependencies from the host README and cached Rust crates.
The new directory contains the private database, input captures, build and result.json.
"""
import argparse
import hashlib
import json
import os
from pathlib import Path
import shutil
import sqlite3
import statistics
import subprocess
import sys
import tomllib

HERE = Path(__file__).resolve().parent
HOST = HERE.parent
sys.path.insert(0, str(HOST))
from catalog_page_check import seed_catalog


def digest(path):
    with path.open("rb") as stream:
        return hashlib.file_digest(stream, "sha256").hexdigest()


def crates(folder):
    packages = tomllib.loads((folder / "Cargo.lock").read_text("utf8"))["package"]
    return {(p["name"], p["version"], p["checksum"]) for p in packages if "source" in p}


def reader_source():
    code = (HOST / "src/backend.rs").read_text("utf8")
    start = code.index("#[derive(Deserialize)]\nstruct ServiceReply")
    end = code.index("\n}", code.index("fn read_service_line(", start)) + 2
    return code[start:end] + "\n"


def build(out):
    shutil.copyfile(HOST / "Cargo.lock", out / "Cargo.lock")
    shutil.copyfile(HERE / "reader.rs", out / "reader.rs")
    (out / "reply.rs").write_text(reader_source(), encoding="utf8")
    manifest = (HOST / "Cargo.toml").read_text("utf8")
    profile = manifest[manifest.index("[profile.release]"):].split("\n[", 1)[0]
    deps = [line for line in manifest.splitlines() if line.startswith(("serde = ", "serde_json = "))]
    assert len(deps) == 2
    (out / "Cargo.toml").write_text(
        '[package]\nname="reader-ab"\nversion="0.1.0"\nedition="2021"\n'
        '[[bin]]\nname="reader-ab"\npath="reader.rs"\n[dependencies]\n'
        + "\n".join(deps) + "\n" + profile, encoding="utf8")
    env = {**os.environ, "CARGO_TARGET_DIR": str(out / "target")}
    subprocess.run(["cargo", "metadata", "--offline", "--format-version=1"],
                   env=env, cwd=out, stdout=subprocess.DEVNULL, check=True)
    assert crates(out) <= crates(HOST)
    subprocess.run(["cargo", "build", "--release", "--offline", "--locked"], cwd=out, env=env, check=True)


def capture(program, seed, out):
    data = out / "library"
    seed_catalog(seed, data)
    # Long directory names expand one page while leaving the standard pages unchanged.
    with sqlite3.connect(data / "catalog/catalog.sqlite") as db:
        folder = "云层/晴雨🌄-abcdefghijklmnopqrstuv/" * 37
        changed = db.execute("UPDATE files SET relative_path=? || relative_path "
                             "WHERE id GLOB ? AND id>=? AND id<?",
                             (folder, "probe-*", "probe-07000", "probe-07500"))
        assert changed.rowcount == 500

    env = {key: value for key, value in os.environ.items()
           if not key.upper().startswith(("IMAGE_FINDER_", "WEBVIEW2_"))
           and key.upper() not in ("NODE_OPTIONS", "ELECTRON_RUN_AS_NODE")}
    for key, name in (("APPDATA", "roaming"), ("LOCALAPPDATA", "local"), ("TEMP", "tmp"),
                      ("TMP", "tmp"), ("IMAGE_FINDER_AI_HOME", "ai")):
        location = data / name
        location.mkdir(exist_ok=True)
        env[key] = str(location)
    env["IMAGE_FINDER_AI_BOOTSTRAP_DISABLED"] = "1"
    env["IMAGE_FINDER_AI_SCRIPTS"] = str(program / "ai-runtime")
    command = [program / "node.exe", program / "sidecar.mjs", "--start-paused",
               f"--profile={data / 'profile'}", f"--catalog={data / 'catalog'}"]
    with subprocess.Popen(command, cwd=data, env=env, stdin=subprocess.PIPE,
                          stdout=subprocess.PIPE, creationflags=subprocess.CREATE_NO_WINDOW) as proc:
        def fetch(key, count=0, offset=0):
            request = {"id": key, "method": "files.detail", "payload": {"fileId": "probe-10000"}}
            if count:
                request.update(method="files.query", payload={"limit": count, "offset": offset,
                                                               "filter": {"missing": False}})
            proc.stdin.write(json.dumps(request).encode() + b"\n")
            proc.stdin.flush()
            line = proc.stdout.readline()
            answer = json.loads(line)
            assert answer["id"] == key and "error" not in answer
            result = answer["result"]
            if count:
                assert result["total"] == 30_000 and len(result["items"]) == count
                assert result["items"][0]["id"] == f"probe-{29995-offset:05d}"
            else:
                assert result["id"] == "probe-10000"
            return line

        try:
            detail = fetch(1)
            page120 = fetch(2, 120, 120)
            page500 = fetch(3, 500)
            extra = fetch(4, 500, 22496)
        finally:
            proc.stdin.close()
            if proc.wait(timeout=20):
                raise RuntimeError("The catalog service failed to exit cleanly")
    mixed = detail + page120 + detail + page500 + detail + page120 + detail
    for name, line in (("detail", detail), ("page120", page120), ("page500", page500),
                       ("extra", extra), ("mixed", mixed)):
        (out / f"{name}.jsonl").write_bytes(line)


def summarize(program, out):
    assert (out / "reply.rs").read_text("utf8") == reader_source()
    assert (out / "reader.rs").read_text("utf8") == (HERE / "reader.rs").read_text("utf8")
    assert crates(out) <= crates(HOST)

    def rows(name):
        return [json.loads(line) for line in (out / name).read_text("utf-8-sig").splitlines()]

    counts = rows("alloc.jsonl")
    timed = rows("timing.jsonl")
    assert len(counts) == 14 and len(timed) == 80
    groups = []
    for allocation in (row for row in counts if "case" in row):
        case = allocation["case"]
        source = out / f"{case}.jsonl"
        group = {"case": case, "inputBytes": source.stat().st_size, "inputSha256": digest(source),
                 "allocationBatch": allocation}
        for pipe, name in ((False, "memory"), (True, "pipe")):
            subset = [r for r in timed if r["case"] == case and r["pipe"] == pipe]
            assert [r["pair"] for r in subset] == list(range(1, 9))
            count = subset[0]["count"]
            assert all(r["count"] == count and r["before"][2] == r["after"][2] for r in subset)
            sample = {"linesPerRun": count}
            for column, unit, scale in ((0, "us", 1000), (1, "readerCycles", 1)):
                before = [r["before"][column] / count / scale for r in subset]
                after = [r["after"][column] / count / scale for r in subset]
                changes = [b-a for a, b in zip(before, after)]
                sample[unit] = {"before": round(statistics.median(before), 3),
                                "after": round(statistics.median(after), 3),
                                "pairedDelta": round(statistics.median(changes), 3),
                                "lowerInPairs": sum(change < 0 for change in changes)}
            sample["pairs"] = [[*r["before"][:2], *r["after"][:2]] for r in subset]
            group[name] = sample
        groups.append(group)
    result = {
        "method": [
            "Capture from a paused private catalog with 30,000 records. Extra uses 500 long Unicode paths. Mixed replays detail, 120, detail, 500, detail, 120, detail.",
            "Compare BufRead::lines with the current host read_service_line. Both deserialize ServiceReply and transfer its raw result to a String. Eight alternating pairs after one warmup.",
            "Memory replays a byte slice. Pipe uses an anonymous Windows pipe with a separate writer thread. Excludes catalog execution, channel delivery and WebView rendering.",
            "Times and Windows QueryThreadCycleTime are per-line medians. Each pairs row contains batch totals [before ns, before reader cycles, after ns, after reader cycles].",
            "Separate allocation batches count allocations, zeroed allocations and reallocations at their full requested sizes. Response counts cover 16 memory replays. Request counts cover one envelope construction, with byte equality checked after serializing both.",
        ],
        "backendSha256": {f: digest(program / f) for f in ("node.exe", "sidecar.mjs", "dist/src/core/catalog.js")},
        "lockedCrates": len(crates(out)),
        "readerSourceSha256LF": hashlib.sha256(reader_source().encode()).hexdigest(),
        "probeSha256LF": hashlib.sha256((HERE / "reader.rs").read_text("utf8").encode()).hexdigest(),
        "runnerSha256": digest(out / "target/release/reader-ab.exe"),
        "lineChecks": counts[0],
        "requests": [r for r in counts if "ids" in r],
        "responses": groups,
    }
    (out / "result.json").write_text(json.dumps(result, indent=2) + "\n", encoding="utf8")


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    for name in ("backend", "seed", "out"):
        parser.add_argument("--" + name, required=True, type=lambda s: Path(s).resolve())
    args = parser.parse_args()
    args.out.mkdir(parents=True, exist_ok=False)
    build(args.out)
    capture(args.backend, args.seed, args.out)
    runner = args.out / "target/release/reader-ab.exe"
    for mode, filename in (("check", "alloc.jsonl"), ("time", "timing.jsonl")):
        with (args.out / filename).open("wb") as output:
            subprocess.run([runner, mode], cwd=args.out, stdout=output, check=True)
    summarize(args.backend, args.out)
    print(args.out / "result.json")


if __name__ == "__main__":
    main()
