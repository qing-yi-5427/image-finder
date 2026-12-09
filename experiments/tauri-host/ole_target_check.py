"""Exercise a frozen host against a separate OLE receiver on its private test desktop."""

import argparse
import hashlib
import json
import os
from pathlib import Path
import shutil
import struct
import subprocess
import sys
import time
import traceback

import pythoncom
import win32api
import win32con
import win32event
import win32gui
import win32process
import win32service
from win32com.server.util import wrap
from win32com.shell import shell

from paired_page import page_session, wait_for
from paired_run import sample
from private_shell_view import associations, catalog_handoffs, inspect_selection


def log(folder, name, value):
    with (folder / name).open("a", encoding="utf8") as f:
        f.write(json.dumps(value, ensure_ascii=False) + "\n")


def phase(folder):
    value = (folder / "phase.txt").read_text(encoding="ascii")
    assert value in ("control", "host", "gallery")
    return value


def desktop_name():
    handle = win32service.GetThreadDesktop(win32api.GetCurrentThreadId())
    return win32service.GetUserObjectInformation(handle, 2)


def get_files(data):
    medium = data.GetData((win32con.CF_HDROP, None, pythoncom.DVASPECT_CONTENT, -1, pythoncom.TYMED_HGLOBAL))
    raw = medium.data
    offset, _, _, _, wide = struct.unpack_from("<IiiII", raw)
    assert wide and offset >= 20
    return [Path(v) for v in raw[offset:].decode("utf-16-le").split("\0") if v]


class Receiver:
    _com_interfaces_ = [pythoncom.IID_IDropTarget]
    _public_methods_ = ["DragEnter", "DragOver", "DragLeave", "Drop"]

    def __init__(self, folder, originals):
        self.folder = folder
        self.originals = originals
        self.count = 0

    def DragEnter(self, data, keys, pt, effect):
        files = get_files(data)
        assert files == self.originals
        self.count = 0
        log(
            self.folder,
            "events.jsonl",
            {
                "action": "DragEnter",
                "pid": os.getpid(),
                "files": [
                    str(p.relative_to((self.folder.parent / "seed" / "images").resolve(strict=True)))
                    for p in files
                ],
            },
        )
        return effect & 1

    def DragOver(self, keys, pt, effect):
        if not self.count:
            log(self.folder, "events.jsonl", {"action": "DragOver", "pid": os.getpid()})
        self.count += 1
        return effect & 1

    def DragLeave(self):
        log(self.folder, "events.jsonl", {"action": "DragLeave", "pid": os.getpid()})

    def Drop(self, data, keys, pt, effect):
        files = get_files(data)
        assert files == self.originals
        destination = self.folder / ("received-" + phase(self.folder))
        destination.mkdir()
        hashes = []
        for p in files:
            output = destination / p.name
            shutil.copyfile(p, output)
            digest = hashlib.sha256(output.read_bytes()).hexdigest()
            assert digest == hashlib.sha256(p.read_bytes()).hexdigest()
            hashes.append(digest)
        log(self.folder, "events.jsonl", {"action": "Drop", "pid": os.getpid(), "hashes": hashes})
        return effect & 1


