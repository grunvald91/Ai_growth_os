"""Real Chromium verification: bilingual speech, fresh worker offline, zero voice POSTs."""
from __future__ import annotations

import hashlib
import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.request import urlopen

from playwright.sync_api import sync_playwright
from app.voice.tinyasr_assets import ASSETS, REVISION, asset_path
from check_tinyasr_runtime import URL, SHA

ROOT = Path(__file__).resolve().parents[1]
ASSET_DIR = ROOT / "app/api/assets"


def main():
    with urlopen(URL, timeout=30) as response:
        fixture = response.read(300045)
    assert len(fixture) == 300044 and hashlib.sha256(fixture).hexdigest() == SHA
    english_url = ("https://raw.githubusercontent.com/openai/whisper/"
                   "86098128c0b4f24f0e2aa2994de830614b474227/tests/jfk.flac")
    with urlopen(english_url, timeout=30) as response:
        english = response.read(2_000_000)
    blob = b"blob %d\0" % len(english) + english
    assert hashlib.sha1(blob).hexdigest() == "e44b7c13897eae7f78beb220c61fe77429a3961d"
    files = {name: asset_path(name) for name in ASSETS}
    files["worker.js"] = ASSET_DIR / "tinyasr-worker.js"
    posts, downloads = [], []
    prefix = f"/studio/voice/tinyasr/{REVISION}/"

    class Handler(BaseHTTPRequestHandler):
        def log_message(self, *_):
            pass

        def send(self, content, mime):
            self.send_response(200)
            self.send_header("Content-Type", mime)
            self.send_header("Content-Length", str(len(content)))
            self.end_headers()
            self.wfile.write(content)

        def do_GET(self):
            if self.path == "/":
                self.send(b'<script src="/client.js"></script>', "text/html")
            elif self.path == "/client.js":
                self.send((ASSET_DIR / "tinyasr-client.js").read_bytes(), "application/javascript")
            elif self.path == "/english.flac":
                self.send(english, "audio/flac")
            elif self.path == "/sample.wav":
                self.send(fixture, "audio/wav")
            elif self.path.startswith(prefix) and (name := self.path[len(prefix):]) in files:
                downloads.append(name)
                mime = "application/javascript" if name.endswith(".js") else "application/wasm" if name.endswith(".wasm") else "application/octet-stream"
                self.send(files[name].read_bytes(), mime)
            else:
                self.send_error(404)

        def do_POST(self):
            posts.append(self.path)
            self.send_error(405)

    server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    try:
        with sync_playwright() as pw:
            browser = pw.chromium.launch(headless=True)
            page = browser.new_page()
            page.goto(f"http://127.0.0.1:{server.server_port}")
            russian = page.evaluate("""async () => {
                const audio = await (await fetch('/sample.wav')).blob();
                const result = await ServGoTinyASR.transcribe(audio);
                ServGoTinyASR.setLanguage('en');
                return result.text;
            }""")
            assert 'марс' in russian.casefold() and 'москвы' in russian.casefold()
            assert sorted(downloads) == sorted(files)
            page.reload()
            page.evaluate("""async () => {
                window.audio = await (await fetch('/english.flac')).blob();
                if (ServGoTinyASR.getLanguage() !== 'en') throw Error('Language lost');
            }""")
            page.context.set_offline(True)
            transcript = page.evaluate("async () => (await ServGoTinyASR.transcribe(window.audio)).text")
            assert "country" in transcript.casefold() and "american" in transcript.casefold()
            assert sorted(downloads) == sorted(files)
            browser.close()
        assert not posts, posts
        print("CHROMIUM_TINYASR_RU_EN_COLD_WORKER_OFFLINE_NO_POST_OK")
    finally:
        server.shutdown()
        server.server_close()
        thread.join()


if __name__ == "__main__":
    main()
