// Exercise Tauri 2.12.5 event/mod.rs emit_js_script and compare DOM-facing values.
import {readFileSync} from "node:fs";
import assert from "node:assert/strict";
import {runInNewContext} from "node:vm";
const [source,base,candidate] = process.argv.slice(2);
const expected = JSON.parse(readFileSync(source,"utf8")).result;
for (const file of [base,candidate]) {
  const serialized = readFileSync(file,"utf8");
  const received=[];
  const win={listen(event,ids) {received.push({event,ids});}};
  const script="(function () { const fn = window['listen']; fn && fn({event: 'image-finder-progress', payload: "+serialized+"}, [7]) })()";
  runInNewContext(script,{window:win});
  assert.equal(received.length,1);
  assert.deepStrictEqual(JSON.parse(JSON.stringify(received[0])), {event:{event:"image-finder-progress",payload:expected.progress??null},ids:[7]});
}
