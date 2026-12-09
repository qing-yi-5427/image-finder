"""Measure Rust desktop progress preparation using real packaged sidecar responses.

From this directory run python measure.py --backend EXTRACTED_P9/backend --out NEW_DIR.
Requires Python 3.11+, the frozen Windows Rust crates in Cargo's cache, and x64 MSVC.
Creates synthetic catalogs, source snapshots, a release-profile runner, and measurement/result.json.
Absolute synthetic root paths will affect the response sizes on a different machine.
"""
import argparse
import hashlib
import json
import os
from pathlib import Path
import shutil
import sqlite3
import statistics
import subprocess
import tomllib
import uuid

HERE = Path(__file__).resolve().parent


def digest(p):
    with p.open("rb") as f:
        return hashlib.file_digest(f, "sha256").hexdigest()


def start(backend, folder):
    env = {k:v for k,v in os.environ.items() if not k.upper().startswith(("IMAGE_FINDER_", "WEBVIEW2_"))
           and k.upper() not in ("NODE_OPTIONS", "ELECTRON_RUN_AS_NODE")}
    for key, leaf in (("TEMP","tmp"),("TMP","tmp"),("APPDATA","roaming"),("LOCALAPPDATA","local"),("IMAGE_FINDER_AI_HOME","ai")):
        location=folder/leaf
        location.mkdir(exist_ok=True)
        env[key]=str(location)
    env["IMAGE_FINDER_AI_BOOTSTRAP_DISABLED"]="1"
    return subprocess.Popen([str(backend/"node.exe"),str(backend/"sidecar.mjs"),"--start-paused",
                             "--profile="+str(folder/"profile"),"--catalog="+str(folder/"catalog")],
                            cwd=folder,env=env,stdin=subprocess.PIPE,stdout=subprocess.PIPE,
                            stderr=subprocess.PIPE,creationflags=subprocess.CREATE_NO_WINDOW)


def request(p, i, method, payload=None, desktop=False):
    msg={"id":i, "method":method, "payload":payload or {}}
    if desktop:msg["kind"]="desktop"
    p.stdin.write(json.dumps(msg).encode()+b"\n")
    p.stdin.flush()
    line=p.stdout.readline()
    if not line:raise RuntimeError(p.stderr.read().decode())
    data=json.loads(line)
    assert data.get("id")==i and "error" not in data, data
    return line


def close(p):
    p.stdin.close()
    try:
        code = p.wait(timeout=20)
    except subprocess.TimeoutExpired:
        p.kill()
        p.wait()
        raise
    if code:
        raise RuntimeError(p.stderr.read().decode("utf8", errors="replace"))


def capture(backend, out):
    out.mkdir(parents=True,exist_ok=False)
    for count in (1,100,500):
        folder=out/str(count)
        folder.mkdir()
        init=start(backend,folder)
        try:
            request(init,1,"system.stats")
        finally:
            close(init)
        with sqlite3.connect(folder/"catalog/catalog.sqlite") as db:
            for i in range(count):
                root=folder/f"图库-{i:03d}-🌿"
                root.mkdir()
                db.execute("INSERT INTO roots(id,path,status,created_at) VALUES (?,?,?,?)",
                           (str(uuid.UUID(int=i+1)),str(root),"online",10000+i))
        p=start(backend,folder)
        try:
            paused=request(p,1,"tick",desktop=True)
            assert len(json.loads(paused)["result"]["progress"]["roots"])==count
            (out/f"{count}.json").write_bytes(paused)
            if count==1:
                request(p,2,"local.resume",{"kind":"scan"})
                running=request(p,3,"tick",desktop=True)
                (out/"running.json").write_bytes(running)
                stopped=request(p,4,"tray.pause",desktop=True)
                (out/"pause.json").write_bytes(stopped)
        finally:close(p)


