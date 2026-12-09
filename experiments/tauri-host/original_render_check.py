"""Check actual gallery/viewer pixels for orientation, animation and multipage TIFF.

python original_render_check.py --electron ELECTRON_EXE --tauri TAURI_EXE --out NEW_DIR
Requires Python 3.11+, Pillow, websockets >=15 and pywin32. All images, catalogs
and browser profiles are created in --out. Screenshots, observations.json and
evidence.json are retained there. Optional --electron-installer/--tauri-installer
identify the packages containing the two supplied, unpacked executables.
"""
import argparse
import base64
import hashlib
import io
import json
import os
import statistics
import subprocess
import time
from pathlib import Path

from PIL import Image, ImageChops, ImageDraw
from paired_page import page_session, wait_for
from paired_run import sample


COLORS = {"red": (230, 35, 55), "green": (35, 190, 75), "blue": (45, 85, 220), "gold": (240, 200, 40)}
QUADS = ["red", "green", "blue", "gold"]
ROTATIONS = {6: ["blue", "red", "gold", "green"], 8: ["green", "gold", "red", "blue"]}
FRAME_MS = {"red": 500, "blue": 1200}
RAW_SIZE = (192, 120)

INDEX = """import path from "node:path";
import {pathToFileURL} from "node:url";
const root=process.argv[2], program=path.dirname(process.execPath);
const {ImageFinderService}=await import(pathToFileURL(path.join(program,"dist/src/core/service.js")));
const service=new ImageFinderService(path.join(root,"catalog"),{startPaused:true});
try {
  await service.invoke("cache.initialize",{directory:path.join(root,"profile",".image-finder-cache")});
  const r=await service.invoke("library.add",{directory:path.join(root,"images")});
  await service.invoke("library.scan",{rootId:r.id});
  await service.invoke("images.processPending",{limit:8});
  const stats=await service.invoke("system.stats",{});
  if(stats.local.images.ready!==4)throw Error("Expected four processed thumbnails");
} finally {await service.close()}
"""


def digest(file):
    with file.open("rb") as data:
        return hashlib.file_digest(data, "sha256").hexdigest()


