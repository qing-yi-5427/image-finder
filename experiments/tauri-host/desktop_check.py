"""Check production titlebar controls, desktop events and power preferences on a private desktop."""
import argparse
import json
from pathlib import Path
import sqlite3

import win32con
import win32gui
import win32process

from paired_page import page_session, wait_for
from paired_run import browser_for_restart, sample


def main_window(desktop, pid):
    handles = [hwnd for hwnd in desktop.EnumDesktopWindows()
               if win32process.GetWindowThreadProcessId(hwnd)[1] == pid
               and win32gui.GetWindowText(hwnd) == "Image Finder" and win32gui.IsWindowVisible(hwnd)]
    if len(handles) != 1:
        raise AssertionError(f"Expected one product window; found {handles}")
    return handles[0]


GET_POWER = "window.imageFinder.invoke('power.get', {})"
SWITCH = "document.querySelector('#settings-prevent-sleep')"
DENY = "async (method, payload) => {try {await window.imageFinder.invoke(method, payload); return false} catch {return true}}"


def click(js, label):
    js(f"document.querySelector('button[aria-label={json.dumps(label, ensure_ascii=False)}]').click(); true")


def first_launch(port, mode, desktop, pid, run):
    with page_session(port, mode) as (js, _):
        wait_for(lambda: js("!!document.querySelector('.if-window-controls button')"), bool, "titlebar")
        hwnd = main_window(desktop, pid)
        prefs = run / "profile" / "task-power.json"
        if js(GET_POWER) != {"active": False, "enabled": False, "error": None}:
            raise AssertionError("Unexpected default power preference")
        assert js(f"({DENY})('window.control', {{action:'maximize', extra:true}})")
        assert js(f"({DENY})('power.set', {{enabled:'true'}})")
        physical = []
        click(js, "最大化或还原窗口")
        wait_for(lambda: win32gui.GetWindowPlacement(hwnd)[1], lambda show: show == win32con.SW_SHOWMAXIMIZED, "maximize")
        physical.append("maximized")
        click(js, "最大化或还原窗口")
        wait_for(lambda: win32gui.GetWindowPlacement(hwnd)[1], lambda show: show == win32con.SW_SHOWNORMAL, "restore")
        physical.append("restored")
        click(js, "最小化窗口")
        wait_for(lambda: win32gui.IsIconic(hwnd), bool, "minimize")
        physical.append("minimized")
        win32gui.PostMessage(hwnd, win32con.WM_SYSCOMMAND, win32con.SC_RESTORE, 0)
        wait_for(lambda: win32gui.IsIconic(hwnd), lambda iconic: not iconic, "restore from minimize")

        js("""window.desktopEvidence = {power:[], progress:0};
            window.desktopEvidence.offPower = window.imageFinder.onAppEvent(e=>{
              if(e.type==='power') window.desktopEvidence.power.push(e.status);
            });
            window.desktopEvidence.offProgress = window.imageFinder.onProgress(stats=>{
              if(typeof stats.files==='number' || (stats.local && stats.activity)) ++window.desktopEvidence.progress;
            });
            [...document.querySelectorAll('button')].find(b=>(b.getAttribute('aria-label')||b.textContent).trim()==='设置').click();
            true""")
        wait_for(lambda: js(f"!!{SWITCH} && !{SWITCH}.disabled"), bool, "loaded power switch")
        js(f"{SWITCH}.click(); true")
        wait_for(lambda: js(GET_POWER), lambda status: status["enabled"], "enable power preference")
        assert json.loads(prefs.read_text(encoding="utf8")) == {"enabled": True}
        wait_for(lambda: js("window.desktopEvidence.progress"), bool, "progress event")
        wait_for(lambda: js("window.desktopEvidence.power.some(s=>s.enabled&&!s.active)"), bool, "idle power event")

        # A running synthetic queue record exercises the production task policy without
        # executing a network job. The seed is already validated and every worker is paused.
        with sqlite3.connect(run / "catalog" / "catalog.sqlite") as db:
            db.execute("INSERT INTO jobs(id,artwork_id,status,updated_at) VALUES(?,?,?,?)",
                       ("test-power-request", "303110092", "running", 0))
        try:
            wait_for(lambda: js("window.desktopEvidence.power.some(s=>s.active)"), bool, "native power request")
        finally:
            with sqlite3.connect(run / "catalog" / "catalog.sqlite") as db:
                db.execute("DELETE FROM jobs WHERE id=?", ("test-power-request",))
        wait_for(lambda: js(GET_POWER), lambda status: status["enabled"] and not status["active"], "release power request")
        js("window.desktopEvidence.offPower(); window.desktopEvidence.offProgress(); true")
        return {"browser": browser_for_restart(pid), "nativeWindowStates": physical, "progressEvent": True, "preferenceSaved": True,
                "nativePowerAcquiredAndReleased": True}


def restart(port, mode, desktop, pid, run):
    with page_session(port, mode) as (js, _):
        wait_for(lambda: js("!!document.querySelector('.if-window-controls button')"), bool, "titlebar")
        main_window(desktop, pid)
        assert js(GET_POWER) == {"active": False, "enabled": True, "error": None}
        prefs = run / "profile" / "task-power.json"
        # A directory at the target makes the existing atomic preference rename fail.
        prefs.unlink()
        prefs.mkdir()
        assert js(f"({DENY})('power.set', {{enabled:false}})")
        failed = js(GET_POWER)
        assert failed["enabled"] is False and failed["active"] is False and failed["error"]
        prefs.rmdir()
        assert js("window.imageFinder.invoke('power.set',{enabled:false})") == {
            "active": False, "enabled": False, "error": None,
        }
        # Schedule click after the CDP response so normal teardown cannot race the assertion.
        js("setTimeout(()=>document.querySelector('button[aria-label=\"关闭窗口\"]').click(),0); true")
        return {"preferenceRestored": True, "writeFailureAndRecovery": True, "closed_via_ui": True}


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    for name in ("seed", "exe", "out"):
        parser.add_argument("--" + name, required=True, type=lambda value: Path(value).resolve())
    args = parser.parse_args()
    args.out.mkdir(parents=True, exist_ok=False)
    run = args.out / "run"
    first = sample("tauri", args.exe, args.seed, run, scenario=first_launch)
    # The next sample uses a new private desktop and a different debugging port.
    # Rapid reopen on the same desktop is exercised by rapid_reopen_check.py.
    first.pop("browser").wait(timeout=15)
    second = sample("tauri", args.exe, args.seed, run, scenario=restart, resume_test_profile=True)
    print(json.dumps([first, second], ensure_ascii=False))


if __name__ == "__main__":
    main()
