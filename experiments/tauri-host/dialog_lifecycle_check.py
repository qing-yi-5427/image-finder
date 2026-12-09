"""Verify overlapping Windows file pickers and host shutdown on a private desktop."""
import argparse
import json
from pathlib import Path

import psutil
import win32con
import win32gui
import win32process

from desktop_check import main_window
from dialog_check import choose, dialog_windows
from paired_page import page_session, wait_for
from paired_run import sample


def requests(js):
    js("""window.pickerResults = {}; window.requestPicker = (id, method) => {
        window.imageFinder.invoke(method, {}).then(
            value => window.pickerResults[id] = {value},
            error => window.pickerResults[id] = {error: String(error)});
    }; true""")


def gallery(js):
    wait_for(lambda: js("document.querySelectorAll('.if-card-image-button').length"),
             lambda n: n == 4, "four gallery items")
    return list(sorted(js("Array.from(document.querySelectorAll('[data-file-id]'), el => el.dataset.fileId)")))


def overlap(port, mode, desktop, pid, run):
    with page_session(port, mode) as (js, _):
        ids = gallery(js)
        main = main_window(desktop, pid)
        requests(js)
        js("requestPicker('backup', 'system.backup'); true")
        first = wait_for(lambda: dialog_windows(desktop, pid), lambda a: len(a) == 1, "backup picker")[0]
        if not win32gui.IsWindowEnabled(main):
            choose(desktop, pid, None)
            assert wait_for(lambda: js("pickerResults.backup"), bool, "backup cancelled") == {"value": None}
            assert gallery(js) == ids
            return {"mainEnabled": False, "cancelled": True}
        js("requestPicker('export', 'system.export'); true")
        both = wait_for(lambda: dialog_windows(desktop, pid), lambda a: len(a) == 2, "two simultaneous pickers")
        assert first in both
        other = next(h for h in both if h != first)
        assert win32gui.IsWindowEnabled(main)
        # Cancel the older picker while the newer one is still visible.
        win32gui.PostMessage(first, win32con.WM_COMMAND, win32con.IDCANCEL, 0)
        assert wait_for(lambda: js("pickerResults.backup"), bool, "first cancellation") == {"value": None}
        assert js("!pickerResults.export") and win32gui.IsWindowVisible(other)
        target = run / "private-export.json"
        choose(desktop, pid, target)
        completed = wait_for(lambda: js("pickerResults.export"), bool, "export returned")
        assert Path(completed["value"]) == target
        payload = json.loads(target.read_bytes())
        assert payload["format"] == "image-finder-export" and len(payload["roots"]) == 1
        assert gallery(js) == ids and not dialog_windows(desktop, pid)
        return {"mainEnabled": True, "simultaneous": 2, "olderCancelled": True,
                "youngerExported": True, "galleryPreserved": True}


def close_with_picker(port, mode, desktop, pid, run):
    with page_session(port, mode) as (js, _):
        gallery(js)
        main = main_window(desktop, pid)
        requests(js)
        js("requestPicker('open', 'library.add'); true")
        dialog = wait_for(lambda: dialog_windows(desktop, pid), lambda a: len(a) == 1, "folder picker")[0]
        if not win32gui.IsWindowEnabled(main):
            choose(desktop, pid, None)
            assert wait_for(lambda: js("pickerResults.open"), bool, "picker cancelled") == {"value": None}
            return {"mainEnabled": False, "cancelled": True}
        root = psutil.Process(pid)
        descendants = root.children(recursive=True)
        assert descendants
        win32gui.PostMessage(main, win32con.WM_CLOSE, 0, 0)
        _, alive = psutil.wait_procs([root, *descendants], timeout=15)
        assert not alive, [(p.pid, p.name()) for p in alive]
        assert not win32gui.IsWindow(dialog)
        return {"mainEnabled": True, "closed_via_ui": True, "pickerClosed": True,
                "capturedChildCount": len(descendants), "survivingProcesses": 0}


def tray_exit_with_ai_picker(port, mode, desktop, pid, run):
    with page_session(port, mode) as (js, _):
        gallery(js)
        main = main_window(desktop, pid)
        owners = [h for h in desktop.EnumDesktopWindows()
                  if win32process.GetWindowThreadProcessId(h)[1] == pid
                  and win32gui.GetClassName(h) == "tray_icon_app"]
        assert len(owners) == 1 and js("window.imageFinder.invoke('tray.status', {})") == {"exists": True}
        requests(js)
        js("requestPicker('ai', 'ai.environmentSelect'); true")
        dialog = wait_for(lambda: dialog_windows(desktop, pid), lambda a: len(a) == 1, "AI picker")[0]
        assert not win32gui.IsWindowEnabled(main)
        root = psutil.Process(pid)
        children = root.children(recursive=True)
        assert children
        # The existing tray_check uses this same native owner and Quit menu command.
        win32gui.PostMessage(owners[0], win32con.WM_COMMAND, 1005, 0)
        _, alive = psutil.wait_procs([root, *children], timeout=4)
        cancelled = bool(alive and win32gui.IsWindow(dialog))
        if cancelled:
            win32gui.PostMessage(dialog, win32con.WM_COMMAND, win32con.IDCANCEL, 0)
        _, alive = psutil.wait_procs(alive, timeout=10)
        assert not alive and not win32gui.IsWindow(dialog)
        return {"closed_via_ui": True, "pickerClosed": True, "manualCancellationNeeded": cancelled,
                "capturedChildCount": len(children), "survivingProcesses": 0}


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("mode", choices=("electron", "tauri"))
    for name in ("exe", "seed", "out"):
        parser.add_argument(name, type=lambda s: Path(s).resolve())
    args = parser.parse_args()
    args.out.mkdir(parents=True, exist_ok=False)
    result = {}
    scenarios = [("overlap", overlap), ("close", close_with_picker)]
    if args.mode == "tauri":
        scenarios.append(("trayExitWithAiPicker", tray_exit_with_ai_picker))
    for name, scenario in scenarios:
        row = sample(args.mode, args.exe, args.seed, args.out / name, scenario=scenario)
        row.pop("closed_ms")
        result[name] = row
    (args.out / "result.json").write_text(json.dumps(result, indent=2) + "\n", encoding="utf8")
    print(json.dumps(result))


if __name__ == "__main__":
    main()
