"""Exercise deep-gallery favorite/undo correctness in an extracted Windows Tauri app.

python favorite_snapshot_check.py --exe APP.exe --seed PRIVATE_FOUR_IMAGE_SEED --out NEW_DIR --expect baseline
Repeat with --expect optimized and the candidate. The poll case observes two
normal refresh intervals after each write, then commits an independent change.
"""
import argparse
import hashlib
import json
import shutil
import sqlite3
from pathlib import Path

from deep_favorite_check import BOOTSTRAP
from paired_page import page_session, wait_for
from paired_run import clone_seed, sample


HEAD = "probe-29995"
MIDDLE = "probe-29695"
RENAME = "中段改名-🐟.png"
DEPTH = 1200
CASES = ("eligible", "external_before", "external_after", "mixed", "filter", "stack", "navigate",
         "late_page", "late_navigation", "late_stats", "late_stats_append", "external_undo", "poll")

# A one-shot gate holds an original request or its actual reply. Responses
# are read through a clone, leaving the original body available to the app.
TRACE = r"""(() => {
  const send = window.fetch.bind(window);
  const p = window.probe = {events:[], phase:'prepare', gates:{}, held:{}};
  p.hold = async (name) => {
    if (!p.gates[name]) return;
    delete p.gates[name];
    await new Promise(r => p.held[name] = r);
    delete p.held[name];
  };
  window.fetch = async (url, init) => {
    if (String(url) !== 'http://ipc.localhost/dispatch' || !init?.body) return send(url, init);
    const {method, payload:q} = JSON.parse(typeof init.body === 'string' ? init.body : new TextDecoder().decode(init.body));
    if (!['files.query','organization.apply','organization.undo'].includes(method)
        && !(method === 'system.stats' && q?.favoriteSnapshot)) return send(url, init);
    const e = {method,phase:p.phase};
    if (method === 'files.query') {
      Object.assign(e, {offset:q.offset ?? 0, filter:q.filter?.favorite === true, stack:!!q.stackArtworks});
    }
    p.events.push(e);
    if (method === 'organization.apply') await p.hold('before');
    const reply = await send(url, init);
    const body = await reply.clone().text();
    const data = body ? JSON.parse(body) : null; // Older hosts return null for undo.
    if (method === 'files.query') {
      Object.assign(e, {rows:data.items.length, total:data.total, revision:data.revision ?? null});
      const middle = data.items.find(i=>i.id === 'probe-29695');
      if (middle) e.middle = middle.relativePath;
      if (e.offset===1200 && !e.filter) await p.hold('next');
      if (e.offset===0 && e.filter) await p.hold('filtered');
    } else if (method === 'system.stats') {
      if (!data.favoriteRevision) throw Error('No favorite revision in system.stats');
      await p.hold('stats');
    } else {
      e.snapshot = !!q.favoriteSnapshot;
      e.patch = data?.favoritePatch ? {fileId:data.favoritePatch.fileId, favorite:data.favoritePatch.favorite,
        changesRevision:data.favoritePatch.before !== data.favoritePatch.after} : null;
    }
    if (method === 'organization.apply') await p.hold('after');
    return reply;
  };
  p.frames = () => new Promise(r=>requestAnimationFrame(()=>requestAnimationFrame(r)));
  p.button = id=>deep.grid()?.querySelector('[data-file-id="'+id+'"] .if-card-favorite');
  p.seek = async id => {
    const scroll = deep.scroll(), target = Number(id.slice(6)); let lo=0, hi=scroll.scrollHeight-scroll.clientHeight;
    for (let i=0; i<22; ++i) {
      const node = deep.grid().querySelector('[data-file-id="'+id+'"] .if-card-image-button');
      if (node) return node.getAttribute('aria-label');
      const first = deep.grid().querySelector('[data-file-id]')?.dataset.fileId;
      if (!first?.startsWith('probe-')) throw Error('Unexpected first visible card '+first);
      if (Number(first.slice(6)) > target) lo = scroll.scrollTop; else hi = scroll.scrollTop;
      scroll.scrollTop = Math.round((lo+hi)/2);
      await p.frames();
    }
    throw Error('Middle card did not render');
  };
  return true;
})()"""


