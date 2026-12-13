"""Map a printed score to its exact recording, retaining printed time for verification."""
import math
import subprocess

import numpy as np

from media_analysis import decoded_window
from rehearsal_alignment import AlignmentError, best_alignment_peak, normalized_waveform_correlation


def check(condition, message):
    if not condition:
        raise ValueError(message)


def finite(value):
    return type(value) in (int, float) and math.isfinite(value)


def recording_time(second, clock):
    return second * clock.get("timeScale", 1) + clock.get("offsetSeconds", 0)


def timing_evidence(song):
    """Scaled score clocks are production evidence. The App consumes final cue seconds."""
    return song.get("sourceScoreClock") or song.get("scoreClock")


def reference_pair(clock, pairs):
    """Two recordings can share section and variant while their catalog IDs differ."""
    matches = [(song, value) for song, value in pairs
               if song["section"] == clock["referenceSection"] and song["variant"] == clock["referenceVariant"]
               and ("referenceCatalogTrackID" not in clock
                    or song.get("catalogTrackID") == clock["referenceCatalogTrackID"])]
    check(len(matches) <= 1, "Multiple clock references. Confirm referenceCatalogTrackID from the source recording.")
    return matches[0] if matches else None


def validate_clock(song):
    if "sourceScoreClock" in song:
        source = song["sourceScoreClock"]
        check("scoreClock" not in song and isinstance(source, dict)
              and source.get("basis") == "tempoMatchedRecording", "Invalid independent sourceScoreClock")
    clock = timing_evidence(song)
    if clock is None:
        return
    check(isinstance(clock, dict), "Invalid scoreClock")
    shift = clock.get("offsetSeconds")
    basis = clock.get("basis")
    scaled = basis == "tempoMatchedRecording"
    scale = clock.get("timeScale", 1)
    if scaled:
        check(finite(shift) and finite(scale) and scale > 0 and scale != 1,
              "A tempo-matched score requires a measured offset and a different positive time scale")
        check(not (clock.get("groupedEnding") or clock.get("mappedEnding")),
              "A single tempo mapping cannot be used for a score with a separate ending edit")
    else:
        check(finite(shift) and 0 < shift <= 30 and "timeScale" not in clock,
              "Expected a measured positive recording lead-in of at most 30 seconds")
    if basis == "videoObservations":
        check((song.get("chapter") or {}).get("evidence") == "audioMatched", "Align this recording to the video first")
    else:
        check(basis in ("matchingRecording", "tempoMatchedRecording") and isinstance(clock.get("referenceSection"), str)
              and isinstance(clock.get("referenceVariant"), str), "Identify the independently verified reference recording")
    span = (song["duration"] - shift) / scale
    ending = clock.get("groupedEnding")
    mapped = clock.get("mappedEnding")
    if mapped is not None:
        check(ending is None and basis == "matchingRecording" and song["variant"] != clock["referenceVariant"]
              and isinstance(mapped, dict), "Map an ending only between independently matched recordings")
        check(mapped.get("mode") in (None, "musicOnly"), "Unsupported mapped score columns")
        target = mapped.get("targetScoreSecond")
        points = mapped.get("referenceScoreSeconds")
        delta = mapped.get("referenceDeltaSeconds")
        check(finite(target) and 0 < target < span and type(mapped.get("referenceBlock")) is int
              and mapped["referenceBlock"] > 0 and isinstance(points, list) and 2 <= len(points) <= 64
              and all(finite(p) and p >= 0 for p in points) and points == sorted(set(points))
              and points[0] > target and target + points[-1] - points[0] < span
              and finite(delta) and abs(delta - (points[0] - target)) <= 1,
              "The mapped final block must have ordered source clocks and a verified audio splice")
        span = target
    if ending is not None:
        check(basis == "matchingRecording" and song["variant"] != clock["referenceVariant"]
              and isinstance(ending, dict), "Group a final block only on a verified alternate edit")
        times = ending.get("printedTimes")
        check(isinstance(times, list) and 2 <= len(times) <= 64 and all(finite(t) for t in times)
              and times == sorted(set(times)) and 0 < times[0] < span and type(ending.get("page")) is int
              and ending["page"] > 0 and finite(ending.get("referenceDeltaSeconds"))
              and abs(ending["referenceDeltaSeconds"]) > 2, "Identify the source order, physical page and audio splice")
        span = times[0]
    anchors = clock.get("observations")
    check(isinstance(anchors, list) and 3 <= len(anchors) <= 16, "Observe the score and recording early, midway and late")
    times = []
    for point in anchors:
        check(isinstance(point, dict) and finite(point.get("scoreSecond")) and finite(point.get("musicSecond")),
              "Invalid score clock observation")
        score, music = point["scoreSecond"], point["musicSecond"]
        expected = recording_time(score, clock)
        check(0 <= score <= span and 0 <= music < song["duration"]
              and 0 <= expected <= song["duration"] and abs(music - expected) <= 0.5,
              "The observations do not support the declared score clock within half a second")
        times.append(score)
    check(times == sorted(set(times)) and times[0] <= 0.28 * span and times[-1] >= 0.70 * span
          and any(0.28 * span < t < 0.70 * span for t in times),
          "Spread clock observations across the usable recording")


