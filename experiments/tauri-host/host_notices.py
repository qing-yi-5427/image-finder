"""Collect notices from the pinned crates that Cargo selected for the Windows host."""
import hashlib
import json
import os
from pathlib import Path
import subprocess


def write_notices(host, destination):
    def cargo(*args):
        return subprocess.check_output([os.environ.get("CARGO", "cargo"), *args], cwd=host, encoding="utf-8")

    target = "x86_64-pc-windows-msvc"
    used = {tuple(line.split()[:2]) for line in cargo("tree", "--locked", "--offline", "--target", target,
            "--edges", "normal", "--prefix", "none", "--format", "{p}").splitlines()}
    packages = json.loads(cargo("metadata", "--format-version", "1", "--locked", "--offline",
                                "--filter-platform", target))["packages"]
    index = ["Third-party Rust components for the Image Finder Windows host", ""]
    documents = {}
    for pkg in sorted(packages, key=lambda p: (p["name"], p["version"])):
        if not pkg["source"] or (pkg["name"], "v" + pkg["version"]) not in used:
            continue
        root = Path(pkg["manifest_path"]).parent
        files = set()
        for entry in root.iterdir():
            if entry.name.lower().startswith(("license", "licence", "copying", "notice", "copyright")):
                if entry.is_file():
                    files.add(entry)
                elif entry.is_dir():
                    files.update(p for p in entry.rglob("*") if p.is_file())
        if pkg["license_file"]:
            files.add(root / pkg["license_file"])
        references = []
        for file in sorted(files):
            notice = file.read_text(encoding="utf-8-sig", errors="replace").strip()
            if not notice:
                continue
            key = hashlib.sha256(notice.encode()).hexdigest()[:16]
            documents[key] = notice
            references.append(key)
        index.append(f'{pkg["name"]} {pkg["version"]}  {pkg["license"] or ""}  {", ".join(references)}')
    index.extend(f"\n[{key}]\n{text}" for key, text in sorted(documents.items()))
    destination.write_text("\n".join(index) + "\n", encoding="utf-8")
