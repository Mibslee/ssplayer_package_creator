import sys
import unittest
from pathlib import Path
from types import SimpleNamespace

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "scripts"))
from media_analysis import mismatched_rpm_parameters, rpm_preview_rows
from qa_phone import sprint_phase
from report_html import cycling_cue_table
from rpm_score import read_rpm_rows
from sprint_score import read_sprint_rows
from ssroutine import cycling_compatible_cue, validate_cues


def word(text, left, right, top):
    return dict(text=text, x0=left, x1=right, top=top, bottom=top + 9)


def rectangle(top, bottom, color):
    return dict(x0=515, x1=538, top=top, bottom=bottom, fill=True, non_stroking_color=color)


def score_row(time, top, resistance=None, pace=None, pi=None):
    words = [word(time, 44, 64, top), word("4x8", 174, 199, top),
             word("RIDE EASY", 212, 260, top)]
    if resistance:
        words.append(word(resistance, 406, 430, top - 2))
    if pace:
        words.append(word(pace, 469, 503, top + 1))
    if pi:
        words.append(word(pi, 520, 528, top + 1))
    return words


class RPMScoreTests(unittest.TestCase):
    def test_color_and_resistance_come_from_separate_columns(self):
        header = [word("MUSIC", 86, 123, 110), word("POSITION", 210, 256, 110),
                  word("RESISTANCE", 384, 450, 110), word("PACE", 469, 501, 110),
                  word("PI", 519, 530, 110)]
        words = header + score_row("0:05", 130, "B\uf0dd", "1/4", "E")
        words += score_row("0:13", 150, "Opt \uf0ec", "3/4 – 3/4+")
        words += score_row("0:27", 170)
        words += score_row("0:43", 190, "\uf06c", "1/1", "M")
        # A different color from the common templates still belongs to this original.
        teal = (0.0, 0.55, 0.52)
        page = SimpleNamespace(width=567, height=860, lines=[], rects=[rectangle(121, 165, teal)])
        def parse_time(text):
            if ":" not in text:
                return None
            minutes, seconds = text.split(":")
            return int(minutes) * 60 + int(seconds)
        rows = read_rpm_rows(page, words, 12, parse_time)
        self.assertEqual([row["time"] for row in rows], [5, 13, 27, 43])
        self.assertEqual(rows[0]["cycling"], {"resistance": "B↑", "pace": "1/4", "intensity": "E"})
        self.assertEqual(rows[1]["cycling"], {"resistance": "Opt ↗", "pace": "3/4 – 3/4+", "intensity": "E"})
        self.assertEqual(rows[1]["level"], {"red": teal[0], "green": teal[1], "blue": teal[2]})
        self.assertNotIn("cycling", rows[2])
        self.assertNotIn("level", rows[2])
        self.assertEqual(rows[3]["cycling"], {"resistance": "●", "pace": "1/1", "intensity": "M"})
        self.assertNotIn("level", rows[3])
        self.assertIsNone(read_rpm_rows(page, words[1:], 12, parse_time))

    def test_old_timeline_is_enriched_without_replacing_any_timing(self):
        green = {"red": 0, "green": .65, "blue": .316}
        source = [{"time": 173, "page": 18, "action": "REPEAT Block 1", "level": green,
                   "cycling": {"pace": "1/2"}}]
        verified = [{"time": 173, "page": 18, "action": "RIDE EASY", "counts": "8x8"},
                    {"time": 198, "page": 18, "action": "RACING", "counts": "4x8"}]
        preview = rpm_preview_rows(source, verified)
        self.assertEqual([r["action"] for r in preview], ["RIDE EASY", "RACING"])
        self.assertEqual(preview[0]["level"], green)
        self.assertNotIn("level", preview[1])
        self.assertNotIn("level", verified[0])
        self.assertEqual(mismatched_rpm_parameters(source, preview), [])
        preview[0]["cycling"] = {"pace": "1/1"}
        self.assertEqual(mismatched_rpm_parameters(source, preview), [173])
        conflicting = [*source, {**source[0], "level": {"red": 1, "green": 0, "blue": 0}}]
        self.assertNotIn("level", rpm_preview_rows(conflicting, verified)[0])

    def test_optional_parameters_validate_and_render_without_color_guess(self):
        cue = {"time": 5, "page": 12, "action": "RIDE EASY", "repetitions": "",
               "cycling": {"resistance": "↗", "pace": "1/2", "intensity": "M"}, "coaching": "Keep the rhythm"}
        validate_cues({"section": "T1", "duration": 30, "cues": [cue]}, {"pageCount": 12})
        self.assertIn("Resistance ↗", cycling_compatible_cue(cue)["coaching"])
        table = cycling_cue_table([cycling_compatible_cue(cue)])
        self.assertIn("↗ Increase", table)
        self.assertIn("Keep the rhythm", table)
        self.assertNotIn("Resistance ↗", table)
        self.assertNotIn("--pi-color", table)
        with self.assertRaises(ValueError):
            validate_cues({"section": "T1", "duration": 30,
                           "cues": [{**cue, "cycling": {"pace": "1/2\n2/2"}}]}, {"pageCount": 12})

    def test_sprint_uses_printed_interval_boundary_and_preserves_effort_duration(self):
        headers = [word("Interval", 50, 88, 110), word("MUSIC", 105, 138, 110),
                   word("POSITION", 155, 206, 110), word("LOAD", 400, 430, 110),
                   word("TEMPO", 469, 510, 110)]
        body = [word("0:05", 105, 126, 130), word("SIT – Build", 156, 230, 130),
                word("0:49", 105, 126, 155), word("STAND – 10secs", 156, 245, 155),
                word("H+", 405, 426, 155), word("Slow Strength", 462, 520, 155),
                word("1", 58, 65, 170), word("1:01", 105, 126, 178),
                word("REST – 6secs", 156, 244, 178)]
        page = SimpleNamespace(width=567, height=860,
                               lines=[dict(x0=152, x1=387, top=149, bottom=149)])
        clocks = {"0:05": 5, "0:49": 49, "1:01": 61}
        rows = read_sprint_rows(page, headers + body, 15, clocks.get)
        self.assertEqual([row["time"] for row in rows], [5, 49, 61])
        self.assertEqual(rows[1]["block"], 1)
        self.assertEqual(rows[1]["action"], "STAND – 10secs")
        self.assertEqual(rows[1]["cycling"], {"resistance": "H+", "pace": "Slow Strength"})
        self.assertEqual([sprint_phase(row)[0] for row in rows], ["Setup", "Work", "Recovery"])
        self.assertTrue(all("level" not in row and "intensity" not in row.get("cycling", {}) for row in rows))
        report = cycling_cue_table(rows, sprint=True)
        self.assertIn("Interval 1", report)
        self.assertIn("Slow Strength", report)
        self.assertIn(">Load<", report)
        self.assertNotIn(">PI<", report)
