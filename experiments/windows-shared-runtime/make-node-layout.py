"""Rebuild the isolated WebView2 backend fixture from an Image Finder 0.2.28 installer."""

import argparse
import hashlib
import json
from pathlib import Path
import shutil
import struct
import subprocess
import tarfile
import tempfile
import urllib.request

INSTALLER_SHA = "d4a2bb79f3448fccae8b4b2d1f7b67d6a5dbe7def3575b88ab6aa3a4db8704fd"
PAYLOAD_SHA = "0ff12ed7ca2760cc71123a904ffa0a4860265411c9b8f8f7e2343bc2a607121b"
REQUIRED = {
    "node.exe": (
        "https://nodejs.org/dist/v24.18.0/win-x64/node.exe",
        "9a4eb5f1c29c6a2e93852ead46b999e284a6a5ca8bab4d4e241d587d025a52de",
    ),
    "NODE-LICENSE": (
        "https://raw.githubusercontent.com/nodejs/node/v24.18.0/LICENSE",
        "148eacf7863ef4329224a29398623077200a27194aa075569faf4a0a85566ca5",
    ),
    "sqlite.tar.gz": (
        "https://github.com/WiseLibs/better-sqlite3/releases/download/v12.11.1/better-sqlite3-v12.11.1-node-v137-win32-x64.tar.gz",
        "4ee5e653174d6ddd301605d351798cdae2613da06c4f37ecdce263021fcf1255",
    ),
}


def verify(file, expected):
    with file.open("rb") as stream:
        actual = hashlib.file_digest(stream, "sha256").hexdigest()
    if actual != expected:
        raise ValueError(f"SHA-256 mismatch for {file.name}")


def expand_asar(resources, dest):
    raw = (resources / "app.asar").read_bytes()
    data_start = 8 + struct.unpack_from("<I", raw, 4)[0]
    tree = json.loads(raw[16 : 16 + struct.unpack_from("<I", raw, 12)[0]])
    unpacked = resources / "app.asar.unpacked"

    def extract(directory, entries):
        for name, spec in entries.items():
            if name in (".", "..") or Path(name).name != name or "link" in spec:
                raise ValueError(f"Unexpected ASAR entry {name!r}")
            target = directory / name
            if "files" in spec:
                target.mkdir()
                extract(target, spec["files"])
            elif spec.get("unpacked"):
                shutil.copyfile(unpacked / target.relative_to(dest), target)
            else:
                pos = data_start + int(spec["offset"])
                target.write_bytes(raw[pos : pos + spec["size"]])
            if "size" in spec and target.stat().st_size != spec["size"]:
                raise ValueError(f"Incorrect size for {target}")

    extract(dest, tree["files"])


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("installer", type=Path)
    parser.add_argument("output", type=Path, help="new directory")
    parser.add_argument(
        "--sevenzip", required=True, type=Path, help="7z.exe or 7za.exe"
    )
    parser.add_argument(
        "--downloads",
        type=Path,
        help="offline directory containing all three pinned inputs",
    )
    args = parser.parse_args()
    output = args.output.resolve()
    if output.exists() or not output.parent.is_dir():
        raise ValueError("Output must be a new directory in an existing parent")
    verify(args.installer, INSTALLER_SHA)
    with tempfile.TemporaryDirectory(
        prefix="image-finder-backend-build-", dir=output.parent
    ) as temporary:
        stage = Path(temporary)
        archive = stage / "application.7z"
        contents = args.installer.read_bytes()
        pos = -1
        while True:
            pos = contents.find(bytes.fromhex("377abcaf271c"), pos + 1)
            if pos < 0:
                raise ValueError("Pinned NSIS application payload missing")
            if pos + 32 > len(contents):
                continue
            offset, size = struct.unpack_from("<QQ", contents, pos + 12)
            end = pos + 32 + offset + size
            if (
                end <= len(contents)
                and hashlib.sha256(memoryview(contents)[pos:end]).hexdigest()
                == PAYLOAD_SHA
            ):
                archive.write_bytes(memoryview(contents)[pos:end])
                break
        del contents
        package = stage / "package"
        subprocess.run(
            [
                str(args.sevenzip.resolve()),
                "x",
                "-y",
                f"-o{package}",
                str(archive),
                r"resources\*",
            ],
            check=True,
        )
        dest = stage / "layout"
        dest.mkdir()
        resources = package / "resources"
        expand_asar(resources, dest)
        for name in ("branding", "renderer-licenses", "ai-runtime"):
            shutil.copytree(resources / name, dest / name)
        for name, (url, expected) in REQUIRED.items():
            file = stage / name
            if args.downloads:
                shutil.copyfile(args.downloads / name, file)
            else:
                with (
                    urllib.request.urlopen(url, timeout=120) as response,
                    file.open("wb") as stream,
                ):
                    shutil.copyfileobj(response, stream)
            verify(file, expected)
            if name == "sqlite.tar.gz":
                with tarfile.open(file, mode="r:gz") as tar:
                    entry = next(
                        x
                        for x in tar
                        if x.name.lstrip("./") == "build/Release/better_sqlite3.node"
                        and x.isfile()
                    )
                    with (
                        tar.extractfile(entry) as source,
                        (
                            dest
                            / "node_modules/better-sqlite3/build/Release/better_sqlite3.node"
                        ).open("wb") as target,
                    ):
                        shutil.copyfileobj(source, target)
            else:
                shutil.copyfile(file, dest / name)
        dest.rename(output)
    files = [f for f in output.rglob("*") if f.is_file()]
    print(
        json.dumps({"files": len(files), "bytes": sum(f.stat().st_size for f in files)})
    )


if __name__ == "__main__":
    main()
