"""Measure the first gallery IPC after a trusted user action closes the viewer.

Use the extracted package executable, a private four-file seed from seed.mjs,
and a fresh output directory. Both focus variants run on the same executable.
"""
import argparse
import json
import time
from pathlib import Path

from paired_page import page_session, wait_for
from paired_run import sample


def scenario(guard, close, delay_ms):
    def measure(port, mode, desktop, pid, run):
        with page_session(port, mode) as (js, cdp):
            cdp("Emulation.setDeviceMetricsOverride", {
                "width": 1184, "height": 761, "deviceScaleFactor": 1, "mobile": False,
            })
            wait_for(lambda: js("!!document.querySelector('.if-card-image-button')"), bool, "gallery")
            js("""window.pointOf = element => {
                const r = element.getBoundingClientRect();
                return [r.x + r.width / 2, r.y + r.height / 2];
            }""")
            js("""(() => {
                const focus = HTMLElement.prototype.focus;
                HTMLElement.prototype.focus = function(...args) {
                    if (GUARD && this === document.activeElement) return;
                    return focus.apply(this, args);
                };
            })()""".replace("GUARD", json.dumps(guard)))

            def click(target, double=False):
                x, y = js(f"pointOf({target})")
                cdp("Input.dispatchMouseEvent", {"type": "mouseMoved", "x": x, "y": y})
                for count in range(1, 3 if double else 2):
                    event = {"x": x, "y": y, "button": "left", "clickCount": count}
                    cdp("Input.dispatchMouseEvent", {**event, "type": "mousePressed", "buttons": 1})
                    cdp("Input.dispatchMouseEvent", {**event, "type": "mouseReleased", "buttons": 0})

            rows = []
            for i in range(12):
                card = f"document.querySelectorAll('.if-card-image-button')[{i % 4}]"
                file_id = js(card + ".closest('[data-file-id]').dataset.fileId")
                click(card, double=True)
                wait_for(lambda: js("""(() => {
                    const image = document.querySelector('.if-viewer-image-area img[src*=original]');
                    return !!(image && image.complete && image.naturalWidth);
                })()"""), bool, "viewer original")
                expected = (file_id, "FILE_NOT_FOUND", "Privileged host operation")[i % 3]
                method = "images.resolve" if i % 3 == 2 else "files.detail"
                payload = {"fileId": "missing-synthetic-id" if i % 3 == 1 else file_id}
                if i % 3 == 2:
                    payload["variant"] = "original"
                time.sleep(.14)
                js("""window.closeResult = new Promise((resolve, reject) => {
                    const observer = new MutationObserver(async () => {
                        if (document.querySelector('.if-viewer')) return;
                        observer.disconnect();
                        const delay = DELAY;
                        if (delay) await new Promise(r => setTimeout(r, delay));
                        const start = performance.now();
                        try {
                            const result = await imageFinder.invoke(METHOD, PAYLOAD);
                            resolve({ms: performance.now() - start, success: true, value: result.id});
                        } catch (error) {
                            resolve({ms: performance.now() - start, success: false, value: error});
                        }
                    });
                    observer.observe(document.body, {childList: true, subtree: true});
                }); true""".replace("DELAY", str(delay_ms)).replace("METHOD", json.dumps(method))
                   .replace("PAYLOAD", json.dumps(payload)))
                if close == "escape":
                    for phase in ("keyDown", "keyUp"):
                        cdp("Input.dispatchKeyEvent", {
                            "type": phase, "key": "Escape", "code": "Escape", "windowsVirtualKeyCode": 27,
                        })
                else:
                    click("document.querySelector('.if-viewer-exit')")
                row = js("closeResult")
                assert row["success"] == (i % 3 == 0) and row["value"] == expected, row
                assert js(f"document.activeElement === {card}"), "Original card lost keyboard focus"
                rows.append({"kind": ("detail", "missing", "denied")[i % 3], "ms": row["ms"]})
            return {"rows": rows, "focus_restored": len(rows)}
    return measure


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    for name in ("tauri", "seed", "out"):
        parser.add_argument("--" + name, type=lambda arg: Path(arg).resolve(), required=True)
    parser.add_argument("--pairs", type=int, default=4)
    parser.add_argument("--delay-ms", type=int, default=0)
    args = parser.parse_args()
    if args.pairs < 1 or args.delay_ms < 0:
        parser.error("Provide a positive pair count and a nonnegative delay.")
    args.out.mkdir(parents=True, exist_ok=False)
    for pair in range(args.pairs + 1):
        close = "pointer" if pair % 2 else "escape"
        for guard in ((False, True) if pair % 2 else (True, False)):
            run = args.out / f"{pair}-{'guard' if guard else 'stock'}"
            result = sample("tauri", args.tauri, args.seed, run, foreground_timing=True,
                            scenario=scenario(guard, close, args.delay_ms))
            result.update(pair=pair, warmup=not pair, guard=guard, close=close)
            with (args.out / "results.jsonl").open("a", encoding="utf-8") as stream:
                print(json.dumps(result), file=stream)


if __name__ == "__main__":
    main()
