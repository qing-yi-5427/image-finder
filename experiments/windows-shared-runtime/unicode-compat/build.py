"""Build the Node-API adapter in a new copy of the 0.2.28 shared-runtime experiment."""
import argparse
import hashlib
from pathlib import Path
import shutil
import subprocess
import sys
import tarfile
import tempfile
import zipfile


def verify(file, sha256):
    with file.open("rb") as stream:
        if hashlib.file_digest(stream, "sha256").hexdigest() != sha256:
            raise ValueError(f"Input SHA-256 mismatch for {file.name}")


def replace_once(file, old, new):
    text = file.read_text(encoding="utf8")
    if text.count(old) != 1:
        raise ValueError(f"Unexpected 0.2.28 source in {file.name}")
    file.write_bytes(('import legacy from "../../../compat/legacy-intl.cjs";\n' + text.replace(old, new)).encode())


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("layout", type=Path, help="output of make-node-layout.py")
    parser.add_argument("output", type=Path, help="new output outside the original layout")
    for name in ["icu-sdk", "electron-data", "vs-root", "node-headers", "node-lib"]:
        parser.add_argument("--" + name, required=True, type=Path)
    parser.add_argument("--sevenzip", type=Path, default=Path(r"C:\Program Files\7-Zip\7z.exe"))
    parser.add_argument("--chromium-license", type=Path, help="offline copy of Chromium's ICU LICENSE")
    args = parser.parse_args()
    layout, output = args.layout.resolve(), args.output.resolve()
    if output.exists() or not output.parent.is_dir() or output.is_relative_to(layout):
        raise ValueError("Provide a new output outside the base layout")
    verify(args.node_headers, "6c7d41d83c3481d2301115b8ce4a44b7d4fbfa52859b1aac14f445d460137887")
    verify(args.node_lib, "589684168a73547ca47cd22d76a4e465ef561abe89fb1b2b23fe35bbe857d505")
    source = Path(__file__).resolve().parent
    with tempfile.TemporaryDirectory(prefix="image-finder-compat-", dir=output.parent) as temp:
        work = Path(temp)
        result = work / "layout"
        shutil.copytree(layout, result)
        compat = result / "compat"
        assets = [sys.executable, source / "build-icu-assets.py", "--out", compat,
                  "--icu-sdk", args.icu_sdk.resolve(), "--electron-data", args.electron_data.resolve(),
                  "--vs-root", args.vs_root.resolve(), "--sevenzip", args.sevenzip.resolve()]
        if args.chromium_license:
            assets.extend(["--chromium-license", args.chromium_license.resolve()])
        subprocess.run(assets, check=True)
        with zipfile.ZipFile(args.icu_sdk) as sdk:
            for name in sdk.namelist():
                if name.startswith("include/unicode/") or name in ("lib64/icuin.lib", "lib64/icuuc.lib"):
                    sdk.extract(name, work / "sdk")
        with tarfile.open(args.node_headers) as headers:
            headers.extractall(work, filter="data")
        sdk = work / "sdk"
        subprocess.run(["cl.exe", "/nologo", "/std:c++17", "/utf-8", "/EHsc", "/O2", "/MT", "/LD",
                        "/I", work / "node-v24.18.0/include/node", "/I", sdk / "include",
                        source / "legacy-intl.cc", "/link", args.node_lib.resolve(),
                        sdk / "lib64/icuin.lib", sdk / "lib64/icuuc.lib",
                        "/Brepro", f"/OUT:{compat / 'legacy-intl.node'}",
                        f"/IMPLIB:{work / 'addon.lib'}"], cwd=work, check=True)
        (compat / "legacy-intl.cjs").write_bytes(b'module.exports = require("./legacy-intl.node");\n')
        core = result / "dist/src/core"
        replace_once(core / "directories.js", 'new Intl.Collator("zh-CN", { numeric: true })', "legacy")
        replace_once(core / "catalog.js", 's.normalize("NFKC").trim().toLocaleLowerCase("und")',
                     "legacy.lower(legacy.nfkc(s).trim())")
        probe = "const u=require('./compat/legacy-intl.cjs'); if (!(u.compare('囍','鱚') < 0 && u.lower(u.nfkc('꟱')) === '꟱')) process.exit(1)"
        subprocess.run([result / "node.exe", "-e", probe], cwd=result, check=True)
        result.rename(output)


if __name__ == "__main__":
    main()
