"""Growth Studio security tests: owner-only staging access, fail closed in production."""
from fastapi.testclient import TestClient

from app.api.content_studio_auth import require_studio_auth
from app.core.config import Settings, get_settings
from app.main import app
from app.db.session import get_db


def set_settings(settings):
    app.dependency_overrides[get_settings] = lambda: settings


def test_studio_requires_explicit_owner_credentials_in_production():
    set_settings(Settings(
        app_env="production",
        studio_admin_username="owner",
        studio_admin_password="correct-secret",
        _env_file=None,
    ))
    try:
        with TestClient(app) as client:
            url = "/studio/assets/studio.css"
            missing = client.get(url)
            assert missing.status_code == 401
            assert missing.headers["www-authenticate"] == "Basic"

            incorrect = client.get(url, auth=("owner", "wrong-secret"))
            assert incorrect.status_code == 401

            correct = client.get(url, auth=("owner", "correct-secret"))
            assert correct.status_code == 200
            assert "text/css" in correct.headers["content-type"]

            # Mutation endpoints must be guarded, not just GET pages.
            post = client.post(
                "/studio/products/00000000-0000-0000-0000-000000000000/"
                "plans/00000000-0000-0000-0000-000000000000/approve",
                follow_redirects=False,
            )
            assert post.status_code == 401
    finally:
        app.dependency_overrides.clear()


def test_studio_fails_closed_if_production_owner_secrets_missing():
    set_settings(Settings(
        app_env="production",
        studio_admin_username=None,
        studio_admin_password=None,
        _env_file=None,
    ))
    try:
        with TestClient(app) as client:
            assert client.get("/studio").status_code == 503
            assert client.get("/studio/assets/studio.css").status_code == 503
    finally:
        app.dependency_overrides.clear()


def test_studio_dev_access_allowed_only_when_no_credentials_configured():
    set_settings(Settings(
        app_env="development", studio_admin_username=None,
        studio_admin_password=None, _env_file=None,
    ))
    try:
        with TestClient(app) as client:
            assert client.get("/studio/assets/studio.js").status_code == 200
    finally:
        app.dependency_overrides.clear()


def test_partially_configured_owner_auth_is_not_silently_ignored():
    set_settings(Settings(
        app_env="development", studio_admin_username="owner",
        studio_admin_password=None, _env_file=None,
    ))
    try:
        with TestClient(app) as client:
            assert client.get("/studio/assets/studio.css").status_code == 503
    finally:
        app.dependency_overrides.clear()


def test_owner_commands_reject_cross_site_posts_even_with_valid_password():
    set_settings(Settings(
        app_env="production", studio_admin_username="owner",
        studio_admin_password="correct-secret",
        studio_public_origin="https://growth.servgo.ru",
        _env_file=None,
    ))
    queries = []

    class EmptyDb:
        def get(self, *args, **kwargs):
            return None

        def scalar(self, statement):
            queries.append(statement)
            return None

    def db_override():
        yield EmptyDb()

    app.dependency_overrides[get_db] = db_override
    try:
        url = ("/studio/products/00000000-0000-0000-0000-000000000000/"
               "plans/00000000-0000-0000-0000-000000000000/approve")
        with TestClient(app) as client:
            untrusted = client.post(
                url, auth=("owner", "correct-secret"),
                headers={"Origin": "https://evil.example"},
            )
            assert untrusted.status_code == 403
            no_origin = client.post(url, auth=("owner", "correct-secret"))
            assert no_origin.status_code == 403
            assert queries == [], "Unsafe requests must not query private company mappings"
            trusted = client.post(
                url, auth=("owner", "correct-secret"),
                headers={"Origin": "https://growth.servgo.ru"},
            )
            assert trusted.status_code == 404
            assert len(queries) == 1
    finally:
        app.dependency_overrides.clear()


def test_owner_commands_refuse_missing_public_origin_in_production():
    set_settings(Settings(
        app_env="production", studio_admin_username="owner",
        studio_admin_password="correct-secret", studio_public_origin=None,
        _env_file=None,
    ))
    try:
        url = ("/studio/products/00000000-0000-0000-0000-000000000000/"
               "plans/00000000-0000-0000-0000-000000000000/approve")
        with TestClient(app) as client:
            blocked = client.post(
                url, auth=("owner", "correct-secret"),
                headers={"Origin": "https://growth.servgo.ru"},
            )
            assert blocked.status_code == 503
    finally:
        app.dependency_overrides.clear()
