import sys
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import MagicMock, patch


sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "scripts"))
from muscle_growth import audio_slot, interval_rows, read_score, score_cover, score_mismatches, time_rows, valid_chapter_review


class MuscleGrowthTests(unittest.TestCase):
    def test_only_explicit_positions_become_standard_slots(self):
        self.assertEqual(audio_slot("3.下肢A1- Example"), ("T3A", "Example"))
        self.assertEqual(audio_slot("3.下肢A2- Example II"), ("T3B", "Example II"))
        self.assertEqual(audio_slot("4.1上肢推B1-Track X"), ("T4A", "Track X"))
        self.assertEqual(audio_slot("4.2上肢拉C1-Track Y"), ("T4B", "Track Y"))
        self.assertIsNone(audio_slot("3.下肢- 未知版本"))
        self.assertIsNone(audio_slot("4.2上肢推B1-Track X"))
        self.assertTrue(score_cover("MUSCLE GROWTH 07\n肌肉塑造 7", "7"))
        self.assertFalse(score_cover("MUSCLEGROWTH8\n肌肉塑造 7", "7"))

    def test_each_table_is_paired_with_its_own_recording_heading(self):
        def tabular_page(*tables):
            found = []
            snippets = {}
            prior_end = 0
            for number, (heading, rows) in enumerate(tables):
                top = 100 + number * 200
                snippets[(0, prior_end, 600, top)] = heading
                prior_end = top + 100
                found.append(SimpleNamespace(bbox=(60, top, 530, prior_end), extract=lambda rows=rows, **_: rows))
            return SimpleNamespace(width=600, find_tables=lambda: found,
                                   crop=lambda bounds: SimpleNamespace(extract_text=lambda **_: snippets[bounds]))

        short = [["音乐", "动作"], ["00:01", "动作甲"]]
        repeated = [["音乐", "动作"], ["30s", "动作乙"], ["30s", "动作丙"]]
        lower = [["音乐", "动作", "节奏"]] + [
            [clock, "动作甲", "3-1"] for clock in
            ("00:10-00:15", "00:20-00:25", "00:30-00:35", "00:50-00:55", "01:00-01:05", "01:10-01:15")]
        upper = [["音乐", "", "动作", "节奏"], ["第一轮", "00:40-01:20", "动作丁", "2-2"]]
        source = MagicMock()
        source.__enter__.return_value.pages = [
            SimpleNamespace(extract_text=lambda **_: "MUSCLEGROWTH8\n肌肉塑造 8"),
            tabular_page(("1. 热身\n*音乐 Warmup (02:00)", short),
                         ("2. 增强式\n*音乐 Speed (02:15)\n完成 1 轮休息，共两轮", repeated)),
            tabular_page(("A1.下肢\n*音乐 First (02:00)\n3 个动作为 1 组，共完成 2 组。", lower),
                         ("A2 下肢\n*音乐 Second (02:00)\n3 个动作为 1 组，共完成 2 组。", lower)),
            tabular_page(("B1.上肢推\n*音乐 Push (02:00)", upper), ("C1.上肢拉\n*音乐 Pull (02:00)", upper)),
            tabular_page(("5. 拉伸\n*音乐 Cool (02:00)", [["音乐", "动作"], ["20s", "动作戊"]])),
        ]
        songs = [{"section": section, "title": title, "variant": "standard", "duration": 135 if section == "T2" else 120}
                 for section, title in zip(("T1", "T2", "T3A", "T3B", "T4A", "T4B", "T5"),
                                           ("Warmup", "Speed", "First", "Second", "Push", "Pull", "Cool"), strict=True)]
        with patch("pdfplumber.open", return_value=source):
            pages, tracks, _ = read_score(None, songs, "8")
            self.assertEqual(pages, 5)
            self.assertEqual([row["pages"][0] for row in tracks], [2, 2, 3, 3, 4, 4, 5])
            self.assertEqual(tracks[5]["sectionFunction"]["name"], "上肢拉 C1")
            songs[3]["title"] = "First"
            with self.assertRaisesRegex(ValueError, "T3B"):
                read_score(None, songs, "8")

    def test_duration_only_repeated_work_retains_prompts_at_one_position(self):
        entries = [["30s", "动作甲"], ["30s", "动作乙"], ["30s", "动作丙"]]
        rows = interval_rows("T2", entries, 4, "完成 1 轮休息，共两轮", 210)
        self.assertEqual(len(rows), 1)
        self.assertEqual(rows[0]["action"], "动作甲\n动作乙\n动作丙")
        self.assertIn("每个动作 30 秒", rows[0]["coaching"])
        self.assertNotIn("counts", rows[0])
        with self.assertRaisesRegex(ValueError, "两轮"):
            interval_rows("T2", entries, 4, "做 2 轮", 210)

    def test_continuous_ranges_and_rest_use_printed_bounds(self):
        rows = time_rows("T4A", [
            ["第一轮", "00:20-01:00", "动作甲", "2-2"],
            [None, "01:11-01:46", "动作乙", "3-1"],
            ["第二轮", "02:05-03:00", "动作甲", "2-2"],
        ], 6, "器械准备：踏板。", 176)
        self.assertEqual([(row["time"], row.get("coaching", "").split(" · ")[0]) for row in rows],
                         [(0, "踏板"), (20, "40 秒"), (60, "11 秒"), (71, "35 秒"), (106, "19 秒"), (125, "55 秒")])
        self.assertTrue(all("counts" not in row for row in rows))
        self.assertEqual(rows[4]["action"], "组间休息")
        self.assertEqual(rows[-1]["block"], 2)
        self.assertIn("提前 4 秒", rows[-1]["coaching"])
        stretch = interval_rows("T5", [["20s", "动作甲"], ["25 秒", "动作乙"]], 7, "", 51)
        self.assertEqual([row["time"] for row in stretch], [0, 20])

    def test_qa_rejects_changed_score_even_at_same_timestamp(self):
        function = {"page": 4, "name": "热身"}
        original = {"time": 0, "page": 4, "action": "动作甲"}
        proposal = {"pages": [4], "sectionFunction": {**function, "approved": False}, "rows": [original]}
        song = {"section": "T1", "sectionFunction": function, "pdfPage": 4, "cues": [original]}
        self.assertEqual(score_mismatches([song], [proposal]), [])
        self.assertEqual(len(score_mismatches([{**song, "cues": [{**original, "action": "动作乙"}]}], [proposal])), 1)

    def test_chapter_review_requires_real_actions_in_three_parts(self):
        song = {
            "chapter": {"start": 100, "end": 400, "evidence": "visuallyConfirmed"},
            "cues": [{"action": "动作甲"}, {"action": "动作乙"}],
            "sourceChapterReview": [{"videoSecond": 120, "action": "动作甲"},
                                    {"videoSecond": 245, "action": "动作乙"},
                                    {"videoSecond": 345, "action": "动作甲"}],
        }
        self.assertTrue(valid_chapter_review(song, {"duration": 401}))
        song["sourceChapterReview"][1]["action"] = "休息"
        self.assertFalse(valid_chapter_review(song, {"duration": 401}))


if __name__ == "__main__":
    unittest.main()
