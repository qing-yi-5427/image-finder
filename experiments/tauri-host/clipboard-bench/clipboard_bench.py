"""Windows PNG -> HGLOBAL clipboard preparation. Requires Python 3.11+ and no packages.

python clipboard_bench.py --backend UNPACKED/backend --out NEW_DIR --prepare-only
python clipboard_bench.py --backend UNPACKED/backend --fixtures NEW_DIR/fixtures --runner RUNNER.exe --out RESULTS --pairs 5

The runner accepts MODE (base or candidate) and a JSON transfer descriptor.
Each sample uses fresh Node/Rust processes and same-time private-byte polling.
"""
import argparse
import contextlib
import ctypes as C
from ctypes import wintypes as W
import hashlib
import json
import os
from pathlib import Path
from queue import Empty, Queue
import random
import statistics
import struct
import subprocess
from threading import Thread
import time
import zlib


CASES = {"small": (256, 160, 4), "rgb-low": (6000, 4000, 3), "rgba-noise": (6000, 4000, 4)}
SOURCE = Path(__file__).with_name("clipboard_source.mjs")


def digest(path):
    with path.open("rb") as stream:
        return hashlib.file_digest(stream, "sha256").hexdigest()


def png_chunk(output, tag, data):
    output.write(struct.pack(">I", len(data)) + tag + data + struct.pack(">I", zlib.crc32(data, zlib.crc32(tag))))


