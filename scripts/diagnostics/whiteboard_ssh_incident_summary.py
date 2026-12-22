"""Diagnostic summary for the 2026-12-21 isolated evaluation transport incident.
Read-only system journal; no raw messages, credentials, Docker environment or model calls.
"""
from datetime import datetime, timezone
import io
import json
from pathlib import Path
import re
import subprocess
import sys
import tarfile

SINCE = '2026-12-21 14:55:00 UTC'
UNTIL = '2026-12-21 15:05:00 UTC'
GROUPS = {
    'ssh': ['-u', 'ssh.service', '-u', 'sshd.service'],
    'kernel': ['_TRANSPORT=kernel'],
    'container': ['-u', 'docker.service', '-u', 'containerd.service'],
    'network': ['-u', 'systemd-networkd.service', '-u', 'NetworkManager.service'],
    'oomd': ['-u', 'systemd-oomd.service'],
    'systemd': ['_PID=1'],
}
PATTERNS = {
    'oom_or_killed_process': r'out of memory|oom.kill|oom-kill|killed process|memory cgroup out of memory',
    'ssh_transport_disconnect': r'connection reset|broken pipe|disconnected|disconnecting|connection closed|connection timed out|timeout, client not responding',
    'service_stop_start': r'\b(?:stopping|stopped|starting|started|restarting|restarted|reload(?:ed|ing)?)\b',
    'network_link_change': r'link (?:is )?(?:down|up)|carrier (?:lost|gained)|lost carrier|network is unreachable|network unreachable|link failure',
    'kernel_fault': r'kernel panic|segfault|watchdog:|soft lockup|hung task',
    'storage_fault': r'i/o error|no space left|read-only file system|filesystem error',
    'shutdown_reboot': r'rebooting|shutting down|shutdown target|system reboot',
}

def main():
    report = {'window_utc': [SINCE, UNTIL], 'read_only': True, 'groups': {}}
    try:
        boot = next(int(line.split()[1]) for line in Path('/proc/stat').read_text().splitlines() if line.startswith('btime '))
        report['current_boot_utc'] = datetime.fromtimestamp(boot, timezone.utc).isoformat()
    except (OSError, ValueError, StopIteration):
        report['current_boot_utc'] = None
    for name, filters in GROUPS.items():
        cmd = ['journalctl', '--since', SINCE, '--until', UNTIL, '--no-pager', '--utc', '-o', 'json', *filters]
        try:
            proc = subprocess.run(cmd, capture_output=True, text=True, timeout=20)
            counts = {key: 0 for key in PATTERNS}
            events = []
            rows = 0
            boots = set()
            for line in proc.stdout.splitlines():
                try:
                    row = json.loads(line)
                    msg = row.get('MESSAGE', '')
                    if not isinstance(msg, str):
                        continue
                    rows += 1
                    if row.get('_BOOT_ID'):
                        boots.add(row['_BOOT_ID'])
                    for key, pattern in PATTERNS.items():
                        if key == 'service_stop_start' and name == 'systemd':
                            if not re.search(r'ssh|docker|containerd|network|oomd', msg, re.I):
                                continue
                        if re.search(pattern, msg, re.I):
                            counts[key] += 1
                            if len(events) < 40:
                                ts = int(row.get('__REALTIME_TIMESTAMP', '0')) / 1e6
                                events.append({'kind': key, 'utc': datetime.fromtimestamp(ts, timezone.utc).isoformat()})
                except (ValueError, TypeError, OverflowError):
                    continue
            report['groups'][name] = {'command_exit': proc.returncode, 'rows': rows,
                'distinct_boots': len(boots), 'counts': counts, 'events': events}
        except (OSError, subprocess.SubprocessError) as exc:
            report['groups'][name] = {'error_type': type(exc).__name__}
    raw = json.dumps(report).encode()
    with tarfile.open(fileobj=sys.stdout.buffer, mode='w|') as bundle:
        info = tarfile.TarInfo('server-status.json')
        info.size = len(raw)
        bundle.addfile(info, io.BytesIO(raw))

if __name__ == '__main__':
    main()
