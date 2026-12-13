"""Expose audio evidence around an approximate chapter. Never authorize an edit or a seek."""

import math
import statistics

from media_analysis import alignment_module, decoded_window, probe


def summarize(points, span):
    """A second band at the same instant is not another independent observation."""
    by_time = {}
    for point in points:
        if point["correlation"] >= 0.06 and point["gap"] >= 0.02:
            by_time.setdefault(point["trackTime"], []).append(point)
    groups = []
    for t, options in sorted(by_time.items()):
        for point in options:
            bucket = next((g for g in groups if abs(g[0] - point["delta"]) <= .025), None)
            if bucket is None:
                bucket = (point["delta"], {})
                groups.append(bucket)
            current = bucket[1].get(t)
            if not current or point["gap"] > current["gap"]:
                bucket[1][t] = point
    ranked = sorted((g[1] for g in groups), key=len, reverse=True)
    alternatives = []
    for bucket in ranked[:5]:
        delta = statistics.median(p["delta"] for p in bucket.values())
        alternatives.append({"delta": round(delta, 5), "distinctWindows": len(bucket),
                             "first": min(bucket), "last": max(bucket)})
    # A description for the reader, not an approval threshold. Retain conflicting peaks.
    kind = "inconclusive"
    if ranked and len(ranked[0]) >= 3:
        main = ranked[0]
        thirds = {min(2, int(t / span * 3)) for t in main}
        collisions = [t for t, options in by_time.items()
                      if t not in main and any(p["correlation"] >= .25 and p["gap"] >= .07 for p in options)]
        if collisions or (len(ranked) > 1 and len(ranked[1]) >= len(main) / 2):
            kind = "competingOffsets"
        elif thirds != {0, 1, 2}:
            kind = "localized"
        else:
            kind = "possibleOffset"
    return {"pattern": kind, "hypotheses": alternatives, "observedWindows": len(by_time)}


def windows(alignment, a, b, base, margin, stop, band):
    rate = 4000
    for pos in range(0, math.floor(stop * rate) - 15999, 16000):
        small = a[pos:pos + 16000]
        large = b[pos:pos + 16000 + round((margin + 6) * rate)]
        if len(small) != 16000 or len(large) <= len(small):
            continue
        try:
            scores = alignment.normalized_waveform_correlation(large, small)
            peak = alignment.best_alignment_peak(scores, exclusion_frames=580)
        except alignment.AlignmentError:
            continue
        delta = peak.offset_frames / rate - margin
        if all(math.isfinite(x) for x in (delta, peak.score, peak.score_gap or 0)):
            yield {"trackTime": round(base + pos / rate + 2, 4), "delta": round(delta, 5),
                   "correlation": round(peak.score, 4), "gap": round(peak.score_gap or 0, 4),
                   "band": band}


def investigate(audio, video, duration, chapter, stream=0):
    start = chapter["start"]
    span = min(duration, chapter["end"] - start)
    if not 0 <= start < chapter["end"] <= 43200 or not 0 < span <= 43200:
        raise ValueError("Check the video chapter and recording bounds.")
    _, va = probe(video, "video")
    _, aa = probe(audio, "audio")
    tracks = [s for s in va["streams"] if s["codec_type"] == "audio"]
    if not 0 <= stream < len(tracks):
        raise ValueError("No such audio stream in this video.")
    recording = next(s for s in aa["streams"] if s["codec_type"] == "audio")
    bands = [("music", (100, 1800)), ("bass", (55, 330))]
    if recording.get("channels") == tracks[stream].get("channels") == 2:
        bands.append(("side", (60, 1790)))
    alignment = alignment_module()
    # Bound memory and work on long, continuous workouts. Keep beginning and end in view.
    chunks = math.ceil(span / 120)
    indexes = range(chunks) if chunks <= 12 else [round(i * (chunks - 1) / 11) for i in range(12)]
    points = []
    for i in indexes:
        base = i * 120
        length = min(span - base, 120)
        margin = min(start + base, 6.)
        for band, hz in bands:
            options = {"band": hz, "stereo_difference": band == "side"}
            a = decoded_window(audio, base, length, **options)
            b = decoded_window(video, start + base - margin, length + margin + 6,
                               audio_stream=stream, **options)
            points.extend(windows(alignment, a, b, base, margin, length, band))
    points.sort(key=lambda p: p["trackTime"])
    for p in points:
        p["videoTime"] = round(start + p["trackTime"] + p["delta"], 5)
    return {"chapterStart": start, "overlap": round(span, 5), "audioStream": stream,
            "sampledChunks": list(indexes), "totalChunks": chunks,
            "shorterVideo": chapter["end"] - start + .05 < duration,
            "observations": points, "approved": False, **summarize(points, span)}
