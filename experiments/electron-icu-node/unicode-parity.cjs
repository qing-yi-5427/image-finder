// Run this same probe under the packaged Electron binary and the candidate.
const { createHash } = require("node:crypto");
const mappings = createHash("sha256");
const collators = [new Intl.Collator(), new Intl.Collator("zh-CN", { numeric: true })];
const names = ["图2", "图02", "图10", "File002", "file2", "囍", "鱚", "꟱", "s", "αΣ", "Å", "A\u030A"];
const operations = [
  s => s.normalize("NFC"), s => s.normalize("NFD"), s => s.normalize("NFKC"),
  s => s.normalize("NFKD"), s => s.toLowerCase(), s => s.toLocaleLowerCase("und"),
  s => s.toUpperCase(), s => s.trim(),
];
let scalarValues = 0;
for (let cp = 0; cp <= 0x10ffff; cp++) {
  if (cp >= 0xd800 && cp <= 0xdfff) continue;
  const text = String.fromCodePoint(cp);
  scalarValues++;
  for (let index = 0; index < operations.length; index++) {
    const result = operations[index](text);
    if (result !== text) mappings.update(JSON.stringify([cp, index, result]) + "\n");
  }
  if (cp < 0x10000 || /\p{Script=Han}/u.test(text)) names.push(text);
}
const sorted = collators.map(collator => {
  const hash = createHash("sha256");
  const ordered = names.slice().sort(collator.compare);
  for (const value of ordered) hash.update(JSON.stringify(value) + "\n");
  return hash.digest("hex");
});
console.log(JSON.stringify({ scalarValues, names: names.length, mappings: mappings.digest("hex"), sorted }));