def seed_fixture(seed, template):
    template.mkdir()
    clone_seed(seed, template)
    with sqlite3.connect(template / "catalog/catalog.sqlite") as db:
        source = db.execute("SELECT root_id,thumbnail_key,bytes,mtime_ms,width,height,format,feature_version "
                            "FROM files ORDER BY id").fetchall()
        assert len(source) == 4 and all(row[1] for row in source)
        db.executemany("""INSERT INTO files(root_id,thumbnail_key,bytes,mtime_ms,width,height,format,feature_version,
            id,relative_path,added_at,favorite) VALUES(?,?,?,?,?,?,?,?,?,?,?,?)""", (
            (*source[i % 4], f"probe-{i}", f"图集/作品-{i}.png", 1_900_000_000_000+i, int(i % 7 == 0))
            for i in range(28200, 29996)))
        db.execute("UPDATE files SET favorite=0 WHERE id=?", (HEAD,))
        db.execute("""UPDATE files SET artwork_id=(SELECT artwork_id FROM files WHERE artwork_id IS NOT NULL LIMIT 1)
                      WHERE id IN ('probe-29991','probe-29992')""")
        total, groups = db.execute("SELECT count(*),count(DISTINCT coalesce(artwork_id,id)) FROM files").fetchone()
        assert total == 1800 and groups < total


def click(js, cdp, element):
    x, y = js(f"""(() => {{const b=({element}), r=b.getBoundingClientRect();
        const x=r.x+r.width/2, y=r.y+r.height/2;
        if (!b.contains(document.elementFromPoint(x,y))) throw Error('Occluded button: '+b.outerHTML);
        return [x,y];}})()""")
    for kind, buttons in (("mousePressed", 1), ("mouseReleased", 0)):
        cdp("Input.dispatchMouseEvent", {"type":kind, "x":x, "y":y, "button":"left", "buttons":buttons, "clickCount":1})


