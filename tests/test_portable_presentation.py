from pathlib import Path
import sys
from unittest import TestCase
from unittest.mock import patch

from PIL import Image

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "scripts"))
from qa_phone import (FONT_PATHS, PhonePreview, clock_overlap_label, repeat_title, select_preview_tracks,
                      video_position, video_time_at)
from qa_preview import Card, inspect_tracks, video_seek_card
from report_html import track_panel
from score_clock import recording_rows
from ssroutine import reviewed_song, validate_cues


PARTIAL_CHAPTER = {"start": 30.0, "end": 85.0, "evidence": "visuallyConfirmed", "partialClockAnchors": [
    {"trackTime": 6.125, "videoTime": 41.5},
    {"trackTime": 10.0, "videoTime": 46.0},
    {"trackTime": 18.375, "videoTime": 62.25},
]}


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

    def test_partial_video_preview_samples_an_aligned_cue_and_cannot_extrapolate(self):
        song = {"duration": 25, "cues": [{"time": 2, "repeatsBlock": 1}, {"time": 12}, {"time": 20}]}
        position = video_position(song, {"chapter": PARTIAL_CHAPTER}, 100)
        self.assertEqual(position.music_range, (6.125, 18.375))
        self.assertEqual(position.local_duration, 18.375)
        self.assertEqual(position.local_seconds, 12.25)
        self.assertAlmostEqual(position.source_seconds, 46.0 + 16.25 * 2.25 / 8.375)
        anchors = PARTIAL_CHAPTER["partialClockAnchors"]
        self.assertEqual(video_time_at(anchors, 6.125), 41.5)
        self.assertEqual(video_time_at(anchors, 18.375), 62.25)
        self.assertIsNone(video_time_at(anchors, 6.0))
        self.assertIsNone(video_time_at(anchors, 18.5))
        self.assertEqual(clock_overlap_label(*position.music_range), "0:06.125 – 0:18.375")

        track = {"chapter": PARTIAL_CHAPTER, "status": "visuallyConfirmed"}
        only_aligned = {**song, "cues": [{"time": time} for time in (7, 8, 9, 10)]}
        chosen, _ = select_preview_tracks([only_aligned, song], [track, track])
        self.assertIs(chosen[0], song)

    def test_partial_preview_preserves_reference_rows_without_focusing_them(self):
        rows = [{"time": 2, "action": "Before"}, {"time": 12, "action": "Aligned"},
                {"time": 20, "action": "After"}]
        font = next((path for path in FONT_PATHS if Path(path).is_file()), None)
        for layout, reference_label in [(None, "音乐时间"), ("load-tempo", "Music"), ("resistance-pace", "Music")]:
            with self.subTest(layout=layout):
                card = Card(None, None, font)
                phone = PhonePreview(card, "Test", "T1", "Video", 0, frame=Image.new("RGB", (20, 20)))
                with patch.object(phone, "text", wraps=phone.text) as rendered:
                    self.assertEqual(phone.timeline(rows, 13, layout=layout, music_range=(6.125, 18.375)), 1)
                self.assertEqual([call.args[2] for call in rendered.call_args_list].count(reference_label), 2)
                self.assertIsNone(phone.timeline(rows, 8, layout=layout, music_range=(6.125, 18.375)))
                self.assertIsNone(phone.timeline(rows, 21, layout=layout, music_range=(6.125, 18.375)))
                self.assertEqual(phone.timeline(rows, 21, layout=layout), 2)

    def test_preview_uses_authored_partial_overlap_without_proposing_a_full_clock(self):
        song = {"section": "T1", "variant": "standard", "duration": 25, "chapter": PARTIAL_CHAPTER,
                "cues": [{"time": 2, "action": "Before", "page": 1}]}
        video_path = Path("lesson.mp4")
        with (patch("qa_preview.alignment_module"),
              patch("qa_preview.measure", return_value=(-9.0, 0.0)),
              patch("qa_preview.probe", return_value=(25, {})),
              patch("qa_preview.inspect_music_artwork", return_value=None),
              patch("qa_preview.recheck_visual_action_clock") as recover):
            track, = inspect_tracks({"program": "TEST", "music": [song]}, [Path("track.mp3")], {"video": video_path})
        recover.assert_not_called()
        self.assertEqual(track["status"], "visuallyConfirmed")
        self.assertEqual(track["partialClockOverlap"], {
            "trackStart": 6.125, "trackEnd": 18.375, "videoStart": 41.5, "videoEnd": 62.25,
        })
        font = next((path for path in FONT_PATHS if Path(path).is_file()), None)
        card = Card(None, None, font)
        with (patch("qa_preview.read_frame", return_value=Image.new("RGB", (20, 20))) as read_frame,
              patch.object(card, "text", wraps=card.text) as rendered):
            position = video_seek_card(card, "Test", (song, track), {"video": video_path}, {"videoInfo": {"duration": 100}})
        self.assertEqual(position.local_seconds, 12.5)
        read_frame.assert_called_once_with(video_path, position.source_seconds, 880)
        text = [call.args[2] for call in rendered.call_args_list]
        self.assertIn("音乐对齐  0:06.125 – 0:18.375", text)
        self.assertIn("视频对齐  0:41.500 – 1:02.250", text)
        for layout, reference_label in [(None, "音乐时间 · 原谱"), ("load-tempo", "Music time</div>")]:
            with self.subTest(layout=layout):
                needs_review, html = track_panel(track, song, True, layout=layout)
                self.assertFalse(needs_review)
                self.assertIn("视频与音乐部分对齐", html)
                self.assertIn("0:06.125 – 0:18.375", html)
                self.assertIn("0:41.500 – 1:02.250", html)
                self.assertIn(reference_label, html)
                self.assertNotIn("动作仅供参照", html)

        legacy_track = {**track, "partialClockOverlap": None}
        _, legacy_html = track_panel(legacy_track, song, True)
        self.assertIn("动作仅供参照", legacy_html)
        self.assertNotIn("音乐对齐范围", legacy_html)

    def test_keeps_heading_when_a_short_recording_groups_its_end_actions(self):
        rows = [{"time": 3, "page": 1, "block": 2, "blockTitle": "Round 2", "action": "First"},
                {"time": 5, "page": 1, "action": "Last"}]
        clock = {"offsetSeconds": 1, "groupedEnding": {"page": 1, "printedTimes": [3, 5]}}
        result = recording_rows(rows, clock)
        self.assertEqual(result[0]["time"], 4)
        self.assertEqual(result[0]["blockTitle"], "Round 2")
