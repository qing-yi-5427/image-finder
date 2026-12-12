"""Check native startup errors on private Windows desktops using an unpacked x64 app.

python startup_failure_check.py --exe APP/image-finder-tauri-probe.exe --out NEW_DIR
Requires Python 3.11+ and pywin32. The WebView2 test redirects only this process's browser search
to an empty directory. It does not simulate an unregistered Windows installation.
"""
import argparse
import ctypes
import hashlib
import json
import os
from pathlib import Path
import shutil
import subprocess
import time
import uuid

import pywintypes
import win32api
import win32con
import win32event
import win32gui
import win32job
import win32process
import win32service


CASES = ("empty_webview", "invalid_handshake", "early_exit", "timeout")
SIDECAR = """import { writeFileSync } from 'node:fs';
const mode = process.env.FIXTURE_STARTUP_MODE;
writeFileSync('started.json', JSON.stringify({mode, parent:process.ppid, pid:process.pid}), {flag:'wx'});
if (mode === 'early_exit') process.exit(23);
if (mode === 'invalid_handshake') {
  process.stdout.write(JSON.stringify({event:'media-ready', origin:'invalid', base:''}) + '\\n');
}
// Stay alive past the host's deadline even if it closes the input pipe.
setInterval(() => {}, 60000);
"""


def digest(file):
    with file.open("rb") as stream:
        return hashlib.file_digest(stream, "sha256").hexdigest()


def environment(folder, runtime):
    env = {key: value for key, value in os.environ.items()
           if not key.upper().startswith(("WEBVIEW2_", "IMAGE_FINDER_", "NODE_", "ELECTRON_"))}
    for key, name in (("TEMP", "tmp"), ("TMP", "tmp"), ("APPDATA", "roaming"),
                      ("LOCALAPPDATA", "local"), ("WEBVIEW2_USER_DATA_FOLDER", "webview"),
                      ("IMAGE_FINDER_AI_HOME", "ai"), ("IMAGE_FINDER_PROBE_AI_HOME", "ai")):
        path = folder / name
        path.mkdir(exist_ok=True)
        env[key] = str(path)
    env["IMAGE_FINDER_PROBE_DATA"] = str(folder)
    env["IMAGE_FINDER_AI_BOOTSTRAP_DISABLED"] = "1"
    env["WEBVIEW2_ADDITIONAL_BROWSER_ARGUMENTS"] = (
        "--disable-background-networking --disable-component-update --proxy-server=127.0.0.1:9")
    if folder.name == "empty_webview":
        empty = folder / "empty-browser"
        empty.mkdir()
        env["WEBVIEW2_BROWSER_EXECUTABLE_FOLDER"] = str(empty)
    else:
        env["IMAGE_FINDER_PROBE_RUNTIME"] = str(runtime)
        env["FIXTURE_STARTUP_MODE"] = folder.name
    return env


def accounting(job):
    return win32job.QueryInformationJobObject(job, win32job.JobObjectBasicAccountingInformation)


