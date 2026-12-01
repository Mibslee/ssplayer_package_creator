"""Read the positions, cycling parameters and intensity band of RPM score rows."""

from collections import defaultdict
from contextlib import closing
import re
import unicodedata

from bodypump import block_boundaries, phrase_words


_HEADER_FIELDS = {"MUSIC", "POSITION", "RESISTANCE", "PACE", "PI"}
_MUSIC_LIST_TITLE = re.compile(r"(.+?)\s+\(\d{1,2}:[0-5]\d\)")
_RESISTANCE_SYMBOLS = str.maketrans({
    "\uf06c": "●",
    "\uf09f": "●",
    "\uf0dd": "↑",
    "\uf0ec": "↗",
    "\uf0ee": "↘",
})
_RESISTANCE_GLYPH = r"(?:[ABCR]\s*↑|[↗↘●])"
_RESISTANCE = re.compile(
    rf"(?:opt\.?\s+)?{_RESISTANCE_GLYPH}"
    rf"(?:\s*(?:or|and|then|[-–+/,])?\s*{_RESISTANCE_GLYPH})*",
    re.IGNORECASE,
)
_PACE_VALUE = r"(?:[1-9]\d*\s*rpm|[1-9]/[1-9]\+{0,2})"
_PACE = re.compile(
    rf"{_PACE_VALUE}(?:\s*(?:or|to|[-–—])\s*{_PACE_VALUE})*",
    re.IGNORECASE,
)
_FUSED_COUNT_ACTION = re.compile(r"((?:\d{1,3}[¼½¾]?|[¼½¾])[x×]8)([A-Za-z].*)", re.IGNORECASE)
_PI_LABELS = {"E", "M", "H"}


def rpm_title_key(value):
    return "".join(character for character in unicodedata.normalize("NFKC", value).casefold()
                   if character.isalnum())


def read_rpm_outros(path):
    """Read printed closing recordings from RPM music lists by physical page."""
    import pypdfium2

    outros = []
    with pypdfium2.PdfDocument(path) as document:
        for number in range(len(document)):
            with closing(document[number]) as page, closing(page.get_textpage()) as text:
                lines = [line.strip() for line in text.get_text_bounded().splitlines() if line.strip()]
            rows = list(zip(lines, lines[1:]))
            if "MUSIC" not in lines or not any(re.fullmatch(r"0[1-8]", label) and _MUSIC_LIST_TITLE.fullmatch(line)
                                               for label, line in rows):
                continue
            for label, line in rows:
                if label == "OUTRO" and (title := _MUSIC_LIST_TITLE.fullmatch(line)):
                    outros.append((number + 1, title[1]))
    return outros


def rpm_outro_roster_issues(outros, songs):
    candidates = [song for song in songs if song["section"] == "T9" and song["variant"] in {"outro", "standard"}]
    issues = []
    for page, title in outros:
        matches = [song for song in candidates if rpm_title_key(song.get("title", "")) == rpm_title_key(title)]
        if not matches:
            issues.append(f"原谱第 {page} 页列有 OUTRO《{title}》。请将对应录音保留为 T9 收尾曲。")
        elif len(candidates) > 1:
            issues.append(f"原谱第 {page} 页的 OUTRO《{title}》与 T9 的多份录音冲突。请保留对应的一份录音。")
    return issues


def _center(word, start, end):
    return (word[start] + word[end]) / 2


def _near_color(color, expected):
    return (isinstance(color, (tuple, list)) and len(color) == 3
            and all(abs(component - reference) < .09 for component, reference in zip(color, expected)))


def _is_cyan(color):
    return _near_color(color, (0, .679, .897))


def _column_header(words):
    for indicator in words:
        if indicator["text"].strip().upper() != "PI":
            continue
        header_line = sorted((word for word in words
                              if abs(word["top"] - indicator["top"]) <= 3),
                             key=lambda word: word["x0"])
        fields = {word["text"].strip().upper(): word for word in header_line
                  if word["text"].strip().upper() in _HEADER_FIELDS}
        if not _HEADER_FIELDS <= fields.keys():
            continue
        music, position, resistance, pace, pi = (fields[name] for name in
                                                ("MUSIC", "POSITION", "RESISTANCE", "PACE", "PI"))
        first, second = sorted((resistance, pace), key=lambda word: word["x0"])
        if not music["x0"] < position["x0"] < first["x0"] < second["x0"] < pi["x0"]:
            continue
        return music, position, resistance, pace, pi
    return None


def _join_rows(words):
    """Keep wrapped actions separate and preserve the horizontal word order."""
    lines = []
    for word in sorted(words, key=lambda item: item["top"]):
        if not lines or abs(word["top"] - lines[-1][0]["top"]) > 4:
            lines.append([])
        lines[-1].append(word)
    return "\n".join(" ".join(word["text"] for word in sorted(line, key=lambda item: item["x0"]))
                     for line in lines)


