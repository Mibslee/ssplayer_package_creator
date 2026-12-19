"""Regressions for source decisions and the actual coach-facing result."""
from argparse import Namespace
from contextlib import redirect_stdout
from io import StringIO
import json
from pathlib import Path
import subprocess
import tempfile
from unittest import TestCase
from unittest.mock import patch
import wave

from PIL import Image

from app_readiness import readiness
from cover_artwork import study_cover
from delivery_policy import assess_delivery, class_recording_findings
from media_analysis import complete_packet_clock
from qa_phone import timeline_sample
from qa_preview import missing_printed_columns, missing_rpm_details, mismatched_action_counts
from score_review import (packet_digest, reviewed_timeline_pages, unreviewed_rows,
                          verify_timeline_recording)
from score_evidence import compare_score_pdfs
from ssroutine import (check_class_template_sources, identity, pending_source_choices,
                       muscle_growth_candidates, muscle_growth_delivery_checks, review_problems, reviewed_song, validate_class_templates,
                       validate_cues, validate_source_chapter_limit, verify_source_chapter_limits)
from test_mixed_pdf import write_pdf


def recording(section="T1", variant="standard", **values):
    return {"section": section, "variant": variant, **values}


class MaterialChoices(TestCase):
    def test_unselected_discovered_audio_remains_actionable(self):
        plan = {"program": "ROW", "routine": "8", "music": [recording(file="/local/first.mp3")],
                "sourceAudioFiles": ["/local/first.mp3", "/local/bonus.mp3", "/local/notes.mp3"],
                "reviewSources": ["/local/second-language.pdf", "/local/video.mp4"],
                "pdf": "/local/score.pdf", "sourceDecisions": {"/local/notes.mp3": "Spoken setup notes"}}
        self.assertEqual(pending_source_choices(plan), ["/local/bonus.mp3", "/local/video.mp4"])
        report = readiness(plan, stage="plan")
        self.assertEqual(report["pendingMediaChoices"], pending_source_choices(plan))
        draft = {"plan": plan, "tracks": [{"duration": 40}]}
        self.assertTrue(any("bonus.mp3" in note for note in review_problems(draft, source_limited=True)))
        plan["music"].append(recording("T2", file="/local/bonus.mp3"))
        plan["video"] = "/local/video.mp4"
        self.assertEqual(pending_source_choices(plan), [])

    def test_omitted_cover_is_not_reported_as_present(self):
        report = readiness({"program": "ROW", "routine": "8", "music": [recording()],
                            "coverSelection": {"omit": True}}, stage="plan")
        self.assertFalse(report["hasCover"])
        self.assertTrue(any("发行日期" in note for note in report["observations"]))
        self.assertTrue(any("封面" in note for note in report["observations"]))

    def test_linked_slots_cannot_mix_incompatible_editions(self):
        template = {"name": "Flow", "slots": [{"sectionNumbers": [1], "sectionCodes": ["T1A", "T1B"],
                                               "selectionMode": "consecutive"}]}
        songs = [recording("T1A", classDurationMinutes=30), recording("T1B", "alternative", classDurationMinutes=45)]
        self.assertTrue(class_recording_findings(template, songs)[0])
        self.assertEqual(class_recording_findings(template, songs + [
            recording("T1B", classDurationMinutes=30)]), ([], []))

    def test_coach_targets_include_actual_columns_and_actual_course_length(self):
        cue = {"time": 8, "page": 1, "action": "Step", "counts": "8", "repetitions": "2x"}
        track = recording(duration=123, pdfPage=1, cues=[cue],
                         chapter={"evidence": "audioMatched", "start": 10, "end": 133})
        template = {"name": "Flow", "key": "flow", "minutes": 10, "slots": [{"sectionNumbers": [1]}]}
        result = readiness({"program": "ROW", "routine": "8", "music": [track]}, [template])
        sample = result["tracks"][0]["samples"][0]
        self.assertEqual((sample["action"], sample["counts"], sample["repetitions"], sample["videoTime"]),
                         ("Step", "8", "2x", 18))
        self.assertEqual(result["customClasses"][0]["filledMusicSeconds"], 123)
        self.assertFalse(result["appImportVerified"])


