"""Exercise real cache misses and the visible retry in a new four-image profile.

Use the default synthetic seed from ../windows-shared-runtime/seed.mjs. Changes
to cache contents, catalog and preferences only apply to the disposable clones.
"""
import argparse
from contextlib import closing
import json
from pathlib import Path
import re
import sqlite3

from paired_page import page_session, wait_for
from paired_run import clone_seed, sample
from small_lifecycle import digest


def exercise(rows, damaged, saved):
    ids = [r[0] for r in rows]

    def scenario(port, mode, desktop, pid, run):
        with page_session(port, mode) as (js, _):
            state = """(() => {
              const cards = [...document.querySelectorAll('.if-gallery-card')];
              const ids = %s;
              return ids.map(id => {
                const card = cards.find(c => c.dataset.fileId === id);
                if (!card) return null;
                if (card.querySelector('.if-art .if-placeholder')) return 'failed';
                const img = card.querySelector('.if-art img');
                if (!img?.complete || !img.naturalWidth) return null;
                const url = new URL(img.src);
                if (url.searchParams.get('variant') !== 'thumbnail' ||
                    !url.pathname.endsWith('/'+id)) throw Error('Unexpected image');
                return [img.naturalWidth, img.naturalHeight, img.loading,
                        url.searchParams.get('v').endsWith('-1')];
              });
            })()""" % json.dumps(ids)
            before = wait_for(lambda: js(state), lambda x: all(x) and x[-1] == 'failed',
                              "three images and one retry button")
            assert all(v[:2] == list(r[2:]) for v, r in zip(before[:3], rows))
            # Simulate external repair in the private cache. The same key now
            # resolves to a good file. Only a retry should change the URL.
            saved.replace(damaged)
            js("""(() => {
              const buttons = document.querySelectorAll('.if-gallery-card .if-art .if-placeholder');
              if (buttons.length !== 1) throw Error('Expected one retry');
              buttons[0].click();
            })()""")
            after = wait_for(lambda: js(state), lambda x: all(isinstance(a, list) for a in x),
                             "all four thumbnails after retry")
            assert all(v[:2] == list(r[2:]) for v, r in zip(after, rows))
            assert [v[3] for v in after] == [False, False, False, True]
            assert js("""(async () => {
              const imgs = [...document.querySelectorAll('.if-gallery-card .if-art img')];
              await Promise.all(imgs.map(i => i.decode()));
              return imgs.length;
            })()""") == 4
            return {"beforeRetry": before, "afterRetry": after}
    return scenario


def check(exe, seed, run):
    run.mkdir()
    clone_seed(seed, run)
    catalog = run / "catalog" / "catalog.sqlite"
    cache = run / "profile" / ".image-finder-cache"
    with closing(sqlite3.connect(catalog)) as db, db:
        rows = db.execute("SELECT id,thumbnail_key,width,height FROM files ORDER BY width").fetchall()
        assert [r[2:] for r in rows] == [(96+i, 64+i) for i in range(4)]
        assert all(re.fullmatch(r"[a-f0-9]{64}\.webp", r[1]) for r in rows)
        paths = [cache / r[1] for r in rows]
        assert len(set(paths)) == 4 and all(p.is_file() and p.resolve() == p for p in paths)
        hashes = [digest(p) for p in paths]
        db.execute("UPDATE files SET thumbnail_key=NULL, cache_evicted=1 WHERE id=?", (rows[1][0],))
        # 0 is healthy. 1 has no key. 2 has a valid key but no file.
        # 3 has a regular file that cannot decode.
        for i in (1, 2, 3):
            paths[i].rename(run / f"saved-{i}.webp")
        with paths[3].open("xb") as out:
            out.write(b"invalid")
    result = sample("tauri", exe, seed, run, scenario=exercise(rows, paths[3], run / "saved-3.webp"),
                    resume_test_profile=True, foreground_timing=True)
    result.pop("closed_ms")
    assert hashes == [digest(p) for p in paths]
    with closing(sqlite3.connect(catalog.as_uri()+"?mode=ro", uri=True)) as db:
        assert db.execute("PRAGMA quick_check").fetchall() == [("ok",)]
        assert db.execute("SELECT id,thumbnail_key,width,height FROM files WHERE cache_evicted=0 "
                          "ORDER BY width").fetchall() == rows
    return {"sha256":digest(exe), "restoredFiles":4, "intactCatalog":True, **result}


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    for key in ("baseline", "candidate", "seed", "out"):
        parser.add_argument("--"+key, type=lambda p: Path(p).resolve(), required=True)
    args = parser.parse_args()
    args.out.mkdir(parents=True, exist_ok=False)
    data = {key:check(getattr(args, key), args.seed, args.out/key) for key in ("baseline","candidate")}
    (args.out/"result.json").write_text(json.dumps(data,indent=2)+"\n", encoding="utf8")
    print(data)


if __name__ == "__main__":
    main()
