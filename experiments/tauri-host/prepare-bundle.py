"""Map the corrected x64 service layout into a Tauri NSIS bundle."""

import json
from pathlib import Path
import sys
from host_notices import write_notices


layout = Path(sys.argv[1]).resolve(strict=True)
host = Path(__file__).resolve().parent
resources = {}
for name in (
    "ai-runtime", "branding/image-finder.ico", "compat", "node_modules", "renderer-licenses",
    "resources", "NODE-LICENSE", "node.exe", "package.json", "THIRD_PARTY_NOTICES.md",
):
    source = (layout / name).resolve(strict=True)
    resources[source.as_posix()] = "backend/" + name
service = host.parents[1] / "dist" / "src"
if not (service / "core" / "service.js").is_file():
    raise SystemExit("Run npm run build at the repository root before packaging the catalog service.")
resources[service.as_posix()] = "backend/dist/src"
for name in ("sidecar.mjs", "media-server.mjs", "pixiv-session.mjs", "managed-ai.mjs", "sauce-submit.mjs", "native-files.mjs"):
    source = host.parent / "windows-shared-runtime" / name
    resources[source.resolve(strict=True).as_posix()] = "backend/" + name
importer = host.parent / "windows-shared-runtime" / "import-electron.mjs"
resources[importer.resolve(strict=True).as_posix()] = "backend/import-electron.mjs"
launcher = host / "Import Electron Library.cmd"
resources[launcher.resolve(strict=True).as_posix()] = launcher.name
output = host / "artifacts" / "bundle.json"
output.parent.mkdir(exist_ok=True)
notices = output.parent / "Rust-THIRD-PARTY-NOTICES.txt"
write_notices(host, notices)
resources[notices.as_posix()] = "backend/Rust-THIRD-PARTY-NOTICES.txt"
output.write_text(json.dumps({"bundle": {"resources": resources}}, indent=2), encoding="utf-8")