def receiver(folder):
    name = desktop_name()
    assert name.startswith("ImageFinderLab-")
    paths = [
        Path(v).resolve(strict=True) for v in json.loads((folder / "paths.json").read_text(encoding="utf8"))
    ]
    assert len(paths) == 2 and all(
        p.is_relative_to((folder.parent / "seed" / "images").resolve(strict=True)) for p in paths
    )
    pythoncom.OleInitialize()
    obj = wrap(Receiver(folder, paths), pythoncom.IID_IDropTarget)

    def procedure(hwnd, message, wparam, lparam):
        if message == win32con.WM_CLOSE:
            win32gui.DestroyWindow(hwnd)
            return 0
        if message == win32con.WM_DESTROY:
            win32gui.PostQuitMessage(0)
            return 0
        return win32gui.DefWindowProc(hwnd, message, wparam, lparam)

    cls = win32gui.WNDCLASS()
    cls.hInstance = win32api.GetModuleHandle(None)
    cls.lpszClassName = "ImageFinderPrivateDropTarget"
    cls.lpfnWndProc = procedure
    atom = win32gui.RegisterClass(cls)
    x, y, w, h = [win32api.GetSystemMetrics(i) for i in (76, 77, 78, 79)]
    hwnd = win32gui.CreateWindowEx(
        win32con.WS_EX_TOPMOST | win32con.WS_EX_NOACTIVATE,
        atom,
        "File drop receiver",
        win32con.WS_POPUP,
        x,
        y,
        max(w, 1),
        max(h, 1),
        0,
        0,
        cls.hInstance,
        None,
    )
    win32gui.ShowWindow(hwnd, win32con.SW_SHOWNOACTIVATE)
    pythoncom.RegisterDragDrop(hwnd, obj)
    stream = pythoncom.CreateStreamOnHGlobal()
    pythoncom.CoMarshalInterface(
        stream, pythoncom.IID_IDropTarget, obj, pythoncom.MSHCTX_LOCAL, pythoncom.MSHLFLAGS_NORMAL
    )
    length = stream.Seek(0, 2)
    stream.Seek(0, 0)
    (folder / "target.bin").write_bytes(stream.Read(length))
    own_origin = win32gui.WindowFromPoint((0, 0)) == hwnd
    log(
        folder,
        "ready.jsonl",
        {"pid": os.getpid(), "hwnd": hwnd, "desktop": name, "originHitsReceiver": own_origin},
    )
    try:
        win32gui.PumpMessages()
    finally:
        try:
            pythoncom.RevokeDragDrop(hwnd)
        except pythoncom.com_error:
            pass


def control_sender(folder):
    assert desktop_name().startswith("ImageFinderLab-")
    pythoncom.OleInitialize()
    stream = pythoncom.CreateStreamOnHGlobal()
    stream.Write((folder / "target.bin").read_bytes())
    stream.Seek(0, 0)
    target = pythoncom.CoUnmarshalInterface(stream, pythoncom.IID_IDropTarget)
    (folder / "target.bin").unlink()
    originals = json.loads((folder / "paths.json").read_text(encoding="utf8"))
    ids = [shell.SHParseDisplayName(p, 0)[0] for p in originals]
    data = shell.SHCreateShellItemArrayFromIDLists(ids).BindToHandler(
        None, shell.BHID_DataObject, pythoncom.IID_IDataObject
    )
    assert target.DragEnter(data, 1, (32, 32), 1) == 1
    assert target.DragOver(1, (32, 32), 1) == 1
    assert target.Drop(data, 0, (32, 32), 1) == 1
    log(folder, "control.jsonl", {"pid": os.getpid(), "drop": True})


def shell_view(folder):
    assert desktop_name().startswith("ImageFinderLab-")
    log(folder, "view.jsonl", inspect_selection(folder, get_files))


def start_child(role, folder, desktop):
    name = win32service.GetUserObjectInformation(desktop, 2)
    assert name.startswith("ImageFinderLab-")
    si = win32process.STARTUPINFO()
    si.lpDesktop = name
    argv = [sys.executable, str(Path(__file__).resolve()), "--child", role, str(folder)]
    return win32process.CreateProcess(
        sys.executable,
        subprocess.list2cmdline(argv),
        None,
        None,
        False,
        win32con.CREATE_NO_WINDOW,
        None,
        str(folder),
        si,
    )


def rows(folder, filename):
    file = folder / filename
    if not file.exists():
        return []
    return [json.loads(line) for line in file.read_text(encoding="utf8").splitlines() if line]


