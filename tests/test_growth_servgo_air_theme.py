"""Theme wiring and SSR smoke tests for the existing Growth v4 renderer."""
from pathlib import Path

from starlette.requests import Request

from app.api.growth_v4 import render_v4


ASSETS = Path(__file__).resolve().parents[1] / "app" / "api" / "assets"


def test_growth_v4_loads_canonical_css_and_theme_script():
    html = render_v4(
        "<html><head><title>Тест Grow</title></head><body>"
        "<header>Проверка</header><main><h1>Команда</h1>"
        '<form method="post" action="/studio/team/apply"><input name="role"></form>'
        "</main></body></html>",
        Request({
            "type": "http", "method": "GET", "path": "/studio/team",
            "headers": [], "scheme": "https", "server": ("growth.servgo.ru", 443),
            "query_string": b"",
        }),
        None,
        "/studio/team?design=classic",
    )
    assert "/studio/assets/servgo-air-tokens.css?v=1" in html
    assert "/studio/assets/growth-servgo-air.css?v=35-decorative-links" in html
    assert html.index("/studio/assets/servgo-air-tokens.css?v=1") < html.index("/studio/assets/servgo-soft-tokens.css?v=1") < html.index("/studio/assets/growth-servgo-air.css?v=35-decorative-links")
    assert "/studio/assets/servgo-air-theme.js?v=1" in html
    assert html.count('/studio/assets/servgo-air-theme.js?v=1') == 1
    assert html.index('/studio/assets/servgo-air-theme.js?v=1') < html.index('<style>')
    assert 'body.dark{' in html
    sync = 'document.body.classList.toggle("dark",document.documentElement.dataset.theme==="dark");'
    assert html.count(sync) == 1
    assert html.index(sync) < html.index('<div class="shell">')
    assert 'html[data-theme]{background:var(--s-bg)}' in html
    assert 'action="/studio/team/apply"' in html
    assert 'name="role"' in html
    assert 'data-growth-design="v4"' in html


def test_growth_css_has_light_dark_tokens_and_maps_to_servgo_air():
    shared = (ASSETS / "servgo-air-tokens.css").read_text()
    adapter = (ASSETS / "growth-servgo-air.css").read_text()
    assert "--s-bg: #ffffff" in shared
    assert "--s-bg: #111a29" in shared
    assert "--bg: var(--s-bg)" in adapter
    assert "--blue: var(--s-accent)" in adapter
    assert 'data-growth-design="v4"' in adapter


def test_growth_theme_keeps_old_value_as_fallback_only():
    old = (ASSETS / "growth-live.js").read_text()
    bootstrap = (ASSETS / "servgo-air-theme.js").read_text()
    assert "window.ServGoTheme" in old
    assert "themeApi.setPreference" in old
    assert "localStorage.setItem('servgo-desktop-theme'" not in old
    assert "'servgo-theme'" in bootstrap
    assert "'servgo-desktop-theme'" in bootstrap
    assert "prefers-color-scheme: dark" in bootstrap



def test_new_growth_theme_assets_have_registered_routes_and_serve_successfully():
    from app.api.growth_live import air_tokens, soft_tokens, air_adapter, air_theme_script, router

    registered = {route.path for route in router.routes}
    for uri in (
        "/studio/assets/servgo-air-tokens.css",
        "/studio/assets/servgo-soft-tokens.css",
        "/studio/assets/growth-servgo-air.css",
        "/studio/assets/servgo-air-theme.js",
    ):
        assert uri in registered

    for handler, mime in (
        (air_tokens, "text/css"),
        (soft_tokens, "text/css"),
        (air_adapter, "text/css"),
        (air_theme_script, "application/javascript"),
    ):
        response = handler()
        assert response.status_code == 200
        assert response.media_type == mime
        assert response.headers["X-Content-Type-Options"] == "nosniff"
        assert response.body


