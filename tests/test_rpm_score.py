import sys
import unittest
from pathlib import Path
from types import SimpleNamespace

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "scripts"))
from media_analysis import mismatched_rpm_parameters, rpm_preview_rows, rpm_repeat_parameter_rows
from qa_phone import PhonePreview, RED, cycling_reading, level_rgb
from qa_preview import Card
from report_html import cycling_cue_table
from rpm_score import read_rpm_rows
from sprint_score import read_sprint_rows, sprint_source_mismatches
from ssroutine import cycling_compatible_cue, cycling_layout, validate_cues, validate_manifest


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

    def test_mid_block_repeat_only_carries_evidenced_colors_at_matching_row_times(self):
        green = {"red": 0.0, "green": 0.65, "blue": 0.316}
        yellow = {"red": 1.0, "green": 0.949, "blue": 0.0}
        start = {"time": 104, "page": 12, "action": "RIDE EASY", "block": 2,
                 "music": "V2 / When it’s said", "counts": "8x8",
                 "cycling": {"intensity": "E"}, "level": green}
        end = {"time": 180, "page": 12, "action": "RACING", "music": "(Drop)",
               "counts": "8x8", "cycling": {"intensity": "M"}, "level": yellow}
        transition = {"time": 210, "page": 12, "action": "TRANSITION to Ride Easy",
                      "block": 3, "counts": "½x8", "level": green}
        directive = {"time": 213, "page": 12, "action": "REPEAT Block 2",
                     "music": "V3 / When it’s said", "counts": "8x8"}
        source = [start, end, transition, directive]
        cues = [transition, {**start, "time": 213, "music": directive["music"]}, {**end, "time": 289}]
        self.assertEqual(rpm_repeat_parameter_rows(source, cues), {(12, 213): start, (12, 289): end})
        self.assertEqual(mismatched_rpm_parameters(source, cues), [])
        plain = [{key: value for key, value in row.items() if key not in {"level", "cycling"}} for row in cues]
        hydrated = rpm_preview_rows(source, plain)
        self.assertEqual([row["level"] for row in hydrated], [green, green, yellow])
        self.assertEqual([row["time"] for row in hydrated], [210, 213, 289])
        for field, value in (("time", 290), ("action", "STANDING CLIMB"), ("counts", "4x8"),
                             ("page", 13)):
            with self.subTest(field=field):
                malformed = cues[:2] + [{**cues[2], field: value}]
                self.assertEqual(rpm_repeat_parameter_rows(source, malformed), {})
                self.assertNotEqual(mismatched_rpm_parameters(source, malformed), [])
        self.assertEqual(rpm_repeat_parameter_rows(source[:-1], cues), {})
        self.assertEqual(mismatched_rpm_parameters(source, cues[:2]+[{**cues[2], "level": green}]), [289])

    def test_optional_parameters_validate_and_render_without_color_guess(self):
        cue = {"time": 5, "page": 12, "action": "RIDE EASY", "repetitions": "",
               "cycling": {"resistance": "↗", "pace": "1/2", "intensity": "M"}, "coaching": "Keep the rhythm"}
        validate_cues({"section": "T1", "duration": 30, "cues": [cue]}, {"pageCount": 12})
        self.assertIn("Resistance ↗", cycling_compatible_cue(cue)["coaching"])
        table = cycling_cue_table([cycling_compatible_cue(cue)])
        self.assertIn('>↗</td>', table)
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
        self.assertTrue(all("level" not in row and "intensity" not in row.get("cycling", {}) for row in rows))
        report = cycling_cue_table(rows, sprint=True)
        self.assertIn("Interval 1", report)
        self.assertIn("Slow Strength", report)
        self.assertIn(">Load<", report)
        self.assertIn(">Tempo<", report)
        self.assertIn('colspan="4"', report)
        self.assertNotIn(">Phase<", report)
        self.assertNotIn(">PI<", report)

    def test_legacy_inline_cycling_columns_keep_real_and_conflicting_notes(self):
        older = {"coaching": "Load L–M · Tempo Sprint · Tempo remains flexible"}
        self.assertEqual(cycling_reading(older, sprint=True), (
            {"resistance": "L–M", "pace": "Sprint"}, "Tempo remains flexible"))
        typed = {**older, "cycling": {"resistance": "M–H", "pace": "Sprint"}}
        self.assertEqual(cycling_reading(typed, sprint=True), (
            {"resistance": "M–H", "pace": "Sprint"}, "Load L–M · Tempo remains flexible"))
        self.assertEqual(cycling_reading({"coaching": "阻力 保持 · 踏频 1/2 · 强度 易 · Keep the rhythm"}), (
            {"resistance": "Maintain", "pace": "1/2", "intensity": "E"}, "Keep the rhythm"))

    def test_verified_original_glyphs_replace_only_equivalent_legacy_labels(self):
        row = {"cycling": {"resistance": "B↑", "pace": "1/4", "intensity": "E"},
               "coaching": "阻力 基础 · 踏频 1/4 · 强度 易 · Keep the rhythm"}
        self.assertEqual(cycling_reading(row), (row["cycling"], "Keep the rhythm"))
        row["coaching"] = "阻力 爬坡 · 强度 高 · Keep the rhythm"
        self.assertEqual(cycling_reading(row), (row["cycling"], row["coaching"]))

    def test_cycling_layout_is_optional_and_an_explicit_layout_wins(self):
        song = {"section": "T1", "variant": "standard", "duration": 30,
                "asset": {"ext": "mp3", "bytes": 16, "sha256": "1" * 64}}
        old_sprint = {"schemaVersion": 1, "program": "SPRINT", "routine": "41", "revision": 1, "music": [song]}
        self.assertEqual(validate_manifest(old_sprint), [song["asset"]])
        self.assertEqual(cycling_layout(old_sprint), "load-tempo")
        custom = {**old_sprint, "program": "SPIN", "cyclingLayout": "resistance-pace-intensity"}
        self.assertEqual(validate_manifest(custom), [song["asset"]])
        self.assertEqual(cycling_layout(custom), "resistance-pace-intensity")
        self.assertIsNone(cycling_layout({**old_sprint, "program": "SPIN"}))
        for invalid in ("sprint", "intensity", None, ["load-tempo"]):
            with self.subTest(invalid=invalid), self.assertRaisesRegex(ValueError, "cycling timeline layout"):
                validate_manifest({**old_sprint, "cyclingLayout": invalid})

    def test_phone_keeps_cycling_values_aligned_without_headings(self):
        for layout, actions, first_fields, second_fields, emphasized in (
            ("load-tempo", ("SIT – 25secs", "STAND – 25secs"), {"resistance": "L–M", "pace": "Sprint"},
             {"resistance": "M–H", "pace": "Power"}, ("L–M", "M–H")),
            ("resistance-pace-intensity", ("RIDE EASY", "RACING"), {"resistance": "B↑", "pace": "1/4", "intensity": "E"},
             {"resistance": "●", "pace": "1/2", "intensity": "M"}, ("E", "M")),
        ):
            with self.subTest(layout=layout):
                rows = [{"time": 107, "page": 10, "action": actions[0], "cycling": first_fields, "block": 2},
                        {"time": 134, "page": 10, "action": actions[1], "cycling": second_fields},
                        {"time": 160, "page": 10, "action": "REST"}]
                phone = PhonePreview(Card(None, None, None), "Ride", "T2", "Video", 0, english=True)
                positions, colors = {}, {}
                render_text = phone.text

                def record_text(x, y, value, size, color=None, *args, **kwargs):
                    positions.setdefault(value, []).append((x, y))
                    colors[value] = color
                    if color is None:
                        render_text(x, y, value, size, *args, **kwargs)
                    else:
                        render_text(x, y, value, size, color, *args, **kwargs)

                phone.text = record_text
                self.assertEqual(phone.timeline(rows, 134, layout=layout), 1)
                self.assertEqual(positions["1:47"][0][0], positions["2:14"][0][0])
                self.assertEqual(positions[actions[0]][0][0], positions[actions[1]][0][0])
                for initial, following in zip(first_fields.values(), second_fields.values()):
                    self.assertEqual(positions[initial][0][0], positions[following][0][0])
                    self.assertEqual(colors[initial] == RED, initial in emphasized)
                    self.assertEqual(colors[following] == RED, following in emphasized)
                self.assertEqual(len({positions[value][0][0] for value in first_fields.values()}), len(first_fields))
                self.assertEqual(len(positions["—"]), len(first_fields))
                self.assertFalse({"Time", "Position", "Load", "Tempo", "Resistance", "Pace", "PI"} & positions.keys())


    def test_sprint_source_comparison_verifies_intro_position_and_columns_independently(self):
        original = [
            {"time": 5, "page": 8, "action": "SIT – Build", "cycling": {"resistance": "M–H"}},
            {"time": 49, "page": 8, "block": 1, "action": "STAND 10secs",
             "cycling": {"resistance": "M–H", "pace": "Power"}},
            {"time": 60, "page": 8, "action": "SIT – ésecs", "cycling": {"pace": "Power"}},
        ]
        rows = [original[0],
                {**original[1], "action": "STAND – 10secs", "coaching": "Keep the rhythm"},
                {**original[2], "action": "SIT – 6secs", "cycling": {"resistance": "H", "pace": "Power"}}]
        self.assertEqual(sprint_source_mismatches(original, rows), [])
        self.assertEqual(sprint_source_mismatches(original, [{**rows[0], "block": 1}, *rows[1:]]),
                         [(8, 5, "interval")])
        for field, value, expected in (
            ("time", 49.25, ["time"]), ("page", 9, ["time"]), ("block", 2, ["interval"]),
            ("action", "SIT – 10secs", ["position"]), ("action", "STAND – 6secs", ["position"]),
            ("cycling", {"resistance": "L", "pace": "Sprint", "intensity": "E"}, ["load", "tempo", "PI"]),
        ):
            with self.subTest(field=field, value=value):
                changed = [rows[0], {**rows[1], field: value}, rows[2]]
                self.assertEqual([reason for _, _, reason in sprint_source_mismatches(original, changed)], expected)

    def test_sprint_intro_and_reviewed_notes_share_the_vertical_timeline(self):
        rows = [
            {"time": 5, "page": 8, "action": "SIT – Build"},
            {"time": 49, "page": 8, "action": "STAND – 10secs", "block": 1, "coaching": "Keep the rhythm",
             "cycling": {"resistance": "M–H", "pace": "Power"}},
            {"time": 60, "page": 8, "action": "SIT – 10secs"},
        ]
        card = Card(None, None, None)
        phone = PhonePreview(card, "SPRINT 41", "T1", "Video", 0, english=True)
        y = {}
        render_text = phone.text

        def record(x, pos, value, *args, **kwargs):
            y[value] = pos
            render_text(x, pos, value, *args, **kwargs)

        phone.text = record
        phone.timeline(rows, 49, layout="load-tempo")
        self.assertLess(y["Intro"], y["0:05"])
        self.assertLess(y["0:05"], y["Interval 1"])
        self.assertLess(y["Interval 1"], y["0:49"])
        self.assertLess(y["0:49"], y["Keep the rhythm"])
        self.assertLess(y["Keep the rhythm"], y["1:00"])
        table = cycling_cue_table(rows, sprint=True)
        self.assertIn(">Intro<", table)
        self.assertIn("Keep the rhythm", table)
        self.assertNotIn(">Intro<", cycling_cue_table(rows[1:], sprint=True))

    def test_rpm_pi_band_connects_equal_colors_and_stops_at_printed_blank(self):
        green = {"red": 0.0, "green": 0.65, "blue": 0.316}
        yellow = {"red": 1.0, "green": 0.949, "blue": 0.0}
        rows = [{"time": index * 10, "page": 12, "action": "RIDE EASY", **({"level": level} if level else {})}
                for index, level in enumerate((green, green, None, yellow))]
        card = Card(None, None, None)
        phone = PhonePreview(card, "RPM 111", "T1", "Video", 0, english=True)
        axis, start, row_height = phone.right - 6, phone.content_y, 41
        phone.timeline(rows, 10, layout="resistance-pace-intensity")
        pixels = card.image
        self.assertEqual(pixels.getpixel((axis, start + row_height - 1)), level_rgb(rows[0]))
        self.assertEqual(pixels.getpixel((axis, start + row_height)), level_rgb(rows[1]))
        self.assertNotEqual(pixels.getpixel((axis, start + row_height * 2)), level_rgb(rows[1]))
        self.assertEqual(pixels.getpixel((axis, start + row_height * 3)), level_rgb(rows[3]))