def scenario(port, mode, desktop, pid, run):
    with page_session(port, mode) as (js, _):
        gallery = wait_for(
            lambda: js("document.querySelectorAll('[data-file-id]').length"), lambda n: n >= 4, "gallery"
        )
        files = js("window.imageFinder.invoke('files.query',{}).then(r=>r.items)")
        first = files[0]
        second = next(v for v in files if Path(v["relativePath"]).parent != Path(first["relativePath"]).parent)
        ids = [v["id"] for v in [first, second]]
        images = (run.parent / "seed" / "images").resolve(strict=True)
        originals = [(images / v["relativePath"]).resolve(strict=True) for v in [first, second]]
        assert all(v.is_relative_to(images) for v in originals)
        (run / "paths.json").write_text(
            json.dumps([str(v) for v in originals], ensure_ascii=False), encoding="utf8"
        )
        children = []
        try:
            inspector = start_child("view", run, desktop)
            children.append(inspector)
            assert win32event.WaitForSingleObject(inspector[0], 9000) == win32event.WAIT_OBJECT_0
            assert win32process.GetExitCodeProcess(inspector[0]) == 0, rows(run, "error.jsonl")
            view_receipt = rows(run, "view.jsonl")[0]
            receiver_proc = start_child("receiver", run, desktop)
            children.append(receiver_proc)

            def ready_receipt():
                failures = rows(run, "error.jsonl")
                if failures:
                    raise RuntimeError(failures)
                return rows(run, "ready.jsonl")

            ready = wait_for(ready_receipt, bool, "OLE target")[0]
            assert ready["originHitsReceiver"] and ready["pid"] == receiver_proc[2]
            (run / "phase.txt").write_text("control", encoding="ascii")
            # Verify the real consumer can receive marshaled IDataObject callbacks
            # before testing whether the Shell can route pointer input here.
            ctrl = start_child("control", run, desktop)
            assert len({pid, receiver_proc[2], ctrl[2]}) == 3
            children.append(ctrl)
            assert win32event.WaitForSingleObject(ctrl[0], 8000) == win32event.WAIT_OBJECT_0
            assert win32process.GetExitCodeProcess(ctrl[0]) == 0, rows(run, "error.jsonl")
            control = rows(run, "events.jsonl")
            assert [v["action"] for v in control] == ["DragEnter", "DragOver", "Drop"]
            assert len(control[-1]["hashes"]) == 2
            main = next(
                h
                for h in desktop.EnumDesktopWindows()
                if win32process.GetWindowThreadProcessId(h)[1] == pid
                and win32gui.GetWindowText(h) == "Image Finder"
            )
            tid = win32process.GetWindowThreadProcessId(main)[0]

            def exercise_drop(label, trigger):
                (run / "phase.txt").write_text(label, encoding="ascii")
                before = len(rows(run, "events.jsonl"))
                js(trigger)

                def received():
                    return rows(run, "events.jsonl")[before:]

                # Send a release to the private source thread if the Windows drag loop is still active.
                time.sleep(0.2)
                if not any(e["action"] == "Drop" for e in received()):
                    for msg, keys in [(win32con.WM_MOUSEMOVE, 1), (win32con.WM_LBUTTONUP, 0)]:
                        win32api.PostThreadMessage(tid, msg, keys, win32api.MAKELONG(32, 32))
                        time.sleep(0.08)
                try:
                    events = wait_for(
                        received, lambda v: any(e["action"] == "Drop" for e in v), label + " receiver Drop", 3
                    )
                except TimeoutError:
                    win32gui.PostMessage(main, win32con.WM_CANCELMODE, 0, 0)
                    win32api.PostThreadMessage(tid, win32con.WM_KEYDOWN, win32con.VK_ESCAPE, 0)
                    win32api.PostThreadMessage(tid, win32con.WM_KEYUP, win32con.VK_ESCAPE, 0)
                    raise
                assert [e["action"] for e in events if e["action"] != "DragOver"] == ["DragEnter", "Drop"]
                assert events[-1]["hashes"] == control[-1]["hashes"]
                return events

            direct = exercise_drop(
                "host",
                f"window.oleResult=null;window.imageFinder.invoke('files.drag',{{fileIds:{json.dumps(ids)}}}).then(v=>window.oleResult=v,e=>window.oleResult={{error:String(e)}});true",
            )
            result = wait_for(lambda: js("window.oleResult"), bool, "host result")
            assert result == {"count": 2, "started": True}
            selectors = ['[data-file-id="' + v + '"] .if-card-image-button' for v in ids]
            for index, selector in enumerate(selectors):
                js(
                    f"document.querySelector({json.dumps(selector)}).dispatchEvent(new MouseEvent('click',{{bubbles:true,ctrlKey:{str(bool(index)).lower()}}}));true"
                )
            selected = js(
                "[...document.querySelectorAll('.if-card-image-button[aria-pressed=true]')].map(e=>e.closest('[data-file-id]').dataset.fileId)"
            )
            assert set(selected) == set(ids), selected
            gallery_drop = exercise_drop(
                "gallery",
                f"document.querySelector({json.dumps(selectors[0])}).dispatchEvent(new DragEvent('dragstart',{{bubbles:true,cancelable:true}}));true",
            )
            return {
                "privateShellSelection": view_receipt,
                "hostResult": result,
                "hostDropEvents": direct,
                "galleryDropEvents": gallery_drop,
                "controlEvents": control,
                "sourcePid": pid,
                "controlSenderPid": ctrl[2],
                "receiverPid": receiver_proc[2],
                "galleryCount": gallery,
            }
        finally:
            for process, thread, child, _ in children:
                if win32event.WaitForSingleObject(process, 0) == win32event.WAIT_TIMEOUT:
                    for h in desktop.EnumDesktopWindows():
                        if (
                            win32process.GetWindowThreadProcessId(h)[1] == child
                            and win32gui.GetWindowText(h) == "File drop receiver"
                        ):
                            win32gui.PostMessage(h, win32con.WM_CLOSE, 0, 0)
                    if win32event.WaitForSingleObject(process, 1500) == win32event.WAIT_TIMEOUT:
                        win32process.TerminateProcess(process, 1)
                process.Close()
                thread.Close()


