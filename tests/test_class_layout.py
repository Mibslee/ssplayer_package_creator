from io import BytesIO
from pathlib import Path
from subprocess import CompletedProcess
import tempfile
import unittest
from unittest.mock import patch

from test_mixed_pdf import write_pdf
from grit_evidence import grit_source_evidence
from media_analysis import class_format_suggestions
from qa_preview import class_recording_conditions
from ssroutine import check_class_template_sources, validate_class_templates, verify_selection_notes


def section_order(template):
    return [slot.get("sectionCodes") or [f"T{number}" for number in slot["sectionNumbers"]]
            for slot in template["slots"]]


class ClassLayoutTests(unittest.TestCase):
    def test_numbered_song_roster_uses_aligned_roles_and_the_printed_music_total(self):
        rows = [
            (100, "No.", 35), (100, "Section", 100), (100, "Duration", 240), (100, "Song", 335),
            (130, "1", 35), (130, "Warm Up", 100), (130, "04:15", 240), (130, "Morning Sky", 335),
            (157, "2", 35), (157, "Pulse", 100), (157, "04:45", 240), (157, "Another Day", 335),
            (184, "3", 35), (184, "Cool Down", 100), (184, "04:35", 240), (184, "After Midnight", 335),
            (220, "Total Time", 35), (220, "13:35", 240),
            (263, "4", 35), (263, "Alternate", 100), (263, "04:40", 240), (263, "Blue River", 335),
        ]
        with tempfile.TemporaryDirectory() as directory:
            score = Path(directory) / "roster.pdf"
            write_pdf(score, [rows])
            template, = class_format_suggestions(score)
            self.assertEqual(template["minutes"], 14)
            self.assertEqual(section_order(template), [["T1"], ["T2"], ["T3"]])
            self.assertEqual([slot["name"] for slot in template["slots"]], ["Warm Up", "Pulse", "Cool Down"])
            self.assertEqual(check_class_template_sources(score, [template], include_omissions=True), [])
            write_pdf(score, [[(y, "14" if text == "13:35" else text, x) for y, text, x in rows]])
            self.assertEqual(class_format_suggestions(score)[0]["minutes"], 14)
            write_pdf(score, [[(75, "15-MINUTE FORMAT", 35), *rows]])
            labelled, = class_format_suggestions(score)
            self.assertEqual(labelled["minutes"], 15)
            self.assertEqual(section_order(labelled), [["T1"], ["T2"], ["T3"]])

    def test_outlined_roster_uses_decodable_numbers_and_does_not_guess_glyphs(self):
        import pdfplumber

        with tempfile.TemporaryDirectory() as directory:
            score = Path(directory) / "outlined.pdf"
            write_pdf(score, [[
                (100, "No.", 35), (100, "Role", 100), (100, "Duration", 240), (100, "Song", 335),
                (130, "1", 35), (130, "Warmup", 100), (130, "04:15", 240), (130, "Title", 335),
                (157, "2", 35), (157, "Pulse", 100), (157, "04:45", 240), (157, "Morning", 335),
                (184, "3", 35), (184, "Rest", 100), (184, "04:35", 240), (184, "Night", 335),
                (220, "Total", 35), (220, "Music", 100), (220, "13:35", 240),
            ]])
            replacements = {"No.": "(cid:1)", "Role": "(cid:2)", "Duration": "(cid:3)", "Song": "(cid:4)",
                            "Warmup": "(cid:5)", "Pulse": "Pulse\x00One", "Music": "(cid:6)"}
            with pdfplumber.open(score) as document:
                words = [{**word, "text": replacements.get(word["text"], word["text"])}
                         for word in document.pages[0].extract_words()]
            with patch("score_evidence.ScorePageReader.words", return_value=words):
                template, = class_format_suggestions(score)
            self.assertEqual(template["minutes"], 14)
            self.assertEqual(section_order(template), [["T1"], ["T2"], ["T3"]])
            self.assertNotIn("name", template["slots"][0])
            self.assertEqual(template["slots"][1]["name"], "Pulse One")

    def test_numbered_music_notes_do_not_become_a_class_without_matching_table_evidence(self):
        rows = [
            (77, "Tutorial rehearsal notes", 35),
            (100, "No.", 35), (100, "Scene", 100), (100, "Offset", 240), (100, "Lyric", 335),
            (130, "1", 35), (130, "Warm Up", 100), (130, "04:15", 240), (130, "Morning Sky", 335),
            (157, "2", 35), (157, "Pulse", 100), (157, "04:45", 240), (157, "Another Day", 335),
            (184, "3", 35), (184, "Cool Down", 100), (184, "04:35", 240), (184, "After Midnight", 335),
            (220, "Total Time", 35), (220, "13:35", 240),
        ]
        headings = {"Scene": "Section", "Offset": "Duration", "Lyric": "Song"}
        roster = [(y, headings.get(text, text), x) for y, text, x in rows]
        variants = {
            "tutorial columns": rows,
            "misplaced clock": [(y, text, 278 if text == "04:45" else x) for y, text, x in roster],
            "discontinuous positions": [(y, "4" if text == "3" else text, x) for y, text, x in roster],
            "wrong total": [(y, "16:35" if text == "13:35" else text, x) for y, text, x in roster],
            "competing totals": roster + [(247, "Total Time", 35), (247, "13:36", 240)],
        }
        with tempfile.TemporaryDirectory() as directory:
            score = Path(directory) / "notes.pdf"
            for reason, lines in variants.items():
                with self.subTest(reason=reason):
                    write_pdf(score, [lines])
                    self.assertEqual(class_format_suggestions(score), [])

    def test_selection_note_uses_its_printed_format_page(self):
        template = {"key": "express-a", "name": "Express A", "minutes": 30, "page": 2,
                    "slots": [{"sectionNumbers": [1]}],
                    "selectionNote": {"source": "Includes CIRCUIT", "zhHans": "包含循环训练"}}
        with tempfile.TemporaryDirectory() as directory:
            score = Path(directory) / "formats.pdf"
            write_pdf(score, [[(100, "Includes AEROBIC")], [(100, "Includes CIRCUIT")]])
            verify_selection_notes(score, [template])
            stream = BytesIO(score.read_bytes())
            stream.seek(12)
            verify_selection_notes(stream, [template])
            self.assertEqual(stream.tell(), 12)
            with self.assertRaisesRegex(ValueError, "declared format page"):
                verify_selection_notes(stream, [{**template, "page": 1}])
            self.assertEqual(stream.tell(), 12)

    def test_selection_note_is_optional_and_bounds_both_language_fields(self):
        template = {"key": "express-a", "name": "Express A", "minutes": 30,
                    "page": 1, "slots": [{"sectionNumbers": [1]}]}
        validate_class_templates([template], {"pageCount": 1})
        verify_selection_notes(None, [template])
        for note in ({"zhHans": "包含循环训练"}, {"source": "未" * 81},
                     {"source": "Includes CIRCUIT", "zhHans": ""}):
            with self.subTest(note=note), self.assertRaisesRegex(ValueError, "selectionNote"):
                validate_class_templates([{**template, "selectionNote": note}], {"pageCount": 1})

    def test_grit_name_is_reusable_and_existing_qualified_titles_keep_exact_source_checks(self):
        songs = [{"section": "T1", "title": "First Song", "variant": "standard"},
                 {"section": "T3", "title": "Second Song", "variant": "standard"}]
        with tempfile.TemporaryDirectory() as directory:
            for routine in ("57", "58"):
                with self.subTest(routine=routine):
                    score = Path(directory) / f"grit-{routine}.pdf"
                    write_pdf(score, [
                        [(100, f"LES MILLS GRIT {routine}")],
                        [(100, "GRIT STRENGTH"), (125, "MUSIC"),
                         (150, "01. WARM-UP"), (175, "02. STRENGTH"), (220, "DECLARATION OF INTENT")],
                        [(90, "01. WARM-UP"), (150, "30-minute HIIT workout"), (200, "EXERCISE")],
                        [(100, "01. First Song 3:20 mins"), (130, "TECHNIQUE AND COACHING")],
                        [(90, "02. STRENGTH"), (150, "EXERCISE")],
                        [(100, "02. Second Song 3:20 mins"), (130, "TECHNIQUE AND COACHING")],
                        [(100, "GRIT ATHLETIC FORMAT"),
                         (125, f"1 GRIT STRENGTH {routine} (TRACK 2) Strength"),
                         (150, f"2 GRIT STRENGTH {routine} (TRACK 1) Warm-up"),
                         (175, "Total time: 29:41")],
                    ])
                    evidence = grit_source_evidence(score, songs, routine)
                    expected = evidence["templates"]
                    self.assertEqual([item["name"] for item in expected], ["GRIT Strength", "GRIT Athletic"])
                    self.assertEqual([item["key"] for item in expected],
                                     [f"grit-strength-{routine}", f"grit-athletic-{routine}"])
                    self.assertEqual([section_order(item) for item in expected],
                                     [[["T1"], ["T3"]], [["T3"], ["T1"]]])
                    self.assertEqual([item["page"] for item in expected], [2, 7])
                    self.assertEqual(check_class_template_sources(score, expected, include_omissions=True,
                                                                  source_evidence=evidence), [])
                    old_titles = [{**item, "name": f"{item['name']} {routine}"} for item in expected]
                    self.assertEqual(check_class_template_sources(score, old_titles, include_omissions=True,
                                                                  source_evidence=evidence), [])
                    bad = {**old_titles[0], "slots": list(reversed(old_titles[0]["slots"]))}
                    with self.assertRaisesRegex(ValueError, "原谱不符"):
                        check_class_template_sources(score, [bad], source_evidence=evidence)

    def test_asymmetric_columns_keep_four_formats_and_real_ab_order(self):
        with tempfile.TemporaryDirectory() as directory:
            score = Path(directory) / "class-formats.pdf"
            write_pdf(score, [[
                (105, "EXPRESS FORMATS", 28), (105, "KEY", 370),
                (152, "30-MINUTE STRENGTH", 28), (152, "30-MINUTE FLEXIBILITY", 179),
                (174, "Track 01 Warm-up", 28), (174, "Track 03B Mobility", 179),
                (196, "Track 03A Strength", 28), (196, "Track 04 Balance", 179),
                (174, "Track 77 Legend entry", 370), (196, "Track 78 Legend entry", 370),
                (218, "Track 79 Legend entry", 370),
                (218, "Track 03B Strength", 28), (218, "Track 10 Cooldown", 179),
                (290, "45-MINUTE STRENGTH", 28), (290, "45-MINUTE FLEXIBILITY", 179),
                (312, "Track 03A&B Strength", 28), (312, "Track 04 Balance", 179),
                (334, "Track 07 Strength", 28), (334, "Track 10 Cooldown", 179),
            ]])
            templates = class_format_suggestions(score)
            self.assertEqual({row["name"]: section_order(row) for row in templates}, {
                "30 分钟 Strength": [["T1"], ["T3A"], ["T3B"]],
                "30 分钟 Flexibility": [["T3B"], ["T4"], ["T10"]],
                "45 分钟 Strength": [["T3A", "T3B"], ["T7"]],
                "45 分钟 Flexibility": [["T4"], ["T10"]],
            })
            songs = [{"section": section, "variant": "standard"} for section in
                     ("T1", "T3A", "T3B", "T4", "T7", "T10")]
            self.assertTrue(all(not class_recording_conditions(row, songs) for row in templates))
            self.assertEqual(check_class_template_sources(score, templates, include_omissions=True), [])

    def test_column_flow_and_translated_duplicate_share_physical_source(self):
        with tempfile.TemporaryDirectory() as directory:
            score = Path(directory) / "two-editions.pdf"
            write_pdf(score, [
                [(600, "FORMATOS EXPRES"), (729, "30-MINUTE STRENGTH"),
                 (750, "Track 01 Warm-up"), (130, "Track 03A&B Strength", 302),
                 (153, "Track 06 Cooldown", 302), (175, "Total Time 28:00", 302),
                 (195, "Please note", 302)],
                [(100, "EXPRESS FORMATS"), (130, "FUERZA 30 MINUTOS"),
                 (151, "Track 01 Calentamiento"), (172, "Track 03A&B Fuerza"),
                 (193, "Track 06 Relajación"), (214, "Tiempo total 28:00")],
            ])
            template, = class_format_suggestions(score)
            self.assertEqual(template["sourcePages"], [1, 2])
            self.assertEqual(section_order(template), [["T1"], ["T3A", "T3B"], ["T6"]])
            self.assertEqual(check_class_template_sources(score, [{**template, "page": 2}],
                                                          include_omissions=True), [])

    def test_bp_express_formats_read_independent_header_bands(self):
        with tempfile.TemporaryDirectory() as directory:
            score = Path(directory) / "bp-formats.pdf"
            write_pdf(score, [[
                (100, "EXPRESS FORMATS", 300),
                (135, "30-MINUTE FORMAT", 300), (135, "45-MINUTE FORMAT", 426),
                (153, "Track 01 Warm-up", 300), (153, "Track 01 Warm-up", 435),
                (171, "Track 09 Core", 300), (171, "Track 07 Lunges", 435),
                (189, "Total Time 24:00", 300), (189, "Track 08 Shoulders", 435),
                (207, "Total Time 39:05", 435),
                (242, "NEW 45-MINUTE FORMAT", 300),
                (260, "Track 01 Warm-up", 300),
                (278, "Track 05 Triceps/Biceps", 300), (291, "(45)", 300),
                (309, "Track 07 (45) Lunges/Shoulders", 300),
                (327, "Total Time 40:03", 300),
                (361, "FUNCTIONAL 45-MINUTE FORMAT", 300),
                (379, "Track 01 Warm-up", 300),
                (397, "Track 09 (Bonus 45) Functional Training", 300),
                (415, "Total Time 39:49", 300),
                (950, "BODYPUMP 122", 30),
            ]])
            templates = class_format_suggestions(score)
            self.assertEqual(list(map(section_order, templates)), [
                [["T1"], ["T9"]], [["T1"], ["T7"], ["T8"]], [["T1"], ["T5"], ["T7"]], [["T1"], ["T9"]],
            ])
            self.assertEqual([slot.get("requiredDurationMinutes") for slot in templates[2]["slots"]],
                             [None, 45, 45])
            self.assertEqual(templates[3]["slots"][1]["requiredDurationMinutes"], 45)
            self.assertEqual(check_class_template_sources(score, templates, include_omissions=True), [])

    def test_source_limited_format_only_omits_a_verified_unfillable_table(self):
        with tempfile.TemporaryDirectory() as directory:
            score = Path(directory) / "bp-formats.pdf"
            write_pdf(score, [[
                (100, "EXPRESS FORMATS"),
                (138, "30-MINUTE FORMAT"), (157, "Track 01 Warm-up"), (174, "Track 09 Core"),
                (190, "Total Time 25:00"),
                (236, "NEW 45-MINUTE FORMAT"), (255, "Track 01 Warm-up"),
                (272, "Track 05 (45) Triceps/Biceps"), (289, "Total Time 40:00"),
                (950, "BODYPUMP 103"),
            ]])
            short, long = class_format_suggestions(score)
            music = [{"section": f"T{number}", "variant": "standard"} for number in (1, 5, 9)]
            self.assertTrue(check_class_template_sources(score, [short], include_omissions=True))
            notices = []
            self.assertEqual(check_class_template_sources(score, [short], include_omissions=True,
                source_limited_songs=music, source_limitations=notices), [])
            self.assertIn("T5（45 分钟版）", notices[0])
            music.append({"section": "T5", "variant": "combo45", "classDurationMinutes": 45})
            self.assertTrue(check_class_template_sources(score, [short], include_omissions=True,
                                                        source_limited_songs=music))
            self.assertEqual(check_class_template_sources(score, [short, long], include_omissions=True,
                                                          source_limited_songs=music), [])

    def test_numbered_course_position_can_be_mapped_to_a_verified_recording_role(self):
        with tempfile.TemporaryDirectory() as directory:
            score = Path(directory) / "bp-formats.pdf"
            write_pdf(score, [[
                (100, "EXPRESS FORMATS"),
                (138, "45-MINUTE FORMAT"), (157, "Track 01 Warm-up"), (174, "Track 05 Lunges"),
                (190, "Total Time 40:00"), (950, "BODYPUMP 105"),
            ]])
            original, = class_format_suggestions(score)
            template = {**original, "slots": [original["slots"][0],
                {**original["slots"][1], "sectionNumbers": [7], "printedSectionNumber": 5}]}
            approved = [{"section": "T7", "variant": "standard", "sectionFunction": {"name": "LUNGES"}}]
            validate_class_templates([template], {"pageCount": 1})
            self.assertEqual(check_class_template_sources(score, [template], songs=approved), [])
            for variant in (None, [{**approved[0], "sectionFunction": {"name": "SHOULDERS"}}]):
                with self.assertRaisesRegex(ValueError, "原谱"):
                    check_class_template_sources(score, [template], songs=variant)

    def test_unnumbered_role_must_match_an_independent_numbered_source(self):
        with tempfile.TemporaryDirectory() as directory:
            score = Path(directory) / "source-role.pdf"
            page = [(105, "FORMATOS EXPRES"), (136, "FUERZA 30 MINUTOS"),
                    (155, "Track 02 Movilidad"), (176, "Final del movimiento", 108),
                    (197, "Tiempo total 30:00"), (218, "Track 06 Relajación")]
            heading = [(102, "04. FIN. DEL MOVIMIENTO"), (166, "TRACK FOCUS"),
                       (190, "Follow the flow of the warm-up."),
                       (205, "Choose a comfortable starting posture."),
                       (220, "Use steady and comfortable breathing.")]
            write_pdf(score, [page, heading])
            template, = class_format_suggestions(score, [1])
            self.assertEqual(section_order(template), [["T2"], ["T4"], ["T6"]])
            write_pdf(score, [page, heading, [(y, text.replace("04.", "05.")) for y, text in heading]])
            template, = class_format_suggestions(score, [1])
            self.assertEqual(section_order(template), [["T2"], ["T6"]])
            self.assertIn("未标曲号", template["sourceReview"][0])

    def test_number_column_ocr_recheck_must_keep_independent_letter_evidence(self):
        import pdfplumber

        with tempfile.TemporaryDirectory() as directory:
            score = Path(directory) / "scan-fixture.pdf"
            write_pdf(score, [[(110, "30-MINUTE STRENGTH"),
                              (137, "Track"), (137, "01", 71), (137, "Warm-up", 115),
                              (162, "Track"), (162, "02A&B", 71), (162, "Strength", 115),
                              (185, "Track"), (185, "03", 71), (185, "Balance", 115),
                              (210, "Total Time 29:00")]])
            with pdfplumber.open(score) as pdf:
                words = [{**word, "text": word["text"].replace("02A&B", "O2A&B"), "ocr": True}
                         for word in pdf.pages[0].extract_words()]
            with patch("score_evidence.ScorePageReader.words", return_value=words):
                with patch("class_templates.subprocess.run",
                           return_value=CompletedProcess([], 0, stdout=b"02A&B\n")) as tesseract:
                    template, = class_format_suggestions(score)
                    self.assertIn("tessedit_char_whitelist=0123456789AB&+/", tesseract.call_args.args[0])
                    self.assertEqual(section_order(template), [["T1"], ["T2A", "T2B"], ["T3"]])
                with patch("class_templates.subprocess.run",
                           return_value=CompletedProcess([], 0, stdout=b"02A\n")):
                    template, = class_format_suggestions(score)
                    self.assertEqual(section_order(template), [["T1"], ["T3"]])
                    self.assertIn("O2A&B", template["sourceReview"][0])


if __name__ == "__main__":
    unittest.main()
