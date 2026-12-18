"""Offline-only tests. Synthetic waveforms exercise the timeline, never acceptance."""
from array import array
import copy
import json
import math
from pathlib import Path
import tempfile
import unittest

from performance import DIRECTION, FIXTURE, FRAMES, SPF, SR, TooLong, choose_slot, gain, stage, validate_direction, visemes, write_wav
from voice import read_plan


def signal(seconds, freq):
    core = [round((.50 + .45 * math.sin(i / 800)) * 21000 * math.sin(i * 2 * math.pi * freq / SR))
            for i in range(round(SR * seconds))]
    return array("h", [0] * SPF + core + [0] * SPF)


class DialogueTests(unittest.TestCase):
    def setUp(self):
        self.doc = json.loads(FIXTURE.read_text())
        self.direction = json.loads(DIRECTION.read_text())

    def test_exact_line_contract_and_default_cast(self):
        with tempfile.TemporaryDirectory() as d:
            p = Path(d) / "script.json"
            lineup = [{"id": a["id"], "text": a["text"], "speaker": a["speaker"], **self.direction["voices"][a["id"]]}
                      for a in self.doc["dialogue"]["speech"]]
            p.write_text(json.dumps({"lines": lineup}))
            plan = read_plan(p)
            self.assertEqual([x["text"] for x in plan], ["В тот день он ещё не знал, что опоздает…", "Чёрт, уже девять!", "Ну только не сегодня…"])
            self.assertEqual(plan[1]["voice"], plan[2]["voice"])
            self.assertNotEqual(plan[0]["voice"], plan[1]["voice"])

    def test_inserting_markup_and_renaming_words_rejected(self):
        with tempfile.TemporaryDirectory() as d:
            p = Path(d) / "script.json"
            for replacement in [{"text": "<audio/>"}, {"pronunciation": "чужие слова"}, {"id": "../unsafe"}]:
                p.write_text(json.dumps({"lines": [{"id": "clock-line", "speaker": "hero-voice", "text": "Чёрт, уже девять!", **replacement}]}))
                with self.assertRaises(ValueError):
                    read_plan(p)

    def test_overflow_names_fragment_and_does_not_cut(self):
        self.assertEqual(choose_slot("clock-line", SPF * 35, 89, [80, 120]), 85 * SPF)
        with self.assertRaises(TooLong) as c:
            choose_slot("clock-line", SPF * 40 + 1, 89, [80, 120])
        self.assertEqual(c.exception.fragment, "clock-line")
        self.assertEqual(c.exception.actual_samples, SPF * 40 + 1)

    def test_long_recording_is_refused_before_any_mouth_or_mix_output(self):
        with tempfile.TemporaryDirectory() as d:
            root = Path(d)
            for a in self.doc["dialogue"]["speech"]:
                write_wav(root / (a["id"] + ".wav"), signal(4.0 if a["id"] == "clock-line" else .85, 180))
            with self.assertRaisesRegex(TooLong, "clock-line"):
                stage(self.doc, self.direction, root, root)
            self.assertFalse((root / "line-clock-line.wav").exists())
            self.assertFalse((root / "dialogue-mix.wav").exists())

    def test_staged_samples_subtitles_and_voice_ownership(self):
        with tempfile.TemporaryDirectory() as d:
            root = Path(d)
            for a, freq in zip(self.doc["dialogue"]["speech"], [140, 470, 310]):
                write_wav(root / (a["id"] + ".wav"), signal(.82, freq))
            p = stage(self.doc, self.direction, root, root)
            self.assertEqual(len(p["frames"]["hero"]), FRAMES)
            lines = json.loads((root / "speech-timeline.json").read_text())["lines"]
            for row, phrase in zip(lines, self.doc["dialogue"]["speech"]):
                self.assertEqual(row["text"], phrase["text"])
                self.assertEqual(row["startFrame"], phrase["start"])
                self.assertEqual(row["providerDecodedSamples48k"], row["endSample"] - row["startSample"])
                self.assertNotIn("wordTimes", row)
            actor_frames = p["frames"]["hero"]
            for f, sample in enumerate(actor_frames):
                expected = next((l["lineId"] for l in lines if l["actor"] == "hero" and l["startFrame"] <= f < l["endFrameExclusive"]), None)
                self.assertEqual(sample["lineId"], expected)
                if expected is None:
                    self.assertEqual(sample["mouth"], "closed")
            self.assertTrue(any(f["mouth"] != "closed" for f in actor_frames))
            self.assertTrue(all((root / f"voice-{s}.wav").exists() for s in ["hero-voice", "narrator"]))
            self.assertIn("Чёрт, уже девять!", (root / "subtitles-ru.srt").read_text())

    def test_independent_expression_role_cannot_control_other_actor_voice(self):
        direction = copy.deepcopy(self.direction)
        direction["expressions"]["hero"][2]["anchor"] = "opening-line"
        with self.assertRaisesRegex(ValueError, "same actor"):
            validate_direction(self.doc, self.doc["dialogue"], direction)

    def test_voice_activity_respiration_and_silence(self):
        track = visemes(signal(.85, 300))
        self.assertEqual(track[0]["mouth"], "closed")
        self.assertEqual(track[-1]["mouth"], "closed")
        self.assertGreater(len([x for x in track if x["mouth"] != "closed"]), 10)
        with self.assertRaises(ValueError):
            gain(array("h", [0]) * SPF)
