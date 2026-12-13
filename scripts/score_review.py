"""Reconcile isolated OCR timing mistakes without relaxing recording or score integrity checks."""

import math
import unicodedata


def normalized(text):
    return "".join(c for c in unicodedata.normalize("NFKC", text).casefold() if c.isalnum())


def validate_corrections(items, page_count):
    if not isinstance(items, list) or not 1 <= len(items) <= 128:
        raise ValueError("Provide individual page-level timing corrections.")
    points = set()
    for item in items:
        if not isinstance(item, dict) or set(item) != {
                "page", "candidateTime", "observedTime", "printedAction", "recordingBasis"}:
            raise ValueError("Each correction needs a page, both times, printedAction and recordingBasis.")
        page, old, new = item["page"], item["candidateTime"], item["observedTime"]
        if (type(page) is not int or not 1 <= page <= page_count or old == new
                or not all(type(t) in (int, float) and math.isfinite(t) and 0 <= t <= 43200 for t in (old, new))):
            raise ValueError("Invalid physical page or score seconds in timing evidence.")
        for key in ("printedAction", "recordingBasis"):
            value = item[key]
            if (not isinstance(value, str) or not normalized(value) or len(value.encode()) > 512
                    or not value.isprintable()):
                raise ValueError("Use the visible action and a brief recording observation.")
        if (page, old) in points:
            raise ValueError("Ambiguous duplicate time correction.")
        points.add((page, old))


def corrected_observations(song, proposal, page_count):
    edits = song.get("scoreTimeCorrections")
    if edits is None:
        return proposal
    validate_corrections(edits, page_count)
    original = proposal["rows"]
    rows = [dict(row) for row in original]
    for edit in edits:
        page, old, new = edit["page"], edit["candidateTime"], edit["observedTime"]
        label = f"{song['section']} · p{page} · {old:g}s"
        matches = [i for i, row in enumerate(original) if row["page"] == page and row["time"] == old]
        if len(matches) != 1 or any(row["time"] == new for row in original):
            raise ValueError(f"{label} · 原候选缺失、重复或目标起点已有动作，请重新对照原页。")
        row = rows[matches[0]]
        if old in proposal.get("structuralRepeatTimes", []) or row.get("repeatsBlock"):
            raise ValueError(f"{label} · 先核实重复段的整体时间和展开方式。")
        if normalized(edit["printedAction"]) not in normalized(row["action"]):
            raise ValueError(f"{label} · 更正对象与原页候选动作不符。")
        row["time"] = new
    if any(a["time"] > b["time"] or (a["time"] == b["time"] and
           (a["time"] != original[i]["time"] or b["time"] != original[i + 1]["time"]))
           for i, (a, b) in enumerate(zip(rows, rows[1:]))):
        raise ValueError("修正会导致动作交叉或重叠，请核查计时单位、相邻行和续页。")
    return {**proposal, "rows": rows}


def check_corrected_targets(song, expected):
    from score_clock import recording_time, timing_evidence
    for correction in song.get("scoreTimeCorrections", []):
        text = normalized(correction["printedAction"])
        page = correction["page"]
        point = recording_time(correction["observedTime"], timing_evidence(song) or {})
        targets = [row["time"] for row in expected if row["page"] == page and text in normalized(row["action"])
                   and abs(row["time"] - point) < 0.001]
        actual = [row for row in song["cues"] if row["page"] == page and text in normalized(row["action"])]
        if not targets or any(not any(abs(row["time"] - second) < 0.001 for row in actual) for second in targets):
            raise ValueError(f"{song['section']} · p{page} · 更正时点在最终录音上找不到对应动作。")


def check_source_corrections(pdf, songs, program, page_count, proposals=None):
    from media_analysis import extract_cues
    from score_clock import recording_rows, timing_evidence
    if not any("scoreTimeCorrections" in song for song in songs):
        return proposals
    if proposals is None:
        _, proposals, _ = extract_cues(pdf, songs, program=program)
    result = []
    for song, candidate in zip(songs, proposals, strict=True):
        if "scoreTimeCorrections" in song:
            corrected = corrected_observations(song, candidate, page_count)
            if (timing_evidence(song) or {}).get("mappedEnding"):
                raise ValueError("Review edited endings independently of printed time corrections.")
            check_corrected_targets(song, recording_rows(corrected["rows"], timing_evidence(song)))
            result.append(corrected)
        else:
            result.append(candidate)
    return result
