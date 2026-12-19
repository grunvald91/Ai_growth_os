"""One-time rollout of the reviewed December 19 text-model policy (issue #654)."""
from __future__ import annotations

import logging
import os

from app.core.config import Settings, get_settings
from app.llm.router_store import (
    RouterConfig, RouterConflict, RouterState, RouterUpdate, _root, read_state, save_state,
)

log = logging.getLogger(__name__)
BASE_REVISION = 6
OLD_MINI = "MiniMax-M3.1-Flash"
MINI = "minimax-m3"
OPUS = "claude-opus-5-5"
SOL = "gpt-6.2-sol"
BACKUP_NAME = ".model-router-before-654.json"


def updated_config(state: RouterState) -> RouterConfig | None:
    old = state.config
    if state.revision != BASE_REVISION or not old.enabled or old.max_call_usd is not None:
        return None
    profiles = {p["model"]: dict(p) for p in old.profiles}
    if {SOL, MINI} & profiles.keys() or not {OPUS, OLD_MINI} <= profiles.keys():
        return None
    opus, flash = profiles[OPUS], profiles[OLD_MINI]
    if (opus["tier"], opus["priority"], opus["enabled"]) != ("premium", 1, True):
        return None
    if flash["tier"] != "economy" or not flash["enabled"] or flash["web_search_verified"]:
        return None
    # Keep other premium fallbacks untouched; require the audited single-model premium baseline.
    if any(p["enabled"] and p["tier"] == "premium" and m != OPUS for m, p in profiles.items()):
        return None
    profiles[OPUS] = {**opus, "priority": 2}
    profiles[OLD_MINI] = {**flash, "enabled": False}
    profiles[SOL] = {"model": SOL, "tier": "premium", "priority": 1}
    profiles[MINI] = {"model": MINI, "tier": "economy", "priority": flash["priority"]}

    overrides = {}
    for role, chain in old.overrides.items():
        new = [MINI if model == OLD_MINI else model for model in chain]
        if new and new[0] == OPUS:
            # Keep original alternate order and the three-candidate limit.
            new = [SOL, *new][:3]
        overrides[role] = new
    return RouterConfig(enabled=True, profiles=list(profiles.values()), overrides=overrides)


def _backup(settings: Settings, current: RouterState) -> None:
    path = _root(settings) / BACKUP_NAME
    data = current.model_dump_json(indent=2).encode("utf-8")
    try:
        fd = os.open(path, os.O_CREAT | os.O_EXCL | os.O_WRONLY | os.O_NOFOLLOW, 0o600)
    except FileExistsError:
        fd = os.open(path, os.O_RDONLY | os.O_NOFOLLOW)
        with os.fdopen(fd, "rb") as file:
            if file.read(65_537) != data:
                raise ValueError("Existing text policy backup disagrees with audited revision")
    else:
        with os.fdopen(fd, "wb") as file:
            file.write(data)
            file.flush()
            os.fsync(file.fileno())


def roll_out(settings: Settings) -> RouterState | None:
    from app.api.team_dashboard import preview_configuration

    current = read_state(settings)
    candidate = updated_config(current)
    if candidate is None:
        return None
    before = preview_configuration(current.config)
    after = preview_configuration(candidate)
    if set(after["issues"]) - set(before["issues"]):
        raise ValueError("Text policy introduces unavailable routes")
    _backup(settings, current)
    return save_state(settings, RouterUpdate(expected_revision=current.revision, config=candidate))


def apply_on_startup() -> None:
    try:
        result = roll_out(get_settings())
    except RouterConflict:
        # Another API process or owner save won; do not retry an obsolete decision.
        log.info("Text model policy #654 skipped: revision changed")
    except (OSError, ValueError):
        log.exception("Text model policy #654 not applied; service starting with prior policy")
    else:
        if result is not None:
            log.info("Text model policy #654 saved at revision %s", result.revision)
