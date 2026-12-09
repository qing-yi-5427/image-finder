"""Read real catalog handoffs and inspect a selection in a private in-process Windows Shell view."""

import ctypes
from ctypes import wintypes
import json
import os
from pathlib import Path
import subprocess
import threading
import time

import pythoncom
import win32con
import win32gui
import win32process
from win32com.shell import shell, shellcon


def catalog_handoffs(executable, root):
    seed = root / "seed"
    program = executable.parent / "backend"
    env = {k: v for k, v in os.environ.items() if not k.upper().startswith(("IMAGE_FINDER_", "WEBVIEW2_"))}
    for key, name in [
        ("APPDATA", "roaming"),
        ("LOCALAPPDATA", "local"),
        ("TEMP", "tmp"),
        ("TMP", "tmp"),
        ("IMAGE_FINDER_AI_HOME", "ai"),
    ]:
        env[key] = str(seed / name)
    env["IMAGE_FINDER_AI_BOOTSTRAP_DISABLED"] = "1"
    env["IMAGE_FINDER_AI_SCRIPTS"] = str(program / "ai-runtime")
    args = [
        program / "node.exe",
        program / "sidecar.mjs",
        "--profile=" + str(seed / "profile"),
        "--catalog=" + str(seed / "catalog"),
        "--start-paused",
    ]
    service = subprocess.Popen(
        args,
        cwd=seed,
        env=env,
        stdin=subprocess.PIPE,
        stdout=subprocess.PIPE,
        text=True,
        encoding="utf8",
        creationflags=subprocess.CREATE_NO_WINDOW,
    )
    deadline = threading.Timer(15, service.kill)
    deadline.start()
    request_id = 0

    def rpc(message):
        nonlocal request_id
        request_id += 1
        service.stdin.write(json.dumps({"id": request_id, **message}) + "\n")
        service.stdin.flush()
        reply = json.loads(service.stdout.readline())
        assert reply["id"] == request_id, reply
        return reply

    try:
        row = next(
            v
            for v in rpc({"method": "files.query", "payload": {}})["result"]["items"]
            if v["relativePath"].endswith("10203040_p0.png")
        )
        original = (seed / "images" / row["relativePath"]).resolve(strict=True)
        assert original.is_relative_to((seed / "images").resolve(strict=True))
        for method, action in [("files.reveal", "reveal"), ("files.open", "open")]:
            step = rpc({"kind": "fileAction", "method": method, "payload": {"fileId": row["id"]}})["result"]
            assert step["action"] == action and Path(step["argument"]).resolve(strict=True) == original
            # The application-level Shell broker is shared with the interactive user.
            # Abort this handoff; a separate private IExplorerBrowser consumes the PIDL.
            assert "error" in rpc(
                {"kind": "fileReply", "token": step["token"], "error": "isolated test handoff"}
            )
        return {
            "relativePath": str(original.relative_to(seed / "images")),
            "catalogIdMatched": True,
            "resolvedOpenAndReveal": True,
        }
    finally:
        deadline.cancel()
        service.stdin.close()
        try:
            service.wait(5)
        except subprocess.TimeoutExpired:
            service.kill()
            service.wait()
        service.stdout.close()


def associations():
    query = ctypes.windll.shlwapi.AssocQueryStringW
    query.argtypes = [
        wintypes.DWORD,
        wintypes.DWORD,
        wintypes.LPCWSTR,
        wintypes.LPCWSTR,
        wintypes.LPWSTR,
        ctypes.POINTER(wintypes.DWORD),
    ]
    outcomes = {}
    for extension in [".jpg", ".jpeg", ".png", ".webp", ".avif", ".gif", ".tif", ".tiff"]:

        def get(kind):
            size = wintypes.DWORD(4096)
            buf = ctypes.create_unicode_buffer(size.value)
            return buf.value if query(0, kind, extension, None, buf, ctypes.byref(size)) == 0 else ""

        outcomes[extension] = {
            "hasDelegateExecute": bool(get(18)),
            "packagedDefault": get(20).startswith("AppX"),
        }
    return outcomes


def inspect_selection(folder, get_files):
    pythoncom.OleInitialize()
    source = json.loads((folder.parent / "handoffs.json").read_text(encoding="utf8"))
    images = (folder.parent / "seed" / "images").resolve(strict=True)
    original = (images / source["relativePath"]).resolve(strict=True)
    assert original.is_relative_to(images)
    hwnd = win32gui.CreateWindowEx(
        win32con.WS_EX_NOACTIVATE,
        "STATIC",
        "Private native Shell view",
        win32con.WS_POPUP,
        40,
        40,
        800,
        600,
        0,
        0,
        0,
        None,
    )
    win32gui.ShowWindow(hwnd, win32con.SW_SHOWNOACTIVATE)
    view = pythoncom.CoCreateInstance(
        pythoncom.MakeIID("{71F96385-DDD6-48D3-A0C1-AE06E8B055FB}"),
        None,
        pythoncom.CLSCTX_INPROC_SERVER,
        shell.IID_IExplorerBrowser,
    )
    try:
        view.SetOptions(8 | 128)  # EBO_NOTRAVELLOG | EBO_NOPERSISTVIEWSTATE
        view.Initialize(hwnd, (0, 0, 800, 600), (shellcon.FVM_DETAILS, shellcon.FWF_NOCLIENTEDGE))
        absolute = shell.SHParseDisplayName(str(original), 0)[0]
        view.BrowseToIDList(absolute[:-1], shellcon.SBSP_ABSOLUTE)
        deadline = time.monotonic() + 4
        while time.monotonic() < deadline:
            pythoncom.PumpWaitingMessages()
            try:
                folder_view = view.GetCurrentView(shell.IID_IFolderView)
                if folder_view.ItemCount(shellcon.SVGIO_ALLVIEW) >= 2:
                    break
            except pythoncom.com_error:
                pass
            time.sleep(0.02)
        else:
            raise TimeoutError("Shell did not enumerate the fixture directory")
        shell_view = view.GetCurrentView(shell.IID_IShellView)
        assert win32process.GetWindowThreadProcessId(shell_view.GetWindow())[1] == os.getpid()
        shell_view.SelectItem(
            absolute[-1:],
            shellcon.SVSI_SELECT
            | shellcon.SVSI_DESELECTOTHERS
            | shellcon.SVSI_ENSUREVISIBLE
            | shellcon.SVSI_FOCUSED,
        )
        pythoncom.PumpWaitingMessages()
        selected = get_files(shell_view.GetItemObject(shellcon.SVGIO_SELECTION, pythoncom.IID_IDataObject))
        assert selected == [original], selected
        return {
            "windowsShellControl": "IExplorerBrowser",
            "viewOwnedByPrivateProcess": True,
            "selectedRelativePath": str(selected[0].relative_to(images)),
            "selectedCount": len(selected),
        }
    finally:
        view.Destroy()
        win32gui.DestroyWindow(hwnd)
