from pathlib import Path
import re
import shutil
import sys

source = Path(sys.argv[1]).resolve() / 'dist' / 'renderer'
dest = Path(__file__).parent / 'artifacts' / 'frontend'
shutil.copytree(source, dest, dirs_exist_ok=True)
index = dest / 'index.html'
policy = index.read_text(encoding='utf-8')
for existing, revised in [("image-finder: data:", "image-finder: http://ifimage.localhost data:"), ("connect-src 'none'", "connect-src ipc: http://ipc.localhost")]:
    if policy.count(existing) != 1:
        raise ValueError("Unexpected renderer CSP")
    policy = policy.replace(existing, revised)
index.write_text(policy, encoding='utf-8')
scripts = list((dest / 'assets').glob('*.js'))
changes = 0
job_images = 0
for script in scripts:
    body = script.read_text(encoding='utf-8')
    constructor = "`image-finder://image/${"
    changes += body.count(constructor)
    body = body.replace(constructor, "`${window.imageFinderMediaBase}${")
    # jobs.list also supplies URLs built by the Node service. Translate only
    # the image element consuming the URL, keeping the shared IPC contract.
    body, hits = re.subn(r'(className:"if-job-thumb",src:)([\w$]+\.thumbnailUrl)(?=,)',
                         r'\1\2.replace("image-finder://image/",window.imageFinderMediaBase)', body)
    job_images += hits
    script.write_text(body, encoding='utf-8')
if changes != 1:
    raise ValueError("Unexpected number of renderer image URL constructors")
if job_images != 1:
    raise ValueError("Unexpected number of Pixiv job thumbnail elements")