def sample_surface(window, width, height):
    """Inspect nine test-client pixels without retaining a screenshot."""
    try:
        dc = win32gui.GetDC(window)
        try:
            pixels = [win32gui.GetPixel(dc, width * col // 4, height * row // 4)
                      for col in (1, 2, 3) for row in (1, 2, 3)]
        finally:
            win32gui.ReleaseDC(window, dc)
    except pywintypes.error:
        return "unavailable"
    if any(p < 0 or p > 0xFFFFFF for p in pixels):
        return "unavailable"
    if all(all(((p >> shift) & 255) >= 245 for shift in (0, 8, 16)) for p in pixels):
        return "nearWhite"
    return "uniform" if len(set(pixels)) == 1 else "varied"


def dialog_controls(window, pid):
    controls = []

    def collect(child, _):
        if win32process.GetWindowThreadProcessId(child)[1] != pid:
            return
        control = {"class": win32gui.GetClassName(child), "id": win32gui.GetDlgCtrlID(child),
                   "visible": bool(win32gui.IsWindowVisible(child))}
        if control["class"] in ("Static", "Button"):
            # GetWindowText cannot read another process's controls.
            buffer = ctypes.create_unicode_buffer(1024)
            ok = ctypes.windll.user32.SendMessageTimeoutW(
                ctypes.c_void_p(child), win32con.WM_GETTEXT, len(buffer), buffer,
                win32con.SMTO_ABORTIFHUNG, 200, None)
            control["text"] = buffer.value if ok else ""
        controls.append(control)

    win32gui.EnumChildWindows(window, collect, None)
    return controls


def inspect_windows(desktop, pid, start, observations, dialogs):
    win32api.SetLastError(0)
    try:
        windows = desktop.EnumDesktopWindows()
    except pywintypes.error as error:
        if error.winerror:
            raise
        return None
    dialog = None
    for handle in windows:
        window = int(handle)
        if win32process.GetWindowThreadProcessId(window)[1] != pid or not win32gui.IsWindowVisible(window):
            continue
        title = win32gui.GetWindowText(window)
        window_class = win32gui.GetClassName(window)
        if window_class != "#32770":
            _, _, width, height = win32gui.GetClientRect(window)
            if win32gui.IsIconic(window) or width < 400 or height < 300:
                continue
            now = round((time.monotonic() - start) * 1000, 2)
            item = observations.setdefault(window, {
                "title": title, "class": window_class, "client": [width, height],
                "firstMs": now, "surfaceSamples": [],
            })
            item["lastMs"] = now
            item["observedSpanMs"] = round(now - item["firstMs"], 2)
            samples = item["surfaceSamples"]
            if not samples or now - samples[-1][0] >= 1000:
                samples.append([now, sample_surface(window, width, height)])
            continue
        controls = dialog_controls(window, pid)
        dialogs[window] = {"title": title, "class": window_class, "controls": controls}
        text = " ".join(c["text"] for c in controls if c["class"] == "Static" and c["visible"]).strip()
        button = win32gui.FindWindowEx(window, 0, "Button", None)
        # The only button in an MB_OK message box can be mapped to IDCANCEL.
        if (title == "Image Finder" and text and button and win32gui.IsWindowVisible(button)
                and win32gui.GetDlgCtrlID(button) in (win32con.IDOK, win32con.IDCANCEL)
                and not win32gui.FindWindowEx(window, button, "Button", None)):
            dialog = dialogs[window], text, button
    return dialog


def check_failure(desktop, job, process, pid, folder, start):
    case = folder.name
    observations = {}
    dialogs = {}
    deadline = start + (28 if case == "timeout" else 12)
    while time.monotonic() < deadline:
        if win32event.WaitForSingleObject(process, 10) != win32event.WAIT_TIMEOUT:
            raise AssertionError((case, "early exit", win32process.GetExitCodeProcess(process), dialogs))
        dialog = inspect_windows(desktop, pid, start, observations, dialogs)
        if dialog:
            break
    else:
        raise TimeoutError((case, "missing error", dialogs, observations, accounting(job)))
    details, text, button = dialog
    prompt_ms = round((time.monotonic() - start) * 1000, 2)
    expected = "WebView2" if case == "empty_webview" else "图片服务"
    assert expected in text and any("\u4e00" <= ch <= "\u9fff" for ch in text), (case, dialogs)
    if case == "timeout":
        assert prompt_ms >= 15000, prompt_ms
    before = accounting(job)
    marker = folder / "started.json"
    if case == "empty_webview":
        assert before["TotalProcesses"] == 1 and not marker.exists(), before
    else:
        started = json.loads(marker.read_text(encoding="utf8"))
        assert started["mode"] == case and started["parent"] == pid and started["pid"] != pid
        # WebView2 may already have children. The failed Node backend must be gone
        # before the prompt, even when the user leaves that prompt open.
        pids = win32job.QueryInformationJobObject(job, win32job.JobObjectBasicProcessIdList)
        assert before["TotalProcesses"] >= 2 and pid in pids and started["pid"] not in pids, (case, pids)
    # This handle belongs to the one tested host on this case's new private desktop.
    assert win32process.GetWindowThreadProcessId(button)[1] == pid
    win32gui.PostMessage(button, win32con.BM_CLICK, 0, 0)
    if win32event.WaitForSingleObject(process, 5000) != win32event.WAIT_OBJECT_0:
        raise TimeoutError(f"{case} failed to exit after OK")
    code = win32process.GetExitCodeProcess(process)
    # Check for natural browser-tree teardown before closing the job handle.
    stopped = time.monotonic()
    after = accounting(job)
    while after["ActiveProcesses"] and time.monotonic() - stopped < 5:
        time.sleep(0.02)
        after = accounting(job)
    settle_ms = round((time.monotonic() - stopped) * 1000, 2)
    assert code != 0 and after["ActiveProcesses"] == 0, (
        case, code, prompt_ms, settle_ms, before, after, dialogs, observations)
    if case == "empty_webview":
        assert after["TotalProcesses"] == 1, after
    assert not any(folder.rglob("catalog.sqlite*")), "Unexpected database creation"
    return {
        "case": case, "title": details["title"], "dialogClass": details["class"],
        "buttonId": next(c["id"] for c in details["controls"] if c["class"] == "Button"),
        "message": text, "promptMs": prompt_ms, "exitCode": code,
        "visibleMainWindowsThroughPrompt": list(observations.values()),
        "totalProcesses": after["TotalProcesses"], "activeAtPrompt": before["ActiveProcesses"],
        "backendActiveAtPrompt": False, "activeAfterTeardown": after["ActiveProcesses"],
        "treeSettleMs": settle_ms, "fixtureStarted": marker.exists(),
        "catalogCreated": False,
    }


def run(exe, folder, runtime):
    folder.mkdir()
    env = environment(folder, runtime)
    name = "ImageFinderStartup-" + uuid.uuid4().hex
    original = win32service.GetThreadDesktop(win32api.GetCurrentThreadId())
    desktop = win32service.CreateDesktop(name, 0, 0x01FF, None)
    job = process = thread = None
    try:
        # Control text and button messages require the same desktop. This changes
        # only the calling thread's association, never the visible desktop.
        desktop.SetThreadDesktop()
        # Assign the suspended host first so even a child that immediately exits
        # is counted. Closing this dedicated job is only an emergency cleanup.
        job = win32job.CreateJobObject(None, name)
        limits = win32job.QueryInformationJobObject(job, win32job.JobObjectExtendedLimitInformation)
        limits["BasicLimitInformation"]["LimitFlags"] |= win32job.JOB_OBJECT_LIMIT_KILL_ON_JOB_CLOSE
        win32job.SetInformationJobObject(job, win32job.JobObjectExtendedLimitInformation, limits)
        startup = win32process.STARTUPINFO()
        startup.lpDesktop = name
        process, thread, pid, _ = win32process.CreateProcess(
            str(exe), subprocess.list2cmdline([str(exe), "--start-paused"]), None, None, False,
            win32con.CREATE_NO_WINDOW | win32con.CREATE_SUSPENDED, env, str(folder), startup)
        win32job.AssignProcessToJobObject(job, process)
        start = time.monotonic()
        win32process.ResumeThread(thread)
        return check_failure(desktop, job, process, pid, folder, start)
    finally:
        if job is not None:
            job.Close()
        if process is not None:
            if win32event.WaitForSingleObject(process, 250) == win32event.WAIT_TIMEOUT:
                win32process.TerminateProcess(process, 1)
                win32event.WaitForSingleObject(process, 5000)
            thread.Close()
            process.Close()
        original.SetThreadDesktop()
        desktop.CloseDesktop()


def main():
    if not __debug__:
        raise RuntimeError("Run with Python assertions enabled")
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--exe", type=Path, required=True)
    parser.add_argument("--out", type=Path, required=True)
    parser.add_argument("--cases", nargs="+", choices=CASES, default=CASES)
    args = parser.parse_args()
    exe = args.exe.resolve(strict=True)
    node = exe.parent / "backend/node.exe"
    out = args.out.resolve()
    out.mkdir(parents=True, exist_ok=False)
    runtime = out / "fixture"
    runtime.mkdir()
    shutil.copyfile(node, runtime / "node.exe")
    (runtime / "sidecar.mjs").write_text(SIDECAR, encoding="utf8")
    results = {"hostSha256": digest(exe), "nodeSha256": digest(node), "cases": []}
    for case in args.cases:
        observation = run(exe, out / case, runtime)
        results["cases"].append(observation)
        (out / "result.json").write_text(json.dumps(results, indent=2, ensure_ascii=False) + "\n", encoding="utf8")
        print(case, observation["promptMs"], observation["exitCode"], flush=True)
    visible = [c["case"] for c in results["cases"] if c["visibleMainWindowsThroughPrompt"]]
    assert not visible, f"Unexpected visible application windows: {visible}"


if __name__ == "__main__":
    main()
