"""Read BODYPUMP's score columns, printed blocks and explicit block repeats."""
from collections import defaultdict
from copy import deepcopy
from fractions import Fraction
from itertools import pairwise
import re


PHRASE = re.compile(r"(?:(\d{1,3})?([¼½¾])?|([0-9]+(?:\.\d+)?))\s*[x×]\s*8", re.I)
BLOCK_REPEAT = re.compile(
    r"^(?:REPEAT|RPT)\s+(?:BLOCKS?|SETS?)\s+(\d{1,2}(?:\s*(?:,|&|\+|AND)\s*\d{1,2})*)(?:\s+(.+))?$", re.I)
NOTE = re.compile(r"^(?:OPTIONS?|RECOVERY|PREVIEW)\s*:|^(?:THEN|AFTER|DOWN AND HOLD|PLATE IN)\b", re.I)
DIRECTION = re.compile(r"(?<![\w/])(?:LEFT|RIGHT|L|R)(?![\w/])", re.I)


def phrase_size(text):
    match = PHRASE.fullmatch(text.strip())
    if not match:
        counts = re.fullmatch(r"(\d{1,3})\s*(?:CTS|COUNTS?)", text.strip(), re.I)
        return Fraction(int(counts[1]), 8) if counts else None
    if not any(match.groups()):
        return None
    if match[3]:
        return Fraction(match[3])
    return Fraction(int(match[1] or 0)) + {
        "¼": Fraction(1, 4), "½": Fraction(1, 2), "¾": Fraction(3, 4)
    }.get(match[2], 0)


def phrase_words(words, top, exercise):
    """Phrase counts are right aligned inside MUSIC, apart from lyrics and REPS."""
    candidates = [word for word in words if exercise - 67 <= word["x0"] < exercise
                  and phrase_size(word["text"]) is not None]
    near_clock = [word for word in candidates if abs(word["top"] - top) <= 4]
    return near_clock or (candidates if len(candidates) == 1 else [])