class IndependentReadingTests(TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name)
        self.pdf = self.root / "score.pdf"
        write_pdf(self.pdf, [[(100, "FLOW / motion matrix"), (150, "08 seconds: Step")],
                             [(100, "Coach notes / breathing and movement options")]])
        self.pdf_info = {"asset": identity(self.pdf), "pageCount": 2}
        self.audio = self.root / "music.wav"
        self.other = self.root / "other.wav"
        for path, value in [(self.audio, 1), (self.other, 2)]:
            with wave.open(str(path), "wb") as stream:
                stream.setparams((1, 2, 8000, 0, "NONE", "not compressed"))
                stream.writeframes(value.to_bytes(2, "little") * 8000)
        self.cue = {"time": 8, "page": 1, "action": "Step", "counts": "8", "repetitions": "2x"}
        self.evidence = {"pdfSHA256": self.pdf_info["asset"]["sha256"],
                         "audioPacketSHA256": packet_digest(self.audio), "pages": [
                            {"page": 1, "sourceReading": "Read both exercise and count in the movement matrix",
                             "recordingBasis": "Reviewed the selected rehearsal clock",
                             "rows": [self.cue]}]}

    def test_model_reading_is_page_specific_and_bound_to_actual_data(self):
        song = recording(duration=30, cues=[self.cue], sourceTimelineReview=self.evidence)
        self.assertEqual(reviewed_timeline_pages(song, self.pdf_info), {1})
        self.assertEqual(unreviewed_rows(song, [self.cue, {**self.cue, "page": 2}]), [{**self.cue, "page": 2}])
        verify_timeline_recording(song, self.audio)
        with self.assertRaisesRegex(ValueError, "另一份录音"):
            verify_timeline_recording(song, self.other)
        with self.assertRaisesRegex(ValueError, "研判与实际交付"):
            validate_cues({**song, "cues": [{**self.cue, "repetitions": "3x"}]}, self.pdf_info)
        with self.assertRaisesRegex(ValueError, "当前 PDF"):
            reviewed_timeline_pages(song, {**self.pdf_info, "asset": {"sha256": "0" * 64}})

    def test_untimed_original_has_an_explicit_usable_pdf_path(self):
        evidence = {**self.evidence, "pages": [
            {"page": 2, "sourceReading": "Breathing coaching explanation has no exercise clock",
             "recordingBasis": "Reviewed the recording and entry; individual movements are not timed",
             "rows": []}]}
        track = {"duration": 30, "pdfOpeningPage": 2, "sourceTimelineReview": evidence,
                 "sectionFunction": {"name": "Breathing", "page": 2, "approved": True},
                 "chapter": {"start": 0, "end": 30, "approved": True, "evidence": "audioMatched"}}
        plan = {"program": "FLOW", "routine": "1", "pdf": str(self.pdf), "video": "lesson.mp4",
                "music": [recording(file=str(self.audio))]}
        self.assertFalse(review_problems({"plan": plan, "tracks": [track]}))
        song = reviewed_song(plan["music"][0], track, self.pdf_info, {"duration": 30})
        self.assertEqual(song["pdfPage"], 2)
        self.assertNotIn("cues", song)

    def test_manual_class_reading_requires_actual_slot_bindings(self):
        slot = {"sectionNumbers": [1]}
        template = {"key": "flow", "name": "Flow 30", "page": 1, "minutes": 30, "slots": [slot],
                    "sourceFormatReview": {"pdfSHA256": self.pdf_info["asset"]["sha256"],
                                           "pages": [1], "sourceReading": "Read the numbered flow chart",
                                           "minutes": 30, "slots": [{"printed": "01 Step", "selection": slot}]}}
        validate_class_templates([template], self.pdf_info)
        self.assertEqual(check_class_template_sources(self.pdf, [template], include_omissions=True, pdf=self.pdf_info), [])
        changed = {**template, "slots": [{"sectionNumbers": [2]}]}
        with self.assertRaisesRegex(ValueError, "选曲观察"):
            validate_class_templates([changed], self.pdf_info)

    def test_unrepresentable_format_can_keep_its_real_source_page(self):
        candidate = {"key": "combined", "name": "Combined Flow", "minutes": 30, "page": 1, "slots": [],
                     "sourceReview": ["choose two linked combinations"]}
        decision = {"key": "combined", "page": 1, "pdfSHA256": self.pdf_info["asset"]["sha256"],
                    "sourceReading": "Nested linked choices on the original diagram",
                    "basis": "The current single slot cannot keep the linked combination",
                    "disposition": "pdfOnly"}
        with patch("ssroutine.class_format_suggestions", return_value=[candidate]):
            self.assertTrue(check_class_template_sources(self.pdf, [], include_omissions=True))
            limitations = []
            self.assertEqual(check_class_template_sources(
                self.pdf, [], include_omissions=True, source_format_decisions=[decision],
                reviewed_format_limitations=limitations, pdf=self.pdf_info), [])
            self.assertEqual(len(limitations), 1)
        detail = limitations[0]
        result = assess_delivery({"pdf": self.pdf_info, "sourceFormatDecisions": [decision]},
            {"checks": {"formats": {"issues": [], "conditions": [detail]}},
             "sourceLimitations": [{"check": "formats", "code": "reviewed_format_pdf_only", "detail": detail}]})
        self.assertEqual(result["status"], "readyWithLimitations")

    def test_missing_clip_requires_review_of_uncovered_video_ranges(self):
        earlier = recording(chapter={"start": 10, "end": 30, "evidence": "audioMatched"}, duration=20)
        video = {"duration": 50}
        song = recording("T2", sectionFunction={"name": "Recovery", "page": 2}, duration=10,
            sourceWithoutChapter={"reason": "reviewedSourceGap", "pdfPage": 2,
                "recordingBasis": "Second recording is a separate recovery exercise",
                "reviewedRanges": [{"start": 0, "end": 10, "content": "Welcome"},
                                  {"start": 30, "end": 50, "content": "Closing remarks"}]})
        validate_source_chapter_limit(song, video, self.pdf_info, "FLOW")
        verify_source_chapter_limits(self.pdf, [earlier, song], video)
        song["sourceWithoutChapter"]["reviewedRanges"].pop()
        with self.assertRaisesRegex(ValueError, "视频尾端"):
            verify_source_chapter_limits(self.pdf, [earlier, song], video)

    def test_known_project_can_use_verified_new_layout_but_cannot_change_its_release(self):
        altered = self.root / "changed-layout.pdf"
        write_pdf(altered, [[(100, "MUSCLE GROWTH 8"), (150, "NEW COACH MATRIX")],
                            [(100, "Flow and recovery"), (140, "8 seconds: Step")]])
        song = recording(duration=30, pdfPage=2, cues=[{**self.cue, "page": 2}],
                         sectionFunction={"name": "Flow and recovery", "page": 2})
        _, _, warnings, known = muscle_growth_candidates(altered, [song], "8")
        self.assertFalse(known)
        self.assertTrue(warnings)
        self.assertTrue(muscle_growth_delivery_checks(altered, [song], "8")[3])
        song["sectionFunctionReview"] = {"page": 2, "observedHeading": "Flow and recovery", "recordingBasis": "Reviewed source"}
        song["sourceTimelineReview"] = {**self.evidence, "pdfSHA256": identity(altered)["sha256"], "pages": [
            {"page": 2, "sourceReading": "Flow and recovery: one timing at 8 seconds",
             "recordingBasis": "Verified independent recording", "rows": song["cues"]}]}
        self.assertFalse(muscle_growth_delivery_checks(altered, [song], "8")[3])
        with self.assertRaisesRegex(ValueError, "封面明确对应"):
            muscle_growth_candidates(altered, [song], "9")


