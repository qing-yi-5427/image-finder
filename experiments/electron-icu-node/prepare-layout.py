"""Replace the stock runtime in a clean make-node-layout.py output."""

import argparse
from pathlib import Path
import shutil
import subprocess
import tempfile

from build import verify


parser = argparse.ArgumentParser(description=__doc__)
for name in ("plain", "node", "icu-license"):
    parser.add_argument("--" + name, required=True, type=lambda x: Path(x).resolve(strict=True))
parser.add_argument("--out", required=True, type=lambda x: Path(x).resolve())
args = parser.parse_args()
if args.out.exists() or args.out.is_relative_to(args.plain) or (args.plain / "compat").exists():
    raise ValueError("Use the original Node layout and a new destination outside it")
verify(args.plain / "node.exe", "9a4eb5f1c29c6a2e93852ead46b999e284a6a5ca8bab4d4e241d587d025a52de")
verify(args.plain / "NODE-LICENSE", "148eacf7863ef4329224a29398623077200a27194aa075569faf4a0a85566ca5")
# The ICU source LICENSE and the Chromium ICU data notice at the pinned revision
# are byte-for-byte identical. Preserve both attributions in the installed tree.
verify(args.icu_license, "451167c55c0fa447cc2d5632714f5e3c567fe4f1e1badefab2c1333852198aca")
subprocess.run([args.node, "-e", """
    const v = process.versions;
    if (v.node !== '24.18.0' || v.modules !== '137' || v.icu !== '77.1') process.exit(1);
    if ('囍'.localeCompare('鱚') >= 0 || '꟱'.normalize('NFKC') !== '꟱' ||
        '\uA7CE'.toLowerCase() !== '\uA7CE') process.exit(2);
"""], check=True)
with tempfile.TemporaryDirectory(prefix="node-layout-", dir=args.out.parent) as temp:
    stage = Path(temp) / "backend"
    stage.mkdir()
    for name in ("ai-runtime", "branding", "dist", "node_modules", "renderer-licenses", "resources"):
        shutil.copytree(args.plain / name, stage / name)
    for name in ("NODE-LICENSE", "package.json", "THIRD_PARTY_NOTICES.md"):
        shutil.copyfile(args.plain / name, stage / name)
    shutil.copyfile(args.node, stage / "node.exe")
    licenses = stage / "compat"
    licenses.mkdir()
    for name in ("ICU-LICENSE.txt", "Chromium-ICU-LICENSE.txt"):
        shutil.copyfile(args.icu_license, licenses / name)
    with (stage / "THIRD_PARTY_NOTICES.md").open("a", encoding="utf-8") as file:
        file.write("\nThis Windows build uses Node.js 24.18.0 with ICU 77.1 and the ICU data "
                   "from Electron 41.10.7. See NODE-LICENSE and the notices in compat/.\n")
    sidecar = Path(__file__).resolve().parents[1] / "windows-shared-runtime" / "sidecar.mjs"
    shutil.copyfile(sidecar, stage / "sidecar.mjs")
    stage.rename(args.out)