def test_growth_air_mobile_shell_matches_booking_and_dark_hero_is_readable():
    adapter = (ASSETS / "growth-servgo-air.css").read_text(encoding="utf-8")
    for term in ('--s-text', '--s-muted', '--s-bg', 'grid-template-columns: repeat(5',
                 'min-height: 54px', 'stroke-width: 1.65', 'sgNavFlow',
                 '.hero-h', 'font-weight: 550', 'font-family: "ServGo Onest"',
                 '/fonts/servgo-onest-cyrillic.woff2', '/fonts/servgo-onest-latin.woff2'):
        assert term in adapter, term
    assert '-webkit-text-fill-color: var(--s-text) !important' in adapter
    assert 'color: var(--s-text) !important' in adapter



def test_v4_intake_profile_uses_readable_light_and_dark_semantic_inks():
    """Regression: profile intake headings/source text were dark-on-dark."""
    adapter = (ASSETS / "growth-servgo-air.css").read_text(encoding="utf-8")
    studio = (Path(__file__).resolve().parents[1] / "app/api/content_studio_design.py").read_text(encoding="utf-8")
    refreshed = (Path(__file__).resolve().parents[1] / "app/api/content_studio_refresh.py").read_text(encoding="utf-8")
    profile = (Path(__file__).resolve().parents[1] / "app/api/content_studio_company.py").read_text(encoding="utf-8")
    shared = (ASSETS / "servgo-air-tokens.css").read_text(encoding="utf-8")

    # Source Studio uses an old light-only ink, even in the v4 wrapper.
    assert ".sg-surface h2{font-size:21px;color:var(--sg-navy)" in refreshed
    assert ".sg-intake-source span{overflow-wrap:anywhere;color:#324b68}" in studio
    for marker in ("sg-intake-working", "sg-intake-sources", "sg-intake-source", "sg-muted"):
        assert marker in profile

    # v4 must bridge both the older variable-based and fixed-ink selectors,
    # rather than just setting body color or patching the one visible heading.
    assert 'body[data-growth-design="v4"] {' in adapter
    assert "--sg-navy: var(--s-text);" in adapter
    assert "--sg-text: var(--s-text);" in adapter
    assert "--sg-muted: var(--s-muted);" in adapter
    assert '.route-content .sg-intake-section :is(h2, h3)' in adapter
    assert ".sg-intake-source span" in adapter
    assert ".sg-profile-list dt" in adapter
    assert ".sg-intake-spinner" in adapter
    assert "border-top-color: var(--s-accent);" in adapter
    assert "--s-text: #1b2d42" in shared
    assert "--s-text: #f0f5fc" in shared
    assert "--s-muted: #b6c4d5" in shared


def test_growth_profile_adapter_is_after_legacy_studio_css_in_html_head():
    from app.api.growth_v4 import render_v4
    from starlette.requests import Request

    legacy = (
        "<!doctype html><html lang='ru'><head><title>Профиль компании</title>"
        '<link rel="stylesheet" href="/studio/assets/studio.css?v=14">'
        "</head><body><main><header class='route-page-head'><h1>Профиль компании</h1></header>"
        "<div class='route-content'><section class='sg-surface sg-intake-section'>"
        "<h2>Материалы · 1</h2><ul class='sg-intake-sources'>"
        "<li class='sg-intake-source'><b>Ваши сведения</b><span>ServGo: данные заведения</span></li>"
        "</ul></section></div></main></body></html>"
    )
    request = Request({
        "type": "http", "method": "GET",
        "path": "/studio/products/00000000-0000-0000-0000-000000000001/profile",
        "headers": [(b"host", b"servgo.ru")], "scheme": "https",
        "server": ("servgo.ru", 443), "query_string": b"",
    })
    result = render_v4(legacy, request, None, "/studio?design=classic")
    assert "Материалы · 1" in result
    assert "ServGo: данные заведения" in result
    assert result.index("/studio/assets/studio.css?v=14") < result.index("/studio/assets/growth-servgo-air.css?v=35-decorative-links")
    assert result.count("/studio/assets/growth-servgo-air.css?v=35-decorative-links") == 1



