"""Delay only the media announcement in a disposable copy; check real window startup order."""
import argparse
import json
import shutil
from pathlib import Path
from urllib.parse import urlsplit

import psutil

from paired_page import page_session, wait_for
from paired_run import sample
from small_lifecycle import digest


DELAYED = """const { writeFileSync } = await import("node:fs");
  const entered = Date.now();
  await new Promise(resolve => setTimeout(resolve, 1750));
  writeFileSync("announcement.json",JSON.stringify({entered, sending: Date.now()}));
  """
STATUS = """(() => {
    const images = [...document.querySelectorAll('.if-gallery-card .if-art img')];
    if (images.length !== 4 || !images.every(i => i.complete && i.naturalWidth && i.naturalHeight)) return null;
    const base = window.imageFinderMediaBase;
    const property = Object.getOwnPropertyDescriptor(window, "imageFinderMediaBase");
    const csp = document.querySelector('meta[http-equiv="Content-Security-Policy"]').content;
    return {base, origin:performance.timeOrigin, ids:images.map(i=>i.closest('[data-file-id]').dataset.fileId),
            visible:document.visibilityState === 'visible', focused:document.hasFocus(),
            immutable:!!property && !property.writable && !property.configurable && !property.enumerable,
            bound:images.every(i=>i.src.startsWith(base)),
            restricted:csp.includes(new URL(base).origin) && !csp.includes('ifimage.localhost') &&
                       !csp.includes(base) && !document.documentElement.innerHTML.includes('ifimage.localhost')};
})()"""


def check(port, mode, desktop, pid, run):
    with page_session(port, mode) as (js, cdp):
        initial = wait_for(lambda: js(STATUS), bool, "decoded gallery after delayed media announcement")
        endpoint = urlsplit(initial["base"])
        assert endpoint.scheme == "http" and endpoint.hostname == "127.0.0.1" and endpoint.port
        assert initial["visible"] and initial["immutable"] and initial["bound"] and initial["restricted"]
        times = json.loads((run / "announcement.json").read_text(encoding="utf8"))
        assert times["sending"] - times["entered"] >= 1700
        parent = psutil.Process(pid)
        browsers = [child for child in parent.children() if child.name().lower() == "msedgewebview2.exe"
                    and not any(arg.startswith("--type=") for arg in child.cmdline())]
        assert len(browsers) == 1
        browser_ms = round(browsers[0].create_time() * 1000)
        cdp("Page.reload", {"ignoreCache": False})

        def current():
            try:
                return js(STATUS)
            except RuntimeError as error:
                if "Execution context was destroyed" not in str(error):
                    raise
                return None

        again = wait_for(current, lambda v: v and v["origin"] != initial["origin"], "fresh document after reload")
        assert all(again[key] == initial[key] for key in initial if key not in ("origin","focused"))
        assert js("imageFinder.invoke('files.query', {}).then(r=>r.items.map(f=>f.id))") == initial["ids"]
        return {"delayedMs": times["sending"] - times["entered"],
                "browserStartRelativeToAnnouncementMs": browser_ms - times["sending"],
                "fourImagesBeforeAndAfterReload": True, "restrictedCsp": True, "immutableBase": True,
                "visible": True, "focusBeforeAfterReload": [initial["focused"], again["focused"]]}


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    for arg in ("previous", "candidate", "seed", "out"):
        parser.add_argument("--" + arg, required=True, type=lambda p: Path(p).resolve())
    args = parser.parse_args()
    args.out.mkdir(parents=True, exist_ok=False)
    results = {}
    for name in ("previous", "candidate"):
        source = getattr(args, name)
        root = args.out / name
        root.mkdir()
        executable = root / source.name
        shutil.copyfile(source, executable)
        shutil.copytree(source.parent / "backend", root / "backend")
        sidecar = root / "backend/sidecar.mjs"
        original = sidecar.read_text(encoding="utf8")
        marker = 'process.stdout.write(JSON.stringify({event: "media-ready"'
        assert original.count(marker) == 1
        sidecar.write_text(original.replace(marker, DELAYED + marker), encoding="utf8")
        result = sample("tauri", executable, args.seed, root / "profile", scenario=check, foreground_timing=True)
        result.pop("closed_ms")
        result.update(hostSha256=digest(executable), modifiedSidecarSha256=digest(sidecar))
        results[name] = result
        print(name, result["browserStartRelativeToAnnouncementMs"], flush=True)
    assert results["previous"]["browserStartRelativeToAnnouncementMs"] >= 0
    assert results["candidate"]["browserStartRelativeToAnnouncementMs"] < 0
    (args.out / "result.json").write_text(json.dumps(results, indent=2) + "\n", encoding="utf8")


if __name__ == "__main__":
    main()
