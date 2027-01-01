"""Legacy media cache and relay tests; no credentials or network."""
import ast
import asyncio
import hashlib
import logging
import os
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock, patch

import aiohttp
from aiohttp import web
import pytest


SERVER = Path(__file__).resolve().parents[1] / "webapp" / "server.py"
ENV = "LEGACY_WEB_TELEGRAM_HTTP_PROXY"
PROXY = "http://fake-user:fake-password@127.0.0.1:8891"


def load_handler(tmp_path):
    # Execute the actual production functions without importing bot/DB startup.
    tree = ast.parse(SERVER.read_text(encoding="utf-8"))
    selected = [
        node for node in tree.body
        if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef))
        and node.name in {"_legacy_telegram_media_proxy", "api_media_proxy"}
    ]
    assert len(selected) == 2
    scope = {
        "os": os,
        "hashlib": hashlib,
        "web": web,
        "logger": logging.getLogger(__name__),
        "BOT_TOKEN": "synthetic-test-token",
        "__file__": str(tmp_path / "server.py"),
    }
    exec(compile(ast.Module(body=selected, type_ignores=[]), str(SERVER), "exec"), scope)
    return scope["api_media_proxy"]


def response_context(*, data=None, body=None, status=200):
    response = SimpleNamespace(json=AsyncMock(return_value=data), read=AsyncMock(return_value=body), status=status)
    context = MagicMock()
    context.__aenter__.return_value = response
    return context


@pytest.mark.parametrize("proxy", [PROXY, None])
def test_miss_uses_same_explicit_transport_for_metadata_and_video(tmp_path, monkeypatch, proxy):
    monkeypatch.delenv(ENV, raising=False)
    if proxy:
        monkeypatch.setenv(ENV, proxy)
    handler = load_handler(tmp_path)
    request = SimpleNamespace(match_info={"file_id": "sample-file"})
    session = MagicMock()
    session.get.side_effect = [
        response_context(data={"ok": True, "result": {"file_path": "videos/file.mp4", "file_size": 4}}),
        response_context(body=b"test"),
    ]
    with patch.object(aiohttp, "ClientSession") as constructor:
        constructor.return_value.__aenter__.return_value = session
        result = asyncio.run(handler(request))
    constructor.assert_called_once_with(trust_env=False)
    assert result.status == 200 and result.body == b"test"
    assert result.content_type == "video/mp4"
    assert result.headers["Cache-Control"] == "public, max-age=86400"
    assert len(session.get.call_args_list) == 2
    for call in session.get.call_args_list:
        assert call.args[0].startswith("https://api.telegram.org/")
        assert call.kwargs == {"proxy": proxy, "allow_redirects": False}
    cache = tmp_path / "static" / "media_cache" / (hashlib.md5(b"sample-file").hexdigest() + ".mp4")
    assert cache.read_bytes() == b"test"


def test_cache_hit_ignores_invalid_proxy_and_network(tmp_path, monkeypatch):
    monkeypatch.setenv(ENV, "socks5://invalid:8891")
    handler = load_handler(tmp_path)
    cache_dir = tmp_path / "static" / "media_cache"
    cache_dir.mkdir(parents=True)
    (cache_dir / (hashlib.md5(b"sample").hexdigest() + ".webm")).write_bytes(b"cached")
    with patch.object(aiohttp, "ClientSession") as constructor:
        result = asyncio.run(handler(SimpleNamespace(match_info={"file_id": "sample"})))
    constructor.assert_not_called()
    assert isinstance(result, web.FileResponse)
    assert result.headers["Content-Type"] == "video/webm"
    assert result.headers["Cache-Control"] == "public, max-age=86400"


@pytest.mark.parametrize("invalid", [
    "socks5://127.0.0.1:8891",
    "http://fake-user:fake-password@127.0.0.1",
    "http://127.0.0.1:8891/path",
    "http://127.0.0.1:8891?secret=foo",
])
def test_invalid_proxy_fails_closed_and_redacts(tmp_path, monkeypatch, caplog, invalid):
    monkeypatch.setenv(ENV, invalid)
    handler = load_handler(tmp_path)
    with patch.object(aiohttp, "ClientSession") as constructor:
        result = asyncio.run(handler(SimpleNamespace(match_info={"file_id": "sample"})))
    constructor.assert_not_called()
    assert result.status == 500
    assert invalid not in caplog.text
    assert "fake-password" not in caplog.text


def test_proxy_failure_does_not_retry_direct_or_leak_secret(tmp_path, monkeypatch, caplog):
    monkeypatch.setenv(ENV, PROXY)
    handler = load_handler(tmp_path)
    session = MagicMock()
    session.get.side_effect = RuntimeError("synthetic-test-token fake-password")
    with patch.object(aiohttp, "ClientSession") as constructor:
        constructor.return_value.__aenter__.return_value = session
        result = asyncio.run(handler(SimpleNamespace(match_info={"file_id": "sample"})))
    assert result.status == 500
    assert session.get.call_count == 1
    assert session.get.call_args.kwargs["proxy"] == PROXY
    assert "synthetic-test-token" not in caplog.text
    assert "fake-password" not in caplog.text
