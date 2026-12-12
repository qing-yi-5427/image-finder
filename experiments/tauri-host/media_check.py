"""Verify an unpacked Tauri image server against a private seed.mjs --large catalog.

Pass EXE SEED NEW_RUN_DIRECTORY. Add --check-resize to grow and truncate a
disposable original after its HTTP response headers arrive. Requires pywin32.
"""
import argparse
from concurrent.futures import ThreadPoolExecutor
from contextlib import closing, contextmanager, ExitStack
from dataclasses import dataclass
import hashlib
import http.client
import json
from pathlib import Path
import shutil
import socket
import sqlite3
from threading import Barrier
from urllib.parse import urlsplit

import pywintypes
import win32file

from paired_page import page_session, wait_for
from paired_run import sample


BLOCK = 1024 * 1024
ALLOWED = {"Referer": "http://tauri.localhost/", "Sec-Fetch-Dest": "image"}


def digest(path):
    with path.open("rb") as stream:
        return hashlib.file_digest(stream, "sha256").hexdigest()


@dataclass(frozen=True)
class Image:
    key: str
    target: str
    path: Path
    size: int
    sha256: str


def fixture(endpoint, card, folder, variant):
    name = card["relativePath" if variant == "original" else "thumbnailKey"]
    path = (folder / name).resolve(strict=True)
    assert path.is_relative_to(folder) and path.is_file()
    key = card["id"]
    return Image(key, endpoint.path + key + "?variant=" + variant, path, path.stat().st_size, digest(path))


@contextmanager
def response(port, target, headers=None, method="GET", slow=False, read_timeout=None):
    with closing(http.client.HTTPConnection("127.0.0.1", port, timeout=10)) as client:
        if slow:
            client.connect()
            client.sock.setsockopt(socket.SOL_SOCKET, socket.SO_RCVBUF, 32 * 1024)
        client.request(method, target, headers={**ALLOWED, **(headers or {})})
        with client.getresponse() as reply:
            if read_timeout is not None:
                client.sock.settimeout(read_timeout)
            yield reply


def empty(port, target, status, headers=None, method="GET"):
    with response(port, target, headers, method) as reply:
        assert reply.status == status and reply.read() == b"", (method, status, reply.status)
        return reply.headers


def verify(port, image, headers=None, span=None, cancel_after=None, barrier=None):
    with response(port, image.target, headers, slow=bool(cancel_after)) as reply:
        if barrier:
            # All response headers must arrive before any client starts consuming.
            barrier.wait(timeout=15)
        start, end = span or (0, image.size - 1)
        assert reply.status == (206 if span else 200), reply.status
        assert int(reply.headers["Content-Length"]) == end - start + 1
        assert reply.headers["Accept-Ranges"] == "bytes"
        assert reply.headers["Cache-Control"] == "private, no-cache"
        if span:
            assert reply.headers["Content-Range"] == f"bytes {start}-{end}/{image.size}"
        else:
            assert "Content-Range" not in reply.headers
        if cancel_after or span:
            count = cancel_after or end - start + 1
            with image.path.open("rb") as source:
                source.seek(start)
                data = reply.read(count)
                assert len(data) == count and data == source.read(count)
            if cancel_after:
                assert count < image.size and not reply.isclosed()
                return  # Close the unread response and socket immediately.
            assert not reply.read(1)
        else:
            actual = hashlib.sha256()
            total = 0
            while chunk := reply.read(128 * 1024):
                total += len(chunk)
                actual.update(chunk)
            assert total == image.size and actual.hexdigest() == image.sha256
        return reply.headers


def ranges_and_conditions(port, image, headers):
    size = image.size
    tag, modified = headers["ETag"], headers["Last-Modified"]
    assert tag.startswith('W/"') and modified
    head = empty(port, image.target, 200, method="HEAD")
    assert int(head["Content-Length"]) == size and head["ETag"] == tag
    for condition in ({"If-None-Match": tag}, {"If-Modified-Since": modified},
                      {"If-None-Match": tag, "Range": "bytes=0-0"}):
        assert empty(port, image.target, 304, condition)["ETag"] == tag
    verify(port, image, {"If-None-Match": '"old"', "If-Modified-Since": modified})
    # Weak tags are unsuitable for If-Range even when they match.
    for stale in (tag, '"old"'):
        verify(port, image, {"Range": "bytes=0-0", "If-Range": stale})
    verify(port, image, {"Range": "bytes=-5", "If-Range": modified}, (size - 5, size - 1))
    for start, end in [(0, 0), (1, 9), (65535, 65536), (BLOCK - 1, BLOCK),
                       (BLOCK - 3, 2 * BLOCK + 5), (size - 1, size - 1), (size - 2, size + 9)]:
        if start < size:
            verify(port, image, {"Range": f"bytes={start}-{end}"}, (start, min(end, size - 1)))
    verify(port, image, {"Range": f"bytes={size - 1}-"}, (size - 1, size - 1))
    for invalid in (f"{size}-", "-0", "10-9", "0-1,3-4"):
        error = empty(port, image.target, 416, {"Range": "bytes=" + invalid})
        assert error["Content-Range"] == f"bytes */{size}"