def legacy_set_rows(page, words, page_number, parse_time, row_lines):
    """Extract draft cues from older SET cards, including booklet spreads."""
    lines = row_lines(words)
    sets = [(word["x0"], word["top"], int(number["text"])) for line in lines
            for word, number in pairwise(line)
            if word["text"].upper() == "SET" and re.fullmatch(r"[1-9]\d?", number["text"])
            and 0 <= number["x0"] - word["x1"] <= 10]
    if not sets:
        return []
    marks = []
    for line in lines:
        for index, clock in enumerate(line):
            token = clock["text"]
            time = parse_time(token.rstrip("/"))
            following = line[index + 1] if index + 1 < len(line) else None
            if time is not None and (token.endswith("/") or (following and following["text"].startswith("/")
                                                           and following["x0"] - clock["x1"] <= 8)):
                marks.append((clock, time))
    lanes = []
    for clock, time in sorted(marks, key=lambda mark: mark[0]["x0"]):
        if not lanes or clock["x0"] - lanes[-1][0][0]["x0"] > 8:
            lanes.append([])
        lanes[-1].append((clock, time))
    lanes = [lane for lane in lanes if len(lane) >= 2
             and any(abs(x - lane[0][0]["x0"]) <= 16 for x, _, _ in sets)]
    if not lanes:
        return []
    starts = [lane[0][0]["x0"] for lane in lanes]
    # Explicit clocks establish the lanes. An intro, transition or closing
    # recovery can print its time on the same axis without a slash or lyric.
    for words_at_time in lines:
        for word in words_at_time:
            time = parse_time(word["text"].rstrip("/").replace(".", ":"))
            if time is None:
                continue
            for start, lane in zip(starts, lanes, strict=True):
                if abs(word["x0"] - start) > 5:
                    continue
                if (any(abs(x - start) <= 16 and top < word["top"] for x, top, _ in sets)
                        and all(word is not mark for mark, _ in lane)):
                    lane.append((word, time))
                break
    coaching = [word["x0"] for line in lines for word, after in pairwise(line)
                if (word["text"].upper(), after["text"].upper())
                in {("TECHNIQUE", "AND"), ("TECHNIQUE", "&"), ("PUMP", "FACT")}]
    right = min((x - 5 for x in coaching if x > starts[-1] + page.width * .12),
                default=page.width)
    if len(starts) >= 2:
        right = min(right, starts[-1] + (starts[-1] - starts[-2]))
    edges = [*(start - 5 for start in starts), right]
    last_clock = max(clock["top"] for lane in lanes for clock, _ in lane)
    footer = min((word["top"] for word in words if word["top"] > last_clock
                  and word["top"] >= page.height * .85
                  and (word["text"].upper() == "BODYPUMP" or word["text"].startswith("©"))),
                 default=page.height)
    cues = []
    for index, lane in enumerate(lanes):
        left, right = edges[index:index + 2]
        local = [word for word in words if left <= word["x0"] < right]
        labels = sorted((top, number) for x, top, number in sets if left - 12 <= x < left + 17)
        marks = sorted(lane, key=lambda mark: mark[0]["top"])
        for (clock, time), (next_clock, _) in pairwise([*marks, ({"top": footer}, None)]):
            top = clock["top"]
            music, *actions = row_lines(word for word in local
                                       if abs(word["top"] - top) <= 3
                                       or top + 3 < word["top"] < next_clock["top"] - 3)
            action_lines, repetitions = [], []
            following_set = next((y for y, _ in labels if y > top), next_clock["top"])
            for action in actions:
                if action[0]["top"] >= following_set:
                    break
                repeat = [word for word in action if word["x0"] >= left + (right - left) * .7
                          and re.fullmatch(r"\d+\s*[x×]", word["text"], re.I)]
                action_lines.append(" ".join(word["text"] for word in action if word not in repeat))
                repetitions.extend(word["text"] for word in repeat)
            if not action_lines:
                continue
            first = re.match(r"^((?:\d+\s*)?[¼½¾]?\s*[x×]\s*8)(?:\s+|$)", action_lines[0], re.I)
            cue = {"time": time, "page": page_number, "action": "\n".join(action_lines).strip(),
                   "music": " ".join(word["text"] for word in music
                                     if word is not clock and word["text"].upper() != "REPS").strip("/ "),
                   "repetitions": "\n".join(repetitions)}
            if first and (movement := action_lines[0][first.end():].strip()):
                cue["action"] = "\n".join([movement, *action_lines[1:]]).strip()
                cue["_phraseCounts"] = first[1].replace(" ", "")
                cue["musicPhraseCounts"] = [cue["_phraseCounts"]]
            if label := next((number for y, number in reversed(labels) if y < top), None):
                if not any(row.get("block") == label for row in cues):
                    cue["block"] = label
            if cue["action"]:
                cues.append(cue)
    return cues if len(cues) >= 3 and all(a["time"] < b["time"] for a, b in pairwise(cues)) else []


def heavy_weight_selection(lines, width):
    """Read the source weight-selection box using its own column boundary."""
    for index, line in enumerate(lines):
        for left, right in pairwise(line):
            if (left["x0"] < width * .48
                    or (left["text"].upper(), right["text"].upper()) != ("WEIGHT", "SELECTION")):
                continue
            notes = []
            for row in lines[index+1:]:
                words = [word["text"] for word in row if word["x0"] >= left["x0"] - 3]
                if not words:
                    continue
                text = " ".join(words)
                if re.match(r"^(?:MUSCLE FOCUS|DEMONSTRATE|TRACK FOCUS|REPS)\b", text, re.I):
                    return "WEIGHT SELECTION: " + " ".join(notes) if notes else ""
                if len(notes) >= 10:
                    return ""
                notes.append(text)
    return ""


def heavy_action_paragraphs(lines, numbered_lines):
    """Join soft wraps inside one timed Heavy cell without merging a new movement."""
    paragraphs = []
    previous = None
    for line in lines:
        top = line[0]["top"]
        separate_count = any(abs(top - marked[0]["top"]) <= 3 for marked in numbered_lines)
        text = " ".join(word["text"] for word in line)
        if previous:
            prior = previous[-1]["text"]
            height = max(word["bottom"] - word["top"] for word in previous)
            adjacent = (0 < top - previous[0]["top"] <= 1.6 * height
                        and abs(previous[0]["x0"] - line[0]["x0"]) <= 4)
            continuation = (text[0].islower() or re.match(r"^[LR]\b\s+[a-z]", text)
                            or prior.endswith((",", ";", "(")))
            starts_instruction = re.match(
                r"^(?:[A-Z]+\s*:|SET UP\b|OR\b|REPEAT\b|RPT\b|\d+/\d+)", text, re.I)
            if (adjacent and continuation and not separate_count and not starts_instruction
                    and not prior.endswith((".", "!", "?"))):
                paragraphs[-1].extend(line)
                previous = line
                continue
        paragraphs.append(list(line))
        previous = line
    return paragraphs


