"""Check native AI folder selection and its sidecar reservation using disposable profiles."""
import argparse
import json
import os
from pathlib import Path
from queue import Queue
import shutil
import subprocess
import threading
import time


def protocol(args, run):
    backend = args.backend
    env = {k: v for k, v in os.environ.items() if not k.upper().startswith("IMAGE_FINDER_")}
    for key in ("TEMP", "TMP", "APPDATA", "LOCALAPPDATA"):
        directory = run / key
        directory.mkdir()
        env[key] = str(directory)
    env["IMAGE_FINDER_AI_SCRIPTS"] = str(backend / "ai-runtime")
    profile, catalog = run / "profile", run / "catalog"
    proc = subprocess.Popen([backend / "node.exe", args.sidecar or backend / "sidecar.mjs",
                             f"--profile={profile}", f"--catalog={catalog}", "--start-paused"],
                            env=env, cwd=run, stdin=subprocess.PIPE, stdout=subprocess.PIPE,
                            encoding="utf8", creationflags=subprocess.CREATE_NO_WINDOW)
    received = Queue()
    def drain():
        for line in proc.stdout:
            received.put(json.loads(line))
        received.put(None)
    threading.Thread(target=drain, daemon=True).start()
    replies = {}
    serial = 0
    def send(method, payload=None, **fields):
        nonlocal serial
        serial += 1
        proc.stdin.write(json.dumps(dict(id=serial, method=method, payload=payload or {}, **fields)) + "\n")
        proc.stdin.flush()
        return serial
    def get(key):
        while key not in replies:
            row = received.get(timeout=15)
            assert row is not None, "Sidecar ended before replying"
            replies[row["id"]] = row
        return replies.pop(key)
    def picker(**fields):
        return send("ai.environmentSelect", kind="dialog", **fields)
    def reject(key, text):
        result = get(key)
        assert text in result.get("error", ""), result
    maintenance = "AI 环境正在维护"
    stale = "AI 环境选择请求已失效"
    def reserve():
        token = get(picker())["result"]
        assert isinstance(token, str) and token
        return token
    def finish(token, folder):
        return picker(selectionToken=token, selected=str(folder) if folder is not None else None)
    try:
        status = get(send("ai.status"))["result"]
        original = status["config"]["generalThreshold"]
        changed = 0.49 if original != 0.49 else 0.48
        patch = {"generalThreshold": changed}
        first, rival = picker(), picker()
        token = get(first)["result"]
        assert isinstance(token, str) and token
        reject(rival, maintenance)
        assert get(send("ai.status"))["result"]["config"]["generalThreshold"] == original
        reject(send("ai.configure", patch), maintenance)
        reject(finish("not-the-token", None), stale)
        assert get(send("cache.select", kind="dialog"))["result"] is None
        reject(send("ai.configure", patch), maintenance)
        assert get(finish(token, None))["result"] is None
        assert get(send("ai.status"))["result"]["config"]["generalThreshold"] == original
        assert get(send("ai.configure", patch))["result"]["config"]["generalThreshold"] == changed

        current = reserve()
        reject(finish(token, None), stale)
        reject(send("ai.configure", patch), maintenance)
        reject(finish(current, "relative"), "filesystem directory")
        reject(finish(reserve(), run / "absent"), "ENOENT")
        foreign = run / "foreign" / ".image-finder-ai"
        foreign.mkdir(parents=True)
        note = foreign / "private.txt"
        note.write_bytes(b"preserve")
        rejected = get(finish(reserve(), foreign.parent))
        assert "error" in rejected and note.read_bytes() == b"preserve", rejected
        assert not (profile / "ai-location.json").exists()
        target = run / "selected"
        target.mkdir()
        final = reserve()
        move, duplicate = finish(final, target), finish(final, None)
        reject(duplicate, stale)
        directory = target / ".image-finder-ai"
        assert Path(get(move)["result"]["directory"]) == directory
        assert Path(json.loads((profile / "ai-location.json").read_text(encoding="utf8"))["directory"]) == directory
        assert get(send("ai.configure", {"generalThreshold": original}))["result"]["config"]["generalThreshold"] == original
        proc.stdin.close()
        assert proc.wait(15) == 0
        return {"concurrentReservationRejected": True, "statusReadable": True, "blockedWritePreservedThreshold": True,
                "cachePreflightPreservedToken": True, "staleCancelPreservedNewReservation": True,
                "recoveries": ["cancel", "relative path", "missing directory", "migration failure"],
                "duplicateCompletionRejected": True, "migrationPersisted": True, "foreignFilePreserved": True}
    finally:
        if proc.poll() is None:
            proc.kill()
        proc.wait()
        proc.stdout.close()
        if not proc.stdin.closed:
            proc.stdin.close()


