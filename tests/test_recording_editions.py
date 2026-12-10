from datetime import date
import json
from pathlib import Path
import tempfile
from unittest import TestCase
from unittest.mock import patch

from music_phrases import mismatched_printed_phrases, phrase_column, split_legacy_music
from package_revision import revision_fields
from qa_preview import missing_printed_cue_times
from score_clock import lead_in_review, recording_rows, validate_clock, verify_recordings
from ssroutine import MAGIC, compatible_phrase_cue, previous_routine_manifest


class RecordingEditionTests(TestCase):
    def test_measured_tempo_difference_maps_only_the_shared_score_clock(self):
        clock = {"basis": "tempoMatchedRecording", "offsetSeconds": -.055, "timeScale": 1.03,
                 "referenceSection": "T5", "referenceVariant": "standard",
                 "observations": [{"scoreSecond": t, "musicSecond": t * 1.03 - .055}
                                  for t in (20, 170, 340)]}
        reference = {"section": "T5", "variant": "standard", "duration": 381}
        alternative = {**reference, "variant": "alternative", "duration": 392, "scoreClock": clock}
        validate_clock(alternative)
        cues = [{"time": 40, "page": 24, "action": "Tricep Kickback"}]
        self.assertEqual(recording_rows(cues, clock), [{**cues[0], "time": 41.145}])
        with patch("score_clock.tempo_recording_match", side_effect=(True, True, False)) as match:
            with self.assertRaisesRegex(ValueError, "does not match the recording at 340s"):
                verify_recordings([reference, alternative], ["standard.mp3", "alternate.mp3"])
            self.assertEqual(match.call_args.args, ("alternate.mp3", "standard.mp3", 350.145, 340, 1.03))

    def test_date_and_serial_advance_independently_across_days(self):
        a = revision_fields(previous={"revision": 2}, today=date(2026, 12, 3))
        self.assertEqual(a, {"revision": 3, "revisionLabel": "261203a"})
        self.assertEqual(revision_fields(previous=a, today=date(2026, 12, 8)),
                         {"revision": 4, "revisionLabel": "261208b"})
        self.assertEqual(revision_fields(previous={"revision": 51, "revisionLabel": "261203z"},
                                         today=date(2026, 12, 3))["revisionLabel"], "261203aa")
        for bad in ["261204a", "261202b", "261332b"]:
            with self.subTest(bad=bad), self.assertRaises(ValueError):
                revision_fields(bad, a)

    def test_music_phrase_requires_a_recurring_source_column(self):
        def word(x, y, value):
            return {"text": value, "x0": x, "x1": x+15, "top": y}
        words = [word(10, 10, "lyrics"), word(60, 10, "4x8"), word(61, 26, "8×8"),
                 word(110, 10, "4x8"), word(13, 43, "2x8"), word(35, 10, "Look")]
        self.assertEqual(phrase_column(words, 0, 89), words[1:3])
        unusual = [word(60, 10, "1x4"), word(60, 26, "6×1")]
        self.assertEqual(phrase_column(unusual, 0, 89), unusual)
        old = {"music": "Don't lose this 4x8 lyric", "counts": "2", "repetitions": "8x",
               "musicPhraseCounts": ["4x8", "4x8"]}
        authored = compatible_phrase_cue(old)
        self.assertEqual(split_legacy_music(authored), old["music"])
        self.assertEqual(authored["music"].splitlines()[-1], "4x8 + 4x8")
        self.assertEqual(compatible_phrase_cue(authored), authored)
        self.assertEqual((authored["counts"], authored["repetitions"]), ("2", "8x"))
        source = [{"time":4,"page":8,"musicPhraseCounts":["4x8"]}]
        self.assertEqual(mismatched_printed_phrases(source,[{**source[0],"musicPhraseCounts":["8x8"]}]), [(8,4)])
        self.assertEqual(mismatched_printed_phrases(source,[{**source[0],"musicPhraseCounts":["4×8"]}]), [])
        self.assertEqual(mismatched_printed_phrases(source,[{"time":4,"page":8,"music":"4x8"}]), [])

    def test_prior_edition_is_found_in_delivery_and_conflicting_rebuild_is_explicit(self):
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp)
            folder = root / "交付" / "BA-previous" / "套路资源包"
            folder.mkdir(parents=True)
            def write(name, revision, label=None, note=None):
                h = {"program":"BA","routine":"133","revision":revision}
                if label: h["revisionLabel"] = label
                if note: h["credit"] = note
                encoded = json.dumps(h).encode()
                (folder/name).write_bytes(MAGIC + len(encoded).to_bytes(4,"big") + encoded)
            write("BA_133_2.ssroutine", 2)
            write("BA_133_261203a.ssroutine", 3, "261203a")
            self.assertEqual(previous_routine_manifest("BA","133",[root])["revisionLabel"], "261203a")
            self.assertIsNone(previous_routine_manifest("BA","132",[root]))
            write("BA_133_conflict.ssroutine", 3, "261203a", "another header")
            with self.assertRaises(ValueError):
                previous_routine_manifest("BA","133",[root])

    def test_shift_uses_one_recording_and_retains_page_and_half_second_gate(self):
        with patch("score_clock.first_sound", return_value=5.03):
            self.assertEqual(lead_in_review("audio", [{"time":5}])["firstPrintedSecond"], 5)
            self.assertNotIn("offsetSeconds", lead_in_review("audio", [{"time":0}]))
        points = [{"scoreSecond": p, "musicSecond": p+5} for p in [1, 50, 95]]
        clock = {"basis": "videoObservations", "offsetSeconds": 5, "observations": points}
        song = {"duration": 110, "chapter": {"evidence": "audioMatched"}, "section": "T5",
                "variant": "standard", "scoreClock": clock}
        validate_clock(song)
        with patch("score_clock.first_sound", return_value=0.1), self.assertRaises(ValueError):
            verify_recordings([song], ["test.mp3"])
        source = [{"time": 14, "page": 14, "action": "Hold"}]
        mapped = recording_rows(source, clock)
        self.assertEqual(source[0]["time"], 14)
        self.assertEqual(missing_printed_cue_times(mapped, [{"time":19.5,"page":14}]), [])
        self.assertEqual(missing_printed_cue_times(mapped, [{"time":19.501,"page":14}]), [19])
        self.assertEqual(missing_printed_cue_times(mapped, [{"time":19,"page":13}]), [19])
        points[-1]["musicSecond"] += 1
        with self.assertRaises(ValueError):
            validate_clock(song)

    def test_short_cut_has_one_verified_group_with_all_actions_and_reps(self):
        score = [{"time": 10, "page": 14, "action": "A"},
                 {"time": 40, "page": 14, "block": 3, "action": "B", "repetitions": "4x"},
                 {"time": 60, "page": 14, "action": "C", "counts": "2"}]
        clock = {"offsetSeconds": 5, "groupedEnding": {"page": 14, "printedTimes": [40, 60]}}
        result = recording_rows(score, clock)
        self.assertEqual([row["time"] for row in result], [15, 45])
        self.assertEqual(result[-1]["action"], "B\nREPS 4x\n\nC\nCTS 2")
        score[-1]["page"] = 15
        with self.assertRaises(ValueError):
            recording_rows(score, clock)

    def test_verified_edited_ending_maps_reference_block_and_lead_in_independently(self):
        clock = {"basis": "matchingRecording", "offsetSeconds": 5, "referenceSection": "T5",
                 "referenceVariant": "standard",
                 "observations": [{"scoreSecond": t, "musicSecond": t + 5} for t in (14, 68, 123)],
                 "mappedEnding": {"targetScoreSecond": 137, "referenceBlock": 5,
                                  "referenceScoreSeconds": [274, 288, 315], "referenceDeltaSeconds": 137.87225}}
        song = {"section": "T5", "variant": "alternative", "duration": 199.2, "scoreClock": clock}
        printed = [{"time": 123, "page": 14, "action": "Lunge"},
                   {"time": 137, "page": 14, "action": "Setup", "block": 3},
                   {"time": 152, "page": 14, "action": "Walk Hands"}]
        full = [{"time": 274, "page": 14, "action": "Recover", "block": 5},
                {"time": 288, "page": 14, "action": "Tricep\nTransition\nPushup", "repetitions": "7x\n\n8x"},
                {"time": 315, "page": 14, "action": "Bottom Half", "counts": "2"}]
        validate_clock(song)
        result = recording_rows(printed, clock, reference_rows=full)
        self.assertEqual([row["time"] for row in result], [128, 142, 156, 183])
        self.assertEqual([r.get("block") for r in result], [None, 3, None, None])
        self.assertEqual(result[-2]["repetitions"], "7x\n\n8x")
        self.assertEqual(full[0]["block"], 5)
        with self.assertRaises(ValueError):
            recording_rows(printed, clock, reference_rows=full[:-1])
        clock["mappedEnding"]["referenceDeltaSeconds"] = 0
        with self.assertRaises(ValueError):
            validate_clock(song)

    def test_music_only_splice_keeps_original_actions_at_their_independent_clocks(self):
        clock = {"offsetSeconds": 5, "mappedEnding": {"targetScoreSecond": 137, "referenceBlock": 5,
                                                     "referenceScoreSeconds": [274, 288, 315], "mode": "musicOnly"}}
        original = [{"time": 137, "page": 14, "block": 3, "action": "Set up", "counts": "32", "music": "Old"},
                    {"time": 152, "page": 14, "action": "Walk hands", "counts": "8", "repetitions": "2x"},
                    {"time": 165, "page": 14, "action": "Plyo"}, {"time": 192, "page": 14, "action": "Bottom half"}]
        recording = [{"time": 274, "page": 14, "block": 5, "action": "Recover", "music": "Lyric 1"},
                     {"time": 288, "page": 14, "action": "Tricep", "counts": "4", "musicPhraseCounts": ["4x8", "4x8"]},
                     {"time": 315, "page": 14, "action": "Pulse", "music": "Lyric 3"}]
        result = recording_rows(original, clock, reference_rows=recording)
        self.assertEqual([r["time"] for r in result], [142, 156, 157, 170, 183, 197])
        self.assertEqual([r["action"] for r in result],
                         ["Set up", "MUSIC CUE", "Walk hands", "Plyo", "MUSIC CUE", "Bottom half"])
        self.assertEqual(result[0]["block"], 3)
        self.assertEqual(result[0]["music"], "Lyric 1")
        self.assertEqual(result[1]["musicPhraseCounts"], ["4x8", "4x8"])
        self.assertNotIn("counts", result[1])
        self.assertEqual(result[2]["repetitions"], "2x")
        self.assertEqual(original[0]["music"], "Old")
