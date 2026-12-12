"""Close a real product window with a current-image analysis in flight, then reopen its catalog.

The private model directory contains a deliberately slow worker to make shutdown
deterministic. Requires an unpacked Tauri layout, pywin32, psutil and websockets.
"""
import argparse
import hashlib
import json
from pathlib import Path
import shutil
import sqlite3
import time
from contextlib import closing

import psutil
import win32api
import win32con
import win32event
import win32gui
import win32process

from paired_page import page_session, wait_for
from paired_run import browser_for_restart, sample
from pixiv_flow_check import private_run


def configure_worker(home, node):
    python = home / "python" / "python.exe"
    python.parent.mkdir()
    shutil.copy2(node, python)
    model_dir = home / "models" / "wd"
    model_dir.mkdir(parents=True)
    files = {}
    for name in ("model.onnx", "selected_tags.csv"):
        content = b"lifecycle fixture"
        (model_dir / name).write_bytes(content)
        files[name] = {"bytes":len(content),"sha256":hashlib.sha256(content).hexdigest()}
    marker = {"format":1,"preprocess":"clip-rgba-white-bicubic-square224-meanstd-v2","files":{"wd":files}}
    (home / "models-ready.json").write_text(json.dumps(marker))
    # Use the isolated Node executable as a stand-in for the optional inference runtime.
    # Its result is withheld as a real slow inference would be. No model is loaded.
    (home / "ai-worker.py").write_text("""
const fs = require('node:fs');
const path = require('node:path');
process.stdin.once('data', () => {
  fs.writeFileSync(path.join(process.argv[2], 'entered'), String(process.pid));
  setTimeout(() => process.exit(0), 25000);
});
""".strip(), encoding="utf8")
    return python


def run_case(mode, executable, node, seed, run):
    observed = {}
    def work(port, mode, _desktop, host, _run):
        with page_session(port, mode) as (js, _):
            wait_for(lambda: js("typeof window.imageFinder?.invoke"), lambda t: t == "function", "renderer")
            status = js("window.imageFinder.invoke('ai.status',{})")
            home = Path(status["home"]).resolve()
            assert home == run / "profile" / "ai-runtime"
            python = configure_worker(home, node)
            assert js("window.imageFinder.invoke('ai.status',{}).then(s=>s.models.find(m=>m.kind==='wd').ready)")
            js("window.imageFinder.invoke('danbooru.pause',{})")
            file_id = js("window.imageFinder.invoke('files.query',{limit:1}).then(p=>p.items[0].id)")
            js("window.imageFinder.invoke('ai.runCurrent',{fileId:"+json.dumps(file_id)+"}).catch(()=>{}); true")
            entered = home / "entered"
            wait_for(entered.is_file, bool, "slow fixture received the real inference request")
            worker = psutil.Process(int(entered.read_text()))
            service = worker.parent()
            assert Path(worker.exe()).resolve() == python and psutil.Process(host) in worker.parents()
            observed["worker"] = worker
            observed["serviceHandle"] = win32api.OpenProcess(0x101000, False, service.pid)
            if mode == "tauri":
                observed["browser"] = browser_for_restart(host)
            observed["start"] = time.monotonic()
            return {}

    def reopened(port, mode, _desktop, _pid, _run):
        with page_session(port, mode) as (js, _):
            wait_for(lambda: js("typeof window.imageFinder?.invoke"), lambda t: t == "function", "reopened renderer")
            counts = js("window.imageFinder.invoke('ai.progress',{}).then(s=>s.queues.find(q=>q.kind==='wd').counts)")
            assert counts["running"] == counts["done"] == 0 and counts["waiting"] == 1, counts
            assert js("window.imageFinder.invoke('files.query',{}).then(p=>p.total)") == 4
            return {"pendingAfterRestart":counts["waiting"]}

    try:
        sample(mode, executable, seed, run, scenario=work, managed_ai=True)
        close_ms = round((time.monotonic()-observed["start"])*1000, 2)
        handle = observed["serviceHandle"]
        assert win32event.WaitForSingleObject(handle, 1000) == win32event.WAIT_OBJECT_0
        exit_code = win32process.GetExitCodeProcess(handle)
        worker_survived = observed["worker"].is_running()
    finally:
        worker = observed.get("worker")
        if worker and worker.is_running():
            worker.kill()
            worker.wait(4)
        if observed.get("serviceHandle"):
            observed["serviceHandle"].Close()
    with closing(sqlite3.connect((run/"catalog"/"catalog.sqlite").as_uri()+"?mode=ro",uri=True)) as db:
        assert db.execute("pragma quick_check").fetchone() == ("ok",)
        reason = db.execute("select reason from danbooru_state where id=1").fetchone()[0]
    if mode == "tauri":
        observed["browser"].wait(timeout=15)  # Outside the measured close interval.
    restart = sample(mode, executable, seed, run, scenario=reopened, managed_ai=True, resume_test_profile=True)
    return {"closeMs":close_ms,"serviceExitCode":exit_code,"inferenceChildSurvivedClose":worker_survived,
            "danbooruReasonOnDiskBeforeReopen":reason,"waitingAfterRestart":restart["pendingAfterRestart"],"visibleFilesAfterRestart":4}


