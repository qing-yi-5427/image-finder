"""Verify the two native HGLOBAL payloads with independent PNG and DIBV5 fixtures.

python formats.py --runner BUILD/target/release/clipboard-compare.exe --out FORMATS.json
This does not use an OS clipboard. Each transfer opens a short-lived loopback
socket and accepts only the token generated for that transfer. --boundary also
checks one 5000x5000 grayscale PNG at the exact supported pixel limit.
"""
import argparse
import hashlib
import json
from pathlib import Path
import secrets
import socket
import struct
import subprocess
from threading import Thread
import zlib


SIGNATURE = b"\x89PNG\r\n\x1a\n"
PASSES = ((0, 0, 8, 8), (4, 0, 8, 8), (0, 4, 4, 8), (2, 0, 4, 4),
          (0, 2, 2, 4), (1, 0, 2, 2), (0, 1, 1, 2))
PALETTE = [(7, 11, 23, 0), (199, 38, 9, 63), (71, 234, 113, 167), (63, 72, 255, 255)]
MODES = ("base", "candidate")


def chunk(kind, data):
    return struct.pack(">I", len(data)) + kind + data + struct.pack(">I", zlib.crc32(kind + data))


def ihdr(w, h, depth, color, interlaced):
    return SIGNATURE + chunk(b"IHDR", struct.pack(">IIBBBBB", w, h, depth, color, 0, 0, interlaced))


def header(w, h):
    buf = bytearray(124)
    struct.pack_into("<IiiHHII", buf, 0, 124, w, -h, 1, 32, 3, w * h * 4)
    struct.pack_into("<IIIII", buf, 40, 0xff0000, 0xff00, 0xff, 0xff000000, 0x73524742)
    struct.pack_into("<I", buf, 108, 4)
    return buf


