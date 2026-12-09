"""Exercise the native SauceNAO vault, restart, multipart submitter and review queue offline."""
import argparse
import hashlib
import json
from pathlib import Path
import shutil
import sqlite3

from paired_page import page_session, wait_for
from paired_run import sample


FIXTURE = "ImageFinder_Offline_Fixture_02"
MOCK_HTTP = r"""
globalThis.fetch = async (url, options) => {
  const form = options.body;
  const image = form.get('file');
  const bytes = new Uint8Array(await image.arrayBuffer());
  if (url !== 'https://saucenao.com/search.php' || options.method !== 'POST' ||
      options.redirect !== 'error' || form.get('api_key') !== 'ImageFinder_Offline_Fixture_02' ||
      form.get('output_type') !== '2' || form.get('db') !== '5' || form.get('numres') !== '10' ||
      image.name !== 'preview.jpg' || image.type !== 'image/jpeg' || bytes.byteLength > 1048576 ||
      bytes[0] !== 255 || bytes[1] !== 216) throw Error('fixture mismatch');
  return Response.json({header:{status:0,short_remaining:3,long_remaining:24}, results:[
    {header:{similarity:'93.5'},data:{pixiv_id:12345678,title:'Offline queue check',ext_urls:['https://www.pixiv.net/artworks/12345678']}}
  ]});
};
"""


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    for field in ('exe', 'seed', 'out'):
        parser.add_argument('--' + field, type=lambda value: Path(value).resolve(), required=True)
    args = parser.parse_args()
    args.out.mkdir()
    program = args.out / 'instrumented'
    program.mkdir()
    exe = program / args.exe.name
    shutil.copy2(args.exe, exe)
    shutil.copytree(args.exe.parent / 'backend', program / 'backend')
    # Substitute only the last HTTP call in the private copy. Keep the
    # original fixed-URL multipart builder, limits and JSON parser in use.
    request = program / 'backend/dist/src/core/sauce-request.js'
    request.write_text(MOCK_HTTP + request.read_text(encoding='utf-8'), encoding='utf-8')
    profile = args.out / 'run'

    def run_stage(first):
        def scenario(port, mode, _desktop, _pid, run):
            with page_session(port, mode) as (js, _cdp):
                wait_for(lambda: js("typeof window.imageFinder?.invoke === 'function'"), bool, "gallery bridge")
                def call(method, payload=None, suffix=''):
                    return js(f"window.imageFinder.invoke({json.dumps(method)},{json.dumps(payload or {})})" + suffix)
                vault = run / 'catalog/saucenao-key.dpapi'
                if first:
                    assert not call('sauce.status')['configured']
                    assert call('sauce.resume', suffix='.then(()=>false,()=>true)')
                    assert call('sauce.configure', {'apiKey': 'bad'}, '.then(()=>false,()=>true)')
                    assert call('sauce.configure', {'apiKey': 'ImageFinder_Offline_Fixture_01'}) == {'configured': True}
                    before = vault.read_bytes()
                    assert call('sauce.configure', {'apiKey': FIXTURE}) == {'configured': True}
                    assert vault.read_bytes() != before and FIXTURE.encode() not in vault.read_bytes()
                    assert call('sauce.status')['configured']
                    return {'configured': True, 'encrypted_bytes': len(vault.read_bytes())}
                assert call('sauce.status')['configured']
                with sqlite3.connect(run / 'catalog/catalog.sqlite') as db:
                    file_id, root_id = db.execute('SELECT id,root_id FROM files LIMIT 1').fetchone()
                    db.execute('UPDATE files SET artwork_id=NULL WHERE id=?', (file_id,))
                assert call('sauce.enqueue', {'rootId':root_id,'relativePath':'','recursive':True})['added'] == 1
                call('sauce.resume')
                row = wait_for(lambda: call('sauce.list', {'limit':1}), lambda rows: rows and rows[0]['status'] != 'waiting' and rows[0]['status'] != 'running', 'review row')[0]
                assert row['fileId'] == file_id and row['status'] == 'review', row
                assert row['candidates'][0]['artworkId'] == '12345678' and row['candidates'][0]['similarity'] == 93.5
                status = call('sauce.status')
                assert status['shortRemaining'] == 3 and status['longRemaining'] == 24
                call('sauce.review', {'fileId': file_id, 'action':'reject'})
                assert call('sauce.list', {'limit':1})[0]['status'] == 'rejected'
                assert call('sauce.configure', {'apiKey':''}) == {'configured':False}
                assert not vault.exists() and not call('sauce.status')['configured']
                return {'review':row['candidates'][0], 'quotas':[3,24], 'key_removed':True}
        return sample('tauri', exe, args.seed, profile, scenario=scenario, resume_test_profile=not first)

    evidence = {'host_sha256':hashlib.sha256(exe.read_bytes()).hexdigest(),
                'transport':'Synthetic fetch response in private submitter process; no external HTTP',
                'setup':run_stage(True), 'restarted':run_stage(False)}
    output = json.dumps(evidence, ensure_ascii=False, indent=2)
    (args.out/'result.json').write_text(output, encoding='utf-8')
    print(output)


if __name__ == '__main__':
    main()
