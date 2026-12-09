from pathlib import Path
import tempfile
import unittest

import pdfplumber

from media_analysis import class_format_suggestions, read_page_rows
from rehearsal_alignment import parse_timestamp
from score_evidence import ScorePageReader
from ssroutine import core_45_track_order, core_recording_stem
from test_mixed_pdf import write_pdf


class CoreTests(unittest.TestCase):
    def test_filename_position_and_tag_preserve_distinct_course_orders(self):
        older = (7, 2, 3, 4, 9, 8, 5, 6, 10)
        middle = (7, 2, 3, 4, 8, 9, 5, 6, 10)
        newer = (1, 2, 3, 4, 7, 8, 5, 6, 9)
        self.assertEqual(core_recording_stem("CR45 05 Example", older, "08/10"), "T8 Example")
        self.assertEqual(core_recording_stem("CR45 05 Example", middle, "8/10"), "T8 Example")
        self.assertEqual(core_recording_stem("CR45 05 Example", newer, "07"), "T7 Example")
        self.assertEqual(core_recording_stem("CR45 05 Example", older, "99"), "T9 Example")
        self.assertIsNone(core_recording_stem("CR45 05 Example", (), "08/10"))
        self.assertIsNone(core_recording_stem("CR45 00 Example", newer))
        self.assertEqual(core_recording_stem("05I Adore You", newer), "T5 I Adore You")
        self.assertEqual(core_recording_stem("05A Example", newer), "05A Example")

    def test_class_choices_and_standalone_bonus_page(self):
        with tempfile.TemporaryDirectory() as work:
            score = Path(work) / "core.pdf"
            write_pdf(score, [
                [(100, "30-MINUTE FORMAT"),
                 (123, "Track 01 Warm-up 30 /"), (134, "Bonus Warm-up 45", 105),
                 (153, "Track 02 Core Strength 1"), (177, "Track 03 Standing Strength 1 /"),
                 (188, "Bonus Standing Strength 1", 105), (212, "Track 04 Standing Strength 2"),
                 (236, "Track 05 Core Strength 2"), (261, "Track 06 Core Strength 3 /"),
                 (272, "Bonus Glute Isolation", 105), (296, "Total Time 29:00"),
                 (347, "45-MINUTE FORMAT"), (370, "Track 07 Warm-up 45"),
                 (394, "Track 02 Core Strength 1"), (418, "Track 03 Standing Strength 1"),
                 (441, "Track 04 Standing Strength 2"), (465, "Track 08 Bonus Standing Strength 1"),
                 (489, "Track 09 Bonus Glute Isolation / Warm-up 30"), (513, "Track 05 Core Strength 2"),
                 (537, "Track 06 Core Strength 3"), (562, "Track 10 Stretch"),
                 (585, "Total Time 44:00"), (945, "LES MILLS CORE 70")],
                [(100, "45-MINUTE FORMAT / BONUS 03"), (126, "STANDING STRENGTH 1"),
                 (166, "TRACK FOCUS"), (186, "Keep your feet grounded."), (945, "LES MILLS CORE 70")],
            ])
            thirty, forty_five = class_format_suggestions(score)
            self.assertEqual([s["sectionNumbers"] for s in thirty["slots"]],
                             [[1, 7], [2], [3, 8], [4], [5], [6, 9]])
            self.assertEqual(forty_five["slots"][5]["sectionNumbers"], [9, 1])
            self.assertEqual(core_45_track_order([thirty, forty_five]), (7, 2, 3, 4, 8, 9, 5, 6, 10))

    def test_off_page_reused_table_does_not_add_clock_markers(self):
        with tempfile.TemporaryDirectory() as work:
            score = Path(work) / "core.pdf"
            write_pdf(score, [[(160, "MUSIC", 84), (160, "EXERCISE", 230), (160, "CTS", 470),
                               (187, "0:10", 55), (187, "First movement", 230),
                               (206, "2:39", -100), (212, "Continuation", 230),
                               (240, "0:32", 55), (240, "Last movement", 230),
                               (945, "LES MILLS CORE 70")]])
            with pdfplumber.open(score) as pdf:
                page = pdf.pages[0]
                words = ScorePageReader(score).words(page, 1)
                cues = read_page_rows(page, words, 1, parse_timestamp)
            self.assertEqual([cue["time"] for cue in cues], [10, 32])
            self.assertIn("Continuation", cues[0]["action"])
