"""Experimental dialogue staging, with the original SOL-02 clock as the only clock."""
import argparse
from array import array
import hashlib
import json
import math
from pathlib import Path
import re
import subprocess
import sys
import wave

SR = 48000
FPS = 24
SPF = SR // FPS
FRAMES = 360
MAX_RATE = 1.18
SAFE_ID = re.compile(r"[a-z0-9][a-z0-9-]{0,62}\Z")
FIXTURE = Path(__file__).resolve().parents[1] / "sol02/fixtures/not-today.json"
DIRECTION = Path(__file__).with_name("direction.json")


class TooLong(ValueError):
    def __init__(self, name, actual, available):
        self.fragment = name
        self.actual_samples = actual
        self.available_samples = available
        super().__init__(f"{name}: {actual / SR:.3f}s for {available / SR:.3f}s; shorten this line (no speech was truncated)")


def json_write(path, data):
    path.write_text(json.dumps(data, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")


def safe_id(identifier):
    if not isinstance(identifier, str) or not SAFE_ID.fullmatch(identifier):
        raise ValueError("Invalid identifier")
    return identifier


def validate_direction(doc, contract, direction):
    if direction.get("version") != 1 or set(direction) != {"version", "voices", "expressions"}:
        raise ValueError("Unsupported direction schema")
    speakers = {safe_id(s["id"]): s for s in contract["speakers"]}
    actors = {safe_id(o["id"]) for o in doc["world"]["objects"] if o["kind"] == "actor"}
    phrases = {safe_id(s["id"]): s for s in contract["speech"]}
    if set(direction["voices"]) != set(phrases):
        raise ValueError("Every accepted line needs exactly one voice direction")
    for identifier, v in direction["voices"].items():
        if set(v) != {"window", "emotion", "style"} or v["emotion"] not in {"neutral", "afraid", "disappointed", "surprised"}:
            raise ValueError("Voice direction contains an unsupported field")
        w = v["window"]
        if not isinstance(w, list) or len(w) != 2 or not all(type(i) is int for i in w):
            raise ValueError("Invalid scene bounds")
        if not 0 <= w[0] <= phrases[identifier]["start"] < phrases[identifier]["end"] <= w[1] <= FRAMES:
            raise ValueError("Voice window does not cover SOL-02 phrase")
        if v["style"] not in {"narrate", "alert", "sigh", "neutral"}:
            raise ValueError("Unknown voice style")
    for aid, cues in direction["expressions"].items():
        if aid not in actors or not isinstance(cues, list) or len(cues) > 80:
            raise ValueError("Expression targets an unknown actor or exceeds limit")
        for c in cues:
            if set(c) != {"anchor", "offset", "duration", "emotion", "intensity", "gaze", "blink"}:
                raise ValueError("Expression contains an unsupported field")
            anchor = c["anchor"]
            if type(anchor) is not int:
                if anchor not in phrases or speakers[phrases[anchor]["speaker"]].get("actor") != aid:
                    raise ValueError("An expression may only attach to the same actor's voice")
            elif not 0 <= anchor < FRAMES:
                raise ValueError("Expression outside film")
            if (type(c["offset"]) is not int or abs(c["offset"]) > 48 or
                type(c["duration"]) is not int or not 1 <= c["duration"] <= 120 or
                c["emotion"] not in {"neutral", "surprised", "afraid", "disappointed"} or
                type(c["intensity"]) not in {int, float} or not 0 <= c["intensity"] <= 1 or
                type(c["blink"]) is not bool or not isinstance(c["gaze"], list) or len(c["gaze"]) != 2 or
                any(type(x) not in {int, float} or not -1 <= x <= 1 for x in c["gaze"])):
                raise ValueError("Expression values outside allowed limits")
    return actors, speakers


def write_wav(path, samples):
    if sys.byteorder != "little":
        samples = array("h", samples)
        samples.byteswap()
    with wave.open(str(path), "wb") as fd:
        fd.setparams((1, 2, SR, 0, "NONE", "not compressed"))
        fd.writeframes(samples.tobytes())


def ff_samples(path, rate=None):
    raw = None
    if rate is None:
        # Native mono PCM needs no subprocess; keeps fixtures fully autonomous.
        with wave.open(str(path), "rb") as fd:
            if (fd.getnchannels(), fd.getsampwidth(), fd.getframerate(), fd.getcomptype()) == (1, 2, SR, "NONE"):
                raw = fd.readframes(fd.getnframes())
    if raw is None:
        cmd = ["ffmpeg", "-nostdin", "-v", "error", "-i", str(path)]
        if rate is not None:
            cmd += ["-af", f"atempo={rate:.7f}"]
        raw = subprocess.run(cmd + ["-map", "0:a:0", "-ar", str(SR), "-ac", "1", "-f", "s16le", "-"],
                             capture_output=True, timeout=30, check=True).stdout
    data = array("h")
    data.frombytes(raw)
    if sys.byteorder != "little":
        data.byteswap()
    return data


def gain(samples, peak_target=23000):
    peak = max((abs(n) for n in samples), default=0)
    if not 120 <= peak <= 32768:
        raise ValueError("Missing or unusably quiet audio")
    k = min(4, peak_target / peak)
    return array("h", (round(x * k) for x in samples))


def choose_slot(identifier, n, nominal_start, window):
    earliest, latest = (window[0] * SPF, window[1] * SPF)
    occupied = math.ceil(n / SPF) * SPF
    if occupied > latest - earliest:
        raise TooLong(identifier, n, latest - earliest)
    return min(nominal_start * SPF, latest - occupied)


def measure_wav(path):
    if path.stat().st_size > 4_000_000:
        raise ValueError("Provider output exceeds storage limit")
    with wave.open(str(path), "rb") as fd:
        n, sr = fd.getnframes(), fd.getframerate()
        if not 0 < n <= sr * 12:
            raise ValueError("Provider output exceeds twelve seconds or is empty")
    return n / sr


def prepare_audio(path, identifier, clip, direction, out):
    raw_duration = measure_wav(path)
    samples = ff_samples(path)
    original_samples = len(samples)
    slots = (direction["window"][1] - direction["window"][0]) * SPF
    rate = 1.
    if len(samples) > slots:
        required = len(samples) / max(1, slots - round(.025 * SR))
        if required > MAX_RATE:
            raise TooLong(identifier, len(samples), slots)
        rate = required
        samples = ff_samples(path, rate)  # all audio, no atrim; pitch-preserving temporal scaling
    start = choose_slot(identifier, len(samples), clip["start"], direction["window"])
    samples = gain(samples)
    write_wav(out / f"line-{identifier}.wav", samples)
    return (samples, {"lineId": identifier, "text": clip["text"], "speaker": clip["speaker"],
                      "startSample": start, "endSample": start + len(samples), "startFrame": start // SPF,
                      "endFrameExclusive": math.ceil((start + len(samples)) / SPF),
                      "providerDurationSeconds": raw_duration, "providerDecodedSamples48k": original_samples,
                      "durationSeconds": len(samples) / SR, "atempo": round(rate, 7),
                      "providerWavSha256": hashlib.sha256(path.read_bytes()).hexdigest(),
                      "timestampPrecision": "phrase; no word or phoneme alignment",
                      "timingSource": "decoded PCM sample count shifted onto the SOL-02 frame clock"})


def acoustic(samples, f):
    # This is acoustic shape estimation, not a phoneme recognizer. Use only decoded actor PCM.
    chunk = samples[max(0, f * SPF):min(len(samples), (f + 1) * SPF)]
    if not chunk:
        return (0., 0., 0.)
    rms = math.sqrt(sum(x * x for x in chunk) / len(chunk))
    zc = sum((x < 0) != (y < 0) for x, y in zip(chunk, chunk[1:])) / len(chunk)
    low = 0.
    sum_low = 0.
    for x in chunk:
        low += .105 * (x - low)  # roughly 850 Hz at 48 kHz
        sum_low += low * low
    return (rms, zc, math.sqrt(sum_low / len(chunk)) / max(1., rms))


def visemes(samples):
    features = [acoustic(samples, f) for f in range(math.ceil(len(samples) / SPF))]
    sorted_rms = sorted(r for r, _, _ in features)
    scale = max(450., sorted_rms[int((len(sorted_rms) - 1) * .88)])
    out = []
    for i, (rms, zc, low) in enumerate(features):
        level = rms / scale
        if rms < 115 or level < .060:
            shape, strength = "closed", 0.
        else:
            local = (level * .74 + (features[i - 1][0] / scale * .13 if i else 0)
                     + (features[i + 1][0] / scale * .13 if i + 1 < len(features) else 0))
            strength = min(1., max(.17, math.sqrt(local) * .84))
            if level < .26 or zc > .14:
                shape = "ajar"
            elif low > .745 and zc < .077 and level < 1.25:
                shape = "round"
            elif level > .84:
                shape = "wide"
            else:
                shape = "open"
        out.append({"mouth": shape, "strength": round(strength, 4), "rms": round(rms, 1),
                    "voicingRatio": round(low, 4), "zeroCrossRate": round(zc, 5)})
    return out


def smooth(x):
    x = min(1., max(0., x))
    return x * x * (3 - 2 * x)


def expression_at(cues, frames_by_id, f):
    intensity = blink = 0.
    emotion = "neutral"
    gx = gy = 0.
    for c in cues:
        a = c["anchor"] if type(c["anchor"]) is int else frames_by_id[c["anchor"]]
        u = (f - a - c["offset"]) / c["duration"]
        if not 0 <= u < 1:
            continue
        envelope = smooth(u / .22) * smooth((1 - u) / .23)
        strength = c["intensity"] * envelope
        if c["blink"]:
            blink = max(blink, math.sin(math.pi * u) ** 2 * c["intensity"])
        if strength > intensity:
            intensity, emotion = strength, c["emotion"]
        gx += c["gaze"][0] * envelope
        gy += c["gaze"][1] * envelope
    clamp = lambda x: round(min(1., max(-1., x)), 4)
    return {"emotion": emotion, "intensity": round(intensity, 4),
            "gaze": [clamp(gx), clamp(gy)], "blink": round(blink, 4)}


def stage(doc, direction, voice_dir, out):
    if doc["fps"] != FPS or doc["frames"] != FRAMES:
        raise ValueError("Accepted timeline format does not match the renderer")
    contract = doc["dialogue"]
    actors, speakers = validate_direction(doc, contract, direction)
    pcm = {s: array("i", [0]) * (SPF * FRAMES) for s in speakers}
    masks = {s: [] for s in speakers}
    book = []
    indexes = {}
    moves = {aid: {} for aid in sorted(actors)}
    acoustics = {}
    for clip in contract["speech"]:
        identifier = safe_id(clip["id"])
        samples, row = prepare_audio(voice_dir / f"{identifier}.wav", identifier, clip,
                                     direction["voices"][identifier], out)
        speaker = clip["speaker"]
        low, high = row["startSample"], row["endSample"]
        if any(low < b and high > a for a, b in masks[speaker]):
            raise ValueError("A speaker cannot emit overlapping clips")
        masks[speaker].append((low, high))
        speaker_track = pcm[speaker]
        for j, v in enumerate(samples, low):
            speaker_track[j] += v
        indexes[identifier] = row["startFrame"]
        actor = speakers[speaker].get("actor")
        row["actor"] = actor
        row["emotion"] = direction["voices"][identifier]["emotion"]
        book.append(row)
        if actor is not None:
            shapes = visemes(samples)
            acoustics[identifier] = shapes
            for j, mouth in enumerate(shapes, row["startFrame"]):
                if j in moves[actor]:
                    raise ValueError("An actor has two voices at the same time")
                moves[actor][j] = {"mouth": mouth["mouth"], "strength": mouth["strength"], "lineId": identifier}
    for speaker, samples in pcm.items():
        write_wav(out / f"voice-{speaker}.wav", array("h", samples))
    combined = array("i", (sum(row) for row in zip(*pcm.values())))
    k = min(1.0, 26500 / max(1., max(abs(n) for n in combined)))
    write_wav(out / "dialogue-mix.wav", array("h", (round(v * k) for v in combined)))
    performance = {"version": 1, "fps": FPS, "frames": {
        aid: [{"mouth": "closed", "lineId": None, "strength": 0.0, **moves[aid].get(f, {}),
               **expression_at(direction["expressions"].get(aid, []), indexes, f)}
              for f in range(FRAMES)] for aid in sorted(actors)}}
    json_write(out / "facial-performance.json", performance)
    json_write(out / "speech-acoustics.json", {"fps": FPS, "actorLines": acoustics})
    json_write(out / "speech-timeline.json", {"fps": FPS, "sampleRate": SR, "durationFrames": FRAMES,
               "mouthTimingSource": "per-frame amplitude and low-frequency energy from each actor's decoded PCM",
               "lines": book, "premixPeak": max(abs(n) for n in combined), "mixGain": k})
    def timestamp(n):
        ms = round(n * 1000 / SR)
        sec, m = divmod(ms, 1000)
        minutes, sec = divmod(sec, 60)
        return f"{minutes // 60:02}:{minutes % 60:02}:{sec:02},{m:03}"
    (out / "subtitles-ru.srt").write_text("\n".join(f"{i}\n{timestamp(r['startSample'])} --> {timestamp(r['endSample'])}\n"
        f"{'Диктор' if not r['actor'] else 'Герой'}: {r['text']}\n"
        for i, r in enumerate(sorted(book, key=lambda r: r["startSample"]), 1)), encoding="utf-8")
    return performance


def main():
    p = argparse.ArgumentParser()
    p.add_argument("--out", type=Path, required=True)
    p.add_argument("--voice-dir", type=Path)
    p.add_argument("--script-only", action="store_true")
    args = p.parse_args()
    args.out.mkdir(parents=True, exist_ok=True)
    doc = json.loads(FIXTURE.read_text(encoding="utf-8"))
    direction = json.loads(DIRECTION.read_text(encoding="utf-8"))
    validate_direction(doc, doc["dialogue"], direction)
    if args.script_only:
        json_write(args.out / "voice-script.json", {"lines": [
            {"id": l["id"], "speaker": l["speaker"], "text": l["text"], **direction["voices"][l["id"]]}
            for l in doc["dialogue"]["speech"]]})
    else:
        if args.voice_dir is None:
            p.error("--voice-dir is required when staging audio")
        try:
            stage(doc, direction, args.voice_dir, args.out)
        except TooLong as error:
            json_write(args.out / "overflow.json", {"code": "LINE_TOO_LONG", "lineId": error.fragment,
                       "actualSamples": error.actual_samples, "availableSamples": error.available_samples})
            p.exit(2, str(error) + "\n")


if __name__ == "__main__":
    main()
