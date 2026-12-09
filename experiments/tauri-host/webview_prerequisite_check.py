"""Compile and run the NSIS prerequisite against synthetic runtime state on a private desktop."""
import argparse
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
import win32process
import win32service


def build(compiler, out, online):
    source = Path(__file__).with_name("webview-prerequisite.nsh").read_text(encoding="utf8")
    lines = []
    for line in source.splitlines():
        if "ReadRegStr $IfEdgeVersion " in line:
            key = "machine" if " HKLM " in line else "user"
            line = f'  ReadINIStr $IfEdgeVersion "$EXEDIR\\state.ini" runtime {key}'
        elif "NSISdl::download " in line:
            official_download = line
            line = r'''  WriteINIStr "$EXEDIR\state.ini" actions download yes
  ReadINIStr $IfEdgeResult "$EXEDIR\state.ini" runtime download
  ${If} $IfEdgeResult == "success"
    CopyFiles /SILENT "$EXEDIR\MicrosoftEdgeWebview2Setup.exe" "$PLUGINSDIR"
  ${EndIf}
  Push $IfEdgeResult'''
            if online:
                line = line.replace("  Push $IfEdgeResult", r'''  ${If} $IfEdgeResult == "official"
''' + official_download + r'''
    Pop $IfEdgeResult
  ${EndIf}
  Push $IfEdgeResult''')
        elif "$$c=Start-Process" in line:
            continue
        elif "$$c.WaitForExit()" in line:
            line = line.replace("$$c.WaitForExit(); exit $$c.ExitCode", "exit 0")
            line += r'''
  WriteINIStr "$EXEDIR\state.ini" actions signerReturn "$IfEdgeResult"
  ${If} $IfEdgeResult == 0
    ReadINIStr $IfEdgeResult "$EXEDIR\state.ini" runtime simulatedInstallerExit
  ${EndIf}'''
        elif line.strip() == "Call ImageFinderProbeWebView" and "$$f.Dispose();" in "\n".join(lines[-10:]):
            line = r'''  WriteINIStr "$EXEDIR\state.ini" actions verified yes
  ReadINIStr $IfEdgeResult "$EXEDIR\state.ini" runtime reported
  WriteINIStr "$EXEDIR\state.ini" runtime user "$IfEdgeResult"
''' + line
        lines.append(line)
    fixture = "\n".join(lines)
    assert "ReadRegStr" not in fixture and fixture.count("NSISdl::download") == int(online)
    assert "Start-Process" not in fixture and "WaitForExit" not in fixture
    assert "Get-AuthenticodeSignature" in fixture and "actions verified" in fixture
    (out / "fixture.nsh").write_text(fixture, encoding="utf-8-sig")
    (out / "test.nsi").write_text(r'''Unicode true
Name "Image Finder prerequisite fixture"
OutFile "test.exe"
RequestExecutionLevel user
AutoCloseWindow true
!include MUI2.nsh
!include FileFunc.nsh
!include x64.nsh
!include WordFunc.nsh
!include "fixture.nsh"
Page custom BeforeReinstall
!insertmacro MUI_PAGE_INSTFILES
!insertmacro MUI_LANGUAGE "English"
Function BeforeReinstall
  WriteINIStr "$EXEDIR\state.ini" actions reachedReinstallPage yes
  Abort
FunctionEnd
Section Install
  !insertmacro NSIS_HOOK_PREINSTALL
  FileOpen $0 "$EXEDIR\old-application.txt" w
  FileWrite $0 "upgraded"
  FileClose $0
SectionEnd
''', encoding="utf-8-sig")
    subprocess.run([str(compiler), "/V2", "test.nsi"], cwd=out, check=True)


