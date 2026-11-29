#!/usr/bin/env python3
"""Provision an owner-supplied Speechify API key through an authenticated SSH stdin.

Run only on the Growth production host. Never print or expose the secret, and
store the environment reference in deployment configuration (not the value).
"""
from __future__ import annotations

import json
import os
import re
import stat
import sys
import tempfile
from urllib.parse import urlencode
from urllib.request import Request, build_opener, HTTPRedirectHandler, ProxyHandler
from urllib.error import URLError
from pathlib import Path

ENV = Path("/opt/ai_growth_os/.env")
CONFIG = Path("/opt/ai_growth_os/deploy/deploy.json")


def atomic_write(path: Path, contents: str, *, default_mode: int = 0o600) -> None:
    if path.is_symlink():
        raise RuntimeError("Refusing to replace a symlink")
    old_stat = path.stat() if path.exists() else None
    fd, name = tempfile.mkstemp(dir=path.parent, prefix="." + path.name + ".")
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as handle:
            handle.write(contents)
            handle.flush()
            os.fsync(handle.fileno())
            mode = stat.S_IMODE(old_stat.st_mode) if old_stat else default_mode
            # Enforce root-only access even if an old .env was too permissive.
            if path == ENV:
                mode &= 0o600
            os.fchmod(handle.fileno(), mode)
            if old_stat:
                os.fchown(handle.fileno(), old_stat.st_uid, old_stat.st_gid)
        os.replace(name, path)
    finally:
        if os.path.exists(name):
            os.unlink(name)


class NoRedirect(HTTPRedirectHandler):
    def redirect_request(self, req, fp, code, msg, headers, newurl):
        return None


def resolve_egor(key: str) -> str:
    opener = build_opener(ProxyHandler({}), NoRedirect)
    query = {'locale': 'ru', 'gender': 'male', 'type': 'shared', 'model': 'simba-3.5', 'limit': 200}
    matches = set()
    seen = set()
    try:
        for _ in range(20):
            req = Request('https://api.speechify.ai/v1/voices?' + urlencode(query), headers={
                'Authorization': 'Bearer ' + key, 'Speechify-Version': '2026-09-21'})
            with opener.open(req, timeout=15) as response:
                page = json.load(response)
            if not isinstance(page['voices'], list) or not isinstance(page['has_more'], bool):
                raise ValueError
            for voice in page['voices']:
                if (isinstance(voice, dict)
                        and str(voice.get('display_name', '')).strip().casefold() in {'egor', 'yegor', 'егор'}
                        and voice.get('gender') == 'male' and voice.get('type') == 'shared'
                        and str(voice.get('locale', '')).lower().split('-')[0] == 'ru'
                        and isinstance(voice.get('models'), list)
                        and any(isinstance(m, dict) and m.get('name') == 'simba-3.5' for m in voice['models'])):
                    candidate = voice.get('id')
                    if not isinstance(candidate, str) or not re.fullmatch(r'[A-Za-z0-9][A-Za-z0-9_.:-]{0,79}', candidate):
                        raise ValueError
                    matches.add(candidate)
            if not page['has_more']:
                break
            cursor = page['next_cursor']
            if not isinstance(cursor, str) or not cursor or cursor in seen:
                raise ValueError
            seen.add(cursor)
            query['cursor'] = cursor
        else:
            raise ValueError
    except (URLError, OSError, ValueError, TypeError, KeyError, AttributeError):
        raise SystemExit('Speechify voice catalogue lookup failed; no changes written') from None
    if len(matches) != 1:
        raise SystemExit('Speechify Egor voice missing or ambiguous; no changes written')
    voice_id = matches.pop()
    if not re.fullmatch(r'[A-Za-z0-9][A-Za-z0-9_.:-]{0,79}', voice_id):
        raise SystemExit('Speechify voice ID invalid; no changes written')
    return voice_id


def main() -> None:
    key = sys.stdin.read()
    if not re.fullmatch(r'[A-Za-z0-9_.-]{1,4096}', key):
        raise SystemExit("SPEECHIFY_API_KEY is missing or malformed; no changes written")
    if not ENV.is_file() or not CONFIG.is_file():
        raise SystemExit("Growth runtime .env or deploy.json is not configured")
    if ENV.is_symlink() or CONFIG.is_symlink():
        raise SystemExit('Refusing to read symlinked configuration')
    old = ENV.read_text(encoding="utf-8")
    # Reuse the previously resolved ID on unrelated releases, without making
    # deployment availability depend on the remote speech catalogue every time.
    current = {}
    for line in old.splitlines():
        name, sep, value = line.partition('=')
        if sep and name.strip() in {'SPEECHIFY_API_KEY', 'SPEECHIFY_VOICE_ID'}:
            current.setdefault(name.strip(), []).append(value)
    ids = current.get('SPEECHIFY_VOICE_ID', [])
    if current.get('SPEECHIFY_API_KEY') == [key] and len(ids) == 1 and re.fullmatch(r'[A-Za-z0-9][A-Za-z0-9_.:-]{0,79}', ids[0]):
        voice_id = ids[0]
    else:
        voice_id = resolve_egor(key)
    # The API credential is a single value, never interpreted as shell commands.
    values = [line for line in old.splitlines()
              if line.partition("=")[0].strip() not in {"SPEECHIFY_API_KEY", "SPEECHIFY_VOICE_ID"}]
    values.append("SPEECHIFY_API_KEY=" + key)
    values.append("SPEECHIFY_VOICE_ID=" + voice_id)
    settings = json.loads(CONFIG.read_text(encoding="utf-8"))
    overlay = settings.get("overlay_env")
    if not isinstance(overlay, dict):
        raise SystemExit("Growth deploy.json has no overlay_env")
    # Existing server deployment script already propagates overlay_env to all
    # Growth containers, including worker/API, even before script upgrades.
    overlay["SPEECHIFY_API_KEY"] = "${SPEECHIFY_API_KEY:-}"
    overlay["SPEECHIFY_VOICE_ID"] = "${SPEECHIFY_VOICE_ID:-}"
    atomic_write(ENV, "\n".join(values) + "\n")
    atomic_write(CONFIG, json.dumps(settings, indent=2, ensure_ascii=False) + "\n")
    print("SPEECHIFY_RUNTIME_SECRET_SYNCED")


if __name__ == "__main__":
    main()
