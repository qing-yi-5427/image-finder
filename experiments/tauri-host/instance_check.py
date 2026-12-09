"""Check one backend per physical catalog, recovery and independent catalogs on a private Windows desktop."""
import _winapi
import argparse
import hashlib
import json
import os
from pathlib import Path
import sqlite3
import subprocess
import time
import uuid

import psutil
import pywintypes
import win32api
import win32con
import win32event
import win32gui
import win32process
import win32service

from paired_page import wait_for


def check(exe, out):
    out.mkdir(parents=True,exist_ok=False)
    catalog = out / "CatalogA"
    catalog.mkdir()
    alias = out / "SameCatalog"
    _winapi.CreateJunction(str(catalog),str(alias))
    alias_spelling = str(alias).swapcase()
    name = "ImageFinderInstance-" + uuid.uuid4().hex
    desktop = win32service.CreateDesktop(name,0,0x01ff,None)
    processes = []

    def launch(profile, selected=None, suspended=False, invalid_runtime=False, use_profile=None, ambient_catalog=None, ambient_ai=None):
        base = out / profile
        base.mkdir()
        env = {k:v for k,v in os.environ.items() if not k.upper().startswith(("IMAGE_FINDER_","WEBVIEW2_"))}
        for key,folder in [("TEMP","temp"),("TMP","temp"),("APPDATA","roaming"),("LOCALAPPDATA","local"),("IMAGE_FINDER_AI_HOME","ai")]:
            (base/folder).mkdir(exist_ok=True)
            env[key]=str(base/folder)
        env["IMAGE_FINDER_AI_BOOTSTRAP_DISABLED"]="1"
        env["WEBVIEW2_ADDITIONAL_BROWSER_ARGUMENTS"]="--disable-background-networking --proxy-server=127.0.0.1:9 --disable-component-update"
        if invalid_runtime: env["IMAGE_FINDER_PROBE_RUNTIME"]=str(out/"absent-backend")
        if ambient_catalog is not None:
            env["IMAGE_FINDER_DATA_DIR"] = str(ambient_catalog)
        if ambient_ai is not None:
            env["IMAGE_FINDER_AI_HOME"] = str(ambient_ai)
            del env["IMAGE_FINDER_AI_BOOTSTRAP_DISABLED"]
        args = [str(exe)]
        if selected is not None:
            args.extend(["--start-paused", "--data-dir="+str(selected), "--user-data-dir="+str(use_profile or base/"profile")])
        info=win32process.STARTUPINFO()
        info.lpDesktop=name
        flags=win32con.CREATE_NO_WINDOW | (win32con.CREATE_SUSPENDED if suspended else 0)
        record=win32process.CreateProcess(str(exe), subprocess.list2cmdline(args),None,None,False,flags,env,str(base),info)
        processes.append(record)
        return record

    def alive(p):
        return win32event.WaitForSingleObject(p[0],0) == win32event.WAIT_TIMEOUT

    def exited(p):
        assert win32event.WaitForSingleObject(p[0],15000) == win32event.WAIT_OBJECT_0
        assert win32process.GetExitCodeProcess(p[0]) == 0

    def hwnd(p):
        # EnumDesktopWindows can return zero on an empty desktop without
        # setting last-error. Discard any previous Win32 call's stale error.
        win32api.SetLastError(0)
        try: windows = desktop.EnumDesktopWindows()
        except pywintypes.error as e:
            if e.winerror: raise
            windows = []  # Empty desktop before the first HWND exists.
        return next((h for h in windows if win32process.GetWindowThreadProcessId(h)[1] == p[2]
                     and win32gui.GetWindowText(h) == "Image Finder" and win32gui.IsWindowVisible(h)),None)

    def active(p):
        h = wait_for(lambda: hwnd(p),bool,"primary window",20)
        children=psutil.Process(p[2]).children()
        nodes=[v.pid for v in children if v.name().lower()=="node.exe"]
        assert len(nodes)==1, nodes
        return h,nodes[0]

    def stop(p):
        win32gui.PostMessage(hwnd(p),win32con.WM_CLOSE,0,0)
        exited(p)

    def check_shortcut():
        # The installed shortcut has no command-line arguments. Simulate an
        # existing Electron catalog override without using any installed profile.
        ambient = out / "electron-custom-catalog"
        ambient.mkdir()
        database = ambient / "catalog.sqlite"
        connection = sqlite3.connect(database)
        try:
            connection.execute("CREATE TABLE sentinel (value TEXT NOT NULL)")
            connection.execute("INSERT INTO sentinel VALUES ('isolated fixture')")
            connection.commit()
        finally:
            connection.close()

        ai = out / "electron-custom-ai"
        ai.mkdir()
        worker = ai / "ai-worker.py"
        worker.write_bytes(b"# Synthetic existing installation\n")

        def fingerprint(file):
            return (file.parent.stat().st_mtime_ns, sorted(item.name for item in file.parent.iterdir()),
                    file.stat().st_mtime_ns, hashlib.sha256(file.read_bytes()).hexdigest())

        before = fingerprint(database), fingerprint(worker)
        profile = "start-menu"
        root = out / profile / "local" / "Image Finder Tauri Probe"
        preview = root / "catalog" / "catalog.sqlite"
        shortcut = launch(profile, ambient_catalog=ambient, ambient_ai=ai)
        active(shortcut)
        wait_for(lambda: preview.is_file() or fingerprint(database) != before[0], bool, "default preview catalog")
        assert fingerprint(database) == before[0], "Preview wrote to the inherited Electron catalog"
        assert fingerprint(worker) == before[1], "Preview wrote to the inherited Electron AI home"
        stop(shortcut)
        assert (fingerprint(database), fingerprint(worker)) == before, "Shutdown changed an inherited Electron directory"
        private_worker = root / "profile" / "ai-runtime" / "ai-worker.py"
        assert private_worker.is_file() and private_worker.read_bytes() != worker.read_bytes()
        connection = sqlite3.connect(preview.as_uri() + "?mode=ro", uri=True)
        try:
            tables = {row[0] for row in connection.execute("SELECT name FROM sqlite_master WHERE type='table'")}
            assert {"roots", "files"} <= tables and "sentinel" not in tables
        finally:
            connection.close()

    try:
        check_shortcut()
        racers = [launch("racer-1",catalog,True),launch("racer-2",alias_spelling,True)]
        for p in racers: win32process.ResumeThread(p[1])
        winner=wait_for(lambda:[p for p in racers if alive(p)], lambda v:len(v)==1,"cold-launch race",15)[0]
        exited(next(p for p in racers if p!=winner))
        first, first_node = active(winner)
        wait_for(lambda:(catalog/"catalog.sqlite").is_file(),bool,"explicit catalog.sqlite")
        assert not (catalog/"catalog"/"catalog.sqlite").exists()
        win32gui.PostMessage(first,win32con.WM_SYSCOMMAND,win32con.SC_MINIMIZE,0)
        wait_for(lambda:win32gui.IsIconic(first),bool,"first minimized")
        duplicate=launch("no-service",alias_spelling, invalid_runtime=True)
        exited(duplicate)
        wait_for(lambda:win32gui.IsWindowVisible(first) and not win32gui.IsIconic(first),bool,"restored and shown")
        assert active(winner)==(first,first_node)
        other_catalog=out/"CatalogB"
        primary_profile=out/("racer-1" if winner==racers[0] else "racer-2")/"profile"
        same_profile=launch("same-profile",other_catalog,invalid_runtime=True,use_profile=primary_profile)
        exited(same_profile)
        assert not (other_catalog/"catalog.sqlite").exists()
        separate=launch("independent",other_catalog)
        _,other_node=active(separate)
        wait_for(lambda:(other_catalog/"catalog.sqlite").is_file(),bool,"second independent catalog")
        assert other_node!=first_node and alive(winner)
        stop(winner)
        reopened=launch("reopen",alias)
        _,new_node=active(reopened)
        assert new_node!=first_node and alive(separate)
        stop(reopened)
        stop(separate)
        return {"shortcut_default_catalog":True,"ambient_electron_catalog_unchanged":True,
                "shortcut_private_ai_worker":True,"ambient_electron_ai_home_unchanged":True,
                "cold_launch_owners":1,"same_catalog_junction_case_alias":True,
                "duplicate_exited_without_runtime":True,"restored_same_window_and_sidecar":True,
                "same_profile_different_catalog_reused":True,"explicit_catalog_locations":2,
                "independent_concurrent_backends":2,"reopened_after_exit":True}
    finally:
        for p in processes:
            if alive(p):
                h=hwnd(p)
                if h: win32gui.PostMessage(h,win32con.WM_CLOSE,0,0)
                if win32event.WaitForSingleObject(p[0],5000)==win32event.WAIT_TIMEOUT:
                    win32process.TerminateProcess(p[0],1)
            p[1].Close()
            p[0].Close()
        desktop.CloseDesktop()
        alias.rmdir()  # Remove only the fixture junction.


if __name__=="__main__":
    parser=argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--exe",required=True,type=Path)
    parser.add_argument("--out",required=True,type=Path)
    args=parser.parse_args()
    result=check(args.exe.resolve(strict=True),args.out.resolve())
    (args.out/"result.json").write_text(json.dumps(result,indent=2),encoding="utf8")
    print(json.dumps(result))
