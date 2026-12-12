"""Synthetic receipt/voucher smoke test. No Django DB, network requests or printer."""
import hashlib
import os
from pathlib import Path
import runpy
import subprocess
import sys
import tempfile

ROOT = Path(__file__).resolve().parent
sys.path.insert(0, str(ROOT))
# Match the browser install path in build and runtime; do not change the host's cache.
os.environ.setdefault('PLAYWRIGHT_BROWSERS_PATH', '0')

if sys.platform.startswith('linux'):
    family = subprocess.check_output(
        ['fc-match', '-f', '%{family}\n', 'Noto Sans Myanmar:lang=my'], text=True
    ).strip()
    print('Myanmar font match:', family, flush=True)
    if 'Noto Sans Myanmar' not in family:
        raise RuntimeError('Noto Sans Myanmar font unavailable')

with tempfile.TemporaryDirectory(prefix='chue-render-smoke-') as work:
    previous = Path.cwd()
    try:
        os.chdir(work)
        for name in ('test_native_receipt_render.py', 'test_native_voucher_render.py'):
            print('Running:', name, flush=True)
            runpy.run_path(str(ROOT / name), run_name='__main__')
        from PIL import Image
        for kind in ('receipt', 'voucher'):
            hashes = []
            for lang in ('my', 'en'):
                file = Path(f'preview_{kind}_{lang}.png')
                with Image.open(file) as img:
                    if img.width != 384 or img.height <= 0:
                        raise RuntimeError(f'Invalid {kind}/{lang} dimensions')
                    print(f'{kind}/{lang}: {img.width}x{img.height}', flush=True)
                hashes.append(hashlib.sha256(file.read_bytes()).hexdigest())
            if hashes[0] == hashes[1]:
                raise RuntimeError(f'{kind} language previews identical')
    finally:
        os.chdir(previous)
print('PASS: native rendering runtime (synthetic data only)', flush=True)
