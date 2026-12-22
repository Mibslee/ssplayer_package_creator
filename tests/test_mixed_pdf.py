from pathlib import Path
from io import BytesIO
import sys
import tempfile
import unittest
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "scripts"))
from media_analysis import extract_cues, inspect_section_functions, positioned_score_times, read_page_rows
from qa_preview import mismatched_action_counts
from score_evidence import ScorePageReader


class ScoreActionRowTests(unittest.TestCase):
    def test_dance_sequence_stays_with_the_movement_in_both_count_layouts(self):
        import pdfplumber

        with tempfile.TemporaryDirectory() as directory:
            score = Path(directory) / "dance-columns.pdf"
            common = [(101, "01. WARM-UP"), (183, "MUSIC", 75), (183, "EXERCISE", 215),
                      (183, "REPS", 504), (220, "0:10", 34), (220, "We see A", 75),
                      (220, "A", 195), (220, "Rock", 215), (220, "2x", 510),
                      (250, "0:35", 34), (250, "Next", 75), (250, "B1", 193),
                      (250, "Reach", 215), (250, "4x", 510)]
            write_pdf(score, [[*common, (183, "CTS", 156), (220, "4", 162), (250, "16", 159)],
                              [*common, (183, "CTS", 456), (220, "4x8", 459), (250, "2x8", 459)]])
            with pdfplumber.open(score) as document:
                for page in document.pages:
                    with self.subTest(page=page.page_number):
                        cues = read_page_rows(page, page.extract_words(), page.page_number,
                                             {"0:10": 10, "0:35": 35}.get, program="DANCE")
                        self.assertEqual([row["action"] for row in cues], ["A · Rock", "B1 · Reach"])
                        self.assertEqual([row["music"] for row in cues], ["We see A", "Next"])
                        self.assertEqual([row["repetitions"] for row in cues], ["2x", "4x"])
                        self.assertEqual(cues[0]["counts"], "4" if page.page_number == 1 else "4x8")
                        if page.page_number == 1:
                            self.assertNotIn("actionRows", cues[0])

    def test_overlapping_score_text_and_left_cts_music_phrase(self):
        import pdfplumber

        with tempfile.TemporaryDirectory() as directory:
            score = Path(directory) / "overlap.pdf"
            rows = [(100, "01. WARM-UP"), (180, "MUSIC", 75), (180, "CTS", 156),
                    (180, "EXERCISE", 215), (180, "REPS", 504),
                    (220, "0:10", 34), (220, "4x8", 158), (220, "A", 195),
                    (220, "Rock", 215), (220, "2x", 510),
                    (250, "0:35", 34), (250, "2x8", 158), (250, "B1", 193),
                    (250, "Reach", 215), (250, "4x", 510), (250, "Reach", 215)]
            write_pdf(score, [rows])
            with pdfplumber.open(score) as document:
                page = document.pages[0]
                words = ScorePageReader(score).words(page, 1)
                cues = read_page_rows(page, words, 1, {"0:10": 10, "0:35": 35}.get, program="DANCE")
            self.assertEqual([cue["action"] for cue in cues], ["A · Rock", "B1 · Reach"])
            self.assertEqual([cue["musicPhraseCounts"] for cue in cues], [["4x8"], ["2x8"]])
            self.assertTrue(all(not cue.get("counts") for cue in cues))
            self.assertEqual([cue["repetitions"] for cue in cues], ["2x", "4x"])

    def test_legacy_bp_set_cards_read_down_each_lane_and_keep_phrase_counts(self):
        with tempfile.TemporaryDirectory() as temp:
            path = Path(temp) / "score.pdf"
            write_pdf(path, [[
                (66, "01. WARMUP"), (90, "MUSIC Recording"), (122, "TRACK FOCUS"),
                (211, "SET 1", 34), (211, "SET 2", 260),
                (238, "0:05 / Intro", 34), (241, "1:24 / Verse", 260),
                (253, "2x8 SET Position", 34), (256, "4x8 1/1 SQUAT", 260),
                (256, "4x", 453), (274, "0:14 / First lyric", 34),
                (277, "1:45 / Last lyric", 260), (289, "4x8 4/4 DEADLIFT", 34),
                (289, "2x", 208), (292, "4x8 2/2 SQUAT", 260), (292, "2x", 453),
            ]])
            song = {"section": "T1", "variant": "standard", "title": "Recording", "duration": 150}
            _, [candidate], _ = extract_cues(path, [song], program="BP")
            self.assertEqual(candidate["pages"], [1])
            self.assertEqual(candidate["sectionFunction"]["name"], "WARMUP")
            self.assertEqual([cue["time"] for cue in candidate["rows"]], [5, 14, 84, 105])
            self.assertEqual(candidate["rows"][1]["action"], "4/4 DEADLIFT")
            self.assertEqual(candidate["rows"][1]["repetitions"], "2x")
            self.assertEqual(candidate["rows"][2]["musicPhraseCounts"], ["4x8"])
            self.assertEqual(candidate["rows"][2]["block"], 2)
            function = candidate["sectionFunction"]
            self.assertEqual(inspect_section_functions(path, [{**song, "sectionFunction": function}], program="BP"),
                             [("matched", None)])
            self.assertEqual(inspect_section_functions(path, [{**song, "section": "T2", "sectionFunction": function}],
                                                       program="BP")[0][0], "contradiction")

    def test_legacy_bp_reads_bare_lane_clocks_and_excludes_the_coaching_sidebar(self):
        with tempfile.TemporaryDirectory() as temp:
            path = Path(temp) / "score.pdf"
            write_pdf(path, [[
                (66, "01. WARMUP"), (90, "MUSIC Recording"), (122, "TRACK FOCUS"), (160, "0:01", 34),
                (211, "SET 1", 34), (211, "SET 2", 220), (211, "PUMP FACT", 374),
                (232, "0:04", 34), (245, "2x8 SET Position", 34),
                (260, "0:14 / Verse", 34), (273, "4x8 4/4 DEADLIFT", 34),
                (288, "0:28 / Last lyric", 34), (301, "4x8 2/2 DEADLIFT", 34),
                (232, "1:24 / Verse", 220), (245, "4x8 1/1 SQUAT", 220),
                (245, "Coaching paragraph", 374), (260, "1:45/ Chorus", 220),
                (273, "4x8 2/2 SQUAT", 220), (273, "Sidebar only", 374),
                (735, "2.01 / Outro", 220), (747, "1x8 SLOW SQUAT", 220),
                (773, "BODYPUMP 103", 34),
            ]])
            song = {"section": "T1", "variant": "standard", "title": "Recording", "duration": 150}
            _, [candidate], _ = extract_cues(path, [song], program="BP")
            self.assertEqual([cue["time"] for cue in candidate["rows"]], [4, 14, 28, 84, 105, 121])
            self.assertEqual(candidate["rows"][0]["action"], "SET Position")
            self.assertEqual(candidate["rows"][-2]["action"], "2/2 SQUAT")
            self.assertEqual(candidate["rows"][-1]["action"], "SLOW SQUAT")

    def test_bp_combination_title_keeps_an_explicit_bonus_marker(self):
        with tempfile.TemporaryDirectory() as temp:
            path = Path(temp) / "score.pdf"
            write_pdf(path, [[
                (110, "06. BONUS LUNGES/SHOULDERS"), (150, "TRACK FOCUS"),
                (175, "Coach the preparation for the one-arm press and lunge."),
                (196, "Give people time to place their feet and check their balance."),
                (216, "Keep the bar moving until the transition is complete."),
                (320, "MUSIC", 72), (320, "SEQUENCE/EXERCISE", 234), (320, "REPS", 492),
                (345, "0:05", 45), (345, "Set up the starting stance", 234),
                (368, "0:35", 45), (368, "SINGLE-ARM SHOULDER PRESS", 234),
                (390, "1:15", 45), (390, "COMBO", 234),
                (950, "BODYPUMP 107", 34),
            ]])
            song = {"section": "T6", "variant": "combo45Bonus", "title": "Combination", "duration": 150,
                    "sectionFunction": {"name": "LUNGES/SHOULDERS", "page": 1}}
            self.assertEqual(inspect_section_functions(path, [song], program="BP"), [("matched", None)])
            wrong = {**song, "variant": "combo45"}
            self.assertEqual(inspect_section_functions(path, [wrong], program="BP")[0][0], "contradiction")

    def test_positioned_clock_rejoins_fragments_in_the_same_cell(self):
        def word(text, x0, x1, top):
            return {"text": text, "x0": x0, "x1": x1, "top": top, "bottom": top + 9}

        words = [
            word("2", 36, 45, 150), word("1", 59, 64, 150), word(":02", 65, 80, 150),
            word("1:", 59, 69, 172), word("35", 69, 80, 172),
            word("2:08", 59, 80, 194), word("3", 36, 45, 220), word(":15", 59, 80, 220),
            word("1", 52, 58, 242), word("0:29", 59, 80, 242),
        ]
        times = {"1:02": 62, "1:35": 95, "2:08": 128, "3:15": 195, "0:29": 29, "10:29": 629}
        self.assertEqual(positioned_score_times(words, 88, times.get),
                         [(150, 62), (172, 95), (194, 128), (242, 29)])

    def test_counts_follow_action_lines_across_blank_cells_and_stop_before_footer(self):
        import pdfplumber

        with tempfile.TemporaryDirectory() as temp:
            path = Path(temp) / "score.pdf"
            write_pdf(path, [[(550, "MUSIC", 80), (550, "EXERCISE", 210),
                              (550, "CTS", 460), (550, "REPS", 510),
                              (575, "0:11", 30), (575, "Phrase", 80), (575, "Sequence title", 210),
                              (590, "First movement", 210), (590, "8", 465),
                              (605, "OPTION: Use support", 210),
                              (620, "Second movement", 210), (620, "8", 465),
                              (900, "Long explanatory note for people arriving", 295),
                              (913, "Review this quick note after class", 295)]])
            with pdfplumber.open(path) as document:
                page = document.pages[0]
                [cue] = read_page_rows(page, page.extract_words(), 1, lambda value: 11 if value == "0:11" else None)
        self.assertEqual(cue["counts"], "8\n8")
        self.assertEqual(cue["action"], "Sequence title\nFirst movement\nOPTION: Use support\nSecond movement")
        self.assertEqual(cue["actionRows"], [{"actionLine": 1, "counts": "8"}, {"actionLine": 3, "counts": "8"}])
        misplaced = dict(cue, actionRows=[{"actionLine": 0, "counts": "8"}, {"actionLine": 1, "counts": "8"}])
        self.assertEqual(mismatched_action_counts([cue], [misplaced]), [11])

