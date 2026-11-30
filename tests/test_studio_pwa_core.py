from app.api.pwa_core import attach_pwa_core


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
        ('<head><link rel="manifest" href="/other.webmanifest"></head>', True),
        ('<head><link rel="manifest" href="/manifest.webmanifest"><link rel="manifest" href="/manifest.webmanifest"></head>', True),
    ]:
        assert attach_pwa_core(page, canonical=canonical) == page
