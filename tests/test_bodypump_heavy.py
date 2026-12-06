from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch

from test_mixed_pdf import write_pdf
from bodypump import expand_blocks, heavy_timeline_mismatches
from media_analysis import class_format_suggestions, extract_cues
from ssroutine import author_identity, check_class_template_sources, labeled_album, track_stem


class BodyPumpHeavyTests(unittest.TestCase):
    def test_official_album_and_edition_aliases_keep_heavy_separate(self):
        self.assertEqual(author_identity("BODYPUMP HEAVY™", "BP HEAVY05"), ("BPH", "5"))
        self.assertEqual(author_identity("Les Mills BP Heavy", "05"), ("BPH", "5"))
        self.assertEqual(author_identity("BODYPUMP", "05"), ("BP", "5"))
        self.assertEqual(track_stem("BP HEAVY 05 04 Medley", "BPH", "5"), "04 Medley")
        album = {"format": {"tags": {"album": "BODYPUMP HEAVY™ 05"}}, "streams": []}
        with patch("ssroutine.probe", return_value=(100, album)):
            self.assertIsNone(labeled_album(Path("04.mp3"), "BPH", "5")[1])
            self.assertIn("BPH 5", labeled_album(Path("04.mp3"), "BP", "5")[1])
            self.assertIn("BPH 5", labeled_album(Path("04.mp3"), "BPH", "6")[1])

    def test_heavy_repeats_keep_exact_phrases_and_use_printed_closing_recovery(self):
        def cue(time, action, phrase, **fields):
            return dict(time=time, page=6, action=action, _phraseCounts=phrase,
                        counts="", musicPhraseCounts=[phrase], **fields)

        rows = [
            cue(0, "Set up BARBELL", "4x8", block=1),
            cue(16, "4/4 LUNGE", "8x8", repetitions="4x"),
            cue(46, "RECOVERY: Set up PRESS", "4x8"),
            cue(62, "2/2 PRESS", "8x8", repetitions="8x"),
            cue(92, "RECOVERY: Reset BARBELL", "4x8"),
            cue(108, "REPEAT BLOCK 1", "24x8", block=2),
            cue(184, "RECOVERY: Bar down", "1x8"),
        ]
        expanded, evidence = expand_blocks(rows, 204, phrase_key="_phraseCounts", heavy_score=True)
        self.assertEqual(evidence[0]["times"], [108, 138, 154])
        self.assertEqual([row["time"] for row in expanded[-4:]], [108, 138, 154, 184])
        self.assertEqual(expanded[-4]["musicPhraseCounts"], ["8x8"])
        self.assertEqual(expanded[-4]["repetitions"], "4x")
        self.assertEqual(expanded[-1]["action"], "RECOVERY: Bar down")
        self.assertEqual(heavy_timeline_mismatches(expanded, expanded), [])
        bad = [{**row, "counts": row["_phraseCounts"]} if row["time"] == 108 else row for row in expanded]
        self.assertEqual(heavy_timeline_mismatches(expanded, bad), [(108, "counts")])
        self.assertEqual(expand_blocks(rows, 204, phrase_key="_phraseCounts"), (rows, []))

    def test_repeated_verse_starts_on_the_lift_and_resizes_the_closing_recovery(self):
        def cue(time, action, phrase, music="", **extra):
            return dict(time=time, page=5, action=action, music=music, counts="",
                        _phraseCounts=phrase, musicPhraseCounts=[phrase], **extra)
        rows = [cue(0, "Set up BAR", "2x8", "Intro /", block=1),
                cue(7, "DEADLIFT", "8x8", "V / Start"),
                cue(38, "RECOVERY: Reset", "8x8"),
                cue(69, "REPEAT BLOCK 1", "18x8", "V / Start", block=2),
                cue(138, "REPEAT BLOCK 1\nOPTION: Heavier\nRECOVERY: Stretch", "10x8",
                    "V / Start", block=3)]
        expanded, evidence = expand_blocks(rows, 182, phrase_key="_phraseCounts", heavy_score=True)
        self.assertEqual([item["sourceStart"] for item in evidence], [7, 7])
        self.assertEqual([item["time"] for item in expanded[-4:]], [69, 100, 138, 169])
        self.assertEqual([item["musicPhraseCounts"] for item in expanded[-4:]],
                         [["8x8"], ["10x8"], ["8x8"], ["2x8"]])
        self.assertEqual((expanded[-2]["action"], expanded[-2]["coaching"]), ("DEADLIFT", "OPTION: Heavier"))
        self.assertEqual(expanded[-1]["action"], "RECOVERY: Stretch")
        self.assertEqual(rows[2]["musicPhraseCounts"], ["8x8"])

    def test_printed_final_recovery_has_its_own_source_relative_clock(self):
        def cue(time, action, phrase, music="", **extra):
            return dict(time=time, page=5, action=action, music=music, counts="",
                        _phraseCounts=phrase, musicPhraseCounts=[phrase], **extra)
        rows = [cue(0, "Set up BAR", "2x8", "Intro /", block=1),
                cue(7, "PRESS", "8x8", "V / Start"),
                cue(38, "RECOVERY: Reset", "8x8"),
                cue(69, "REPEAT BLOCK 1\nRECOVERY: Stretch", "8x8", "V / Start", block=2)]
        expanded, _ = expand_blocks(rows, 109, phrase_key="_phraseCounts", heavy_score=True)
        self.assertEqual([(r["time"], r["action"]) for r in expanded[-2:]],
                         [(69, "PRESS"), (100, "RECOVERY: Stretch")])
        self.assertNotIn("coaching", expanded[-2])
        self.assertNotIn("musicPhraseCounts", expanded[-1])

    def test_score_reader_keeps_weights_tempo_phrase_and_untimed_outro_apart(self):
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "heavy-score.pdf"
            write_pdf(path, [[(100, "01. LOWER BODY"),
                              (120, "WEIGHT SELECTION", 330), (138, "1x heavy barbell", 330),
                              (156, "MUSCLE FOCUS", 330), (174, "Glutes and quads", 330),
                              (220, "MUSIC", 80), (220, "SEQUENCE/EXERCISE", 220), (220, "REPS", 490),
                              (250, "0:05", 42), (250, "Lyric A", 80), (250, "8x8", 176),
                              (250, "4/4 BACK SQUAT", 220), (250, "4x", 500),
                              (264, "NOTE: Keep the weight close to", 220), (278, "the chest.", 220),
                              (298, "0:20", 42), (298, "4x8", 176), (298, "RECOVERY: Barbell down, step", 220),
                              (312, "L leg back to set the position.", 220),
                              (326, "Set up a light barbell.", 220),
                              (350, "0:33", 42), (350, "Lyric B", 80), (350, "4x8", 176),
                              (350, "STRETCH", 220), (367, "Outro /", 80), (367, "ROTATIONS", 220),
                              (930, "BODYPUMP HEAVY 05", 34)]])
            _, [track], _ = extract_cues(path, [dict(section="T1", variant="standard", duration=60, pdfPages=[1])])
        squat, recovery, stretch = track["rows"]
        self.assertEqual(squat["coaching"], "WEIGHT SELECTION: 1x heavy barbell")
        self.assertEqual((squat["action"], squat["counts"], squat["musicPhraseCounts"], squat["repetitions"]),
                         ("4/4 BACK SQUAT\nNOTE: Keep the weight close to the chest.", "", ["8x8"], "4x"))
        self.assertEqual(recovery["action"], "RECOVERY: Barbell down, step L leg back to set the position."
                                             "\nSet up a light barbell.")
        self.assertEqual((stretch["time"], stretch["action"], stretch["music"], stretch["coaching"]),
                         (33, "STRETCH", "Lyric B", "OUTRO: ROTATIONS"))

    def test_printed_optional_core_and_wrapped_either_or_reproduce_source(self):
        with tempfile.TemporaryDirectory() as directory:
            score = Path(directory) / "heavy-formats.pdf"
            write_pdf(score, [[(99, "EXPRESS FORMATS", 290), (148, "30-MINUTE FORMAT", 292),
                               (165, "Track 01 Warm-up", 292), (182, "Track 07 Core", 292),
                               (199, "Total Time 32:29 OR 28:20 without Core", 292),
                               (295, "45-MINUTE FORMAT", 292), (312, "Track 01 Warm-up", 292),
                               (330, "Track 05 OR", 292), (330, "Biceps & Back", 380),
                               (344, "Track 06 OR", 292), (363, "Shoulders & Triceps", 380),
                               (380, "Track 07 Core", 292), (397, "Total Time 39:58/41:04", 292),
                               (930, "BODYPUMP HEAVY 05", 34)]])
            short, long = class_format_suggestions(score)
            self.assertEqual(short["slots"][-1], {"name": "Core", "sectionNumbers": [7], "isOptional": True})
            self.assertEqual(long["slots"][1], {"name": "Biceps & Back / Shoulders & Triceps", "sectionNumbers": [5, 6]})
            self.assertEqual(check_class_template_sources(score, [short, long], include_omissions=True), [])
