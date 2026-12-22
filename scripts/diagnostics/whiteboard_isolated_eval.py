"""One isolated synthetic evaluation; credentials never leave the server."""
import json
import os
from pathlib import Path
import re
import shutil
import sqlite3
import subprocess
import sys
import tarfile
import tempfile
import uuid

WORKER = 'ai-growth-os-worker-1'
ARTIFACTS = ('run.json', 'storyboard-draft.json', 'storyboard.json', 'storyboard-quality.json',
             'visual-review.json', 'visual-decision.json', 'video.mp4', 'video.json',
             'video.png', 'video.srt', 'video.vtt')


# Extra test-only hard stop on begun operations, including refundable errors.
# Production source is unmodified; no more than one synthetic job runs.
CAP_PLUGIN = """
from sqlalchemy import func, select
from app.content.whiteboard.jobs import CallLedger
from app.content.whiteboard.runtime import ReadinessError
from app.models.domain import AgentRun

original_begin = CallLedger.begin

def capped_begin(self, stage, *, minimum_remaining=1, check_only=False, **kwargs):
    with self.session_factory() as db:
        begun = db.scalar(select(func.count()).select_from(AgentRun).where(
            AgentRun.task_id == self.task_id))
    if begun + minimum_remaining > 20:
        raise ReadinessError('call_limit')
    return original_begin(self, stage, minimum_remaining=minimum_remaining,
                          check_only=check_only, **kwargs)

def pytest_configure(config):
    CallLedger.begin = capped_begin
"""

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


def capture(args):
    return subprocess.run(args, check=True, stdout=subprocess.PIPE,
                          stderr=subprocess.DEVNULL, timeout=30).stdout


