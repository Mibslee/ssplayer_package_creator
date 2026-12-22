"""Synthetic exercises for source-led interpretation and fresh-library projections."""

from copy import deepcopy
from hashlib import sha256
import json
import os
from pathlib import Path
import struct
import tempfile
from unittest import TestCase
from unittest.mock import patch

from app_catalog import catalog_check
from app_readiness import action_coverage, inspect_input, native_placements, readiness, review_projection
from clock_probe import summarize
from custom_classes import custom_formats
from score_clock import reference_pair
from score_review import check_source_corrections, corrected_observations
from ssroutine import move_tempo_evidence, reviewed_song, validate_cues, validate_slots


def recording(code="T1", variant="standard", **fields):
    return {"section": code, "variant": variant, **fields}


def local_course(rows, **slot):
    template = {"key": "short", "name": "Express", "minutes": 30, "slots": [slot]}
    return custom_formats([template], rows, [])[0]["slots"][0]


class TargetCatalogue(TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        env = patch.dict(os.environ, SSPLAYER_CATALOG_DIR=temp.name)
        env.start()
        self.addCleanup(env.stop)
        self.path = Path(temp.name) / "bodypump-catalog-v2.json"
        tracks = [{"sectionCode": "T1", "sectionRole": "demo", "variantType": "bonus",
                   "canonicalTitle": title, "catalogTrackID": key, "segmentCodes": []}
                  for title, key in [("Alpha", "a"), ("Beta", "b")]]
        data = {"schemaVersion": 2, "programID": "bodypump", "snapshotBuild": "example",
                "releases": [{"releaseKey": {"programID": "bodypump", "releaseID": "7"}, "tracks": tracks}]}
        data["hash"] = sha256(json.dumps(data, sort_keys=True, separators=(",", ":")).encode()).hexdigest()
        self.path.write_text(json.dumps(data))

    def test_ambiguous_title_never_forces_a_binding(self):
        song = recording(variant="bonus", title="Alpha")
        report = catalog_check("BP", "07", [song])
        self.assertEqual(report["status"], "conflict")
        self.assertEqual(len(report["matches"][0]["candidates"]), 2)
        self.assertTrue(catalog_check("BP", "7", [dict(song, variant="alternative", catalogTrackID="a")])["blockers"])

    def test_edition_and_printed_variant_are_independent(self):
        songs = [recording(variant="bonus", catalogTrackID=i, scoreVariant="combo45") for i in ["a", "b"]]
        report = catalog_check("BP", "7", songs)
        self.assertEqual(report["status"], "matched")
        self.assertEqual([m["catalogTrackID"] for m in report["matches"]], ["a", "b"])
        self.assertEqual(report["snapshotBuild"], "example")
        self.assertTrue(catalog_check("BP", "7", [songs[0], songs[0]])["blockers"])

    def test_unlisted_release_is_custom_not_a_catalogue_error(self):
        result = catalog_check("BP", "8", [recording()])
        self.assertEqual(result["status"], "customFallback")
        self.assertFalse(result["blockers"])
        self.assertTrue(catalog_check("BP", "8", [recording(), recording()])["blockers"])

    def test_absent_snapshot_is_not_a_success_or_a_compulsory_dependency(self):
        with patch.dict(os.environ, SSPLAYER_CATALOG_DIR="", SSPLAYER_CREATOR_CONFIG_DIR=str(self.path.parent)):
            report = catalog_check("BP", "7", [recording()])
            self.assertEqual(report["status"], "unverified")
            self.assertFalse(report["blockers"])

    def test_changed_snapshot_is_not_served_from_cache(self):
        catalog_check("BP", "7", [recording()])
        self.path.write_text(self.path.read_text().replace("Alpha", "Different"))
        with self.assertRaisesRegex(ValueError, "摘要"):
            catalog_check("BP", "7", [recording()])


class CoachingProjection(TestCase):
    def test_custom_project_can_map_printed_variant_without_native_catalog_id(self):
        songs = [recording(variant="standard", scoreVariant="bonus")]
        validate_slots("BS", songs)
        with self.assertRaises(ValueError):
            validate_slots("BP", songs)

    def test_custom_rejects_reused_audio_but_preserves_unknown_projects(self):
        asset = {"sha256": "one"}
        songs = [recording(asset=asset), recording("T2", asset=asset)]
        self.assertTrue(catalog_check("ROW", "1", songs)["blockers"])
        report = readiness({"program": "ROW", "routine": "1", "music": songs[:1], "pdf": True})
        self.assertFalse(report["appImportVerified"])
        self.assertFalse(report["blockers"])
        self.assertTrue(report["observations"])

    def test_native_slot_rejects_an_incompatible_duration_and_does_not_consume_half_a_pair(self):
        songs = [recording(), recording("T2", "combo45")]
        template = {"slots": [{"sectionCodes": ["T1", "T2"], "selectionMode": "consecutive"},
                              {"sectionNumbers": [1]}, {"sectionNumbers": [2], "requiredDurationMinutes": 45}]}
        slots = native_placements(template, songs, songs)
        self.assertEqual([s["positions"] for s in slots], [[], [1], [2]])

    def test_custom_split_requires_a_complete_single_edition(self):
        slot = dict(sectionNumbers=[1], selectionMode="consecutive", sectionCodes=["T1A", "T1B"])
        mixed = [recording("T1A"), recording("T1B", "alternative")]
        self.assertTrue(local_course(mixed, **slot)["missing"])
        self.assertEqual(local_course(mixed + [recording("T1B")], **slot)["positions"], [1, 3])
        self.assertTrue(local_course([recording("T1A")], sectionNumbers=[1])["missing"])

    def test_custom_leaves_equal_alternatives_and_optional_choices_for_coach(self):
        songs = [recording(variant="alternative"), recording(variant="bonus")]
        self.assertTrue(local_course(songs, sectionNumbers=[1])["missing"])
        slot = local_course(songs[:1], sectionNumbers=[1], isOptional=True)
        self.assertFalse(slot["missing"])
        self.assertEqual(slot["positions"], [])

    def test_custom_relocates_a_single_to_make_another_position_usable(self):
        songs = [recording(), recording("T2"), recording("T3")]
        template = {"name": "Flow", "key": "a", "minutes": 30,
                    "slots": [{"sectionNumbers": n} for n in [[1, 2], [1, 3], [1, 3]]]}
        slots = custom_formats([template], songs, [])[0]["slots"]
        self.assertEqual(sorted(slot["positions"][0] for slot in slots), [1, 2, 3])

    def test_custom_can_prefer_the_correct_duration(self):
        songs = [recording(), recording("T2", classDurationMinutes=30)]
        self.assertEqual(local_course(songs, sectionNumbers=[1, 2])["positions"], [2])

    def test_review_never_promotes_a_candidate_chapter(self):
        review = {"plan": {"music": [recording()], "program": "ROW", "routine": "7"},
                  "tracks": [{"chapter": {"start": 50, "end": 90, "evidence": "audioMatched", "approved": False},
                              "cues": {"approved": False, "rows": [{"time": 6, "page": 1, "action": "Row"}]}}]}
        original = deepcopy(review)
        result = review_projection(review)
        self.assertEqual(len(result["unconfirmed"]), 2)
        self.assertIsNone(result["tracks"][0]["samples"][0]["videoTime"])
        self.assertEqual(original, review)

    def test_stale_candidate_after_swapping_recording_is_explicit(self):
        data = {"plan": {"program": "FLOW", "routine": "1", "music": [recording("T1A")]},
                "tracks": [{"selection": recording("T1B")}]}
        self.assertTrue(review_projection(data)["blockers"])

    def test_only_covered_actions_receive_video_targets(self):
        anchors = [{"trackTime": t, "videoTime": v} for t, v in [(4, 80), (14, 99), (20, 103)]]
        rows = [{"time": t, "page": 1, "action": "Cycle"} for t in (1, 4, 9, 20, 24)]
        rows[2].update(block=1, counts="8", repetitions="2x", musicPhraseCounts=["2x8"])
        song = recording(cues=rows, chapter={"partialClockAnchors": anchors})
        report = action_coverage(song, 1)
        self.assertEqual(report["videoTargets"], 3)
        self.assertEqual(report["columns"]["counts"], 1)
        self.assertEqual([row["videoTime"] for row in report["samples"]], [None, 80, 89.5, 103, None])
        song["chapter"] = {"evidence": "visuallyConfirmed", "start": 80, "end": 103}
        self.assertEqual(action_coverage(song, 1)["videoTargets"], 0)


class EvidenceChecks(TestCase):
    def setUp(self):
        self.proposal = {"rows": [{"time": 8, "page": 7, "action": "Move"},
                                  {"time": 43, "page": 7, "action": "恢复", "counts": "4"},
                                  {"time": 68, "page": 8, "action": "Next"}]}
        self.edit = {"page": 7, "printedAction": "恢复", "candidateTime": 43, "observedTime": 48,
                     "recordingBasis": "rest at second 48"}

    def test_isolated_ocr_correction_preserves_columns_and_checks_final_target(self):
        song = recording(scoreTimeCorrections=[self.edit])
        reviewed = corrected_observations(song, self.proposal, 8)
        self.assertEqual(self.proposal["rows"][1]["time"], 43)
        self.assertEqual(reviewed["rows"][1]["counts"], "4")
        song["cues"] = reviewed["rows"]
        check_source_corrections(None, [song], "ROW", 8, [self.proposal])
        song["cues"][1]["time"] = 46
        with self.assertRaises(ValueError):
            check_source_corrections(None, [song], "ROW", 8, [self.proposal])

    def test_correction_cannot_hide_conflicting_actions(self):
        for changes in ({"page": 8}, {"observedTime": 70}, {"observedTime": 8}, {"printedAction": "Other"},
                        {"recordingBasis": ""}, {"candidateTime": True}):
            with self.subTest(changes=changes), self.assertRaises(ValueError):
                corrected_observations(recording(scoreTimeCorrections=[{**self.edit, **changes}]), self.proposal, 8)

    def test_tempo_is_applied_once_and_never_exposed_as_a_negative_lead_in(self):
        clock = {"basis": "tempoMatchedRecording", "timeScale": 1.02, "offsetSeconds": -.05,
                 "referenceSection": "T1", "referenceVariant": "standard",
                 "observations": [{"scoreSecond": t, "musicSecond": t * 1.02 - .05} for t in (5, 40, 80)]}
        record = {"duration": 100, "scoreClock": clock, "cues": {**self.proposal, "pages": [7, 8], "approved": True}}
        song = reviewed_song(recording(variant="alternative"), record, {"pageCount": 8}, None, program="FLOW")
        self.assertNotIn("scoreClock", song)
        self.assertEqual(song["cues"][0]["time"], 8.11)
        old = deepcopy(song)
        old["scoreClock"] = old.pop("sourceScoreClock")
        with self.assertRaises(ValueError):
            validate_cues(old, {"pageCount": 8})
        for _ in range(2):
            move_tempo_evidence({"music": [old]})
        self.assertEqual(old, song)

    def test_reference_is_not_chosen_by_order(self):
        pairs = [(recording(catalogTrackID=key), key) for key in ("first", "second")]
        clock = {"referenceSection": "T1", "referenceVariant": "standard"}
        with self.assertRaises(ValueError):
            reference_pair(clock, pairs)
        clock["referenceCatalogTrackID"] = "second"
        self.assertEqual(reference_pair(clock, pairs)[1], "second")

    def test_probe_groups_bands_and_surfaces_edits(self):
        points = [{"trackTime": t, "delta": -0.25, "gap": .08, "correlation": .4} for t in (1, 5, 9)]
        self.assertEqual(summarize(points * 3, 10)["hypotheses"][0]["distinctWindows"], 3)
        self.assertEqual(summarize(points, 10)["pattern"], "possibleOffset")
        self.assertEqual(summarize(points, 40)["pattern"], "localized")
        self.assertEqual(summarize(points[:1] * 3, 10)["pattern"], "inconclusive")
        edits = [dict(p, trackTime=p["trackTime"] + 10, delta=-1) for p in points]
        self.assertEqual(summarize(points + edits, 20)["pattern"], "competingOffsets")

    def test_corrupt_payload_and_wrong_identity_are_reported_separately(self):
        def attr(data):
            return {"bytes": len(data), "ext": "mp3", "sha256": sha256(data).hexdigest()}
        m = {"program": "ROW", "routine": "2", "revision": 1, "schemaVersion": 1, "music": [
            recording(duration=20, asset=attr(b"abc")), recording("T2", duration=20, asset=attr(b"def"))]}
        with tempfile.TemporaryDirectory() as directory:
            file = Path(directory) / "exercise.ssroutinesigned"
            for broken in (False, True):
                raw = json.dumps(m).encode()
                contents = b"SSRS0001" + struct.pack(">I", 2) + b"{}SSRT0001" + struct.pack(">I", len(raw)) + raw
                file.write_bytes(contents + (b"xxxdef" if broken else b"abcdef"))
                report = inspect_input(file, payloads=True)
                self.assertEqual(bool(report["blockers"]), broken)
                self.assertEqual(report["payloads"]["verified"][-1], "music[2]")
                self.assertFalse(report["appImportVerified"])
                self.assertTrue(report["wrapped"])
                m["music"][1]["section"] = "T1"
            file.write_bytes(contents + b"abc")
            self.assertTrue(inspect_input(file, payloads=True)["blockers"])
