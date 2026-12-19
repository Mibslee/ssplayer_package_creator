"""Reconcile isolated OCR timing mistakes without relaxing recording or score integrity checks."""

import math
import re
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


def checked_observation_text(value):
    return isinstance(value, str) and bool(value.strip()) and len(value.encode("utf-8")) <= 2048


def packet_digest(path):
    from media_analysis import audio_packet_hash

    result = audio_packet_hash(path).rsplit(b"=", 1)[-1].decode("ascii")
    if not re.fullmatch(r"[a-f0-9]{64}", result):
        raise ValueError("Unable to determine the selected recording's audio packet digest.")
    return result


def reviewed_timeline_pages(song, pdf):
    """Verify a page-local visual reading against the actual delivered action rows.

    The observations are independently read from the original page and media.
    They use the selected recording clock and travel with the package, so a
    future parser need not reproduce the same reading to inspect the result.
    """
    review = song.get("sourceTimelineReview")
    if review is None:
        return set()
    from music_phrases import split_legacy_music
    label = song["section"]
    asset = (pdf or {}).get("asset") or (pdf or {}).get("source") or {}
    if (not isinstance(review, dict) or not pdf or asset.get("sha256") is None
            or review.get("pdfSHA256") != asset["sha256"]
            or not isinstance(review.get("audioPacketSHA256"), str)
            or not re.fullmatch(r"[a-f0-9]{64}", review["audioPacketSHA256"])
            or not isinstance(review.get("pages"), list) or not review["pages"]):
        raise ValueError(f"{label} · 原谱研判需绑定当前 PDF、独立录音及实际物理页。")
    fields = ("time", "action", "counts", "repetitions", "musicPhraseCounts", "actionRows",
              "block", "blockTitle", "repeatsBlock", "cycling", "level")
    pages = set()
    for observation in review["pages"]:
        page = observation.get("page") if isinstance(observation, dict) else None
        if (type(page) is not int or not 1 <= page <= pdf["pageCount"] or page in pages
                or not checked_observation_text(observation.get("sourceReading"))
                or not checked_observation_text(observation.get("recordingBasis"))
                or not isinstance(observation.get("rows"), list)):
            raise ValueError(f"{label} · 每个研判页需写实际可见内容、录音依据及完整该页动作观察。")
        pages.add(page)
        expected = observation["rows"]
        actual = [cue for cue in song.get("cues") or () if cue["page"] == page]
        if len(expected) != len(actual):
            raise ValueError(f"{label} · 原谱第 {page} 页研判动作与交付行数不一致。")
        for observed, delivered in zip(expected, actual):
            if (not isinstance(observed, dict) or not isinstance(observed.get("action"), str)
                    or not observed["action"].strip() or observed.get("page", page) != page
                    or type(observed.get("time")) not in (int, float)
                    or not math.isfinite(observed["time"]) or abs(observed["time"] - delivered["time"]) > 0.001
                    or any(observed.get(field) != delivered.get(field) for field in fields if field != "time")
                    or ("music" in observed and split_legacy_music(observed) != split_legacy_music(delivered))
                    or ("coaching" in observed and observed["coaching"] != delivered.get("coaching")
                        and (not isinstance(observed["coaching"], str)
                             or observed["coaching"] not in (delivered.get("coaching") or "")))):
                raise ValueError(f"{label} · 原谱第 {page} 页研判与实际交付动作、计数或组次不一致。")
    return pages


def verify_timeline_recording(song, path):
    if review := song.get("sourceTimelineReview"):
        if packet_digest(path) != review["audioPacketSHA256"]:
            raise ValueError(f"{song['section']} · 原谱研判对应另一份录音，请重新核时。")


def reviewed_untimed(song):
    """Only an actual reading of this recording's opening score can attest no timed rows."""
    return (not song.get("cues") and any(page["page"] == song.get("pdfPage")
            for page in (song.get("sourceTimelineReview") or {}).get("pages", ())))


def reviewed_function_finding(song, finding):
    """Distinguish a parser's unlike reading from the actual source evidence."""
    status, detail = finding
    evidence = song.get("sectionFunctionReview") or {}
    if status == "manual" and evidence:
        return "sourceReviewed", None
    if status == "contradiction" and checked_observation_text(evidence.get("parserDisagreement")):
        # A contradictory heading needs a separate, media-bound reading of the
        # very same physical page; an approval flag alone cannot resolve it.
        for page in (song.get("sourceTimelineReview") or {}).get("pages", ()):
            heading = normalized(evidence.get("observedHeading", ""))
            if page["page"] == evidence.get("page") and heading and heading in normalized(page["sourceReading"]):
                return "sourceReviewed", None
    return status, detail