def quadrants(names):
    w, h = RAW_SIZE
    image = Image.new("RGB", (w, h))
    draw = ImageDraw.Draw(image)
    for i, name in enumerate(names):
        x, y = i % 2 * (w // 2), i // 2 * (h // 2)
        draw.rectangle((x, y, x + w // 2 - 1, y + h // 2 - 1), fill=COLORS[name])
    return image


def make_seed(root, tauri):
    images = root / "images"
    images.mkdir(parents=True)
    for orientation in ROTATIONS:
        exif = Image.Exif()
        exif[274] = orientation
        quadrants(QUADS).save(images / f"exif-{orientation}.jpg", exif=exif, quality=98, subsampling=0)
    frames = [Image.new("RGB", RAW_SIZE, COLORS[name]) for name in FRAME_MS]
    frames[0].save(images / "unequal.gif", save_all=True, append_images=frames[1:],
                   duration=list(FRAME_MS.values()), loop=0, disposal=2)
    quadrants(QUADS).save(images / "two-pages.tiff", save_all=True,
                          append_images=[quadrants(list(reversed(QUADS)))], compression="tiff_lzw")
    for orientation in ROTATIONS:
        with Image.open(images / f"exif-{orientation}.jpg") as pic:
            assert pic.getexif()[274] == orientation and pic.size == RAW_SIZE
    with Image.open(images / "unequal.gif") as pic:
        assert pic.n_frames == 2 and pic.info["loop"] == 0
        for index, (name, duration) in enumerate(FRAME_MS.items()):
            pic.seek(index)
            assert pic.info["duration"] == duration and pic.convert("RGB").getpixel((15, 15)) == COLORS[name]
    with Image.open(images / "two-pages.tiff") as pic:
        assert pic.n_frames == 2
        for index, name in enumerate(("red", "gold")):
            pic.seek(index)
            assert pic.convert("RGB").getpixel((30, 30)) == COLORS[name]
    # The production scanner waits for recent writes to settle.
    for file in images.iterdir():
        os.utime(file, (0, 0))
    env = {k: v for k, v in os.environ.items() if not k.upper().startswith(("IMAGE_FINDER_", "WEBVIEW2_"))
           and k.upper() not in ("NODE_OPTIONS", "ELECTRON_RUN_AS_NODE")}
    for key, directory in (("TEMP", "tmp"), ("TMP", "tmp"), ("APPDATA", "roaming"),
                           ("LOCALAPPDATA", "local"), ("IMAGE_FINDER_AI_HOME", "ai")):
        location = root / directory
        location.mkdir(exist_ok=True)
        env[key] = str(location)
    env["IMAGE_FINDER_AI_BOOTSTRAP_DISABLED"] = "1"
    (root / "profile").mkdir()
    (root / "catalog").mkdir()
    subprocess.run([str(tauri.parent / "backend/node.exe"), "--input-type=module", "-", str(root)],
                   input=INDEX, text=True, env=env, cwd=root, check=True)
    return {f.name: digest(f) for f in sorted(images.iterdir())}


def screenshot(cdp, box):
    clip = {"x": box["x"], "y": box["y"], "width": box["w"], "height": box["h"], "scale": 1}
    reply = cdp("Page.captureScreenshot", {"format": "png", "fromSurface": True, "clip": clip})
    with Image.open(io.BytesIO(base64.b64decode(reply["data"]))) as img:
        return img.convert("RGB")


def color_at(img, x, y):
    pixel = img.getpixel((min(img.width - 1, int(x * img.width)), min(img.height - 1, int(y * img.height))))
    distances = {name: max(abs(a - b) for a, b in zip(pixel, color)) for name, color in COLORS.items()}
    closest = min(distances, key=distances.get)
    return (closest if distances[closest] <= 24 else "other"), pixel


def inspect_image(cdp, box, file):
    img = screenshot(cdp, box)
    img.save(file)
    samples = [color_at(img, x, y) for x, y in ((.25, .25), (.75, .25), (.25, .75), (.75, .75))]
    return {"natural": box.get("natural"), "paint_size": img.size, "quadrants": [s[0] for s in samples],
            "rgb": [s[1] for s in samples], "rgb_sha256": hashlib.sha256(img.tobytes()).hexdigest()}


GEOMETRY = """selector => {
    const n=document.querySelector(selector);
    if(!n || (n.tagName==='IMG' && (!n.complete || !n.naturalWidth)))return null;
    const r=n.getBoundingClientRect();
    if(r.width<1||r.height<1)return null;
    return {x:r.left,y:r.top,w:r.width,h:r.height,natural:n.tagName==='IMG'?[n.naturalWidth,n.naturalHeight]:null,
            text:n.innerText,title:n.getAttribute('title')};
}"""


def gif_loop(cdp, box, folder):
    center = {"x": box["x"] + box["w"]/2 - 8, "y": box["y"] + box["h"]/2 - 8, "w": 16, "h": 16}
    seen = set()
    captures = []
    started = time.perf_counter()
    while time.perf_counter() - started < 7.2:
        before = (time.perf_counter() - started) * 1000
        img = screenshot(cdp, center)
        after = (time.perf_counter() - started) * 1000
        color, pixel = color_at(img, .5, .5)
        if color not in seen:
            img.save(folder / f"gif-{color}.png")
            seen.add(color)
        captures.append((round(before, 2), round(after, 2), color, pixel))
        time.sleep(.025)
    runs = []
    for i, (_, _, color, _) in enumerate(captures):
        if not runs or runs[-1]["color"] != color:
            runs.append({"color": color, "first": i, "last": i})
        else:
            runs[-1]["last"] = i
    durations = {name: [] for name in FRAME_MS}
    brackets = []
    for run in runs[1:-1]:
        a, b = run["first"], run["last"]
        # Capture time lies within each call. A transition lies after the last
        # opposite-color capture and before the first capture of the new color.
        lo = max(0, captures[b][0] - captures[a][1])
        hi = captures[b + 1][1] - captures[a - 1][0]
        brackets.append([run["color"], round(lo), round(hi)])
        if run["color"] in durations:
            durations[run["color"]].append((lo + hi) / 2)
    medians = {c: round(statistics.median(values)) if values else None for c, values in durations.items()}
    return {"samples": len(captures), "colors_in_sequence": [r["color"] for r in runs],
            "fully_bracketed_dwell_ms": brackets, "median_midpoint_ms": medians,
            "largest_capture_ms": round(max(b - a for a, b, _, _ in captures)),
            "pixel_examples": {color: next(r[3] for r in captures if r[2] == color) for color in sorted(seen)}}


def scene(port, mode, desktop, pid, run):
    with page_session(port, mode) as (js, cdp):
        cdp("Emulation.setDeviceMetricsOverride", {"width": 1184, "height": 761, "deviceScaleFactor": 1, "mobile": False})
        wait_for(lambda: js("document.querySelectorAll('.if-gallery-card').length===4"), bool, "four private files")
        files = js("imageFinder.invoke('files.query',{}).then(r=>r.items.map(f=>({id:f.id,name:f.relativePath})))")
        cases = {}
        def geometry(selector):
            return js("(" + GEOMETRY + ")(" + json.dumps(selector) + ")")

        for item in sorted(files, key=lambda f: f["name"]):
            name, fid = item["name"], item["id"]
            card = '.if-gallery-card[data-file-id="' + fid + '"]'
            thumb = wait_for(lambda: geometry(card + " .if-art img"), bool, "thumbnail")
            initial = inspect_image(cdp, thumb, run / f"{name}-thumbnail.png")
            button = json.dumps(card + " .if-card-image-button")
            js(f"document.querySelector({button}).dispatchEvent(new MouseEvent('dblclick',{{bubbles:true}}));true")
            viewer = ".if-viewer-image-area"
            image_selector = viewer + ' img[src*="' + fid + '"][src*="variant=original"]'
            fallback = viewer + " .if-placeholder"
            def outcome():
                original = geometry(image_selector)
                if original:
                    return "rendered", original
                missing = geometry(fallback)
                return ("placeholder", missing) if missing else None
            status, box = wait_for(outcome, bool, name + " original")
            result = {"thumbnail": initial, "status": status, "catalog_id": fid}
            if status == "rendered":
                result["original"] = inspect_image(cdp, box, run / f"{name}-original.png")
                if name.endswith(".gif"):
                    result["animation"] = gif_loop(cdp, box, run)
            else:
                before = screenshot(cdp, box)
                before.save(run / f"{name}-first-failure.png")
                result.update(message=box["text"], retry_title=box["title"], fallback_rgb_sha256=hashlib.sha256(before.tobytes()).hexdigest())
                assert any(hi > lo for lo, hi in before.getextrema())
                js("""(() => {
                    const area=document.querySelector('.if-viewer-image-area');
                    window.retryOriginalSeen=false;
                    window.retryObserver=new MutationObserver(records=>{
                        for(const r of records)for(const n of r.addedNodes)
                            if(n.nodeName==='IMG' && new URL(n.src).searchParams.get('variant')==='original' &&
                               new URL(n.src).searchParams.get('v')?.endsWith('-1')) window.retryOriginalSeen=true;
                    });
                    retryObserver.observe(area,{childList:true,subtree:true});
                    area.querySelector('.if-placeholder').click();
                })()""")
                wait_for(lambda: js("retryOriginalSeen"), bool, "real retried original URL")
                after, retry_box = wait_for(outcome, bool, "retried original result")
                result.update(retry_status=after, retry_message=retry_box.get("text"))
                screenshot(cdp, retry_box).save(run / f"{name}-retry.png")
                js("retryObserver.disconnect();true")
            cases[name] = result
            js("document.querySelector('.if-viewer-exit').click();true")
            wait_for(lambda: js("!document.querySelector('.if-viewer')"), bool, "viewer closed")
        return {"cases": cases}


def compare_jpeg(folder, name):
    with (Image.open(folder / "electron" / f"{name}-original.png") as electron,
          Image.open(folder / "tauri" / f"{name}-original.png") as tauri):
        if electron.size != tauri.size:
            return {"same_size": False}
        difference = ImageChops.difference(electron, tauri)
        red, green, blue = difference.split()
        delta = ImageChops.lighter(ImageChops.lighter(red, green), blue)
        counts = delta.histogram()
        changed_columns, _ = delta.getprojection()
        # Compare all four flat interiors separately. Image edge and quadrant
        # boundaries may be antialiased differently at fractional CSS positions.
        width, height = delta.size
        interiors = []
        for left in (0, width // 2):
            for top in (0, height // 2):
                rect = (left + 2, top + 2, left + width // 2 - 2, top + height // 2 - 2)
                interiors.append(delta.crop(rect).getextrema()[1])
        return {"same_size": True, "pixels": sum(counts), "equal_pixels": counts[0],
                "changed_x": [i for i, nonzero in enumerate(changed_columns) if nonzero],
                "max_flat_interior_channel_difference": max(interiors),
                "max_channel_difference": max(i for i, count in enumerate(counts) if count)}


def summarize(observations, folder):
    modes = observations["modes"]
    issues = []
    report = {
        "method": "One private Windows desktop and fresh profile per host. Real gallery cards and viewer. "
                  "CDP compositor PNG crops at 1184x761 CSS px, scale 1. Sampled at quarter positions "
                  "in TL, TR, BL, BR order. Animation samples use center 16x16 PNGs for 7.2 seconds. "
                  "OS-level presentation and monitor refresh were not measured.",
        "executable_sha256": observations["executables"],
        "installer_sha256": observations.get("installers", {}),
        "input_sha256": observations["inputs"],
        "raw_size": list(RAW_SIZE), "gif_input_frame_ms": FRAME_MS,
        "orientation": {}, "animation": {}, "multipage_tiff": {}, "issues": issues,
    }
    version_file = folder / "tauri/webview/EBWebView/Last Version"
    if version_file.exists():
        report["webview2_version"] = version_file.read_text(encoding="utf8").strip()
    names = {"exif-6.jpg", "exif-8.jpg", "two-pages.tiff", "unequal.gif"}
    for mode, cases in modes.items():
        if set(cases) != names:
            raise ValueError(f"{mode} gallery contained {sorted(cases)}")
    if any(modes["electron"][n]["catalog_id"] != modes["tauri"][n]["catalog_id"] for n in names):
        issues.append("Mismatched catalog IDs across the two private catalog clones")

    for orientation, expected in ROTATIONS.items():
        name = f"exif-{orientation}.jpg"
        row = {"expected": expected}
        for mode, cases in modes.items():
            case = cases[name]
            original = case.get("original", {})
            row[mode] = {"original_status": case["status"], "original_size": original.get("paint_size"),
                         "original_rgb": original.get("rgb"), "thumbnail_size": case["thumbnail"]["paint_size"],
                         "thumbnail_rgb": case["thumbnail"]["rgb"]}
            for variant in ("thumbnail", "original"):
                img = case.get(variant, {})
                if list(img.get("natural", [])) != [120, 192] or img.get("quadrants") != expected:
                    issues.append(f"{mode} {name} {variant} rotation or color differed from the input")
            if list(original.get("paint_size", [])) != [120, 192]:
                issues.append(f"{mode} {name} original rendered at a different size")
        if all(cases[name]["status"] == "rendered" for cases in modes.values()):
            row["original_pixel_difference"] = compare_jpeg(folder, name)
            if row["original_pixel_difference"].get("max_flat_interior_channel_difference", 255) > 2:
                issues.append(f"{name} flat-region pixels differed between hosts")
        report["orientation"][name] = row

    for mode, cases in modes.items():
        gif = cases["unequal.gif"]
        animation = gif.get("animation", {})
        report["animation"][mode] = {
            "status": gif["status"], "thumbnail_quadrants": gif["thumbnail"]["quadrants"], **animation,
        }
        durations = animation.get("fully_bracketed_dwell_ms", [])
        colors = animation.get("colors_in_sequence", [])
        if (set(colors) != set(FRAME_MS) or len(colors) < 6
                or any(a == b for a, b in zip(colors, colors[1:]))):
            issues.append(f"{mode} GIF did not show repeated alternating frames")
        for name, delay in FRAME_MS.items():
            bounds = [(lo, hi) for color, lo, hi in durations if color == name]
            enough = len(bounds) >= 2
            if enough:
                median_lo = statistics.median(lo for lo, _ in bounds)
                median_hi = statistics.median(hi for _, hi in bounds)
            if not enough or not median_lo <= delay <= median_hi:
                issues.append(f"{mode} {name} GIF dwell did not bracket the input delay")
        if gif["thumbnail"]["quadrants"] != ["red"] * 4:
            issues.append(f"{mode} GIF thumbnail differed from the first frame")

        tiff = cases["two-pages.tiff"]
        row = {"original_status": tiff["status"], "thumbnail_quadrants": tiff["thumbnail"]["quadrants"]}
        if row["thumbnail_quadrants"] != QUADS:
            issues.append(f"{mode} TIFF thumbnail did not show the first page")
        if tiff["status"] == "placeholder":
            row.update({k: tiff[k] for k in ("message", "retry_title", "retry_status", "retry_message")})
            before = folder / mode / "two-pages.tiff-first-failure.png"
            after = folder / mode / "two-pages.tiff-retry.png"
            with Image.open(before) as first, Image.open(after) as retried:
                row["retry_identical_pixels"] = first.size == retried.size and ImageChops.difference(first, retried).getbbox() is None
            if not row["retry_title"] or row["retry_status"] != "placeholder" or row["message"] != row["retry_message"]:
                issues.append(f"{mode} TIFF retry guidance changed or was absent")
        else:
            row["original_quadrants"] = tiff["original"]["quadrants"]
        report["multipage_tiff"][mode] = row
    if report["multipage_tiff"]["electron"] != report["multipage_tiff"]["tauri"]:
        issues.append("TIFF behavior or retry guidance differed between hosts")
    return report


def archive(report, output):
    def encode(value):
        return json.dumps(value, ensure_ascii=False)

    sections = []
    for key, value in report.items():
        if key in ("orientation", "animation", "multipage_tiff") and isinstance(value, dict):
            rows = [encode(name) + ": " + encode(item) for name, item in value.items()]
            sections.append(encode(key) + ": {\n    " + ",\n    ".join(rows) + "\n  }")
        else:
            sections.append(encode(key) + ": " + encode(value))
    output.write_text("{\n  " + ",\n  ".join(sections) + "\n}\n", encoding="utf8")


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    for arg in ("electron", "tauri", "out"):
        parser.add_argument("--" + arg, type=Path, required=True)
    for mode in ("electron", "tauri"):
        parser.add_argument("--" + mode + "-installer", type=Path)
    args = parser.parse_args()
    args.out = args.out.resolve()
    args.tauri, args.electron = args.tauri.resolve(), args.electron.resolve()
    args.out.mkdir(parents=True, exist_ok=False)
    seed = args.out / "seed"
    inputs = make_seed(seed, args.tauri)
    result = {"inputs": inputs, "executables": {}, "installers": {}, "modes": {}}
    for mode in ("electron", "tauri"):
        exe = getattr(args, mode)
        installer = getattr(args, mode + "_installer")
        result["executables"][mode] = digest(exe)
        if installer:
            result["installers"][mode] = digest(installer)
        data = sample(mode, exe, seed, args.out / mode, scenario=scene, foreground_timing=True)
        result["modes"][mode] = data["cases"]
        print(mode, {k: v["status"] for k, v in data["cases"].items()}, flush=True)
    archive(result, args.out / "observations.json")
    report = summarize(result, args.out)
    archive(report, args.out / "evidence.json")
    if report["issues"]:
        raise SystemExit("; ".join(report["issues"]))


if __name__ == "__main__":
    main()