def crash_case(mode, exe, seed, run):
    def target(port, mode, _desktop, host_pid, _run):
        with page_session(port, mode) as (js, _):
            wait_for(lambda: js("typeof window.imageFinder?.invoke"), lambda t: t == "function", "renderer")
            assert js("window.imageFinder.invoke('files.query',{}).then(r=>r.total)") == 4
            js("""window.auditEvents = {progress:0,power:0};
                window.imageFinder.onProgress(() => window.auditEvents.progress++);
                window.imageFinder.onAppEvent(e => {if(e.type === 'power')window.auditEvents.power++}); true""")
            time.sleep(3.4)
            events = js("window.auditEvents")
            assert events["progress"] >= 2
            host = psutil.Process(host_pid)
            def services():
                result = []
                for child in host.children():
                    try:
                        args = child.cmdline()
                    except (psutil.NoSuchProcess, psutil.AccessDenied):
                        continue
                    if str(run/"catalog") in args or "--catalog="+str(run/"catalog") in args:
                        result.append(child)
                return result
            owned = services()
            assert len(owned) == 1 and owned[0].ppid() == host_pid
            owned[0].kill()
            owned[0].wait(4)
            result = js("""(async () => {
                const start=performance.now();
                const state=await Promise.race([window.imageFinder.invoke('files.query',{}).then(()=> 'ok',()=> 'rejected'),
                    new Promise(resolve=>setTimeout(()=>resolve('timeout'),2000))]);
                return {state,ms:performance.now()-start};
            })()""")
            assert result["state"] == "rejected" and not services()
            return {"idleEventsOver3p4s":events,"readAfterServiceExit":result,"autoRestarted":False,
                    "browser":browser_for_restart(host_pid) if mode=="tauri" else None}
    result = sample(mode, exe, seed, run, scenario=target)
    browser = result.pop("browser")
    if browser:
        browser.wait(timeout=15)
    def recover(port, mode, _desktop, _pid, _run):
        with page_session(port, mode) as (js, _):
            wait_for(lambda: js("typeof window.imageFinder?.invoke"), lambda t: t == "function", "renderer")
            assert js("window.imageFinder.invoke('files.query',{}).then(p=>p.total)") == 4
            return {"reopened":True}
    sample(mode, exe, seed, run, scenario=recover, resume_test_profile=True)
    return {**result,"reopened":True}


