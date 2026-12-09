"""Compare settings on two unpacked Tauri builds using private, offline four-image profiles."""

import argparse
import json
from pathlib import Path
import statistics
import time

import psutil

from large_gallery import memory
from paired_page import page_session, wait_for
from paired_run import sample


def category_timing(port, mode, desktop, pid, run):
    with page_session(port, mode) as (js, _):
        wait_for(lambda: js("!!document.querySelector('.if-card-image-button')"), bool, "gallery")
        js("""[...document.querySelectorAll('button')].find(b =>
            (b.getAttribute('aria-label') || b.textContent).trim() === '设置').click()""")
        wait_for(lambda: js("!!document.querySelector('#settings-auto-discover-new-images:not(:disabled)')"),
                 bool, "general settings")
        time.sleep(0.7)
        result = {}
        for name, condition in (
            ("sources", """panel.querySelector('input[aria-label="代理地址"]')?.value === '127.0.0.1:9'"""),
            ("ai", """!!panel.querySelector('.if-ai-config button[type=submit]:not(:disabled)')"""),
            ("storage", """panel.querySelector('[aria-label="缩略图缓存位置"] .if-utility-path')
                ?.textContent === """ + json.dumps(str(run / "profile" / ".image-finder-cache"))),
        ):
            result[name + "_first_visit_ms"] = round(js(f"""new Promise((resolve, reject) => {{
                const panel = document.getElementById('settings-panel-{name}');
                const target = document.querySelector('button[aria-controls="settings-panel-{name}"]');
                const start = performance.now();
                const observer = new MutationObserver(() => {{
                    if (!panel.hidden && ({condition})) {{
                        observer.disconnect(); clearTimeout(timeout); resolve(performance.now() - start);
                    }}
                }});
                const timeout = setTimeout(() => {{ observer.disconnect(); reject('Category unavailable'); }}, 7500);
                observer.observe(panel, {{childList: true, subtree: true, attributes: true, characterData: true}});
                target.click();
            }})"""), 2)
        return result


def scenario(candidate):
    def inspect(port, mode, desktop, pid, run):
        root = psutil.Process(pid)
        roles, cpu = {}, {}
        with page_session(port, mode) as (js, cdp):
            wait_for(lambda: js("!!document.querySelector('.if-card-image-button')"), bool, "gallery")
            cdp("Performance.enable", {})
            js("""(() => {
                const send = window.fetch;
                window.settingsMethods = {};
                window.fetch = function(url, init) {
                    if (url === 'http://ipc.localhost/dispatch') {
                        const {method} = JSON.parse(init.body);
                        settingsMethods[method] = (settingsMethods[method] || 0) + 1;
                    }
                    return send.apply(this, arguments);
                };
            })()""")

            def tab(name):
                js(f"""document.querySelector('button[aria-controls="settings-panel-{name}"]').click()""")

            def ready(selector):
                wait_for(lambda: js(f"!!document.querySelector({json.dumps(selector)})"), bool, selector)

            def renderer_task_ms():
                metrics = cdp("Performance.getMetrics", {})["metrics"]
                return 1000 * next(metric["value"] for metric in metrics if metric["name"] == "TaskDuration")

            start_cpu = memory(root, roles, cpu)["cpu_ms"]
            start_task = renderer_task_ms()
            started = time.perf_counter()
            ready_ms = round(js("""new Promise((resolve, reject) => {
                const target = [...document.querySelectorAll('button')].find(b =>
                    (b.getAttribute('aria-label') || b.textContent).trim() === '设置');
                const start = performance.now();
                const observer = new MutationObserver(() => {
                    if (document.querySelector('#settings-auto-discover-new-images:not(:disabled)')) {
                        observer.disconnect(); clearTimeout(timeout); resolve(performance.now() - start);
                    }
                });
                const timeout = setTimeout(() => { observer.disconnect(); reject('Settings unavailable'); }, 5000);
                observer.observe(document.body, {childList: true, subtree: true, attributes: true});
                target.click();
            })"""), 2)
            # Keep the same interval from the click, including the cost of initially hidden panels.
            time.sleep(max(0, started + 10 - time.perf_counter()))
            general_cpu = memory(root, roles, cpu)["cpu_ms"] - start_cpu
            general_task = renderer_task_ms() - start_task
            general = js("settingsMethods")
            assert general.get("settings.get"), "IPC observer missed the initial settings read"
            hidden = ("network.status", "ai.status", "ai.environment", "sauce.status",
                      "cache.status", "jobs.settings", "library.list")
            if candidate:
                assert not set(hidden).intersection(general), general

            js("window.settingsMethods = {}")
            tab("sources")
            ready('input[aria-label="代理地址"]')
            js("""const field = document.querySelector('input[aria-label="代理地址"]');
                field.focus(); field.select()""")
            cdp("Input.insertText", {"text": "127.0.0.1:12345"})
            time.sleep(4.4)
            sources = js("settingsMethods")
            assert sources.get("network.status") and sources.get("sauce.status"), sources
            js("window.settingsMethods = {}")
            tab("ai")
            wait_for(lambda: js("settingsMethods['ai.status'] || 0"), bool, "AI status on visible page")
            time.sleep(3.3)
            ai = js("settingsMethods")
            if candidate:
                assert sources["network.status"] >= 2 and sources["sauce.status"] >= 2, sources
                assert ai["ai.status"] >= 2 and ai.get("ai.environment"), ai
                assert not any(method in sources for method in ("ai.status", "ai.environment")), sources
                assert "network.status" not in ai and "sauce.status" not in ai, ai
            js("window.settingsMethods = {}")
            tab("storage")
            ready('input[aria-label="缓存容量 GiB"]')
            if candidate:
                wait_for(lambda: js("settingsMethods['cache.status'] || 0"), bool, "visible storage status")
            tab("sources")
            ready('input[aria-label="代理地址"]')
            time.sleep(1.65)
            draft = js("""document.querySelector('input[aria-label="代理地址"]').value === '127.0.0.1:12345'""")
            if candidate:
                assert draft, "Unsubmitted proxy draft was lost after switching tabs"
            return {"general_ready_ms": ready_ms, "general_10s_tree_cpu_ms": round(general_cpu, 2),
                    "general_10s_renderer_task_ms": round(general_task, 2), "general": general,
                    "sources": sources, "ai": ai, "draft_preserved": draft}
    return inspect


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    for key in ("seed", "baseline", "candidate", "out"):
        parser.add_argument("--" + key, required=True, type=lambda value: Path(value).resolve())
    parser.add_argument("--pairs", type=int, default=3)
    parser.add_argument("--category-latency", action="store_true",
                        help="Measure first visits to sources, AI and storage in fresh profiles")
    args = parser.parse_args()
    args.out.mkdir(parents=True, exist_ok=False)
    rows = []
    for pair in range(args.pairs):
        order = ("baseline", "candidate") if pair % 2 == 0 else ("candidate", "baseline")
        for build in order:
            inspect = category_timing if args.category_latency else scenario(build == "candidate")
            result = sample("tauri", getattr(args, build), args.seed, args.out / f"{pair}-{build}",
                            scenario=inspect, foreground_timing=True)
            rows.append({"pair": pair, "build": build, **result})
            with (args.out / "samples.jsonl").open("a", encoding="utf-8") as output:
                print(json.dumps(rows[-1]), file=output)
            print(json.dumps(rows[-1]), flush=True)
    for build in ("baseline", "candidate"):
        print(build, {key: statistics.median(r[key] for r in rows if r["build"] == build)
                      for key in rows[0] if key.endswith("_ms") and key != "closed_ms"})


if __name__ == "__main__":
    main()