def red_rule(color):
    return color[0] > color[1] + .25 and color[0] > color[2] + .25


def numbered_cells(page, words, marks, clock_left):
    """Pair a printed ordinal with its cell's upper edge, independent of ink or font."""
    if len(marks) < 2 or any(a[1] >= b[1] for a, b in pairwise(marks)):
        return {}
    anchors = []
    for word in words:
        if word["x1"] > clock_left - 1 or not re.fullmatch(r"[1-9]\d?", word["text"]):
            continue
        height = max(1., word["bottom"] - word["top"])
        mid = (word["top"] + word["bottom"]) / 2
        if marks[0][0] - height <= mid <= min(page.height * .94, marks[-1][0] + height * 2):
            anchors.append((mid, (word["x0"] + word["x1"]) / 2, int(word["text"])))
    anchors.sort()
    if len(anchors) < 2 or any(a[2] + 1 != b[2] for a, b in pairwise(anchors)):
        return {}
    starts = {}
    for i, (mid, x, ordinal) in enumerate(anchors):
        # Exercise-only ruling cannot identify a set. Recovery rows may
        # introduce two full dividers. Use the last one above this number.
        rules = [line["top"] for line in page.lines
                 if line["x0"] < x < line["x1"] and abs(line["bottom"] - line["top"]) <= .65
                 and (anchors[i-1][0] if i else marks[0][0]) < line["top"] < mid]
        if i and not rules:
            return {}
        edge = max(rules, default=0.)
        index = next((j for j, (y, _) in enumerate(marks) if y > edge), None)
        if index is None or marks[index][1] in starts:
            return {}
        if index and i == 0:
            gutter = sorted((w for w in words if w["x1"] <= clock_left
                             and marks[0][0] - 10 <= w["top"] < edge), key=lambda w: w["top"])
            label = "".join(w["text"] for w in gutter).upper()
            if "INTRO" not in label and ordinal == 1:
                return {}  # ambiguous lead-in. Leave the source for review.
        starts[marks[index][1]] = ordinal
    return starts


def block_boundaries(page, words, marks, exercise, *, split_lanes=False, rule_color=red_rule):
    """Read vector dividers. A centred printed numeral identifies the block, not its clock."""
    if not marks:
        return {}
    clocks = [word for word in words if any(abs(word["top"] - top) < 0.01 and
              re.fullmatch(r"\d{1,2}[:.][0-5]\d", word["text"]) for top, _ in marks)
              and word["x0"] < exercise]
    if not clocks:
        return {}
    clock_left = min(word["x0"] for word in clocks)
    if cells := numbered_cells(page, words, marks, clock_left):
        return cells
    markers = sorted((word["top"], int(word["text"])) for word in words
                     if word["x1"] <= clock_left - 1 and re.fullmatch(r"[1-9]\d?", word["text"]))
    if not markers:
        return {}
    rules = defaultdict(list)
    for line in page.lines:
        color = line.get("stroking_color")
        if (isinstance(color, tuple) and len(color) == 3 and rule_color(color)
                and abs(line["bottom"] - line["top"]) <= .5
                and marks[0][0] < line["top"] < marks[-1][0]):
            rules[round(line["top"], 1)].append((line["x0"], line["x1"]))
    dividers = sorted(top for top, ranges in rules.items()
                      if min(a for a, _ in ranges) < clock_left and max(b for _, b in ranges) > exercise
                      and sum(b-a for a, b in ranges) >= page.width * .55)
    if split_lanes:
        dividers = sorted(top for top, spans in rules.items()
                          if any(a <= exercise + 5 and b - a >= page.width * .36 for a, b in spans))
        # A printed recovery separator can use the same rule as a divider.
        # Pair each consecutive block number with its nearest preceding rule.
        dividers = list(dict.fromkeys(max((top for top in dividers if top < y - 3), default=0)
                                      for y, _ in markers))[1:]
    starts = [0, *(i for y in dividers
                   for i in [next((j for j, (top, _) in enumerate(marks) if top > y), len(marks))]
                   if 0 < i < len(marks))]
    starts = list(dict.fromkeys(starts))
    if any(word["text"].upper() == "INTRO" and word["x1"] <= clock_left and
           abs(word["top"] - marks[0][0]) <= 4 for word in words):
        starts = starts[1:]
    result = {}
    for left, right in pairwise([*starts, len(marks)]):
        floor = marks[left][0] - 12
        ceiling = marks[right][0] - 10 if right < len(marks) else page.height * .9
        enclosed = {number for y, number in markers if floor <= y < ceiling}
        if len(enclosed) == 1:
            result[marks[left][1]] = enclosed.pop()
    if list(result.values()) == [number for _, number in markers]:
        return result
    return {}


