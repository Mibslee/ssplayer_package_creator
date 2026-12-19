import tempfile
import unittest
from pathlib import Path

from grit_evidence import grit_source_evidence
from grit_intervals import (interval_projection, read_interval_pages, reviewed_interval_durations,
                            validate_interval_review)
from media_analysis import unresolved_repeat_times
from ssroutine import grit_interval_proposals
from test_mixed_pdf import write_pdf


class GritIntervalTests(unittest.TestCase):
    def test_continuation_and_untimed_movements_keep_physical_pages(self):
        first = "EXERCISE\n0:20 Set-up SET 1\n0:30. SQUAT x5\nPUSHUP x8"
        second = "DURATION EXERCISE\n0:10 RECOVERY\nREPEAT SET 1\n0:30 SQUAT x5\nPUSHUP x8"
        source = read_interval_pages([(7, first), (8, second)])
        self.assertEqual(source["totalSeconds"], 90)
        self.assertEqual(source["unresolvedRows"], [])
        proposal = interval_projection(source, 93)
        self.assertEqual([row["time"] for row in proposal["rows"]], [0, 20, 50, 60])
        self.assertEqual([row["page"] for row in proposal["rows"]], [7, 7, 8, 8])
        rows = [dict(row) for row in proposal["rows"]]
        rows[1]["action"] += "\n" + rows[1].pop("coaching")
        self.assertEqual(validate_interval_review(proposal, rows), ("matched", None))
        rows[-1].pop("coaching")
        self.assertEqual(validate_interval_review(proposal, rows)[0], "contradiction")

    def test_duration_reviews_bind_original_edition_and_preserve_recovery(self):
        source = read_interval_pages([(13, "EXERCISE\n0:40 Set-up\n1:00 WORK\nRECOVERY\nREPEAT SET 1\n1:00 WORK\n0:05 Outro")])
        edits = [
            dict(row=1, page=13, printedSeconds=40, action="Set-up", seconds=30,
                 start=0, end=30, reason="First work begins at 30 in the recording."),
            dict(row=2, page=13, printedSeconds=None, action="RECOVERY", seconds=10,
                 start=90, end=100, reason="The trainer rests until the next countdown."),
        ]
        reviewed = reviewed_interval_durations(source, edits)
        result = interval_projection(reviewed, 166)
        self.assertEqual([r["time"] for r in result["rows"]], [0, 30, 90, 100, 160])
        self.assertEqual(result["rows"][2]["coaching"], "REPEAT SET 1")
        self.assertEqual(source["intervals"][0]["seconds"], 40)
        for invalid in (dict(edits[1], page=14), dict(edits[1], action="UNKNOWN"),
                        dict(edits[1], start=91, end=101)):
            with self.assertRaises(ValueError):
                reviewed_interval_durations(source, [edits[0], invalid])

    def test_recovery_announcing_expanded_set_is_not_unresolved_shorthand(self):
        recovery = {"time": 30, "action": "RECOVERY", "coaching": "REPEAT SET 1"}
        next_work = {"time": 40, "action": "SQUAT", "block": 2, "blockTitle": "REPEAT SET 1"}
        self.assertEqual(unresolved_repeat_times([recovery, next_work]), [])
        self.assertEqual(unresolved_repeat_times([recovery]), [30])
        self.assertEqual(unresolved_repeat_times([recovery, {**next_work, "blockTitle": "SET 2"}]), [30])
        self.assertEqual(unresolved_repeat_times([{"time": 40, "action": "REPEAT BLOCK A"}]), [40])

    def test_grit_alternative_uses_explicit_matching_recording_and_continuation(self):
        with tempfile.TemporaryDirectory() as directory:
            score = Path(directory) / "multi-page.pdf"
            write_pdf(score, [
                [(100, "LES MILLS GRIT 99")],
                [(100, "GRIT STRENGTH"), (125, "MUSIC"), (150, "01. WARM-UP"),
                 (175, "02. SUPERSETS"), (220, "DECLARATION OF INTENT")],
                [(90, "01. WARM-UP"), (115, "30-minute HIIT workout"), (155, "EXERCISE"),
                 (185, "0:30 SQUAT"), (215, "0:30 LUNGE")],
                [(100, "01. Warm Song 1:00 mins"), (130, "TECHNIQUE AND COACHING")],
                [(90, "02. SUPERSETS"), (116, "Alternate Song: Alt Song - same choreography"),
                 (155, "EXERCISE"), (185, "0:30 SQUAT"), (215, "0:30 PUSHUP")],
                [(90, "02. SUPERSETS"), (155, "EXERCISE"), (185, "0:30 LUNGE"), (215, "0:30 REST")],
                [(100, "02. Main Song 2:00 mins"), (130, "TECHNIQUE AND COACHING")],
            ])
            songs = [{"section": "T1", "title": "S1 Warm Song", "variant": "standard", "duration": 60},
                     {"section": "T2", "title": "S2 Main Song", "variant": "standard", "duration": 120},
                     {"section": "T2", "title": "ALT S2 Alt Song", "variant": "alternative", "duration": 120}]
            proof = grit_source_evidence(score, songs, "99")
            self.assertEqual(proof["tracks"]["T2"]["exercisePages"], [5, 6])
            self.assertEqual(proof["tracks"]["T2:alternative"]["exercisePages"], [5, 6])
            self.assertEqual(proof["tracks"]["T2:alternative"]["alternateEvidencePages"], [5])
            projections = grit_interval_proposals(score, songs, proof)
            self.assertEqual(projections["T2"]["totalSeconds"], 120)
            self.assertEqual(projections["T2"]["rows"], projections["T2:alternative"]["rows"])
            wrong = [{**s, "title": "ALT S1 Alt Song"} if s["variant"] == "alternative" else s for s in songs]
            self.assertNotIn("T2:alternative", grit_source_evidence(score, wrong, "99")["tracks"])


if __name__ == "__main__":
    unittest.main()
