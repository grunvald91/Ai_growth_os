from app.core.config import Settings
from app.llm.router_store import RouterConfig, RouterState, RouterUpdate, read_state, save_state
from app.llm.text_policy_654 import BACKUP_NAME, MINI, OLD_MINI, OPUS, SOL, roll_out, updated_config


def baseline():
    return RouterConfig(
        enabled=True,
        profiles=[
            {"model": "deepseek-v4.1-flash", "tier": "economy", "priority": 1},
            {"model": "kimi-2.7", "tier": "economy", "priority": 2},
            {"model": OLD_MINI, "tier": "economy", "priority": 3},
            {"model": "grok-4.7", "tier": "balanced", "priority": 1},
            {"model": "kimi-k3", "tier": "balanced", "priority": 2},
            {"model": OPUS, "tier": "premium", "priority": 1},
        ],
        overrides={"cmo": [OPUS], "dispatcher": ["kimi-2.7", OLD_MINI],
                   "scriptwriter:critic": ["kimi-k3", "grok-4.7"]},
    )


def test_changed_and_unchanged_routes():
    from app.api.team_dashboard import preview_configuration

    prev = baseline()
    cfg = updated_config(RouterState(revision=6, config=prev))
    assert cfg is not None
    assert cfg.overrides == {
        "cmo": [SOL, OPUS], "dispatcher": ["kimi-2.7", MINI],
        "scriptwriter:critic": ["kimi-k3", "grok-4.7"],
    }
    models = {p["model"]: p for p in cfg.profiles}
    assert not models[OLD_MINI]["enabled"]
    assert models[MINI]["priority"] == 3
    assert models[SOL]["input_usd_per_million"] is None
    assert models[SOL]["web_search_verified"] is False
    actual = {r["id"]: r for r in preview_configuration(cfg)["roles"]}
    assert actual["cmo"]["main"]["models"][:2] == [SOL, OPUS]
    assert actual["research_lead"]["main"]["models"][:2] == [SOL, OPUS]


def test_requires_audited_baseline():
    cfg = baseline()
    assert updated_config(RouterState(revision=7, config=cfg)) is None
    assert updated_config(RouterState(revision=6, config=cfg.model_copy(update={"enabled": False}))) is None
    assert updated_config(RouterState(revision=6, config=cfg.model_copy(update={"max_call_usd": "0.10"}))) is None


def test_applies_once_and_retains_rollback_snapshot(tmp_path):
    settings = Settings(products_root=str(tmp_path))
    cfg = baseline()
    for revision in range(6):
        save_state(settings, RouterUpdate(expected_revision=revision, config=cfg))
    result = roll_out(settings)
    assert result is not None and result.revision == 7
    snapshot = tmp_path / BACKUP_NAME
    previous = RouterState.model_validate_json(snapshot.read_bytes())
    assert previous == RouterState(revision=6, config=cfg)
    assert snapshot.stat().st_mode & 0o777 == 0o600
    assert roll_out(settings) is None
    restored = save_state(settings, RouterUpdate(expected_revision=7, config=previous.config))
    assert restored.revision == 8 and read_state(settings).config == cfg
    assert roll_out(settings) is None


def test_api_lifespan_applies_audited_policy(tmp_path, monkeypatch):
    from fastapi.testclient import TestClient

    from app.llm import text_policy_654
    from app.main import app

    settings = Settings(products_root=tmp_path)
    for revision in range(6):
        save_state(settings, RouterUpdate(expected_revision=revision, config=baseline()))
    monkeypatch.setattr(text_policy_654, "get_settings", lambda: settings)
    with TestClient(app) as client:
        assert client.get("/health").status_code == 200
        assert read_state(settings).revision == 7