if __name__ == "__main__":
    if len(sys.argv) == 4 and sys.argv[1] == "--child":
        folder = Path(sys.argv[3])
        try:
            {"receiver": receiver, "control": control_sender, "view": shell_view}[sys.argv[2]](folder)
        except Exception:
            log(folder, "error.jsonl", {"process": sys.argv[2], "error": traceback.format_exc()})
            raise
    else:
        parser = argparse.ArgumentParser(description=__doc__)
        parser.add_argument("--exe", type=Path, required=True)
        parser.add_argument("--out", type=Path, required=True)
        parser.add_argument("--expected-sha256", help="Check the extracted host against a release manifest")
        args = parser.parse_args()
        out = args.out.resolve()
        out.mkdir(parents=True, exist_ok=False)
        exe = args.exe.resolve(strict=True)
        digest = hashlib.sha256(exe.read_bytes()).hexdigest().upper()
        if args.expected_sha256 and digest != args.expected_sha256.upper():
            parser.error("The selected host differs from the supplied SHA-256")
        fixture = Path(__file__).resolve().parents[1] / "windows-shared-runtime" / "seed.mjs"
        subprocess.run([exe.parent / "backend" / "node.exe", fixture, out / "seed"], check=True)
        handoffs = catalog_handoffs(exe, out)
        (out / "handoffs.json").write_text(json.dumps(handoffs, ensure_ascii=False), encoding="utf8")
        result = sample("tauri", exe, out / "seed", out / "run", scenario=scenario)
        result.pop("closed_ms")  # This scenario includes external callbacks and process startup.
        result.update(
            {
                "catalogHandoffs": handoffs,
                "fileAssociations": associations(),
                "hostSha256": digest,
                "interaction": "DOM dragstart and private UI thread messages only",
                "remaining": [
                    "Cross-application paste on an independent window station",
                    "Physical-pointer drag",
                    "SHOpenFolderAndSelectItems opening the user's Explorer",
                    "Actual default image viewer and browser activation",
                ],
            }
        )
        (out / "results.json").write_text(json.dumps(result, ensure_ascii=False, indent=2), encoding="utf8")
        print(json.dumps(result))
