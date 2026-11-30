"""Check that the QA reader distinguishes course badges from captions."""

from pathlib import Path
import sys
import unittest

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "scripts"))

from subtitle_check import caption_candidates, normalized_heading


def ocr_line(text, *, left):
    header = "level\tblock_num\tpar_num\tline_num\tleft\twidth\tconf\ttext"
    words = [f"5\t1\t1\t1\t{left + index * 10}\t8\t98\t{word}"
             for index, word in enumerate(text.split())]
    return "\n".join([header, *words])


class SubtitleCandidatesTests(unittest.TestCase):
    def test_known_side_headings_are_excluded_including_combined_section_titles(self):
        headings = {normalized_heading(name) for name in
                    ("Standing Strength 1", "Glute Isolation", "Core Strength 3")}
        for title in ("STANDING STRENGTH 1", "GLUTE ISOLATION / CORE STRENGTH 3", "GLUTE ISOLATION / CORE"):
            with self.subTest(title=title):
                self.assertEqual(caption_candidates(ocr_line(title, left=4), 240, headings), [])

    def test_unknown_side_text_remains_a_candidate_and_center_text_supports_detection(self):
        sentence = "Keep moving through this part"
        self.assertEqual(caption_candidates(ocr_line(sentence, left=8), 240, set()), [(sentence, False)])
        self.assertEqual(caption_candidates(ocr_line(sentence, left=95), 240, set()), [(sentence, True)])


if __name__ == "__main__":
    unittest.main()
