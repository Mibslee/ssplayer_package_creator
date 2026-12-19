"""Read the printed interval tables as durations, including multi-page scores."""

import math
import re
import unicodedata
from copy import deepcopy


TABLE_HEADING = re.compile(r"(?:(DURATION|时长)\s+)?(?:EXERCISES?|动作表|练习表|锻炼表)", re.I)
INTERVAL = re.compile(r"(\d{1,2}):([0-5]\d)[.,]?\s+(.+)")
FOOTER = re.compile(r"(?:LES MILLS GRIT\b.*|©.*|\d{1,3})", re.I)
AMRAP = re.compile(r"(?:\bAMRAP\b|最高次数|尽可能多)", re.I)
MAX_END_DIFFERENCE_SECONDS = 2.0
CUE_TOLERANCE_SECONDS = 0.15


def read_interval_pages(pages):
    """Collect timed rows and their adjacent text, retaining physical page numbers.

    A continuation is supplied only after its exercise title and neighbouring
    technique page establish that it belongs to the same recording. Untimed
    lines stay attached to their visible table row for the human/model review.
    They cannot create new seek targets.
    """
    intervals, unresolved, warnings = [], [], []
    locations, nominal_durations = [], []
    for number, text in pages:
        lines = [" ".join(unicodedata.normalize("NFKC", line).split()) for line in text.splitlines()]
        headers = [(i, match) for i, line in enumerate(lines) if (match := TABLE_HEADING.fullmatch(line))]
        if len(headers) != 1:
            unresolved.append(f"p{number}: 无法唯一定位动作表栏头")
            continue
        header, heading = headers[0]
        locations.append(number)
        for line in lines[header + 1:]:
            if not line:
                continue
            if FOOTER.fullmatch(line):
                break
            if match := INTERVAL.fullmatch(line):
                duration = 60 * int(match[1]) + int(match[2])
                if not 0 < duration <= 600:
                    unresolved.append(f"p{number}: {line}")
                    continue
                intervals.append({"seconds": duration, "action": match[3], "page": number, "notes": []})
                nominal_durations.append(bool(heading[1]))
            elif re.match(r"^\d{1,3}[:.]\S+\s+", line):
                # OCR can confuse punctuation or numerals. Keep the specific
                # printed line visible until a reviewer resolves its time.
                unresolved.append(f"p{number}: {line}")
            elif intervals:
                intervals[-1]["notes"].append(line)
            else:
                unresolved.append(f"p{number}: {line}")
    if len(intervals) < 2:
        return None
    durations = [row["seconds"] for row in intervals]
    if (not any(nominal_durations)
            and all(a < b for a, b in zip(durations, durations[1:]))
            and not any(AMRAP.search(row["action"]) for row in intervals)):
        warnings.append("表格数字严格递增，需确认是段时长还是曲内时间点。")
    return {"intervals": intervals, "pages": locations, "totalSeconds": sum(durations),
            "unresolvedRows": unresolved, "warnings": warnings}


def reviewed_interval_durations(source, reviews):
    """Apply recording-specific observations to the exact printed table.

    A review can replace a printed duration or assign a duration to a
    visible untimed row. Retain the original PDF and bind each observation
    to its original physical page and row. The observed span must agree
    with the complete corrected clock.
    """
    if not isinstance(reviews, list) or not 1 <= len(reviews) <= len(source["intervals"]):
        raise ValueError("Invalid reviewed interval durations.")
    original = source["intervals"]
    edits = {}
    for edit in reviews:
        if not isinstance(edit, dict):
            raise ValueError("Invalid reviewed interval observation.")
        index = edit.get("row")
        start, end = edit.get("start"), edit.get("end")
        seconds, printed = edit.get("seconds"), edit.get("printedSeconds")
        if (type(index) is not int or not 1 <= index <= len(original) or index in edits
                or type(seconds) not in (float, int) or not math.isfinite(seconds) or not 0 < seconds <= 600
                or type(start) not in (float, int) or type(end) not in (float, int)
                or not math.isfinite(start) or not math.isfinite(end) or start < 0
                or abs(end - start - seconds) > CUE_TOLERANCE_SECONDS
                or not isinstance(edit.get("reason"), str) or not edit["reason"].strip()
                or len(edit["reason"]) > 500):
            raise ValueError("Invalid reviewed interval observation or measured span.")
        row = original[index - 1]
        action = edit.get("action")
        if edit.get("page") != row["page"] or not isinstance(action, str) or not action.strip():
            raise ValueError("The interval review must refer to its physical exercise page.")
        if printed is None:
            if row["notes"].count(action) != 1:
                raise ValueError("The untimed exercise could not be located uniquely in the original row.")
        elif type(printed) is not int or row["seconds"] != printed or action != row["action"]:
            raise ValueError("The original interval action or duration changed.")
        edits[index] = edit
    corrected, now = [], 0.0
    for index, original_row in enumerate(original, 1):
        row = deepcopy(original_row)
        edit = edits.get(index)
        if edit and edit["printedSeconds"] is not None:
            row["seconds"] = edit["seconds"]
        corrected.append(row)
        at = now
        now += row["seconds"]
        if edit:
            if edit["printedSeconds"] is None:
                marker = row["notes"].index(edit["action"])
                corrected.append({"seconds": edit["seconds"], "action": edit["action"], "page": row["page"],
                                  "notes": row["notes"][marker + 1:]})
                row["notes"] = row["notes"][:marker]
                at = now
                now += edit["seconds"]
            if abs(edit["start"] - at) > CUE_TOLERANCE_SECONDS or abs(edit["end"] - now) > CUE_TOLERANCE_SECONDS:
                raise ValueError("Reviewed duration is inconsistent with the adjacent recording clock.")
    return {**source, "intervals": corrected, "totalSeconds": now, "intervalDurationReviews": reviews,
            "warnings": [*source["warnings"], "原谱段时长有经实际录音或教学片复核的调整；原谱页保持不变。"]}


