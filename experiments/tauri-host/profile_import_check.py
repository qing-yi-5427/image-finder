"""Round trip a private four-image Electron 0.2.28 library through the shipped importer."""
import argparse
import hashlib
import json
import os
from pathlib import Path
import shutil
import sqlite3
import subprocess

from paired_page import page_session, wait_for
from paired_run import sample


DISPLAY = {"theme": "light", "layout": "grid", "density": "comfortable", "sidebar": 265, "thumb": 260}


def manifest(root):
    files = {}
    for file in root.rglob("*"):
        if file.is_file():
            with file.open("rb") as stream:
                digest = hashlib.file_digest(stream, "sha256").hexdigest()
            meta = file.stat()
            files[file.relative_to(root).as_posix()] = (meta.st_size, meta.st_mtime_ns, digest)
    return files


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    for name in ("seed", "electron", "tauri", "out"):
        parser.add_argument("--" + name, required=True, type=lambda s: Path(s).resolve())
    opts = parser.parse_args()
    out = opts.out
    out.mkdir(parents=True, exist_ok=False)
    roaming = out / "roaming"
    roaming.mkdir()
    source = roaming / "image-finder"
    default = out / "default-local"
    default.mkdir()
    dest = default / "Image Finder Tauri Probe"
    previous = out / "electron"
    runtime = opts.tauri.parent / "backend"
    exe = runtime / "node.exe"

    def store(port, mode, *_):
        with page_session(port, mode) as (js, _):
            wait_for(lambda: js("!!document.querySelector('.if-window-controls button')"), bool, "Electron UI")
            js("Object.entries(" + json.dumps(DISPLAY) + ").forEach(([k,v]) => localStorage.setItem('image-finder.'+k,JSON.stringify(v))); true")
            js("localStorage.setItem('fixture-private', 'synthetic excluded value'); true")
        return {}

    # sample always supplies BOTH --user-data-dir and --data-dir for Electron.
    sample("electron", opts.electron, opts.seed, previous, scenario=store)
    shutil.copytree(previous / "profile", source)
    catalog = source / "catalog"
    shutil.copytree(previous / "catalog", catalog)
    cache = out / "managed" / ".image-finder-cache"
    shutil.copytree(source / ".image-finder-cache", cache)
    ai = cache.parent / ".image-finder-ai"
    (ai / "models").mkdir(parents=True)
    (ai / "models/fixture.bin").write_bytes(b"private-migration-test-model")
    (ai / ".image-finder-managed.json").write_bytes(b'{"appId":"local.imagefinder.app","schema":1}\n')
    (ai / "unmanaged.txt").write_text("excluded")
    for file, directory in [("ai-location.json", ai), ("cache-location.json", cache)]:
        (source / file).write_text(json.dumps({"schema": 1, "directory": str(directory)}))
    (source / "task-power.json").write_text('{"enabled":true}')
    (catalog / "saucenao-key.encrypted").write_bytes(b"synthetic-opaque-not-a-key")
    (source / "Partitions/private-fixture").mkdir(parents=True)
    (source / "Partitions/private-fixture/sentinel").write_text("not copied")
    (catalog / "backups").mkdir(exist_ok=True)
    shutil.copyfile(catalog / "catalog.sqlite", catalog / "backups/before-dot-directories-test.sqlite")
    (catalog / "backups/user-owned.txt").write_text("not copied")

    def migrate(*arguments, expect=True):
        env = dict(os.environ, APPDATA=str(roaming), LOCALAPPDATA=str(default))
        env.pop("IMAGE_FINDER_PROBE_DATA", None)
        action = subprocess.run([exe, runtime / "import-electron.mjs", *map(str, arguments)], env=env,
                                capture_output=True, encoding="utf8", timeout=45)
        if expect:
            assert not action.returncode, action.stderr
            return json.loads(action.stdout)
        assert action.returncode, "expected the importer to refuse this target"

    def rows(root):
        with sqlite3.connect((root / "catalog/catalog.sqlite").as_uri() + "?mode=ro", uri=True) as db:
            return db.execute("select id,favorite,rating,thumbnail_key from files order by id").fetchall()

    source_db = sqlite3.connect(catalog / "catalog.sqlite")
    try:
        source_db.execute("pragma journal_mode=WAL")
        source_db.execute("pragma wal_autocheckpoint=0")
        item = source_db.execute("select min(id) from files").fetchone()[0]
        source_db.execute("update files set favorite=1,rating=4 where id=?", (item,))
        source_db.commit()
        expected = source_db.execute("select id,favorite,rating,thumbnail_key from files order by id").fetchall()
        assert (catalog / "catalog.sqlite-wal").stat().st_size > 32
        before = [manifest(p) for p in (source, cache.parent, opts.seed / "images")]
        assert migrate("--use-default-electron-profile")["queuedThumbnails"] == 0
        assert rows(dest) == expected
        assert json.loads((dest / "profile/imported-display.json").read_text()) == DISPLAY
        assert not (dest / "profile/Local Storage").exists() and not (dest / "profile/Partitions").exists()
        assert not (dest / "catalog/saucenao-key.encrypted").exists()
        assert not (dest / "catalog/backups/user-owned.txt").exists()
        assert (dest / "catalog/backups/before-dot-directories-test.sqlite").is_file()
        assert (dest / "profile/ai-runtime/models/fixture.bin").read_bytes() == (ai / "models/fixture.bin").read_bytes()
        assert not (dest / "profile/ai-runtime/unmanaged.txt").exists()
        assert len(list((dest / "profile/.image-finder-cache").glob("*.webp"))) == 4
        assert not (dest / "profile/cache-location.json").exists() and not (dest / "profile/ai-location.json").exists()
        assert migrate("--use-default-electron-profile")["alreadyImported"]
        sparse = out / "regenerate"
        assert migrate("--source", source, "--destination", sparse, "--skip-ai", "--skip-cache")["queuedThumbnails"] == 4
        assert all(not r[3] for r in rows(sparse)) and not (sparse / "profile/ai-runtime").exists()
        assert not any((sparse / "profile/.image-finder-cache").iterdir())
        migrate("--source", source, "--destination", sparse, expect=False)
        migrate("--source", source, "--destination", previous, expect=False)
        migrate("--source", source, "--destination", source / "must-not-write", expect=False)
        for owned in (opts.seed / "images", cache, ai):
            modified = owned.stat().st_mtime_ns
            migrate("--source", source, "--destination", owned / "must-not-write", expect=False)
            assert owned.stat().st_mtime_ns == modified
        broken = out / "broken"
        broken.mkdir()
        (broken / "catalog.sqlite").write_bytes(b"synthetic-corrupt-catalog")
        failed = out / "not-published"
        migrate("--source", source, "--catalog", broken, "--destination", failed, expect=False)
        assert not failed.exists()
        assert not list(out.rglob(".image-finder-import-*"))
        assert before == [manifest(p) for p in (source, cache.parent, opts.seed / "images")]
    finally:
        source_db.close()

    stable = [manifest(p) for p in (source, cache.parent, opts.seed / "images")]
    def view(expected_theme, change=False):
        def check(port, mode, *_):
            with page_session(port, mode) as (js, _):
                theme = wait_for(lambda: js("document.querySelector('.if-app')?.dataset.theme"), bool, "theme")
                assert theme == expected_theme, theme
                settings = js("Object.fromEntries(" + json.dumps(list(DISPLAY)) +
                              ".map(k=>[k,JSON.parse(localStorage.getItem('image-finder.'+k))]))")
                assert settings == {**DISPLAY, "theme": expected_theme}, settings
                assert js("localStorage.getItem('fixture-private')") is None
                images = wait_for(lambda: js("Array.from(document.querySelectorAll('.if-virtual-canvas .if-art img')).map(i=>i.naturalWidth)"),
                                  lambda a: len(a) == 4 and all(a), "four decoded thumbnails")
                info = js("window.imageFinder.invoke('files.detail',{fileId:" + json.dumps(item) + "})")
                assert info["favorite"] and info["rating"] == 4
                assert js("window.imageFinder.invoke('power.get',{}).then(x=>x.enabled)")
                assert js("window.imageFinder.invoke('network.status',{}).then(x=>x.proxy.proxyRules)") == "127.0.0.1:9"
                assert Path(js("window.imageFinder.invoke('cache.status',{}).then(x=>x.directory)")) == dest / "profile/.image-finder-cache"
                if change:
                    js("""localStorage.setItem('image-finder.theme', '"dark"'); true""")
                return {"theme": theme, "decoded": len(images), "power": True, "favorite": True, "rating": 4}
        return check

    first = sample("tauri", opts.tauri, opts.seed, dest, scenario=view("light", True),
                   resume_test_profile=True, start_paused=False)
    assert migrate("--use-default-electron-profile")["alreadyImported"]
    second = sample("tauri", opts.tauri, opts.seed, dest, scenario=view("dark"),
                    resume_test_profile=True, start_paused=False)
    def regenerated(port, mode, *_):
        with page_session(port, mode) as (js, _):
            wait_for(lambda: len(list((sparse / "profile/.image-finder-cache").glob("*.webp"))),
                     lambda count: count == 4, "rebuild from the original images", timeout=30)
            assert js("window.imageFinder.invoke('files.detail',{fileId:" + json.dumps(item) + "}).then(x=>x.rating)") == 4
        return {}
    sample("tauri", opts.tauri, opts.seed, sparse, scenario=regenerated,
           resume_test_profile=True, start_paused=False)
    assert all(row[3] for row in rows(sparse))
    assert stable == [manifest(p) for p in (source, cache.parent, opts.seed / "images")]
    print(json.dumps({"sqliteRows": len(expected), "committedWal": True, "readOnlySource": True,
                      "skipQueued": 4, "skipRebuilt": 4, "first": first, "restart": second}))


if __name__ == "__main__":
    main()
