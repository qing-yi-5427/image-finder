"""Exercise a real minimized main window on a private four-file profile.

The query observer records only the page kind and elapsed time. It leaves the
selector results intact. It cannot confirm what memory the runtime will free.
"""
import argparse
import json
from pathlib import Path
import time

import win32con
import win32gui

from desktop_check import main_window
from paired_page import page_session, wait_for
from paired_run import sample
from small_lifecycle import digest


def exercise(port,mode,desktop,pid,run):
    with page_session(port,mode) as (js,cdp):
        wait_for(lambda:js("!!document.querySelector('.if-gallery-card img')?.naturalWidth"),bool,"gallery")
        hwnd=main_window(desktop,pid)
        js("""(()=>{
          const original=document.querySelector, calls=[], veto=[];
          const query=selector=>original.call(document,selector);
          window.observer={
            reset(){calls.length=veto.length=0;this.started=performance.now()},
            read(){return {queries:calls.slice(),exclusions:veto.slice()}},
            stop(){delete document.querySelector; delete window.observer}
          };
          document.querySelector=function(selector){
            const result=original.call(this,selector);
            if (selector === '.if-virtual-canvas') {
              calls.push({elapsed:Math.round(performance.now()-observer.started),
                         gallery:!!result,viewer:!!query('.if-viewer'),
                         modal:!!query('.if-modal-overlay'),dialog:!!query('[role="dialog"]')});
            }
            if (selector === '.if-viewer, [role="dialog"], .if-modal-overlay') {
              veto.push(!!result);
            }
            return result;
          };
        })()""")
        results=[]
        def minimize(name,seconds):
            js("observer.reset()")
            win32gui.PostMessage(hwnd,win32con.WM_SYSCOMMAND,win32con.SC_MINIMIZE,0)
            wait_for(lambda:win32gui.IsIconic(hwnd),bool,"minimize "+name)
            time.sleep(seconds)
            assert win32gui.IsIconic(hwnd)
            calls=js("observer.read()")
            win32gui.PostMessage(hwnd,win32con.WM_SYSCOMMAND,win32con.SC_RESTORE,0)
            wait_for(lambda:win32gui.IsIconic(hwnd),lambda v:not v,"restore "+name)
            time.sleep(.22)
            assert js("observer.read()")==calls, "new query on restore"
            blocked=name in ("viewer","help")
            assert calls["exclusions"]==([blocked] if seconds>3 else []),calls
            assert len(calls["queries"])==len(calls["exclusions"]),calls
            results.append({"case":name,"minimizedSeconds":seconds,**calls})
            print(results[-1],flush=True)

        minimize("short",1.65)
        minimize("newShort",1.95)
        minimize("gallery",4.2)
        assert not results[0]["queries"] and not results[1]["queries"]
        events=results[2]["queries"]
        assert len(events)==1 and events[0]["gallery"] and not events[0]["dialog"]
        assert not events[0]["viewer"] and not events[0]["modal"] and events[0]["elapsed"]>=2950
        js("document.querySelector('.if-card-image-button').dispatchEvent(new MouseEvent('dblclick',{bubbles:true}))")
        wait_for(lambda:js("!!document.querySelector('.if-viewer-image-area img')?.naturalWidth"),bool,"viewer")
        minimize("viewer",4.2)
        assert js("!!document.querySelector('.if-viewer-image-area img')?.naturalWidth")
        js("document.querySelector('.if-viewer-exit').click()")
        wait_for(lambda:js("!document.querySelector('.if-viewer')"),bool,"return")
        js("""document.querySelector('button[aria-label="快捷键帮助"]').click()""")
        wait_for(lambda:js("!!document.querySelector('[role=dialog]')"),bool,"help")
        minimize("help",4.2)
        assert js("!!document.querySelector('[role=dialog]')")
        cdp("Input.dispatchKeyEvent",{"type":"keyDown","key":"Escape","code":"Escape","windowsVirtualKeyCode":27})
        cdp("Input.dispatchKeyEvent",{"type":"keyUp","key":"Escape","code":"Escape","windowsVirtualKeyCode":27})
        wait_for(lambda:js("!document.querySelector('[role=dialog]')"),bool,"close help")
        js("observer.stop()")
        return {"checks":results,"restored":True}


def main():
    parser=argparse.ArgumentParser(description=__doc__)
    for key in ("tauri","seed","out"):
        parser.add_argument("--"+key,required=True,type=lambda p:Path(p).resolve())
    args=parser.parse_args()
    args.out.mkdir(parents=True,exist_ok=False)
    r=sample("tauri",args.tauri,args.seed,args.out/"run",scenario=exercise)
    r.pop("closed_ms")
    r["sha256"]=digest(args.tauri)
    (args.out/"summary.json").write_text(json.dumps(r,indent=2)+"\n",encoding="utf8")


if __name__=="__main__":
    main()
