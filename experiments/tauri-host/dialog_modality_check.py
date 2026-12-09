"""Compare native picker ownership, actual routed HWND clicks and cancellation on private desktops.

python dialog_modality_check.py --electron ELECTRON --tauri TAURI --seed MATCHED_SEED --out NEW_DIR
Uses paired_run's private desktops and isolated app/browser data. Requires Windows, pywin32 and websockets.
"""
import argparse
import ctypes
from ctypes import wintypes
import hashlib
import json
from pathlib import Path
import sqlite3
import time
from concurrent.futures import ThreadPoolExecutor

import win32con as wc
import win32gui as gui
import win32process

from dialog_check import dialog_windows
from paired_page import page_session, wait_for
from paired_run import sample


METHODS = ("library.add", "system.backup", "system.restore", "cache.select", "ai.environmentSelect")
SET_DESKTOP = ctypes.windll.user32.SetThreadDesktop
SET_DESKTOP.argtypes = [wintypes.HANDLE]
SET_DESKTOP.restype = wintypes.BOOL


def app_window(desktop, pid):
    windows = [h for h in desktop.EnumDesktopWindows() if gui.IsWindowVisible(h)
               and gui.GetWindowText(h) == "Image Finder" and win32process.GetWindowThreadProcessId(h)[1] == pid]
    assert len(windows) == 1, windows
    return windows[0]


def click_trial(js, desktop, main, dialog=None, product_toggle=False, respect_enabled=True):
    """Hit-test on that desktop, then post ordinary Win32 mouse messages to that HWND only."""
    js(f"window.modalityCaptureOnly={json.dumps(not product_toggle)};window.modalityEvents=[]; window.modalityListening=true;true")
    points = ((.045,.34),(.95,.4),(.035,.74),(.97,.75),(.22,.93),(.5,.88),(.08,.22))
    if product_toggle:
        target = "Array.from(document.querySelectorAll('.if-nav-section-toggle')).find(b=>b.innerText.trim()==='常用标签')"
        before = js(f"({target}).getAttribute('aria-expanded')")
        points = [js(f"(()=>{{const r=({target}).getBoundingClientRect();return [(r.x+r.width/2)/innerWidth,(r.y+r.height/2)/innerHeight]}})()")]
    def native():
        if not SET_DESKTOP(int(desktop)):
            raise ctypes.WinError()
        left, top, right, bottom = gui.GetWindowRect(main)
        chrome = []
        def enum(h, _):
            if gui.GetClassName(h) == "Chrome_RenderWidgetHostHWND" and gui.IsWindowVisible(h):
                chrome.append(h)
            return True
        gui.EnumChildWindows(main, enum, None)
        if chrome:
            left, top, right, bottom = gui.GetWindowRect(chrome[0])
        covered = gui.GetWindowRect(dialog) if dialog else None
        for fx, fy in points:
            x, y = int(left + (right-left)*fx), int(top + (bottom-top)*fy)
            if covered and covered[0] <= x < covered[2] and covered[1] <= y < covered[3]:
                continue
            hit = gui.WindowFromPoint((x,y))
            result = {"position_fraction": [fx,fy], "hit_class": gui.GetClassName(hit) if hit else None,
                      "hit_main": bool(hit and gui.GetAncestor(hit, 2) == main), "posted":False}
            enabled = bool(hit and gui.IsWindowEnabled(hit) and gui.IsWindowEnabled(main))
            if result["hit_main"] and (enabled or not respect_enabled):
                cx,cy = gui.ScreenToClient(hit,(x,y))
                pos = (cx & 65535) | ((cy & 65535) << 16)
                gui.PostMessage(hit,wc.WM_MOUSEMOVE,0,pos)
                gui.PostMessage(hit,wc.WM_LBUTTONDOWN,wc.MK_LBUTTON,pos)
                gui.PostMessage(hit,wc.WM_LBUTTONUP,0,pos)
                result["posted"]=True
            return result
        raise RuntimeError(f"No uncovered product point: render={(left,top,right,bottom)} dialog={covered}")
    with ThreadPoolExecutor(max_workers=1) as thread:
        routing = thread.submit(native).result()
    deadline = time.monotonic() + .45
    while time.monotonic() < deadline:
        events = js("window.modalityEvents")
        if any(e[0] == "click" for e in events):
            break
        time.sleep(.025)
    js("window.modalityListening=false; true")
    if product_toggle:
        after = js(f"({target}).getAttribute('aria-expanded')")
        routing.update(before=before, after=after, toggled=(before != after))
    return {**routing,"events":events,"trusted_click":any(e[0]=="click" and e[1] for e in events)}