def exclusive_identity(path):
    """A no-sharing open detects file handles left behind by a failed transfer."""
    try:
        handle = win32file.CreateFile(str(path), win32file.GENERIC_READ, 0, None,
                                      win32file.OPEN_EXISTING, win32file.FILE_ATTRIBUTE_NORMAL, None)
    except pywintypes.error as error:
        if error.winerror == 32:  # ERROR_SHARING_VIOLATION
            return None
        raise
    try:
        info = win32file.GetFileInformationByHandle(handle)
        return f"{info[4]}:{(info[8] << 32) | info[9]}"
    finally:
        handle.Close()


def concurrent_reads(port, originals, thumbnails):
    requests = []
    for image, thumb in zip(originals, thumbnails):
        block = min(BLOCK, image.size // 4)
        requests.extend([(image,), (thumb,),
                         (image, {"Range": f"bytes={block - 1}-{2 * block}"}, (block - 1, 2 * block)),
                         (image, {"Range": "bytes=-17"}, (image.size - 17, image.size - 1)),
                         (image, None, None, min(4096, block)), (image, None, None, block + 1)])
    barrier = Barrier(len(requests))
    with ThreadPoolExecutor(max_workers=len(requests)) as pool:
        jobs = [pool.submit(verify, port, *request, barrier=barrier) for request in requests]
        for job in jobs:
            job.result()
    for image in originals:
        wait_for(lambda: exclusive_identity(image.path), bool, "released original after cancellation")
        verify(port, image)
    return {"simultaneous": len(requests), "cancelled": len(originals) * 2, "reopened": len(originals)}


def revalidate_index(db, port, image, tag):
    saved, = db.execute("SELECT relative_path FROM files WHERE id=?", (image.key,)).fetchone()
    with db:
        db.execute("UPDATE files SET relative_path=? WHERE id=?", ("missing-test-original.jpg", image.key))
    try:
        for method in ("GET", "HEAD"):
            empty(port, image.target, 404, {"If-None-Match": tag}, method)
    finally:
        with db:
            db.execute("UPDATE files SET relative_path=? WHERE id=?", (saved, image.key))
    assert verify(port, image)["ETag"] == tag


def resize_reads(db, port, run, image):
    # Point only this run's database at a new file. Preserve the original size,
    # mtime and identity checks. Neither the seed nor its index is edited.
    root = run / "resize"
    root.mkdir()
    path = root / image.path.name
    shutil.copy2(image.path, path)
    old_root, root_id, name, identity = db.execute(
        "SELECT r.path,r.id,f.relative_path,f.identity FROM files f JOIN roots r ON f.root_id=r.id WHERE f.id=?",
        (image.key,)).fetchone()

    def point_to(folder, filename, file_id):
        with db:
            db.execute("UPDATE roots SET path=? WHERE id=?", (str(folder), root_id))
            db.execute("UPDATE files SET relative_path=?,identity=? WHERE id=?", (filename, file_id, image.key))

    replacement = exclusive_identity(path)
    assert replacement and replacement != identity
    point_to(root, path.name, replacement)
    results = {}
    try:
        for change in ("grow", "shrink"):
            # A grown file must end exactly at Content-Length. A truncated file
            # must disconnect even when the client asked to keep the socket.
            grow = change == "grow"
            headers = {"Connection": "close" if grow else "keep-alive"}
            with response(port, image.target, headers, slow=True, read_timeout=None if grow else 3) as reply:
                assert reply.status == 200 and int(reply.headers["Content-Length"]) == image.size
                assert reply.will_close == grow and not reply.chunked
                with path.open("r+b") as stream:
                    if grow:
                        stream.seek(0, 2)
                        stream.write(b"x" * 65536)
                    else:
                        stream.truncate(image.size // 2)
                # Read the wire to EOF. HTTPResponse.read() would silently stop at
                # the advertised size, hiding a response that leaked extra bytes.
                received = 0
                try:
                    with image.path.open("rb") as source:
                        while chunk := reply.fp.read1(128 * 1024):
                            prefix = chunk[:max(0, image.size - received)]
                            assert prefix == source.read(len(prefix))
                            received += len(chunk)
                    closed = "eof"
                except ConnectionResetError:
                    closed = "reset"
                except TimeoutError:
                    closed = "timeout"
                results[change] = {"received": received, "closed": closed}
            wait_for(lambda: exclusive_identity(path), bool, "released resized file")
            empty(port, image.target, 404)
            shutil.copy2(image.path, path)
            verify(port, image)
    finally:
        point_to(old_root, name, identity)
    verify(port, image)
    return results


def main():
    if not __debug__:
        raise RuntimeError("Run with Python assertions enabled")
    parser = argparse.ArgumentParser(description=__doc__)
    for name in ("exe", "seed", "out"):
        parser.add_argument(name, type=lambda s: Path(s).resolve())
    parser.add_argument("--check-resize", action="store_true")
    args = parser.parse_args()
    port_number = None

    def check(port, mode, desktop, pid, run):
        nonlocal port_number
        with page_session(port, mode) as (js, _):
            wait_for(lambda: js("""(() => {
                const images = [...document.querySelectorAll('.if-art img')];
                return images.length===4 && images.every(i=>i.complete && i.naturalWidth>0);
            })()"""), bool, "four decoded thumbnails")
            endpoint = urlsplit(js("window.imageFinderMediaBase"))
            assert endpoint.hostname == "127.0.0.1" and endpoint.scheme == "http"
            port_number = endpoint.port
            cards = js("window.imageFinder.invoke('files.query',{}).then(r=>r.items)")
            assert len(cards) == 4 and len({card["id"] for card in cards}) == 4
            images = args.seed / "images"
            cache = args.seed / "profile" / ".image-finder-cache"
            originals = [fixture(endpoint, card, images, "original") for card in cards]
            thumbnails = [fixture(endpoint, card, cache, "thumbnail") for card in cards]
            if args.check_resize:
                assert max(i.size for i in originals) > 2 * BLOCK, "Generate the seed with --large"
            for thumb in thumbnails:
                headers = verify(port_number, thumb)
                assert headers["Content-Type"] == "image/webp"
                ranges_and_conditions(port_number, thumb, headers)
            for original in originals:
                headers = verify(port_number, original)
                ranges_and_conditions(port_number, original, headers)
            image = max(originals, key=lambda i: i.size)
            empty(port_number, image.target, 405, method="POST")
            for invalid in ({"Referer": "http://example.invalid/"}, {"Host": "example.invalid"},
                            {"Sec-Fetch-Dest": "document"}):
                empty(port_number, image.target, 404, invalid)
            empty(port_number, "/image/" + image.key, 404)
            empty(port_number, endpoint.path + "missing-record?variant=original", 404)
            assert js(f"""window.imageFinder.invoke('images.resolve',{{fileId:{json.dumps(image.key)},
                variant:'original'}}).then(()=>false,()=>true)""")
            parallel = concurrent_reads(port_number, originals, thumbnails)
            db_uri = (run / "catalog/catalog.sqlite").as_uri() + "?mode=rw"
            with closing(sqlite3.connect(db_uri, uri=True)) as db:
                tag = empty(port_number, image.target, 200, method="HEAD")["ETag"]
                revalidate_index(db, port_number, image, tag)
                resized = resize_reads(db, port_number, run, image) if args.check_resize else None
            # A client that stops reading must not prevent normal application exit.
            pending = held.enter_context(response(port_number, image.target, slow=True))
            assert pending.status == 200 and not pending.isclosed()
            return {"bytes": image.size, "sha256": image.sha256, "range_and_validators": True,
                    "revalidated_index": True, "concurrent": parallel, "resize": resized,
                    "originals": sorted((i.size, i.sha256) for i in originals),
                    "thumbnails": sorted((i.size, i.sha256) for i in thumbnails)}

    with ExitStack() as held:
        result = sample("tauri", args.exe, args.seed, args.out, scenario=check)
        with socket.socket() as connection:
            connection.settimeout(2)
            assert connection.connect_ex(("127.0.0.1", port_number)) != 0, "Image server survived normal shutdown"
    result.update(endpoint_closed=True, host_sha256=digest(args.exe),
                  server_sha256=digest(args.exe.parent / "backend/media-server.mjs"))
    print(json.dumps(result), flush=True)
    if args.check_resize:
        grow, shrink = result["resize"]["grow"], result["resize"]["shrink"]
        assert grow == {"received": result["bytes"], "closed": "eof"}, result["resize"]
        assert 0 < shrink["received"] < result["bytes"] and shrink["closed"] != "timeout", result["resize"]


if __name__ == "__main__":
    main()
