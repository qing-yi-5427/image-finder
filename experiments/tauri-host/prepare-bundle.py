"""Map the corrected x64 service layout into a Tauri NSIS bundle."""

import json
from pathlib import Path
import sys


layout = Path(sys.argv[1]).resolve(strict=True)
host = Path(__file__).resolve().parent
resources = {}
for name in (
    "ai-runtime", "branding", "compat", "dist/src", "node_modules", "renderer-licenses",
    "resources", "NODE-LICENSE", "node.exe", "package.json", "THIRD_PARTY_NOTICES.md",
):
    source = (layout / name).resolve(strict=True)
    resources[source.as_posix()] = "backend/" + name
sidecar = host.parent / "windows-shared-runtime" / "sidecar.mjs"
resources[sidecar.as_posix()] = "backend/sidecar.mjs"
output = host / "artifacts" / "bundle.json"
output.parent.mkdir(exist_ok=True)
output.write_text(json.dumps({"bundle": {"resources": resources}}, indent=2), encoding="utf-8")