def write_pdf(path, document):
    """Write a small extractable PDF with no test dependencies beyond the skill."""
    page_numbers = list(range(4, 4 + 2 * len(document), 2))
    objects = {
        1: b"<< /Type /Catalog /Pages 2 0 R >>",
        2: f"<< /Type /Pages /Kids [{' '.join(f'{i} 0 R' for i in page_numbers)}] /Count {len(document)} >>".encode(),
        3: b"<< /Type /Font /Subtype /Type1 /BaseFont /Helvetica /Encoding /WinAnsiEncoding >>",
    }
    for index, rows in zip(page_numbers, document, strict=True):
        runs = []
        for y, line, *positions in rows:
            x = positions[0] if positions else 34
            encoded = "".join(chr(byte) if 32 <= byte <= 126 and chr(byte) not in "()\\"
                              else f"\\{byte:03o}" for byte in line.encode("cp1252"))
            runs.append(f"BT /F1 12 Tf {x} {1000 - y} Td ({encoded}) Tj ET")
        text = "\n".join(runs).encode()
        objects[index] = f"<< /Type /Page /Parent 2 0 R /MediaBox [0 0 560 1000] /Resources << /Font << /F1 3 0 R >> >> /Contents {index + 1} 0 R >>".encode()
        objects[index + 1] = f"<< /Length {len(text)} >>\nstream\n".encode() + text + b"\nendstream"
    data = bytearray(b"%PDF-1.4\n")
    offsets = [0]
    for i, body in sorted(objects.items()):
        offsets.append(len(data))
        data.extend(f"{i} 0 obj\n".encode() + body + b"\nendobj\n")
    xref = len(data)
    data.extend(f"xref\n0 {len(offsets)}\n0000000000 65535 f \n".encode())
    data.extend("".join(f"{o:010d} 00000 n \n" for o in offsets[1:]).encode())
    data.extend(f"trailer\n<< /Size {len(offsets)} /Root 1 0 R >>\nstartxref\n{xref}\n%%EOF\n".encode())
    path.write_bytes(data)

