from pathlib import Path
import sys
from unittest import TestCase

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "scripts"))
from qa_phone import repeat_title, video_position
from score_clock import recording_rows
from ssroutine import reviewed_song, validate_cues


class PortablePresentationTests(TestCase):
    def test_serializes_named_source_groups_and_layout_for_unknown_course(self):
        song = {"section": "T1", "variant": "standard"}
        rows = [{"time": 1, "page": 1, "block": 1, "blockTitle": "Station 1", "action": "First action"}]
        findings = {"duration": 30, "timelineLayout": "continuous",
                    "cues": {"approved": True, "pages": [1], "rows": rows}}
        packaged = reviewed_song(song, findings, {"pageCount": 1}, None, program="EXMQA")
        self.assertEqual(packaged["timelineLayout"], "continuous")
        self.assertEqual(packaged["cues"], rows)
        self.assertEqual(repeat_title(packaged["cues"][0]), "Station 1")

    def test_review_rejects_heading_without_boundary_or_cards_without_groups(self):
        base = {"section": "T1", "duration": 30, "cues": [{"time": 1, "page": 1, "action": "First action"}]}
        validate_cues(base, {"pageCount": 1})
        with self.assertRaises(ValueError):
            validate_cues({**base, "timelineLayout": "block-cards"}, {"pageCount": 1})
        base["cues"][0]["blockTitle"] = "Station 1"
        with self.assertRaises(ValueError):
            validate_cues(base, {"pageCount": 1})

    def test_video_preview_uses_the_correct_segment_of_an_authored_clock(self):
        song = {"duration": 20, "cues": [{"time": 12}]}
        track = {"chapter": {"start": 30, "end": 60, "clockAnchors": [
            {"trackTime": 0, "videoTime": 30}, {"trackTime": 10, "videoTime": 42},
            {"trackTime": 20, "videoTime": 60},
        ]}}
        position = video_position(song, track, 100)
        self.assertTrue(position.uses_music_clock)
        self.assertEqual(position.local_seconds, 12.25)
        self.assertAlmostEqual(position.source_seconds, 46.05)

    def test_keeps_heading_when_a_short_recording_groups_its_end_actions(self):
        rows = [{"time": 3, "page": 1, "block": 2, "blockTitle": "Round 2", "action": "First"},
                {"time": 5, "page": 1, "action": "Last"}]
        clock = {"offsetSeconds": 1, "groupedEnding": {"page": 1, "printedTimes": [3, 5]}}
        result = recording_rows(rows, clock)
        self.assertEqual(result[0]["time"], 4)
        self.assertEqual(result[0]["blockTitle"], "Round 2")
