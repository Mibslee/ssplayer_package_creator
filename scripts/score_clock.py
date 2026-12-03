"""Map a printed score to its exact recording, retaining printed time for verification."""
import math
import subprocess

import numpy as np


def check(condition, message):
    if not condition:
        raise ValueError(message)


def finite(value):
    return type(value) in (int, float) and math.isfinite(value)


def validate_clock(song):
    clock = song.get("scoreClock")
    if clock is None:
        return
    check(isinstance(clock, dict), "Invalid scoreClock")
    shift = clock.get("offsetSeconds")
    check(finite(shift) and 0 < shift <= 30, "Expected a measured positive recording lead-in of at most 30 seconds")
    basis = clock.get("basis")
    if basis == "videoObservations":
        check((song.get("chapter") or {}).get("evidence") == "audioMatched", "Align this recording to the video first")
    else:
        check(basis == "matchingRecording" and isinstance(clock.get("referenceSection"), str)
              and isinstance(clock.get("referenceVariant"), str), "Identify the independently verified reference recording")
    span = song["duration"] - shift
    ending = clock.get("groupedEnding")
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
        check(0 <= score <= span and 0 <= music < song["duration"] and abs(music - score - shift) <= 0.5,
              "The observations do not support a uniform offset within half a second")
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


def verify_recordings(songs, paths):
    by_slot = {(s["section"], s["variant"]): (s, path) for s, path in zip(songs, paths, strict=True)}
    for song, audio in zip(songs, paths, strict=True):
        if not (clock := song.get("scoreClock")):
            continue
        validate_clock(song)
        shift = clock["offsetSeconds"]
        onset = first_sound(audio, shift + 1)
        check(onset is not None and abs(onset - shift) <= 0.25, f"{song['section']}: leading audio contradicts scoreClock")
        if clock["basis"] != "matchingRecording":
            continue
        item = by_slot.get((clock["referenceSection"], clock["referenceVariant"]))
        check(item is not None, "Missing score clock reference recording")
        reference, reference_path = item
        ref_clock = reference.get("scoreClock") or {}
        check(ref_clock.get("basis") == "videoObservations" and ref_clock.get("offsetSeconds") == shift,
              "The reference recording must have its own independent clock observations")
        for point in clock["observations"]:
            at = point["musicSecond"]
            check(recording_match(audio, reference_path, at, at) >= 0.75, "Shared score timing contradicts the recording")
        if ending := clock.get("groupedEnding"):
            start = ending["printedTimes"][0] + shift
            end = song["duration"] - 6
            for at in (start + 1, (start + end) / 2, end):
                target = at + ending["referenceDeltaSeconds"]
                check(0 <= target <= reference["duration"] - 2
                      and recording_match(audio, reference_path, at, target) >= 0.5
                      and recording_match(audio, reference_path, at, at) < 0.4,
                      "The alternate recording does not support the declared final edit")


def recording_rows(rows, clock):
    """Review rows use printed seconds. Package rows are ready for every App to play."""
    if not clock:
        return rows
    result = [dict(row) for row in rows]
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
        if tail[0].get("musicPhraseCounts"):
            group["musicPhraseCounts"] = tail[0]["musicPhraseCounts"]
        result = [r for r in result if r["time"] < first] + [group]
    for row in result:
        row["time"] = round(row["time"] + clock["offsetSeconds"], 6)
    return result
