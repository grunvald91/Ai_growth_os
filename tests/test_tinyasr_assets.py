"""No network in ordinary unit tests: verify pinning, corruption and atomic writes."""
from io import BytesIO
from pathlib import Path
import hashlib
import pytest
from app.voice import tinyasr_assets as assets


def test_asset_verifies_download_and_reuses_cache(tmp_path, monkeypatch):
    data = b"abc"
    monkeypatch.setattr(assets, "ASSETS", {"sample": ("models/sample", 3, hashlib.sha256(data).hexdigest())})
    calls = []
    def fetch(url, timeout):
        calls.append(url)
        return BytesIO(data)
    monkeypatch.setattr(assets, "urlopen", fetch)
    path = assets.asset_path("sample", tmp_path)
    assert path.read_bytes() == data and assets.asset_path("sample", tmp_path) == path
    assert len(calls) == 1 and assets.REVISION in calls[0]
    with pytest.raises(KeyError):
        assets.asset_path("../secret", tmp_path)


def test_corrupt_download_is_not_published(tmp_path, monkeypatch):
    monkeypatch.setattr(assets, "ASSETS", {"sample": ("models/sample", 3, "0" * 64)})
    monkeypatch.setattr(assets, "urlopen", lambda *args, **kwargs: BytesIO(b"abc"))
    with pytest.raises(ValueError, match="checksum"):
        assets.asset_path("sample", tmp_path)
    assert list((tmp_path / assets.REVISION).iterdir()) == []