def interval_projection(source, track_duration, *, anchor_seconds=None):
    """Project an evidenced table onto one recording; keep all timed intervals."""
    intervals = source["intervals"]
    start = 0 if anchor_seconds is None else anchor_seconds
    if (not math.isfinite(start) or not math.isfinite(track_duration) or track_duration <= 0
            or not -intervals[0]["seconds"] < start < track_duration):
        raise ValueError("GRIT interval anchor must place the opening interval within the recording.")
    now, rows = start, []
    for interval in intervals:
        cue = {"time": round(max(0, now), 4), "action": interval["action"], "page": interval["page"]}
        if interval["notes"]:
            cue["coaching"] = "\n".join(interval["notes"])
        rows.append(cue)
        now += interval["seconds"]
    difference = round(track_duration - now, 4)
    result = {**source, "rows": rows, "page": source["pages"][0], "trackDuration": track_duration,
              "anchorSeconds": anchor_seconds, "endDifferenceSeconds": difference, "approved": False,
              "status": "review", "structuralRepeatTimes": [], "warnings": list(source["warnings"])}
    warnings = result["warnings"]
    if anchor_seconds is None:
        warnings.append("曲内位置按原谱逐段累加预览。需在对应录音或视频核实第一段起点。")
    elif start < 0:
        result["clippedOpeningSeconds"] = round(-start, 4)
    if abs(difference) > MAX_END_DIFFERENCE_SECONDS:
        warnings.append(f"原谱累计结束与录音结尾相差 {abs(difference):.1f} 秒，需确认尾段或版本。")
    if any(row["notes"] or AMRAP.search(row["action"]) for row in intervals):
        warnings.append("区间内的多动作、进阶和组次说明随原行保留，核对它们的归属。")
    if source["unresolvedRows"]:
        result["status"] = "needsStructureReview"
        warnings.append("表内有未定位时间的文字行，需核对归属。")
    elif any(cue["time"] >= track_duration for cue in rows):
        # With a negative verified lead-in an initially long nominal table can
        # still fit. Show its provisional rows instead of discarding the score.
        result["status"] = "needsDurationReview"
    elif anchor_seconds is None:
        result["status"] = "needsAnchor"
    elif abs(difference) > MAX_END_DIFFERENCE_SECONDS:
        result["status"] = "needsDurationReview"
    return result


def parse_grit_intervals(text, page_number, track_duration, *, anchor_seconds=None):
    source = read_interval_pages([(page_number, text)])
    if not source:
        return {"rows": [], "pages": [], "page": page_number, "approved": False, "status": "notFound",
                "structuralRepeatTimes": [], "warnings": []}
    return interval_projection(source, track_duration, anchor_seconds=anchor_seconds)


def interval_candidates(pdf_path, page_number, track_duration, *, anchor_seconds=None):
    import pdfplumber

    with pdfplumber.open(pdf_path) as pdf:
        if not 1 <= page_number <= len(pdf.pages):
            raise ValueError(f"The original PDF has no physical page {page_number}.")
        text = pdf.pages[page_number - 1].extract_text(layout=True)
    return parse_grit_intervals(text or "", page_number, track_duration, anchor_seconds=anchor_seconds)


def normalized_interval_text(value):
    return " ".join(unicodedata.normalize("NFKC", value or "").casefold().split())


def validate_interval_review(proposal, song_cues, *, observed_anchor_seconds=None):
    """Recheck physical pages, timing and the printed group actions.

    Equivalent presentation is allowed when a row's untimed note is placed
    alongside its action. All content still has to be represented in order.
    """
    source = proposal["rows"]
    if not source or proposal.get("unresolvedRows"):
        return "manual", "原谱区间尚未可靠解析，需核对实际表格。"
    if len(song_cues) != len(source):
        return "contradiction", f"原谱有 {len(source)} 个区间，包内有 {len(song_cues)} 个动作时间点。"

    source_anchor = proposal["anchorSeconds"] or 0
    first_duration = source[1]["time"] - source_anchor
    anchor = song_cues[1]["time"] - first_duration
    if anchor <= -first_duration:
        return "contradiction", f"动作时间线的共同偏移 {anchor:.2f} 秒超出首区间。"
    if observed_anchor_seconds is not None and abs(anchor - observed_anchor_seconds) > CUE_TOLERANCE_SECONDS:
        return "contradiction", "动作时间线的共同偏移与已核实的曲内起点不符。"

    for index, (expected, actual) in enumerate(zip(source, song_cues), 1):
        expected_action = normalized_interval_text(expected["action"])
        actual_action = normalized_interval_text(actual["action"])
        if (actual["page"] != expected["page"] or not
                (actual_action == expected_action or actual_action.startswith(expected_action + " "))):
            return "contradiction", f"第 {index} 个区间的动作或来源页与原谱不符。"
        retained = normalized_interval_text(actual["action"] + "\n" + actual.get("coaching", ""))
        if expected.get("coaching") and normalized_interval_text(expected["coaching"]) not in retained:
            return "contradiction", f"第 {index} 个区间漏了原谱的组内动作或进阶说明。"
        relative = expected["time"] - source_anchor if index > 1 else 0
        expected_time = max(0, relative + anchor)
        if (not 0 <= actual["time"] < proposal["trackDuration"]
                or abs(actual["time"] - expected_time) > CUE_TOLERANCE_SECONDS):
            return "contradiction", f"第 {index} 个区间在曲内应为 {expected_time:.2f} 秒，包内为 {actual['time']:.2f} 秒。"
    return "matched", None