def unreviewed_rows(song, rows):
    reviewed = {page["page"] for page in (song.get("sourceTimelineReview") or {}).get("pages", ())}
    return [row for row in rows if row["page"] not in reviewed]


def format_slot_binding(slot):
    return (slot.get("sectionNumbers"), slot.get("sectionCodes"), slot.get("selectionMode", "single"),
            slot.get("isOptional", False), slot.get("variantPreference", "any"),
            slot.get("enforcesVariant", False), slot.get("requiredDurationMinutes"),
            slot.get("printedSectionNumber"))


def check_format_reading(template, pdf):
    """A visual format reading can resolve a parser's missing or mistaken table."""
    review = template.get("sourceFormatReview")
    if review is None:
        return
    name = template["name"]
    asset = (pdf or {}).get("asset") or (pdf or {}).get("source") or {}
    if (not isinstance(review, dict) or asset.get("sha256") is None
            or review.get("pdfSHA256") != asset["sha256"]
            or not isinstance(review.get("pages"), list) or template["page"] not in review["pages"]
            or not all(type(page) is int and 1 <= page <= pdf["pageCount"] for page in review["pages"])
            or not checked_observation_text(review.get("sourceReading"))
            or review.get("minutes") != template["minutes"]
            or review.get("selectionScope") != template.get("selectionScope")
            or not isinstance(review.get("slots"), list) or len(review["slots"]) != len(template["slots"])
            or not isinstance(review.get("candidateKeys", []), list)
            or not all(isinstance(key, str) and key for key in review.get("candidateKeys", []))):
        raise ValueError(f"{name} · 课型研判须绑定原谱物理页、可见规则、课时及逐槽录音映射。")
    for observed, slot in zip(review["slots"], template["slots"]):
        if (not isinstance(observed, dict) or not checked_observation_text(observed.get("printed"))
                or not isinstance(observed.get("selection"), dict)
                or format_slot_binding(observed["selection"]) != format_slot_binding(slot)):
            raise ValueError(f"{name} · 原谱选曲观察与交付课表不一致。")


def checked_format_decisions(decisions, pdf):
    """Account for source layouts that are not class templates or cannot be represented."""
    if decisions is None:
        return {}
    asset = (pdf or {}).get("asset") or (pdf or {}).get("source") or {}
    if not isinstance(decisions, list) or not pdf or not asset.get("sha256"):
        raise ValueError("课型取舍须绑定实际原谱。")
    choices = {}
    for item in decisions:
        if (not isinstance(item, dict) or item.get("pdfSHA256") != asset["sha256"]
                or not isinstance(item.get("key"), str) or not item["key"] or item["key"] in choices
                or type(item.get("page")) is not int or not 1 <= item["page"] <= pdf["pageCount"]
                or item.get("disposition") not in {"pdfOnly", "notClassFormat"}
                or not checked_observation_text(item.get("sourceReading"))
                or not checked_observation_text(item.get("basis"))):
            raise ValueError("课型取舍需对应原谱候选、物理页、实际阅读与使用体验依据。")
        choices[item["key"]] = item
    return choices

def valid_chapter_review(song, video):
    """Chapter-level review must name real score actions observed across the clip."""
    observations = song.get("sourceChapterReview")
    chapter = song.get("chapter") or {}
    if not video or chapter.get("evidence") != "visuallyConfirmed":
        return False
    if not isinstance(observations, list) or not 3 <= len(observations) <= 12:
        return False
    all_actions = {action.strip() for row in song.get("cues") or [] for action in row["action"].splitlines()
                   if action.strip()}
    actions = all_actions - {"准备", "休息／换动作", "组间休息", "结束"} or all_actions
    start, end = chapter.get("start"), chapter.get("end")
    if (type(start) not in (int, float) or type(end) not in (int, float)
            or not 0 <= start < end):
        return False
    prior = start
    observed_actions, thirds = set(), set()
    for point in observations:
        if not isinstance(point, dict) or set(point) != {"videoSecond", "action"}:
            return False
        second, action = point["videoSecond"], point["action"]
        if (type(second) not in (int, float) or not prior < second < end
                or not isinstance(action, str) or action not in actions):
            return False
        prior = second
        observed_actions.add(action)
        thirds.add(min(2, int((second - start) * 3 / (end - start))))
    return bool(actions) and len(observed_actions) >= min(2, len(actions)) and thirds == {0, 1, 2}
