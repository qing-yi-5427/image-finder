"""Exercise registered Tauri power/progress listeners on fresh, private Windows desktops.

python live.py --previous P9_EXE --candidate NEW_EXE --out NEW_DIR
Also writes observations.json and compatibility.json. Requires pywin32 and websockets.
"""
import argparse
import copy
import hashlib
import json
from pathlib import Path
import shutil
import sqlite3
import subprocess
import sys
import time

import win32con
import win32gui
import win32process


def profile(seed, run, clone):
    run.mkdir()
    clone(seed,run)
    with sqlite3.connect(run/"catalog/catalog.sqlite") as db:
        saved=json.loads(db.execute("SELECT value FROM local_state WHERE key='tasks'").fetchone()[0])
        saved.update(scanPaused=False, imagesPaused=True, pendingRoots=[], activeRoot=None)
        db.execute("UPDATE local_state SET value=? WHERE key='tasks'",(json.dumps(saved),))


def scene(seed):
    from paired_page import page_session,wait_for
    def verify(port, mode, desktop, pid, run):
        db_file=run/"catalog/catalog.sqlite"
        marker=seed/"images"/"新增（玫瑰🌹 & '雪'）.png"
        assert not marker.exists()
        with page_session(port,mode) as (js,_):
            wait_for(lambda:js("document.querySelectorAll('.if-gallery-card').length===4"),bool,"initial gallery")
            js("""window.tickEvidence={stream:[],snapshots:[]};
                const evidence=window.tickEvidence;
                evidence.offP=imageFinder.onAppEvent(e=>{if(e.type==='power')evidence.stream.push({kind:'power',t:performance.now(),state:e.status})});
                evidence.offT=imageFinder.onProgress(v=>{
                  evidence.stream.push({kind:'progress',t:performance.now()});
                  evidence.snapshots.push({n:evidence.stream.length,time:performance.now(),v});
                });true""")
            rows={}
            def capture(stage,cond):
                def check():
                    return js("""(async()=>{
                       const e=window.tickEvidence;
                       const s=e.snapshots.at(-1);
                       if(!s)return null;
                       const v=s.v;
                       if(!("""+cond+"""))return null;
                       const direct=await imageFinder.invoke('system.stats',{});
                       return {v,direct,order:e.stream.slice(s.n-2,s.n).map(x=>x.kind),
                         power:e.stream[s.n-2]?.state,
                         age:performance.now()-s.time,seq:s.n};
                    })()""")
                def matches(value):
                    if not value or value["order"]!=["power","progress"]:return False
                    a={k:v for k,v in value['v'].items() if k!='at'}
                    b={k:v for k,v in value['direct'].items() if k!='at'}
                    return a==b
                data=wait_for(check,matches,stage,timeout=18)
                v=data["v"]
                assert len(v["roots"])==1 and v["roots"][0]["path"]==str(seed/"images")
                assert data["power"]=={"active":False,"enabled":False,"error":None}
                rows[stage]=data
                return data
            # The separate system.stats query must agree on *all* fields except its own timestamp.
            query_state="!v.activity.scanningRootId && !v.local.running && v.local.lastScan?.complete"
            capture("four_watched","v.files===4 && !v.local.scanPaused && "+query_state)
            source=next((seed/"images").rglob("*.png"))
            shutil.copy2(source,marker)
            capture("five_watched","v.files===5 && !v.local.scanPaused && "+query_state)
            found=js("imageFinder.invoke('files.query',{limit:10}).then(r=>r.items.map(i=>i.relativePath))")
            assert marker.name in found
            js("imageFinder.invoke('local.pause',{kind:'scan'})")
            capture("scan_paused","v.files===5 && v.local.scanPaused")
            js("imageFinder.invoke('local.resume',{kind:'scan'})")
            capture("scan_resumed","v.files===5 && !v.local.scanPaused && "+query_state)
            owners=[h for h in desktop.EnumDesktopWindows()
                    if win32process.GetWindowThreadProcessId(h)[1]==pid and win32gui.GetClassName(h)=="tray_icon_app"]
            assert len(owners)==1
            # Same paused-future Pixiv fixture as tray_check; no remote request is necessary.
            with sqlite3.connect(db_file) as db:
                db.execute("INSERT INTO jobs(id,artwork_id,status,updated_at) VALUES(?,?,?,0)",
                           ("tick-test-wait","303110093","waiting"))
                db.execute("UPDATE source_state SET paused=1,reason='batch_rest',pause_until=4102444800000 WHERE source='pixiv'")
            capture("tray_eligible","v.jobs.some(j=>j.status==='waiting' && j.count===1)")
            # Wait for a fresh periodic event so the next observation distinguishes
            # the immediate action response from the 1-second polling interval.
            wait_for(lambda:js("performance.now()-tickEvidence.snapshots.at(-1).time"),lambda v:v<100,"new periodic tick")
            seq=js("tickEvidence.stream.length")
            start=time.perf_counter()
            win32gui.PostMessage(owners[0],win32con.WM_COMMAND,1004,0)
            def pause_reason():
                with sqlite3.connect(db_file.as_uri()+"?mode=ro",uri=True) as db:
                    return db.execute("SELECT paused,reason FROM source_state WHERE source='pixiv'").fetchone()
            wait_for(pause_reason,lambda v:v==(1,"user"),"native tray pause persisted")
            capture("tray_applied",f"s.n>{seq} && v.jobs.some(j=>j.status==='waiting' && j.count===1)")
            delta=round(1000*(time.perf_counter()-start),2)
            assert delta<750,delta
            received=js("tickEvidence.stream.map(x=>[x.kind,x.t])")
            assert js("location.hostname")== "tauri.localhost"
            assert js("document.querySelector('.if-virtual-canvas')?.dataset.total")=="5"
            js("tickEvidence.offP();tickEvidence.offT();true")
            return {"stages":rows,"stream":received,"tray_apply_ms":delta,"marker":marker.name,
                    "target":"tauri.localhost/main gallery","files":sorted(found)}
    return verify