def build_runner(host, build):
    build.mkdir(parents=True,exist_ok=False)
    manifest=(host/'Cargo.toml').read_text('utf8')
    profile=manifest[manifest.index('[profile.release]'):].split('\n[',1)[0]
    lock=host/'Cargo.lock'
    copied=build/'Cargo.lock'
    shutil.copyfile(lock,copied)
    shutil.copyfile(HERE/'probe.rs',build/'main.rs')
    text=(host/'src/desktop.rs').read_text('utf8')
    i=text.index('#[derive(Default, Deserialize)]')
    j=text.index('\n}\n',text.index('struct TaskTick {',i))+3
    (build/'tick.rs').write_text(text[i:j],encoding='utf8')
    (build/'Cargo.toml').write_text('[package]\nname="tick-bench"\nversion="0.1.0"\nedition="2021"\n[[bin]]\nname="tick-bench"\npath="main.rs"\n[dependencies]\nserde={version="1",features=["derive"]}\nserde_json={version="1",features=["float_roundtrip","raw_value"]}\n'+profile,encoding='utf8')
    env={**os.environ,'CARGO_TARGET_DIR':str(build/'target')}
    subprocess.run(['cargo','metadata','--offline','--format-version=1'],env=env,cwd=build,stdout=subprocess.DEVNULL,check=True)
    def ids(path):return {(p['name'],p['version'],p['checksum']) for p in tomllib.loads(path.read_text('utf8'))['package'] if 'source' in p}
    assert ids(copied)<=ids(lock)
    subprocess.run(['cargo','build','--locked','--release','--offline'],env=env,cwd=build,check=True)
    return build/'target/release/tick-bench.exe', len(ids(copied))


def measure(backend, snapshots, runner, out):
    out.mkdir(exist_ok=False)
    fixtures={name:snapshots/(name+'.json') for name in ('1','100','500','running','pause')}
    for n,obj in {'sparse':{'power':{'revision':5,'enabled':False,'requested':False}},
                  'null':{'progress':None,'power':{'revision':7}},
                  'escaped':{'power':{'revision':10,'enabled':True,'requested':False},'canPause':False,
                             'progress':{'z':'"}); window.test=1; //\n<&\\雪🌹\u2028\u2029',
                                         'a':[False,None,1.5,1e-14],'nested':{}},'failure':'暂停任务失败 – 重试'}}.items():
        file=out/(n+'.json')
        file.write_text(json.dumps({'id':101,'result':obj},ensure_ascii=False),encoding='utf8')
        fixtures[n]=file
    report={'groups':{},'js_checks':{}}
    for name,file in fixtures.items():
        fixture_out=out/name
        fixture_out.mkdir()
        iterations={'1':2000,'100':125,'500':25}.get(name,1)
        proc=subprocess.run([str(runner),str(file),str(iterations),str(fixture_out)],capture_output=True,text=True,check=True)
        data=json.loads(proc.stdout)
        subprocess.run([str(backend/'node.exe'),str(HERE/'check.mjs'),str(file),
                        str(fixture_out/'base'),str(fixture_out/'candidate')],check=True)
        report['js_checks'][name]={'source_sha256':digest(file),'equivalent':True}
        if name not in ('1','100','500'):continue
        compact={key:data[key] for key in ('envelope_bytes','raw_result_bytes','event_bytes','iterations')}
        for group in ('including_envelope','event_preparation'):
            both=data[group]
            compact[group]={}
            for idx,mode in enumerate(('base','candidate')):
                assert len({(row[idx]['allocations'], row[idx]['allocation_bytes']) for row in both})==1
                compact[group][mode]={'allocation_calls':both[0][idx]['allocations'],
                                      'allocation_bytes':both[0][idx]['allocation_bytes'],
                                      'round_ns':[row[idx]['nanos'] for row in both],
                                      'median_ns':statistics.median(row[idx]['nanos'] for row in both)}
        report['groups'][name]=compact
        a,b=compact['including_envelope']['base'],compact['including_envelope']['candidate']
        print(name, data['event_bytes'], 'base',a['median_ns'],a['allocation_calls'],a['allocation_bytes'],'candidate',b['median_ns'],b['allocation_calls'],b['allocation_bytes'],flush=True)
    (out/'result.json').write_text(json.dumps(report,ensure_ascii=False,indent=2),encoding='utf8')


if __name__=="__main__":
    parser=argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--backend",type=Path,required=True)
    parser.add_argument("--host",type=Path,default=HERE.parent)
    parser.add_argument("--out",type=Path,required=True)
    args=parser.parse_args()
    out=args.out.resolve()
    out.mkdir(parents=True,exist_ok=False)
    backend=args.backend.resolve()
    runner,crates=build_runner(args.host.resolve(),out/"build")
    capture(backend,out/"snapshots")
    measure(backend,out/"snapshots",runner,out/"measurement")
    print(f"{crates} frozen registry package versions and checksums verified.")
