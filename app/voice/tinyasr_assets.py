"""Immutable, hash-verified assets from the Apache-2.0 TinyASR upstream.

Only these public model files can be fetched. Audio never passes through this module.
A per-process lock and atomic rename prevent partially downloaded files being served.
"""
from __future__ import annotations

import hashlib
import os
import tempfile
import threading
from pathlib import Path
from urllib.request import urlopen

REVISION = "388ffb2eb7d3ba39d9c6b39272f2d6a47b1dc454"
MODEL_NAME = "tinyasr-en-ru-uk"
ASSETS = {
    "tinyasr.wasm": ("web/tinyasr.wasm", 885977, "feaf674f85b66ff80243397f3c10f103d5eef92ffae277490601ea45af2eb0e7"),
    "en-ru-uk.tzf.gz": ("models/en-ru-uk.tzf.gz", 33400935, "5215d4e6c90b9c119f1267862d83833ba5b6ea9c28c5df4ebefe4265e26f2f53"),
    "silero_vad.onnx.gz": ("models/silero_vad.onnx.gz", 1936861, "4f4fd094f7d05a852d037c5c190c91fd2c0b87047f4f788da63ad7322e7fbc13"),
    "tinypar.tpar.gz": ("models/tinypar.tpar.gz", 714848, "e8b35212b43fd673de7fd86ced813fe44a2b126132a52b1c394d227e04917f4c"),
}
_LOCK = threading.Lock()
_VERIFIED: set[Path] = set()


def asset_path(name: str, cache: Path | None = None) -> Path:
    relative, size, sha = ASSETS[name]  # never accept a caller-supplied path or URL
    root = cache or Path(os.environ.get("VOICE_TINYASR_CACHE", "/tmp/servgo-tinyasr-assets"))
    target = root / REVISION / name
    with _LOCK:
        target.parent.mkdir(parents=True, exist_ok=True, mode=0o700)
        if target.is_file() and target.stat().st_size == size:
            with target.open("rb") as cached:
                matches = target in _VERIFIED or hashlib.file_digest(cached, "sha256").hexdigest() == sha
            if matches:
                _VERIFIED.add(target)
                return target
        url = f"https://raw.githubusercontent.com/dkaraush/tinyasr/{REVISION}/{relative}"
        tmp = None
        try:
            with tempfile.NamedTemporaryFile(dir=target.parent, delete=False) as out:
                tmp = Path(out.name)
                h = hashlib.sha256()
                received = 0
                with urlopen(url, timeout=30) as response:
                    while chunk := response.read(1024 * 1024):
                        received += len(chunk)
                        if received > size:
                            raise ValueError("Unexpected TinyASR asset length")
                        h.update(chunk)
                        out.write(chunk)
                if received != size or h.hexdigest() != sha:
                    raise ValueError("TinyASR asset checksum mismatch")
            os.replace(tmp, target)
            _VERIFIED.add(target)
            return target
        finally:
            if tmp is not None:
                tmp.unlink(missing_ok=True)