def test_profile_text_colors_have_sufficient_dark_and_light_contrast():
    """Check the actual shared token pairs used by the v4 intake bridge."""
    import re

    theme = (ASSETS / "servgo-air-tokens.css").read_text(encoding="utf-8")
    def segment(mode):
        match = re.search(r"\[data-theme=['\"]" + mode + r"['\"]\]\s*\{([^}]+)\}", theme)
        assert match, mode
        return match.group(1)
    def color(css, token):
        hit = re.search(r"--" + re.escape(token) + r":\s*(#[0-9a-fA-F]{6})\s*;", css)
        assert hit, token
        return hit.group(1)
    def luma(hex_color):
        rgb = [int(hex_color[pos:pos+2], 16)/255 for pos in (1, 3, 5)]
        values = [x/12.92 if x <= 0.04045 else ((x+0.055)/1.055)**2.4 for x in rgb]
        return sum(a*b for a,b in zip(values, (0.2126, 0.7152, 0.0722)))
    for mode in ("light", "dark"):
        colors = segment(mode)
        background = luma(color(colors, "s-surface"))
        for ink in ("s-text", "s-muted"):
            foreground = luma(color(colors, ink))
            ratio = (max(foreground, background)+0.05)/(min(foreground, background)+0.05)
            assert ratio >= 4.5, f"{mode}: {ink} contrast ratio {ratio:.2f} below 4.5"


def test_v4_mobile_indicator_matches_tapered_servgo_air_client_shape():
    """The client/admin indicator has pointed ends, not the old flat rectangle."""
    source = (ASSETS / "growth-servgo-air.css").read_text(encoding="utf-8")
    import re
    selector = re.search(
        r'body\[data-growth-design="v4"\] \.mobile-nav > a::after\s*\{([^}]+)\}',
        source,
    )
    assert selector, "Growth mobile indicator selector missing"
    properties = selector.group(1)
    assert "clip-path: polygon(0% 50%, 10% 45%, 24% 36%, 36% 23%" in properties
    assert "90% 55%, 76% 64%, 64% 77%, 55% 90%" in properties
    assert "left: 22%;" in properties and "right: 22%;" in properties
    assert "height: 2px;" in properties and "bottom: 0;" in properties
    assert "background-size: 310% 100%;" in properties
    assert "animation: sgNavFlow 3.7s linear infinite;" in properties
    assert "to { background-position: 100% 50%; }" in source


def test_v4_dark_forms_and_dispatcher_messages_use_theme_text_not_fixed_ink():
    css = (ASSETS / "growth-servgo-air.css").read_text(encoding="utf-8")
    assert ".sg-choice-copy b" in css
    assert ".sg-surface h2" in css
    assert ".sg-field > span" in css
    assert ".sg-work-item-main b" in css
    assert ".dp-home .dp-msg" in css
    assert "color: var(--s-text);" in css
    assert "color: var(--s-muted);" in css
    assert ":is(input, textarea)::placeholder" in css
    assert "opacity: 1;" in css
    assert ".sg-choice:has(input:checked)" in css



def test_dispatcher_review_cards_keep_video_subjects_and_material_status_separate():
    adapter = (ASSETS / "growth-servgo-air.css").read_text(encoding="utf-8")
    renderer = (ASSETS.parent / "dispatcher_assets/dispatcher.js").read_text(encoding="utf-8")
    v4 = (ASSETS.parent / "growth_v4.py").read_text(encoding="utf-8")
    assert 'function renderResourceList(block)' in renderer
    assert "dp-resource-visual" in renderer
    assert "dp-resource-kind" in renderer
    assert "function legacyVideoTitle(label)" in renderer
    assert "videoCards.push({ kind: 'video'" in renderer
    assert 'renderResourceList({ items: videoCards })' in renderer
    assert 'renderMaterial(block)' in renderer
    assert "dp-material-top" in renderer
    for fragment in (
        '.dp-resource--video .dp-resource-visual',
        '.dp-resource-title',
        '-webkit-line-clamp: 3',
        '.dp-resource-status',
        '.dp-material-top',
        'display: flex;',
        'flex-wrap: wrap;',
        '.dp-material-status',
        '.dp-material-text',
        '-webkit-line-clamp: 5',
    ):
        assert fragment in adapter, fragment
    assert 'growth-servgo-air.css?v=35-decorative-links' in v4
    assert 'create-studio.js?v=create-network-20261214-r2' in v4


