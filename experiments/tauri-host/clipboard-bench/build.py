"""Build a small Windows release-profile comparison from two real clipboard.rs versions.

python build.py --out NEW_BUILD --formats
python clipboard_bench.py --backend UNPACKED_P7/backend --prepare-only --out NEW_INPUTS
python clipboard_bench.py --backend UNPACKED_P7/backend --fixtures NEW_INPUTS/fixtures --runner NEW_BUILD/target/release/clipboard-compare.exe --out NEW_RUN --pairs 5
Optional --host points to experiments/tauri-host. --base-rev defaults to the
frozen Preview7 revision. --candidate defaults to that host's
current clipboard.rs. Cargo must already have the host's frozen crates cached.
"""
import argparse
import json
import os
from pathlib import Path
import shutil
import subprocess
import sys
import tomllib


HERE = Path(__file__).resolve().parent
BASE_REV = "fbe3812e795ea8626ce277212c297b18ac570d4f"
SOURCE = Path("src/native_files/clipboard.rs")
FEATURES = ["Win32_Foundation", "Win32_System_DataExchange", "Win32_System_Memory",
            "Win32_System_Ole", "Win32_System_ProcessStatus", "Win32_System_Threading", "Win32_UI_Shell"]


def packages(path):
    entries = tomllib.loads(path.read_text(encoding="utf8"))["package"]
    return {(p["name"], p["version"], p["checksum"]) for p in entries if "source" in p}


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--host", type=Path, default=HERE.parent)
    parser.add_argument("--base-rev", default=BASE_REV)
    parser.add_argument("--candidate", type=Path)
    parser.add_argument("--out", type=Path, required=True)
    parser.add_argument("--formats", action="store_true",
                        help="Check generated fixtures, failure paths and the exact 25 MP limit after building")
    args = parser.parse_args()
    host, out = args.host.resolve(), args.out.resolve()
    out.mkdir(parents=True, exist_ok=False)
    repo = Path(subprocess.check_output(["git", "-C", str(host), "rev-parse", "--show-toplevel"],
                                        encoding="utf8").strip())
    git_path = (host / SOURCE).relative_to(repo).as_posix()
    base = subprocess.check_output(["git", "-C", str(repo), "show", args.base_rev + ":" + git_path])
    (out / "base.rs").write_bytes(base)
    shutil.copyfile(args.candidate or host / SOURCE, out / "candidate.rs")
    shutil.copyfile(HERE / "probe.rs", out / "main.rs")
    frozen = host / "Cargo.lock"
    host_manifest = (host / "Cargo.toml").read_text(encoding="utf8")
    profile = host_manifest[host_manifest.index("[profile.release]"):].split("\n[", 1)[0]
    ids = packages(frozen)
    def version(name):
        found = {v for n, v, _ in ids if n == name}
        if len(found) != 1:
            raise ValueError(f"Multiple frozen {name} versions: {found}")
        return found.pop()

    manifest = f'''[package]
name = "clipboard-compare"
version = "0.1.0"
edition = "2021"
[[bin]]
name = "clipboard-compare"
path = "main.rs"
[dependencies]
png = "={version('png')}"
sha2 = "={version('sha2')}"
serde_json = {{version = "={version('serde_json')}", features = ["float_roundtrip", "raw_value"]}}
windows = {{version = "={version('windows')}", features = {json.dumps(FEATURES)} }}
{profile}
'''
    (out / "Cargo.toml").write_text(manifest, encoding="utf8")
    shutil.copyfile(frozen, out / "Cargo.lock")
    env = os.environ.copy()
    env.update(CLIPBOARD_BASE=str(out / "base.rs"), CLIPBOARD_CANDIDATE=str(out / "candidate.rs"),
               CARGO_TARGET_DIR=str(out / "target"))
    # The reduced manifest has a different root package. Let Cargo prune its
    # private lock copy, check every resolved version/checksum, then freeze.
    subprocess.run(["cargo", "metadata", "--format-version=1", "--offline"], cwd=out, env=env,
                   stdout=subprocess.DEVNULL, check=True)
    resolved = packages(out / "Cargo.lock")
    if not resolved <= ids:
        raise ValueError(f"Non-frozen dependencies: {resolved - ids}")
    for action in ("build", "test"):
        subprocess.run(["cargo", action, "--offline", "--locked", "--release"],
                       cwd=out, env=env, check=True)
    print(f"{len(resolved)} frozen dependency versions/checksums verified.")
    runner = out / "target/release/clipboard-compare.exe"
    print(runner)
    if args.formats:
        subprocess.run([sys.executable, str(HERE / "formats.py"), "--runner", str(runner),
                        "--out", str(out / "formats.json"), "--boundary"], check=True)


if __name__ == "__main__":
    main()