def _pi_band(page, pi):
    x = _center(pi, "x0", "x1")
    band = []
    for rect in page.rects:
        color = rect.get("non_stroking_color")
        if (rect.get("fill") and isinstance(color, (tuple, list)) and len(color) == 3
                and all(0 <= component <= 1 for component in color)
                and max(color) - min(color) > .04
                and rect["x0"] <= x <= rect["x1"] and 0 < rect["x1"] - rect["x0"] <= page.width * .09
                and rect["top"] >= pi["top"] and rect["bottom"] > rect["top"]):
            band.append((rect["top"], rect["bottom"], tuple(color)))
    return band


def _intensity(band, mark, labels):
    center = _center(mark, "top", "bottom")
    fills = {color for top, bottom, color in band if top <= center < bottom}
    fill = next(iter(fills)) if len(fills) == 1 else None
    printed = {word["text"].upper() for word in labels if word["text"].upper() in _PI_LABELS}
    return printed, fill


def read_rpm_rows(page, words, page_number, parse_time):
    """Return score rows from a complete RPM header, or None for another layout."""
    if not (header := _column_header(words)):
        return None
    music, position, resistance, pace, pi = header
    music_left = music["x0"] - 4
    position_left = position["x0"] - 4
    first, second = sorted((resistance, pace), key=lambda word: word["x0"])
    parameter_left = first["x0"] - 5
    middle = (first["x1"] + second["x0"]) / 2
    pi_left = (second["x1"] + pi["x0"]) / 2
    parameter_ranges = ((parameter_left, middle), (middle, pi_left))
    resistance_range, pace_range = parameter_ranges if first is resistance else parameter_ranges[::-1]

    body = [word for word in words if pi["top"] + 5 < word["top"] < page.height * .92]
    marks = sorted(((word, time) for word in body if _center(word, "x0", "x1") < music_left
                    and (time := parse_time(word["text"])) is not None),
                   key=lambda entry: entry[0]["top"])
    if not marks:
        return []
    block_times = [(mark["top"], time) for mark, time in marks]
    blocks = block_boundaries(page, body, block_times, position_left, rule_color=_is_cyan)
    band = _pi_band(page, pi)
    rows = []
    labels_by_fill = defaultdict(set)
    label_candidates = []
    for index, (mark, time) in enumerate(marks):
        top = mark["top"]
        end = marks[index + 1][0]["top"] - 4 if index + 1 < len(marks) else top + 32
        row = [word for word in body if top - 4 <= word["top"] < end]
        counts = phrase_words(row, top, position_left)

        def column(left, right):
            return [word for word in row if left <= _center(word, "x0", "x1") < right]

        action_words = column(position_left, parameter_left)
        fused = [(word, match) for word in row
                 if position_left - 35 < word["x0"] < position_left < word["x1"]
                 and abs(word["top"] - top) <= 4
                 and (match := _FUSED_COUNT_ACTION.fullmatch(word["text"]))]
        fused_word = None
        if not counts and len(fused) == 1:
            fused_word, match = fused[0]
            counts = [{**fused_word, "text": match[1]}]
            action_words = [item for item in action_words if item != fused_word]
            action_words.append({**fused_word, "text": match[2], "x0": position_left})
        action = _join_rows(action_words)
        if not action:
            continue
        cue = {"time": time, "page": page_number, "action": action,
               "music": _join_rows([word for word in column(music_left, position_left)
                                    if word not in counts and word != fused_word]),
               "counts": counts[0]["text"] if len(counts) == 1 else ""}
        if time in blocks:
            cue["block"] = blocks[time]

        resistance_text = " ".join(_join_rows(column(*resistance_range)).translate(_RESISTANCE_SYMBOLS).split())
        pace_text = " ".join(_join_rows(column(*pace_range)).split())
        printed, physical_color = _intensity(band, mark, column(pi_left, page.width))
        intensity = next(iter(printed)) if len(printed) == 1 else None
        if physical_color:
            cue["level"] = dict(zip(("red", "green", "blue"), physical_color))
            if intensity:
                labels_by_fill[physical_color].add(intensity)
            elif not printed:
                label_candidates.append((cue, physical_color))
        cycling = {}
        if _RESISTANCE.fullmatch(resistance_text):
            cycling["resistance"] = re.sub(r"([ABCR])\s+↑", r"\1↑", resistance_text, flags=re.I)
        if _PACE.fullmatch(pace_text):
            cycling["pace"] = pace_text
        if intensity:
            cycling["intensity"] = intensity
        if cycling:
            cue["cycling"] = cycling
        rows.append(cue)
    for cue, fill in label_candidates:
        if len(labels := labels_by_fill[fill]) == 1:
            cue.setdefault("cycling", {})["intensity"] = next(iter(labels))
    return rows
