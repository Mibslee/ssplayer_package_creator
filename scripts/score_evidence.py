"""Positioned observations of original score pages, shared across authoring and QA."""

from collections import OrderedDict
from contextlib import closing
import csv
from hashlib import sha256
from io import BytesIO, StringIO
import json
import os
from pathlib import Path
import re
import shutil
import subprocess
import unicodedata


HEADER_ALIASES = {
    "MUSIC": "MUSIC", "MUSICA": "MUSIC", "MUSIQUE": "MUSIC", "MUSIK": "MUSIC",
    "EXERCISE": "EXERCISE", "EXERCISES": "EXERCISE", "EJERCICIO": "EXERCISE",
    "EJERCICIOS": "EXERCISE", "EXERCICE": "EXERCISE", "UBUNG": "EXERCISE",
    "SEQUENCE": "SEQUENCE", "SECUENCIA": "SEQUENCE", "SEQUENZ": "SEQUENCE",
    "CTS": "CTS", "CNTS": "CTS", "COUNTS": "CTS", "TEMPS": "CTS", "TIEMPOS": "CTS",
    "REPS": "REPS", "REPETICIONES": "REPS", "REPETITIONS": "REPS", "WIEDERHOLUNGEN": "REPS",
    "LEVEL": "LEVEL", "NIVEL": "LEVEL", "NIVEAU": "LEVEL", "STUFE": "LEVEL",
}


def normalized_label(value):
    value = unicodedata.normalize("NFKD", value).upper()
    return "".join(char for char in value if not unicodedata.combining(char))


def header_labels(value):
    return tuple(HEADER_ALIASES[label] for piece in re.split(r"[/|]", normalized_label(value))
                 if (label := piece.strip(" .:")) in HEADER_ALIASES)


def row_lines(words, *, tolerance=3):
    lines = []
    for word in sorted(words, key=lambda word: (word["top"], word["x0"])):
        if not lines or word["top"] - lines[-1][0]["top"] > tolerance:
            lines.append([])
        lines[-1].append(word)
    return [sorted(line, key=lambda word: word["x0"]) for line in lines]


def needs_ocr(page, words):
    """Find a missing text layer, including outlined text and watermark-only pages."""
    if sum(page.height * 0.08 <= word["top"] <= page.height * 0.92 for word in words) >= 12:
        return False
    visible_shapes = len(page.curves) >= 80 or len(page.rects) >= 80
    raster_content = any(max(0, image["x1"] - image["x0"]) * max(0, image["bottom"] - image["top"])
                         >= page.width * page.height * 0.30 for image in page.images)
    return visible_shapes or raster_content


def ocr_languages():
    value = os.environ.get("SSPLAYER_OCR_LANGUAGES", "eng")
    if not re.fullmatch(r"[a-zA-Z0-9_]+(?:\+[a-zA-Z0-9_]+)*", value):
        raise ValueError("Use Tesseract language names such as eng+chi_sim for SSPLAYER_OCR_LANGUAGES.")
    return value


def read_ocr_words(data, number, width, height):
    import pypdfium2

    with pypdfium2.PdfDocument(data) as document, closing(document[number - 1]) as page:
        with closing(page.render(scale=3)) as bitmap:
            picture = BytesIO()
            bitmap.to_pil().save(picture, format="PNG")
    output = subprocess.run(("tesseract", "stdin", "stdout", "-l", ocr_languages(), "--psm", "11", "tsv"),
                            input=picture.getvalue(), capture_output=True, check=True, timeout=35).stdout.decode("utf-8")
    rows = list(csv.DictReader(StringIO(output), delimiter="\t"))
    if not rows:
        return []
    x_scale = width / max(1, float(rows[0]["width"]))
    y_scale = height / max(1, float(rows[0]["height"]))
    result = []
    for row in rows:
        if row["level"] != "5" or float(row["conf"]) < 35 or not row["text"].strip():
            continue
        left, top = float(row["left"]), float(row["top"])
        result.append({"text": row["text"], "x0": left * x_scale, "top": top * y_scale,
                       "x1": (left + float(row["width"])) * x_scale,
                       "bottom": (top + float(row["height"])) * y_scale, "ocr": True})
    return result


# Reuse only observations of identical source bytes. This also works when QA
# has opened a temporary copy of the PDF extracted from a package.
_OCR_PAGES = OrderedDict()