def activate(js, selector, label):
    target = json.dumps(label)
    cond = (f"Array.from(document.querySelectorAll({json.dumps(selector)})).find(b=>b.getClientRects().length"
            f" && !b.disabled && [b.innerText.trim(),b.getAttribute('aria-label')].includes({target}))")
    wait_for(lambda: js(f"Boolean({cond})"), bool, label)
    js(f"({cond}).click();true")


def launch(js, method):
    def button(text):
        activate(js,"button",text)
    if method == "library.add":
        if not js("Array.from(document.querySelectorAll('button')).some(b=>b.innerText.trim()==='管理原目录' && b.getClientRects().length)"):
            button("原目录")
        button("管理原目录")
        button("添加目录")
        return "管理原目录 / 添加目录"
    button("设置")
    tab = "ai" if method == "ai.environmentSelect" else "storage"
    js(f"document.querySelector('button[aria-controls=\"settings-panel-{tab}\"]').click();true")
    if method == "system.restore":
        button("从备份恢复")
        button("确认并继续")
        return "设置 / 存储与数据 / 从备份恢复 / 确认并继续"
    if method == "ai.environmentSelect":
        summary=wait_for(lambda: js("Array.from(document.querySelectorAll('#settings-panel-ai details')).find(d=>d.querySelector('button')?.textContent.includes('选择 AI 环境位置') || d.textContent.includes('选择 AI 环境位置'))?.querySelector('summary')?.textContent"),bool,"AI location disclosure")
        activate(js,"summary",summary)
        button("选择 AI 环境位置")
        return "设置 / 本地 AI / 选择 AI 环境位置"
    label = "备份索引" if method == "system.backup" else "选择缓存位置"
    button(label)
    return "设置 / 存储与数据 / " + label


def state(js):
    return js("""(async()=>{
      const call=(m,p={})=>imageFinder.invoke(m,p);
      const [roots,files,settings,cache,ai]=await Promise.all([
        call('library.list'),call('files.query'),call('settings.get'),call('cache.status'),call('ai.environment')]);
      return {roots:roots.map(r=>[r.id,r.path]),files:files.items.map(f=>[f.id,f.relativePath]).sort(),
              settings,cache:cache.directory,ai:ai.home};
    })()""")


def set_filename(dialog, destination):
    def filename():
        edits=[]
        def child(h, _):
            if gui.GetClassName(h)=="Edit" and gui.IsWindowVisible(h):
                if gui.GetDlgCtrlID(h) in (1001,1152) or gui.GetDlgCtrlID(gui.GetParent(h))==1148:
                    edits.append(h)
            return True
        gui.EnumChildWindows(dialog,child,None)
        return edits[0] if edits else None
    edit=wait_for(filename,bool,"native filename field")
    gui.SendMessage(edit,wc.WM_SETTEXT,0,str(destination))
    # GetWindowText does not read edit controls in another process.
    buf=ctypes.create_unicode_buffer(2048)
    ctypes.windll.user32.SendMessageW(wintypes.HWND(edit),wc.WM_GETTEXT,len(buf),ctypes.byref(buf))
    assert buf.value==str(destination)


