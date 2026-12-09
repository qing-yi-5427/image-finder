"""Verify the actual Tauri image server against an isolated four-image catalog."""

import argparse
import hashlib
import http.client
import json
from pathlib import Path
import socket
import sqlite3
from urllib.parse import urlsplit

from paired_page import page_session, wait_for
from paired_run import sample


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    for name in ("exe", "seed", "out"):
        parser.add_argument(name,type=lambda s: Path(s).resolve())
    args = parser.parse_args()
    port_number = None
    held = None

    def check(port, mode, desktop, pid, run):
        nonlocal port_number, held
        with page_session(port, mode) as (js, _):
            wait_for(lambda: js("document.querySelectorAll('.if-art img').length && [...document.querySelectorAll('.if-art img')].every(i=>i.naturalWidth>0)"),
                     bool, "decoded catalog")
            endpoint = urlsplit(js("window.imageFinderMediaBase"))
            assert endpoint.hostname == "127.0.0.1" and endpoint.scheme == "http"
            port_number = endpoint.port
            card = js("""window.imageFinder.invoke('files.query',{}).then(r=>r.items.reduce((a,b)=>a.bytes>b.bytes?a:b))""")
            image = (args.seed / "images" / card["relativePath"]).resolve(strict=True)
            assert image.is_relative_to(args.seed / "images")
            contents = image.read_bytes()
            target = endpoint.path + card["id"] + "?variant=original"
            allowed = {"Referer": "http://tauri.localhost/", "Sec-Fetch-Dest": "image"}

            def request(method, url=target, extra=None):
                client = http.client.HTTPConnection("127.0.0.1", port_number, timeout=10)
                try:
                    client.request(method, url, headers={**allowed, **(extra or {})})
                    reply = client.getresponse()
                    return reply.status, dict(reply.getheaders()), reply.read()
                finally:
                    client.close()

            status, headers, data = request("GET")
            assert status == 200 and data == contents
            assert headers["Accept-Ranges"] == "bytes" and int(headers["Content-Length"]) == len(data)
            tag,modified = headers["ETag"],headers["Last-Modified"]
            assert request("HEAD")[::2] == (200,b"")
            assert request("GET",extra={"If-None-Match":tag})[::2] == (304,b"")
            assert request("GET",extra={"If-Modified-Since":modified})[::2] == (304,b"")
            status, headers, chunk = request("GET",extra={"Range":"bytes=1-9"})
            assert status == 206 and chunk == contents[1:10] and headers["Content-Range"] == f"bytes 1-9/{len(data)}"
            assert request("GET",extra={"Range":"bytes=-5","If-Range":modified})[::2] == (206,contents[-5:])
            assert request("GET",extra={"Range":"bytes=0-0","If-Range":'"old"'})[::2] == (200,contents)
            assert request("GET",extra={"Range":f"bytes={len(data)}-"})[0] == 416
            assert request("POST")[0] == 405
            assert request("GET",extra={"Referer":"http://example.invalid/"})[0] == 404
            assert request("GET",extra={"Host":"example.invalid"})[0] == 404
            assert request("GET","/image/"+card["id"])[0] == 404
            assert request("GET",endpoint.path+"missing-record?variant=original")[0] == 404
            assert js(f"""window.imageFinder.invoke('images.resolve',{{fileId:{json.dumps(card["id"])},variant:'original'}}).then(()=>false,()=>true)""")
            # Only this launch's SQLite backup is edited. A valid old ETag must
            # not authorize data after the index points somewhere else.
            with sqlite3.connect((run/"catalog"/"catalog.sqlite").as_uri()+"?mode=rw",uri=True) as private:
                key = card["id"]
                saved = private.execute("SELECT relative_path FROM files WHERE id=?",(key,)).fetchone()[0]
                private.execute("UPDATE files SET relative_path=? WHERE id=?",("missing-test-original.jpg",key))
                private.commit()
                try:
                    assert request("HEAD",extra={"If-None-Match":tag})[0] == 404
                finally:
                    private.execute("UPDATE files SET relative_path=? WHERE id=?",(saved,key))
            assert request("HEAD")[0] == 200
            connection = http.client.HTTPConnection("127.0.0.1", port_number, timeout=10)
            connection.request("GET",target,headers=allowed)
            response = connection.getresponse()
            held = connection,response
            assert response.status == 200
            return {"bytes":len(data),"sha256":hashlib.sha256(data).hexdigest(),
                    "range_and_validators":True,"revalidated_index":True}

    try:
        result = sample("tauri",args.exe,args.seed,args.out,scenario=check)
        with socket.socket() as connection:
            connection.settimeout(2)
            assert connection.connect_ex(("127.0.0.1",port_number)) != 0, "Image server survived normal shutdown"
        print(json.dumps({**result,"endpoint_closed":True}))
    finally:
        if held:
            held[1].close()
            held[0].close()


if __name__=="__main__":
    main()
