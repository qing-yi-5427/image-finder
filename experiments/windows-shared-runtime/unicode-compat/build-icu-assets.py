"""Build the x64 ICU DLLs and notices used by the shared-runtime experiment.

Run with Python 3.11+ and 7-Zip. Supply Electron 41.10.7's icudtl.dat,
Unicode's icu4c-77_1-Win64-MSVC2022.zip and a VS 2022 Build Tools installation.
Only the Chromium license is fetched when --chromium-license is omitted.
"""
import argparse
import base64
import hashlib
import os
from pathlib import Path
import shutil
import subprocess
import tempfile
import urllib.request
import xml.etree.ElementTree as ET


SDK_URL = "https://github.com/unicode-org/icu/releases/download/release-77-1/icu4c-77_1-Win64-MSVC2022.zip"
CHROMIUM_LICENSE = (
    "https://chromium.googlesource.com/chromium/deps/icu/+/"
    "a86a32e67b8d1384b33f8fa48c83a6079b86f8cd/LICENSE?format=TEXT"
)
SHA = {
    "sdk": "6b62471ed2895959d6a85c64c58572ac677734547fe8383e6e3fd706a06dc3fa",
    "electron": "1cf67874b5a87a8363a86fb3f81e3cbbed54d389062dab8fb52308d5cf8c8612",
    "subset": "b1d658baec6055388cd02abb48d34f67efa39b39710fb65665f687e4329abbd2",
    "chromium": "451167c55c0fa447cc2d5632714f5e3c567fe4f1e1badefab2c1333852198aca",
    "redist": "cc0ff0eb1dc3f5188ae6300faef32bf5beeba4bdd6e8e445a9184072096b713b",
    "redist-list": "da53b097e02b08e0fc69706102a60bc384fe756426ae4dc4a855e96f95cb2b9c",
    "msvcp140.dll": "0f885b509a685d2bbfa652fed26b5fb31d88fbdab0a978c641d1c7b8aa460aa9",
    "vcruntime140_1.dll": "1f2d41c4aa5db0bc33ebf7b66d72943a817d7ce6cbe880502a9403823633093f",
    "vcruntime140.dll": "d5e4d9a3e835fa679450145d6a7d94e36573a509317111904d9b3712c30d9066",
}
KEEP = {
    "nfkc.nrm", "coll/res_index.res", "coll/root.res", "coll/ucadata.icu",
    "coll/zh.res", "coll/zh_CN.res", "coll/zh_Hans.res", "coll/zh_Hans_CN.res",
}


def verify(path, key):
    with path.open("rb") as file:
        digest = hashlib.file_digest(file, "sha256").hexdigest()
    if digest != SHA[key]:
        raise ValueError(f"Unexpected SHA-256 for {path}: {digest}")
    return path


def main():
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument("--icu-sdk", type=Path, required=True, help=SDK_URL)
    p.add_argument("--electron-data", type=Path, required=True)
    p.add_argument("--vs-root", type=Path, required=True)
    p.add_argument("--out", type=Path, required=True, help="New directory on the destination volume")
    p.add_argument("--sevenzip", type=Path, default=Path(r"C:\Program Files\7-Zip\7z.exe"))
    p.add_argument("--chromium-license", type=Path, help="Previously decoded upstream LICENSE")
    args = p.parse_args()
    dest = args.out.resolve()
    if dest.exists():
        raise FileExistsError(dest)
    dest.parent.mkdir(parents=True, exist_ok=True)
    vs = args.vs_root.resolve()
    redist = vs / "VC/Redist/MSVC/14.44.35112"
    linker = vs / "VC/Tools/MSVC/14.44.35207/bin/Hostx64/x64/link.exe"
    installer = verify(redist / "vc_redist.x64.exe", "redist")
    sdk = verify(args.icu_sdk.resolve(), "sdk")
    data = verify(args.electron_data.resolve(), "electron")
    with tempfile.TemporaryDirectory(prefix="icu77-build-", dir=dest.parent) as scratch:
        work = Path(scratch)
        output = work / "out"
        output.mkdir()
        tools = work / "bin64"
        sevenzip = args.sevenzip.resolve()
        subprocess.run([sevenzip, "x", sdk, "bin64/*.dll", "bin64/icupkg.exe",
                        "bin64/genccode.exe", "LICENSE", "-y", "-bso0"], cwd=work, check=True)
        # icupkg checks the input basename against the package table of contents.
        full = work / "input" / "icudt77l.dat"
        full.parent.mkdir()
        shutil.copyfile(data, full)
        icupkg = tools / "icupkg.exe"
        items = subprocess.check_output([icupkg, "--ignore-deps", "-l", full], text=True).splitlines()
        if not KEEP.issubset(items):
            raise ValueError("Required collation or normalization data is missing")
        remove = work / "remove.txt"
        remove.write_text("\n".join(item for item in items if item not in KEEP) + "\n", encoding="ascii")
        subset = work / "icudt77l.dat"
        subprocess.run([icupkg, "-r", remove, full, subset], check=True)
        verify(subset, "subset")
        subprocess.run([tools / "genccode.exe", "-o", "-e", "icudt77", subset.name], cwd=work, check=True)
        subprocess.run([linker, "/nologo", "/dll", "/noentry", "/machine:x64", "/Brepro",
                        "/out:icudt77.dll", "icudt77l_dat.obj"], cwd=work, check=True)
        shutil.copyfile(work / "icudt77.dll", output / "icudt77.dll")
        for dll in ("icuin77.dll", "icuuc77.dll"):
            shutil.copyfile(tools / dll, output / dll)
        shutil.copyfile(work / "LICENSE", output / "ICU-LICENSE.txt")
        notice = output / "Chromium-ICU-LICENSE.txt"
        if args.chromium_license:
            shutil.copyfile(args.chromium_license, notice)
        else:
            with urllib.request.urlopen(CHROMIUM_LICENSE, timeout=30) as response:
                notice.write_bytes(base64.b64decode(response.read()))
        verify(notice, "chromium")
        for dll in ("msvcp140.dll", "vcruntime140.dll", "vcruntime140_1.dll"):
            shutil.copyfile(verify(redist / "x64/Microsoft.VC143.CRT" / dll, dll), output / dll)
        shutil.copyfile(verify(vs / "Licenses/2052/Redist.txt", "redist-list"),
                        output / "Microsoft-VC-Redist-list.txt")
        resources = work / "redist-notices"
        resources.mkdir()
        subprocess.run([sevenzip, "x", installer, "0", "u4", "u28", "-bso0"], cwd=resources, check=True)
        files = {item.get("FilePath"): item.get("SourcePath")
                 for item in ET.parse(resources / "0").getroot().iter()}
        for path, name in [("license.rtf", "Microsoft-VC-Redist-License.rtf"),
                           (r"2052\license.rtf", "Microsoft-VC-Redist-License.zh-CN.rtf")]:
            shutil.copyfile(resources / files[path], output / name)
        os.rename(output, dest)


if __name__ == "__main__":
    main()