def split_directive(action):
    lines = [line for line in action.splitlines() if not re.match(r"^\s*©\s*Les Mills\b", line, re.I)]
    note_index = next((index for index, line in enumerate(lines) if index and NOTE.match(line)), len(lines))
    return BLOCK_REPEAT.fullmatch(" ".join(lines[:note_index]).strip()), "\n".join(lines[note_index:])


def mirror(text):
    def replacement(match):
        token = match[0]
        other = {"L": "R", "R": "L", "LEFT": "RIGHT", "RIGHT": "LEFT"}[token.upper()]
        if token.islower():
            return other.lower()
        return other.title() if token.istitle() else other
    return DIRECTION.sub(replacement, text)


def transform_actions(rows, qualifier):
    if not qualifier:
        return True
    text = "\n".join(row["action"] for row in rows)
    stance = re.fullmatch(r"(?:(?:in|with(?:\s+SQUAT)?)\s+)?(MID|WIDE|WIDER|SET)\s+Stance\.?", qualifier, re.I)
    grip = re.fullmatch(r"(?:in|with)\s+(MID|WIDE|NARROW)[ -]GRIP\.?", qualifier, re.I)
    grip_source = r"\b(?:MID|WIDE|NARROW)[ -]GRIP\b|\bWIDE(?=\s+CHEST\b)"
    side = re.fullmatch(r"(?:with\s+(.+?)\s+)?on\s+(?:([LR])(?:\s+side)?|(other side))(?:,\s*([LR])\s+leg\s+B)?\.?",
                        qualifier, re.I)
    if stance and re.search(r"\b(?:MID|WIDE|WIDER|SET)\s+stance\b", text, re.I):
        for row in rows:
            row["action"] = re.sub(r"\b(?:MID|WIDE|WIDER|SET)\s+stance\b",
                                   stance[1].upper() + " Stance", row["action"], flags=re.I)
        return True
    if grip and re.search(grip_source, text, re.I):
        for row in rows:
            row["action"] = re.sub(grip_source, f"{grip[1].upper()}-GRIP", row["action"], flags=re.I)
        return True
    named_setup = re.fullmatch(r"for\s+(.+?)\s+([LR]),\s*([LR])\s+leg\s+B\.?", qualifier, re.I)
    if not side and named_setup:
        actual = re.search(rf"{re.escape(named_setup[1])}\s+{mirror(named_setup[2])}\b", text, re.I)
        if not actual or not re.search(rf"\b{mirror(named_setup[3])}\s+leg\s+B\b", text, re.I):
            return False
        for row in rows:
            row["action"] = mirror(row["action"])
            if row.get("coaching"):
                row["coaching"] = mirror(row["coaching"])
        return True
    if not side:
        return False
    source_side = mirror(side[2].upper()) if side[2] else None
    if side[1]:
        movement = re.escape(side[1])
        proof = re.search(rf"\b{movement}\s+{source_side}\b", text, re.I)
        if not proof:
            return False
        # Transform only the qualifying movement and its setup, not siblings.
        for row in rows:
            if re.search(movement, row["action"], re.I):
                row["action"] = mirror(row["action"])
                if row.get("coaching"):
                    row["coaching"] = mirror(row["coaching"])
        return True
    if not (re.search(rf"(?<![\w/]){source_side}(?![\w/])", text, re.I) if source_side else DIRECTION.search(text)):
        return False
    if side[4] and not re.search(rf"\b{mirror(side[4].upper())}\s+leg\s+B\b", text, re.I):
        return False
    for row in rows:
        row["action"] = mirror(row["action"])
        if row.get("coaching"):
            row["coaching"] = mirror(row["coaching"])
    return True


