"""Root-only, one-shot detached acceptance runner. No auto-relaunch.
Start once with a private input bundle; fetch the atomic report separately.
"""
import io
import json
import os
from pathlib import Path
import re
import shutil
import subprocess
import sys
import tarfile
import time

FILES = {'controller.py': 64000, 'eval.py': 64000, 'source.tar.gz': 200_000_000}
ROOT = Path('/var/tmp')


def job_root(run_id):
    if not re.fullmatch(r'[0-9]{1,24}', run_id):
        raise ValueError('invalid run id')
    return ROOT / ('servgo-whiteboard-eval-' + run_id)


def start(run_id, mode):
    if mode not in ('smoke', 'live'):
        raise ValueError('invalid mode')
    root = job_root(run_id)
    try:
        root.mkdir(mode=0o700)
    except FileExistsError:
        # Even a partially uploaded bundle may not be submitted a second time.
        return 17
    with tarfile.open(fileobj=sys.stdin.buffer, mode='r|*') as bundle:
        seen = set()
        for item in bundle:
            if item.name not in FILES or item.name in seen or not item.isfile() or not (0 < item.size <= FILES[item.name]):
                raise ValueError('unexpected input')
            seen.add(item.name)
            with (root / item.name).open('xb') as out:
                shutil.copyfileobj(bundle.extractfile(item), out)
        if seen != set(FILES):
            raise ValueError('missing input')
    subprocess.run(['systemd-run', '--quiet', '--unit=servgo-wb-eval-' + run_id,
                    '--property=Type=exec', '--property=RuntimeMaxSec=3750',
                    '--property=UMask=0077', '--property=StandardOutput=null',
                    '--property=StandardError=null', sys.executable,
                    str(root / 'controller.py'), 'worker', run_id, mode],
                   check=True, timeout=30)
    return 0


def write_report(path, data):
    raw = json.dumps(data).encode()
    with tarfile.open(path, 'w') as bundle:
        info = tarfile.TarInfo('server-status.json')
        info.size = len(raw)
        bundle.addfile(info, io.BytesIO(raw))


def worker(run_id, mode):
    root = job_root(run_id)
    # Secondary exclusive marker, independent of the systemd unit lifecycle.
    with (root / 'worker-started').open('x') as marker:
        marker.write(str(time.time()))
    partial = root / 'report.tar.part'
    if mode == 'smoke':
        time.sleep(8)
        write_report(partial, {'status': 'smoke_completed', 'run_id': run_id,
                              'begun_operations': 0, 'model_calls': 0})
    else:
        try:
            with (root / 'source.tar.gz').open('rb') as src, partial.open('xb') as out:
                subprocess.run([sys.executable, str(root / 'eval.py'), str(root / 'eval')],
                               stdin=src, stdout=out, stderr=subprocess.DEVNULL,
                               timeout=3680, check=False)
            with tarfile.open(partial, 'r') as bundle:
                if 'server-status.json' not in bundle.getnames():
                    raise ValueError('missing status')
                # Verify every member is readable and the tar is complete before publishing.
                for member in bundle:
                    if not member.isfile() or member.size > 200_000_000:
                        raise ValueError('invalid report member')
                    f = bundle.extractfile(member)
                    while f.read(1024 * 1024):
                        pass
        except (OSError, ValueError, tarfile.TarError, subprocess.SubprocessError) as exc:
            # Keep the isolated source, checkpoints and ledger even on failure.
            data = {'status': 'detached_worker_error', 'error_type': type(exc).__name__,
                    'begun_operations': None, 'hard_attempt_limit': 20}
            try:
                import runpy
                ledger = runpy.run_path(str(root / 'eval.py'))['local_ledger']
                data.update(ledger(root / 'eval' / 'scratch'))
            except Exception:
                pass
            write_report(partial, data)
    os.replace(partial, root / 'report.tar')
    return 0


if __name__ == '__main__':
    os.umask(0o077)
    action, run_id, mode = sys.argv[1:]
    if action not in ('start', 'worker') or mode not in ('smoke', 'live'):
        raise ValueError('invalid action')
    sys.exit((start if action == 'start' else worker)(run_id, mode))