def verify(case, optimized):
    def scenario(port, mode, _desktop, _pid, run):
        with page_session(port, mode) as (js, cdp), sqlite3.connect(run/"catalog/catalog.sqlite") as db:
            def until(expr, stage):
                return wait_for(lambda: js(expr), bool, stage)

            def phase(name):
                js(f"probe.phase={json.dumps(name)}")

            def observe_idle(action):
                # At 1.5 seconds per reconciliation, 3.25 seconds spans at least two.
                # Check the window is visible and progress is actually being delivered.
                phase("idle_" + action)
                ticks = js("""new Promise(resolve => {
                    let count = 0;
                    const off = imageFinder.onProgress(() => ++count);
                    const visible = !document.hidden;
                    setTimeout(() => {
                        off();
                        resolve(visible && !document.hidden ? count : 0);
                    }, 3250);
                })""")
                assert ticks >= 2, ("inactive gallery", ticks)
                idle[action] = {"progressEvents": ticks}

            def more(depth):
                js(f"deep.more({depth})")
                until("!!deep.favorite() && deep.scroll().scrollTop===0", "first visible heart")

            def rename():
                assert db.execute("UPDATE files SET relative_path=? WHERE id=?", ("图集/"+RENAME,MIDDLE)).rowcount == 1
                db.commit()

            def nav_favorites(pending=False):
                click(js, cdp, "document.querySelector('.if-nav-item[aria-label=收藏]')")
                until("!!document.querySelector('.if-nav-item.active[aria-label=收藏]')", "favorites location")
                if not pending:
                    until(f"+deep.grid()?.dataset.total==={fav_count()}", "filtered result count")

            def arm(name):
                js(f"probe.gates.{name}=true")

            def held(name):
                until(f"!!probe.held.{name}", "waiting for " + name + " gate")

            def release(name):
                js(f"probe.held.{name}();true")
                until(f"!probe.held.{name}", "released " + name + " gate")

            def fav_count():
                return db.execute("SELECT count(*) FROM files WHERE favorite=1").fetchone()[0]

            def check_first_cards(filtered):
                cards = js("""[...deep.grid().querySelectorAll('[data-file-id]')].map(card=>[
                  card.dataset.fileId, card.querySelector('.if-card-favorite').classList.contains('active')
                ])""")
                assert cards
                rows = db.execute("""SELECT id, favorite, coalesce(artwork_id,id) FROM files
                    WHERE missing=0 AND (?=0 OR favorite=1) ORDER BY added_at DESC,id""", (int(filtered),))
                expected_cards, displayed_groups = [], set()
                for file_id, favorite, group in rows:
                    if case == "stack" and group in displayed_groups:
                        continue
                    displayed_groups.add(group)
                    expected_cards.append([file_id, bool(favorite)])
                    if len(expected_cards) == len(cards):
                        break
                assert cards == expected_cards, (case, cards, expected_cards)
                return len(cards)

            cdp("Emulation.setDeviceMetricsOverride", {"width":1184,"height":761,"deviceScaleFactor":1,"mobile":False})
            until("document.querySelector('.if-virtual-canvas')?.dataset.total==='1800'", "initial private gallery")
            js(BOOTSTRAP)
            js(TRACE)
            groups = db.execute("SELECT count(DISTINCT coalesce(artwork_id,id)) FROM files").fetchone()[0]
            if case == "filter":
                nav_favorites()
            elif case == "stack":
                click(js, cdp, "document.querySelector('[aria-label=图库显示选项]')")
                js("document.querySelector('input[aria-label=同一投稿叠放]').click();true")
                until(f"+deep.grid()?.dataset.total==={groups}", "grouped catalog")
                click(js, cdp, "document.querySelector('[aria-label=图库显示选项]')")
            if case == "mixed":
                more(600)
                rename()
            if case != "filter":
                more(DEPTH)
            js("probe.frames()")
            target = js("deep.grid().querySelector('[data-file-id]').dataset.fileId")
            assert target == HEAD or case == "filter"
            target_js = json.dumps(target)
            initial = int(case == "filter")
            assert db.execute("SELECT favorite FROM files WHERE id=?", (target,)).fetchone() == (initial,)
            expected = 1-initial
            before = fav_count()
            shape = js("deep.snap()")
            check_first_cards(case == "filter")
            assert shape["loaded"] == (120 if case == "filter" else DEPTH)
            if case in ("external_before","external_after","navigate"):
                arm("before" if case == "external_before" else "after")
            if case in ("late_page", "late_navigation"):
                arm("next")
                js("document.querySelector('.if-gallery-end button').click();true")
                held("next")
            if case in ("late_stats", "late_stats_append"):
                arm("stats")
            phase("apply")
            click(js, cdp, f"probe.button({target_js})")
            if case in ("external_before","external_after","navigate"):
                gate = "before" if case == "external_before" else "after"
                held(gate)
                if case == "navigate":
                    nav_favorites()
                else:
                    rename()
                release(gate)
            if case in ("late_stats", "late_stats_append"):
                held("stats")
                assert db.execute("SELECT favorite FROM files WHERE id=?", (target,)).fetchone() == (1,)
                until("deep.favorite()?.classList.contains('active')", "committed heart before metadata reply")
                assert not js("!!deep.undo()")
                assert js("!!probe.held.stats")
                if case == "late_stats":
                    arm("filtered")
                    nav_favorites(pending=True)
                    held("filtered")
                else:
                    arm("next")
                    js("document.querySelector('.if-gallery-end button').click();true")
                    held("next")
                release("stats")
            until("!!deep.undo()", "favorite committed and completion toast displayed")
            if case == "late_stats":
                filtered = js("probe.events.filter(e=>e.filter)")
                assert len(filtered) == 1, ("new favorites query was superseded", filtered)
                assert js("!!probe.held.filtered")
                phase("display")
                release("filtered")
                until(f"+deep.grid()?.dataset.total==={fav_count()}", "original favorites result displayed")
            if case == "late_stats_append":
                until("deep.favorite()?.classList.contains('active')", "updated heart before new page")
                reads = js("probe.events.filter(e=>e.phase==='apply' && e.method==='files.query')")
                assert [(e["offset"], e["rows"]) for e in reads] == [(DEPTH, 120)], reads
                assert js("!!probe.held.next")
                phase("display")
                release("next")
                until(f"+deep.grid()?.dataset.loaded==={DEPTH+120}", "appended page displayed")
            if case in ("late_page", "late_navigation"):
                if case == "late_navigation":
                    nav_favorites()
                state = js("deep.snap()")
                release("next")
                js("probe.frames()")
                observed = js("deep.snap()")
                assert all(observed[k] == state[k] for k in ("total", "loaded", "seen", "selected"))
            assert db.execute("SELECT favorite FROM files WHERE id=?", (target,)).fetchone() == (expected,)
            assert fav_count() == before + (1 if expected else -1)

            filtered_after_edit = case in ("filter", "navigate", "late_stats", "late_navigation")
            if case == "filter":
                until(f"+deep.grid().dataset.total==={fav_count()} && !probe.button({target_js})", "removed favorite disappeared")
            else:
                until(f"probe.button({target_js})?.classList.contains('active')", "heart reflects committed edit")
                if filtered_after_edit:
                    assert js("document.querySelector('.if-nav-item.active').getAttribute('aria-label')") == "收藏"
                    assert int(js("deep.grid().dataset.total")) == fav_count()
                else:
                    after = js("deep.snap()")
                    assert all(after[k] == shape[k] for k in ("total","top","seen","selected"))
                    assert after["loaded"] == shape["loaded"] + (120 if case == "late_stats_append" else 0)
            checked = check_first_cards(filtered_after_edit)
            after_edit = js("deep.snap()")
            label = None
            idle = {}
            if case == "poll":
                observe_idle("apply")
                check_first_cards(False)
            if case in ("mixed","external_before","external_after"):
                phase("scroll_check")
                label = js(f"probe.seek({json.dumps(MIDDLE)})")
                assert label == "选择 "+RENAME, (case,label)
            if case in ("eligible","filter","stack","external_undo","poll"):
                phase("undo")
                if case == "external_undo":
                    rename()
                click(js, cdp, "deep.undo()")
                until("document.querySelector('.if-toast')?.textContent.includes('已撤销整理操作')", "undo completed")
                assert db.execute("SELECT favorite FROM files WHERE id=?", (target,)).fetchone() == (initial,)
                assert fav_count() == before
                until(f"probe.button({target_js})?.classList.contains('active') === {json.dumps(bool(initial))}", "restored heart")
                js("probe.frames()")
                restored = js("deep.snap()")
                assert all(restored[k] == shape[k] for k in ("total","loaded","top","seen","selected")), (shape, restored)
                check_first_cards(case == "filter")
                if case == "external_undo":
                    phase("scroll_check")
                    label = js(f"probe.seek({json.dumps(MIDDLE)})")
                    assert label == "选择 "+RENAME, (case,label)
                if case == "poll":
                    observe_idle("undo")
                    check_first_cards(False)
                    phase("external")
                    assert db.execute("UPDATE files SET relative_path=?, favorite=1 WHERE id=?",
                                      ("图集/外部更新.png", HEAD)).rowcount == 1
                    db.commit()
                    until("""deep.favorite()?.classList.contains('active') &&
                        deep.card().querySelector('.if-card-image-button').getAttribute('aria-label') === '选择 外部更新.png'""",
                          "automatic refresh after external rename and favorite")
                    assert js("deep.snap().loaded") == DEPTH
                    check_first_cards(False)
            events = js("probe.events")
            pages = [e for e in events if e["method"] == "files.query"]
            revisions = {e["revision"] for e in pages if e["phase"] == "prepare" and e.get("revision")}
            if optimized and case == "mixed":
                assert len(revisions) >= 2, revisions
            result = {}
            for action in ("apply","undo"):
                writes = [e for e in events if e["method"] == "organization."+action]
                if not writes:
                    continue
                assert len(writes) == 1
                calls = [e for e in pages if e["phase"] == action]
                pairs = [[e["offset"],e["rows"]] for e in calls]
                if optimized and (case in ("eligible", "poll") or (case == "external_undo" and action == "apply")):
                    assert not calls, pairs
                    assert writes[0]["patch"] == {"fileId":target,"favorite":action=="apply","changesRevision":True}
                elif case in ("eligible","mixed","external_before","external_after","stack","late_page","late_navigation","external_undo","poll"):
                    assert all([o,n] in pairs for o,n in ((0,500),(500,500),(1000,200))), (case,pairs)
                if case in ("mixed","external_before","external_after") or (case == "external_undo" and action == "undo"):
                    assert any(e.get("middle") == "图集/"+RENAME for e in calls)
                if case in ("filter","navigate","late_stats","late_navigation"):
                    assert any(e["filter"] for e in calls)
                if case == "stack":
                    assert all(e["stack"] for e in calls)
                result[action] = dict(pages=pairs,snapshot=writes[0]["snapshot"],patch=writes[0]["patch"])
            if case == "poll":
                for action, sample in idle.items():
                    sample["pages"] = [[p["offset"], p["rows"]] for p in pages if p["phase"] == "idle_" + action]
                external = [[p["offset"], p["rows"]] for p in pages if p["phase"] == "external"]
                assert [0, 120] in external, external
                if optimized:
                    assert not any(sample["pages"] for sample in idle.values()), (idle, external)
                result["reconciliation"] = dict(windowMs=3250, idle=idle, externalPages=external,
                                                externalName="外部更新.png", externalFavorite=True)
            return dict(case=case,actions=result,initialRows=shape["loaded"],initialTotal=shape["total"],
                        rowsAfterEdit=after_edit["loaded"],totalAfterEdit=after_edit["total"],
                        heartBeforeStatsAndToast=True if case in ("late_stats", "late_stats_append") else None,
                        renderedCardsChecked=checked,distinctSetupRevisions=len(revisions),middleLabel=label)
    return scenario


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    for key in ("exe","seed","out"):
        parser.add_argument("--"+key,required=True,type=lambda s:Path(s).resolve())
    parser.add_argument("--expect",required=True,choices=("baseline","optimized"))
    parser.add_argument("--cases",nargs="+",choices=CASES,default=CASES)
    args = parser.parse_args()
    args.out.mkdir()
    template = args.out/"template"
    seed_fixture(args.seed,template)
    evidence = dict(hostSha256=hashlib.sha256(args.exe.read_bytes()).hexdigest(),expect=args.expect,results=[])
    for case in args.cases:
        if case in ("late_stats", "late_stats_append") and args.expect == "baseline":
            continue  # Only the optimized client requests the post-write revision.
        directory = args.out/case
        shutil.copytree(template,directory)
        result = sample("tauri",args.exe,args.seed,directory,scenario=verify(case,args.expect=="optimized"),
                        resume_test_profile=True,foreground_timing=True)
        result.pop("closed_ms")
        evidence["results"].append(result)
        (args.out/"result.json").write_text(json.dumps(evidence,ensure_ascii=False,indent=2)+"\n",encoding="utf8")
        print(case,result["actions"],flush=True)


if __name__=="__main__":
    main()
