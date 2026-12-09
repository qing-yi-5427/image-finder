"""Compare real offline CPU inference in the Electron and Tauri windows.

Pass --runtime pointing at a complete, verified Image Finder AI home. The two
windows use private catalog clones and only an expendable copy of the runtime.
Requires the same Windows Python dependencies as paired_run.py.
"""
import argparse
import hashlib
import json
import math
import os
from pathlib import Path
import shutil
import sqlite3
import struct
import subprocess
import tempfile
import time

from paired_page import page_session, wait_for
from paired_run import clone_seed, sample


def digest(value):
    return hashlib.sha256(json.dumps(value, sort_keys=True, ensure_ascii=False).encode()).hexdigest()


def copy_runtime(source, dest):
    files = {"wd": ("model.onnx", "selected_tags.csv"), "semantic": ("image.onnx", "text.onnx", "vocab.txt")}
    python = source / "python"
    if not (python / "python.exe").is_file():
        python /= "cpython-3.12.13-windows-x86_64-none"
    if not (python / "python.exe").is_file():
        raise ValueError("Expected the managed Python runtime")
    dest.mkdir()
    shutil.copy2(source / "models-ready.json", dest)
    for kind, names in files.items():
        directory = dest / "models" / kind
        directory.mkdir(parents=True)
        for name in names:
            shutil.copy2(source / "models" / kind / name, directory)
    shutil.copytree(python, dest / "python" / python.relative_to(source / "python"),
                    ignore=shutil.ignore_patterns("__pycache__", "*.pyc"))
    (dest / ".image-finder-managed.json").write_bytes(b'{"appId":"local.imagefinder.app","schema":1}\n')


def invoke(js, method, payload=None):
    return js(f"window.imageFinder.invoke({json.dumps(method)}, {json.dumps(payload or {})})")


def wait_ui(js, expression, stage, timeout=15):
    return wait_for(lambda: js(expression), bool, stage, timeout=timeout)


def gallery(js):
    js("""[...document.querySelectorAll('button')].find(b =>
        (b.getAttribute('aria-label') || b.textContent).trim().startsWith('全部图片')).click()""")
    wait_ui(js, "document.querySelectorAll('.if-gallery-card[data-file-id]').length === 4", "gallery")


def exercise_models(port, mode, _desktop, _pid, run):
    with page_session(port, mode) as (js, cdp):
        wait_ui(js, "typeof window.imageFinder?.invoke === 'function'", "bridge")
        status = invoke(js, "ai.status")
        private_home = run.parent / ".image-finder-ai"
        assert Path(status["home"]).resolve() == private_home and Path(status["python"]).resolve().is_relative_to(private_home)
        assert status["config"]["provider"] == "cpu" and all(m["ready"] for m in status["models"])
        roots = invoke(js, "library.list")
        assert [Path(r["path"]).resolve() for r in roots] == [run.parent / "seed" / "images"]
        invoke(js, "library.scan", {"rootId": roots[0]["id"]})
        gallery(js)
        for kind in ("wd", "semantic"):
            js("document.querySelector('[aria-label=\"本地 AI 分析\"]').click()")
            index = 0 if kind == "wd" else 1
            wait_ui(js, "document.querySelectorAll('input[name=ai-kind]').length === 2", "AI task dialog")
            js(f"document.querySelectorAll('input[name=ai-kind]')[{index}].click()")
            js("[...document.querySelectorAll('[role=dialog] button')].find(b => b.textContent === '添加到队列').click()")
            wait_ui(js, "!document.querySelector('input[name=ai-kind]')", "queue added")
        queues = invoke(js, "ai.progress")["queues"]
        assert all(q["paused"] and q["counts"]["waiting"] == 4 for q in queues)
        js("document.querySelector('[aria-label=\"查看后台任务\"]').click()")
        seconds = {}
        for kind in ("wd", "semantic"):
            selector = f".if-task-card-{kind} .if-task-primary-action button"
            wait_ui(js, f"document.querySelector('{selector}')?.textContent === '继续原队列' && "
                        f"!document.querySelector('{selector}').disabled", "resume task button")
            start = time.monotonic()
            js(f"document.querySelector('{selector}').click()")
            while time.monotonic() - start < 210:
                state = next(q for q in invoke(js, "ai.progress")["queues"] if q["kind"] == kind)
                if state["counts"]["failed"] or state["blockingError"]:
                    raise RuntimeError(f"{mode}/{kind}: {state['lastError'] or state['blockingError']}")
                if state["counts"]["done"] == 4:
                    break
                time.sleep(0.25)
            else:
                raise TimeoutError(f"{mode}/{kind} inference")
            seconds[kind] = round(time.monotonic() - start, 2)
            print(f"{mode} {kind}: 4 CPU tasks in {seconds[kind]} s", flush=True)
        gallery(js)
        js("document.querySelector('[aria-label=\"切换关键词或语义搜索\"]').click()")
        wait_ui(js, "document.querySelector('.if-semantic-banner') !== null", "semantic mode")
        js("document.querySelector('[aria-label=\"全局搜索\"]').focus()")
        query = "红色背景"
        cdp("Input.insertText", {"text": query})
        start = time.monotonic()
        for action in ("keyDown", "keyUp"):
            cdp("Input.dispatchKeyEvent", {"type": action, "key": "Enter", "code": "Enter", "windowsVirtualKeyCode": 13})
        wait_ui(js, "document.querySelector('.if-semantic-banner')?.textContent.includes('已索引 4 · 未索引 0')",
                "rendered Chinese semantic query", timeout=120)
        seconds["firstTextSearch"] = round(time.monotonic() - start, 2)
        ui_order = js("[...document.querySelectorAll('.if-gallery-card[data-file-id]')].map(c=>c.dataset.fileId)")
        request = {"semantic": {"query": query}}
        rows = invoke(js, "files.query", request)
        assert rows["semantic"]["indexed"] == rows["total"] == len(ui_order) == 4
        assert [r["id"] for r in rows["items"]] == ui_order
        second_page = invoke(js, "files.query", dict(request, offset=2, limit=2))
        assert [r["id"] for r in second_page["items"]] == ui_order[2:]
        tags = []
        ranking = []
        for item in rows["items"]:
            result = invoke(js, "ai.candidates", {"fileId": item["id"]})
            assert result["job"]["status"] == "done" and result["candidates"]
            assert all(0 <= tag["score"] <= 1 for tag in result["candidates"])
            tags.append([item["relativePath"], [{k: v for k, v in tag.items() if k != "tagId"}
                                                for tag in result["candidates"]]])
            ranking.append([item["relativePath"], item["semanticScore"]])
        scores = [score for _, score in ranking]
        assert all(math.isfinite(s) for s in scores) and scores == sorted(scores, reverse=True) and len(set(scores)) > 1
        return {"ranking": ranking, "tags": tags, "candidateCount": sum(len(t) for _, t in tags),
                "seconds": seconds, "rankedImages": len(ranking)}


