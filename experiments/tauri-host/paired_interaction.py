"""Run one browser-local clock across real gallery actions, without CDP round-trip timings."""
import statistics


def measure(js):
    return js("""(async () => {
        function observe(read, label) {
            return new Promise((resolve, reject) => {
                const observer = new MutationObserver(check);
                const timer = setTimeout(() => { stop(); reject(Error(label)); }, 8000);
                function stop() {
                    observer.disconnect();
                    document.removeEventListener('load', check, true);
                    clearTimeout(timer);
                }
                function check() {
                    const result = read();
                    if (result) { stop(); resolve(result); }
                }
                document.addEventListener('load', check, true);
                observer.observe(document.body, {childList:true, subtree:true, attributes:true, attributeFilter:['src']});
                check();
            });
        }
        const nav = [...document.querySelectorAll('button')].find(b =>
            (b.getAttribute('aria-label') || b.textContent).trim().startsWith('全部图片'));
        if (!nav) throw Error('Gallery navigation missing');
        nav.click();
        const getCards = () => [...document.querySelectorAll('.if-gallery-card[data-file-id]')];
        const result = [];
        const ids = await observe(() => {
            const cards = getCards();
            return cards.length===4 && cards.every(c=>c.querySelector('.if-art img')?.naturalWidth>0)
                && cards.map(c=>c.dataset.fileId);
        }, 'gallery readiness');
        for (let cycle=0; cycle<3; ++cycle) {
            for (const id of ids) {
                const start = performance.now();
                const detail = await window.imageFinder.invoke('files.detail', {fileId:id});
                if (detail.id !== id) throw Error('File detail mismatch');
                const detailMs = performance.now() - start;
                const button = getCards().find(c=>c.dataset.fileId===id).querySelector('.if-card-image-button');
                const triggered = performance.now();
                button.dispatchEvent(new MouseEvent('dblclick', {bubbles:true}));
                const dimensions = await observe(() => {
                    const n = document.querySelector('.if-viewer-image-area img[src*="variant=original"]');
                    return n?.src.includes(id) && n.complete && n.naturalWidth>0 && [n.naturalWidth,n.naturalHeight];
                }, 'viewer original');
                const openMs = performance.now() - triggered;
                const closing = performance.now();
                document.querySelector('.if-viewer-exit').click();
                await observe(()=>!document.querySelector('.if-viewer'), 'viewer close');
                const closeMs = performance.now() - closing;
                const rejecting = performance.now();
                const denied = await window.imageFinder.invoke('images.resolve', {fileId:id, variant:'original'}).then(()=>false,()=>true);
                if (!denied) throw Error('Unexpected native-only access');
                const deniedMs = performance.now() - rejecting;
                result.push({id,cycle,dimensions,detailMs,openMs,closeMs,deniedMs,totalMs:performance.now()-start});
            }
        }
        return result;
    })()""")


def summarize(samples):
    stages = ("detailMs", "openMs", "closeMs", "deniedMs", "totalMs")
    return {key: round(statistics.median([sample[key] for sample in samples]), 3) for key in stages}
