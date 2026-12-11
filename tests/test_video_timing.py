"""Exercise the real waveform matcher on synthetic recordings and clocks."""

from argparse import Namespace
from contextlib import redirect_stderr, redirect_stdout
from io import StringIO
import sys
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

import numpy as np

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "scripts"))

from media_analysis import alignment_module, timing_windows, verify_proposed_chapter
from ssroutine import (ReviewedContent, chapter_preflight, identity, package, read_manifest,
                       review_problems, reviewed_song, validate_chapter_clock, validate_manifest)


class PartialChapterClockContractTests(unittest.TestCase):
    chapter = {"start": 158.0, "end": 423.0, "evidence": "visuallyConfirmed"}
    duration = 266.125
    # The synthetic mapping starts at music zero and leaves an uncovered tail.
    partial = [
        {"trackTime": 0.0, "videoTime": 158.0},
        {"trackTime": 251.25, "videoTime": 409.625},
        {"trackTime": 252.5, "videoTime": 411.125},
        {"trackTime": 265.25, "videoTime": 422.875},
    ]

    def validate(self, **changes):
        validate_chapter_clock({**self.chapter, **changes}, self.duration)

    def test_partial_clock_allows_one_recording_edge_and_both_video_edges(self):
        self.validate(partialClockAnchors=self.partial)
        self.validate(partialClockAnchors=[
            {"trackTime": 1, "videoTime": self.chapter["start"]},
            {"trackTime": self.duration, "videoTime": self.chapter["end"]},
        ])
        self.validate(clockAnchors=[
            {"trackTime": 0, "videoTime": self.chapter["start"]},
            {"trackTime": self.duration, "videoTime": self.chapter["end"]},
        ])
        self.validate(partialClockAnchors=[{"trackTime": i, "videoTime": 160 + i} for i in range(64)])
        self.validate()
        self.validate(clockAnchors=None, partialClockAnchors=None)

    def test_partial_clock_rejects_missing_or_unbounded_evidence(self):
        first, last = self.partial[0], self.partial[-1]
        invalid = {
            "non-list": {"partialClockAnchors": {}},
            "empty": {"partialClockAnchors": []},
            "one": {"partialClockAnchors": [first]},
            "too many": {"partialClockAnchors": [{"trackTime": i, "videoTime": 160 + i} for i in range(65)]},
            "unknown anchor field": {"partialClockAnchors": [{**first, "review": "local"}, last]},
            "nonfinite music": {"partialClockAnchors": [{**first, "trackTime": float("nan")}, last]},
            "nonfinite video": {"partialClockAnchors": [first, {**last, "videoTime": float("inf")}]},
            "boolean": {"partialClockAnchors": [{**first, "trackTime": False}, last]},
            "music before start": {"partialClockAnchors": [{**first, "trackTime": -1}, last]},
            "music after end": {"partialClockAnchors": [first, {**last, "trackTime": self.duration + 1}]},
            "whole music with cropped video": {"partialClockAnchors": [first, {**last, "trackTime": self.duration}]},
            "video before chapter": {"partialClockAnchors": [{**first, "videoTime": 157}, last]},
            "video after chapter": {"partialClockAnchors": [first, {**last, "videoTime": 423.1}]},
            "equal music": {"partialClockAnchors": [first, {**last, "trackTime": 0}]},
            "reversed video": {"partialClockAnchors": [first, {**last, "videoTime": 157}]},
            "concurrent full": {"clockAnchors": [first, last], "partialClockAnchors": self.partial},
            "approximate": {"evidence": "approximate", "partialClockAnchors": self.partial},
            "audio match": {"evidence": "audioMatched", "partialClockAnchors": self.partial},
        }
        for label, changes in invalid.items():
            with self.subTest(label=label), self.assertRaises(ValueError):
                self.validate(**changes)

    def test_only_approved_declared_partial_clock_is_sealed_and_revalidated(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            audio, video = root / "test.wav", root / "test.mp4"
            # Only the clock contract and manifest seal are tested. Stand in for
            # media probing with tiny bytes whose actual hashes are still checked.
            audio.write_bytes(b"synthetic recording")
            video.write_bytes(b"synthetic picture")
            photo = {"duration": 500}
            song = {"file": str(audio), "section": "T1", "variant": "standard"}
            approved = {**self.chapter, "approved": True, "partialClockAnchors": self.partial, "reviewNote": "local"}
            findings = {"source": identity(audio), "duration": self.duration, "chapter": approved}
            track = reviewed_song(song, findings, None, photo)
            self.assertEqual(track["chapter"], {**self.chapter, "partialClockAnchors": self.partial})
            self.assertNotIn("chapter", reviewed_song(song, {**findings, "chapter": {**approved, "approved": False}},
                                                      None, photo))
            self.assertEqual(reviewed_song(song, {**findings, "chapter": {**approved, "partialClockAnchors": None}},
                                           None, photo)["chapter"], self.chapter)
            with self.assertRaises(ValueError):
                reviewed_song(song, {**findings, "chapter": {**approved, "evidence": "audioMatched"}}, None, photo)

            plan = {"program": "CUSTOM", "routine": "3", "revision": 1, "video": str(video), "music": [song]}
            review = {"plan": plan, "tracks": [findings], "video": {"source": identity(video)}}
            content = ReviewedContent(("CUSTOM", "3", 1), [track], None, None, [], [], None)
            options = Namespace(output_dir=root / "result", video_quality="original", video_codec=None,
                                video_max_height=None, video_bitrate_kbps=None)
            with (patch("ssroutine.measure", return_value=(-16, -2)),
                  patch("ssroutine.probe", return_value=(self.duration, {})),
                  patch("ssroutine.video_info", return_value=photo),
                  redirect_stdout(StringIO()), redirect_stderr(StringIO())):
                built = package(options, review=review, content=content)
            with built.open("rb") as stream:
                _, manifest = read_manifest(stream)
            self.assertEqual(manifest["music"][0]["chapter"], track["chapter"])
            manifest["music"][0]["chapter"]["partialClockAnchors"][0]["trackTime"] = -0.1
            with self.assertRaises(ValueError):
                validate_manifest(manifest)

    def test_declared_clocks_check_video_bounds_without_replacing_reviewed_alignment(self):
        full = [
            {"trackTime": 0, "videoTime": self.chapter["start"]},
            {"trackTime": self.duration, "videoTime": self.chapter["end"]},
        ]
        for key, anchors in (("clockAnchors", full), ("partialClockAnchors", self.partial)):
            with (self.subTest(declaration=key),
                  patch("ssroutine.alignment_module") as load_whole_song_matcher,
                  patch("ssroutine.recheck_visual_action_clock") as whole_song_check):
                track = {"duration": self.duration, "section": "T1", "variant": "standard",
                         "cues": [{"time": 10}], "chapter": {**self.chapter, key: anchors}}
                self.assertEqual(chapter_preflight([track], ["music"], "video", 500), [])
                self.assertRegex(chapter_preflight([track], ["music"], "video", 400)[0], "音画章节超出视频时长")
                load_whole_song_matcher.assert_not_called()
                whole_song_check.assert_not_called()

    def test_review_gate_uses_approved_bounded_anchors_for_any_program(self):
        base = {"start": 30, "end": 110, "evidence": "visuallyConfirmed", "approved": True}
        full = [{"trackTime": 0, "videoTime": 30}, {"trackTime": 60, "videoTime": 110}]
        partial = [{"trackTime": 2, "videoTime": 34}, {"trackTime": 11, "videoTime": 51},
                   {"trackTime": 45, "videoTime": 85}]
        review = {"plan": {"program": "CUSTOM", "video": "teaching.mp4",
                           "music": [{"section": "T1", "variant": "standard"}]},
                  "tracks": [{"duration": 60}]}

        def findings(chapter):
            review["tracks"][0]["chapter"] = chapter
            return review_problems(review, source_limited=True)

        self.assertEqual(findings({**base, "clockAnchors": full}), [])
        self.assertEqual(findings({**base, "partialClockAnchors": partial}), [])
        self.assertIn("曲内时钟未核实", findings(base)[0])
        self.assertIn("曲内时钟未核实", findings({**base, "approved": False, "partialClockAnchors": partial})[0])
        self.assertIn("proper interval", findings({**base, "partialClockAnchors": full})[0])
        self.assertIn("bounds", findings({**base, "end": float("inf"), "partialClockAnchors": partial})[0])


class VideoTimingTests(unittest.TestCase):
    rate = 4000
    length = 240
    start = 12

    def setUp(self):
        self.rng = np.random.default_rng(801)
        self.audio = self.rng.normal(0, 1, self.length * self.rate)
        self.video = np.zeros((self.length + self.start + 4) * self.rate)
        beginning = self.start * self.rate
        self.video[beginning:beginning + self.audio.size] = self.audio

    def measure(self, speech=None):
        def decode(source, start, seconds, *, band=None):
            samples = self.audio if source == "music" else self.video
            if source == "video" and speech is not None and band is None:
                samples = speech
            first = round(start * self.rate)
            return samples[first:first + round(seconds * self.rate)]

        song = {"duration": self.length, "chapter": {"start": self.start, "evidence": "audioMatched"}}
        with patch("media_analysis.decoded_window", side_effect=decode) as reads:
            evidence = timing_windows(song, "music", "video", alignment_module())
        return evidence, reads.call_count

    def test_clear_unit_rate_keeps_the_existing_fast_path(self):
        evidence, reads = self.measure()
        self.assertEqual(evidence["status"], "measured")
        self.assertEqual(reads, 6)

    def add_competing_phrases(self):
        for at, offset in ((0.08, -1.8), (0.14, 1.6)):
            music_start = round(at * self.length * self.rate)
            phrase = self.audio[music_start:music_start + 5 * self.rate]
            expected = music_start + self.start * self.rate
            competitor = expected + round(offset * self.rate)
            self.video[expected:expected + phrase.size] *= 0.55
            self.video[competitor:competitor + phrase.size] += phrase

    def test_separate_equal_clock_samples_resolve_two_repeated_phrase_peaks(self):
        self.add_competing_phrases()
        evidence, reads = self.measure()
        self.assertEqual(evidence["status"], "measured")
        self.assertEqual(len(evidence["windows"]), 3)
        self.assertTrue(all(abs(row["offsetMS"]) <= 1 for row in evidence["windows"]))
        self.assertEqual(reads, 24)

    def displace_video_section(self, first_second, last_second):
        first, last = first_second * self.rate, last_second * self.rate
        phrase = self.audio[first:last]
        expected = self.start * self.rate + first
        shifted = expected + round(1.6 * self.rate)
        self.video[expected:shifted + phrase.size] = 0
        self.video[shifted:shifted + phrase.size] = phrase

    def test_real_edit_vetoes_otherwise_aligned_alternate_windows(self):
        # The original early window is displaced while all three alternate
        # windows remain on the nominal clock.
        self.displace_video_section(32, 41)
        evidence, reads = self.measure()
        self.assertEqual(evidence["status"], "review")
        self.assertEqual(reads, 12)

    def test_real_edit_in_holdout_cannot_be_skipped_to_pass(self):
        self.add_competing_phrases()
        self.displace_video_section(51, 61)
        evidence, reads = self.measure()
        self.assertEqual(evidence["status"], "review")
        self.assertEqual(reads, 24)

    def test_split_band_fallback_requires_a_confirmed_shared_clock(self):
        speech = self.rng.normal(0, 1, self.video.shape)
        evidence, _ = self.measure(speech=speech)
        self.assertEqual(evidence.get("method"), "splitBands")
        self.assertEqual(len(evidence["windows"]), 6)
        self.assertTrue(all(abs(item["offsetMS"]) <= 1 for item in evidence["windows"]))

    def test_small_shared_clock_error_is_corrected_only_after_independent_recheck(self):
        track = {"duration": 240, "file": "music",
                 "chapter": {"start": 12, "end": 252, "evidence": "audioMatched"}}
        original = {"status": "review", "windows": [
            {"offsetMS": value, "correlation": .16, "runnerUpGap": .05} for value in (-56, -43, -29)]}
        confirmed = {"status": "measured", "windows": []}
        with patch("media_analysis.timing_windows", side_effect=[original, confirmed]) as timing:
            chapter, result = verify_proposed_chapter(track, "video", 260, alignment_module())
            self.assertEqual((chapter["start"], chapter["end"], result["status"]), (11.957, 251.957, "measured"))
            self.assertEqual(timing.call_args.args[0]["chapter"], chapter)
        with patch("media_analysis.timing_windows", return_value=original):
            self.assertEqual(verify_proposed_chapter(track, "video", 260, alignment_module()),
                             (track["chapter"], original))

    def test_uniform_drift_and_indistinguishable_repeats_remain_unverified(self):
        for kind in ("drift", "repeated"):
            with self.subTest(kind=kind):
                if kind == "drift":
                    stretched_indices = np.arange(round(self.audio.size * 1.0025)) / 1.0025
                    track = np.interp(stretched_indices, np.arange(self.audio.size), self.audio)
                else:
                    self.audio = np.tile(self.audio[:2 * self.rate], self.length // 2)
                    track = self.audio
                self.video.fill(0)
                beginning = self.start * self.rate
                self.video[beginning:beginning + track.size] = track
                evidence, _ = self.measure()
                self.assertEqual(evidence["status"], "review")


if __name__ == "__main__":
    unittest.main()