def scenario(port, mode, desktop, pid, run):
    with page_session(port,mode) as (js,_):
        wait_for(lambda: js("document.querySelectorAll('.if-gallery-card').length===4"),bool,"four private files")
        js("""window.modalityListening=false;window.modalityEvents=[];
            for(const kind of ['mousedown','mouseup','click'])document.addEventListener(kind,e=>{
                if(!window.modalityListening)return;window.modalityEvents.push([kind,e.isTrusted,e.target.tagName]);
                if(window.modalityCaptureOnly){e.stopImmediatePropagation();e.preventDefault();}
            },true);true""")
        main=app_window(desktop,pid)
        before=state(js)
        assert len(before["roots"])==1 and len(before["files"])==4 and before["cache"] and before["ai"]
        root=Path(before["roots"][0][1])
        originals=lambda: {f[0]:digest(root/f[1]) for f in before["files"]}
        fingerprints=originals()
        backup=run/"cancelled-backup.sqlite"
        restore=run/"not-applied.sqlite"
        alternate=run/"alternate-root"
        alternate.mkdir()
        with sqlite3.connect((run/"catalog/catalog.sqlite").as_uri()+"?mode=ro",uri=True) as live:
            with sqlite3.connect(restore) as fixture:
                live.backup(fixture)
                fixture.execute("UPDATE roots SET path=?", (str(alternate),))
                assert fixture.execute("PRAGMA integrity_check").fetchone()==("ok",)
        result={}
        for method in METHODS:
            control=click_trial(js,desktop,main)
            if not control["trusted_click"]:
                raise RuntimeError("Private desktop positive control did not deliver a trusted DOM click")
            entry=launch(js,method)
            dlg=wait_for(lambda:dialog_windows(desktop,pid),lambda windows:len(windows)==1,method)[0]
            # Small private desktops can center the picker across the entire app.
            # Move the picker aside without changing its ownership or activation.
            left,top,right,bottom=gui.GetWindowRect(main)
            gui.SetWindowPos(dlg,0,left+int((right-left)*.29),top+int((bottom-top)*.22),0,0,
                             wc.SWP_NOSIZE|wc.SWP_NOACTIVATE|wc.SWP_NOZORDER)
            owner=gui.GetWindow(dlg,wc.GW_OWNER)
            cancel=wait_for(lambda:gui.GetDlgItem(dlg,wc.IDCANCEL),bool,"native Cancel button")
            if method in ("system.backup","system.restore"):
                set_filename(dlg, backup if method=="system.backup" else restore)
            row={"entry":entry,"dialog_title":gui.GetWindowText(dlg),"owner_main":owner==main,
                 "owner_class": gui.GetClassName(owner) if owner else None,
                 "main_enabled_during":bool(gui.IsWindowEnabled(main)),"positive_control":control,
                 "while_open":click_trial(js,desktop,main,dlg),
                 "cancel":{"id":gui.GetDlgCtrlID(cancel),"caption":gui.GetWindowText(cancel),
                           "class":gui.GetClassName(cancel),"enabled":bool(gui.IsWindowEnabled(cancel))}}
            assert row["cancel"]["class"]=="Button" and row["cancel"]["enabled"]
            if not row["main_enabled_during"]:
                # PostMessage can bypass the OS disabled-window input rule.
                # Record this targeted-message diagnostic separately.
                row["forced_disabled_hwnd"]=click_trial(js,desktop,main,dlg,respect_enabled=False)
            if method in ("library.add","system.backup"):
                toggle=click_trial(js,desktop,main,dlg,product_toggle=True)
                if toggle["trusted_click"] != toggle["toggled"]:
                    raise AssertionError(f"Click and application sidebar state disagreed: {toggle}")
                if toggle["toggled"]:
                    reset=click_trial(js,desktop,main,dlg,product_toggle=True)
                    assert reset["after"]==toggle["before"]
                row["real_sidebar_toggle"]=toggle
            gui.PostMessage(cancel,wc.BM_CLICK,0,0)
            wait_for(lambda:not gui.IsWindow(dlg),bool,"Cancel dismissed picker")
            wait_for(lambda:bool(gui.IsWindowEnabled(main)),bool,"main re-enabled")
            assert state(js)==before and originals()==fingerprints and not backup.exists()
            row["after_cancel"]=click_trial(js,desktop,main)
            assert row["after_cancel"]["trusted_click"]
            row["state_preserved"]=True
            result[method]=row
            print(mode,method,"owner",row["owner_main"],"enabled",row["main_enabled_during"],
                  "click",row["while_open"]["trusted_click"],flush=True)
        return {"methods":result, "catalog_roots":len(before["roots"]),"files":len(before["files"]),
                "original_sha256":sorted(fingerprints.values()),"cancelled_backup_absent":not backup.exists(),
                "restore_target_would_replace_root":True}


def digest(path):
    with path.open("rb") as stream:
        return hashlib.file_digest(stream,"sha256").hexdigest()