class ActualPresentationTests(TestCase):
    def test_missing_display_fields_are_visible_even_if_timings_match(self):
        source = {"page": 1, "time": 10, "action": "Title\nStep", "counts": "8", "repetitions": "2x",
                  "actionRows": [{"actionLine": 1, "counts": "8"}]}
        actual = {"page": 1, "time": 10, "action": source["action"]}
        self.assertEqual(missing_printed_columns([source], [actual]), [(1, 10, "counts"), (1, 10, "repetitions")])
        self.assertEqual(mismatched_action_counts([source], [actual]), [10])
        reference = {"time": 7, "page": 1, "action": "RIDE EASY", "cycling": {"pace": "1/2"},
                     "level": {"red": 0.2, "green": 0.8, "blue": 0.1}}
        actual = {key: value for key, value in reference.items() if key not in ("cycling", "level")}
        self.assertEqual(missing_rpm_details([reference], [actual]), [(1, 7, ["pace", "level"])])
        self.assertEqual(missing_rpm_details([reference], [reference]), [])
        self.assertEqual(timeline_sample({"cues": [{"time": 0, "action": "Warm-up"},
                                                    {**source, "time": 10}]}), 10)

    def test_exact_whole_recording_uses_direct_media_evidence(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            audio, other, video = root / "audio.m4a", root / "other.m4a", root / "video.mp4"
            for path, frequency in [(audio, 440), (other, 640)]:
                subprocess.run(["ffmpeg", "-nostdin", "-v", "error", "-f", "lavfi", "-i",
                                f"sine=frequency={frequency}:duration=2", "-c:a", "aac", str(path)],
                               check=True, capture_output=True, timeout=30)
            subprocess.run(["ffmpeg", "-nostdin", "-v", "error", "-f", "lavfi", "-i",
                            "color=size=96x96:rate=12:duration=2", "-i", str(audio),
                            "-map", "0:v", "-map", "1:a", "-c:v", "mpeg4", "-c:a", "copy", str(video)],
                           check=True, capture_output=True, timeout=30)
            song = recording(duration=2, chapter={"start": 0, "end": 2, "evidence": "audioMatched"})
            proof = complete_packet_clock(song, audio, video)
            self.assertEqual(proof["status"], "measured")
            self.assertGreater(proof["packetClock"]["packetsVerified"], 0)
            self.assertEqual(proof["windows"], [])
            self.assertIsNone(complete_packet_clock(song, other, video))

    def test_cover_study_produces_a_real_smaller_candidate(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            source = root / "source.png"
            Image.effect_noise((1000, 1000), 100).convert("RGB").save(source)
            dest = root / "study"
            with redirect_stdout(StringIO()):
                study_cover(Namespace(cover=source, output_dir=dest, edge=[800, 600], copies=17))
            report = json.loads((dest / "cover-study.json").read_text())
            self.assertTrue(report["alternatives"])
            self.assertTrue(Path(report["comparison"]).is_file())
            for alternative in report["alternatives"]:
                self.assertLess(alternative["bytes"], report["sourceBytes"])
                self.assertEqual(alternative["estimatedCopiesSavedBytes"], 17 * alternative["savedBytes"])

    def test_pdf_study_surfaces_changed_teaching_content_and_actual_size(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            original, candidate = root / "original.pdf", root / "candidate.pdf"
            write_pdf(original, [[(100, "01 WORK 40 seconds"), (150, "02 REST 20 seconds")]])
            write_pdf(candidate, [[(100, "01 WORK 40 seconds")]])
            dest = root / "study"
            with redirect_stdout(StringIO()):
                compare_score_pdfs(original, candidate, dest)
            report = json.loads((dest / "pdf-study.json").read_text())
            self.assertTrue(report["pageCountMatches"])
            self.assertFalse(report["pages"][0]["textMatches"])
            self.assertGreater(report["pages"][0]["meanPixelDifference"], 0)
            self.assertEqual(report["savedBytes"], original.stat().st_size - candidate.stat().st_size)
            self.assertTrue((dest / "compare-page-0001.png").is_file())
