"""Verify cache relocation and managed AI storage without downloading or loading models."""
import argparse
import hashlib
import json
from pathlib import Path

from dialog_check import selected_call
from paired_page import page_session, wait_for
from paired_run import sample


def cache_files(directory):
    return {p.name: hashlib.sha256(p.read_bytes()).hexdigest() for p in directory.glob("*.webp")}


def relocate(port, mode, desktop, pid, run):
    with page_session(port, mode) as (js, _):
        wait_for(lambda: js("document.querySelectorAll('.if-gallery-card img').length"), lambda v: v == 4, "gallery")
        current = js("window.imageFinder.invoke('ai.environment')")
        home = run / "profile" / "ai-runtime"
        assert current["cleanupSupported"] and Path(current["home"]) == home
        assert (home / "ai-install.mjs").is_file()
        cache = run / "profile" / ".image-finder-cache"
        expected = cache_files(cache)
        assert len(expected) == 4
        parent = run / "独立设置"
        parent.mkdir()
        changed = selected_call(js, desktop, pid, "cache.select", parent)
        assert not changed["error"] and Path(changed["directory"]) == parent / ".image-finder-cache"
        assert cache_files(Path(changed["directory"])) == expected
        sample = home / "models" / "storage-fixture.bin"
        sample.parent.mkdir(exist_ok=True)
        sample.write_bytes(b"isolated fake AI model" * 100)
        ai_parent = run / "模型位置"
        ai_parent.mkdir()
        selected = selected_call(js, desktop, pid, "ai.environmentSelect", ai_parent)
        target = Path(selected["directory"])
        assert target == ai_parent / ".image-finder-ai"
        assert (target / "models" / sample.name).read_bytes() == sample.read_bytes()
        (target / "keep.txt").write_text("user file", encoding="utf8")
        assert js("window.imageFinder.invoke('ai.environment')")["cleanupSupported"]
        return {"verifiedThumbnails": len(expected), "managedAiMigrated": True}


def restart(port, mode, desktop, pid, run):
    with page_session(port, mode) as (js, _):
        wait_for(lambda: js("typeof window.imageFinder?.invoke"), lambda v: v == "function", "application bridge")
        parent = run / "独立设置"
        ai = js("window.imageFinder.invoke('ai.environment')")
        assert ai["cleanupSupported"] and Path(ai["home"]) == run / "模型位置" / ".image-finder-ai"
        cache = js("window.imageFinder.invoke('cache.status')")
        assert Path(cache["directory"]) == parent / ".image-finder-cache"
        result = js("window.imageFinder.invoke('ai.environmentClear')")
        assert result["clearedBytes"] >= len(b"isolated fake AI model" * 100)
        assert not (Path(ai["home"]) / "models" / "storage-fixture.bin").exists()
        assert (Path(ai["home"]) / "keep.txt").read_text(encoding="utf8") == "user file"
        assert (run / "profile" / "ai-runtime" / "models" / "storage-fixture.bin").is_file()
        return {"preferencesReopened": True, "unrelatedFilePreserved": True}


if __name__ == "__main__":
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument("mode", choices=["electron", "tauri"])
    for name in ("exe", "seed", "out"):
        p.add_argument(name, type=lambda s: Path(s).resolve())
    a = p.parse_args()
    for i, scenario in enumerate([relocate, restart]):
        print(json.dumps(sample(a.mode, a.exe, a.seed, a.out, scenario=scenario, managed_ai=True,
                                start_paused=(i == 0), resume_test_profile=(i > 0))))