def pack(values, depth):
    if depth == 8:
        return bytes(values)
    if depth == 16:
        return b"".join(struct.pack(">H", v) for v in values)
    row = bytearray((len(values) * depth + 7) // 8)
    for i, value in enumerate(values):
        row[i * depth // 8] |= value << (8 - depth - (i * depth) % 8)
    return row


def fixture(color, depth, interlaced):
    w, h = 13, 9
    if color == 3:
        steps = [0, 1, 2, 3]
    else:
        steps = list(range(1 << depth)) if depth < 8 else [v * (257 if depth == 16 else 1) for v in (0, 17, 129, 255)]
    channels = {0: 1, 2: 3, 3: 1, 4: 2, 6: 4}[color]

    def source(x, y):
        return [steps[(x * (c + 1) + y + c) % len(steps)] for c in range(channels)]

    def bgra(x, y):
        values = source(x, y)
        if color == 3:
            r, g, b, a = PALETTE[values[0]]
        else:
            values = [v >> 8 if depth == 16 else v * 255 // ((1 << depth) - 1) for v in values]
            if color in (0, 4):
                r = g = b = values[0]
                a = values[1] if color == 4 else 255
            else:
                r, g, b = values[:3]
                a = values[3] if color == 6 else 255
        return bytes((b, g, r, a))

    data = ihdr(w, h, depth, color, int(interlaced))
    if color == 3:
        data += chunk(b"PLTE", bytes(v for entry in PALETTE for v in entry[:3]))
        data += chunk(b"tRNS", bytes(entry[3] for entry in PALETTE))
    rows = bytearray()
    for sx, sy, dx, dy in PASSES if interlaced else ((0, 0, 1, 1),):
        for y in range(sy, h, dy):
            values = [v for x in range(sx, w, dx) for v in source(x, y)]
            if values:
                rows.extend(b"\0" + pack(values, depth))
    data += chunk(b"IDAT", zlib.compress(rows)) + chunk(b"IEND", b"")
    expected = header(w, h) + b"".join(bgra(x, y) for y in range(h) for x in range(w))
    return data, hashlib.sha256(expected).hexdigest()


def transfer(runner, mode, data, declared=None, wrong_token=False):
    token = secrets.token_hex(32)
    with socket.socket() as server:
        server.bind(("127.0.0.1", 0))
        server.listen(1)
        server.settimeout(5)
        def send():
            with server.accept()[0] as client:
                received = bytearray()
                while len(received) < 64:
                    part = client.recv(64 - len(received))
                    if not part:
                        return
                    received.extend(part)
                if secrets.compare_digest(received, token.encode("ascii")):
                    client.sendall(data)

        worker = Thread(target=send)
        worker.start()
        descriptor = {"port": server.getsockname()[1], "size": len(data) if declared is None else declared,
                      "token": "f" * 64 if wrong_token else token}
        try:
            return run(runner, mode, descriptor)
        finally:
            worker.join(6)
            if worker.is_alive():
                raise RuntimeError("Fixture transfer did not finish")


def run(exe, mode, descriptor):
    return subprocess.run([str(exe), mode, json.dumps(descriptor)], stdout=subprocess.PIPE,
                          stderr=subprocess.PIPE, encoding="utf8", timeout=25, creationflags=subprocess.CREATE_NO_WINDOW)


def require_success(runner, data, dib_hash):
    png_hash = hashlib.sha256(data).hexdigest()
    for mode in MODES:
        proc = transfer(runner, mode, data)
        assert proc.returncode == 0, proc.stderr
        sample = json.loads(proc.stdout)
        assert sample["png_sha256"] == png_hash and sample["dib_sha256"] == dib_hash, sample
        assert sample["png_bytes"] == len(data)
    return {"png_sha256": png_hash, "dib_sha256": dib_hash}


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--runner", type=Path, required=True)
    parser.add_argument("--out", type=Path, required=True)
    parser.add_argument("--boundary", action="store_true")
    args = parser.parse_args()
    report = {"valid": {}, "rejected": {}, "system_clipboard_calls": 0}
    for name, color, depth, interlaced in (
        ("gray1", 0, 1, False), ("gray16-interlaced", 0, 16, True), ("graya8-interlaced", 4, 8, True),
        ("rgb8", 2, 8, False), ("rgb16-interlaced", 2, 16, True),
        ("rgba8-interlaced", 6, 8, True), ("rgba16", 6, 16, False), ("palette2-trns-interlaced", 3, 2, True)):
        data, expected = fixture(color, depth, interlaced)
        report["valid"][name] = require_success(args.runner, data, expected)
    if args.boundary:
        n = 5000
        data = ihdr(n, n, 8, 0, 0) + chunk(b"IDAT", zlib.compress(bytes((n + 1) * n), 1)) + chunk(b"IEND", b"")
        expected = hashlib.sha256(header(n, n))
        row = bytes((0, 0, 0, 255)) * n
        for _ in range(n):
            expected.update(row)
        report["valid"]["25mp-exact"] = require_success(args.runner, data, expected.hexdigest())
    data, _ = fixture(6, 8, False)
    for name, call in {
        "empty": lambda mode: transfer(args.runner, mode, b""),
        "wrong-token": lambda mode: transfer(args.runner, mode, data, wrong_token=True),
        "connection-truncated": lambda mode: transfer(args.runner, mode, data, declared=len(data) + 1),
        "invalid-png": lambda mode: transfer(args.runner, mode, b"not a png"),
        "truncated-idat": lambda mode: transfer(args.runner, mode, data[:len(data)//2]),
        "excess-pixels": lambda mode: transfer(args.runner, mode, ihdr(5001, 5000, 8, 6, 0) + chunk(b"IDAT", zlib.compress(b"\0"))),
        "excess-bytes": lambda mode: run(args.runner, mode, {"port": 0, "token": "0" * 64, "size": 128 * 1024**2 + 1}),
    }.items():
        results = [call(mode) for mode in MODES]
        assert all(r.returncode != 0 for r in results)
        assert results[0].stderr == results[1].stderr, (name, [r.stderr for r in results])
        report["rejected"][name] = results[0].stderr.strip()
    args.out.write_text(json.dumps(report, ensure_ascii=False, indent=2) + "\n", encoding="utf8")
    print(f"{len(report['valid'])} valid fixtures and {len(report['rejected'])} failure paths matched on both versions.")


if __name__ == "__main__":
    main()