def fixture(folder, case):
    width, height, channels = CASES[case]
    name = folder / (case + ".png")
    header = bytearray(124)
    struct.pack_into("<IiiHHII", header, 0, 124, width, -height, 1, 32, 3, width * height * 4)
    struct.pack_into("<IIIII", header, 40, 0xff0000, 0xff00, 0xff, 0xff000000, 0x73524742)
    struct.pack_into("<I", header, 108, 4)
    dib_hash = hashlib.sha256(header)
    rng = random.Random(0x434C4950)
    compressor = zlib.compressobj(level=0 if case == "rgba-noise" else 1)
    bands = bytes(c for x in range(width) for c in ((x // 150) % 256, (x // 65) % 256, (x // 23) % 256))
    opaque = b"\xff" * width
    bgra = bytearray(4 * width)
    with name.open("xb") as output:
        output.write(b"\x89PNG\r\n\x1a\n")
        png_chunk(output, b"IHDR", struct.pack(">IIBBBBB", width, height, 8, 6 if channels == 4 else 2, 0, 0, 0))
        for _ in range(height):
            row = rng.randbytes(width * channels) if channels == 4 else bands
            data = compressor.compress(b"\x00" + row)
            if data:
                png_chunk(output, b"IDAT", data)
            bgra[0::4], bgra[1::4], bgra[2::4] = row[2::channels], row[1::channels], row[0::channels]
            bgra[3::4] = row[3::4] if channels == 4 else opaque
            dib_hash.update(bgra)
        png_chunk(output, b"IDAT", compressor.flush())
        png_chunk(output, b"IEND", b"")
    return {"input_sha256": digest(name), "dimensions": [width, height],
            "dib_sha256": dib_hash.hexdigest(), "dib_bytes": len(header) + width * height * 4}


class MemoryCounters(C.Structure):
    _fields_ = [("cb", W.DWORD), ("faults", W.DWORD)] + [
        (name, C.c_size_t) for name in (
            "peak_ws", "ws", "peak_pool", "pool", "peak_nonpaged", "nonpaged", "commit", "peak_commit", "private")]


query_memory = C.WinDLL("psapi", use_last_error=True).GetProcessMemoryInfo
query_memory.argtypes = [W.HANDLE, C.POINTER(MemoryCounters), W.DWORD]
query_memory.restype = W.BOOL

query_times = C.WinDLL("kernel32", use_last_error=True).GetProcessTimes
query_times.argtypes = [W.HANDLE] + [C.POINTER(W.FILETIME)] * 4
query_times.restype = W.BOOL


def memory(proc):
    counters = MemoryCounters()
    counters.cb = C.sizeof(counters)
    ok = query_memory(int(proc._handle), C.byref(counters), counters.cb)
    if not ok and proc.poll() is None:
        raise C.WinError(C.get_last_error())
    return counters.private


def cpu_ms(proc):
    times = [W.FILETIME() for _ in range(4)]
    if not query_times(int(proc._handle), *(C.byref(t) for t in times)):
        raise C.WinError(C.get_last_error())
    return sum(t.dwLowDateTime + (t.dwHighDateTime << 32) for t in times[2:]) / 10000


def children_env(root):
    env = {k: v for k, v in os.environ.items() if not k.upper().startswith(("IMAGE_FINDER_", "WEBVIEW2_"))
           and k.upper() not in ("NODE_OPTIONS", "ELECTRON_RUN_AS_NODE")}
    for key in ("TEMP", "TMP", "APPDATA", "LOCALAPPDATA"):
        path = root / key
        path.mkdir(exist_ok=True)
        env[key] = str(path)
    return env


def source_command(node, image):
    return [str(node), str(SOURCE), str(image)]


def prepare(folder, node, env):
    folder.mkdir()
    manifest = {}
    for case in CASES:
        expected = fixture(folder, case)
        cmd = source_command(node, folder / (case + ".png")) + ["reference"]
        receipt = subprocess.run(cmd, env=env, stdin=subprocess.DEVNULL, capture_output=True, text=True,
                                 timeout=90, check=True)
        expected.update(json.loads(receipt.stdout))
        manifest[case] = expected
    (folder / "fixtures.json").write_text(json.dumps(manifest, indent=2) + "\n", encoding="utf8")
    return manifest


@contextlib.contextmanager
def child(args, env, **kwargs):
    proc = subprocess.Popen(args, env=env, text=True, encoding="utf8", stderr=subprocess.PIPE,
                            stdout=subprocess.PIPE, creationflags=subprocess.CREATE_NO_WINDOW, **kwargs)
    try:
        yield proc
    finally:
        if proc.poll() is None:
            proc.kill()
        proc.wait()
        for stream in (proc.stdin, proc.stdout, proc.stderr):
            if stream:
                stream.close()


def sample(node, runner, image, mode, env, golden):
    peaks = {"sampled_pair_private_bytes": 0, "sampled_node_private_bytes": 0}
    ticks = 0
    pair_at_peak = []
    max_poll_ms = 0
    previous = None

    def poll(source, host=None):
        nonlocal ticks, pair_at_peak, max_poll_ms, previous
        now = time.perf_counter()
        if previous is not None:
            max_poll_ms = max(max_poll_ms, (now - previous) * 1000)
        previous = now
        n = memory(source)
        r = memory(host) if host else 0
        ticks += 1
        if n + r > peaks["sampled_pair_private_bytes"]:
            peaks["sampled_pair_private_bytes"] = n + r
            pair_at_peak = [n, r]
        peaks["sampled_node_private_bytes"] = max(peaks["sampled_node_private_bytes"], n)

    timeout = time.monotonic() + 90
    with child(source_command(node, image) + ["transfer"], env, stdin=subprocess.PIPE) as source:
        queue = Queue()
        def read_protocol():
            for line in source.stdout:
                queue.put(line)
        reader = Thread(target=read_protocol, daemon=True)
        reader.start()
        while True:
            poll(source)
            try:
                ready = json.loads(queue.get(timeout=.003))
                break
            except Empty:
                if source.poll() is not None or time.monotonic() > timeout:
                    if source.poll() is None:
                        source.kill()
                    raise RuntimeError("Packaged Sharp source did not send a descriptor: " + source.stderr.read())
        with child([str(runner), mode, json.dumps(ready.pop("argument"))], env, stdin=subprocess.DEVNULL) as host:
            while host.poll() is None:
                if time.monotonic() > timeout:
                    raise TimeoutError("Rust preparation timed out")
                poll(source, host)
                time.sleep(.003)
            if host.returncode:
                raise RuntimeError("Rust runner failed: " + host.stderr.read())
            raw = json.loads(host.stdout.read())
            host_cpu = cpu_ms(host)
        source.stdin.write("ok\n")
        source.stdin.flush()
        source.wait(timeout=5)
        reader.join(timeout=2)
        if source.returncode:
            raise RuntimeError("Sharp finish failed: " + source.stderr.read())
        receipt = json.loads(queue.get(timeout=5))
        node_cpu = cpu_ms(source)
    for key in ("png_sha256", "dib_sha256", "png_bytes", "dib_bytes"):
        if raw[key] != golden[key]:
            raise AssertionError(f"{image.name} {mode} {key}: {raw[key]} != {golden[key]}")
    return {**peaks, **ready, **receipt, **raw,
            "prepare_path_ms": ready["sharp_ms"] + raw["prepare_ms"] + receipt["reply_ms"],
            "full_process_cpu_ms": node_cpu + host_cpu, "node_process_cpu_ms": node_cpu,
            "rust_process_cpu_ms": host_cpu, "private_at_pair_peak_node_rust": pair_at_peak,
            "polls": ticks, "max_poll_gap_ms": round(max_poll_ms, 2)}


def summarize(rows):
    keys = ["peak_private_bytes", "sampled_pair_private_bytes", "prepare_ms", "sharp_ms", "prepare_path_ms",
            "full_action_ms", "full_process_cpu_ms", "rust_process_cpu_ms", "node_process_cpu_ms"]
    keys += [k for k in ("prepare_cpu_ms", "hash_ms", "hash_cpu_ms") if k in rows[0]]
    return {case: {mode: {k: round(statistics.median(r[k] for r in rows if r["case"] == case and r["mode"] == mode), 2)
                          for k in keys} for mode in ("base", "candidate")}
            for case in dict.fromkeys(r["case"] for r in rows)}


def evidence(rows, fixtures, node, runner_hash, installer=None):
    backend = node.parent
    native = backend / "node_modules/@img/sharp-win32-x64"
    sharp = json.loads((backend / "node_modules/sharp/package.json").read_text(encoding="utf8"))["version"]
    libs = json.loads((native / "versions.json").read_text(encoding="utf8"))
    binaries = [node, backend / "native-files.mjs", backend / "dist/src/electron/clipboard-image-decode.js",
                native / "lib/libvips-42.dll", native / f"lib/sharp-win32-x64-{sharp}.node"]
    hashes = {p.relative_to(backend).as_posix(): digest(p) for p in binaries}
    runtime = {"node_version": subprocess.check_output([str(node), "--version"], text=True).strip(),
               "sharp_version": sharp, "libvips_version": libs["vips"], "files_sha256": hashes,
               "runner_sha256": runner_hash}
    if installer:
        runtime.update(installer=installer.name, installer_sha256=digest(installer))
    columns = ["pair", "case", "mode", "peak_private_bytes", "sampled_pair_private_bytes", "sharp_ms",
               "prepare_ms", "reply_ms", "prepare_path_ms", "hash_ms", "full_action_ms",
               "prepare_cpu_ms", "hash_cpu_ms", "node_process_cpu_ms", "rust_process_cpu_ms",
               "full_process_cpu_ms", "max_poll_gap_ms"]
    compact = []
    for row in rows:
        for key in ("dib_bytes", "dib_sha256", "png_bytes", "png_sha256"):
            if row[key] != fixtures[row["case"]][key]:
                raise ValueError(f"{key} did not match the fixture")
        compact.append([round(row[k], 3) if isinstance(row[k], float) else row[k] for k in columns])
    return {
        "runtime": runtime,
        "method": [
            "Fresh-process pairs per image. Mode order alternates per image and pair. "
            "Node executes packaged files.copyImage, resolves an isolated generated original, performs Sharp "
            "decode/auto-orientation/sRGB/PNG and keeps its authenticated loopback socket open for Rust.",
            "Rust prepares the two real movable HGLOBALs. No system clipboard APIs or GUI used. "
            "Independent DIB SHA-256 uses the generated inputs' BGRA bytes in top-down row order plus 124-byte header. "
            "Independent PNG SHA-256 uses the packaged Sharp transfer in a separate unmeasured process. "
            "Both buffers' hashes and exact lengths passed for each recorded sample.",
            "peak_private_bytes is the Rust process lifetime peak commit read at preparation end, before receipt hashes. "
            "sampled_pair_private_bytes sums Node and Rust current private bytes in each polling pass. "
            "Largest polling gaps are in the rows. Other desktop/GUI processes are outside this two-process test.",
            "prepare_path_ms = sharp_ms + prepare_ms + reply_ms, three timed product phases, excluding harness "
            "IPC/launch and output hashing. full_action_ms is observed from packaged files.copyImage to bridge reply "
            "including Rust launch, driver polling and output hashes. hash_ms is separate. full_process_cpu_ms includes "
            "all work of both processes including initialization and independent receipt hashes. Windows process CPU "
            "has coarse timer resolution; short work may read zero.",
        ],
        "fixtures": fixtures, "medians": summarize(rows), "sample_columns": columns, "samples": compact,
    }


def write_evidence(data, outfile):
    encode = lambda value: json.dumps(value, ensure_ascii=False)
    sections = []
    for key, value in data.items():
        if key in ("samples", "method"):
            parts = [encode(v) for v in value]
            content = "[\n    " + ",\n    ".join(parts) + "\n  ]"
        elif key in ("fixtures", "medians"):
            parts = [encode(k) + ": " + encode(v) for k, v in value.items()]
            content = "{\n    " + ",\n    ".join(parts) + "\n  }"
        else:
            content = encode(value)
        sections.append(encode(key) + ": " + content)
    outfile.write_text("{\n  " + ",\n  ".join(sections) + "\n}\n", encoding="utf8")


def main():
    p = argparse.ArgumentParser(description=__doc__)
    for key in ("backend", "out", "fixtures", "runner", "installer"):
        p.add_argument("--" + key, type=lambda s: Path(s).resolve(), required=key in ("backend", "out"))
    p.add_argument("--prepare-only", action="store_true")
    p.add_argument("--pairs", type=int, default=5)
    p.add_argument("--cases", choices=CASES, nargs="+", default=list(CASES))
    args = p.parse_args()
    if not args.prepare_only and (not args.runner or not args.runner.is_file() or args.pairs < 1):
        p.error("An existing --runner and a positive --pairs are required")
    args.out.mkdir(parents=True, exist_ok=False)
    env = children_env(args.out)
    node = args.backend / "node.exe"
    folder = args.fixtures or (args.out / "fixtures")
    if args.fixtures:
        manifest = json.loads((folder / "fixtures.json").read_text(encoding="utf8"))
    else:
        manifest = prepare(folder, node, env)
    if args.prepare_only:
        print(json.dumps(manifest), flush=True)
        return
    for case in args.cases:
        assert digest(folder / (case + ".png")) == manifest[case]["input_sha256"]
    rows = []
    for pair in range(args.pairs):
        for i, case in enumerate(args.cases):
            order = ("base", "candidate") if (pair + i) % 2 == 0 else ("candidate", "base")
            for mode in order:
                row = sample(node, args.runner, folder / (case + ".png"), mode, env, manifest[case])
                row.update(case=case, mode=mode, pair=pair + 1)
                rows.append(row)
                with (args.out / "samples.jsonl").open("a", encoding="utf8") as stream:
                    print(json.dumps(row), file=stream)
                print(f"{case} {mode} peak={row['peak_private_bytes']/2**20:.1f} MiB "
                      f"sharp={row['sharp_ms']:.0f} ms native={row['prepare_ms']:.1f} ms", flush=True)
    report = evidence(rows, manifest, node, digest(args.runner), args.installer)
    write_evidence(report, args.out / "summary.json")


if __name__ == "__main__":
    main()