def native(args, run):
    import win32con
    import win32gui
    from dialog_check import dialog_windows
    from paired_page import page_session, wait_for
    from paired_run import sample

    def scenario(port, mode, desktop, pid, directory):
        def cancel(handle):
            win32gui.PostMessage(handle, win32con.WM_COMMAND, win32con.IDCANCEL, 0)
        with page_session(port, mode) as (js, _):
            wait_for(lambda: js("typeof window.imageFinder?.invoke"), lambda x: x == "function", "renderer")
            js("""window.probes={};window.probe=(name,method,payload)=>{
                probes[name]={state:"pending"};
                imageFinder.invoke(method,payload).then(value=>{ probes[name]={state:"ok",value:
                  value?.config ? value.config.generalThreshold : value}; },
                  error=>{probes[name]={state:"error",error:String(error)}});return true;};true""")
            def ask(name, method, payload=None):
                js(f"probe({json.dumps(name)}, {json.dumps(method)}, {json.dumps(payload or {})})")
            def state(name):
                return js(f"probes[{json.dumps(name)}]")
            def done(name):
                return wait_for(lambda: state(name), lambda x: x["state"] != "pending", name)
            ask("before", "ai.status")
            original = done("before")["value"]
            patch = {"generalThreshold": 0.49 if original != 0.49 else 0.48}
            ask("picker", "ai.environmentSelect")
            handles = wait_for(lambda: dialog_windows(desktop, pid), bool, "AI directory picker")
            assert len(handles) == 1
            handle = handles[0]
            try:
                ask("read", "ai.status")
                ask("write", "ai.configure", patch)
                ask("second", "ai.environmentSelect")
                if args.expect_deferred:
                    time.sleep(2)
                    assert all(state(k)["state"] == "pending" for k in ("read", "write", "second"))
                else:
                    assert done("read") == {"state":"ok", "value":original}
                    for key in ("write", "second"):
                        assert "AI 环境正在维护" in done(key).get("error", "")
                assert dialog_windows(desktop, pid) == [handle]
                cancel(handle)
                assert done("picker") == {"state":"ok", "value":None}
                if args.expect_deferred:
                    late = wait_for(lambda: [h for h in dialog_windows(desktop, pid) if h != handle], bool, "queued second picker")
                    assert len(late) == 1
                    cancel(late[0])
                    assert done("second") == {"state":"ok", "value":None}
                    assert done("write") == {"state":"ok", "value":patch["generalThreshold"]}
                ask("after", "ai.status")
                after = done("after")["value"]
                assert after == (patch["generalThreshold"] if args.expect_deferred else original)
                ask("retry", "ai.configure", patch)
                assert done("retry")["value"] == patch["generalThreshold"]
                ask("reset", "ai.configure", {"generalThreshold":original})
                assert done("reset")["value"] == original
                assert not dialog_windows(desktop, pid)
            finally:
                for h in dialog_windows(desktop, pid):
                    cancel(h)
            return {"initialThreshold": original, "requestedThreshold": patch["generalThreshold"],
                    "thresholdAfterCancellation": after, "readCompletedWhileOpen": not args.expect_deferred,
                    "blockedWriteWhileOpen": not args.expect_deferred, "secondPickerDeferred": args.expect_deferred,
                    "cancelReturnedNull": True, "configurationRestored": True}
    return sample(args.mode, args.exe, args.seed, run / "ui", scenario=scenario, managed_ai=True, foreground_timing=True)


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    commands = parser.add_subparsers(dest="command", required=True)
    wire = commands.add_parser("protocol", help="Exercise privileged messages against the extracted Node backend.")
    wire.add_argument("--backend", type=Path, required=True)
    wire.add_argument("--sidecar", type=Path, help="Override only for source-level checks against a packaged Node backend.")
    app = commands.add_parser("window", help="Exercise the actual AI picker on a private Windows desktop.")
    app.add_argument("mode", choices=["electron", "tauri"])
    app.add_argument("--exe", type=Path, required=True)
    app.add_argument("--seed", type=Path, required=True)
    app.add_argument("--expect-deferred", action="store_true", help="Verify the old Preview 8 behavior.")
    for command in (wire, app):
        command.add_argument("--out", type=Path, required=True, help="New directory for summary.json.")
    args = parser.parse_args()
    for key, value in vars(args).items():
        if isinstance(value, Path):
            setattr(args, key, value.resolve())
    args.out.mkdir()
    fixture = args.out / "fixture"
    fixture.mkdir()
    try:
        result = protocol(args, fixture) if args.command == "protocol" else native(args, fixture)
        evidence = json.dumps(result, ensure_ascii=False, indent=2)
        (args.out / "summary.json").write_text(evidence + "\n", encoding="utf8")
        print(json.dumps(result))
    finally:
        # WebView2's private Crashpad may finish writing just after a normal window exit.
        for attempt in range(50):
            try:
                shutil.rmtree(fixture)
                break
            except OSError:
                if attempt == 49:
                    raise
                time.sleep(0.2)
