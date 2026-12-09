import os, subprocess, sys, uuid, time, ctypes as c
from proof import proof, loopback
from ctypes import wintypes as w
from pathlib import Path
from contextlib import ExitStack


class SI(c.Structure):
    _fields_ = [
        ("cb", w.DWORD),
        ("lpReserved", w.LPWSTR),
        ("lpDesktop", w.LPWSTR),
        ("lpTitle", w.LPWSTR),
        ("dwX", w.DWORD),
        ("dwY", w.DWORD),
        ("dwXSize", w.DWORD),
        ("dwYSize", w.DWORD),
        ("dwXCountChars", w.DWORD),
        ("dwYCountChars", w.DWORD),
        ("dwFillAttribute", w.DWORD),
        ("dwFlags", w.DWORD),
        ("wShowWindow", w.WORD),
        ("cbReserved2", w.WORD),
        ("lpReserved2", c.POINTER(c.c_ubyte)),
        ("hStdInput", w.HANDLE),
        ("hStdOutput", w.HANDLE),
        ("hStdError", w.HANDLE),
    ]


class PI(c.Structure):
    _fields_ = [
        ("hProcess", w.HANDLE),
        ("hThread", w.HANDLE),
        ("dwProcessId", w.DWORD),
        ("dwThreadId", w.DWORD),
    ]


u = c.WinDLL("user32", use_last_error=True)
k = c.WinDLL("kernel32", use_last_error=True)
u.CreateDesktopW.argtypes = [
    w.LPCWSTR,
    w.LPCWSTR,
    c.c_void_p,
    w.DWORD,
    w.DWORD,
    c.c_void_p,
]
u.CreateDesktopW.restype = w.HANDLE
u.CloseDesktop.argtypes = [w.HANDLE]
k.CloseHandle.argtypes = [w.HANDLE]
k.CreateProcessW.argtypes = [
    w.LPCWSTR,
    w.LPWSTR,
    c.c_void_p,
    c.c_void_p,
    w.BOOL,
    w.DWORD,
    c.c_void_p,
    w.LPCWSTR,
    c.POINTER(SI),
    c.POINTER(PI),
]
k.WaitForSingleObject.argtypes = [w.HANDLE, w.DWORD]
k.GetExitCodeProcess.argtypes = [w.HANDLE, c.POINTER(w.DWORD)]
k.TerminateProcess.argtypes = [w.HANDLE, w.UINT]
base = Path(__file__).parent
run = Path(sys.argv[1]).resolve()
run.mkdir(exist_ok=True)
for key, folder in [
    ("TEMP", "tmp"),
    ("TMP", "tmp"),
    ("APPDATA", "roaming"),
    ("LOCALAPPDATA", "local"),
    ("IMAGE_FINDER_AI_HOME", "ai"),
]:
    d = run / folder
    d.mkdir(exist_ok=True)
    os.environ[key] = str(d)
os.environ["IMAGE_FINDER_AI_BOOTSTRAP_DISABLED"] = "1"
os.environ["WEBVIEW2_ADDITIONAL_BROWSER_ARGUMENTS"] = (
    "--disable-background-networking --proxy-server=127.0.0.1:9 --disable-component-update"
)
port = loopback()
os.environ["WEBVIEW2_ADDITIONAL_BROWSER_ARGUMENTS"] += (
    f" --remote-debugging-address=127.0.0.1 --remote-debugging-port={port}"
)
desktop = "ImageFinderLab-" + uuid.uuid4().hex
with ExitStack() as clean:
    h = u.CreateDesktopW(desktop, None, None, 0, 0x01FF, None)
    if not h:
        raise c.WinError(c.get_last_error())
    clean.callback(u.CloseDesktop, h)
    si = SI()
    si.cb = c.sizeof(si)
    si.lpDesktop = desktop
    pi = PI()
    if sys.argv[2] == "--tauri":
        args = [str(Path(sys.argv[3]).resolve()), "--start-paused"]
    else:
        host = Path(os.environ.get("IMAGE_FINDER_PROBE_HOST_EXE", base / "artifacts" / "host.exe"))
        renderer = Path(sys.argv[3]).resolve().parent / "dist" / "renderer"
        bootstrap, node, sidecar = (str(Path(arg).resolve()) for arg in sys.argv[2:5])
        args = [str(host.resolve()), str(run), str(renderer), bootstrap, node, sidecar, *sys.argv[5:]]
    cmd = c.create_unicode_buffer(subprocess.list2cmdline(args))
    t = time.perf_counter()
    if not k.CreateProcessW(
        args[0],
        cmd,
        None,
        None,
        False,
        0x08000000,
        None,
        str(run),
        c.byref(si),
        c.byref(pi),
    ):
        raise c.WinError(c.get_last_error())
    clean.callback(k.CloseHandle, pi.hProcess)
    clean.callback(k.CloseHandle, pi.hThread)
    try:
        proof(port, run, h, u, pi)
    except:
        k.TerminateProcess(pi.hProcess, 4)
        k.WaitForSingleObject(pi.hProcess, 5000)
        raise
    result = k.WaitForSingleObject(pi.hProcess, 45000)
    if result != 0:
        k.TerminateProcess(pi.hProcess, 5)
        k.WaitForSingleObject(pi.hProcess, 5000)
        raise TimeoutError()
    ec = w.DWORD()
    k.GetExitCodeProcess(pi.hProcess, c.byref(ec))
    print("elapsed_ms", round(1000 * (time.perf_counter() - t)), "exit", ec.value)
    sys.exit(ec.value)
