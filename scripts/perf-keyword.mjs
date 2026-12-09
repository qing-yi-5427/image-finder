// node --expose-gc scripts/perf-keyword.mjs [candidate-dist] [baseline-dist]
// Measures the catalogue API directly on a newly generated database.
import assert from 'node:assert/strict';
import { createHash } from 'node:crypto';
import { mkdtempSync, rmSync } from 'node:fs';
import { tmpdir } from 'node:os';
import path from 'node:path';
import { pathToFileURL } from 'node:url';

function seed(c) {
  c.db.transaction(() => {
    c.db.exec("INSERT INTO roots(id,path,created_at) VALUES ('r','synthetic-keyword-fixture',1)");
    const creator = c.db.prepare('INSERT INTO creators VALUES(?,?)');
    const art = c.db.prepare('INSERT INTO artworks VALUES(?,?,?,5,NULL,1)');
    const file = c.db.prepare(`INSERT INTO files(id,root_id,relative_path,bytes,mtime_ms,added_at,
      artwork_id,favorite,format) VALUES(?,'r',?,100,1,?,?,?,'png')`);
    for (let i=0;i<120;i++) creator.run('c'+i,i===0 ? '画师ＡΒΣ' : '作者'+i);
    c.db.exec("INSERT INTO tags VALUES('tag','銀河','content'); INSERT INTO tag_aliases VALUES('银线','银线','tag')");
    const alias = c.db.prepare("INSERT INTO artwork_tags VALUES(?,'tag','銀河',NULL)");
    for (let i=0;i<30000;i++) {
      const a = Math.floor(i/5), id = 'a'+a;
      if (i%5===0) {
        art.run(id, a%75===1 ? '琉璃％＿馆' : '插画'+a, 'c'+(a%120));
        if (a%61===7) alias.run(id);
      }
      const k = String(i).padStart(5,'0');
      const album = '图集'+String(i%80).padStart(2,'0');
      const relative = album + (i%57===0 ? '/ｶﾀｶﾅ-K' : '')+'/作品-'+k+'.png';
      file.run('probe-'+k,relative,i,id,+(i%17===0));
    }
  })();
}

const median = values => [...values].sort((a,b)=>a-b)[Math.floor(values.length/2)];
const time = start => performance.now()-start;
const digest = value => createHash('sha256').update(JSON.stringify(value)).digest('hex');
async function run(dist) {
  const {Catalog} = await import(pathToFileURL(path.resolve(dist,'src/core/catalog.js')));
  const dir = mkdtempSync(path.join(tmpdir(),'image-finder-keyword-bench-'));
  const c = new Catalog(dir);
  try {
    seed(c);
    const invalidate = c.db.prepare("UPDATE roots SET status=status WHERE id='r'");
    const cases = {};
    const scenarios = {
      chinese:'作品-198', author:'画师ａβς', title:'琉璃%_馆', alias:'银线', kana:'カタカナ-k',
      broad:'作品', boundary:'作品-0',
    };
    for (const [name,text] of Object.entries(scenarios)) {
      const req = {filter:{text},limit:120};
      const cold = [], warm = [], pages = [];
      let hash, total;
      c.query({filter:{text:'prime-unrelated-keyword'},limit:1});
      global.gc?.();
      const initial = process.memoryUsage().heapUsed;
      for (let i=0;i<9;i++) {
        invalidate.run();
        let start = performance.now();
        const first = c.query(req);
        cold.push(time(start));
        start = performance.now();
        const repeat = c.query(req);
        warm.push(time(start));
        start = performance.now();
        const page = c.query({...req,limit:24,offset:24,sort:'name'});
        pages.push(time(start));
        const signature = digest([first,repeat,page]);
        if (i===0) { hash=signature; total=first.total; }
        else assert.equal(signature,hash);
      }
      global.gc?.();
      const retainedHeapDelta = global.gc ? process.memoryUsage().heapUsed-initial : null;
      cases[name]={total,hash,coldMs:median(cold),warmMs:median(warm),nextPageMs:median(pages),retainedHeapDelta};
    }
    return cases;
  } finally {
    c.close();
    rmSync(dir,{recursive:true,force:true});
  }
}

const [candidate='dist',baseline] = process.argv.slice(2);
const control = baseline && await run(baseline);
const improved = await run(candidate);
if (control) for (const name of Object.keys(improved)) assert.equal(improved[name].hash,control[name].hash,name);
console.log(JSON.stringify({control,improved},null,2));