def run(exe, case, desktop, desktop_name, flags, cancel):
    info = win32process.STARTUPINFO()
    info.lpDesktop = desktop_name
    env = dict(os.environ, TEMP=str(case), TMP=str(case))
    process, thread, pid, _ = win32process.CreateProcess(
        str(exe), subprocess.list2cmdline([str(exe), *flags]), None, None, False,
        win32con.CREATE_NO_WINDOW, env, str(case), info)
    prompts = []
    try:
        start = time.monotonic()
        while win32event.WaitForSingleObject(process, 50) == win32event.WAIT_TIMEOUT:
            if time.monotonic() - start > 30:
                raise TimeoutError(case.name)
            win32api.SetLastError(0)
            try:
                windows = desktop.EnumDesktopWindows()
            except pywintypes.error as error:
                if error.winerror:
                    raise
                windows = []
            for hwnd in windows:
                if win32process.GetWindowThreadProcessId(hwnd)[1] != pid or not win32gui.IsWindowVisible(hwnd):
                    continue
                labels = []
                win32gui.EnumChildWindows(hwnd, lambda child, _: labels.append(win32gui.GetWindowText(child)), None)
                message = " ".join(labels)
                if "Select OK to download" in message:
                    kind, answer = "consent", win32con.IDCANCEL if cancel else win32con.IDOK
                elif "Evergreen Standalone Installer" in message:
                    kind = "error"
                    button = win32gui.FindWindowEx(hwnd, 0, "Button", None)
                    answer = win32gui.GetDlgCtrlID(button)
                else:
                    continue
                if kind not in prompts:
                    prompts.append(kind)
                    win32gui.PostMessage(hwnd, win32con.WM_COMMAND, answer, 0)
        return win32process.GetExitCodeProcess(process), prompts
    finally:
        if win32event.WaitForSingleObject(process, 0) == win32event.WAIT_TIMEOUT:
            win32process.TerminateProcess(process, 1)
            win32event.WaitForSingleObject(process, 5000)
        thread.Close()
        process.Close()


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    for name in ("makensis", "bootstrapper", "out"):
        parser.add_argument("--" + name, required=True, type=lambda s: Path(s).resolve())
    parser.add_argument("--online", action="store_true", help="Also retrieve the official bootstrapper using NSISdl")
    args = parser.parse_args()
    args.out.mkdir(parents=True, exist_ok=False)
    build(args.makensis, args.out, args.online)
    name = "ImageFinderWebViewTest-" + uuid.uuid4().hex
    desktop = win32service.CreateDesktop(name, 0, 0x01ff, None)
    results = {}
    # name, machine pv, user pv, download result, registered pv, mode, completion, expected prompts
    cases = [
        ("installed", "158.0.1.2", "", "offline", "", ["/S"], 0, []),
        ("installed-gui", "158.0.1.2", "", "offline", "", [], 0, []),
        ("per-user", "0.0.0.0", "158.0.1.2", "offline", "", ["/S"], 0, []),
        ("download-fails", "", "", "offline", "", ["/S"], 2, []),
        ("update-zero", "0.0.0.0", "", "offline", "", ["/S", "/UPDATE"], 2, []),
        ("passive", "", "", "offline", "", ["/P"], 2, []),
        ("update-gui", "", "", "offline", "", ["/UPDATE"], 2, []),
        ("cancel", "", "", "offline", "", [], 1, ["consent"]),
        ("manual-failure", "", "", "offline", "", [], 2, ["consent", "error"]),
        ("unsigned", "", "", "success", "158.0.1.2", ["/S"], 2, []),
        ("other-signed", "", "", "success", "158.0.1.2", ["/S"], 2, []),
        ("installer-error", "", "", "success", "", ["/S"], 2, []),
        ("registration-missing", "", "", "success", "", ["/S"], 2, []),
        ("registered", "", "", "success", "158.0.1.2", ["/S", "/UPDATE"], 0, []),
    ]
    if args.online:
        cases.append(("online-registered", "", "", "official", "158.0.1.2", ["/S"], 0, []))
    try:
        for label, machine, user, download, reported, flags, expected, prompts in cases:
            case = args.out / label
            case.mkdir()
            exe = case / "test.exe"
            shutil.copy2(args.out / "test.exe", exe)
            if download == "success":
                media = args.bootstrapper
                if label == "unsigned":
                    media = exe
                elif label == "other-signed":
                    media = Path(os.environ["SystemRoot"]) / "SysWOW64/WindowsPowerShell/v1.0/powershell.exe"
                shutil.copy2(media, case / "MicrosoftEdgeWebview2Setup.exe")
            state = case / "state.ini"
            simulated_exit = 23 if label == "installer-error" else 0
            state.write_text(f"[runtime]\nmachine={machine}\nuser={user}\ndownload={download}\n"
                             f"reported={reported}\nsimulatedInstallerExit={simulated_exit}\n")
            old = case / "old-application.txt"
            old.write_text("previous")
            exit_code, observed = run(exe, case, desktop, name, flags, label == "cancel")
            raw = state.read_text()
            wrote = old.read_text() != "previous"
            evidence = dict(exit=exit_code, prompts=observed, downloaded="download=yes" in raw,
                            verified="signerReturn=0" in raw, reachedReinstallPage="reachedReinstallPage=yes" in raw,
                            applicationReplaced=wrote)
            print(label, evidence, flush=True)
            assert (exit_code, observed, wrote) == (expected, prompts, expected == 0), label
            assert evidence["downloaded"] == (label not in ("installed", "installed-gui", "per-user", "cancel")), label
            assert evidence["verified"] == (label in ("installer-error", "registration-missing", "registered", "online-registered")), label
            assert not evidence["reachedReinstallPage"] or expected == 0, label
            results[label] = evidence
    finally:
        desktop.CloseDesktop()
    (args.out / "result.json").write_text(json.dumps(results, indent=2) + "\n", encoding="utf8")


if __name__ == "__main__":
    main()