def verify_saved(run):
    db = sqlite3.connect((run / "catalog" / "catalog.sqlite").as_uri() + "?mode=ro", uri=True)
    try:
        executions = db.execute("select kind,providers,count(*) from ai_runs group by kind,providers order by kind").fetchall()
        assert [(kind, json.loads(providers), n) for kind, providers, n in executions] == [
            ("semantic", ["CPUExecutionProvider"], 4), ("wd", ["CPUExecutionProvider"], 4)]
        rows = db.execute("select f.relative_path,v.dimension,v.vector from ai_vectors v join files f on f.id=v.file_id "
                          "order by f.relative_path").fetchall()
        assert len(rows) == 4
        for _, dimension, data in rows:
            assert dimension == 512 and len(data) == 2048
            assert abs(math.sqrt(sum(x*x for x in struct.unpack("<512f", data))) - 1) < 1e-5
        candidates = db.execute("select f.relative_path,c.tag,c.category,c.score from ai_candidates c "
                                "join files f on f.id=c.file_id order by f.relative_path,c.tag").fetchall()
        assert len(candidates) >= 4
        return {"vectors": digest([(file, hashlib.sha256(data).hexdigest()) for file, _, data in rows]),
                "storedCandidates": digest(candidates), "storedCandidateCount": len(candidates)}
    finally:
        db.close()


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    for key in ("electron", "tauri", "runtime"):
        parser.add_argument("--" + key, required=True, type=lambda v: Path(v).resolve())
    args = parser.parse_args()
    with tempfile.TemporaryDirectory(prefix="image-finder-inference-") as tmp:
        root = Path(tmp).resolve()
        seed = root / "seed"
        home = root / ".image-finder-ai"
        node = args.tauri.parent / "backend" / "node.exe"
        generator = Path(__file__).resolve().parents[1] / "windows-shared-runtime" / "seed.mjs"
        subprocess.run([node, generator, seed], check=True, capture_output=True)
        copy_runtime(args.runtime, home)
        print("Private model runtime and four-image fixture ready", flush=True)
        os.environ.update(PYTHONDONTWRITEBYTECODE="1", PYTHONNOUSERSITE="1", HF_HUB_OFFLINE="1",
                          TRANSFORMERS_OFFLINE="1", HF_HOME=str(root / "hf"), CUDA_VISIBLE_DEVICES="-1")
        results = {}
        for mode in ("electron", "tauri"):
            run = root / mode
            run.mkdir()
            clone_seed(seed, run)
            (run / "profile" / "ai-location.json").write_text(json.dumps({"schema": 1, "directory": str(home)}))
            result = sample(mode, getattr(args, mode), seed, run, scenario=exercise_models,
                            managed_ai=True, resume_test_profile=True)
            result.update(verify_saved(run))
            results[mode] = result
        for mode in results:
            result = results[mode]
            result["ranking"] = digest(result["ranking"])
            result["tags"] = digest(result["tags"])
        for key in ("ranking", "tags", "candidateCount", "rankedImages", "vectors", "storedCandidates", "storedCandidateCount"):
            if results["electron"][key] != results["tauri"][key]:
                raise AssertionError(f"Electron/Tauri {key} differed")
        print(json.dumps(results, indent=2))


if __name__ == "__main__":
    main()
