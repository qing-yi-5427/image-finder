"""Exercise native file dialogs and the real catalog in a cloned four-file fixture."""
import argparse
import json
from pathlib import Path
import shutil
import sqlite3

import win32con
import win32gui
import win32process

from paired_page import page_session, wait_for
from paired_run import sample


def dialog_windows(desktop, pid):
    return [h for h in desktop.EnumDesktopWindows()
            if win32gui.IsWindowVisible(h)
            and win32process.GetWindowThreadProcessId(h)[1] == pid
            and win32gui.GetClassName(h) == "#32770"]


def choose(desktop, pid, destination):
    windows = wait_for(lambda: dialog_windows(desktop, pid), bool, "native file dialog")
    if len(windows) != 1:
        raise RuntimeError("Expected one modal dialog")
    dialog = windows[0]
    if destination is None:
        win32gui.PostMessage(dialog, win32con.WM_COMMAND, win32con.IDCANCEL, 0)
        return

    def filename_edit():
        edits = []

        def collect(h, _):
            if win32gui.GetClassName(h) == "Edit" and win32gui.IsWindowVisible(h):
                edits.append(h)
            return True

        win32gui.EnumChildWindows(dialog, collect, None)
        return next((h for h in edits if win32gui.GetDlgCtrlID(h) in (1001, 1152)
                     or win32gui.GetDlgCtrlID(win32gui.GetParent(h)) == 1148), None)

    edit = wait_for(filename_edit, bool, "file name field")
    win32gui.SendMessage(edit, win32con.WM_SETTEXT, 0, str(destination))
    win32gui.PostMessage(dialog, win32con.WM_COMMAND, win32con.IDOK, 0)
    if destination.is_dir():
        # Typing a full folder path can first navigate into that folder. Confirm
        # the navigation before accepting the current selection.
        def entered():
            if not win32gui.IsWindow(dialog):
                return True
            locations = []
            def read(h, _):
                if win32gui.GetClassName(h) in ("ToolbarWindow32", "Breadcrumb Parent", "ComboBoxEx32"):
                    locations.append(win32gui.GetWindowText(h))
                return True
            win32gui.EnumChildWindows(dialog, read, None)
            return any(str(destination).casefold() in item.casefold() for item in locations)
        wait_for(entered, bool, "selected folder in shell address bar")
        if win32gui.IsWindow(dialog):
            win32gui.PostMessage(dialog, win32con.WM_COMMAND, win32con.IDOK, 0)


def selected_call(js, desktop, pid, method, destination, payload=None):
    request = json.dumps([method, payload or {}])
    js(f"""(() => {{
        window.dialogResult = null;
        window.imageFinder.invoke(...{request}).then(
          value => window.dialogResult = {{value}},
          error => window.dialogResult = {{error:String(error)}}); return true;
    }})()""")
    choose(desktop, pid, destination)
    outcome = wait_for(lambda: js("window.dialogResult"), lambda v: v is not None, method)
    if "error" in outcome:
        raise RuntimeError(f"{method}: {outcome['error']}")
    return outcome["value"]


def check(port, mode, desktop, pid, run):
    with page_session(port, mode) as (js, _):
        wait_for(lambda: js("typeof window.imageFinder?.invoke"), lambda v: v == "function", "application bridge")
        def operation(method, destination, payload=None):
            return selected_call(js, desktop, pid, method, destination, payload)

        assert operation("library.add", None) is None
        roots = js("window.imageFinder.invoke('library.list')")
        assert len(roots) == 1
        assert js("""window.imageFinder.invoke('library.relocate',{}).then(()=>false,()=>true)""")
        assert not dialog_windows(desktop, pid)
        backup = run / "snapshot.sqlite"
        assert Path(operation("system.backup", backup)) == backup
        db = sqlite3.connect(backup.as_uri() + "?mode=ro", uri=True)
        try:
            assert db.execute("pragma integrity_check").fetchone() == ("ok",)
            assert db.execute("select count(*) from files").fetchone() == (4,)
        finally:
            db.close()
        first = run / "图库一"
        second = run / "图库二"
        first.mkdir()
        second.mkdir()
        image = next(Path(roots[0]["path"]).rglob("*.png"))
        for folder in (first, second):
            shutil.copy2(image, folder / image.name)
        added = operation("library.add", first)
        assert Path(added["path"]) == first
        js("window.imageFinder.invoke('library.scan'," + json.dumps({"rootId": added["id"]}) + ")")
        moved = operation("library.relocate", second, {"rootId": added["id"]})
        assert moved["id"] == added["id"] and Path(moved["path"]) == second
        export = run / "catalog-export.json"
        ignored = run / "not-selected.json"
        assert Path(operation("system.export", export, {"destination": str(ignored)})) == export
        data = json.loads(export.read_text(encoding="utf8"))
        assert data["format"] == "image-finder-export" and len(data["roots"]) == 2
        assert not ignored.exists()
        ledger = run / "ledger.json"
        ledger.write_text('{"version":1,"results":[]}', encoding="utf8")
        assert operation("sauce.importLedger", ledger) == {"imported": 0, "skipped": 0}
        operation("system.restore", backup)
        assert len(js("window.imageFinder.invoke('library.list')")) == 1
        return {"importedLedger": True, "restoredRoots": 1, "validatedBackupFiles": 4}


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("mode", choices=["electron", "tauri"])
    for name in ("exe", "seed", "out"):
        parser.add_argument(name, type=lambda s: Path(s).resolve())
    args = parser.parse_args()
    print(json.dumps(sample(args.mode, args.exe, args.seed, args.out, scenario=check)))