def main():
    parser=argparse.ArgumentParser(description=__doc__)
    for n in ("previous","candidate","out"):
        parser.add_argument("--"+n,type=lambda x:Path(x).resolve(),required=True)
    parser.add_argument("--host",type=lambda x:Path(x).resolve(),default=Path(__file__).resolve().parent.parent)
    args=parser.parse_args()
    sys.path.insert(0,str(args.host))
    from paired_run import clone_seed,sample
    args.out.mkdir(parents=True,exist_ok=False)
    seed=args.out/"图库🌿（'合成'）"
    subprocess.run([str(args.previous.parent/"backend/node.exe"),
                    str(args.host.parent/"windows-shared-runtime/seed.mjs"),str(seed)],check=True)
    result={}
    for name,exe in (('previous',args.previous),('candidate',args.candidate)):
        run=args.out/name
        profile(seed,run,clone_seed)
        marker=seed/"images"/"新增（玫瑰🌹 & '雪'）.png"
        assert not marker.exists()
        try:
            data=sample("tauri",exe,seed,run,scenario=scene(seed),resume_test_profile=True,start_paused=False,foreground_timing=True)
        finally:
            if marker.exists():
                marker.unlink()
        result[name]=data
        (args.out/"observations.json").write_text(json.dumps(result,ensure_ascii=False,indent=2),encoding="utf8")
        print(name,{k:v["v"]["files"] for k,v in data["stages"].items()},data["tray_apply_ms"],flush=True)
    (args.out/"compatibility.json").write_text(json.dumps(summarize(result),ensure_ascii=False,indent=2),encoding="utf8")


def summarize(result):
    def semantic(value):
        obj=copy.deepcopy(value)
        times=[obj.pop("at"),[r.pop("lastScanAt") for r in obj["roots"]]]
        if obj["local"].get("lastScan"):
            times.append(obj["local"]["lastScan"].pop("elapsedMs",None))
        encoded=json.dumps(obj,sort_keys=True,separators=(",",":"),ensure_ascii=False).encode()
        return hashlib.sha256(encoded).hexdigest(), times

    out={"stages":{}}
    for stage in result["previous"]["stages"]:
        rec={}
        for mode in ("previous","candidate"):
            stage_data=result[mode]["stages"][stage]
            v,direct=stage_data["v"],stage_data["direct"]
            assert {k:x for k,x in v.items() if k!="at"}=={k:x for k,x in direct.items() if k!="at"}
            assert stage_data["order"]==["power","progress"]
            assert stage_data["power"]=={"active":False,"enabled":False,"error":None}
            digest,times=semantic(v)
            if mode=="previous":
                rec.update(semantic_sha256=digest,files=v["files"],scan_paused=v["local"]["scanPaused"],
                           images_paused=v["local"]["imagesPaused"],jobs=v["jobs"])
            else:
                assert rec["semantic_sha256"]==digest,stage
            rec[mode+"_times"]=times
        out["stages"][stage]=rec
    for mode,sample in result.items():
        kinds=[x[0] for x in sample["stream"]]
        assert kinds==["power","progress"]*(len(kinds)//2)
        out[mode]={"events":len(kinds),"target":sample["target"],"marker":sample["marker"],
                   "tray_pause_ms":sample["tray_apply_ms"],"five_names":sample["files"]}
    assert out["previous"]["five_names"]==out["candidate"]["five_names"]
    return out


if __name__=="__main__":
    main()