def test_system_notices_keep_block_messages_separate_from_inline_badges():
    adapter = (ASSETS / "growth-servgo-air.css").read_text(encoding="utf-8")
    notices = adapter.split("/* ServGo notice system: block messages are not badges. */", 1)[1]
    assert ":is(p,div,section,aside,article):is(.sg-warning,.sg-notice" in notices
    assert "--sg-notice-radius: 10px" in notices
    assert "border-radius: var(--sg-notice-radius) !important" in notices
    assert "font-weight: 400 !important" in notices
    assert "line-height: 1.55" in notices
    assert "overflow-wrap: anywhere" in notices
    assert "var(--s-warning)" in notices and "var(--s-danger)" in notices
    assert "var(--s-text) !important" in notices
    assert ".sg-warning[hidden]" in notices and "display: none !important" in notices


def test_v4_legacy_inline_styles_do_not_reappear_after_adapter():
    legacy = ('<html><head><title>Тест</title></head><body><main>'
              '<style media="screen">.legacy-first-paint{color:red}</style>'
              '<p class="legacy-first-paint">Текст</p></main></body></html>')
    request = Request({
        "type": "http", "method": "GET", "path": "/studio/team",
        "headers": [], "scheme": "https", "server": ("servgo.ru", 443),
        "query_string": b"",
    })
    rendered = render_v4(legacy, request, None, "/studio?design=classic")
    marker = ".legacy-first-paint{color:red}"
    assert rendered.count(marker) == 1
    assert rendered.index(marker) < rendered.index("/studio/assets/growth-servgo-air.css")
    assert '<p class="legacy-first-paint">Текст</p>' in rendered


def test_daily_drawer_closed_state_has_no_outer_shadow_and_focus_is_inset():
    css = (ASSETS / "growth-daily.css").read_text(encoding="utf-8")
    closed = css.split(".sg-daily-drawer {", 1)[1].split("}", 1)[0]
    assert "box-shadow:none" in closed
    assert "visibility:hidden" in closed
    assert ".sg-daily-handle:focus-visible{outline:none;box-shadow:none}" in css
    assert ".sg-daily-handle:focus-visible .sg-daily-tab{box-shadow:inset" in css


def test_soft_studio_theme_is_scoped_and_keeps_canonical_air_tokens():
    adapter = (ASSETS / "growth-servgo-air.css").read_text(encoding="utf-8")
    tokens = (ASSETS / "servgo-soft-tokens.css").read_text(encoding="utf-8")
    air = (ASSETS / "servgo-air-tokens.css").read_text(encoding="utf-8")
    assert 'html[data-theme]:has(body[data-growth-design="v4"])' in tokens
    assert 'html[data-theme="dark"]:has(body[data-growth-design="v4"])' in tokens
    assert 'html[data-theme][data-servgo-soft]' in tokens
    assert 'html[data-theme="dark"][data-servgo-soft]' in tokens
    assert '--s-bg: #f2f2f7' in tokens
    assert '--s-bg: #101620' in tokens
    assert '--sg-chevron-size: 14px' in tokens
    assert '--sg-chevron-opacity: .65' in tokens
    assert "stroke-width='1.5'" in tokens
    assert '--s-bg: #f2f2f7' not in adapter and '--s-bg: #f2f2f7' not in air
    assert '--s-bg: #ffffff' in air and '--s-bg: #111a29' in air
    assert '@media (forced-colors:active)' in adapter
    assert 'appearance: auto' in adapter