def stalled_case(exe, seed, root):
    """Exercise the 40 s exit deadline with an instrumented, disposable service copy."""
    program = root / "stalled-program"
    program.mkdir()
    host_copy = program / exe.name
    shutil.copy2(exe, host_copy)
    shutil.copytree(exe.parent / "backend", program / "backend")
    sidecar = program / "backend" / "sidecar.mjs"
    code = sidecar.read_text(encoding="utf8")
    marker = "\n  closing = true;"
    assert code.count(marker) == 1
    sidecar.write_text(code.replace(marker, marker + "\n  await new Promise(ok => setTimeout(ok, 90000));"), encoding="utf8")

    def close(port, mode, desktop, host_pid, run):
        with page_session(port, mode) as (js, _):
            wait_for(lambda: js("typeof window.imageFinder?.invoke"), lambda value: value == "function", "renderer")
            assert js("window.imageFinder.invoke('files.query',{}).then(p=>p.total)") == 4
        host = psutil.Process(host_pid)
        service, = [p for p in host.children() if Path(p.exe()).resolve() == (program / "backend/node.exe").resolve()]
        assert "--catalog=" + str(run / "catalog") in service.cmdline()
        window, = [h for h in desktop.EnumDesktopWindows()
                   if win32process.GetWindowThreadProcessId(h)[1] == host_pid
                   and win32gui.GetWindowText(h) == "Image Finder" and win32gui.IsWindowVisible(h)]
        handle = win32api.OpenProcess(0x101000, False, service.pid)
        try:
            start = time.monotonic()
            win32gui.PostMessage(window, win32con.WM_CLOSE, 0, 0)
            assert win32event.WaitForSingleObject(handle, 48000) == win32event.WAIT_OBJECT_0
            elapsed = round(1000 * (time.monotonic() - start), 2)
            assert 39_900 <= elapsed < 48_000
            exit_code = win32process.GetExitCodeProcess(handle)
            assert exit_code != 0
            return {"closed_via_ui":True, "serviceExitMs":elapsed, "serviceExitCode":exit_code}
        finally:
            handle.Close()

    return sample("tauri", host_copy, seed, root/"stalled-profile", scenario=close)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    for name in ("electron","preview2","candidate","seed"):
        parser.add_argument("--"+name, type=lambda v:Path(v).resolve(), required=True)
    parser.add_argument("--out", type=Path, help="Save the measured results as JSON")
    parser.add_argument("--check-stall", action="store_true", help="Also check the real deadline for a stuck private sidecar")
    args = parser.parse_args()
    with private_run() as tmp:
        node = args.candidate.parent / "backend" / "node.exe"
        results = {}
        for name in ("electron","preview2","candidate"):
            mode = "electron" if name == "electron" else "tauri"
            result = run_case(mode, getattr(args,name), node, args.seed, Path(tmp)/name)
            results[name] = result
            print(name, json.dumps(result), flush=True)
        for name in ("electron","candidate"):
            assert not results[name]["inferenceChildSurvivedClose"]
            assert results[name]["danbooruReasonOnDiskBeforeReopen"] == "shutdown"
        # Electron tears down the IPC child after it acknowledges service.close().
        assert results["candidate"]["serviceExitCode"] == 0
        crash = {}
        for name in ("electron","preview2","candidate"):
            mode = "electron" if name == "electron" else "tauri"
            crash[name] = crash_case(mode,getattr(args,name),args.seed,Path(tmp)/(name+"-crash"))
            print(name+"-crash", json.dumps(crash[name]), flush=True)
        stall = stalled_case(args.candidate, args.seed, Path(tmp)) if args.check_stall else None
    if args.out:
        hosts = {name:hashlib.sha256(getattr(args,name).read_bytes()).hexdigest()
                 for name in ("electron","preview2","candidate")}
        args.out.write_text(json.dumps({"hostSha256":hosts,"normalClose":results,"serviceLoss":crash,
                                        **({"stalledService":stall} if stall else {})}, indent=2)+"\n",
                            encoding="utf8")


if __name__ == "__main__":
    main()
