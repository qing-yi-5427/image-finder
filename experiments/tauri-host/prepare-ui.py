from pathlib import Path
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
for script in scripts:
    body = script.read_text(encoding='utf-8')
    changes += body.count("image-finder://image/")
    script.write_text(body.replace("image-finder://image/", "http://ifimage.localhost/"), encoding='utf-8')
if changes != 1:
    raise ValueError("Unexpected number of renderer image URL constructors")
