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


def sprint_source_mismatches(source_rows, authored_rows):
    """Compare authored cues against independently readable source fields."""
    authored = {(row["page"], row["time"]): row for row in authored_rows}
    readings = {}
    for row in source_rows:
        readings.setdefault((row["page"], row["time"]), []).append(row)

    def normalize(value):
        return " ".join((value or "").casefold().split())

    def action_tokens(value):
        # Scanned tables can lose a dash or misread the value in “6secs”.
        # Only a legible suffix can contradict the reviewed action duration.
        return re.sub(r"\s*[-–—]+\s*", " ", normalize(value)).split()

    def score_fields(cue):
        parameters = dict(cue.get("cycling") or {})
        for part in (cue.get("coaching") or "").split(" · "):
            label, _, value = part.partition(" ")
            if label.casefold() == "load" and _LOAD.fullmatch(value):
                parameters.setdefault("resistance", value)
            elif label.casefold() == "tempo" and value:
                parameters.setdefault("pace", value)
        return parameters

    known = [copies[0] for copies in readings.values() if len(copies) == 1]
    known.sort(key=lambda row: row["time"])
    first_interval = next((row for row in known if row.get("block") is not None), None)
    mismatches = []
    for row in known:
        page, time = row["page"], row["time"]
        if (cue := authored.get((page, time))) is None:
            mismatches.append((page, time, "time"))
            continue
        if (row.get("block") is not None and cue.get("block") != row.get("block")
                or first_interval and first_interval.get("block") == 1 and time < first_interval["time"]
                and cue.get("block") is not None):
            mismatches.append((page, time, "interval"))
        printed_action = action_tokens(row["action"])
        reviewed_action = action_tokens(cue["action"])
        bad_duration = bool(re.search(r"[^\W\d_]+secs?\b", row["action"], re.I))
        if (printed_action != reviewed_action and (not printed_action or not reviewed_action
                or printed_action[0] != reviewed_action[0]
                or len(printed_action) > 1 and not bad_duration)):
            mismatches.append((page, time, "position"))
        fields = score_fields(cue)
        for field, label in (("resistance", "load"), ("pace", "tempo"), ("intensity", "PI")):
            printed = (row.get("cycling") or {}).get(field)
            value = fields.get(field)
            if field == "resistance":
                printed = re.sub(r"\s*[-–—]\s*", "–", printed) if printed else None
                value = re.sub(r"\s*[-–—]\s*", "–", value) if value else None
            if (printed and normalize(value) != normalize(printed)) or field == "intensity" and value:
                mismatches.append((page, time, label))
    return mismatches