def positioned_text_page(page):
    """Coalesce superimposed copies of the same glyph, preserving visible positions."""
    dedupe = getattr(page, "dedupe_chars", None)
    return dedupe(tolerance=.7, extra_attrs=()) if dedupe else page


class ScorePageReader:
    def __init__(self, source):
        self.source = source
        self.warnings = []
        self._source_data = None
        self._source_hash = None

    def words(self, page, number):
        words = positioned_text_page(page).extract_words()
        if crop := getattr(page, "cropbox", None):
            left, top, right, bottom = crop
            words = [word for word in words if left <= (word["x0"] + word["x1"]) / 2 < right
                     and top <= (word["top"] + word["bottom"]) / 2 < bottom]
        if not needs_ocr(page, words):
            return words
        if not shutil.which("tesseract"):
            self.warnings.append(f"原谱第 {number} 页缺少可用文字层。本机未安装 Tesseract，请打开原页核对。")
            return words
        if self._source_data is None:
            if hasattr(self.source, "read"):
                position = self.source.tell()
                try:
                    self.source.seek(0)
                    self._source_data = self.source.read()
                finally:
                    self.source.seek(position)
            else:
                self._source_data = Path(self.source).read_bytes()
            self._source_hash = sha256(self._source_data).hexdigest()
        key = (self._source_hash, number, page.width, page.height, ocr_languages())
        if key not in _OCR_PAGES:
            try:
                found = read_ocr_words(self._source_data, number, page.width, page.height)
            except (OSError, ValueError, subprocess.SubprocessError):
                found = []
            _OCR_PAGES[key] = found
            if len(_OCR_PAGES) > 96:
                _OCR_PAGES.popitem(last=False)
        found = _OCR_PAGES[key]
        if len(found) > len(words):
            return found
        self.warnings.append(f"原谱第 {number} 页 OCR 未取得可复核的文字，请打开原页核对。")
        return words


