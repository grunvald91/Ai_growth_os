#!/usr/bin/env bash
# Runs on the established SSH host. stdout is reserved for allowlisted status JSON.
set -euo pipefail
umask 077

fail_preflight() {
  printf '{"stage":"server_preflight","server_trial_status":"%s","budget_slots_used":0}\n' "$1"
  exit 1
}

workspace="$(mktemp -d /var/tmp/servgo-sol11-6.XXXXXXXX)" || fail_preflight scratch_unavailable
cleanup() {
  if [[ -s "$workspace/container-id" ]]; then
    docker rm -f "$(cat "$workspace/container-id")" >/dev/null 2>&1 || true
  fi
  rm -rf -- "$workspace"
}
trap cleanup EXIT

mkdir -m 755 "$workspace/bundle" || fail_preflight scratch_unavailable
mkdir -m 700 "$workspace/work" || fail_preflight scratch_unavailable
tar -xzf - -C "$workspace/bundle" || fail_preflight archive_rejected
chown 65534:65534 "$workspace/work" || fail_preflight scratch_unavailable
image="$(docker inspect --type container --format '{{.Image}}' ai-growth-os-api-1)" \
  || fail_preflight running_api_unavailable
[[ "$image" =~ ^sha256:[a-f0-9]{64}$ ]] || fail_preflight running_api_unavailable

# Reserve the one server trial even if its catalogue or runtime fails.
if ! mkdir -m 700 /var/tmp/servgo-sol11-6-0a14e8c-diagnostic-trial-used; then
  printf '{"stage":"server_preflight","server_trial_status":"trial_already_reserved"}\n'
  exit 1
fi

# Pass only the configured gateway credential over a pipe on this server.
# It is absent from the job environment, SSH output and the trial bundle.
status=0
docker exec -i ai-growth-os-api-1 python - 2>/dev/null <<'PY' | \
  timeout -k 15s 30m docker run --rm --pull=never --cidfile "$workspace/container-id" \
    --read-only --user 65534:65534 --cap-drop=ALL --security-opt no-new-privileges \
    --cpus=1 --memory=1g --pids-limit=128 --log-driver none --network bridge \
    --tmpfs /tmp:rw,noexec,nosuid,size=128m,mode=1777 \
    --mount "type=bind,src=$workspace/bundle,dst=/trial,readonly" \
    --mount "type=bind,src=$workspace/work,dst=/work" \
    --workdir /trial/reviewed --env-file /dev/stdin \
    --env PATH=/trial/bin:/usr/local/bin:/usr/bin:/bin \
    --env PYTHONPATH=/trial/reviewed:/work/deps \
    --env PYTHONDONTWRITEBYTECODE=1 \
    --env SOL11_OWNER_APPROVAL=ALLOW_PAID_SOL11_TEXT_TRIAL \
    --env SOL07_AUTHOR_MODEL=kimi-2.7 --env SOL07_REVIEW_MODEL=grok-4.7 \
    --entrypoint python "$image" /trial/control/sol11_6_server_container_once.py \
    >/dev/null 2>&1 || status=$?
from urllib.parse import urlsplit

from app.core.config import get_settings

settings = get_settings()
endpoint = urlsplit(settings.xai_base_url)
key = settings.xai_api_key or ""
if (endpoint.scheme != "https" or endpoint.netloc != "api.claudehub.fun"
        or endpoint.path.rstrip("/") != "/v1" or endpoint.query or endpoint.fragment
        or not key or key.strip() != key or any(c in key for c in "\r\n\x00")):
    raise SystemExit(1)
print("SOL07_TEST_KEY=" + key)
PY

if [[ -s "$workspace/work/live-status.json" ]]; then
  cat "$workspace/work/live-status.json"
else
  python3 - "$workspace/work/private/requests.json" <<'PY'
import json
from pathlib import Path
import sys

ledger = Path(sys.argv[1])
slots = len(json.loads(ledger.read_text())["requests"]) if ledger.is_file() else 0
print(json.dumps({"stage": "server_process", "server_trial_status": "report_unavailable",
                  "budget_slots_used": slots}))
PY
fi
exit "$status"
