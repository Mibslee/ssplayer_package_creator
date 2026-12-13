from argparse import Namespace
from contextlib import redirect_stdout
from io import StringIO
import json
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch

from delivery_policy import class_recording_findings
from rpm_score import read_rpm_outros, rpm_outro_roster_issues
from ssroutine import (audio_only_score_variant, author_identity, check_class_template_sources, class_format_suggestions,
                       confirm_recording_plan, confirmation_values, identity, inspect_review_sources, labeled_album, plan, reviewed_song,
                       validate_confirmation, validate_confirmed_recordings, validate_manifest,
                       validate_source_chapter_limit, verify_source_chapter_limits, video_coverage_review)
from test_mixed_pdf import write_pdf


class ConfirmedRosterTests(unittest.TestCase):
    def test_dance_album_identifies_the_release_and_flags_another_project(self):
        recording = Path("03 Track.mp3")
        media = {"format": {"tags": {"album": "Les Mills DANCE 04"}}, "streams": []}
        source = (180, media)
        self.assertEqual(author_identity("LM DANCE", "04"), ("DANCE", "4"))
        self.assertEqual(labeled_album(recording, "DANCE", "4", source=source), (180, None, []))
        for program, edition in (("DANCE", "6"), ("TONE", "24")):
            with self.subTest(program=program, edition=edition):
                self.assertIn("DANCE 4", labeled_album(recording, program, edition, source=source)[1])

    def test_video_coverage_leaves_room_for_a_recording_the_matcher_missed(self):
        tracks = [
            {"selection": {"section": "T1", "variant": "standard"}, "duration": 108,
             "chapter": {"start": 5, "end": 113, "approved": True}},
            {"selection": {"section": "T5", "variant": "combo45"}, "duration": 105,
             "chapter": {"start": 110, "end": 215, "approved": False}},
            {"selection": {"section": "T6", "variant": "combo45"}, "duration": 99,
             "chapter": {"start": 228, "end": 327, "approved": True}},
        ]
        self.assertEqual(video_coverage_review(tracks, 327), {
            "unassignedRanges": [{"start": 0, "end": 5}, {"start": 113, "end": 228}],
            "recordingsToReview": [{"section": "T5", "variant": "combo45", "duration": 105}],
        })

    def test_bp_companion_recordings_stay_visible_for_model_review(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            source = root / "media"
            source.mkdir()
            names = ["01 Warm-up.mp3", "11 BP45 A Second song.mp3", "BP45 07 Third song.mp3",
                     "A-BP45 09 Fourth song.mp3", "12 EXPRESS Older short edit.mp3"]
            for name in names:
                (source / name).touch()
            args = Namespace(source=source, output=root / "plan.json", program="BP", routine="122", revision=None,
                             project_name=None, routine_name=None, credit=None, release_date=None,
                             cover=None, without_cover=True)
            with patch("ssroutine.labeled_album", return_value=(221, None, [])), redirect_stdout(StringIO()):
                plan(args)
            result = json.loads(args.output.read_text())
            self.assertEqual([item["section"] for item in result["music"]], ["T1"])
            self.assertCountEqual([Path(path).name for path in result["reviewSources"]], names[1:])
            self.assertCountEqual([item["file"] for item in result["musicWarnings"]], names[1:])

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

    def test_project_appearance_must_match_the_confirmed_plan(self):
        config = {"program": "DANCE", "routine": "13", "revision": 1, "projectName": "Dance",
                  "routineName": "Dance 13"}
        config["identityConfirmation"] = confirmation_values(config)
        validate_confirmation(config)
        self.assertNotIn("projectAppearance", config["identityConfirmation"])
        config["projectAppearance"] = {"icon": "dance"}
        with self.assertRaisesRegex(ValueError, "confirm-plan"):
            validate_confirmation(config)
        config["identityConfirmation"] = confirmation_values(config)
        validate_confirmation(config)
        config["projectAppearance"]["icon"] = "cycling"
        with self.assertRaisesRegex(ValueError, "confirm-plan"):
            validate_confirmation(config)

    def test_v1_manifest_validates_each_optional_project_appearance_field(self):
        manifest = {"schemaVersion": 1, "program": "DANCE", "routine": "13", "revision": 1,
                    "music": [{"section": "T1", "variant": "standard", "duration": 20,
                               "asset": {"ext": "m4a", "bytes": 10, "sha256": "a" * 64}}]}
        assets = validate_manifest(manifest)
        for appearance in ({"icon": "dance"}, {"colorHex": "684eb5"},
                           {"icon": "stepAerobics", "colorHex": "684EB5"}):
            with self.subTest(appearance=appearance):
                self.assertEqual(validate_manifest({**manifest, "projectAppearance": appearance}), assets)
        for appearance in ({}, None, {"icon": "figure.dance"}, {"icon": ["dance"]},
                           {"colorHex": "#684EB5"}, {"colorHex": "ABC"}, {"colorHex": "ABCDEF\n"},
                           {"symbol": "dance", "colorHex": "684EB5"}):
            with self.subTest(appearance=appearance), self.assertRaisesRegex(ValueError, "projectAppearance"):
                validate_manifest({**manifest, "projectAppearance": appearance})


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


class RPMOutroRosterTests(unittest.TestCase):
    def setUp(self):
        directory = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.source = Path(directory.name).resolve()
        self.score = self.source / "score.pdf"
        write_pdf(self.score, [[(100, "MUSIC"), (130, "POSITION", 230), (154, "Outro /"), (166, "2:28")],
                               [(100, "MUSIC"), (125, "08", 302), (138, "Cooldown (3:18)", 337),
                                (174, "OUTRO", 302), (187, "Don’t Depend (3:41)", 337)]])

    def test_uses_the_music_list_and_requires_a_unique_matching_recording(self):
        printed = read_rpm_outros(self.score)
        self.assertEqual(printed, [(2, "Don’t Depend")])
        outro = {"section": "T9", "title": "Don't Depend", "variant": "outro"}
        for tracks in ([], [{**outro, "title": "Another song"}], [{**outro, "section": "T8"}]):
            self.assertIn("原谱第 2 页列有 OUTRO《Don’t Depend》", rpm_outro_roster_issues(printed, tracks)[0])
        self.assertEqual(rpm_outro_roster_issues(printed, [outro]), [])
        legacy = {**outro, "variant": "standard"}
        self.assertEqual(rpm_outro_roster_issues(printed, [legacy]), [])
        for extra in (legacy, {**legacy, "title": "A different recording"}):
            self.assertIn("多份录音冲突", rpm_outro_roster_issues(printed, [outro, extra])[0])
        self.assertEqual(rpm_outro_roster_issues(printed, [outro, {**legacy, "variant": "bonus"}]), [])


    def test_plan_recognizes_numbered_and_named_outro_with_original_score(self):
        for filename in ("09 Don't Depend.mp3", "OUTRO Don't Depend.mp3", "OUTRO Another song.mp3"):
            with self.subTest(filename=filename):
                audio = self.source / filename
                audio.write_bytes(b"recording")
                args = Namespace(source=self.source, output=self.source / f"{filename}.json",
                                 program="RPM", routine="111", revision=1, project_name=None,
                                 routine_name=None, credit="", release_date=None, cover=None,
                                 without_cover=True)
                with patch("ssroutine.labeled_album", return_value=(221, None, [])), redirect_stdout(StringIO()):
                    plan(args)
                chosen = json.loads(args.output.read_text())
                audio.unlink()
                if "Another song" in filename:
                    self.assertEqual(chosen["music"], [])
                    self.assertIn(str(audio), chosen["reviewSources"])
                    self.assertIn("原谱第 2 页列有 OUTRO", chosen["musicWarnings"][0]["reason"])
                else:
                    self.assertEqual(chosen["music"], [{"section": "T9", "variant": "outro",
                                                        "file": str(audio), "title": "Don’t Depend"}])
                    self.assertNotIn(str(audio), chosen["reviewSources"])
                    self.assertEqual(chosen["musicWarnings"], [])

    def test_reconfirmed_incomplete_plan_still_fails_encoding_preflight(self):
        audio = self.source / "08 Cooldown.mp3"
        audio.write_bytes(b"cooldown")
        song = {"section": "T8", "variant": "standard", "file": str(audio)}
        config = {"program": "RPM", "routine": "111", "revision": 1,
                  "projectName": "RPM", "routineName": "RPM 111",
                  "music": [song], "pdf": str(self.score)}
        config["identityConfirmation"] = confirm_recording_plan(config)
        review = {"plan": config, "pdf": {"source": identity(self.score), "pageCount": 2},
                  "tracks": [{"source": identity(audio), "duration": 198}]}
        with self.assertRaisesRegex(ValueError, "原谱第 2 页列有 OUTRO"):
            inspect_review_sources(review, for_delivery=True)


class SourceLimitTests(unittest.TestCase):
    def test_an_unfilmed_combo_needs_a_verified_edition_and_function(self):
        song = {"section": "T7", "variant": "combo45"}
        record = {"sourceVariantWithoutVideo": True, "sectionFunction": {"approved": True}}
        self.assertFalse(audio_only_score_variant(song, record))
        record["classEdition"] = {"minutes": 45, "approved": True}
        self.assertTrue(audio_only_score_variant(song, record))
        record["chapter"] = {"approved": True}
        self.assertFalse(audio_only_score_variant(song, record))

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
