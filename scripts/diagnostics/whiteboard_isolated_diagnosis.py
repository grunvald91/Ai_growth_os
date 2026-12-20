"""Zero-call diagnosis for the isolated evaluation transport."""
import json
import os
from pathlib import Path
import re
import shutil
import subprocess
import sys
import tempfile
import uuid

WORKER = 'ai-growth-os-worker-1'


def invoke(args, timeout=30):
    return subprocess.run(args, stdout=subprocess.PIPE, stderr=subprocess.PIPE, timeout=timeout)


def diagnose(root):
    report = {'mode': 'read_only_and_collect_only', 'paid_calls_requested': 0}
    name = 'whiteboard-diag-' + uuid.uuid4().hex
    source, work, scratch = (root / part for part in ('source', 'work', 'scratch'))
    for path in (source, work, scratch):
        path.mkdir(mode=0o700)
    try:
        # Docker retains a limited event history. Missing events do not prove
        # absence of earlier operations.
        history = invoke(['docker', 'events', '--since', '2026-12-20T20:29:50Z',
            '--until', '2026-12-20T20:30:40Z', '--filter', 'type=container',
            '--format', '{{json .}}'])
        matches = []
        rows = []
        if history.returncode == 0:
            rows = [json.loads(line) for line in history.stdout.splitlines() if line.strip()]
            for row in rows:
                attrs = row.get('Actor', {}).get('Attributes', {})
                if attrs.get('name', '').startswith('whiteboard-isolated-eval-'):
                    matches.append({'action': row.get('Action'), 'exit_code': attrs.get('exitCode'),
                                    'time': row.get('time')})
        report['previous_run_docker_events'] = {'available': history.returncode == 0,
            'window_event_count': len(rows), 'matching_events': matches,
            'absence_is_not_proof': True}
        report['stage'] = 'read_archive'
        archive = root / 'source.tar.gz'
        with archive.open('wb') as out:
            shutil.copyfileobj(sys.stdin.buffer, out)
        report['archive_bytes'] = archive.stat().st_size
        report['stage'] = 'extract_archive'
        result = invoke(['tar', '-xzf', str(archive), '-C', str(source)], 60)
        report['extract_exit_code'] = result.returncode
        if result.returncode:
            return report
        report['stage'] = 'check_credentials_presence'
        # Only presence flags, no values, are emitted from the service.
        r = invoke(['docker', 'exec', WORKER, 'python', '-c',
            'import json; from app.core.config import get_settings; s=get_settings(); '
            'print(json.dumps({"claudehub":bool(s.xai_api_key),"openrouter":bool(s.openrouter_api_key)}))'])
        report['worker_read_exit_code'] = r.returncode
        if r.returncode:
            return report
        keys = json.loads(r.stdout)
        if set(keys) != {'claudehub', 'openrouter'} or any(type(v) is not bool for v in keys.values()):
            raise ValueError('Invalid presence report')
        report['credential_presence'] = keys
        report['stage'] = 'inspect_image'
        r = invoke(['docker', 'inspect', '--format', '{{.Image}}', WORKER])
        image = r.stdout.decode().strip()
        report['image_available'] = r.returncode == 0 and bool(re.fullmatch(r'sha256:[a-f0-9]{64}', image))
        if not report['image_available']:
            return report
        report['stage'] = 'collect_only'
        # No keys, no production network, no test execution.
        cmd = ['docker', 'run', '--rm', '--name', name, '--read-only',
               '--cap-drop=ALL', '--security-opt=no-new-privileges', '--pids-limit=256',
               '--memory=2g', '--cpus=0.5', '--network=none',
               '--mount', f'type=bind,src={source},dst=/eval,readonly',
               '--mount', f'type=bind,src={work},dst=/work',
               '--mount', f'type=bind,src={scratch},dst=/tmp',
               '--workdir', '/work', '--env', 'PYTHONPATH=/eval',
               '--env', 'PYTHONDONTWRITEBYTECODE=1',
               '--env', 'DATABASE_URL=sqlite+pysqlite:////tmp/isolated.db',
               '--env', 'PRODUCTS_ROOT=/tmp/products',
               '--env', 'WHITEBOARD_EVAL_LIVE=0',
               '--entrypoint', 'python', image, '-m', 'pytest', '-q', '--collect-only',
               '-p', 'no:cacheprovider', '--basetemp=/tmp/eval-test',
               '/eval/tests/test_whiteboard_live_acceptance.py']
        result = invoke(cmd, 120)
        report['collect_exit_code'] = result.returncode
        # The collection container has no credentials, no network and no
        # production configuration. For Docker launch errors only, expose
        # the bounded daemon diagnostic, never application logs.
        if result.returncode == 125:
            lines = result.stderr.decode(errors='replace').splitlines()
            report['docker_launch_error'] = next((line[:500] for line in lines
                if line.startswith(('docker:', 'Error response from daemon:'))), 'No CLI error line')
        info = invoke(['docker', 'info', '--format', '{{json .}}'])
        if info.returncode == 0:
            try:
                data = json.loads(info.stdout)
                report['resource_support'] = {key: data.get(key) for key in
                    ('MemoryLimit', 'SwapLimit', 'CpuCfsPeriod', 'CpuCfsQuota', 'CPUShares', 'CPUSet', 'PidsLimit', 'CgroupVersion')}
            except (ValueError, TypeError):
                pass
        # Output may contain arbitrary text. Expose only diagnostic markers.
        raw = (result.stdout + result.stderr).decode(errors='replace')
        patterns = {
            'missing_dependency': r'ModuleNotFoundError|ImportError',
            'permission_denied': r'Permission denied|Read-only file system',
            'docker_error': r'docker: Error|Error response from daemon',
            'test_not_found': r'file or directory not found|no tests collected',
            'collection_error': r'ERROR collecting|errors? during collection',
        }
        report['collect_markers'] = [key for key, pattern in patterns.items() if re.search(pattern, raw, re.I)]
        report['stage'] = 'complete' if result.returncode == 0 else 'collect_failed'
        return report
    except Exception as exc:
        report['error_type'] = type(exc).__name__
        return report
    finally:
        try:
            invoke(['docker', 'rm', '-f', name])
        except Exception:
            pass


if __name__ == '__main__':
    os.umask(0o077)
    with tempfile.TemporaryDirectory(prefix='whiteboard-diag-') as name:
        result = diagnose(Path(name))
        print(json.dumps(result, ensure_ascii=False))
        sys.exit(0 if result.get('stage') == 'complete' else 1)