def test_soft_palette_matches_bookingbot_admin_and_client_contract():
    """Neutral/accent contract compared with BookingBot main 6324dc5 (both PWA portals)."""
    import re
    css = (ASSETS / "servgo-soft-tokens.css").read_text(encoding="utf-8")
    keys = ('s-bg','s-surface','s-surface-2','s-surface-3','s-text','s-text-2',
            's-muted','s-muted-2','s-line','s-line-2','s-accent','s-accent-press',
            's-accent-ink','s-accent-soft','sg-soft-primary')
    expected = (
        ('#f2f2f7','#ffffff','#e9e9ef','#e0e2e9','#191b22','#424854',
         '#565d6b','#5b6270','#e5e5ec','#d7d9e2','#1764d5','#1255bb',
         '#ffffff','#e4edfc','#1764d5'),
        ('#101620','#222b39','#293342','#364253','#f7f7fa','#d3dce9',
         '#aeb9ca','#9aa8bd','#303b4b','#3c485b','#91bfff','#a2c6ff',
         '#101620','#344a68','#448bf5'),
    )
    for block, palette in zip(css.split('}')[:2], expected, strict=True):
        colors = dict(re.findall(r'--([\w-]+):\s*(#[0-9a-f]{6})\s*;', block))
        assert tuple(colors[key] for key in keys) == palette


def test_soft_shared_route_geometry_uses_spacing_tokens_and_scoped_controls():
    css = (ASSETS / "servgo-soft-tokens.css").read_text(encoding="utf-8") + (ASSETS / "growth-servgo-air.css").read_text(encoding="utf-8")
    for fragment in (
        '--sg-soft-space-xs: 4px', '--sg-soft-space-sm: 8px',
        '--sg-soft-space-md: 12px', '--sg-soft-space-lg: 16px',
        '--sg-soft-touch: 44px',
        '.route-content :where(.sg-surface,.panel,.card,.section,.settings-card)',
        'padding: var(--sg-soft-panel-inset)',
        'margin-block-end: var(--sg-soft-space-lg)',
        '.route-content :where(.sg-choice):has(input:focus-visible)',
        'min-height: var(--sg-soft-touch)',
    ):
        assert fragment in css, fragment


def test_soft_route_heading_actions_are_not_scoped_to_route_content():
    css = (ASSETS / "growth-servgo-air.css").read_text(encoding="utf-8")
    assert 'body[data-growth-design="v4"]:where(:not(:has(.sg-create-screen))) :where(.route-page-head) .route-actions :where(a.btn,button.btn)' in css
    assert 'body[data-growth-design="v4"]:where(:not(:has(.sg-create-screen))) :where(#main) > .route-page-head:where(:has(> .route-actions))' in css
    assert 'body[data-growth-design="v4"]:where(:not(:has(.sg-create-screen))) :where(#main) > .route-page-head h1' in css
    assert 'min-inline-size: var(--sg-soft-touch)' in css


def test_create_keeps_approved_geometry_separate_from_generic_soft_polish():
    import re

    css = (ASSETS / "growth-servgo-air.css").read_text(encoding="utf-8")
    scope = 'body[data-growth-design="v4"]:where(:not(:has(.sg-create-screen)))'
    shared = css.split("/* Shared route geometry.", 1)[1].split('body[data-growth-design="v4"] :is(.route-content,.sg-create-screen) :is(.btn,.sg-choice)', 1)[0]
    polish = css.split("/* ServGo Soft: one surface per semantic group.", 1)[1].split("/* Owner-only Tune retains", 1)[0]
    for block in (shared, polish):
        assert scope in block
        assert 'body[data-growth-design="v4"] ' not in block
    # The previously approved 4/8px inset crowded the labels on mobile.
    # Keep one shared 12px horizontal inset instead of a narrow override.
    video_settings = re.findall(r'#sg-create-video-settings\s*\{([^}]*)\}', css)
    assert any('padding: var(--sg-soft-space-xs) var(--sg-soft-space-md);' in block for block in video_settings)
    assert not any(re.search(r'padding-inline:\s*[48]px', block) for block in video_settings)
    assert '.sg-create-screen:not([data-video-mode="true"][data-formats-expanded="false"]) .sg-create-format small {display: none}' not in css
