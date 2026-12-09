"""Exercise the Windows tray's native command owner on an isolated desktop."""
import argparse
import json
from pathlib import Path
import sqlite3

import win32con
import win32gui
import win32process

from desktop_check import GET_POWER, click, main_window
from paired_page import page_session, wait_for
from paired_run import sample


def check(port, mode, desktop, pid, run):
    with page_session(port, mode) as (js, _):
        wait_for(lambda: js("!!document.querySelector('.if-window-controls button')"), bool, "main window")
        hwnd = main_window(desktop, pid)
        owners = [h for h in desktop.EnumDesktopWindows()
                  if win32process.GetWindowThreadProcessId(h)[1] == pid and win32gui.GetClassName(h) == "tray_icon_app"]
        if len(owners) != 1 or js("window.imageFinder.invoke('tray.status',{})") != {"exists": True}:
            raise AssertionError("Expected one native notification-icon owner")
        owner = owners[0]

        def select(index):
            # The private desktop has no Explorer. Send the selection to the same
            # registered HWND that receives the menu's WM_COMMAND from Windows.
            # muda 0.20 assigns command IDs in item-creation order starting at 1000.
            win32gui.PostMessage(owner, win32con.WM_COMMAND, 1000 + index, 0)

        click(js, "最小化窗口")
        wait_for(lambda: win32gui.IsIconic(hwnd), bool, "minimized main window")
        select(0)
        wait_for(lambda: win32gui.IsIconic(hwnd), lambda iconic: not iconic, "restore from tray menu")
        js("window.trayChecks=[]; window.offTray=window.imageFinder.onAppEvent(e=>window.trayChecks.push(e)); true")
        # An existing periodic event also confirms the listener has reached the host.
        wait_for(lambda: js("window.trayChecks.some(e=>e.type==='power')"), bool, "subscribed desktop page")
        select(1)
        wait_for(lambda: js("window.trayChecks.some(e=>e.page==='tasks') && document.body.textContent.includes('后台任务')"), bool, "tasks navigation")
        select(2)
        wait_for(lambda: js("window.trayChecks.some(e=>e.page==='settings') && !!document.querySelector('[aria-label=当前运行版本]')"), bool, "settings navigation")
        select(3)
        wait_for(lambda: js(GET_POWER), lambda status: status["enabled"], "enable power from tray")
        assert json.loads((run / "profile" / "task-power.json").read_text(encoding="utf8"))["enabled"]

        database = run / "catalog" / "catalog.sqlite"
        with sqlite3.connect(database) as db:
            db.execute("INSERT INTO jobs(id,artwork_id,status,updated_at) VALUES(?,?,?,?)",
                       ("tray-test-wait", "303110093", "waiting", 0))
            db.execute("UPDATE source_state SET paused=1, reason='batch_rest', pause_until=4102444800000 WHERE source='pixiv'")
        try:
            wait_for(lambda: js(GET_POWER), lambda status: status["active"], "eligible batch rest")
            select(4)
            def pause_reason():
                with sqlite3.connect(database) as db:
                    return db.execute("SELECT paused,reason FROM source_state WHERE source='pixiv'").fetchone()
            wait_for(pause_reason, lambda value: value == (1, "user"), "pause background queue")
            wait_for(lambda: js(GET_POWER), lambda status: not status["active"], "manual pause releases awake request")
        finally:
            with sqlite3.connect(database) as db:
                db.execute("DELETE FROM jobs WHERE id='tray-test-wait'")
        select(3)
        wait_for(lambda: js(GET_POWER), lambda status: not status["enabled"], "disable power from tray")
        select(5)
        return {"nativeTrayOwner": True, "restore": True, "navigation": ["tasks", "settings"],
                "power": True, "pausePersisted": True, "trayExit": True, "closed_via_ui": True}


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    for arg in ("seed", "exe", "out"):
        parser.add_argument("--" + arg, required=True, type=lambda value: Path(value).resolve())
    args = parser.parse_args()
    result = sample("tauri", args.exe, args.seed, args.out, scenario=check)
    print(json.dumps(result, ensure_ascii=False))


if __name__ == "__main__":
    main()
