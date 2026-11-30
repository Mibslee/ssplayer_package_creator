from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch

from delivery_policy import class_recording_findings
from ssroutine import (check_class_template_sources, class_format_suggestions, confirm_recording_plan,
                       identity, inspect_review_sources, reviewed_song, validate_confirmed_recordings,
                       validate_source_chapter_limit, verify_source_chapter_limits)
from test_mixed_pdf import write_pdf


class ConfirmedRosterTests(unittest.TestCase):
    def test_shortened_or_replaced_review_does_not_match_confirmed_roster(self):
        with tempfile.TemporaryDirectory() as directory:
            first, second = (Path(directory) / f"track{number}.mp3" for number in (1, 2))
            first.write_bytes(b"first")
            second.write_bytes(b"second")
            config = {"program": "DANCE", "routine": "13", "revision": 1, "projectName": "Dance",
                      "routineName": "Dance 13", "music": [
                          {"section": "T1", "variant": "standard", "file": str(first)},
                          {"section": "T2", "variant": "standard", "file": str(second)},
                      ]}
            config["identityConfirmation"] = confirm_recording_plan(config)
            reviewed = [{"source": identity(path)} for path in (first, second)]
            validate_confirmed_recordings(config, reviewed)
            short = {**config, "music": config["music"][:1]}
            with self.assertRaisesRegex(ValueError, "曲目清单"):
                validate_confirmed_recordings(short, reviewed[:1])
            with self.assertRaisesRegex(ValueError, "曲目清单"):
                validate_confirmed_recordings(config, list(reversed(reviewed)))


class EncodingPreflightTests(unittest.TestCase):
    def test_only_projected_track_evidence_can_clear_the_source_review(self):
        with tempfile.TemporaryDirectory() as directory:
            pdf = Path(directory) / "score.pdf"
            write_pdf(pdf, [[(100, "NUMERIC FUNCTION")]])
            evidence = {"page": 1, "observedHeading": "NUMERIC FUNCTION", "recordingBasis": "Matching music list"}
            song = {"section": "T1", "variant": "standard", "sectionFunctionReview": evidence}
            review = {"plan": {"program": "DANCE", "routine": "13", "revision": 1,
                               "music": [song], "pdf": str(pdf)},
                      "pdf": {"source": identity(pdf), "pageCount": 1},
                      "tracks": [{"duration": 20, "sectionFunction": {"page": 1, "name": "100", "approved": True},
                                  "cues": {"approved": True, "pages": [1],
                                           "rows": [{"page": 1, "time": 1, "action": "Step"}]}}]}
            with patch("ssroutine.inspect_section_functions", return_value=[("manual", "Check the heading")]):
                with self.assertRaisesRegex(ValueError, "Check the heading"):
                    inspect_review_sources(review, for_delivery=True)
                review["tracks"][0]["sectionFunctionReview"] = evidence
                inspect_review_sources(review, for_delivery=True)

    def test_invalid_final_cue_and_quality_note_are_rejected_before_encoding(self):
        song = {"section": "T1", "variant": "standard"}
        cue = {"page": 1, "time": 21, "action": "Step"}
        with self.assertRaisesRegex(ValueError, "Invalid cue for T1"):
            reviewed_song(song, {"duration": 20, "cues": {"pages": [1], "rows": [cue], "approved": True}},
                          {"pageCount": 1}, None)
        with self.assertRaisesRegex(ValueError, "Invalid quality note"):
            inspect_review_sources({"plan": {"program": "DANCE", "routine": "13", "revision": 1,
                                             "qualityNotes": ["invalid"]}})


class SourceLimitTests(unittest.TestCase):
    def test_standard_tail_and_outro_evidence_are_proven_from_physical_source(self):
        with tempfile.TemporaryDirectory() as directory:
            score = Path(directory) / "score.pdf"
            write_pdf(score, [[(100, "08. RIDE HOME / STRETCH")],
                              [(110, "OUTRO"), (130, "Final Song 3:40")]])
            tail = {"section": "T8", "title": "Ride Home", "variant": "standard", "duration": 310,
                    "sectionFunction": {"name": "RIDE HOME / STRETCH", "page": 1},
                    "sourceWithoutChapter": {"reason": "videoTailTooShort", "pdfPage": 1, "referenceSection": "T7"}}
            outro = {"section": "T9", "title": "Final Song", "variant": "standard", "duration": 220,
                     "sectionFunction": {"name": "OUTRO", "page": 2},
                     "sourceWithoutChapter": {"reason": "supplementaryOutro", "pdfPage": 2}}
            video = {"duration": 720}
            previous = {"section": "T7", "variant": "standard", "chapter": {"evidence": "audioMatched", "end": 440}}
            for row in (tail, outro):
                validate_source_chapter_limit(row, video, {"pageCount": 2})
            verify_source_chapter_limits(score, [previous, tail, outro], video)
            with self.assertRaisesRegex(ValueError, "片尾不足"):
                verify_source_chapter_limits(score, [previous, tail, outro], {"duration": 750})
            with self.assertRaisesRegex(ValueError, "附加收尾曲"):
                verify_source_chapter_limits(score, [previous, tail, {**outro, "title": "Wrong Song"}], video)

    def test_cross_release_retains_repeats_and_checks_each_edition(self):
        with tempfile.TemporaryDirectory() as directory:
            score = Path(directory) / "score.pdf"
            table = [(130, "60-MINUTE FORMAT", 310),
                     (152, "Track 03 Hills", 310), (174, "Track 06 Speed", 310),
                     (196, "Track 03 Hills", 310), (218, "Track 06 Speed", 310)]
            write_pdf(score, [[(100, "Mix-and-Match Formats", 310), *table], table])
            marked, ordinary = class_format_suggestions(score)
            self.assertEqual(marked.get("selectionScope"), "crossRelease")
            self.assertNotIn("selectionScope", ordinary)
            self.assertEqual([slot["sectionNumbers"] for slot in marked["slots"]], [[3], [6], [3], [6]])
            self.assertEqual(check_class_template_sources(score, [marked]), [])
            with self.assertRaisesRegex(ValueError, "原谱"):
                check_class_template_sources(score, [{**marked, "page": 2}])
            available = [{"section": f"T{number}", "variant": "standard"} for number in (3, 6)]
            blockers, limits = class_recording_findings(marked, available, cross_release_verified=True)
            self.assertFalse(blockers)
            self.assertTrue(limits)
            marked["slots"][2]["requiredDurationMinutes"] = 45
            blockers, limits = class_recording_findings(marked, available, cross_release_verified=True)
            self.assertIn("45 分钟版", blockers[0])
            self.assertFalse(limits)
