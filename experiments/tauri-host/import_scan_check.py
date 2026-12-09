"""Paired offline import, thumbnail generation and rescan on extracted Windows builds.

Pass the ordinary private four-image seed used by paired_run.py. All mutations
take place on generated copies in a new output directory.
"""
import argparse
import hashlib
import json
import os
from pathlib import Path
import shutil
import statistics
import time

from PIL import Image
from dialog_check import selected_call
from paired_page import page_session, wait_for
from paired_run import sample


FORMATS = ("jpeg", "png", "webp", "gif", "tiff", "avif")
BAD = "损坏.jpg"


def make_images(folder):
    folder.mkdir()
    for i in range(36):
        directory = folder / ("一层/二层" if i % 2 else "封面")
        directory.mkdir(parents=True, exist_ok=True)
        fmt = FORMATS[i % len(FORMATS)]
        path = directory / f"画册-{i:02d}.{fmt}"
        image = Image.linear_gradient("L").resize((513 + i * 3, 374 + i)).convert("RGB")
        image.paste((120 + i, 55, 17), (9, 10, 90, 85))
        kwargs = {}
        if fmt == "jpeg":
            exif = Image.Exif()
            exif[274] = 6
            kwargs["exif"] = exif
        image.save(path, **kwargs)
        os.utime(path, (1000000000, 1000000000))
    (folder / BAD).write_bytes(b"invalid input for the synthetic image decoder case")
    (folder / "说明.txt").write_text("留在图库目录的文本文件", encoding="utf8")
    hidden = folder / ".ignored"
    hidden.mkdir()
    shutil.copy2(next(folder.rglob("*.png")), hidden / "unlisted.png")


def scenario(template):
    def exercise(port, mode, desktop, pid, run):
        gallery = run / "新图库"
        shutil.copytree(template, gallery)
        with page_session(port, mode) as (js, _):
            wait_for(lambda: js("!!document.querySelector('.if-card-image-button')"), bool, "seed gallery")

            def invoke(method, payload=None):
                return js("imageFinder.invoke(..." + json.dumps([method, payload or {}]) + ")")

            def measure(method, payload):
                start = time.perf_counter()
                value = invoke(method, payload)
                return value, round(1000 * (time.perf_counter() - start), 2)

            root = selected_call(js, desktop, pid, "library.add", gallery)
            assert Path(root["path"]) == gallery
            query = {"filter": {"rootIds": [root["id"]]}, "sort": "name", "limit": 100}
            scan = {"rootId": root["id"]}
            initial, scan_ms = measure("library.scan", scan)
            assert initial["complete"] and initial["discovered"] == 37 and not initial["errors"], initial
            processed, images_ms = measure("images.processPending", {"limit": 100})
            assert processed == {"processed": 36, "failed": 1}, processed
            cache_path = Path(invoke("cache.status")["directory"])
            assert cache_path == run / "profile" / ".image-finder-cache"
            items = invoke("files.query", query)["items"]
            assert len(items) == 37
            features = {}
            for f in items:
                name = f["relativePath"].replace("\\", "/")
                if name == BAD:
                    assert not f["thumbnailKey"] and invoke("files.detail", {"fileId": f["id"]})["processing"]["status"] == "error"
                    continue
                thumb = cache_path / f["thumbnailKey"]
                with Image.open(thumb) as image:
                    image.load()
                    features[name] = [f["format"], f["width"], f["height"], list(image.size),
                                      hashlib.sha256(thumb.read_bytes()).hexdigest()]
            expected = {p.relative_to(gallery).as_posix() for p in gallery.rglob("*")
                        if p.suffix[1:] in FORMATS and not any(part.startswith(".") for part in p.relative_to(gallery).parts)}
            assert set(features) == expected
            idle, rescan_ms = measure("library.scan", scan)
            assert idle["complete"] and not any(idle[k] for k in ("changed", "added", "missing"))
            no_work = invoke("images.processPending", {"limit": 100})
            assert no_work["processed"] == 0

            # Repair the broken file and remove a different member, then rescan the same registered folder.
            repair = gallery / BAD
            shutil.copyfile(next(gallery.rglob("*.jpeg")), repair)
            os.utime(repair, (1000000300, 1000000300))
            removed = next(gallery.rglob("*.gif"))
            removed_name = removed.relative_to(gallery).as_posix()
            removed.unlink()
            delta = invoke("library.scan", scan)
            assert delta["complete"] and delta["missing"] == 1 and delta["changed"] == 1, delta
            assert invoke("images.processPending", {"limit": 100}) == {"processed": 1, "failed": 0}
            repaired = next(f for f in invoke("files.query", query)["items"] if f["relativePath"] == BAD)
            old_id = next(f["id"] for f in items if f["relativePath"] == BAD)
            assert repaired["id"] == old_id and repaired["thumbnailKey"]
            missing = invoke("files.query", {**query, "filter": {**query["filter"], "missing": True}})
            assert [f["relativePath"].replace("\\", "/") for f in missing["items"]] == [removed_name]
            signature = hashlib.sha256(json.dumps(features, sort_keys=True, ensure_ascii=False).encode()).hexdigest()
            return {"scan_ms": scan_ms, "process_ms": images_ms, "rescan_ms": rescan_ms, "signature": signature,
                    "valid": len(features), "repaired": True, "missing": missing["total"]}
    return exercise


def main():
    p = argparse.ArgumentParser(description=__doc__)
    for name in ("electron", "tauri", "seed", "out"):
        p.add_argument("--" + name, type=lambda s: Path(s).resolve(), required=True)
    p.add_argument("--pairs", type=int, default=4)
    args = p.parse_args()
    args.out.mkdir(parents=True, exist_ok=False)
    template = args.out / "template"
    make_images(template)
    rows = []
    for pair in range(args.pairs + 1):
        for mode in (("electron", "tauri") if pair % 2 == 0 else ("tauri", "electron")):
            result = sample(mode, getattr(args, mode), args.seed, args.out / f"{pair}-{mode}",
                            scenario=scenario(template), foreground_timing=True)
            rows.append({"pair": pair, "warmup": pair == 0, "mode": mode, **result})
            print(json.dumps(rows[-1]), flush=True)
    assert len({r["signature"] for r in rows}) == 1, "Thumbnail bytes or catalog metadata differed"
    medians = {mode: {k: statistics.median(r[k] for r in rows if r["mode"] == mode and not r["warmup"])
                      for k in ("scan_ms", "process_ms", "rescan_ms")} for mode in ("electron", "tauri")} if args.pairs else {}
    (args.out / "results.json").write_text(json.dumps({"medians": medians, "rows": rows}, indent=2), encoding="utf8")


if __name__ == "__main__":
    main()
