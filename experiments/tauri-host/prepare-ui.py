from pathlib import Path
import re
import shutil
from tempfile import TemporaryDirectory

host = Path(__file__).resolve().parent
source = host.parents[1] / 'dist' / 'renderer'
artifacts = host / 'artifacts'
dest = artifacts / 'frontend'
if not (source / 'index.html').is_file():
    raise SystemExit("Run npm run build at the repository root before packaging the renderer.")
if dest.resolve() != dest:
    raise ValueError("Unexpected frontend output path")
artifacts.mkdir(exist_ok=True)


def transform(dest):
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

# Replace the complete Vite build so content-hashed assets from older runs cannot ship.
with TemporaryDirectory(dir=artifacts) as tmp:
    prepared = Path(tmp) / 'frontend'
    shutil.copytree(source, prepared)
    transform(prepared)
    previous = Path(tmp) / 'previous'
    if dest.exists():
        dest.rename(previous)
    try:
        prepared.rename(dest)
    except OSError:
        if previous.exists():
            previous.rename(dest)
        raise
