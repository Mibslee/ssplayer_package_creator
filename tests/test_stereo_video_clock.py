from pathlib import Path
from types import SimpleNamespace
from unittest import TestCase
from unittest.mock import patch
import sys

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "scripts"))
from media_analysis import stereo_difference_clock


class StereoVideoClockTests(TestCase):
    def evaluate(self, observations):
        def next_peak(*args, **kwargs):
            milliseconds, correlation, runner_up_gap = next(observations)
            return SimpleNamespace(offset_frames=int((5 + milliseconds / 1000) * 4000), score=correlation,
                                   score_gap=runner_up_gap)

        alignment = SimpleNamespace(normalized_waveform_correlation=lambda *args: None,
                                    best_alignment_peak=next_peak)
        chapter = {"chapter": {"start": 583.0725}, "duration": 177.188571}
        with patch("media_analysis.decoded_window", return_value=[0] * 4000):
            return stereo_difference_clock(chapter, Path("music.mp3"), Path("course.mp4"), alignment)

    def test_requires_consistent_independent_stereo_phrases_across_entire_track(self):
        offsets = iter((0, 1, -1, 2, -4, 3, 0, 1, 2))
        result = self.evaluate(iter((value, .19, .07) for value in offsets))
        self.assertEqual(result["status"], "measured")
        self.assertEqual(result["method"], "stereoDifference")
        self.assertEqual(len(result["windows"]), 9)

    def test_rejects_a_distinct_displaced_phrase(self):
        observations = [(0, .18, .08)] * 8 + [(640.5, .21, .10)]
        self.assertIsNone(self.evaluate(iter(observations)))

    def test_rejects_an_ambiguous_peak_in_two_late_phrases(self):
        observations = [(0, .18, .08)] * 7 + [(0, .18, .01)] * 2
        self.assertIsNone(self.evaluate(iter(observations)))

    def test_rejects_drift_even_inside_the_per_window_offset_tolerance(self):
        self.assertIsNone(self.evaluate(iter([(-8, .18, .08)] * 5 + [(8, .18, .08)] * 4)))
