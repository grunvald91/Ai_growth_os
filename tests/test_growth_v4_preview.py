"""The v4 design review cannot alter normal Studio pages or expose an anonymous preview."""
from fastapi.testclient import TestClient

from app.api.content_studio_auth import require_studio_auth, require_studio_csrf
from app.main import app


def test_growth_v4_preview_is_disabled_by_default(monkeypatch):
    monkeypatch.delenv("GROWTH_DESIGN_PREVIEW_ENABLED", raising=False)
    app.dependency_overrides[require_studio_auth] = lambda: None
    app.dependency_overrides[require_studio_csrf] = lambda: None
    try:
        with TestClient(app) as client:
            response = client.get("/studio/design-preview")
            assert response.status_code == 404
    finally:
        app.dependency_overrides.pop(require_studio_auth, None)
        app.dependency_overrides.pop(require_studio_csrf, None)


def test_growth_v4_preview_is_read_only_and_opt_in(monkeypatch):
    monkeypatch.setenv("GROWTH_DESIGN_PREVIEW_ENABLED", "1")
    app.dependency_overrides[require_studio_auth] = lambda: None
    app.dependency_overrides[require_studio_csrf] = lambda: None
    try:
        with TestClient(app) as client:
            response = client.get("/studio/design-preview")
            assert response.status_code == 200
            assert response.headers["cache-control"] == "private, no-store"
            assert response.headers["x-robots-tag"] == "noindex, nofollow"
            assert "Главная" in response.text
            assert "Простое видео" in response.text
            assert "SEO-завод" in response.text
            assert "Почта" in response.text
    finally:
        app.dependency_overrides.pop(require_studio_auth, None)
        app.dependency_overrides.pop(require_studio_csrf, None)


def test_growth_v4_preview_uses_real_studio_auth(monkeypatch):
    from app.core.config import Settings, get_settings

    monkeypatch.setenv("GROWTH_DESIGN_PREVIEW_ENABLED", "1")
    settings = Settings(
        app_env="production", studio_admin_username="preview-owner",
        studio_admin_password="local-test-fixture", _env_file=None,
    )
    monkeypatch.setitem(app.dependency_overrides, get_settings, lambda: settings)
    with TestClient(app) as client:
        url = "/studio/design-preview"
        assert client.get(url).status_code == 401
        logo = client.get("/studio/assets/servgo.svg", follow_redirects=False)
        assert logo.status_code == 200
        assert logo.headers["content-type"].startswith("image/svg+xml")
        assert logo.headers["x-content-type-options"] == "nosniff"
        assert "viewBox" in logo.text
        assert client.head("/studio/assets/servgo.svg").status_code == 200
        assert client.get("/studio/assets/studio.css", follow_redirects=False).status_code == 401
        browser = client.get(url, headers={"Accept": "text/html"}, follow_redirects=False)
        assert browser.status_code == 303
        assert browser.headers["location"].startswith("/studio/login?")
        assert client.get(url, auth=("preview-owner", "wrong")).status_code == 401
        authorized = client.get(url, auth=("preview-owner", "local-test-fixture"))
        assert authorized.status_code == 200
        assert authorized.headers["cache-control"] == "private, no-store"


def test_v4_company_switcher_is_inline_dropdown():
    """The button opens a scoped dropdown, not a full company chooser page."""
    from types import SimpleNamespace
    from uuid import uuid4

    from app.api.growth_v4 import render_v4

    pid = str(uuid4())
    page = (
        '<html lang="ru"><head><title>Материалы</title></head><body>'
        '<a class="sg-mobile-project" aria-label="Сменить компанию: Две фирмы"></a>'
        '<main><h1>Материалы</h1><p>Мои файлы</p></main>'
        '</body></html>'
    )
    request = SimpleNamespace(url=SimpleNamespace(path=f"/studio/products/{pid}/materials", query=""))
    result = render_v4(page, request, pid, "/studio?design=classic")
    head = result.split("</head>", 1)[0]
    assert head.count('<link rel="icon" type="image/svg+xml" href="/studio/assets/servgo.svg">') == 1
    assert '<button class="biz-switch" id="bizBtn" type="button"' in result
    assert 'id="sgOrgMenu" hidden' in result
    assert 'aria-label="Сменить компанию"' in result
    assert '<strong>Две фирмы</strong>' in result
    assert 'href="/studio?choose=1" aria-label="Сменить компанию"' not in result


def test_v4_company_chooser_does_not_bind_to_first_business():
    """The chooser has no active tenant, despite containing profile URLs."""
    from uuid import uuid4
    from starlette.requests import Request
    from app.api.growth_live import decorate

    first, second = uuid4(), uuid4()
    page = (
        '<html lang="ru"><head><title>Выбор компании</title></head>'
        '<body><main><h1>Выберите проект</h1>'
        f'<a href="/studio/products/{first}">Первая</a>'
        f'<a href="/studio/products/{second}">Вторая</a>'
        '</main></body></html>'
    )
    request = Request({
        "type": "http", "method": "GET", "path": "/studio",
        "query_string": b"choose=1", "headers": [],
        "scheme": "https", "server": ("studio.test", 443),
    })
    result = decorate(page, request, new=True)
    assert f'href="/studio/products/{first}"' in result
    assert f'href="/studio/products/{second}"' in result
    assert f'/studio/products/{first}/work' not in result
    assert "Выберите компанию" in result


def test_v4_mobile_shows_active_company_name():
    from types import SimpleNamespace
    from uuid import uuid4
    from app.api.growth_v4 import render_v4

    pid = uuid4()
    page = ('<html><head><title>Главная</title></head><body>'
            '<a class="sg-mobile-project" aria-label="Сменить компанию: Салон Пион"></a>'
            '<main><h1>Главная</h1></main></body></html>')
    request = SimpleNamespace(url=SimpleNamespace(
        path=f'/studio/products/{pid}/work', query=''))
    result = render_v4(page, request, pid, '/studio?design=classic')
    assert '<strong>Салон Пион</strong>' in result
    assert '.biz-switch>span:not(.avatar){display:block' in result
    assert '.biz-switch .avatar{display:none}' in result