NARRATIVE = [(135, "5:57mins"), (170, "TRACK FOCUS"), (190, "Follow the flow of the warm-up."),
             (205, "For the next 5 minutes, choose a comfortable posture."),
             (220, "Use steady and comfortable breathing.")]

class MixedEvidenceTests(unittest.TestCase):
    def test_numeric_dance_function_requires_choreography_table_evidence(self):
        with tempfile.TemporaryDirectory() as directory:
            score = Path(directory) / "dance.pdf"
            table = [(183, "MUSIC", 75), (183, "SEQUENCE/EXERCISE", 215), (183, "REPS", 474),
                     (215, "0:10", 34), (215, "Step touch", 215),
                     (240, "0:45", 34), (240, "Walk forward", 215)]
            write_pdf(score, [[(101, "03. 100"), *table],
                              [(101, "03. 100"), *NARRATIVE],
                              [(101, "03. 0:15"), *table]])
            song = {"section": "T3", "variant": "standard", "duration": 90}
            checks = [
                {**song, "sectionFunction": {"name": name, "page": page}}
                for page, name in enumerate(("100", "100", "0:15"), start=1)
            ]
            results = inspect_section_functions(score, checks, program="DANCE")
            self.assertEqual([result[0] for result in results], ["matched", "manual", "manual"])
            _, [candidate], _ = extract_cues(score, [song], program="DANCE", page_numbers=[1])
            self.assertEqual(candidate["sectionFunction"]["name"], "100")
            self.assertEqual([row["time"] for row in candidate["rows"]], [10, 45])

    def test_distinguishes_recording_length_from_action_times(self):
        with tempfile.TemporaryDirectory() as directory:
            score = Path(directory) / "score.pdf"
            write_pdf(score, [[(101, "01. BREATHING"), *NARRATIVE],
                              [(101, "02. BALANCE"), *NARRATIVE, (241, "0:25 WIDE STANCE")]])
            songs = [
                {"section": "T1", "variant": "standard", "pdfPage": 1, "duration": 357,
                 "sectionFunction": {"page": 1, "name": "BREATHING"}},
                {"section": "T2", "variant": "standard", "pdfPage": 2, "duration": 357,
                 "sectionFunction": {"page": 2, "name": "BALANCE"}},
            ]
            _, proposals, _ = extract_cues(score, songs)
            self.assertEqual(proposals[0].get("untimedScorePage"), 1)
            self.assertNotIn("untimedScorePage", proposals[1])
            self.assertEqual(inspect_section_functions(score, songs), [("matched", None), ("matched", None)])
            wrong = {**songs[0], "sectionFunction": {"page": 1, "name": "STRENGTH"}}
            self.assertEqual(inspect_section_functions(score, [wrong])[0][0], "contradiction")

    def test_clock_on_unnumbered_continuation_prevents_source_limitation(self):
        with tempfile.TemporaryDirectory() as directory:
            score = Path(directory) / "score.pdf"
            write_pdf(score, [[(101, "01. BREATHING"), *NARRATIVE],
                              [(210, "0:25 WIDE STANCE")], [(101, "02. BALANCE"), *NARRATIVE]])
            song = {"section": "T1", "variant": "standard", "pdfPage": 1, "duration": 357,
                    "sectionFunction": {"page": 1, "name": "BREATHING"}}
            _, proposals, _ = extract_cues(score, [song])
            self.assertNotIn("untimedScorePage", proposals[0])

    def test_localized_action_header_preserves_pdf_title_and_exercise_text(self):
        with tempfile.TemporaryDirectory() as directory:
            score = Path(directory) / "spanish.pdf"
            write_pdf(score, [[(101, "01. EQUILIBRIO"), (183, "MÚSICA", 75),
                              (183, "SECUENCIA/EJERCICIO", 215), (183, "CTS", 440),
                              (183, "REPETICIONES", 474), (215, "0:25", 34),
                              (215, "Postura de árbol", 215), (240, "0:50", 34),
                              (240, "Torsión", 215)]])
            song = {"section": "T1", "variant": "standard", "duration": 90,
                    "sectionFunction": {"page": 1, "name": "EQUILIBRIO"}}
            _, proposals, _ = extract_cues(score, [song])
            self.assertEqual([(row["time"], row["action"]) for row in proposals[0]["rows"]],
                             [(25.0, "Postura de árbol"), (50.0, "Torsión")])
            self.assertEqual(inspect_section_functions(score, [song]), [("matched", None)])

    def test_packaged_physical_pages_preserve_selected_translation_in_qa(self):
        with tempfile.TemporaryDirectory() as directory:
            score = Path(directory) / "parallel-languages.pdf"
            write_pdf(score, [[(101, "01. BALANCE"), (183, "MUSIC", 75),
                              (183, "EXERCISE", 215), (183, "REPS", 474),
                              (215, "0:10", 34), (215, "Balance", 215),
                              (240, "0:45", 34), (240, "Change legs", 215)],
                             [(101, "01. EQUILIBRIO"), (183, "MÚSICA", 75),
                              (183, "EJERCICIO", 215), (183, "REPETICIONES", 474),
                              (215, "0:15", 34), (215, "Equilibrio", 215),
                              (240, "0:40", 34), (240, "Cambiar de pierna", 215)]])
            song = {"section": "T1", "variant": "standard", "duration": 90}
            page_count, draft, warnings = extract_cues(score, [song], page_numbers=[2])
            self.assertEqual((page_count, draft[0]["pages"], warnings), (2, [2], []))
            _, pinned, _ = extract_cues(score, [{**song, "pdfPages": [2]}], page_numbers=[1])
            self.assertEqual([row["time"] for row in pinned[0]["rows"]], [15.0, 40.0])
            packaged = {**song, "pdfPage": 2, "sectionFunction": {"page": 2, "name": "EQUILIBRIO"},
                        "cues": [draft[0]["rows"][0]]}
            _, checked, _ = extract_cues(BytesIO(score.read_bytes()), [packaged])
            self.assertEqual(checked[0]["sectionFunctionCheck"], ("matched", None))
            self.assertEqual([row["time"] for row in checked[0]["rows"]], [15.0, 40.0])

    def test_ocr_evidence_is_reused_for_a_packaged_copy_of_a_scan(self):
        class OutlinedPage:
            curves, rects, images = [None] * 100, [], []
            width, height = 595, 842

            def extract_words(self):
                return [{"text": "watermark", "top": 20, "x0": 300}]

        with tempfile.TemporaryDirectory() as directory:
            source = Path(directory) / "score.pdf"
            original = b"test scan bytes"
            source.write_bytes(original)
            page = OutlinedPage()
            words = [{"text": "01.", "top": 80, "x0": 90, "ocr": True},
                     {"text": "BALANCE", "top": 80, "x0": 124, "ocr": True}]
            with (patch("score_evidence.shutil.which", return_value="tesseract"),
                  patch("score_evidence.read_ocr_words", return_value=words) as ocr):
                self.assertEqual(ScorePageReader(source).words(page, 2), words)
                packaged = BytesIO(original)
                packaged.seek(5)
                self.assertEqual(ScorePageReader(packaged).words(page, 2), words)
                self.assertEqual(packaged.tell(), 5)
                ocr.assert_called_once_with(original, 2, page.width, page.height)

    def test_interleaved_lettered_tracks_do_not_merge_two_editions(self):
        def page(label, first):
            return [(101, label), (183, "MUSIC", 75), (183, "EXERCISE", 215), (183, "REPS", 474),
                    (215, first, 34), (215, "Begin", 215), (240, "0:46", 34), (240, "Change legs", 215)]

        with tempfile.TemporaryDirectory() as directory:
            score = Path(directory) / "parallel-parts.pdf"
            write_pdf(score, [page("03A. BALANCE", "0:10"), page("03B. BALANCE", "0:12"),
                              page("03A. EQUILIBRIO", "0:15"), page("03B. EQUILIBRIO", "0:17")])
            song = {"section": "T3A", "variant": "standard", "duration": 90, "pdfPage": 3}
            _, checked, _ = extract_cues(score, [song])
            self.assertEqual(checked[0]["pages"], [3])
            self.assertEqual([row["time"] for row in checked[0]["rows"]], [15.0, 46.0])

    def test_pinned_translation_without_numbered_text_needs_the_complete_matching_clock(self):
        rows = [(183, "MUSIC", 75), (183, "EXERCISE", 215), (183, "REPS", 474),
                (215, "0:10", 34), (215, "Begin", 215), (240, "0:30", 34),
                (240, "Switch", 215), (265, "0:45", 34), (265, "Finish", 215)]
        with tempfile.TemporaryDirectory() as directory:
            score = Path(directory) / "parallel-unreadable-heading.pdf"
            write_pdf(score, [[(101, "01. BALANCE"), *rows], rows, rows[:-2]])
            song = {"section": "T1", "variant": "standard", "duration": 90}
            _, checked, _ = extract_cues(score, [{**song, "cues": [{"page": 2}]},
                                                {**song, "cues": [{"page": 3}]}])
            self.assertEqual([entry["pages"] for entry in checked], [[2], [1]])

if __name__ == "__main__":
    unittest.main()
