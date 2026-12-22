"""Separate the printed phrase-length column without interpreting lyrics or REPS."""
import re
from bisect import bisect_left
from collections import defaultdict


PHRASE = re.compile(r"(?:[0-9]{1,3}(?:\.[0-9]+|[¼½¾])?|[¼½¾])[ \t]*[xX×][ \t]*(?:32|16|8|4|2|1)", re.ASCII)


def phrase_column(words, left, right):
    # A printed column recurs at a common horizontal position on different lines.
    # Looking only between MUSIC and EXERCISE excludes CTS, sequence actions and REPS.
    candidates = [w for w in words if left <= w["x0"] and w["x1"] <= right
                  and PHRASE.fullmatch(w["text"])]
    return [w for w in candidates if any(abs(w["top"] - other["top"]) > 5
            and min(abs(w["x0"] - other["x0"]), abs(w["x1"] - other["x1"])) <= 3
            for other in candidates)]


def phrase_footer(phrases):
    return " + ".join(phrases)


def legacy_music(lyrics, phrases):
    """An old app reads this music line. A new app displays its last line separately."""
    return "\n".join(x for x in (lyrics, phrase_footer(phrases)) if x)


def split_legacy_music(row):
    music = row.get("music") or ""
    phrases = row.get("musicPhraseCounts") or []
    footer = phrase_footer(phrases)
    if phrases and music.split("\n")[-1] == footer:
        return music.rpartition("\n")[0]
    return music


def mismatched_printed_phrases(score, cues):
    """Check direct MUSIC cells. An unfolded group has different row boundaries."""
    if not any("musicPhraseCounts" in r for r in cues):
        return []  # Legacy edition: its free-text MUSIC has no structured contract.
    pages = defaultdict(list)
    for cue in cues:
        pages[cue["page"]].append(cue)
    indexes = {p: [r["time"] for r in rows] for p, rows in pages.items()}
    def values(row):
        return [re.sub(r"[ \t]", "", p).lower().replace("×", "x") for p in row.get("musicPhraseCounts", ())]
    missed = []
    for i, row in enumerate(score):
        if not row.get("musicPhraseCounts"):
            continue
        page, at = row["page"], row["time"]
        times = indexes.get(page, [])
        start = bisect_left(times, at - 0.5)
        end = bisect_left(times, score[i+1]["time"] - 0.5) if i+1 < len(score) else len(times)
        if end != start + 1 or abs(times[start] - at) > 0.5:
            continue
        if values(pages[page][start]) != values(row):
            missed.append((page, at))
    return missed


def misplaced_bound_phrases(score_rows, packaged_rows):
    """Detect a clear source music cell incorrectly bound to a movement line."""
    sources = {(row["page"], row["time"]): row.get("musicPhraseCounts", ()) for row in score_rows}
    findings = []
    for row in packaged_rows:
        phrases = sources.get((row["page"], row["time"]), ())
        if (len(phrases) == 1 and not row.get("musicPhraseCounts") and row.get("actionRows")
                and any(action.get("counts") == phrases[0] for action in row["actionRows"])):
            findings.append((row["page"], row["time"]))
    return findings
