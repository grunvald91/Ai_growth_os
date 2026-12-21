"""Read-only recovery for the single interrupted Motion Lite acceptance."""
import io
import json
from datetime import datetime, timezone
from pathlib import Path
import re
import sqlite3
import sys
import tarfile

ARTIFACTS = ('run.json', 'storyboard-draft.json', 'storyboard.json', 'storyboard-quality.json',
             'visual-review.json', 'visual-decision.json', 'video.mp4', 'video.json',
             'video.png', 'video.srt', 'video.vtt')

def local_ledger(scratch):
    # Read only the single isolated SQLite test database, never host data.
    candidates = [p for p in scratch.rglob('jobs.db') if p.is_file() and not p.is_symlink()]
    if len(candidates) != 1:
        return {'begun_operations': None, 'ledger_available': False}
    try:
        with sqlite3.connect(candidates[0].as_uri() + '?mode=ro', uri=True) as db:
            count = db.execute('SELECT count(*) FROM agent_runs').fetchone()[0]
            rows = db.execute("SELECT content FROM artifacts WHERE kind = 'whiteboard_job_state'").fetchall()
        answer = {'begun_operations': count, 'ledger_available': True}
        if len(rows) == 1:
            state = json.loads(rows[0][0])
            for key in ('stage', 'error', 'retry_reason', 'failed_stage'):
                value = state.get(key)
                if isinstance(value, str) and re.fullmatch(r'[a-z0-9_]{1,80}', value):
                    answer[key] = value
        return answer
    except (sqlite3.Error, ValueError, OSError):
        return {'begun_operations': None, 'ledger_available': False}



def main():
    start = datetime(2026, 12, 21, 14, 57, 30, tzinfo=timezone.utc).timestamp()
    stop = datetime(2026, 12, 21, 15, 2, 10, tzinfo=timezone.utc).timestamp()
    roots = []
    for root in Path('/tmp').glob('whiteboard-isolated-eval-*'):
        if root.is_symlink() or not root.is_dir():
            continue
        archive = root / 'source.tar.gz'
        if archive.is_file() and not archive.is_symlink() and start <= archive.stat().st_mtime <= stop:
            roots.append(root)
    report = {'matching_directories': len(roots), 'status': 'not_recovered',
              'begun_operations': None, 'ledger_available': False}
    files = []
    if len(roots) == 1:
        root = roots[0]
        scratch = root / 'scratch'
        if scratch.is_dir() and not scratch.is_symlink():
            report.update(local_ledger(scratch))
        output = root / 'work' / 'whiteboard-eval-output'
        manifest = output / 'run.json'
        if output.is_dir() and not output.is_symlink() and manifest.is_file() and not manifest.is_symlink() and manifest.stat().st_size <= 64000:
            data = json.loads(manifest.read_text())
            if data.get('style') == 'motion_lite' and data.get('topic') == 'Почему у бутылки колы пятилепестковое дно?':
                report['status'] = 'synthetic_report_recovered'
                for filename in ARTIFACTS:
                    p = output / filename
                    if p.is_file() and not p.is_symlink() and p.stat().st_size <= 200_000_000:
                        files.append(p)
    with tarfile.open(fileobj=sys.stdout.buffer, mode='w|') as bundle:
        raw = json.dumps(report).encode()
        info = tarfile.TarInfo('server-status.json')
        info.size = len(raw)
        bundle.addfile(info, io.BytesIO(raw))
        for p in files:
            bundle.add(p, arcname=p.name, recursive=False)

if __name__ == '__main__':
    main()
