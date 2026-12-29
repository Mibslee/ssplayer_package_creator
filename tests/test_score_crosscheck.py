from types import SimpleNamespace
from unittest import TestCase
from unittest.mock import patch

from bodypump import numbered_cells
from media_analysis import separate_recovery
from qa_preview import audit_assigned_pages, missing_printed_columns, review_cycling_columns
from score_evidence import assigned_page_table, compare_assigned_rows, score_ad_candidate


def word(text, x, y, width=8):
    return dict(text=text, x0=x, x1=x+width, top=y, bottom=y+8)


def page(*lines):
    return SimpleNamespace(height=500, width=320, lines=[
        dict(x0=left, x1=right, top=y, bottom=y, stroking_color=(0, 0, 0, 1))
        for left, right, y in lines])


class ScoreCrosscheckTests(TestCase):
    marks = [(70, 5), (90, 15), (110, 25), (130, 35), (150, 45)]
    identifiers = [word("1", 22, 85), word("2", 22, 140)]
    score = page((17, 49, 102), (17, 49, 120), (52, 301, 141))

    def test_set_column_can_be_split_across_black_segments_with_recovery(self):
        self.assertEqual(numbered_cells(self.score, self.identifiers, self.marks, 52), {5: 1, 35: 2})

    def test_vertical_intro_retains_unassigned_first_row(self):
        lead = [word(letter, 20, 65+i*4) for i, letter in enumerate("INTRO")]
        self.assertEqual(numbered_cells(page((17, 50, 84), (17, 50, 120)),
                                        lead + self.identifiers, self.marks, 52), {15: 1, 35: 2})

    def test_exercise_lines_missing_markers_and_bad_clock_do_not_imply_blocks(self):
        self.assertFalse(numbered_cells(page((61, 304, 120)), self.identifiers, self.marks, 52))
        self.assertFalse(numbered_cells(self.score, [word("1", 20, 79), word("3", 21, 134)], self.marks, 52))
        self.assertFalse(numbered_cells(self.score, self.identifiers, self.marks[::-1], 52))

    def test_pinned_page_survives_unrecognized_program_or_heading(self):
        words = [word("MUSIC", 72, 45), word("EXERCISE", 165, 45), *self.identifiers]
        words.extend(word(f"0:{t:02d}", 52, y) for y, t in self.marks)
        self.assertEqual(assigned_page_table(self.score, words), ([5, 15, 25, 35, 45], {5: 1, 35: 2}))
        self.assertIsNone(assigned_page_table(self.score, words + [word("MUSIC", 72, 150),
                                                                  word("EXERCISE", 165, 150)]))

    def test_missing_last_set_and_short_alternative_have_different_evidence(self):
        table = ([5, 15, 25, 35, 45], {5: 1, 45: 2})
        song = dict(duration=50, cues=[dict(page=4, time=t) for t in (5, 15, 25, 35)])
        self.assertEqual(compare_assigned_rows(song, 4, table), ([5], [45]))
        for edit in [dict(variant="alternative"), dict(duration=37), dict(scoreClock={"offsetSeconds": 4})]:
            self.assertEqual(compare_assigned_rows(dict(song, **edit), 4, table), ([], []))

    def test_only_confirmed_omission_requires_resolution(self):
        song = dict(section="T1", duration=55, cues=[dict(page=2, time=t) for t in (5, 15, 25, 35)])
        table = {2: ([5, 15, 25, 35], {5: 1, 25: 2})}
        for layout, count in [(None, 1), ("continuous", 0)]:
            report = dict(checks={"timeline": {"conditions": []}}, advisories=[])
            with patch("qa_preview.score_observations", return_value=([4], table, [])):
                audit_assigned_pages(None, dict(music=[dict(song, timelineLayout=layout)], pdf={}), report)
            self.assertEqual(len(report["checks"]["timeline"]["conditions"]), count)
            self.assertEqual(report["advisories"][0]["pages"], [4])

    def test_promotions_are_review_hints_not_a_ban_on_branded_content(self):
        self.assertEqual(score_ad_candidate("更多课程 微 信：coach_demo"), "contact")
        self.assertEqual(score_ad_candidate("课程资料下载地址：www.example.org"), "sales")
        for text in ("Official class notes · example.org", "Copyright © 2026", "请关注上肢动作", "微信"):
            self.assertIsNone(score_ad_candidate(text))

    def test_recovery_footer_does_not_replace_timed_recovery(self):
        row = [word("0:05", 48, 120), word("RECOVERY:", 160, 120), word("Pause", 212, 120)]
        body = row + [word("RECOVERY:", 25, 141), word("Stretch", 90, 141)]
        self.assertEqual(separate_recovery(body, 120, 155), (row, "RECOVERY: Stretch"))
        self.assertEqual(separate_recovery(row, 120, 155), (row, ""))

    def test_legacy_phrase_alias_is_exact_and_does_not_mask_action_counts(self):
        row = dict(page=1, time=12, action="Press")
        legacy = dict(row, counts="4x8")
        source = dict(row, musicPhraseCounts=["4x8"])
        self.assertFalse(missing_printed_columns([source], [legacy]))
        for other in (dict(source, counts="4"), dict(source, repetitions="4x"),
                      dict(source, musicPhraseCounts=["8x8"])):
            self.assertTrue(missing_printed_columns([other], [legacy]))

    def test_empty_cycling_columns_preserve_old_labels_and_unlabelled_rest(self):
        for program, action, note in [("RPM", "Ride Easy (1/2 E)", "Pace 1/2"),
                                      ("SPRINT", "Sit 30secs Sprint", "Load H")]:
            for coaching, expected in (("", 1), (note, 0)):
                rows = [dict(action=action, coaching=coaching), dict(action=action), dict(action="Rest")]
                report = dict(advisories=[])
                review_cycling_columns(dict(program=program, music=[dict(section="T1", cues=rows)]), report)
                self.assertEqual(len(report["advisories"]), expected)
