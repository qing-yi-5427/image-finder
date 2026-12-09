"""Record the shipped binary sizes and renderer-local results from a paired benchmark."""
import argparse
import hashlib
import json
from pathlib import Path
from statistics import median


def digest(path):
    with path.open("rb") as stream:
        return hashlib.file_digest(stream, "sha256").hexdigest()


def runs(path):
    return [row for line in path.read_text(encoding="utf-8").splitlines()
            if not (row := json.loads(line))["warmup"]]


def summarize(small, large):
    return {
        "small_thumbnails_ms": median(r["thumbnails_ms"] for r in small),
        "small_first_ms": median(n["openMs"] for r in small for n in r["interactions"][1:4]),
        "small_repeat_ms": median(n["openMs"] for r in small for n in r["interactions"] if n["cycle"] > 0),
        "detail_ms": median(n["detailMs"] for r in small for n in r["interactions"]),
        "rejection_after_close_ms": median(n["deniedMs"] for r in small for n in r["interactions"]),
        "large_first_ms": median(n for r in large for n in r["first_ms"]),
        "large_repeat_ms": median(n for r in large for n in r["repeat_ms"]),
        "private_peak_bytes": median(r["private_peak_bytes"] for r in large),
        "cpu_ms": median(r["cpu_ms"] for r in large),
    }


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    for name in ("installer", "program", "electron", "small", "large", "output"):
        parser.add_argument("--" + name, type=Path, required=True)
    args = parser.parse_args()
    files = [f for f in args.program.rglob("*") if f.is_file() and "$PLUGINSDIR" not in f.parts]
    small = runs(args.small)
    large = []
    for r in runs(args.large):
        seen, first, repeat = set(), [], []
        for step in r["steps"]:
            (repeat if step["index"] in seen else first).append(step["decode_ms"])
            seen.add(step["index"])
        assert len(first) == 4 and len(repeat) == 6
        large.append({"pair": r["pair"], "host": r["host"], "first_ms": first, "repeat_ms": repeat,
                      "cpu_ms": r["cpu_ms"], "private_peak_bytes": r["peak"]["private"]})
    measured = {}
    for mode, large_mode in (("tauri", "stream"), ("electron", "electron")):
        subset = [r for r in small if r["mode"] == mode]
        paired = [r for r in large if r["host"] == large_mode]
        assert sorted(r["pair"] for r in subset) == sorted(r["pair"] for r in paired) == list(range(1, 7))
        measured[mode] = summarize(subset, paired)
    report = {
        "installer_bytes": args.installer.stat().st_size, "installer_sha256": digest(args.installer),
        "program_bytes": sum(f.stat().st_size for f in files), "program_files": len(files),
        "host_sha256": digest(args.program / "image-finder-tauri-probe.exe"),
        "electron_exe_sha256": digest(args.electron), "medians": measured, "large_runs": large,
        "small_runs": [{"pair": r["pair"], "host": r["mode"], "thumbnails_ms": r["thumbnails_ms"],
                        "first_ms": [a["openMs"] for a in r["interactions"][1:4]],
                        "repeat_ms": [a["openMs"] for a in r["interactions"] if a["cycle"] > 0],
                        "detail_ms": [a["detailMs"] for a in r["interactions"]],
                        "rejection_after_close_ms": [a["deniedMs"] for a in r["interactions"]]} for r in small],
    }
    args.output.write_text(json.dumps(report, indent=2) + "\n", encoding="utf-8")
    print(json.dumps(measured, indent=2))


if __name__ == "__main__":
    main()