def audio_samples(path, start, duration):
    data = subprocess.run(["ffmpeg", "-v", "error", "-ss", str(start), "-i", str(path), "-t", str(duration),
                           "-vn", "-ac", "1", "-ar", "16000", "-f", "f32le", "-"],
                          check=True, capture_output=True).stdout
    return np.frombuffer(data, dtype="<f4")


def first_sound(path, horizon):
    samples = audio_samples(path, 0, horizon)
    frames = samples[:len(samples) // 160 * 160].reshape(-1, 160).astype(float)
    audible = np.flatnonzero(np.mean(frames ** 2, axis=1) > 1e-6)
    return float(audible[0]) / 100 if len(audible) else None


def lead_in_review(path, rows):
    if not rows:
        return None
    onset = first_sound(path, 10)
    if onset is None or onset < 2:
        return None
    return {"firstSoundSecond": onset, "firstPrintedSecond": rows[0]["time"],
            "check": "Compare opening, middle and late printed actions with this recording. Leading silence alone does not set the offset."}


def recording_match(path, reference, start, reference_start):
    a, b = audio_samples(path, start, 2), audio_samples(reference, reference_start, 2)
    if len(a) != 32000 or len(b) != len(a):
        return 0
    a, b = a.astype(float) - a.mean(), b.astype(float) - b.mean()
    energy = np.linalg.norm(a) * np.linalg.norm(b)
    return abs(float(np.dot(a, b)) / energy) if energy else 0


def tempo_recording_match(path, reference, start, reference_start, scale):
    """Compare a short phrase after aligning the two recording rates."""
    margin = min(.14, start)
    rate = 4000
    duration = min(2, 2 / scale)
    for band in ((80, 450), (170, 1650), (700, 1700)):
        original = decoded_window(reference, reference_start, duration, band=band)
        sample = decoded_window(path, start - margin, duration * scale + margin + .14, band=band)
        if len(original) < rate or not len(sample):
            continue
        index = np.arange(round(len(original) * scale)) / scale
        warped = np.interp(index, np.arange(len(original)), original)
        try:
            scores = normalized_waveform_correlation(sample, warped)
        except AlignmentError:
            continue
        peak = best_alignment_peak(scores, exclusion_frames=320)
        if peak.score >= .16 and abs(peak.offset_frames / rate - margin) <= .1:
            return True
    return False


def verify_recordings(songs, paths):
    pairs = list(zip(songs, paths, strict=True))
    for song, audio in pairs:
        if not (clock := timing_evidence(song)):
            continue
        validate_clock(song)
        if clock["basis"] == "tempoMatchedRecording":
            item = reference_pair(clock, pairs)
            check(item is not None and item[0] is not song, "Missing independent tempo reference recording")
            reference, reference_path = item
            reference_clock = timing_evidence(reference) or {}
            check(not reference_clock or reference_clock.get("basis") == "videoObservations",
                  "Tempo matching needs a reference on its original or independently measured score clock")
            for point in clock["observations"]:
                score_second = point["scoreSecond"]
                source_time = recording_time(score_second, reference_clock)
                check(0 <= source_time <= reference["duration"] - 2 and tempo_recording_match(
                    audio, reference_path, recording_time(score_second, clock), source_time, clock["timeScale"]),
                    f"{song['section']}: the tempo map does not match the recording at {score_second:g}s")
            continue
        shift = clock["offsetSeconds"]
        onset = first_sound(audio, shift + 1)
        check(onset is not None and abs(onset - shift) <= 0.25, f"{song['section']}: leading audio contradicts scoreClock")
        if clock["basis"] != "matchingRecording":
            continue
        item = reference_pair(clock, pairs)
        check(item is not None, "Missing score clock reference recording")
        reference, reference_path = item
        ref_clock = timing_evidence(reference) or {}
        check(ref_clock.get("basis") == "videoObservations" and ref_clock.get("offsetSeconds") == shift,
              "The reference recording must have its own independent clock observations")
        for point in clock["observations"]:
            at = point["musicSecond"]
            check(recording_match(audio, reference_path, at, at) >= 0.75, "Shared score timing contradicts the recording")
        mapped = clock.get("mappedEnding")
        if ending := mapped or clock.get("groupedEnding"):
            start = (mapped["targetScoreSecond"] if mapped else ending["printedTimes"][0]) + shift
            end = song["duration"] - 6
            probes = ((start,) + tuple(start + time - mapped["referenceScoreSeconds"][0]
                                      for time in mapped["referenceScoreSeconds"][1:])) if mapped else (
                                          start + 1, (start + end) / 2, end)
            for at in probes:
                target = at + ending["referenceDeltaSeconds"]
                check(0 <= target <= reference["duration"] - 2
                      and recording_match(audio, reference_path, at, target) >= 0.5
                      and recording_match(audio, reference_path, at, at) < 0.4,
                      "The alternate recording does not support the declared final edit")


def recording_rows(rows, clock, *, reference_rows=None):
    """Review rows use printed seconds. Package rows are ready for every App to play."""
    if not clock:
        return rows
    result = [dict(row) for row in rows]
    if mapped := clock.get("mappedEnding"):
        target = mapped["targetScoreSecond"]
        old_tail = [row for row in result if row["time"] >= target]
        check(old_tail and old_tail[0]["time"] == target and old_tail[0].get("block")
              and not any(row.get("block") for row in old_tail[1:]),
              "The target must begin at the printed end block")
        clocks = mapped["referenceScoreSeconds"]
        tail = [dict(row) for row in (reference_rows or ()) if row["time"] >= clocks[0]]
        check([row["time"] for row in tail] == clocks and tail[0].get("block") == mapped["referenceBlock"]
              and not any(row.get("block") for row in tail[1:]),
              "The substitute must use the complete verified reference end block")
        tail[0]["block"] = old_tail[0]["block"]
        if mapped.get("mode") != "musicOnly":
            tail[0].pop("blockTitle", None)
            if title := old_tail[0].get("blockTitle"):
                tail[0]["blockTitle"] = title
        for row in tail:
            row["time"] += target - clocks[0]
        if mapped.get("mode") == "musicOnly":
            music_fields = ("music", "musicPhraseCounts")
            ending_by_time = {row["time"]: {k: v for k, v in row.items() if k not in music_fields}
                              for row in old_tail}
            for row in tail:
                mark = {k: row[k] for k in music_fields if row.get(k)}
                if mark:
                    cue = ending_by_time.setdefault(row["time"], dict(time=row["time"], page=row["page"],
                                                                       action="MUSIC CUE"))
                    cue.update(mark)
            tail = [ending_by_time[time] for time in sorted(ending_by_time)]
        result = [row for row in result if row["time"] < target] + tail
    if ending := clock.get("groupedEnding"):
        first = ending["printedTimes"][0]
        tail = [r for r in result if r["time"] >= first]
        check([r["time"] for r in tail] == ending["printedTimes"] and tail[0].get("block")
              and all(r["page"] == ending["page"] for r in tail)
              and not any(r.get("block") for r in tail[1:]), "The grouped ending must cover exactly one complete final score block")
        # Keep the printed action, CTS and REPS together inside each item. There
        # is one playable anchor in this edit. The steps have no individual time.
        parts = []
        for row in tail:
            detail = [row["action"]]
            for label, field in (("CTS", "counts"), ("REPS", "repetitions")):
                if value := row.get(field):
                    detail.append(label + " " + " / ".join(value.splitlines()))
            if note := row.get("coaching"):
                detail.append(note)
            parts.append("\n".join(detail))
        group = dict(time=first, page=ending["page"], block=tail[0]["block"],
                     action="\n\n".join(parts), music=tail[0].get("music") or "",
                     coaching="Express edit · Follow the printed Block sequence. Individual movement times are unconfirmed.")
        if title := tail[0].get("blockTitle"):
            group["blockTitle"] = title
        if tail[0].get("musicPhraseCounts"):
            group["musicPhraseCounts"] = tail[0]["musicPhraseCounts"]
        result = [r for r in result if r["time"] < first] + [group]
    for row in result:
        row["time"] = round(recording_time(row["time"], clock), 6)
    return result