def export_score_overview(source, destination):
    """Make the whole score navigable even if headings, languages and text layers are unknown."""
    import pypdfium2
    from PIL import Image, ImageDraw, ImageFont

    data = source.read_bytes()
    sheets = []
    with pypdfium2.PdfDocument(data) as document:
        if not 1 <= len(document) <= 2000:
            raise ValueError("The App supports 1–2000 physical pages.")
        destination.mkdir(parents=True)
        font = ImageFont.load_default(size=20)
        for first in range(0, len(document), 12):
            last = min(first + 12, len(document))
            sheet = Image.new("RGB", (1280, 460 * ((last - first + 3) // 4)), "#e1e6ed")
            draw = ImageDraw.Draw(sheet)
            for index in range(first, last):
                r, c = divmod(index - first, 4)
                x, y = c * 320, r * 460
                draw.text((x + 10, y + 5), f"PDF  {index + 1}", font=font, fill="#142841")
                with closing(document[index]) as page:
                    width, height = page.get_size()
                    with closing(page.render(scale=min(300 / width, 418 / height))) as bitmap:
                        image = bitmap.to_pil()
                        sheet.paste(image, (x + (320 - image.width) // 2, y + 32))
            file = destination / f"overview-{first + 1:04}-{last:04}.png"
            sheet.save(file)
            sheet.close()
            sheets.append({"image": file.name, "firstPage": first + 1, "lastPage": last})
    index = destination / "index.json"
    index.write_text(json.dumps({"sourceSHA256": sha256(data).hexdigest(), "pageCount": last,
                                 "sheets": sheets}, indent=2) + "\n", encoding="utf-8")
    return index


def export_score_pages(source, numbers, destination):
    """Render the original physical pages alongside positioned text observations."""
    import pdfplumber
    import pypdfium2

    data = source.read_bytes()
    reader = ScorePageReader(BytesIO(data))
    entries = []
    with pdfplumber.open(BytesIO(data)) as score, pypdfium2.PdfDocument(data) as picture:
        if any(number < 1 or number > len(score.pages) for number in numbers):
            raise ValueError(f"Choose physical pages from 1 to {len(score.pages)}.")
        destination.mkdir(parents=True)
        for number in numbers:
            page = score.pages[number - 1]
            stem = f"page-{number:04}"
            overview, observations = destination / f"{stem}.png", destination / f"{stem}.txt"
            words = reader.words(page, number)
            with closing(picture[number - 1]) as visible:
                scale = min(2.5, 2400 / max(visible.get_size()))
                with closing(visible.render(scale=scale)) as bitmap:
                    bitmap.to_pil().save(overview)
            lines = row_lines(words)
            text = "\n".join(f"y={line[0]['top']:.1f}  " + "  ".join(
                f"[x={word['x0']:.1f}] {word['text']}" for word in line) for line in lines)
            observations.write_text(text + ("\n" if text else ""), encoding="utf-8")
            entries.append({"page": number, "image": overview.name, "text": observations.name,
                            "textSource": ("ocr" if any(word.get("ocr") for word in words)
                                           else "pdfText" if words else "none")})
        evidence = {"sourceSHA256": sha256(data).hexdigest(), "pageCount": len(score.pages),
                    "pages": entries, "warnings": reader.warnings}
    index = destination / "index.json"
    index.write_text(json.dumps(evidence, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    return index


def compare_score_pdfs(source, candidate, destination, numbers=None):
    """Compare processed score bytes and actual physical-page rendering."""
    import pypdfium2
    from PIL import Image, ImageChops, ImageStat

    if destination.exists():
        raise ValueError("Choose a new local PDF comparison directory.")
    destination.mkdir(parents=True)
    report = {"sourceBytes": source.stat().st_size, "candidateBytes": candidate.stat().st_size, "pages": []}
    report["savedBytes"] = report["sourceBytes"] - report["candidateBytes"]
    with pypdfium2.PdfDocument(source) as before, pypdfium2.PdfDocument(candidate) as after:
        report.update(sourcePages=len(before), candidatePages=len(after), pageCountMatches=len(before) == len(after))
        comparable = min(len(before), len(after))
        selected = numbers or list(range(1, comparable + 1))
        if any(not 1 <= number <= comparable for number in selected):
            raise ValueError(f"Choose physical pages present in both PDFs (1–{comparable}).")

        def rendered(doc, number, edge):
            with closing(doc[number - 1]) as page:
                size = page.get_size()
                with closing(page.get_textpage()) as text_page:
                    text = " ".join(text_page.get_text_bounded().split())
                with closing(page.render(scale=min(3, edge / max(size)))) as bitmap:
                    image = bitmap.to_pil().convert("RGB")
                return size, text, image

        for number in selected:
            left_size, left_text, left = rendered(before, number, 600)
            right_size, right_text, right = rendered(after, number, 600)
            difference = ImageChops.difference(left, right.resize(left.size))
            report["pages"].append({"page": number, "dimensionsMatch": left_size == right_size,
                                    "textMatches": left_text == right_text, "sourceTextCharacters": len(left_text),
                                    "candidateTextCharacters": len(right_text),
                                    "meanPixelDifference": round(sum(ImageStat.Stat(difference).mean) / (3 * 255), 5)})
        if numbers:
            detail_pages = selected
        else:
            largest = sorted(report["pages"], key=lambda row: row["meanPixelDifference"], reverse=True)[:3]
            detail_pages = sorted({selected[0], selected[-1], *(row["page"] for row in largest)}) if selected else []
        for number in detail_pages:
            _, _, left = rendered(before, number, 2000)
            _, _, right = rendered(after, number, 2000)
            sheet = Image.new("RGB", (left.width + right.width, max(left.height, right.height)), "white")
            sheet.paste(left, (0, 0))
            sheet.paste(right, (left.width, 0))
            sheet.save(destination / f"compare-page-{number:04}.png")
        report["detailPages"] = detail_pages
    (destination / "pdf-study.json").write_text(json.dumps(report, ensure_ascii=False, indent=2) + "\n")
    print(json.dumps({"report": str((destination / "pdf-study.json").resolve()),
                      "savedBytes": report["savedBytes"], "sourcePages": report["sourcePages"],
                      "candidatePages": report["candidatePages"], "detailPages": report["detailPages"]}))


def score_ad_candidate(text):
    """Return only a review category. Never copy contact details into shared reports."""
    compact = re.sub(r"\s+", "", unicodedata.normalize("NFKC", text))
    if re.search(r"(?:课程|課程|健身|加|联系|聯絡|更多|资源|資料|下载|购买|领取|咨询).{0,12}"
                 r"(?:微[信訊]|微信号|wechat|QQ[:号]?)[:：]?[a-z0-9_-]{4,}", compact, re.I):
        return "contact"
    if re.search(r"(?:资源|資料|课程|課程|资料).{0,8}(?:下载|下載|充值|购买|出售|领取).{0,14}(?:www\.|https?://|元一套)"
                 r"|(?:www\.|https?://).{1,28}健身论坛", compact, re.I):
        return "sales"
    return None


def assigned_page_table(page, words):
    """A second look at a pinned page even when recording discovery failed."""
    from bodypump import numbered_cells

    headings = []
    for line in row_lines(words, tolerance=5):
        fields = {name: word for word in line for name in header_labels(word["text"])}
        if {"MUSIC", "EXERCISE"} <= fields.keys():
            headings.append(fields)
    if len(headings) != 1:
        return None
    music, action = (headings[0][key] for key in ("MUSIC", "EXERCISE"))
    if music["x0"] >= action["x0"]:
        return None
    cells = []
    for word in words:
        if (word["x0"] < music["x0"] and music["bottom"] <= word["top"] < page.height * .94
                and (m := re.fullmatch(r"(\d{1,2})[:.]([0-5]\d)", word["text"]))):
            cells.append((word["top"], int(m[1])*60 + int(m[2]), word["x0"]))
    cells.sort()
    if (len(cells) < 3 or max(x for _, _, x in cells) - min(x for _, _, x in cells) > page.width * .04
            or any(a[1] >= b[1] for a, b in zip(cells, cells[1:]))):
        return None
    marks = [(top, at) for top, at, _ in cells]
    groups = numbered_cells(page, words, marks, min(x for _, _, x in cells))
    return [at for _, at in marks], groups


def score_observations(source, assigned):
    """Inspect the distributed PDF. Text absence says nothing about image-only pages."""
    import pdfplumber

    suspect, tables, side_by_side = [], {}, []
    with pdfplumber.open(source) as document:
        for number, page in enumerate(document.pages, 1):
            words = positioned_text_page(page).extract_words(x_tolerance=.7)
            text = " ".join(w["text"] for w in words)
            if score_ad_candidate(text) or any(score_ad_candidate(a.get("contents") or "")
                                               for a in page.annots if isinstance(a.get("contents"), str)):
                suspect.append(number)
            if number in assigned:
                if table := assigned_page_table(page, words):
                    tables[number] = table
                if len(set(re.findall(r"\b(?:BLOCK|WORK|SET|ROUND)\s*\d+\b", text.upper()))) >= 2:
                    side_by_side.append(number)
            page.close()
    return suspect, tables, side_by_side


def compare_assigned_rows(song, page, table):
    """Strong evidence requires the same recording clock and actual, independent anchors."""
    if song.get("scoreClock") or song.get("variant", "standard") != "standard":
        return [], []
    times, groups = table
    rows = [cue for cue in song.get("cues", []) if cue["page"] == page]
    if not rows or any(t > song["duration"] for t in times):
        return [], []
    def present(at, group=False):
        return any(abs(c["time"] - at) <= .5 and (not group or c.get("block")) for c in rows)
    missing = [at for at in times if not present(at)]
    if len(times) - len(missing) < max(3, .8 * len(times)):
        return [], []
    misplaced = [at for at in groups if present(at) and not present(at, True)]
    return misplaced, missing


def numbered_ocr_heading(words, width, pattern, inline_pattern):
    """Find a numbered scan heading before an independent table or coaching label."""
    headings = []
    anchored = False
    for line in row_lines(words):
        if any(not word.get("ocr") for word in line):
            continue
        title = " ".join(word["text"] for word in line[1:])
        label = normalized_label(" ".join(word["text"] for word in line))
        headers = {role for word in line for role in header_labels(word["text"])}
        if (re.match(r"^(?:TRACK FOCUS|FOCO DEL TRACK|TECHNIQUE AND COACHING)\b", label)
                or {"MUSIC", "EXERCISE"}.issubset(headers)):
            anchored = True
            break
        if not (1 < len(line) and line[0]["x0"] < width * 0.25 and line[0]["top"] < width * 0.45):
            continue
        value = normalized_label(line[0]["text"])
        value = re.sub(r"^O(?=\d)", "0", value)
        if re.fullmatch(r"\d{1,2}", value) and title.isupper():
            value += "."
        if pattern.fullmatch(value) or inline_pattern.fullmatch(value):
            headings.append([{**line[0], "text": value}, *line[1:]])
    return headings[0] if anchored and len(headings) == 1 else None
