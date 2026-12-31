"""Real Chromium verification: decode public Russian speech, post only text."""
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
    files = {name: asset_path(name) for name in ASSETS}
    files["worker.js"] = ASSET_DIR / "tinyasr-worker.js"
    posts = []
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
                self.send(b"""<script src="/client.js"></script><script>
                    window.ServGoNetwork={writeJson:async(url,opt)=>{
                        const r=await fetch(url,{method:"POST",body:opt.body});
                        return r.json();
                    }}</script>""", "text/html")
            elif self.path == "/client.js":
                self.send((ASSET_DIR / "tinyasr-client.js").read_bytes(), "application/javascript")
            elif self.path == "/sample.wav":
                self.send(fixture, "audio/wav")
            elif self.path.startswith(prefix) and (name := self.path[len(prefix):]) in files:
                mime = "application/javascript" if name.endswith(".js") else "application/wasm" if name.endswith(".wasm") else "application/octet-stream"
                self.send(files[name].read_bytes(), mime)
            else:
                self.send_error(404)

        def do_POST(self):
            length = int(self.headers.get("Content-Length", "0"))
            assert length < 1000000
            body = self.rfile.read(length)
            posts.append((self.path, b'name="audio"' in body, b'name="raw_text"' in body, "марс" in body.decode("utf-8", errors="ignore").casefold()))
            self.send(b'{"text":"ok"}', "application/json")

    server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    try:
        with sync_playwright() as pw:
            browser = pw.chromium.launch(headless=True)
            page = browser.new_page()
            page.goto(f"http://127.0.0.1:{server.server_port}")
            data = page.evaluate("""async () => {
                const f=new FormData();
                f.set("audio",await (await fetch("/sample.wav")).blob(),"sample.wav");
                f.set("duration_ms","9375");
                return window.ServGoTinyASR.dictate("/studio/voice/dictate",f,{});
            }""")
            assert data["text"] == "ok"
            browser.close()
        assert posts == [("/studio/voice/local-text", False, True, True)], posts
        print("CHROMIUM_REAL_RUSSIAN_ASR_TEXT_ONLY_OK")
    finally:
        server.shutdown()
        server.server_close()
        thread.join()


if __name__ == "__main__":
    main()