def heavy_repeat_sources(rows, beats, target_beats, target_music, phrase_key):
    """A Heavy repeat may omit the first setup and trailing transitions/recovery."""
    if target_beats is None or any(beat is None for beat in beats):
        return rows, beats
    # A repeated verse can omit the opening setup even when the total
    # phrase count equals the first block. The extra music may be recovery.
    lyric = " ".join(target_music.casefold().split())
    matches = [index for index, row in enumerate(rows)
               if lyric and " ".join(row.get("music", "").casefold().split()) == lyric]
    if matches == [1] and re.match(r"^Set up\b", rows[0]["action"], re.I):
        rows, beats = rows[1:], beats[1:]
        if rows[-1]["action"].upper().startswith("RECOVERY:"):
            remainder = target_beats - sum(beats[:-1])
            if remainder == 0 and len(rows) > 1:
                return rows[:-1], beats[:-1]
            if remainder > 0 and remainder != beats[-1] and remainder.denominator == 1:
                phrase = f"{remainder}x8"
                closing = {**rows[-1], phrase_key: phrase, "musicPhraseCounts": [phrase]}
                return [*rows[:-1], closing], [*beats[:-1], remainder]
    if sum(beats) == target_beats:
        return rows, beats
    starts = (1, 0) if re.match(r"^Set up\b", rows[0]["action"], re.I) else (0,)
    stops = [len(rows)]
    for index in range(len(rows) - 1, 0, -1):
        if not re.match(r"^(?:RECOVERY|TRANSITION)\s*:", rows[index]["action"], re.I):
            break
        stops.append(index)
    for start in starts:
        for end in stops:
            if start < end and sum(beats[start:end]) == target_beats:
                return rows[start:end], beats[start:end]
    return rows, beats