def execute(root):
    source, work, scratch = (root / p for p in ('source', 'work', 'scratch'))
    for path in (source, work, scratch):
        path.mkdir(mode=0o700)
    (scratch / 'eval_attempt_cap.py').write_text(CAP_PLUGIN)
    # Input is a git archive of the exact CI-tested commit, created by the workflow.
    archive = root / 'source.tar.gz'
    with archive.open('wb') as out:
        shutil.copyfileobj(sys.stdin.buffer, out)
    subprocess.run(['tar', '-xzf', str(archive), '-C', str(source)], check=True,
                   stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, timeout=60)
    # Change only the isolated test configuration; the CI-tested app tree
    # remains byte-for-byte unchanged.
    test_file = source / 'tests/test_whiteboard_live_acceptance.py'
    code = test_file.read_text()
    old_proxy = "'whiteboard_proxy_url': None"
    old_image = "image='gemini-3.1-flash-image'"
    if code.count(old_proxy) != 1 or code.count(old_image) != 1:
        raise ValueError('Unexpected pinned test configuration')
    code = code.replace(old_proxy, "'whiteboard_proxy_url': os.environ['WHITEBOARD_EVAL_PROXY']")
    code = code.replace(old_image, "image='gpt-image-2.6'")
    compile(code, str(test_file), 'exec')
    test_file.write_text(code)
    output = work / 'whiteboard-eval-output'
    name = 'whiteboard-isolated-eval-' + uuid.uuid4().hex
    report = {'status': 'not_started', 'semantic_acceptance': 'manual_review_required'}
    rc = 1
    try:
        # The existing container only reads the two selected settings. stdout
        # is captured on the host, never sent through SSH or written to disk.
        raw = capture(['docker', 'exec', WORKER, 'python', '-c',
            'import json; from app.core.config import get_settings; s=get_settings(); '
            'print(json.dumps([s.xai_api_key,s.openrouter_api_key,s.whiteboard_proxy_url]))'])
        keys = json.loads(raw)
        if not isinstance(keys, list) or len(keys) != 3 or not all(isinstance(k, str) and k for k in keys):
            report['status'] = 'server_credentials_missing'
        else:
            image = capture(['docker', 'inspect', '--format', '{{.Image}}', WORKER]).decode().strip()
            if not re.fullmatch(r'sha256:[a-f0-9]{64}', image):
                raise ValueError('Unexpected image identity')
            env = dict(os.environ, WHITEBOARD_EVAL_CLAUDEHUB_KEY=keys[0],
                       WHITEBOARD_EVAL_OPENROUTER_KEY=keys[1], WHITEBOARD_EVAL_PROXY=keys[2])
            del keys, raw
            # Deliberately do not use --env-file from production, production
            # volumes, the service network, Docker socket or the production DB.
            # Only isolated source/read-only + temporary scratch and outputs.
            cmd = ['docker', 'run', '--rm', '--name', name, '--read-only',
                   '--cap-drop=ALL', '--security-opt=no-new-privileges', '--pids-limit=256',
                   '--memory=2g', '--cpus=0.5', '--network=bridge',
                   '--mount', f'type=bind,src={source},dst=/eval,readonly',
                   '--mount', f'type=bind,src={work},dst=/work',
                   '--mount', f'type=bind,src={scratch},dst=/tmp',
                   '--workdir', '/work', '--env', 'PYTHONPATH=/tmp:/eval',
                   '--env', 'PYTHONDONTWRITEBYTECODE=1',
                   '--env', 'DATABASE_URL=sqlite+pysqlite:////tmp/isolated.db',
                   '--env', 'PRODUCTS_ROOT=/tmp/products',
                   '--env', 'WHITEBOARD_EVAL_LIVE=1',
                   '--env', 'WHITEBOARD_EVAL_STYLE=motion_lite',
                   '--env', 'WHITEBOARD_EVAL_CLAUDEHUB_KEY',
                   '--env', 'WHITEBOARD_EVAL_OPENROUTER_KEY', '--env', 'WHITEBOARD_EVAL_PROXY',
                   '--entrypoint', 'python', image, '-m', 'pytest', '-q',
                   '-p', 'eval_attempt_cap', '-p', 'no:cacheprovider', '--basetemp=/tmp/eval-test',
                   '/eval/tests/test_whiteboard_live_acceptance.py']
            report['status'] = 'test_invoked'
            rc = subprocess.run(cmd, env=env, stdout=subprocess.DEVNULL,
                                stderr=subprocess.DEVNULL, timeout=3600).returncode
            report['status'] = 'test_completed' if rc == 0 else 'test_failed'
            report['test_exit_code'] = rc
    except (OSError, ValueError, subprocess.SubprocessError) as exc:
        report.update(status='execution_error', error_type=type(exc).__name__)
    finally:
        # Exact unique name; no service or other test container is affected.
        subprocess.run(['docker', 'rm', '-f', name], stdout=subprocess.DEVNULL,
                       stderr=subprocess.DEVNULL, timeout=30)
    # No raw stderr, env, DB, checkpoint trace, or external credentials in the
    # returned archive. Only known synthetic artifacts and a status report.
    report.update(local_ledger(scratch))
    report['hard_attempt_limit'] = 20
    report['image_model'] = 'gpt-image-2.6'
    report['speech_route'] = 'configured_proxy'
    report_path = root / 'server-status.json'
    report_path.write_text(json.dumps(report, ensure_ascii=False))
    with tarfile.open(fileobj=sys.stdout.buffer, mode='w|') as bundle:
        bundle.add(report_path, arcname='server-status.json')
        for filename in ARTIFACTS:
            path = output / filename
            if (path.is_file() and not path.is_symlink() and path.stat().st_size <= 200_000_000
                    and not output.is_symlink()):
                bundle.add(path, arcname=filename, recursive=False)
    return int(rc != 0)


if __name__ == '__main__':
    os.umask(0o077)
    if len(sys.argv) == 2:
        root = Path(sys.argv[1])
        root.mkdir(mode=0o700)
        sys.exit(execute(root))
    with tempfile.TemporaryDirectory(prefix='whiteboard-isolated-eval-') as name:
        sys.exit(execute(Path(name)))
