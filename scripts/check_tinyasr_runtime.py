"""Actual local WASM model smoke, no paid calls, credentials or customer data."""
import hashlib
from pathlib import Path
import subprocess
import tempfile
from urllib.request import urlopen

from app.voice.tinyasr import _local
from app.voice.tinyasr_assets import ASSETS, asset_path, MODEL_NAME

# Public ASR test file, not embedded in or redistributed by ServGo.
# Source: https://github.com/sovse/Rus-SpeechRecognition-LSTM-CTC-VoxForge
URL = ("https://raw.githubusercontent.com/sovse/Rus-SpeechRecognition-LSTM-CTC-VoxForge/"
       "0ada9aa5d037622faade81ce1a9a0136cb17e849/test.wav")
SHA = "fb687b367d63f0a26b5ed6ff5a0c03bbb53f2eb0dcd51d59141d7ffe25ce1b8f"


def main():
    with urlopen(URL, timeout=30) as response:
        fixture = response.read(300045)
    assert len(fixture) == 300044 and hashlib.sha256(fixture).hexdigest() == SHA
    with tempfile.TemporaryDirectory() as tmp:
        pcm = Path(tmp) / "sample.f32"
        subprocess.run(["ffmpeg", "-v", "error", "-f", "wav", "-i", "pipe:0",
                        "-f", "f32le", "-ac", "1", "-ar", "16000", str(pcm)],
                       input=fixture, check=True)
        local = _local(fixture, "ru")
        assert local.model == MODEL_NAME and local.cost_usd == 0
        assert "марс" in local.text.casefold() and "москвы" in local.text.casefold()
        # Verify the exact browser adapter on the same weights and sample.
        files = [str(asset_path(name)) for name in ASSETS]
        worker = Path(__file__).resolve().parents[1] / "app/api/assets/tinyasr-worker.js"
        js = """
const fs=require('node:fs'),z=require('node:zlib'),assert=require('node:assert/strict');
const [worker,pcm,wasm,weights,vad,para]=process.argv.slice(1);
const e=require(worker), unzip=p=>z.gunzipSync(fs.readFileSync(p));
(async()=>{ await e.init(fs.readFileSync(wasm),unzip(weights),unzip(vad),unzip(para));
const b=fs.readFileSync(pcm), samples=new Float32Array(b.buffer,b.byteOffset,b.byteLength/4);
const text=e.recognize(samples,'ru').toLowerCase();
assert(text.includes('марс')&&text.includes('москвы'));assert.equal(e.recognize(new Float32Array(48000),'ru'),'');
console.log('BROWSER_WASM_RUSSIAN_AND_SILENCE_OK');
})().catch(()=>process.exit(1));
"""
        subprocess.run(["node", "-e", js, str(worker), str(pcm), *files], check=True, timeout=90)
    print("SERVER_WASM_RUSSIAN_OK_ZERO_STT_COST")


if __name__ == "__main__":
    main()
