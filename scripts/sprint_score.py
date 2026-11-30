"""Read the printed SPRINT interval clock, coach position, load and training type."""

import re


_HEADERS = ("INTERVAL", "MUSIC", "POSITION", "LOAD", "TEMPO")
_LOAD = re.compile(r"[LMH]\+?(?:\s*[–—-]\s*[LMH]\+?)*", re.I)
_ACTION = re.compile(r"^(?:SIT\b|STAND\b|REST\b|RECOVER|SET[ -]?UP\b|TRANSITION\b|RIDE\b)", re.I)


def sprint_header(words):
    for marker in words:
        if marker["text"].upper() != "INTERVAL":
            continue
        fields = {word["text"].upper(): word for word in words
                  if abs(word["top"] - marker["top"]) <= 4 and word["text"].upper() in _HEADERS}
        if set(_HEADERS) <= fields.keys():
            row = [fields[name] for name in _HEADERS]
            if [word["x0"] for word in row] == sorted({word["x0"] for word in row}):
                return row
    return None


def _center(word):
    return (word["x0"] + word["x1"]) / 2


def _column_text(words, left, right):
    return " ".join(word["text"] for word in sorted(words, key=_center) if left <= _center(word) < right)


def _numbered_intervals(page, words, marks, music, position, start):
    markers = sorted((word["top"], int(word["text"])) for word in words
                     if word["x1"] <= music["x0"] - 6 and re.fullmatch(r"[1-9]\d?", word["text"]))
    if not markers or [number for _, number in markers] != sorted({number for _, number in markers}):
        return {}
    rules = sorted(line["top"] for line in page.lines
                   if start < line["top"] < marks[-1][0]["top"] and abs(line["top"] - line["bottom"]) < .5
                   and abs(line["x0"] - position["x0"]) < 12 and line["x1"] - line["x0"] > page.width * .31)
    result = {}
    for y, number in markers:
        rule = max((value for value in rules if value < y), default=None)
        if rule is None:
            continue
        first = next((time for word, time in marks if rule < word["top"] <= y + 4), None)
        if first is not None:
            if first in result:
                return {}
            result[first] = number
    return result


def read_sprint_rows(page, words, page_number, parse_time):
    if not (header := sprint_header(words)):
        return None
    _, music, position, load, tempo = header
    first_body = max(word["top"] for word in header) + 5
    body = [word for word in words if first_body < word["top"] < page.height * .91]
    action_left = position["x0"] - 7
    load_left = load["x0"] - 10
    tempo_left = (load["x1"] + tempo["x0"]) / 2
    marks = sorted(((word, seconds) for word in body if music["x0"] - 12 <= _center(word) < action_left
                    and (seconds := parse_time(word["text"])) is not None), key=lambda item: item[0]["top"])
    if not marks:
        return []
    blocks = _numbered_intervals(page, body, marks, music, position, first_body)
    rows = []
    for index, (clock, seconds) in enumerate(marks):
        top = clock["top"]
        end = marks[index + 1][0]["top"] - 5 if index + 1 < len(marks) else top + 16
        row = [word for word in body if top - 5 <= word["top"] < end]
        action = _column_text(row, action_left, load_left)
        action = re.sub(r"\s+[-–—]+\s+", " – ", action)
        if not _ACTION.match(action):
            continue
        cue = {"time": seconds, "page": page_number, "action": action}
        if seconds in blocks:
            cue["block"] = blocks[seconds]
        load_text = _column_text(row, load_left, tempo_left)
        training = _column_text(row, tempo_left, page.width)
        cycling = {}
        if _LOAD.fullmatch(load_text):
            cycling["resistance"] = re.sub(r"\s*[-–—]\s*", "–", load_text)
        if training:
            cycling["pace"] = training
        if cycling:
            cue["cycling"] = cycling
        rows.append(cue)
    return rows