def expand_blocks(rows, duration, *, phrase_key="counts", heavy_score=False):
    """Expand only source-proven block repeats on the recording's printed clock."""
    blocks, current = {}, []
    for row in rows:
        if row.get("block"):
            current = blocks[row["block"]] = []
        current.append(row)
    result, evidence = [], []
    for index, target in enumerate(rows):
        match, note = split_directive(target["action"])
        if not match:
            result.append(target)
            continue
        sources = [int(value) for value in re.findall(r"\d+", match[1])]
        origin = [row for block in sources for row in blocks.get(block, ())]
        if not origin or not all(block in blocks for block in sources) or any(
                "block" in row and row["block"] >= target.get("block", 129)
                or row["time"] >= target["time"] or split_directive(row["action"])[0] for row in origin):
            result.append(target)
            continue
        beats = [phrase_size(row.get(phrase_key, "")) for row in origin]
        size = phrase_size(target.get(phrase_key, ""))
        if heavy_score:
            original_block = origin
            origin, beats = heavy_repeat_sources(origin, beats, size, target.get("music", ""), phrase_key)
        if (len(beats) > 1 and all(beat is not None for beat in beats)
                and re.fullmatch(r"(?:HOLD|Lower bar to thigh)[.!]?", origin[-1]["action"].strip(), re.I)
                and beats[-1] <= Fraction(1, 2) and sum(beats[:-1]) == size):
            origin, beats = origin[:-1], beats[:-1]
        if (len(beats) > 1 and all(beat is not None for beat in beats) and sum(beats[:-1]) == size
                and note.upper().startswith("RECOVERY:")
                and origin[-1]["action"].upper().startswith("RECOVERY:")):
            origin, beats = origin[:-1], beats[:-1]
        distance = target["time"] - origin[0]["time"]
        end = rows[index+1]["time"] if index+1 < len(rows) else duration
        if (size is not None and all(beat is not None for beat in beats)
                and len(origin) > 1 and sum(beats[1:]) == size
                and (re.match(r"^(?:Set up|TRANSITION:)", origin[0]["action"], re.I)
                     or (phrase_key != "counts" and re.match(r"^Intro\s*/", origin[0].get("music", ""), re.I)))):
            origin, beats = origin[1:], beats[1:]
            distance = target["time"] - origin[0]["time"]
        appendix = None
        if (size is not None and all(beat is not None for beat in beats) and sum(beats) < size
                and (added := re.match(r"^After last rep, (.+?HOLD)\s*\((\d+)cts\)(?:\n|$)", note, re.I))
                and sum(beats) + Fraction(int(added[2]), 8) == size):
            at = next((j for j, row in enumerate(rows) if row is origin[-1]), None)
            if at is not None and at + 1 < len(rows):
                finish = rows[at + 1]["time"] + distance
                if origin[-1]["time"] + distance < finish < end:
                    appendix = {"time": finish, "page": target["page"], "action": added[1],
                                "counts": added[2] + "cts", "music": "", "repetitions": ""}
                    size -= Fraction(int(added[2]), 8)
                    note = note[added.end():]
        adjacent_recovery = (heavy_score and len(origin) > 1 and index + 1 < len(rows)
            and re.match(r"^RECOVERY\s*:", origin[-1]["action"], re.I)
            and re.match(r"^RECOVERY\s*:", rows[index+1]["action"], re.I)
            and abs(origin[-1]["time"] + distance - end) <= 0.5)
        if (any(beat is None for beat in beats) or sum(beats) != size
                or any(a["time"] >= b["time"] for a, b in pairwise(origin))
                or (origin[-1]["time"] + distance >= end and not adjacent_recovery)):
            result.append(target)
            continue
        projected = deepcopy(origin)
        if not transform_actions(projected, match[2]):
            result.append(target)
            continue
        if adjacent_recovery:
            projected.pop()
        for row in projected:
            row["time"] += distance
            row["page"] = target["page"]
            row.pop("block", None)
            row.pop("repeatsBlock", None)
            if heavy_score and row.get("coaching", "").startswith("WEIGHT SELECTION:"):
                row.pop("coaching")
        # The target's printed lyric is authoritative; internal lyrics were
        # omitted in the score, and are not claimed to have been printed there.
        for row in projected:
            row["music"] = ""
        if appendix:
            projected.append(appendix)
        projected[0]["music"] = target.get("music", "")
        if block := target.get("block"):
            projected[0]["block"] = block
            if len(sources) == 1:
                projected[0]["repeatsBlock"] = sources[0]
        if heavy_score and (closing := re.search(r"(?im)^RECOVERY\s*:", note)):
            opening_note, recovery = note[:closing.start()].strip(), note[closing.start():].strip()
            if opening_note:
                projected[0]["coaching"] = "\n".join(filter(None, (projected[0].get("coaching"), opening_note)))
            if projected[-1]["action"].upper().startswith("RECOVERY:"):
                projected[-1]["action"] = recovery
                projected[-1].pop("coaching", None)
            else:
                # The next recovery in the original block provides an
                # independently checkable clock for the printed closing note.
                following = next((row for row in original_block if row["time"] > origin[-1]["time"]), None)
                if (following and following["action"].upper().startswith("RECOVERY:")
                        and projected[-1]["time"] < following["time"] + distance < end):
                    projected.append({"time": following["time"] + distance, "page": target["page"],
                                      "action": recovery, "music": "", "counts": "", "repetitions": ""})
                else:
                    projected[-1]["coaching"] = "\n".join(filter(None, (projected[-1].get("coaching"), recovery)))
        elif note:
            cue = projected[-1] if note.upper().startswith(("RECOVERY", "AFTER", "THEN")) else projected[0]
            cue["coaching"] = "\n".join(filter(None, (cue.get("coaching"), note)))
        result.extend(projected)
        evidence.append({"time": target["time"], "block": target.get("block"), "sourceBlocks": sources,
                         "sourceStart": origin[0]["time"], "counts": target[phrase_key],
                         "times": [row["time"] for row in projected]})
    return result, evidence


def heavy_timeline_mismatches(expected, actual):
    """Protect the printed tempo, recovery row, phrase and REPS lanes in Heavy."""
    mismatches = []
    for source in expected:
        candidates = [cue for cue in actual
                      if cue["page"] == source["page"] and abs(cue["time"] - source["time"]) <= .5]
        if len(candidates) != 1:
            mismatches.append((source["time"], "cue"))
            continue
        cue = candidates[0]
        for field in ("action", "counts", "repetitions", "coaching"):
            if str(source.get(field, "")).split() != str(cue.get(field, "")).split():
                mismatches.append((source["time"], field))
        if cue.get("block") != source.get("block"):
            mismatches.append((source["time"], "block"))
        if cue.get("musicPhraseCounts", []) != source.get("musicPhraseCounts", []):
            mismatches.append((source["time"], "musicPhraseCounts"))
    return mismatches
