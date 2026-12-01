from app.api.pwa_core import attach_pwa_core, pwa_document_path


def test_canonical_full_document_gets_shared_core_and_metadata_once():
    page = '<html><head><title>Studio</title></head><body>content</body></html>'
    result = attach_pwa_core(page, canonical=True)
    assert 'src="/pwa-core.js"' in result
    assert 'href="/manifest.webmanifest"' in result
    assert 'href="/apple-touch-icon.png"' in result
    assert 'viewport-fit=cover' in result
    assert '<body>content</body>' in result
    assert attach_pwa_core(result, canonical=True) == result


def test_existing_metadata_is_preserved_without_duplicate():
    page = '<html><head><link rel="manifest" href="/manifest.webmanifest"><meta name="theme-color" content="#111111"><meta name="viewport" content="width=device-width"></head></html>'
    result = attach_pwa_core(page, canonical=True)
    assert result.count('rel="manifest"') == 1
    assert result.count('name="viewport"') == 1
    assert 'content="#111111"' in result


def test_legacy_partial_or_conflicting_documents_not_modified():
    for page, canonical in [
        ('<head></head>', False),
        ('<div>fragment</div>', True),
        ('<html><head><link rel="manifest" href="/other.webmanifest"></head></html>', True),
        ('<html><head><link rel="manifest" href="/manifest.webmanifest"><link rel="manifest" href="/manifest.webmanifest"></head></html>', True),
    ]:
        assert attach_pwa_core(page, canonical=canonical) == page


def test_script_and_comment_do_not_confuse_actual_head_end():
    page = '<html>\n<head><!-- </head> --><script>const text = "</head>";</script>\n</head><body></body></html>'
    result = attach_pwa_core(page, canonical=True)
    assert '<script>const text = "</head>";</script>' in result
    assert result.index('src="/pwa-core.js"') > result.index('</script>')
    assert result.endswith('</head><body></body></html>')


def test_oauth_api_files_and_preview_are_excluded():
    for path in [
        '/studio/sso', '/studio/sso/create', '/studio/login',
        '/studio/social/vk/callback', '/studio/social/vk/group-callback',
        '/studio/integrations/instagram/oauth/callback',
        '/studio/api/ai-chat/files/123', '/studio/design-preview',
        '/studio/assets/app.js', '/studio-other',
    ]:
        assert not pwa_document_path(path)
    for path in ['/studio', '/studio/chat', '/studio/team', '/studio/tune', '/intelligence']:
        assert pwa_document_path(path)


def test_existing_viewport_gets_safe_area_and_shared_css_once():
    page = '<html><head><title>строка\u2028вторая</title>\n<meta name="viewport" content="width=device-width,initial-scale=1"></head><body>Studio</body></html>'
    result = attach_pwa_core(page, canonical=True)
    assert 'content="width=device-width,initial-scale=1,viewport-fit=cover"' in result
    assert result.count('href="/pwa-controls.css"') == 1
    assert result.endswith('</head><body>Studio</body></html>')
    assert attach_pwa_core(result, canonical=True) == result
    assert attach_pwa_core(page, canonical=False) == page


def test_preexisting_viewport_fit_is_not_duplicated():
    page = '<html><head><meta name="viewport" content="width=device-width,viewport-fit=cover"></head><body></body></html>'
    result = attach_pwa_core(page, canonical=True)
    assert result.count('viewport-fit=cover') == 1
    assert result.count('href="/pwa-controls.css"') == 1
