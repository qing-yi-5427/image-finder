"""Start and reopen two extracted Tauri builds using the default, private managed AI home."""
import argparse
import json
import os
from pathlib import Path
import statistics

from paired_run import sample
from small_lifecycle import scenario


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    for name in ("baseline", "candidate", "seed", "out"):
        parser.add_argument("--" + name, type=lambda s: Path(s).resolve(), required=True)
    parser.add_argument("--pairs", type=int, default=6)
    parser.add_argument("--candidate-first", action="store_true", help="Reverse launch order for a second batch")
    parser.add_argument("--baseline-reuses-helpers", action="store_true",
                        help="Expect zero helper rewrites when comparing against Preview 7 or newer")
    args = parser.parse_args()
    if args.pairs < 1:
        parser.error("Use at least one measured pair")
    args.out.mkdir(parents=True, exist_ok=False)
    rows = []
    sentinel_ns = 1000000000 * 10**9
    for pair in range(args.pairs + 1):
        order = ("baseline", "candidate") if pair % 2 == 0 else ("candidate", "baseline")
        for build in (reversed(order) if args.candidate_first else order):
            exe = getattr(args, build)
            bundled = exe.parent / "backend/ai-runtime"
            helpers = sorted(p.name for p in bundled.glob("ai-*") if p.is_file())
            assert len(helpers) == 7
            run = args.out / f"{pair}-{build}"
            home = run / "profile/ai-runtime"
            for phase in ("new", "reopen"):
                if phase == "reopen":
                    for name in helpers:
                        os.utime(home / name, ns=(sentinel_ns, sentinel_ns))
                result = sample("tauri", exe, args.seed, run, scenario=scenario,
                                resume_test_profile=phase == "reopen", managed_ai=True, foreground_timing=True)
                assert json.loads((home / ".image-finder-managed.json").read_text())["schema"] == 1
                assert all((home / name).read_bytes() == (bundled / name).read_bytes() for name in helpers)
                refreshed = sum((home / name).stat().st_mtime_ns != sentinel_ns for name in helpers)
                if phase == "reopen":
                    expected = 7 if build == "baseline" and not args.baseline_reuses_helpers else 0
                    assert refreshed == expected, (build, refreshed)
                row = {key: result[key] for key in ("four_decoded_ms", "four_after_frames_ms", "screenshot_received_ms")}
                rows.append({"pair": pair, "build": build, "phase": phase, "helpers_written": refreshed, **row})
                print(pair, build, phase, row["four_decoded_ms"], refreshed, flush=True)
    summary = []
    for phase in ("new", "reopen"):
        for build in ("baseline", "candidate"):
            samples = [r for r in rows if r["phase"] == phase and r["build"] == build and r["pair"] > 0]
            summary.append({"phase": phase, "build": build, **{key: statistics.median(r[key] for r in samples)
                            for key in ("four_decoded_ms", "four_after_frames_ms", "screenshot_received_ms", "helpers_written")}})
    (args.out / "summary.json").write_text(json.dumps({"medians": summary, "runs": rows}, indent=2), encoding="utf8")


if __name__ == "__main__":
    main()
