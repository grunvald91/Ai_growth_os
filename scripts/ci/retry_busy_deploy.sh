#!/usr/bin/env bash
# Source from the deployment workflow. Retry only the server's existing
# pre-mutation busy refusal, never arbitrary SSH/build/migration failures.
retry_busy_deploy() {
  local max_attempts="$1" delay="$2" attempt rc output
  shift 2
  output="$(mktemp)" || return 1
  for ((attempt=1; attempt<=max_attempts; attempt++)); do
    if "$@" >"$output" 2>&1; then
      cat "$output"
      rm -f "$output"
      return 0
    else
      rc=$?
    fi
    cat "$output"
    if ! tail -n 1 "$output" | grep -Eq '^[1-9][0-9]* agent task\(s\) running; deploy later so they are not cut off$'; then
      rm -f "$output"
      return "$rc"
    fi
    if ((attempt == max_attempts)); then
      echo "::error::Production remains busy after bounded deployment wait; no agent interrupted."
      rm -f "$output"
      return "$rc"
    fi
    echo "DEPLOY_WAITING_FOR_AGENTS attempt=$attempt/$max_attempts"
    sleep "$delay" || { rm -f "$output"; return 1; }
  done
  rm -f "$output"
  return 1
}