def summarize(result, installers):
    out={"method":[
        "One unswitched private Win32 desktop, fresh app/catalog/WebView profiles and one cloned four-file synthetic catalog per executable. All five picker requests started at visible product controls.",
        "The private picker was moved aside to expose the main client area. Windows WindowFromPoint on that desktop selected the real HWND. Normal trials post WM_LBUTTONDOWN/UP only when that HWND and its root are enabled. CDP recorded trusted mouse events. Bound controls were also tested before opening and after cancelling each picker.",
        "For add and backup, a second uninhibited native click targeted the product's 常用标签 sidebar button. A changed aria-expanded state verifies that React handled the click. The test then restored the original state.",
        "The separate direct_to_disabled column deliberately posted to the hit HWND even when Windows marked its root disabled. PostMessage bypasses ordinary disabled-window input gating. Physical mouse delivery was not tested.",
        "Cancellation used BM_CLICK on the visible enabled native IDCANCEL button. Backup had an absent private destination typed into its name field; restore had a valid private SQLite backup with a different root typed. After each cancel the roots, file IDs/paths, settings, cache and AI locations, four original hashes and absence of the proposed backup file were checked."],
        "installers_sha256":installers,"modes":{}}
    for mode,data in result["modes"].items():
        rows={}
        for method,row in data["methods"].items():
            assert row["positive_control"]["trusted_click"]
            assert row["after_cancel"]["trusted_click"] and row["state_preserved"]
            assert row["cancel"]["id"]==wc.IDCANCEL and row["cancel"]["enabled"]
            rows[method]={"entry":row["entry"],"dialog_title":row["dialog_title"],"owner_main":row["owner_main"],
                          "owner_class":row["owner_class"],"main_enabled":row["main_enabled_during"],
                          "windows_hit":row["while_open"]["hit_class"],"normal_trusted_click":row["while_open"]["trusted_click"],
                          "direct_to_disabled":row["forced_disabled_hwnd"]["trusted_click"] if "forced_disabled_hwnd" in row else None,
                          "actual_sidebar_toggled":row["real_sidebar_toggle"]["toggled"] if "real_sidebar_toggle" in row else None,
                          "cancel_button":[row["cancel"]["id"],row["cancel"]["caption"]],
                          "trusted_click_before_after":[row["positive_control"]["trusted_click"],row["after_cancel"]["trusted_click"]],
                          "state_preserved":row["state_preserved"]}
        out["modes"][mode]={k:data[k] for k in ("exe_sha256","catalog_roots","files","original_sha256",
                                                "cancelled_backup_absent","restore_target_would_replace_root")}
        out["modes"][mode]["dialogs"]=rows
    return out


def archive(out,path):
    encode=lambda value:json.dumps(value,ensure_ascii=False)
    sections=[f'  "method": [\n    '+",\n    ".join(map(encode,out["method"]))+"\n  ]",
              '  "installers_sha256": '+encode(out["installers_sha256"])]
    modes=[]
    for mode,values in out["modes"].items():
        fields=[encode(k)+": "+encode(v) for k,v in values.items() if k!="dialogs"]
        dialogs=[encode(k)+": "+encode(v) for k,v in values["dialogs"].items()]
        fields.append('"dialogs": {\n        '+",\n        ".join(dialogs)+"\n      }")
        modes.append(encode(mode)+": {\n      "+",\n      ".join(fields)+"\n    }")
    sections.append('  "modes": {\n    '+",\n    ".join(modes)+"\n  }")
    path.write_text("{\n"+",\n".join(sections)+"\n}\n",encoding="utf8")


def main():
    parser=argparse.ArgumentParser(description=__doc__)
    for arg in ("electron","tauri","seed","out"):
        parser.add_argument("--"+arg,type=lambda s:Path(s).resolve(),required=True)
    for mode in ("electron","tauri"):
        parser.add_argument("--"+mode+"-installer",type=Path)
    args=parser.parse_args()
    args.out.mkdir(parents=True,exist_ok=False)
    result={"method":"Separate unswitched Win32 desktops and private cloned four-file catalogs/browser profiles. "
                     "Enabled-window controls and picker-open trials hit-test a point outside the picker on its "
                     "own desktop. The Windows hit HWND receives WM_LBUTTONDOWN/UP. CDP observes trusted DOM "
                     "mouse events. No physical desktop or global device input is used. Cancellation clicks "
                     "the actual native IDCANCEL button with BM_CLICK.","modes":{}}
    for mode in ("electron","tauri"):
        exe=getattr(args,mode)
        result["modes"][mode]=sample(mode,exe,args.seed,args.out/mode,scenario=scenario,foreground_timing=True)
        result["modes"][mode]["exe_sha256"]=digest(exe)
        (args.out/"result.json").write_text(json.dumps(result,ensure_ascii=False,indent=2)+"\n",encoding="utf8")
    installers={mode:digest(file) for mode in ("electron","tauri")
                if (file:=getattr(args,mode+"_installer"))}
    archive(summarize(result,installers),args.out/"summary.json")


if __name__=="__main__":
    main()
