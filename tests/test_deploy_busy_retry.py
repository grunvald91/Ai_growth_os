"""Busy deploy replay does not bypass the existing server guard."""
import subprocess
from pathlib import Path

import pytest


HELPER = Path(__file__).resolve().parents[1] / "scripts/ci/retry_busy_deploy.sh"


@pytest.mark.parametrize("mode,expected,attempts", [
    ("busy_then_ok", 0, 2),
    ("always_busy", 1, 3),
    ("other_error", 7, 1),
    ("ok", 0, 1),
])
def test_busy_deploy_retries_only_pre_mutation_refusal(mode, expected, attempts):
    script = r'''
set -euo pipefail
source "$1"
mode="$2"
calls=0
deploy_once() {
  calls=$((calls+1))
  if [[ "$mode" == always_busy || ( "$mode" == busy_then_ok && "$calls" == 1 ) ]]; then
    echo "1 agent task(s) running; deploy later so they are not cut off" >&2
    return 1
  elif [[ "$mode" == other_error ]]; then
    echo "unrelated deploy failure" >&2
    return 7
  fi
  echo DEPLOY_OK
}
rc=0
retry_busy_deploy 3 0 deploy_once || rc=$?
echo "calls=$calls"
exit "$rc"
'''
    result = subprocess.run(["bash", "-c", script, "test", str(HELPER), mode],
                            capture_output=True, text=True, timeout=10)
    assert result.returncode == expected
    assert f"calls={attempts}" in result.stdout
    assert ("DEPLOY_OK" in result.stdout) == (expected == 0)
    assert result.stdout.count("DEPLOY_WAITING_FOR_AGENTS") == attempts - 1
