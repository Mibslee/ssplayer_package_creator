"""Local media analysis for the SSplayer routine-package authoring tool."""

from __future__ import annotations

import hashlib
import importlib.util
from bisect import bisect_left
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass, replace
from functools import lru_cache
from itertools import combinations, product
import json
import math
import os
import re
import subprocess
import sys
import tempfile
import unicodedata
from pathlib import Path

from app_catalog import verified_collision
from bodypump import (block_boundaries, expand_blocks, heavy_action_paragraphs, heavy_weight_selection, legacy_set_rows,
                      mirror, phrase_size, phrase_words)
from music_phrases import phrase_column
from rpm_score import read_rpm_rows
from sprint_score import read_sprint_rows
from score_evidence import (ScorePageReader, header_labels, normalized_label, numbered_ocr_heading,
                            positioned_text_page, row_lines)


SAMPLE_POSITIONS = ((0.14, "前段"), (0.48, "中段"), (0.80, "尾段"))

STRUCTURAL_REPEAT = re.compile(
    r"\b(?:REPEAT|RPT)\s+(?:(?:THE\s+|LUNGE\s+)?(?:BLOCKS?|SEQUENCES?|COMBOS?|SECTIONS?|PARTS?|SETS?)\s+"
    r"(?:\d+|[A-Z][0-9¹²³⁴⁵⁶⁷⁸⁹⁰]*)(?!\w)|[A-Z][0-9]*\s*(?:[-–—&+]|AND|TO)\s*[A-Z][0-9]*\b)"
    r"|^(?:(?:REPEAT|RPT)\s+)?SEQ\s*UENCES?\s+[A-Z][0-9]{0,2}(?=\s*(?:,|AND\b))"
    r"|(?:重复|重做)\s*(?:第\s*)?(?:段落|部分|组合|区块|小节|段)\s*[A-Z0-9一二三四五六七八九十]",
    re.IGNORECASE | re.MULTILINE,
)
REPEAT_REFERENCE_LABEL = re.compile(
    r"^\s*Block\s+\d+\s*[·:–—-]\s*variation of block\s+\d+[.!]?[^\S\n]*(?:\n|$)", re.I)


def unresolved_repeat_times(rows):
    """Identify structural shorthand that cannot be a finished cue row."""
    unresolved = []
    for index, row in enumerate(rows):
        action = row.get("action") or ""
        if STRUCTURAL_REPEAT.search(action) or REPEAT_REFERENCE_LABEL.match(action):
            unresolved.append(row["time"])
            continue
        repeats = list(STRUCTURAL_REPEAT.finditer(row.get("coaching") or ""))
        if not repeats:
            continue
        # In an interval score the recovery can explicitly announce the next
        # set. Its following body already has independent timed action rows.
        # This is distinct from an unexpanded repeat standing in for a block.
        next_row = rows[index + 1] if index + 1 < len(rows) else {}
        heading = " ".join((next_row.get("blockTitle") or "").casefold().split())
        if (action.strip().casefold() in {"recovery", "rest"}
                and next_row.get("block") is not None
                and next_row.get("time", -1) > row["time"]
                and next_row.get("action")
                and all(" ".join(match.group().casefold().split()) == heading for match in repeats)):
            continue
        unresolved.append(row["time"])
    return unresolved


def rpm_repeat_parameter_rows(source_rows, authored_rows):
    """Find literal prior rows for an explicitly printed, fully aligned repeat."""
    block_starts = {}
    repeats = {}

    def text(row, field):
        return " ".join((row.get(field) or "").casefold().split())

    def phrase(row):
        # A repeated verse may advance from V2 to V3 with the same cue.
        return re.sub(r"^([a-z]+)\d+(?=\s*/)", r"\1", text(row, "music"))

    for index, marker in enumerate(source_rows):
        if (block := marker.get("block")) is not None:
            block_starts.setdefault(block, []).append(index)
        directive = re.fullmatch(r"repeat block ([1-9]\d*)", text(marker, "action"))
        if not directive or not text(marker, "counts") or not text(marker, "music"):
            continue
        starts = block_starts.get(int(directive[1]), ())
        if len(starts) != 1 or starts[0] >= index:
            continue
        start = starts[0]
        end = next((i for i in range(start + 1, index) if source_rows[i].get("block") is not None), index)
        end_time = source_rows[index + 1]["time"] if index + 1 < len(source_rows) else math.inf
        target = [row for row in authored_rows if marker["time"] <= row["time"] < end_time]
        if not target or target[0]["time"] != marker["time"] or text(target[0], "music") != text(marker, "music"):
            continue

        # The score may restart from the middle of the source block. A unique
        # suffix has to explain every authored row, including its own clock.
        source = source_rows[end - len(target):end] if start + len(target) <= end else []
        if not source or text(source[0], "counts") != text(marker, "counts") or phrase(source[0]) != phrase(marker):
            continue
        offset = marker["time"] - source[0]["time"]
        if all(before["page"] == after["page"] == marker["page"]
               and text(before, "action") == text(after, "action")
               and text(before, "counts") == text(after, "counts")
               and phrase(before) == phrase(after)
               and abs(before["time"] + offset - after["time"]) < 1e-6
               for before, after in zip(source, target, strict=True)):
            repeats.update(((row["page"], row["time"]), original)
                           for original, row in zip(source, target, strict=True))
    return repeats


def rpm_parameter_rows(source_rows, authored_rows=()):
    """Use a physical row, or its proven source in a printed repeat."""
    result = {}

    def parameters(row):
        return {field: row[field] for field in ("cycling", "level") if row.get(field)}

    for row in source_rows:
        key = (row["page"], row["time"])
        params = parameters(row)
        if key in result and result[key] != params:
            result[key] = None
        else:
            result[key] = params
    for key, original in rpm_repeat_parameter_rows(source_rows, authored_rows).items():
        if key not in result or result[key] == {}:
            result[key] = result.get((original["page"], original["time"]))
    return result


def mismatched_rpm_parameters(source_rows, authored_rows):
    evidence = rpm_parameter_rows(source_rows, authored_rows)
    mismatches = []
    for row in authored_rows:
        claimed = {field: row[field] for field in ("cycling", "level") if row.get(field)}
        if claimed:
            match = evidence.get((row["page"], row["time"])) or {}
            if ("level" in claimed and claimed["level"] != match.get("level")
                    or any(value != (match.get("cycling") or {}).get(field)
                           for field, value in (claimed.get("cycling") or {}).items())):
                mismatches.append(row["time"])
    return mismatches


def rpm_preview_rows(source_rows, packaged_rows):
    """Apply verified source details to old cues in memory, preserving their clock and action."""
    evidence = rpm_parameter_rows(source_rows, packaged_rows)
    return [dict(evidence.get((row["page"], row["time"])) or {}, **row) for row in packaged_rows]


def run(*args):
    completed = subprocess.run(args, stdin=subprocess.DEVNULL, capture_output=True, check=False)
    if completed.returncode:
        reason = completed.stderr.decode(errors="replace").strip().splitlines()
        raise ValueError(f"{args[0]} failed: {reason[-1] if reason else completed.returncode}")
    return completed.stdout


def encode_with_progress(arguments, encoder, duration):
    print(f"视频编码 · {encoder}", file=sys.stderr, flush=True)
    command = [arguments[0], "-progress", "pipe:1", "-stats_period", "15", "-nostats", *arguments[1:]]
    with tempfile.TemporaryFile() as errors:
        with subprocess.Popen(command, stdin=subprocess.DEVNULL, stdout=subprocess.PIPE,
                              stderr=errors, text=True) as process:
            last_progress = 0
            try:
                for line in process.stdout:
                    key, _, value = line.strip().partition("=")
                    if key != "out_time_us" or not value.lstrip("-").isdigit():
                        continue
                    progress = min(100, int(int(value) / (duration * 10_000)))
                    if progress > last_progress:
                        print(f"视频已编码 {progress}%", file=sys.stderr, flush=True)
                        last_progress = progress
                status = process.wait()
            except BaseException:
                process.terminate()
                raise
        if status:
            errors.seek(0)
            details = errors.read().decode(errors="replace").strip().splitlines()
            reason = details[0] if details else str(status)
            raise ValueError(f"{encoder}: {reason}")


@lru_cache(maxsize=1)
def alignment_module():
    local = Path(__file__).with_name("rehearsal_alignment.py")
    parents = Path(__file__).resolve().parents
    source = parents[3] / "scripts" / "rehearsal_alignment.py" if len(parents) > 3 else local
    location = local if local.is_file() else source
    if not location.is_file():
        raise ValueError("Missing scripts/rehearsal_alignment.py. Download the complete public Skill folder.")
    spec = importlib.util.spec_from_file_location("rehearsal_alignment", location)
    module = importlib.util.module_from_spec(spec)
    sys.modules[spec.name] = module
    spec.loader.exec_module(module)
    return module


def probe(path, kind):
    result = json.loads(run("ffprobe", "-v", "error", "-show_streams", "-show_format", "-of", "json", str(path)))
    streams = [s for s in result.get("streams", []) if s["codec_type"] == kind
               and not s.get("disposition", {}).get("attached_pic")]
    if not streams:
        raise ValueError(f"{path.name} has no {kind} stream")
    duration = float(result["format"]["duration"])
    if not math.isfinite(duration) or not 0 < duration <= 43200:
        raise ValueError(f"{path.name} has an invalid duration")
    return duration, result


def audio_packet_hash(path):
    return run("ffmpeg", "-nostdin", "-v", "error", "-xerror", "-i", str(path), "-map", "0:a:0",
               "-c", "copy", "-f", "streamhash", "-hash", "sha256", "-").strip()


def measure(path):
    result = subprocess.run(
        ["ffmpeg", "-nostdin", "-hide_banner", "-nostats", "-v", "info", "-xerror",
         "-i", str(path), "-map", "0:a:0", "-af", "ebur128=peak=true:framelog=verbose", "-f", "null", "-"],
        stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.PIPE, check=True,
    )
    summary = result.stderr.decode(errors="replace").rsplit("Integrated loudness:", 1)[-1]
    match = re.search(r"\bI:\s+(\S+) LUFS.*?True peak:\s+Peak:\s+(\S+) dBFS", summary, re.S)
    if not match:
        raise ValueError(f"No R128 measurement for {path.name}")
    integrated, peak = float(match[1]), float(match[2])
    if not math.isfinite(integrated) or not math.isfinite(peak):
        raise ValueError(f"No measurable audio in {path.name}")
    return integrated, peak


def original_peak_notice(label, peak):
    if peak > 0:
        return (f"{label} 原始真峰值 {peak:+.1f} dBTP。已保留原音频。"
                "如需调整，请使用 App 的 Mix「歌单响度一致化」。")
    return None


def picture_stream(media):
    pictures = [stream for stream in media["streams"] if stream["codec_type"] == "video"
                and not stream.get("disposition", {}).get("attached_pic")]
    if len(pictures) == 1:
        return pictures[0]
    preferred = [stream for stream in pictures if stream.get("disposition", {}).get("default") == 1]
    if len(preferred) == 1:
        return preferred[0]
    raise ValueError("视频包含多个画面版本且未标记唯一默认轨，请先对比并选择可用的画面轨。")


def video_info(path):
    duration, media = probe(path, "video")
    picture = picture_stream(media)
    size = path.stat().st_size
    bit_rate = str(picture.get("bit_rate", ""))
    return {"codec": picture["codec_name"], "codecTag": picture.get("codec_tag_string"),
            "width": picture["width"], "height": picture["height"],
            "bytes": size, "duration": duration, "bitrateKbps": round(size * 8 / duration / 1000),
            "pictureBitrateKbps": round(int(bit_rate) / 1000) if bit_rate.isdecimal() else None,
            "subtitleTracks": sum(stream["codec_type"] == "subtitle" for stream in media["streams"]),
            "closedCaptions": picture.get("closed_captions") == 1}


def video_timestamps(path, picture_index):
    packets = run("ffprobe", "-v", "error", "-select_streams", str(picture_index), "-show_packets",
                  "-show_entries", "packet=pts_time,flags", "-of", "csv=p=0", str(path))
    timestamps = []
    for line in packets.splitlines():
        if not line.strip():
            continue
        pts, flags, *_ = line.split(b",")
        # Edit lists may retain decoder reference packets outside the displayed
        # interval. They are not presentation frames and an encoder can omit them.
        if b"D" not in flags:
            timestamps.append(float(pts))
    return sorted(timestamps)


def stream_hashes(path, stream):
    return run("ffmpeg", "-nostdin", "-v", "error", "-xerror", "-i", str(path), "-map", f"0:{stream}",
               "-c", "copy", "-f", "streamhash", "-hash", "sha256", "-").strip()


def timed_text_packets(path, ordinal):
    """MP4 remuxing may add empty samples where displayed subtitles end."""
    packets = json.loads(run("ffprobe", "-v", "error", "-select_streams", f"s:{ordinal}",
                             "-show_packets", "-show_entries", "packet=pts_time,duration_time,data_hash",
                             "-show_data_hash", "sha256", "-of", "json", str(path))).get("packets", [])
    empty = "SHA256:" + hashlib.sha256(b"\0\0").hexdigest()
    return [packet for packet in packets if packet.get("data_hash") != empty]


def same_subtitle_display(source, destination, streams):
    for ordinal, stream in enumerate(streams):
        if stream["codec_name"] != "mov_text":
            return False
        if timed_text_packets(source, ordinal) != timed_text_packets(destination, ordinal):
            return False
        command = ("ffmpeg", "-nostdin", "-v", "error")
        output = ("-map", f"0:s:{ordinal}", "-f", "srt", "-")
        if run(*command, "-i", str(source), *output) != run(*command, "-i", str(destination), *output):
            return False
    return True


def video_quality_window(source, encoded, source_start, encoded_start, length, width, height,
                         source_index, encoded_index):
    normalize = "format=yuv420p,settb=AVTB,setpts=PTS-STARTPTS"
    graph = (f"[0:{source_index}]scale={width}:{height},{normalize}[reference];"
             f"[1:{encoded_index}]{normalize}[test];"
             "[reference][test]ssim=stats_file=-:shortest=1[comparison]")
    source_window = ("-ss", f"{source_start:.6f}", "-t", f"{length:.6f}")
    encoded_window = ("-ss", f"{encoded_start:.6f}", "-t", f"{length:.6f}")
    result = run("ffmpeg", "-nostdin", "-v", "error", *source_window, "-i", str(source),
                 *encoded_window, "-i", str(encoded), "-filter_complex_threads", "2",
                 "-filter_complex", graph, "-map", "[comparison]", "-an", "-f", "null", "-")
    frames = [float(value) for value in re.findall(rb"\bAll:(-?\d+(?:\.\d+)?)", result)]
    if not frames:
        raise ValueError("No comparable frames in a video quality sample.")
    return sum(frames) / len(frames)


def video_quality_samples(source, encoded, duration, width, height):
    length = min(2.0, duration / 3)
    source_media = probe(source, "video")[1]
    encoded_media = probe(encoded, "video")[1]
    before = picture_stream(source_media)["index"]
    after = picture_stream(encoded_media)["index"]
    source_clock = video_timestamps(source, before)
    encoded_clock = video_timestamps(encoded, after)
    if not source_clock or len(source_clock) != len(encoded_clock):
        raise ValueError("Cannot compare picture quality without matching presentation frames.")
    source_zero = float(source_media["format"].get("start_time", 0))
    encoded_zero = float(encoded_media["format"].get("start_time", 0))
    scores = []
    for position in (0.12, 0.50, 0.84):
        start = (duration - length) * position
        frame = min(bisect_left(source_clock, start + source_zero), len(source_clock) - 1)
        # Seek to the same existing frame in both streams. Seeking to an
        # arbitrary fraction of a second can round differently with different
        # MP4 timescales and compare two adjacent poses during fast movement.
        scores.append(video_quality_window(source, encoded, source_clock[frame] - source_zero,
                                           encoded_clock[frame] - encoded_zero, length,
                                           width, height, before, after))
    return scores


def compression_bitrate(original, fraction=.8, ceiling=None):
    """Budget against the picture rate, leaving original audio intact."""
    picture_rate = original.get("pictureBitrateKbps")
    available = picture_rate or original["bitrateKbps"] * .75
    target = max(1, round(available * fraction))
    return min(target, ceiling) if ceiling else target


def compression_gain(original, candidate):
    saved = original["bytes"] - candidate["bytes"]
    if saved <= 0:
        raise ValueError(
            f"转码成品 {candidate['bytes'] / 1e6:.1f} MB，原视频 {original['bytes'] / 1e6:.1f} MB。"
            "本次压缩未节省体积。请根据画面和计时器调整平均码率、分辨率或保留已足够精简的原视频。")
    return {"savedBytes": saved, "sizeReductionPercent": round(saved / original["bytes"] * 100, 2)}


def reviewed_compression_picture(review, source_identity, candidate_identity, duration):
    """Bind the author's actual teaching-picture observations to one encode."""
    if (not isinstance(review, dict) or review.get("approved") is not True
            or review.get("sourceSHA256") != source_identity["sha256"]
            or review.get("encodedSHA256") != candidate_identity["sha256"]
            or not isinstance(review.get("reason"), str) or not review["reason"].strip()):
        raise ValueError("画质抽检低于所选档位。请复核实际全片成品的动作与画面文字，并提供对应指纹的视觉判断。")
    observations = review.get("observations")
    if not isinstance(observations, list) or not observations:
        raise ValueError("请记录实际成品片头、中段、末段的可读性。")
    covered = set()
    for observation in observations:
        if not isinstance(observation, dict):
            raise ValueError("无效的压缩画面核验记录。")
        second = observation.get("sourceSecond")
        if (type(second) not in (int, float) or not math.isfinite(second) or not 0 <= second < duration
                or any(not isinstance(observation.get(field), str) or not observation[field].strip()
                       for field in ("movement", "overlays"))):
            raise ValueError("每处视觉核验需要实际时间、动作与器械阅读判断，以及计时器或教学文字判断。")
        covered.add(min(2, int(second / duration * 3)))
    if covered != {0, 1, 2}:
        raise ValueError("视觉核验需要覆盖实际成品的前、中、后三段。")
    return review


def video_filter(picture, maximum_height):
    if maximum_height is not None and (picture["height"] > maximum_height or picture["height"] % 2):
        return f"scale=-2:'trunc(min(ih,{maximum_height})/2)*2',format=yuv420p"
    return "format=yuv420p"


def video_encoder_options(codec, bitrate_kbps):
    software = "libx265" if codec == "hevc" else "libx264"
    hardware = "hevc_videotoolbox" if codec == "hevc" else "h264_videotoolbox"
    encoders = run("ffmpeg", "-hide_banner", "-encoders").decode(errors="replace")
    options = []
    if sys.platform == "darwin" and hardware in encoders:
        settings = ["-allow_sw", "0"]
        if bitrate_kbps is None:
            settings += ["-q:v", "65"]
        options.append((hardware, settings))
    if software in encoders:
        settings = ["-preset", "fast", "-threads", "4"]
        if codec == "hevc":
            settings += ["-x265-params", "pools=4:frame-threads=2"]
        if bitrate_kbps is None:
            settings += ["-crf", "22" if codec == "hevc" else "20"]
        options.append((software, settings))
    if not options:
        raise ValueError(f"Install an FFmpeg build with a {codec} encoder or select original quality.")
    return options


def sample_video_compression(source, output_dir, maximum_height, bitrate_kbps, codec="hevc"):
    """Create short, independently comparable samples without changing the source."""
    duration, media = probe(source, "video")
    picture = picture_stream(media)
    length = min(4.0, duration)
    comparison_length = min(2.0, duration / 3)
    source_clock = video_timestamps(source, picture["index"])
    if not source_clock:
        raise ValueError("No presentation frames available for compression samples.")
    source_zero = float(media["format"].get("start_time", 0))
    output_dir.mkdir(parents=True, exist_ok=False)
    encoders = video_encoder_options(codec, bitrate_kbps)
    samples = []
    for index, position in enumerate((.12, .50, .84), 1):
        frame = min(bisect_left(source_clock, (duration - length) * position + source_zero), len(source_clock) - 1)
        start = source_clock[frame] - source_zero
        sample = output_dir / f"sample-{index}.mp4"
        command = ["ffmpeg", "-nostdin", "-v", "error", "-xerror", "-n",
                   "-ss", f"{start:.6f}", "-i", str(source), "-t", f"{length:.6f}",
                   "-map", f"0:{picture['index']}", "-an", "-sn", "-vf", video_filter(picture, maximum_height),
                   "-b:v", f"{bitrate_kbps}k", "-fps_mode", "passthrough"]
        if codec == "hevc":
            command += ["-tag:v", "hvc1"]
        for option_index, (encoder, settings) in enumerate(encoders):
            try:
                run(*command, "-c:v", encoder, *settings, str(sample))
                encoders = encoders[option_index:]
                break
            except ValueError:
                sample.unlink(missing_ok=True)
                if option_index == len(encoders) - 1:
                    raise
        encoded = video_info(sample)
        encoded_index = picture_stream(probe(sample, "video")[1])["index"]
        score = video_quality_window(source, sample, start, 0, comparison_length,
                                     encoded["width"], encoded["height"], picture["index"], encoded_index)
        samples.append({"file": str(sample), "sourceSecond": round(start, 4), "ssim": round(score, 5),
                        "bytes": encoded["bytes"], "width": encoded["width"], "height": encoded["height"]})
    return {"targetPictureBitrateKbps": bitrate_kbps, "maximumHeight": maximum_height, "codec": codec,
            "minimumSSIM": min(sample["ssim"] for sample in samples), "samples": samples}


def choose_compression_bitrate(source, original, maximum_height, codec, minimum_similarity):
    rates = sorted({compression_bitrate(original, fraction) for fraction in (.8, .9, .95)})
    results = []
    with tempfile.TemporaryDirectory(prefix="ssroutine-video-study-") as directory:
        for rate in rates:
            study = sample_video_compression(source, Path(directory) / str(rate), maximum_height, rate, codec)
            score = study["minimumSSIM"]
            results.append(f"{rate} kb/s · SSIM {score:.3f}")
            print(f"视频短片试压 · {results[-1]}", file=sys.stderr, flush=True)
            if score >= minimum_similarity:
                return rate
    raise ValueError("所选分辨率试压尚未同时达到体积和画质目标：" + " / ".join(results)
                     + "。用 video-study 对比实际动作和计时器，选择合适的分辨率及平均码率后继续。")


def efficient_video(source, destination, maximum_height, bitrate_kbps, codec, *, minimum_similarity=.96):
    """Encode to a smaller file while preserving the reviewed picture and clock."""
    original = video_info(source)
    compatible = original["codec"] == codec and (codec != "hevc" or original.get("codecTag") == "hvc1")
    if maximum_height is None and bitrate_kbps is None and compatible:
        return source, {**original, "compression": "alreadyEfficient", "savedBytes": 0,
                        "sizeReductionPercent": 0}
    if bitrate_kbps is None:
        # Short samples avoid encoding a feature-length course at an
        # unsuitable fixed quality or rate. Resolution remains the author's
        # choice, based on actual movement and on-screen text legibility.
        bitrate_kbps = choose_compression_bitrate(source, original, maximum_height, codec,
                                                   minimum_similarity)
    output, candidate = optimize_video(source, destination, maximum_height, bitrate_kbps, codec)
    try:
        gain = compression_gain(original, candidate)
        scores = video_quality_samples(source, output, original["duration"], candidate["width"], candidate["height"])
        if min(scores) < minimum_similarity:
            raise ValueError("编码抽检发现画质下降。请对比样片并调整码率或分辨率后复测。")
    except (ValueError, OSError):
        destination.unlink(missing_ok=True)
        raise
    return output, {**candidate, **gain, "compression": "optimized", "targetPictureBitrateKbps": bitrate_kbps,
                    "sampleSSIM": [round(score, 5) for score in scores]}


def optimize_video(source, destination, maximum_height, bitrate_kbps, codec):
    """Keep every audio/subtitle stream and verify the video clock after compression."""
    if destination.exists() or destination.is_symlink():
        raise FileExistsError("Choose a new filename for the encoded video.")
    duration, before = probe(source, "video")
    picture = picture_stream(before)
    if picture.get("color_transfer") in {"smpte2084", "arib-std-b67"} or picture.get("pix_fmt") not in {
        "yuv420p", "yuvj420p", "nv12", "yuv422p", "yuv444p",
    }:
        raise ValueError("Use original video quality for HDR or special picture formats.")
    if picture.get("closed_captions") == 1:
        raise ValueError("Use original video quality to preserve captions carried by the video stream.")

    arguments = ["ffmpeg", "-nostdin", "-v", "error", "-xerror", "-n", "-copyts", "-i", str(source),
                 "-map", f"0:{picture['index']}", "-map", "0:a?", "-map", "0:s?", "-map_metadata", "0", "-map_chapters", "0",
                 "-c:a", "copy", "-c:s", "copy", "-vf", video_filter(picture, maximum_height), "-fps_mode", "passthrough",
                 "-avoid_negative_ts", "disabled", "-movflags", "+faststart"]
    if bitrate_kbps is not None:
        # A downloaded teaching file can distribute its bitrate across easy
        # and complex scenes. A peak cap equal to the average rate wastes
        # that flexibility and can obscure movement or timer text.
        arguments += ["-b:v", f"{bitrate_kbps}k"]
    if codec == "hevc":
        arguments += ["-tag:v", "hvc1"]
    remaining = video_encoder_options(codec, bitrate_kbps)
    for encoder, settings in remaining:
        try:
            encode_with_progress([*arguments, "-c:v", encoder, *settings, str(destination)], encoder, duration)
            break
        except ValueError as error:
            destination.unlink(missing_ok=True)
            if encoder == remaining[-1][0]:
                raise
            print(f"{error}\n将尝试软件编码", file=sys.stderr, flush=True)

    verified = verify_video_conversion(source, destination, maximum_height, codec)
    return destination, {**verified, "encoder": encoder}


def video_chapters(path):
    record = json.loads(run("ffprobe", "-v", "error", "-show_chapters", "-of", "json", str(path)))
    return [(float(chapter["start_time"]), float(chapter["end_time"]), chapter.get("tags", {}).get("title"))
            for chapter in record.get("chapters", ())]


def verify_video_conversion(source, destination, maximum_height, codec):
    """Recheck a candidate against the exact input before replacing packaged video."""
    duration, before = probe(source, "video")
    picture = picture_stream(before)
    final_duration, after = probe(destination, "video")
    new_picture = picture_stream(after)
    old_pts = video_timestamps(source, picture["index"])
    new_pts = video_timestamps(destination, new_picture["index"])
    if maximum_height is None:
        dimensions_match = ((new_picture["width"], new_picture["height"]) ==
                            (picture["width"], picture["height"]))
    else:
        dimensions_match = new_picture["height"] <= maximum_height
    if (abs(duration - final_duration) > 0.06 or not old_pts or len(old_pts) != len(new_pts)
            or max(abs(first - second) for first, second in zip(old_pts, new_pts)) > 0.005
            or not dimensions_match or new_picture["codec_name"] != codec
            or (codec == "hevc" and new_picture.get("codec_tag_string") != "hvc1")):
        raise ValueError("Compression moved the video clock or missed the quality limit.")
    for kind, stream in (("audio", "a"), ("subtitle", "s")):
        old_streams = [stream for stream in before["streams"] if stream["codec_type"] == kind]
        new_streams = [stream for stream in after["streams"] if stream["codec_type"] == kind]
        if len(old_streams) != len(new_streams) or any(
            first["codec_name"] != second["codec_name"]
            or abs(float(first.get("start_time", 0)) - float(second.get("start_time", 0))) > 0.01
            or (first.get("tags", {}).get("language") or "und") != (second.get("tags", {}).get("language") or "und")
            for first, second in zip(old_streams, new_streams)
        ):
            raise ValueError(f"Compression changed a {kind} track or its start time.")
        if old_streams and stream_hashes(source, stream) != stream_hashes(destination, stream):
            if kind != "subtitle" or not same_subtitle_display(source, destination, old_streams):
                raise ValueError(f"Compression changed the original {kind} packets.")
    previous, encoded = video_chapters(source), video_chapters(destination)
    if len(previous) != len(encoded) or any(
        left[2] != right[2] or abs(left[0] - right[0]) > 0.015 or abs(left[1] - right[1]) > 0.015
        for left, right in zip(previous, encoded)
    ):
        raise ValueError("Compression changed the video chapter titles or boundaries.")
    return {**video_info(destination), "framesVerified": len(old_pts), "chaptersVerified": len(encoded)}


def map_recordings(function, recordings):
    # Bound FFmpeg concurrency independently of batch size and preserve slot order.
    with ThreadPoolExecutor(max_workers=min(3, os.cpu_count() or 1)) as pool:
        return list(pool.map(function, recordings))


def decoded_window(path, start, seconds, *, band=(170, 1650), audio_stream=0, stereo_difference=False):
    import numpy as np

    filters = f"highpass=f={band[0]},lowpass=f={band[1]}"
    if stereo_difference:
        filters = "pan=mono|c0=c0-c1," + filters
    data = run("ffmpeg", "-nostdin", "-v", "error", "-ss", f"{start:.6f}", "-i", str(path),
               "-t", f"{seconds:.6f}", "-map", f"0:a:{audio_stream}", "-ac", "1", "-ar", "4000", "-af",
               filters, "-f", "f32le", "-")
    return np.frombuffer(data, dtype="<f4").astype(np.float64)


def match_clock_on_stream(song, audio, video, alignment, *, audio_stream=0):
    chapter = song.get("chapter")
    if not chapter or chapter["evidence"] != "audioMatched":
        return {"status": chapter["evidence"] if chapter else "unlocated", "windows": []}
    start, length = chapter["start"], song["duration"]
    width = min(5.0, length * 0.16)
    # Searching only near the claimed timestamp can lock onto a nearby beat
    # even when the same recording has a stronger match one or two beats away.
    margin = 2.5
    opposing = []

    def measure_positions(positions, *, band=None, length_override=None):
        windows = []
        sample_width = length_override or width
        options = {"band": band} if band else {}
        for part in positions:
            inside = length * part
            actual_margin = min(margin, start + inside)
            a = decoded_window(audio, inside, sample_width, **options)
            video_options = {**options, "audio_stream": audio_stream} if audio_stream else options
            b = decoded_window(video, start + inside - actual_margin, sample_width + 2 * actual_margin, **video_options)
            if len(a) < 600 or len(b) < len(a):
                continue
            try:
                scores = alignment.normalized_waveform_correlation(b, a)
            except alignment.AlignmentError:
                continue
            peak = alignment.best_alignment_peak(scores, exclusion_frames=600)
            offset = (peak.offset_frames / 4000 - actual_margin) * 1000
            gap = peak.score_gap or 0
            windows.append({"position": part, "offsetMS": round(offset, 1),
                            "correlation": round(peak.score, 4), "runnerUpGap": round(gap, 4)})
            if abs(offset) > 150 and peak.score >= 0.30 and gap >= 0.08:
                center = round(actual_margin * 4000)
                near = scores[max(0, center - 600):center + 601]
                clock_score = float(near.max()) if len(near) else 0
                if peak.score - clock_score >= 0.12:
                    opposing.append((part, offset, clock_score))
        return windows

    def passes(windows):
        if len(windows) != 3:
            return False
        offsets = [window["offsetMS"] for window in windows]
        error = max(abs(value) for value in offsets)
        drift = max(offsets) - min(offsets)
        scores = [window["correlation"] for window in windows]
        gaps = sorted(window["runnerUpGap"] for window in windows)
        standard = error <= 150 and drift <= 120 and min(scores) >= 0.10 and max(scores) >= 0.22
        # Voice-over lowers correlation. Require much tighter agreement before
        # accepting three distinct, lower-amplitude matches on the same clock.
        voiceover = error <= 25 and drift <= 12 and min(scores) >= 0.06 and max(scores) >= 0.13
        return gaps[1] >= 0.035 and (standard or voiceover)

    def has_clock_conflict():
        # A clear displaced phrase or disjoint peaks with the same competing
        # offset may indicate a cut. Other agreeing phrases cannot overrule it.
        if any(score < 0.12 for _, _, score in opposing):
            return True
        return any(abs(left - right) * length >= width and abs(a - b) <= 120
                   for (left, a, _), (right, b, _) in combinations(opposing, 2))

    windows = measure_positions(part for part, _ in SAMPLE_POSITIONS)
    if passes(windows):
        return {"status": "measured", "windows": windows}
    # A song's chorus can create runner-up peaks one beat or phrase away.
    # Recheck fixed, non-overlapping positions across the whole recording.
    alternate = measure_positions((0.08, 0.36, 0.73))
    if has_clock_conflict():
        return {"status": "review", "windows": windows}
    if passes(alternate):
        return {"status": "measured", "windows": alternate}

    # Each set gets one extra independently positioned candidate per third.
    # Derive the clock with one set, then cross-check untouched windows with
    # the other set. Accept only each window's actual best peak, not the best
    # peak after steering the search toward the declared chapter start.
    def triples(points):
        regions = [[item for item in points if min(2, int(item["position"] * 3)) == region]
                   for region in range(3)]
        return (items for items in product(*regions) if passes(items))

    def strength(items):
        return sum(item["correlation"] for item in items)

    def agrees(discovered, checked):
        combined = sorted(discovered + checked, key=lambda item: item["position"])
        times = [item["position"] * length for item in combined]
        offsets = [item["offsetMS"] for item in combined]
        return (all(b - a >= width for a, b in zip(times, times[1:]))
                and max(offsets) - min(offsets) <= 120)

    discovered = max(triples(windows + measure_positions((0.11, 0.41, 0.88))), key=strength, default=())
    if discovered:
        checked = alternate + measure_positions((0.22, 0.59, 0.94))
        if has_clock_conflict():
            return {"status": "review", "windows": windows}
        verified = max((items for items in triples(checked) if agrees(discovered, items)), key=strength, default=())
        if verified:
            return {"status": "measured", "windows": list(verified)}

    # Longer windows distinguish a steady video clock from the adjacent repeat
    # when instructor audio and a strongly repetitive backing track compete.
    # Preserve the same two independent triples and the same quality gates.
    if length >= 150:
        width = min(9.0, length * .06)
        discovery = tuple(triples(measure_positions((.06, .14, .18, .34, .43, .70, .79))))
        confirmation = tuple(triples(measure_positions((.10, .25, .32, .52, .61, .72, .86, .91, .93))))
        if not has_clock_conflict():
            verified = max((check for guess in discovery for check in confirmation if agrees(guess, check)),
                           key=strength, default=())
            if verified:
                return {"status": "measured", "windows": list(verified)}
    if length >= 150 and not has_clock_conflict():
        # Narration can dominate the usual band. Require strong bass matches
        # and confirm the same clock with untouched windows above the bass.
        long_width = min(15.0, length * .08)
        bass = measure_positions((.10, .42, .71), band=(40, 145), length_override=long_width)
        high = measure_positions((.26, .56, .86), band=(850, 1750), length_override=long_width)
        if (len(bass) == len(high) == 3
                and all(row["correlation"] >= .33 and row["runnerUpGap"] >= .075 for row in bass)
                and all(row["correlation"] >= .07 and row["runnerUpGap"] >= .035 for row in high)
                and max(abs(row["offsetMS"]) for row in bass + high) <= 35
                and not has_clock_conflict()):
            return {"status": "measured", "windows": bass + high, "method": "splitBands"}
        if not has_clock_conflict():
            # Prefer more independent music phrases when the announcer masks
            # the entire upper band. Six clear peaks on distinct phrases
            # provide two independent witnesses in every third of the track.
            music_windows = measure_positions((.08, .15, .24, .36, .44, .52, .60, .68, .76, .84, .90),
                                              band=(40, 145), length_override=long_width)
            strong = [row for row in music_windows if abs(row["offsetMS"]) <= 35
                      and row["correlation"] >= .22 and row["runnerUpGap"] >= .06]
            by_region = [[row for row in strong if min(2, int(row["position"] * 3)) == part]
                         for part in range(3)]
            independent = [tuple(row for row in group) for region in by_region
                           for group in combinations(region, 2)
                           if abs(group[0]["position"] - group[1]["position"]) * length >= long_width]
            for group in combinations(independent, 3):
                confirmed = sorted((row for pair in group for row in pair), key=lambda row: row["position"])
                if (len({min(2, int(row["position"] * 3)) for row in confirmed}) == 3
                        and all((b["position"] - a["position"]) * length >= long_width
                                for a,b in zip(confirmed, confirmed[1:]))
                        and max(row["offsetMS"] for row in confirmed) - min(row["offsetMS"] for row in confirmed) <= 30
                        and not has_clock_conflict()):
                    return {"status": "measured", "windows": confirmed, "method": "independentBassWindows"}
    return {"status": "review", "windows": windows}


def stereo_difference_clock(song, audio, video, alignment, *, audio_stream=0):
    """Verify six nonoverlapping stereo phrases under centered voiceover."""
    start = song["chapter"]["start"]
    duration = song["duration"]
    width = min(8.0, duration * 0.08)
    margin = 5.0
    options = {"band": (45, 1700), "stereo_difference": True}
    windows = []
    for part in (.06, .16, .28, .37, .46, .58, .69, .80, .90):
        time = duration * part
        expected = start + time
        search = min(expected, margin)
        music = decoded_window(audio, time, width, **options)
        picture = decoded_window(video, expected - search, width + 2 * search, audio_stream=audio_stream, **options)
        if len(music) < 600 or len(picture) < len(music):
            continue
        try:
            scores = alignment.normalized_waveform_correlation(picture, music)
            peak = alignment.best_alignment_peak(scores, exclusion_frames=600)
        except alignment.AlignmentError:
            continue
        offset = (peak.offset_frames / 4000 - search) * 1000
        gap = peak.score_gap or 0.0
        # Honor well-separated opposing evidence in any independent phrase.
        if abs(offset) > 25 and peak.score >= .13 and gap >= .07:
            return None
        if abs(offset) <= 25 and peak.score >= .06 and gap >= .035:
            windows.append({"position": part, "offsetMS": round(offset, 1),
                            "correlation": round(peak.score, 4), "runnerUpGap": round(gap, 4)})
    # Two independent phrases in every third and the existing 12ms voiceover
    # drift gate protect against periodic beats and chapter changes.
    if any(sum(min(2, int(row["position"] * 3)) == third for row in windows) < 2 for third in range(3)):
        return None
    offsets = [row["offsetMS"] for row in windows]
    if max(offsets) - min(offsets) > 12 or sum(row["correlation"] >= .13 for row in windows) < 3:
        return None
    return {"status": "measured", "windows": windows, "method": "stereoDifference"}


def timing_windows(song, audio, video, alignment):
    if exact := complete_packet_clock(song, audio, video):
        return exact
    first = match_clock_on_stream(song, audio, video, alignment)
    if first["status"] != "review" or not Path(video).is_file():
        return first
    _, metadata = probe(Path(video), "video")
    streams = [stream for stream in metadata["streams"] if stream["codec_type"] == "audio"]
    for stream in range(1, len(streams)):
        result = match_clock_on_stream(song, audio, video, alignment, audio_stream=stream)
        if result["status"] == "measured":
            return {**result, "videoAudioStream": stream}
    if song["duration"] >= 100 and any(stream.get("channels") == 2 for stream in streams):
        _, music = probe(Path(audio), "audio")
        music_stream = next((stream for stream in music["streams"] if stream["codec_type"] == "audio"), None)
        if music_stream and music_stream.get("channels") == 2:
            for index, stream in enumerate(streams):
                if stream.get("channels") == 2:
                    result = stereo_difference_clock(song, audio, video, alignment, audio_stream=index)
                    if result:
                        return {**result, "videoAudioStream": index}
    return first


def complete_packet_clock(song, audio, video):
    """Prove a complete isolated recording by its actual packets and clock."""
    chapter = song.get("chapter") or {}
    if (chapter.get("evidence") != "audioMatched" or abs(chapter.get("start", -10)) > .001
            or not Path(audio).is_file() or not Path(video).is_file()):
        return None
    try:
        duration, picture = probe(video, "video")
        if abs(duration - song["duration"]) > .05 or abs(chapter["end"] - duration) > .05:
            return None
        picture_track = picture_stream(picture)
        if (abs(float(picture_track["start_time"])) > .001
                or abs(float(picture_track["duration"]) - duration) > .05):
            return None
        audio_duration, recording = probe(audio, "audio")
        if abs(audio_duration - duration) > .05:
            return None
        original_audio = next(stream for stream in recording["streams"] if stream["codec_type"] == "audio")
        video_audio = next(stream for stream in picture["streams"] if stream["codec_type"] == "audio")
        if any(original_audio.get(key) != video_audio.get(key) for key in ("codec_name", "sample_rate", "channels")):
            return None
        def at_zero(media):
            return abs(float(media["format"]["start_time"])) <= .001

        if not at_zero(picture) or not at_zero(recording) or audio_packet_hash(audio) != audio_packet_hash(video):
            return None

        def clock_packets(path):
            result = run("ffprobe", "-v", "error", "-select_streams", "a:0", "-show_packets",
                         "-show_entries", "packet=pts_time,duration_time,side_data_list",
                         "-of", "json", str(path))
            return json.loads(result)["packets"]

        source_packets, video_packets = clock_packets(audio), clock_packets(video)
        if not source_packets or source_packets != video_packets:
            return None
        if any("pts_time" not in packet or "duration_time" not in packet for packet in source_packets):
            return None
    except (ValueError, KeyError, StopIteration, TypeError, OSError):
        return None
    return {"status": "measured", "windows": [],
            "packetClock": {"packetsVerified": len(source_packets), "offsetMS": 0,
                            "proof": "identicalAudioPacketsAndTimestamps"}}


def has_visual_action_chapter(song):
    chapter = song.get("chapter") or {}
    return chapter.get("evidence") == "visuallyConfirmed" and bool(song.get("cues"))


def recheck_visual_action_clock(song, audio, video, alignment):
    """See whether a chapter-only score can be calibrated without changing its evidence."""
    if not has_visual_action_chapter(song):
        return None
    chapter = song["chapter"]
    if abs(chapter["end"] - chapter["start"] - song["duration"]) > 0.25:
        return None
    proposed = {**song, "chapter": {**chapter, "evidence": "audioMatched"}}
    try:
        evidence = timing_windows(proposed, audio, video, alignment)
    except (ValueError, OSError):
        return None
    return evidence if evidence["status"] == "measured" else None


def timing_failure_detail(evidence):
    windows = evidence["windows"]
    if not windows:
        return "没有能与视频音轨匹配的窗口"
    measurements = " / ".join(f"{window['position']:.0%} {window['offsetMS']:+.1f} ms"
                              f"（相关 {window['correlation']:.3f}，次峰差 {window['runnerUpGap']:.3f}）"
                              for window in windows)
    if len(windows) > 1:
        values = [window["offsetMS"] for window in windows]
        measurements += f" · 跨段偏差 {max(values) - min(values):.1f} ms"
    return measurements


def verify_proposed_chapter(track, video, video_duration, alignment):
    chapter = track["chapter"]
    evidence = timing_windows(track, track["file"], video, alignment)
    if evidence["status"] == "measured":
        return chapter, evidence
    windows = evidence["windows"]
    offsets = sorted(row["offsetMS"] for row in windows)
    if not (len(offsets) == 3 and max(abs(value) for value in offsets) <= 150
            and offsets[-1] - offsets[0] <= 45 and abs(offsets[1]) >= 8
            and min(row["correlation"] for row in windows) >= .10
            and max(row["runnerUpGap"] for row in windows) >= .035):
        return chapter, evidence
    # The same small error in separate phrases can be a misplaced chapter
    # start. Retry the full matcher on the adjusted clock before using it.
    start = round(chapter["start"] + offsets[1] / 1000, 4)
    end = round(start + track["duration"], 4)
    if not 0 <= start < end <= video_duration:
        return chapter, evidence
    corrected = {**chapter, "start": start, "end": end}
    verified = timing_windows({**track, "chapter": corrected}, track["file"], video, alignment)
    return (corrected, verified) if verified["status"] == "measured" else (chapter, evidence)


def locate_chapters(video, rows, duration, audio_duration):
    alignment = alignment_module()
    chapters = [None] * len(rows)
    warnings = []
    eligible = []
    exact_matches = {}
    for index, item in enumerate(rows):
        if abs(item["duration"] - duration) <= .05 and item["duration"] <= duration:
            chapter = {"start": 0.0, "end": round(item["duration"], 6), "evidence": "audioMatched"}
            if proof := complete_packet_clock({**item, "chapter": chapter}, item["file"], video):
                exact_matches[index] = {**chapter, "approved": True, **proof}
    if len(exact_matches) == 1:
        position, chapter = next(iter(exact_matches.items()))
        chapters[position] = chapter
    for index, item in enumerate(rows):
        if chapters[index]:
            continue
        if not 0.3 <= item["duration"] <= audio_duration:
            warnings.append(f"{item['section']} needs a manual chapter: the complete recording cannot fit.")
            continue
        section = re.fullmatch(r"T(\d+)([A-Z]?)", item["section"])
        probe = alignment.MusicTrack(int(section[1]), item["file"], item["duration"],
                                     segment=section[2] or None, variant=item["variant"])
        eligible.append((index, probe))
    if not eligible:
        return chapters, warnings
    # The shared spectral matcher has no authority over this PDF. Audio and
    # video correspondence is independently checked against the selected files.
    try:
        results, _ = alignment.align_tracks(video, [p for _, p in eligible], [], "ffmpeg",
                                            alignment.DEFAULT_DECODE_RATE, alignment.DEFAULT_FFT_SIZE,
                                            alignment.DEFAULT_HOP_SIZE, alignment.DEFAULT_BAND_COUNT, True)
    except alignment.AlignmentError as error:
        return chapters, warnings + [str(error)]
    for result, (index, _) in zip(results, eligible):
        if result.status == "unmatched":
            warnings.append(f"{rows[index]['section']} has no reliable match in the selected video.")
            continue
        row = rows[index]
        start = result.video_start_seconds
        end = start + row["duration"]
        reviewed = (result.status == "matched" and result.confidence == "high" and not
                    any("sequence" in w.lower() or "overlap" in w.lower() for w in result.warnings)
                    and 0 <= start < end <= duration)
        if not reviewed:
            warnings.append(f"{row['section']} has a provisional offset ({result.status}, {result.confidence}); review the exact recording before use.")
        chapters[index] = {
            "start": round(start, 4), "end": round(min(duration, end), 4),
            "evidence": "audioMatched" if reviewed else "approximate",
            "approved": False, "score": round(result.spectral_peak.score, 4),
            "runnerUpGap": round(result.spectral_peak.score_gap or 0, 4),
            "confidence": result.confidence, "status": result.status,
        } if 0 <= start < min(duration, end) else None
    candidates = [(index, chapter) for index, chapter in enumerate(chapters)
                  if chapter is not None and chapter["evidence"] == "audioMatched"]

    def verify_candidate(candidate):
        index, chapter = candidate
        track = {**rows[index], "chapter": chapter}
        selected, evidence = verify_proposed_chapter(track, video, duration, alignment)
        return index, selected, evidence

    for index, chapter, evidence in map_recordings(verify_candidate, candidates):
        chapters[index] = chapter
        chapter["windows"] = evidence["windows"]
        if evidence.get("packetClock"):
            chapter["packetClock"] = evidence["packetClock"]
        chapter["approved"] = evidence["status"] == "measured"
        if not chapter["approved"]:
            chapter["evidence"] = "approximate"
            warnings.append(f"{rows[index]['section']} did not pass the multi-window audio clock check.")
    return chapters, warnings


def visible_level(page, position, top):
    fills = []
    for rectangle in page.rects:
        color = rectangle.get("non_stroking_color")
        if (rectangle.get("fill") and type(color) is tuple and len(color) == 3
                and rectangle["x0"] <= position <= rectangle["x1"]
                and rectangle["top"] + 1 <= top < rectangle["bottom"] - 1
                and max(color) - min(color) > 0.04 and all(0 <= c <= 1 for c in color)):
            fills.append(tuple(color))
    if len(set(fills)) == 1:
        return dict(zip(("red", "green", "blue"), fills[0]))
    return None


SEQUENCE_CODE = r"[A-Z][0-9¹²³⁴⁵⁶⁷⁸⁹⁰]{0,2}"
SEQUENCE_ITEM = re.compile(
    rf"({SEQUENCE_CODE})(?:\s*\(?(\d+\s*[x×]|[x×]\s*\d+)\)?)?"
    r"(?:\s*\((on [LR] side first)\))?", re.I)
SEQUENCE_REPEAT = re.compile(r"^(?:(?:REPEAT|RPT)\s+(?:LUNGE\s+)?)?SEQ\s*UENCES?\s+(.+)$", re.S | re.I)


def expand_sequence(action, definitions):
    lines = action.splitlines()
    start = next((index for index, line in enumerate(lines) if SEQUENCE_REPEAT.fullmatch(line)), None)
    if start is None:
        return None
    before, repeat = lines[:start], " ".join(lines[start:])
    match = SEQUENCE_REPEAT.fullmatch(repeat)
    expression = " ".join(match[1].split())
    detail = re.search(r"[.,–—]\s*([LR] foot B|Leading [LR] hand first|other leg)\s*\.?$"
                       r"|\s*(\(Cross [^()]+\))$", expression, re.I)
    modifier = (detail[1] or detail[2]) if detail else ""
    side_note = re.search(r"\s+(to [LR] side\. .+)$", expression, re.I) if not detail else None
    if side_note:
        modifier = side_note[1]
    ending = detail or side_note
    identifiers = expression[:ending.start()] if ending else expression.rstrip(".")
    identifiers = re.sub(r"\b([A-Z])and(?=\s)", r"\1 and", identifiers, flags=re.I)
    references = [SEQUENCE_ITEM.fullmatch(item.strip())
                  for item in re.split(r",|\s+AND\s+", identifiers, flags=re.I)]
    if not all(references):
        return None
    result = list(before)
    for item in references:
        source = definitions.get(unicodedata.normalize("NFKC", item[1]).upper())
        if not source or unresolved_repeat_times([{"time": 0, "action": source}]):
            return None
        if modifier.lower().startswith("leading "):
            side = modifier.split()[1]
            source = re.sub(r"\bLeading [LR] hand\b", f"Leading {side} hand", source, flags=re.I)
        elif modifier.lower() == "other leg" or re.match(r"to [LR] side\.", modifier, re.I):
            source = mirror(source)
        if display := " · ".join(filter(None, item.groups()[1:])):
            source = f"{source} ({display})"
        result.append(source)
    return "\n".join(result), modifier


def separate_recovery(body, top, exercise):
    """Keep an unclocked note out of lyric/rep cells. Timed recovery remains an action."""
    lines = row_lines(body)
    for index, line in enumerate(lines):
        if (not index or line[0]["top"] <= top + 4
                or not re.fullmatch(r"RECOVERY[:：]", line[0]["text"], re.I)):
            continue
        # A continuation inside an activity column may be part of a combination.
        # A separate label in the margin introduces prose spanning the table.
        if line[0]["x0"] >= exercise:
            continue
        trailing = lines[index:]
        if any(re.fullmatch(r"\d{1,2}[:.][0-5]\d", w["text"]) for row in trailing for w in row):
            continue
        note = " ".join(w["text"] for row in trailing for w in row)
        if len(note) > len(line[0]["text"]):
            return [w for row in lines[:index] for w in row], note
    return body, ""


def detached_score_footer(body, exercise, counts, page):
    lines = row_lines(body)
    copyright_lines = [line for line in row_lines(body, tolerance=5) if line[0]["top"] >= page.height * .86
                       and any(word["text"].startswith("©") for word in line)
                       and re.search(r"\bLES\s+M\s*[Il]?\s*LLS\b", " ".join(word["text"] for word in line), re.I)]
    if copyright_lines:
        return [word for word in body if word["top"] < copyright_lines[0][0]["top"] - 3]
    if not exercise < counts < page.width:
        return body
    # A wide prose line after a clearly detached gap can cross all of the
    # table's columns. Keep the complete table above it, including sparse rows.
    for previous, current in zip(lines, lines[1:]):
        gap = current[0]["top"] - previous[0]["top"]
        if (gap >= page.width * 0.10 and len(current) >= 6
                and current[0]["top"] >= page.height * 0.79
                and exercise + page.width * 0.05 < current[0]["x0"] < counts <= current[-1]["x1"]):
            return [word for word in body if word["top"] < current[0]["top"] - 3]
    return body


def score_action_rows(actions, count_lines):
    result = []
    for line in count_lines:
        counts = " ".join(word["text"] for word in line)
        if re.fullmatch(r"\d{1,3}(?:\s*[x×]\s*\d{1,3})?", counts) is None:
            return []
        candidates = [index for index, action in enumerate(actions)
                      if abs(action[0]["top"] - line[0]["top"]) <= 3]
        if len(candidates) != 1 or (result and candidates[0] <= result[-1]["actionLine"]):
            return []
        result.append({"actionLine": candidates[0], "counts": counts})
    return result


def bodypump_footer(page, words):
    return any(re.search(r"\bBODY\s*PUMP\s*(?:[™®]\s*)?(?:\d+|UNITED)\b", " ".join(
        word["text"] for word in line), re.I)
        for line in row_lines(word for word in words if word["top"] >= page.height * .86))


def bodypump_heavy_footer(page, words):
    return any(re.search(r"\bBODY\s*PUMP\s*HEAVY\s*(?:[™®]\s*)?\d+\b",
                         " ".join(word["text"] for word in line), re.I)
               for line in row_lines(word for word in words if word["top"] >= page.height * .86))


def core_score_footer(page, words):
    return any(re.search(r"\bLES MILLS CORE\s+\d+\b",
                         " ".join(word["text"] for word in line), re.I)
               for line in row_lines(word for word in words if word["top"] >= page.height * .86))


def positioned_score_times(words, right, parse_time):
    """Read clock cells, including a split minute or colon in positioned text."""
    marks = []
    for line in row_lines(word for word in words if word["x0"] < right):
        for word in line:
            if (second := parse_time(word["text"])) is not None:
                marks.append((word["top"], second))
        for left, following in zip(line, line[1:]):
            merged = left["text"] + following["text"]
            if (following["x0"] - left["x1"] <= 3 and re.fullmatch(r"\d{1,3}:[0-5]\d", merged)
                    and parse_time(following["text"]) is None and (second := parse_time(merged)) is not None):
                marks.append((left["top"], second))
    return sorted(set(marks))


def dance_sequence_cells(words, marks, exercise, counts, page_width):
    """Locate the unlabelled sequence gutter using its repeated row position."""
    left = counts + (exercise - counts) * .24 if counts < exercise else exercise - page_width * .082
    gutter = [word for word in words if left <= word["x0"] < exercise]
    label_pattern = rf"{SEQUENCE_CODE}(?:\s*(?:[+/&–-]|AND)\s*{SEQUENCE_CODE})*"
    cells = {}
    for position, (top, _) in enumerate(marks):
        next_top = marks[position + 1][0] if position + 1 < len(marks) else float("inf")
        row = sorted((word for word in gutter if abs(word["top"] - top) <= 5), key=lambda word: word["x0"])
        for index, word in enumerate(row):
            tail = row[index:]
            label = " ".join(part["text"] for part in tail)
            complete = bool(re.fullmatch(label_pattern, label))
            wraps = re.fullmatch(rf"{label_pattern}\s*[+&/]", label)
            if complete or wraps:
                line_height = max(part["bottom"] - part["top"] for part in tail)
                continuation_lines = row_lines(part for part in gutter if top + 5 < part["top"]
                                               < min(top + line_height * 1.65, next_top - 3))
                if continuation_lines:
                    continuation = continuation_lines[0]
                    wrapped = " ".join(part["text"] for part in continuation)
                    aligned = abs(continuation[0]["x0"] - word["x0"]) <= page_width * .028
                    if aligned and re.fullmatch(label_pattern, wrapped) and (wraps or " " in wrapped):
                        label = f"{label} {wrapped}" if wraps else f"{label} / {wrapped}"
                        tail += continuation
                        complete = True
            if complete:
                cells[top] = (label, tail, word["x0"])
                break
    tolerance = page_width * .022
    return {top: (label, cell) for top, (label, cell, x) in cells.items()
            if sum(abs(x - other) <= tolerance for _, _, other in cells.values()) >= 2}


def read_page_rows(page, words, page_number, parse_time, definitions=None, *, program=None):
    rpm_rows = read_rpm_rows(page, words, page_number, parse_time)
    if rpm_rows is not None:
        return rpm_rows
    sprint_rows = read_sprint_rows(page, words, page_number, parse_time)
    if sprint_rows is not None:
        return sprint_rows
    if definitions is None:
        definitions = {}
    heavy_score = bodypump_heavy_footer(page, words)
    weight_note = heavy_weight_selection(row_lines(words), page.width) if heavy_score else ""
    bodypump_score = any(
        re.search(r"\bBODY\s*PUMP\s*(?:[™®]\s*)?(?:\d+|UNITED|NANO)\b",
                  " ".join(word["text"] for word in line), re.I)
        for line in row_lines(words) if line[0]["top"] < page.height * .14
        or line[0]["top"] > page.height * .86)
    bodyattack_score = any(re.search(r"\bBODY\s*ATTACK\s*(?:\d+|UNITED)\b", word["text"], re.I)
                           for word in words) or any(
        re.search(r"\bBODY\s*ATTACK\s*(?:\d+|UNITED)\b",
                  " ".join(word["text"] for word in line), re.I)
        for line in row_lines(word for word in words if word["top"] > page.height * .86))
    core_score = core_score_footer(page, words)
    for line in row_lines(words, tolerance=5):
        headers = {}
        for word in line:
            for label in header_labels(word["text"]):
                headers[label] = word
        if "MUSIC" not in headers or "EXERCISE" not in headers:
            continue
        bp_layout = bodypump_score or (heavy_score and any(
            word["text"].upper() in {"SEQUENCE/EXERCISE", "SET"} for word in line))
        if not bp_layout and not any(h in headers for h in ("CTS", "REPS", "LEVEL")):
            continue
        def leading(key):
            return headers[key]["x0"] - 4 if key in headers else page.width
        music, exercise = leading("MUSIC"), leading("EXERCISE")
        if not 0 <= music < exercise <= page.width:
            continue
        sequence = headers.get("SEQUENCE")
        sequence_left = (min(sequence["x0"] - 4, exercise - 44)
                         if sequence is not None else exercise)
        counts, reps, level = (leading(key) for key in ("CTS", "REPS", "LEVEL"))
        if "CTS" in headers and "REPS" in headers and exercise < counts < reps:
            # Entries like AMRAP may be centered and extend left of the REPS label.
            right, left = headers["CTS"]["x1"], headers["REPS"]["x0"]
            if right < left:
                reps = (right + left) / 2
        floor = line[0]["top"] + 5
        # Captions and copyright at the bottom are outside the choreography table.
        body_words = positioned_text_page(page).extract_words(x_tolerance=1) if bodypump_score and any(
            word["text"].upper() == "SET" for word in line) and not any(word.get("ocr") for word in words) else words
        words = [w for w in body_words if floor < w["top"] < page.height * 0.92]
        def source_time(text):
            if bp_layout and re.fullmatch(r"\d{1,2}\.[0-5]\d", text):
                text = text.replace(".", ":")
            return parse_time(text)
        marks = positioned_score_times(words, music, source_time)
        if (any(a[1] > b[1] for a, b in zip(marks, marks[1:])) and not any(w.get("ocr") for w in words)):
            # The vector text can join a section label to the adjacent clock.
            # Re-read the same row positions without adjusting the printed times.
            tighter = [w for w in positioned_text_page(page).extract_words(x_tolerance=.45) if floor < w["top"] < page.height * .92]
            alternative = positioned_score_times(tighter, music, source_time)
            if (len(alternative) == len(marks)
                    and all(abs(first[0] - second[0]) <= 3 for first, second in zip(marks, alternative))
                    and all(a[1] <= b[1] for a, b in zip(alternative, alternative[1:]))):
                words, marks = tighter, alternative
        music_phrases = [] if bp_layout else phrase_column(words, music + 8, min(exercise, counts))
        if not bp_layout and counts < exercise:
            # Some choreography tables put an explicitly labelled CTS column
            # between the music and movement. A recurring 4x8-style value in
            # that position describes the musical span. Numeric per-movement
            # counts elsewhere still belong with their actual action lines.
            music_phrases += phrase_column(words, counts, exercise)
        dance = (program or "").upper() == "DANCE"
        dance_sequences = dance_sequence_cells(words, marks, exercise, counts, page.width) if dance else {}
        blocks = (block_boundaries(page, words, marks, exercise, split_lanes=bodyattack_score or core_score)
                  if bp_layout or bodyattack_score or core_score else {})
        rows = []
        for i, (top, time) in enumerate(marks):
            limit = marks[i + 1][0] - 3 if i + 1 < len(marks) else page.height * 0.92
            body = [w for w in words if top - 3 <= w["top"] < limit]
            recovery = ""
            if i == len(marks) - 1:
                body = detached_score_footer(body, exercise, counts, page)
                if bp_layout and not heavy_score:
                    body, recovery = separate_recovery(body, top, exercise)
                if heavy_score:
                    body_lines = row_lines(body)
                    for previous, current in zip(body_lines, body_lines[1:]):
                        if (current[0]["top"] >= page.height * .87
                                and current[0]["top"] - previous[0]["top"] >= page.width * .10):
                            body = [word for word in body if word["top"] < current[0]["top"] - 3]
                            break
            phrase = phrase_words(body, top, exercise) if bp_layout else []
            source_phrases = [word for word in sorted(body, key=lambda w: (w["top"], w["x0"]))
                              if word in music_phrases]
            ba_phrases = [word for word in source_phrases if abs(word["top"] - top) <= 5]
            sequence_label, sequence_words = dance_sequences.get(top, ("", []))
            def column_lines(begin, end, top_bound=None, bottom_bound=None):
                return row_lines([w for w in body if begin <= w["x0"] < end
                                  and (top_bound is None or w["top"] >= top_bound)
                                  and (bottom_bound is None or w["top"] < bottom_bound)
                                  and w not in phrase and w not in source_phrases and w not in sequence_words])
            def column(begin, end, top_bound=None, bottom_bound=None):
                return "\n".join(" ".join(w["text"] for w in line)
                                 for line in column_lines(begin, end, top_bound, bottom_bound))
            action_end = min((x for x in (counts, reps, level) if x > exercise), default=page.width)
            count_end = exercise if counts < exercise else min(reps, level)
            count_lines = column_lines(counts, count_end)
            numbered_lines = [*count_lines, *column_lines(reps, level)]
            def action_paragraphs(top_bound=None, bottom_bound=None):
                lines = column_lines(exercise, action_end, top_bound, bottom_bound)
                return heavy_action_paragraphs(lines, numbered_lines) if heavy_score else lines
            def action_text(paragraphs):
                return "\n".join(" ".join(w["text"] for w in line) for line in paragraphs)
            paragraphs = action_paragraphs()
            action = action_text(paragraphs)
            if action:
                code_left = exercise - 32 if (bodyattack_score or core_score) and sequence is None else sequence_left
                codes = sorted((w for w in body if code_left <= w["x0"] < exercise
                                and re.fullmatch(SEQUENCE_CODE, w["text"])), key=lambda w: w["top"])
                for j, code in enumerate(codes):
                    start = code["top"] - 3
                    end = codes[j + 1]["top"] - 3 if j + 1 < len(codes) else limit
                    if (text := column(exercise, action_end, start, end)) and not unresolved_repeat_times(
                            [{"time": time, "action": text}]):
                        definitions[unicodedata.normalize("NFKC", code["text"])] = text
                if sequence_label and re.fullmatch(SEQUENCE_CODE, sequence_label):
                    definitions[unicodedata.normalize("NFKC", sequence_label)] = action
                lyric_lines = column_lines(music, min(sequence_left, counts))
                if bodyattack_score or core_score:
                    lyric_lines = [[word for word in line if word not in codes] for line in lyric_lines]
                cue = {"time": time, "page": page_number, "action": action,
                       "music": "\n".join(" ".join(w["text"] for w in line) for line in lyric_lines if line),
                       "counts": column(counts, count_end),
                       "repetitions": column(reps, level)}
                if heavy_score and i == len(marks) - 1:
                    untimed_outro = next((line[0]["top"] for line in lyric_lines if line
                        and line[0]["top"] > top + 5
                        and re.fullmatch(r"OUTRO\s*/?", " ".join(word["text"] for word in line), re.I)), None)
                    if untimed_outro is not None:
                        boundary = untimed_outro - 3
                        if outro_action := action_text(action_paragraphs(top_bound=boundary)):
                            cue["coaching"] = "OUTRO: " + outro_action
                            cue["music"] = column(music, min(sequence_left, counts), bottom_bound=boundary)
                            paragraphs = action_paragraphs(bottom_bound=boundary)
                            cue["action"] = action_text(paragraphs)
                if bp_layout and len(phrase) == 1:
                    # This token was read between MUSIC and EXERCISE. Retain
                    # separate action CTS and REPS, including on special editions.
                    cue["musicPhraseCounts"] = [phrase[0]["text"]]
                    cue["_phraseCounts"] = phrase[0]["text"]
                if source_phrases:
                    cue["musicPhraseCounts"] = [word["text"] for word in source_phrases]
                if (bodyattack_score or core_score) and len(ba_phrases) == 1:
                    cue["_phraseCounts"] = ba_phrases[0]["text"]
                if time in blocks:
                    cue["block"] = blocks[time]
                if expanded := expand_sequence(action, definitions):
                    # Keep the printed reference as source evidence even when the
                    # candidate can spell out the movements. A long combined
                    # text row may still need separate, recording-clock cues.
                    cue["_sequenceReference"] = action
                    cue["action"], qualifier = expanded
                    if qualifier:
                        cue["coaching"] = qualifier
                else:
                    if sequence_label:
                        cue["action"] = f"{sequence_label} · {action}"
                    group_count = sequence_label and counts < exercise and len(count_lines) == 1
                    if not group_count and (action_rows := score_action_rows(paragraphs, count_lines)):
                        cue["actionRows"] = action_rows
                if recovery:
                    cue["coaching"] = "\n".join(filter(None, (cue.get("coaching"), recovery)))
                if color := visible_level(page, level + 6, top + 3):
                    cue["level"] = color
                rows.append(cue)
        if rows:
            if weight_note:
                rows[0]["coaching"] = weight_note
            return rows
    return legacy_set_rows(page, words, page_number, parse_time, row_lines)


def pdf_recording_variant(variant):
    return {"alternate": "alternative", "express": "alternative", "45-minute": "combo45"}.get(variant, variant)


@dataclass(frozen=True)
class SectionHeading:
    number: int
    segment: str
    variant: str
    variant_source: str
    title: str
    replacement: str | None = None
    through_block: int | None = None

    @property
    def recording(self):
        return self.number, self.segment, self.variant


def recording_identity(song):
    section = re.fullmatch(r"T(\d+)([A-Z]?)", song["section"])
    return int(section[1]), section[2], song["variant"]


def normalized_function_title(name):
    value = unicodedata.normalize("NFKC", name).casefold()
    value = re.sub(r"\s*[\u2010-\u2014\u2212-]\s*", "-", value)
    return re.sub(r"\s*/\s*", " / ", " ".join(value.split()))


LOCAL_NUMBERED_HEADING = re.compile(
    r"^(?:(?P<book>[A-Z][A-Z .&'’()\-]{1,45}\s+\d{1,4})\s*-\s*)?"
    r"(?P<number>\d{1,3})(?P<segment>[A-Z]?)(?:\s+|\s*[.、):]\s*|$)(?P<title>.*)$", re.I)
LOCAL_VARIANT = re.compile(r"(?:\s*\((备选|替换|加曲)(?:曲|版)?\)|\s+(备选曲|替换曲|加曲))$", re.I)
LOCAL_COACHING_TABLE = re.compile(r"\bTIME\s+(?:CNTS?\s+)?EXER?CISE\b", re.I)
NARRATIVE_HEADING = re.compile(
    r"^(?:TRACK FOCUS|FOCO DEL TRACK|FOCO DE LA PISTA|FOCUS DU MORCEAU|TRAININGSFOKUS|教学重点|训练重点|本节重点)(?:\b|\s|[:：])"
)


def localized_heading(text, following_title=""):
    if re.match(r"^\d{1,3}\s*[:.]\s*[0-5]\d(?:\s|$)", text):
        return None
    match = LOCAL_NUMBERED_HEADING.fullmatch(text)
    if not match or not 1 <= int(match["number"]) <= 128:
        return None
    title = match["title"].strip() or following_title.strip()
    if (not re.search(r"[\u3400-\u9fff]", title) or len(title) > 40
            or re.search(r"\d{1,2}\s*:\s*\d{2}", title)):
        return None
    variant, evidence = "standard", "default"
    if marker := LOCAL_VARIANT.search(title):
        variant = "bonus" if (marker[1] or marker[2]) == "加曲" else "alternative"
        evidence = "explicit"
        title = title[:marker.start()].strip()
    if title:
        return SectionHeading(int(match["number"]), match["segment"].upper(), variant, evidence, title)
    return None


def localized_section_headings(words, width):
    """Associate numbered roles with a localized action table on the same page."""
    lines = [(row[0]["x0"], row[0]["top"], unicodedata.normalize("NFKC", " ".join(w["text"] for w in row)))
             for row in row_lines(words)]
    headings = []
    first = 0
    for index, (_, top, text) in enumerate(lines):
        localized = len(text) <= 36 and re.search(r"(?:时间|时点|计时)", text) and re.search(r"(?:动作|练习)", text)
        if not (localized or LOCAL_COACHING_TABLE.search(text)):
            continue
        candidates = []
        for cursor in range(first, index):
            left, heading_top, heading = lines[cursor]
            if left >= width * 0.28 or not 0 < top - heading_top <= width * 0.44:
                continue
            following_title = ""
            if cursor + 1 < index:
                following_left, following_top, following = lines[cursor + 1]
                if left < following_left and 0 < following_top - heading_top <= 18:
                    following_title = following
            if candidate := localized_heading(heading, following_title):
                candidates.append(candidate)
        if len(candidates) == 1:
            headings.append(candidates[0])
        first = index + 1
    if not headings and lines and (cover := LOCAL_NUMBERED_HEADING.fullmatch(lines[0][2])) and cover["book"]:
        # A free-form lesson may repeat its heading in the body instead of
        # using a grid. Corroborate the exact role with the duration and at
        # least two exercise intervals before treating it as a role source.
        declared = localized_heading(lines[0][2])
        repeated = declared and any(localized_heading(text) == declared for _, _, text in lines[1:7])
        duration = any(re.match(r"^(?:训练时间|练习时间|训练时长|练习时长)\s*:", text) for _, _, text in lines[1:7])
        intervals = sum(bool(re.match(r"^\d{1,2}[.、]\s+.+?\s+\d+(?:['′’][sS]?|秒)", text))
                        for _, _, text in lines[1:])
        if repeated and duration and intervals >= 2:
            headings.append(declared)
    return headings


def replacement_on_shared_score(text):
    """Read a named replacement where the score explicitly shares its choreography."""
    return re.search(r"\bPlease\s+use\s+([^!?]{1,160}?)\s+"
                     r"with\s+the\s+same\s+choreography\b", text, re.I)


def recording_title(title):
    return re.sub(r"[^\w]", "", normalized_function_title(title))


def heading_matches_recording(heading, song):
    return (heading.recording == recording_identity(song)
            and (heading.through_block is None or song.get("classDurationMinutes")
                 or re.match(r"^(?:EXPRESS|E)[ ._-]*0*\d+", Path(song.get("file", "")).stem, re.I))
            and (heading.replacement is None or
                 recording_title(heading.replacement) == recording_title(song.get("title", ""))))


def choreography_headings(words, width, alignment, parsed, *, page_text=""):
    if heading := section_heading(words, width, alignment, parsed):
        text = " ".join(word["text"] for line in row_lines(words) for word in line)
        bodypump = re.search(r"\bBODY\s*PUMP\s*(?:[™®]\s*)?(?:\d+|UNITED)\b", text, re.I)
        if bodypump:
            combined = normalized_function_title(heading.title) in {"triceps / biceps", "lunges / shoulders"}
            if combined:
                combination_variant = {"standard": "combo45", "combo45": "combo45",
                                       "alternative": "combo45Alternative", "bonus": "combo45Bonus"}.get(heading.variant)
                if combination_variant:
                    heading = replace(heading, variant=combination_variant, variant_source="explicit")
        if heading.variant in {"standard", "combo45"} and (replacement := replacement_on_shared_score(page_text)):
            alternate = "combo45Alternative" if heading.variant == "combo45" else "alternative"
            return [heading, SectionHeading(heading.number, heading.segment, alternate, "explicit",
                                            heading.title, replacement[1].strip())]
        if heading.variant == "standard" and (express := re.search(
                rf"please\s+use\s+the\s+Express\s+0*{heading.number}\s+music\s+track\.\s+"
                r"The\s+choreography\s+finishes\s+after\s+Block\s+(\d+)\b", page_text, re.I)):
            return [heading, SectionHeading(heading.number, heading.segment, "alternative", "explicit",
                                            heading.title, through_block=int(express[1]))]
        if bodypump:
            if (heading.variant in {"standard", "combo45"}
                    and re.search(rf"same choreography when teaching Track\s+0*{heading.number}\b", text, re.I)
                    and re.search(r"alternative song|replacement", text, re.I)):
                alternate = "combo45Alternative" if heading.variant == "combo45" else "alternative"
                return [heading, SectionHeading(heading.number, heading.segment, alternate, "explicit", heading.title)]
        return [heading]
    return localized_section_headings(words, width)


def heading_for_song(song, headings):
    recording = recording_identity(song)
    exact = [heading for heading in headings if heading_matches_recording(heading, song)]
    if len(exact) == 1:
        return exact[0]
    headings = [heading for heading in headings if heading.replacement is None]
    same_number = [heading for heading in headings if heading.number == recording[0]]
    if len(same_number) == 1:
        return same_number[0]
    if len(headings) == 1:
        return headings[0]
    return None


def has_track_narrative(words):
    """Recognize a coaching page even when its guidance is untimed prose."""
    lines = [" ".join(word["text"] for word in line) for line in row_lines(words)]
    for index, line in enumerate(lines):
        if NARRATIVE_HEADING.match(normalized_label(line)):
            return sum(len(re.findall(r"[^\W\d_]", body)) >= 12
                       for body in lines[index + 1:]) >= 3
    return False


def has_printed_action_clock(words, width, alignment):
    if alignment._has_cue_table_header(width, words):
        return True
    durations = []
    for line in row_lines(words):
        if line[0]["x0"] >= width * 0.25:
            continue
        text = unicodedata.normalize("NFKC", " ".join(word["text"] for word in line))
        # A recording length or a duration mentioned in prose is not a cue.
        if re.match(r"^\d{1,3}\s*[:.]\s*[0-5]\d\b(?!\s*(?:min(?:ute)?s?|分钟)\b)\s+\S", text, re.I):
            return True
        if re.match(r"^\d+\s*(?:secs?(?:onds?)?|mins?(?:utes?)?|秒|分钟)\s*[:|–—-]\s*\S", text, re.I):
            durations.append(line[0]["x0"])
    return any(abs(first - second) <= 6 for first, second in zip(durations, durations[1:]))


def section_heading(words, width, alignment, parsed):
    """Read a function from a choreography table or a numbered coaching page."""
    has_action_table = parsed is not None or alignment._has_cue_table_header(width, words)
    if not has_action_table and not has_track_narrative(words):
        return None
    if alignment._has_modern_technique_and_coaching_heading(words) or any(
            re.match(r"^(?:TECNICA Y ENSENANZA|TECHNIQUE ET COACHING)\b",
                     normalized_label(" ".join(word["text"] for word in line)))
            for line in row_lines(words) if line[0]["top"] < width * 0.35):
        return None
    headings = []
    title_lines = row_lines(word for word in words if 85 <= word["top"] <= 125)
    if candidate := numbered_ocr_heading(words, width, alignment.PDF_TRACK_RE, alignment.PDF_INLINE_TRACK_RE):
        title_lines = [candidate]
    for line in title_lines:
        numbered = [(index, match) for index, word in enumerate(line)
                    if (match := alignment.PDF_TRACK_RE.fullmatch(word["text"])
                        or alignment.PDF_INLINE_TRACK_RE.fullmatch(word["text"]))]
        if len(numbered) != 1:
            continue  # A combined 04A / 04B title needs manual review.
        index, number = numbered[0]
        if line[index]["x0"] >= width * 0.25:
            continue
        inline = number.groupdict().get("label")
        title_words = ([inline] if inline else []) + [word["text"] for word in line[index + 1:]]
        title = " ".join(" ".join(title_words).split())
        named_role = any(character.isalpha() for character in title)
        numeric_role = title.isdecimal() and has_action_table
        if not (named_role or numeric_role) or re.search(r"\b\d{1,2}:\d{2}", title):
            continue
        headings.append((number, title))
    if len(headings) != 1:
        return None
    number, title = headings[0]
    variant, source = alignment._classify_pdf_variant_with_source(words, width)
    markers = {normalized_function_title(word["text"]).upper().strip("()[]") for word in words
               if 60 <= word["top"] <= 125 and 0 <= word["x0"] < width * 0.65}
    alternate = bool(markers & {"ALT", "ALT.", "ALTERNATE"})
    bonus = "BONUS" in markers
    express = any(marker.startswith("45-MIN") for marker in markers)
    if alternate and bonus:
        variant, source = "", "ambiguous"
    elif express and (alternate or bonus):
        variant, source = ("combo45Alternative" if alternate else "combo45Bonus"), "explicit"
    elif alternate or bonus:
        variant, source = ("alternate" if alternate else "bonus"), "explicit"
    elif express:
        variant, source = "45-minute", "explicit"
    if source == "structured" and variant == "alternate":
        title = title.split(" - ", 1)[0]
    title = re.sub(r"^(?:ALT\.?|ALTERNATE|BONUS|45[-–]MIN(?:UTE)?)[ :–-]+", "", title, flags=re.I)
    title = re.sub(r"\s+(?:\(?CONTINUED\)?|\(?CONT\.\)?)$", "", title, flags=re.I)
    title = re.sub(r"\s+\((?:ALT|ALTERNATE|BONUS)\)$|\s*[-–—]\s*EXPRESS$", "", title, flags=re.I)
    if not title or len(title) > 68 or len(title.encode("utf-8")) > 240:
        return None
    return SectionHeading(int(number["number"]), (number["segment"] or "").upper(),
                          pdf_recording_variant(variant), source, title)


def check_section_function(song, heading):
    function = song["sectionFunction"]
    number, segment, variant = recording_identity(song)
    location = f"{song['section']} ({variant}) 原谱第 {function['page']} 页"
    if heading is None:
        return "manual", f"{location} 的功能标题无法自动核对，需人工复核。"
    if heading.number != number or (segment and heading.segment and segment != heading.segment):
        return "contradiction", f"{location} 印有 T{heading.number}{heading.segment}，与所填小节不同。"
    if heading.variant_source == "explicit" and heading.variant != variant:
        return "contradiction", f"{location} 的明确版别是 {heading.variant}，与所填版别不同。"
    if heading.segment != segment or heading.variant != variant or heading.variant_source == "ambiguous":
        return "manual", f"{location} 的功能或录音对应需人工复核。"
    declared = normalized_function_title(function["name"])
    printed = normalized_function_title(heading.title)
    if declared.replace(" ", "") == printed.replace(" ", ""):
        printed = declared
    if declared != printed:
        possibly_partial = (declared.startswith(printed + " ") or printed.startswith(declared + " ")
                            or declared in printed.split(" / "))
        if not possibly_partial:
            return "contradiction", f"{location} 印有「{heading.title}」，与所填功能「{function['name']}」不同。"
    if declared != printed or heading.variant_source == "structured":
        return "manual", f"{location} 的功能或录音对应需人工复核。"
    return "matched", None


def named_grit_formats(text, page):
    """Read course-qualified references without assuming the package's track numbering."""
    header = re.compile(r"^GRIT\s+(ATHLETIC|CARDIO|STRENGTH)\s+FORMAT$", re.I)
    row = re.compile(
        r"^(\d{1,3})\s+GRIT\s+(ATHLETIC|CARDIO|STRENGTH)\s+(\d{1,4})"
        r"\s*\(\s*TRACK\s+(\d{1,3})([A-Z]?)\s*\)\s+(.+)$", re.I)
    total = re.compile(r"^Total\s+time\s*:\s*(\d{1,3}):([0-5]\d)$", re.I)
    suggestions, kind, references = [], None, []
    for raw in text.splitlines():
        line = " ".join(unicodedata.normalize("NFKC", raw).split())
        if match := header.fullmatch(line):
            kind, references = match[1].lower(), []
        elif kind and (match := row.fullmatch(line)):
            position, course, release, number, suffix, name = match.groups()
            if int(position) != len(references) + 1 or len(references) >= 64 or not 1 <= int(number) <= 128:
                kind = None
                continue
            references.append({"position": int(position), "sourceCourse": f"GRIT {course.upper()}",
                               "sourceRelease": str(int(release)), "sourceTrack": f"T{int(number)}{suffix.upper()}",
                               "name": name})
        elif kind and (match := total.fullmatch(line)):
            seconds = int(match[1]) * 60 + int(match[2])
            minutes = (seconds + 30) // 60
            if len(references) >= 2 and 5 <= minutes <= 180:
                suggestions.append({
                    "key": f"grit-{kind}", "name": f"GRIT {kind.title()}", "minutes": minutes,
                    "page": page, "sourcePages": [page], "slots": [],
                    "sourceTotalSeconds": seconds, "sourceTrackReferences": references,
                    "sourceReview": ["原谱按课型分别编号。请先按课型、期号和原谱曲号核对包内曲目，再填写排课小节。"],
                    "approved": False,
                })
            kind = None
        elif kind and references and line:
            if line[0].isdigit() or "(" in line or ")" in line:
                kind = None
            elif len(references[-1]["name"]) + len(line) < 160:
                references[-1]["name"] += " " + line
    return suggestions


ROSTER_CLOCK = re.compile(r"(\d{1,3}):([0-5]\d)")
ROSTER_DURATION = re.compile(r"(\d{1,3})(?::([0-5]\d))?")
ROSTER_CID = re.compile(r"\(cid:\d+\)")
ROSTER_HEADINGS = (
    re.compile(r"#|no\.?|number|index|(?:track|section) (?:number|no\.?)|(?:小节|曲目)?(?:序号|编号)", re.I),
    re.compile(r"role|(?:section|part|track)(?: name| role)?|小节(?:名称|功能)|曲目名称|名称|功能", re.I),
    re.compile(r"time|duration|length|时长|时间", re.I),
    re.compile(r"music|song(?: name| title)?|track title|音乐(?:名称)?|歌曲(?:名称)?|曲名", re.I),
)
ROSTER_TOTAL = re.compile(
    r"(?:total(?: (?:time|duration|music(?: time| duration)?))?|(?:total )?(?:音乐|曲目|歌曲)?总(?:时长|时间)|合计|总计)\s*[:：]?",
    re.I,
)


def numbered_music_roster(words, page, format_header):
    """Read a numbered role/time/song grid when its columns and total agree."""
    lines = [
        [{**word, "text": " ".join(unicodedata.normalize("NFKC", word["text"])
                                    .replace("\x00", " ").replace("⻓", "长").split())} for word in line]
        for line in row_lines(words, tolerance=6)
    ]

    def center(word):
        return (word["x0"] + word["x1"]) / 2

    def cell(words):
        return " ".join(word["text"] for word in words if word["text"])

    def row_parts(line):
        if not line or not re.fullmatch(r"\d{1,3}", line[0]["text"]):
            return None
        clocks = [index for index in range(2, len(line) - 1) if ROSTER_CLOCK.fullmatch(line[index]["text"])]
        if len(clocks) != 1:
            return None
        clock = clocks[0]
        return line[0], line[1:clock], line[clock], line[clock + 1:]

    def header_kind(line, row):
        number, role, time, music = row
        cuts = ((number["x1"] + role[0]["x0"]) / 2, (role[-1]["x1"] + time["x0"]) / 2,
                (time["x1"] + music[0]["x0"]) / 2)
        columns = [[] for _ in range(4)]
        for word in line:
            columns[sum(center(word) >= cut for cut in cuts)].append(word)
        labels = list(map(cell, columns))
        if all(pattern.fullmatch(label) for pattern, label in zip(ROSTER_HEADINGS, labels, strict=True)):
            return "printed"
        if all(label and not ROSTER_CID.sub("", label).strip() for label in labels):
            return "encoded"
        return None

    for index, first in enumerate(lines[1:], start=1):
        first_row = row_parts(first)
        if not first_row or int(first_row[0]["text"]) != 1:
            continue
        kind = header_kind(lines[index - 1], first_row)
        if not kind:
            continue
        slots, totals, row_seconds = [], [], 0
        number_start, clock_start = center(first_row[0]), center(first_row[2])
        tolerance = max(6, (first_row[2]["x1"] - first_row[2]["x0"]) / 2)
        for line in lines[index:]:
            if len(line) >= 2 and abs(center(line[-1]) - clock_start) <= tolerance:
                heading = cell(line[:-1])
                has_cid = kind == "encoded" and ROSTER_CID.search(heading)
                label = ROSTER_CID.sub("", heading).strip() if has_cid else heading
                if ROSTER_TOTAL.fullmatch(label) and (total := ROSTER_DURATION.fullmatch(line[-1]["text"])):
                    totals.append(total)
                    continue
            if totals:
                continue
            parts = row_parts(line)
            if not parts:
                break
            number, role, duration, _music = parts
            if (int(number["text"]) != len(slots) + 1 or len(slots) >= 64
                    or abs(center(number) - number_start) > tolerance
                    or abs(center(duration) - clock_start) > tolerance):
                break
            minutes, seconds = map(int, duration["text"].split(":"))
            row_seconds += minutes * 60 + seconds
            slot = {"sectionNumbers": [int(number["text"])]}
            if (name := cell(role)) and not ROSTER_CID.search(name):
                slot["name"] = name
            slots.append(slot)
        if len(slots) < 2 or len(totals) != 1:
            continue
        minutes, seconds = totals[0].groups()
        total_seconds = int(minutes) * 60 + int(seconds or 0)
        precision = 30 if seconds is None else 0
        if abs(row_seconds - total_seconds) <= len(slots) + precision:
            heading = format_header(cell(lines[index - 2])) if index > 1 else None
            duration, label, option = heading or ((total_seconds + 30) // 60, "FORMAT", None)
            if 5 <= duration <= 180:
                return {"minutes": duration, "page": page, "slots": slots, "_kind": label, "_option": option}
    return None


def class_format_suggestions(path, pages=None):
    """Read printed class tables. An agent still verifies order and omissions."""
    if path is None:
        return []
    import pdfplumber
    from class_templates import (FormatLine, TOTAL_LINE, bodypump_format_columns, combine_equivalent_pages, format_columns,
                                 format_header, join_heavy_either_or, join_touching_fragments,
                                 join_wrapped_track_labels, line_text,
                                 mark_heavy_omittable_slot, matches_printed_role,
                                 recheck_ocr_track_labels)
    from score_evidence import ScorePageReader
    token = r"0*\d{1,3}[A-Z]?"
    consecutive = rf"{token}(?:\s*[&+]\s*(?:TRACK\s*)?(?:{token}|[A-Z])\b)*"
    source_row = re.compile(
        rf"^(?:TRACK\s*({consecutive}(?:\s*(?:/|\bor\b)\s*(?:TRACK\s*)?{consecutive})*)"
        rf"|EXPRESS\s*(0*\d{{1,3}}))(?=\s|$)", re.I)
    separator = re.compile(r"\s*(?:/|\bor\b)\s*(?:TRACK\s*)?", re.I)
    chinese_header = re.compile(r"^(\d{1,3})\s*分钟\s*(?:课程)?(?:版本|课型|编排)\s*$")
    chinese_row = re.compile(r"^(?:第\s*)?(\d{1,3})(?:\s*小节)?[\s、.：:]+([^\d].+)$")
    structure_row = re.compile(r"^(\d{1,3})\s+(.+?)\s+\d{1,3}:(\d{2})$")
    structure_total = re.compile(r"^(?:TOTAL|合计|总时长).*?(\d{1,3}):(\d{2})$", re.I)

    def find_chinese_table(text, page):
        tables = []
        minutes, slots = None, []
        for raw in text.splitlines() + ["结束"]:
            line = unicodedata.normalize("NFKC", raw).strip()
            if not line:
                continue
            if minutes is not None:
                row = chinese_row.fullmatch(line)
                if row and 1 <= int(row[1]) <= 128 and any("\u3400" <= char <= "\u9fff" for char in row[2]):
                    slots.append({"sectionNumbers": [int(row[1])], "name": row[2].strip()})
                    continue
                if len(slots) >= 2 and len({slot["sectionNumbers"][0] for slot in slots}) == len(slots):
                    tables.append({"minutes": minutes, "page": page, "slots": slots,
                                   "_kind": "FORMAT", "_option": None})
                minutes, slots = None, []
            if (match := chinese_header.fullmatch(line)) and 5 <= int(match[1]) <= 180:
                minutes = int(match[1])
        return tables

    def find_numbered_structure(text, page):
        collecting, slots = False, []
        for raw in text.splitlines():
            line = unicodedata.normalize("NFKC", raw).strip()
            if line == "课程结构":
                collecting, slots = True, []
            elif collecting and (match := structure_row.fullmatch(line)):
                if int(match[1]) != len(slots) + 1 or len(slots) >= 64:
                    return []
                # This time column is per-song duration. Only the explicitly
                # labelled total supplies the template duration.
                slots.append({"sectionNumbers": [int(match[1])], "name": match[2].strip()})
            elif collecting and (match := structure_total.fullmatch(line)):
                if len(slots) >= 2 and 5 <= int(match[1]) <= 180 and int(match[2]) < 60:
                    return [{"minutes": int(match[1]), "page": page, "slots": slots,
                             "_kind": "FORMAT", "_option": None}]
                return []
        return []

    def find_tables(columns, page, height, *, heavy_score=False):
        tables, current = [], None
        for column in columns:
            next_section = next((index for index, line in enumerate(column)
                                 if format_header(line.text)
                                 or re.match(r"^(?:PLEASE NOTE|KEY)\b|^请注意", line.text, re.I)),
                                len(column))
            prefix = column[:next_section]
            # A table can flow from the bottom of one column into the next.
            # A tail with independent track starts and a printed total makes
            # it distinguishable from a sidebar or a different teaching list.
            tracks = [line for line in prefix if source_row.match(line.text)]
            if not (current and not current.get("_total")
                    and current["_top"] > height * 0.54
                    and len(tracks) >= 2 and 0 < tracks[0].top < height * 0.36
                    and any(TOTAL_LINE.match(line.text) for line in prefix)):
                current = None
            current = read_table_column(column, page, tables, current, heavy_score=heavy_score)
        for table in tables:
            table.pop("_total", None)
            table.pop("_top", None)
        return [table for table in tables if table["slots"] or table.get("sourceReview")]

    def read_table_column(column, page, tables, current, *, heavy_score):
        previous = row_left = unnumbered = None
        cross_release = False
        rows = join_heavy_either_or(column) if heavy_score else column
        for raw in join_wrapped_track_labels(rows):
            line = unicodedata.normalize("NFKC", raw.text).strip()
            preceding, previous = previous, raw
            if re.match(r"^MIX[\s‐‑–—-]+AND[\s‐‑–—-]+MATCH\s+FORMATS?\b", line, re.I):
                cross_release, current = True, None
            elif header := format_header(line):
                minutes, kind, option = header
                current = {"minutes": minutes, "page": page, "slots": [],
                           "_kind": kind, "_option": option, "_top": raw.top}
                if cross_release:
                    current["selectionScope"] = "crossRelease"
                tables.append(current)
                row_left = unnumbered = None
            elif current is not None and not current["slots"] and (option := re.fullmatch(
                    r"(?:FORMAT\s+)?OPTION\s+(\d{1,2})", line, re.I)):
                current["_option"] = option[1]
            elif re.match(r"^(?:Approx\.?\s*Time|PLEASE NOTE|TECHNICAL TEAM CREDIT|RELEASE FEEDBACK|"
                          r"GENERAL FEEDBACK|KEY|CLAVE|DANOS TU FEEDBACK|NOTA|TENGA EN CUENTA)\b|^请注意|^套路反馈", line, re.I):
                current = None
                cross_release = False
            elif current is not None and TOTAL_LINE.match(line):
                if heavy_score:
                    mark_heavy_omittable_slot(line, current["slots"])
                current["_total"] = True
                unnumbered = None
            elif current is not None and (match := source_row.match(line)):
                row_left, unnumbered = raw.left, None
                parts = separator.split(match[1].upper()) if match[1] else [match[2]]
                groups = []
                for part in parts:
                    group = []
                    for section in re.split(r"\s*[&+]\s*(?:TRACK\s*)?", part):
                        if explicit := re.fullmatch(r"(\d+)([A-Z]?)", section):
                            number, suffix = int(explicit[1]), explicit[2]
                        else:
                            suffix = section
                        group.append((number, suffix))
                    groups.append(group)
                recordings = [recording for group in groups for recording in group]
                numbers = list(dict.fromkeys(number for number, _ in recordings))
                codes = [f"T{number}{suffix}" for number, suffix in recordings]
                rest = line[match.end():].strip()
                has_consecutive_parts = any(len(group) > 1 for group in groups)
                unsupported_parts = has_consecutive_parts and (len(groups) != 1 or len(numbers) != 1
                    or len(set(codes)) != len(codes) or not all(suffix for _, suffix in recordings))
                leftover_selection = re.match(r"^(?:[&+]|/|\bor\b)\s*\(?\s*(?:TRACK\s*(?:\d|\()|\d)", rest, re.I)
                if unsupported_parts or leftover_selection:
                    current.setdefault("sourceReview", []).append(line)
                    continue
                if not all(1 <= number <= 128 for number in numbers):
                    current = None
                    continue
                slot = {"sectionNumbers": numbers}
                if any(code[-1].isalpha() for code in codes):
                    slot["sectionCodes"] = codes
                if has_consecutive_parts:
                    slot["selectionMode"] = "consecutive"
                if rest:
                    slot["name"] = rest
                if re.search(r"\bif time allows\b", rest, re.I):
                    slot["isOptional"] = True
                if match[2]:
                    slot.update(variantPreference="alternative", enforcesVariant=True,
                                requiredDurationMinutes=current["minutes"])
                elif edition := re.match(r"^\((?:(BONUS)\s+)?(\d{2})(?:\s*MIN)?\)\s*(.*)$", rest, re.I):
                    slot["requiredDurationMinutes"] = int(edition[2])
                    if edition[1]:
                        slot.update(variantPreference="alternative", enforcesVariant=True)
                    if edition[3]:
                        slot["name"] = edition[3]
                current["slots"].append(slot)
            elif current is not None and (re.match(r"^TRACK\s*\(", line, re.I)
                                          or (raw.ocr_words and re.match(r"^TRACK\b", line, re.I))):
                current.setdefault("sourceReview", []).append(line)
            elif current is not None and current["slots"]:
                slot = current["slots"][-1]
                if re.match(r"^\(if time allows\)", line, re.I):
                    slot["isOptional"] = True
                if slot.get("name", "").endswith("/") and re.match(r"^Bonus\b", line, re.I):
                    slot["_bonus"] = line
                elif ("_total" not in current and row_left is not None and preceding
                      and raw.height > 0 and raw.left - row_left > 15 and line[0:1].isalpha()):
                    gap = raw.top - preceding.top
                    wrap_gap = max(11, preceding.height * 1.38)
                    if 0 < gap <= wrap_gap:
                        if unnumbered is not None:
                            unnumbered[1].append(line)
                        elif "name" in slot and len((slot["name"] + " " + line).encode("utf-8")) <= 160:
                            slot["name"] += " " + line
                    elif wrap_gap < gap < wrap_gap * 2.35:
                        unnumbered = (len(current["slots"]), [line])
                        current.setdefault("_unnumbered", []).append(unnumbered)
        return current

    guesses, named, core_pages = [], [], set()
    reader = ScorePageReader(path)
    with pdfplumber.open(path) as source:
        numbers = range(1, len(source.pages) + 1) if pages is None else sorted(set(pages))
        for number in numbers:
            if not 1 <= number <= len(source.pages):
                raise ValueError(f"Original course PDF has no physical page {number}.")
            page = source.pages[number - 1]
            words = reader.words(page, number)
            if core_score_footer(page, words):
                core_pages.add(number)
            uses_ocr = any(word.get("ocr") for word in words)
            text = ("\n".join(map(line_text, row_lines(words))) if uses_ocr else page.extract_text()) or ""
            normalized = unicodedata.normalize("NFKC", text)
            if number in core_pages and not (
                    re.search(r"\bTOTAL\s+TIME\b|总时长|合计", normalized, re.I)
                    or len(set(re.findall(r"\bTRACK\s+(\d{1,2})\b", normalized, re.I))) >= 3):
                # The same format label appears above standalone track and coaching pages.
                continue
            has_format = bool(re.search(r"format|分钟|小节设置|MINUTOS?\b|MIN(?:UTE)?S?\s+(?:STRENGTH|FLEXIBILITY)\b",
                                        normalized, re.I))
            has_chinese = "分钟" in normalized
            if roster := numbered_music_roster(words, number, format_header):
                guesses.append(roster)
            elif "课程结构" in normalized:
                guesses.extend(find_numbered_structure(text, number))
            if not has_format:
                continue
            words = join_touching_fragments(words, row_lines)
            midpoint = (page.bbox[0] + page.bbox[2]) / 2
            if uses_ocr:
                left, right = ("\n".join(map(line_text, row_lines(
                    [word for word in words if (word["x0"] < midpoint) == is_left]))) for is_left in (True, False))
            else:
                left = page.crop((page.bbox[0], page.bbox[1], midpoint, page.bbox[3])).extract_text() or ""
                right = page.crop((midpoint, page.bbox[1], page.bbox[2], page.bbox[3])).extract_text() or ""
            if bodypump_footer(page, words) and re.search(r"\bEXPRESS\s+FORMATS\b", normalized, re.I):
                columns = bodypump_format_columns(words, page.width, row_lines)
            else:
                columns = format_columns(words, page.width, row_lines, source_row)
            if columns:
                if uses_ocr:
                    recheck_ocr_track_labels(columns, path, number, source_row)
                guesses.extend(find_tables(columns, number, page.height,
                                           heavy_score=bodypump_heavy_footer(page, words)))
            if "format" in normalized.lower():
                if not columns:
                    guesses.extend(find_tables([list(map(FormatLine, left.splitlines())),
                                                list(map(FormatLine, right.splitlines()))], number, page.height)
                                   or find_tables([list(map(FormatLine, text.splitlines()))], number, page.height))
                named_columns = named_grit_formats(left, number) + named_grit_formats(right, number)
                for template in named_columns or named_grit_formats(text, number):
                    duplicate = next((item for item in named if item["key"] == template["key"]
                                      and item["sourceTotalSeconds"] == template["sourceTotalSeconds"]
                                      and item["sourceTrackReferences"] == template["sourceTrackReferences"]), None)
                    if duplicate is None:
                        named.append(template)
                    elif number not in duplicate["sourcePages"]:
                        duplicate["sourcePages"].append(number)
            if has_chinese:
                columns = find_chinese_table(left, number) + find_chinese_table(right, number)
                guesses.extend(columns or find_chinese_table(text, number))
        if any(table.get("_unnumbered") for table in guesses):
            alignment = alignment_module()
            numbered_roles = [heading for index, page in enumerate(source.pages, 1)
                              for heading in choreography_headings(reader.words(page, index), page.width, alignment, None)
                              if heading.variant == "standard"]
            for table in guesses:
                for position, lines in reversed(table.pop("_unnumbered", [])):
                    label = " ".join(lines)
                    matches = {(heading.number, heading.segment) for heading in numbered_roles
                               if matches_printed_role(label, heading.title)}
                    if len(matches) == 1 and len(label.encode("utf-8")) <= 160:
                        number, segment = matches.pop()
                        slot = {"sectionNumbers": [number], "name": label}
                        if segment:
                            slot["sectionCodes"] = [f"T{number}{segment}"]
                        table["slots"].insert(position, slot)
                    else:
                        table.setdefault("sourceReview", []).append(f"未标曲号的原谱栏位 · {label}")
    for item in guesses:
        page_slots = [slot for table in guesses if table["page"] == item["page"] for slot in table["slots"]]
        for slot in item["slots"]:
            if bonus := slot.pop("_bonus", None):
                def role(name):
                    name = normalized_function_title(name)
                    if item["page"] in core_pages:
                        return name.split(" / ")[0].removeprefix("bonus ")
                    return name
                matches = {candidate["sectionNumbers"][0] for candidate in page_slots
                           if (len(candidate["sectionNumbers"]) >= 1 and candidate is not slot
                               and candidate["sectionNumbers"][0] not in slot["sectionNumbers"]
                               and (item["page"] in core_pages or len(candidate["sectionNumbers"]) == 1)
                               and role(candidate.get("name", "")) == role(bonus))}
                if len(matches) == 1 and not slot.get("sectionCodes"):
                    slot["sectionNumbers"] = list(dict.fromkeys([*slot["sectionNumbers"], *matches]))
                    slot["name"] = slot["name"].rstrip("/ ") + " / " + bonus
        if item["minutes"] == 45 and item["page"] in core_pages:
            warmups = {slot["sectionNumbers"][0] for slot in page_slots
                       if normalized_function_title(slot.get("name", "")).partition(" / ")[0] == "warm-up 30"}
            if len(warmups) == 1:
                for slot in item["slots"]:
                    if normalized_function_title(slot.get("name", "")) == "bonus glute isolation / warm-up 30":
                        slot["sectionNumbers"] = list(dict.fromkeys([*slot["sectionNumbers"], *warmups]))
    guesses = combine_equivalent_pages(guesses)
    counts = {}
    for template in guesses:
        minutes = template["minutes"]
        counts[minutes] = counts.get(minutes, 0) + 1
        kind, option = template.pop("_kind"), template.pop("_option")
        suffix = chr(64 + counts[minutes]) if sum(t["minutes"] == minutes for t in guesses) > 1 else ""
        label = f"{minutes} 分钟"
        if kind in {"NEW FORMAT", "FUNCTIONAL FORMAT", "BONUS FORMAT"}:
            label += f" {kind.split()[0].title()}"
            suffix = ""
        elif kind in {"STRENGTH", "FLEXIBILITY"}:
            label += f" {kind.title()}"
            suffix = ""
        elif any(slot.get("enforcesVariant") for slot in template["slots"]):
            label += " Express"
        elif any(slot.get("requiredDurationMinutes") == minutes for slot in template["slots"]):
            label += " 组合"
            suffix = ""
        if option and sum(t["minutes"] == minutes for t in guesses) <= 1:
            suffix = f"方案 {option}"
        if template.get("selectionScope") == "crossRelease":
            label += "（跨套路混排）"
        template.update(key=f"{minutes}-{counts[minutes]}", name=f"{label} {suffix}".strip(), approved=False)
    return sorted([*guesses, *named], key=lambda item: item["page"])


def score_recording(song, headings, program):
    """Read the printed edition without changing the catalogue identity used for import."""
    if "scoreVariant" in song:
        return {**song, "variant": song["scoreVariant"]}
    function = song.get("sectionFunction")
    if not function or not verified_collision(program, song):
        return song
    # Prior packages have no separate scoreVariant. Only recover the label on
    # the verified function page, with an exact title and an unambiguous heading.
    printed = [heading for heading in headings.get(function["page"], ())
               if heading.variant_source == "explicit" and heading.replacement is None
               and check_section_function({**song, "variant": heading.variant}, heading)[0] == "matched"]
    if len(printed) == 1 and printed[0].variant != song["variant"]:
        return {**song, "variant": printed[0].variant}
    return song


def inspect_section_functions(path, songs, *, program=None):
    claimed = [song for song in songs if song.get("sectionFunction")]
    if not claimed:
        return []
    import pdfplumber
    alignment = alignment_module()
    reader = ScorePageReader(path)
    with pdfplumber.open(path) as pdf:
        headings = {}
        for index in {song["sectionFunction"]["page"] for song in claimed}:
            if not 1 <= index <= len(pdf.pages):
                raise ValueError(f"The actual PDF does not contain section function page {index}.")
            page = pdf.pages[index - 1]
            positioned = reader.words(page, index)
            candidate = alignment.parse_cue_page_words(index, page.width, positioned) if program == "BP" else None
            legacy = legacy_bodypump_page(page, positioned, index, alignment, candidate) if program == "BP" else None
            headings[index] = ([legacy[0]] if legacy else choreography_headings(
                positioned, page.width, alignment, candidate, page_text=page.extract_text(x_tolerance=1) or ""))
        editions = [score_recording(song, headings, program) for song in claimed]
        return [check_section_function(song, heading_for_song(song, headings[song["sectionFunction"]["page"]]))
                for song in editions]


def _source_timelines(song, timelines, parsed_pages):
    number, segment, variant = recording_identity(song)
    matching = [timeline for timeline in timelines if timeline.track_number == number
                and (timeline.segment or "") == segment]
    standard = [timeline for timeline in matching if pdf_recording_variant(timeline.variant) == variant]
    cue_pages = {row["page"] for row in song.get("cues") or ()}
    opening = song.get("pdfPage") or (song.get("sectionFunction") or {}).get("page")
    pinned = cue_pages or ({opening} if opening else set())
    if not pinned:
        return standard
    # A second translation restarts the same score clock. It may supply the
    # exact pinned pages, but never changes the explicit recording variant.
    identified = [timeline for timeline in matching if pinned.issubset(timeline.pages) and (
        timeline in standard or (timeline.variant_source == "clock-reset" and all(
            pdf_recording_variant(parsed_pages[page].variant) == variant for page in timeline.pages)))]
    return identified if len(identified) == 1 else standard


def printed_recording_heading(words, page, alignment):
    headings = [match for word in words if 85 <= word["top"] <= 125 and word["x0"] < page.width * .25
                if (match := alignment.PDF_TRACK_RE.fullmatch(word["text"])
                    or alignment.PDF_INLINE_TRACK_RE.fullmatch(word["text"]))]
    if len(headings) != 1:
        return None
    match = headings[0]
    return (int(match["number"]), (match["segment"] or "").upper(),
            pdf_recording_variant(alignment.classify_pdf_variant(words, page.width)))


def bodypump_set_heading(page, words):
    """Read the large heading above a legacy SET table or card layout."""
    opening = [word for word in words if word["top"] < page.height * .20]
    for line in row_lines(opening, tolerance=9):
        first = line[0]
        if first["x0"] >= page.width * .20:
            continue
        number = re.fullmatch(r"0*(\d{1,2})\.?$", first["text"])
        if not number or not 1 <= int(number[1]) <= 128:
            continue
        names = []
        for word in line[1:]:
            if word["x0"] - first["x1"] > max(18, first["bottom"] - first["top"]) or re.match(r"\d", word["text"]):
                break
            names.append(word["text"])
            first = word
        marker = names[0].rstrip(".") if names and names[0].rstrip(".") in {"ALT", "ALTERNATE", "BONUS"} else ""
        title = " ".join(names[1:] if marker else names)
        if not title or not title.isupper() or len(title) > 58:
            continue
        label = normalized_function_title(title)
        edition = any(re.match(r"45[-–]MIN", word["text"], re.I) and word["top"] <= line[0]["top"] + 2
                      for word in opening)
        combo = edition or label in {"triceps / biceps", "lunges / shoulders"}
        if marker == "BONUS":
            variant = "combo45Bonus" if combo else "bonus"
        elif marker:
            variant = "combo45Alternative" if combo else "alternative"
        else:
            variant = "combo45" if combo else "standard"
        source = "explicit" if marker or edition else "structured" if combo else "default"
        return SectionHeading(int(number[1]), "", variant, source, title)
    return None


def legacy_bodypump_page(page, positioned, index, alignment, parsed):
    if not any(word["text"].upper() == "SET" for word in positioned):
        return None
    set_grid = any({"SET", "MUSIC", "EXERCISE"} <= {word["text"].upper() for word in line}
                   for line in row_lines(positioned))
    if parsed is not None and not set_grid:
        return None
    if heading := bodypump_set_heading(page, positioned):
        rows = read_page_rows(page, positioned, index, alignment.parse_timestamp)
        if len(rows) >= 3:
            return heading, rows
    return None


def has_continuation_clock(words, page, parse_time):
    return len(positioned_score_times((word for word in words if word["top"] > 115),
                                      page.width * .17, parse_time)) >= 3


def _rows_on_pages(document, words, pages, parse_time, *, program=None):
    rows, definitions = [], {}
    prior_header = prior_recording = prior_page = None
    alignment = alignment_module()
    for number in pages:
        if type(number) is not int or number not in words:
            raise ValueError(f"Invalid physical PDF page {number}")
        page, positioned = document.pages[number - 1], words[number]
        recording = printed_recording_heading(positioned, page, alignment)
        header = next((line for line in row_lines(positioned, tolerance=5)
                       if {"MUSIC", "EXERCISE"} <= {name for word in line for name in header_labels(word["text"])}), None)
        if (header is None and prior_header and prior_page + 1 == number and recording
                and recording == prior_recording and has_continuation_clock(positioned, page, parse_time)):
            header = prior_header
            positioned = [*positioned, *({**word, "top": 120, "bottom": 124} for word in header)]
        rows.extend(read_page_rows(page, positioned, number, parse_time, definitions, program=program))
        prior_page, prior_recording, prior_header = number, recording, header
    return rows


def extract_cues(path, songs, ocr=False, *, page_numbers=None, program=None):
    """Use physical source pages. The older OCR flag remains compatible with automatic fallback."""
    import pdfplumber
    alignment = alignment_module()
    reader = ScorePageReader(path)
    has_shared_score_candidate = any(song.get("scoreVariant", song["variant"]) in {"alternative", "combo45Alternative"}
                                     for song in songs)
    with pdfplumber.open(path) as pdf:
        words = {}
        found = []
        headings = {}
        pinned_pages = {number for song in songs for number in song.get("pdfPages", ())}
        # A scan range narrows discovery. It cannot hide a course page already
        # assigned to a specific recording.
        numbers = range(1, len(pdf.pages) + 1) if page_numbers is None else sorted(set(page_numbers) | pinned_pages)
        for index in numbers:
            if type(index) is not int or not 1 <= index <= len(pdf.pages):
                raise ValueError(f"Invalid physical PDF page {index}")
            page = pdf.pages[index - 1]
            positioned = reader.words(page, index)
            words[index] = positioned
            parsed = alignment.parse_cue_page_words(index, page.width, positioned)
            legacy = legacy_bodypump_page(page, positioned, index, alignment, parsed) if program == "BP" else None
            if legacy:
                heading, rows = legacy
                parsed = alignment.CuePage(index, heading.number, heading.variant, tuple(row["time"] for row in rows),
                                           variant_source=heading.variant_source)
            if parsed:
                found.append(parsed)
            page_text = (page.extract_text(x_tolerance=1) or "") if has_shared_score_candidate else ""
            if legacy:
                headings[index] = [legacy[0]]
            elif page_headings := choreography_headings(positioned, page.width, alignment, parsed,
                                                         page_text=page_text):
                headings[index] = page_headings
        timelines, warnings = alignment._build_pdf_timelines(found)
        parsed_pages = {page.page_number: page for page in found}
        named_pages = sorted(headings)
        result = []
        for original in songs:
            song = score_recording(original, headings, program)
            recording = recording_identity(song)
            candidates = _source_timelines(song, timelines, parsed_pages)
            if not candidates and recording[2] in {"alternative", "combo45Alternative"}:
                shared = {page: heading for page, items in headings.items() for heading in items
                          if (heading.replacement or heading.through_block) and heading_matches_recording(heading, song)}
                primary = "combo45" if recording[2] == "combo45Alternative" else "standard"
                candidates = [timeline for timeline in timelines if pdf_recording_variant(timeline.variant) == primary
                              and set(shared).intersection(timeline.pages)]
            else:
                shared = {}
            pages = list(song.get("pdfPages", candidates[0].pages if len(candidates) == 1 else []))
            if pages and "pdfPages" not in song:
                while ((following := pages[-1] + 1) in words and following not in parsed_pages
                       and printed_recording_heading(words[following], pdf.pages[following - 1], alignment) == recording
                       and has_continuation_clock(words[following], pdf.pages[following - 1], alignment.parse_timestamp)):
                    pages.append(following)
            rows = _rows_on_pages(pdf, words, pages, alignment.parse_timestamp, program=program)
            through = {shared[page].through_block for page in pages if page in shared and shared[page].through_block}
            if len(through) == 1:
                final_block = through.pop()
                last = next((index for index, row in enumerate(rows)
                             if row.get("block", 0) > final_block), None)
                rows = rows[:last] if any(row.get("block") == final_block for row in rows[:last]) else []
            pinned = sorted({row["page"] for row in song.get("cues") or ()})
            if ("pdfPages" not in song and len(rows) >= 3 and pinned and
                    all(number in words and number not in parsed_pages for number in pinned)):
                # Some translations render a correct table with an unreadable
                # numbered heading. It must reproduce the complete known
                # track clock before its physical pages can replace the draft.
                translated = _rows_on_pages(pdf, words, pinned, alignment.parse_timestamp, program=program)
                if [row["time"] for row in translated] == [row["time"] for row in rows]:
                    pages, rows = pinned, translated
            valid = all(0 <= row["time"] <= song["duration"] for row in rows)
            valid = valid and all(a["time"] <= b["time"] for a, b in zip(rows, rows[1:]))
            repeats = unresolved_repeat_times(rows)
            expansion = []
            if valid and repeats and any("block" in row for row in rows):
                phrase_key = "_phraseCounts" if any("_phraseCounts" in row for row in rows) else "counts"
                heavy_score = bool(pages) and all(bodypump_heavy_footer(pdf.pages[number-1], words[number])
                                                 for number in pages)
                rows, expansion = expand_blocks(rows, song["duration"], phrase_key=phrase_key, heavy_score=heavy_score)
            sequence_references = []
            for row in rows:
                row.pop("_phraseCounts", None)
                if reference := row.pop("_sequenceReference", None):
                    sequence_references.append({"page": row["page"], "time": row["time"], "directive": reference})
            pending = unresolved_repeat_times(rows)
            status = "unresolved"
            if valid and rows:
                status = "needsExpansion" if pending else "review"
            result.append({"rows": rows, "pages": list(pages), "approved": False,
                           "status": status, "structuralRepeatTimes": repeats})
            if song["variant"] != original["variant"]:
                result[-1]["scoreVariant"] = song["variant"]
            if expansion:
                result[-1]["blockExpansion"] = expansion
            if sequence_references:
                result[-1]["sequenceReferences"] = sequence_references
            selected = set(song.get("pdfPages") or ())
            if song.get("pdfPage"):
                selected.add(song["pdfPage"])
            proposed = [(page, heading.title) for page, page_headings in headings.items() for heading in page_headings
                        if heading_matches_recording(heading, song) and (not selected or page in selected)]
            if proposed and len({normalized_function_title(title) for _, title in proposed}) == 1:
                page, title = proposed[0]
                result[-1]["sectionFunction"] = {"name": title, "page": page, "approved": False}
            # A timed course may have one untimed section. Verify the exact
            # numbered opening and its continuation pages, never the whole PDF.
            function = song.get("sectionFunction") or result[-1].get("sectionFunction") or {}
            opening = song.get("pdfPage") or function.get("page")
            if opening in headings and not rows and not candidates and has_track_narrative(words[opening]):
                matched_headings = [heading for heading in headings[opening]
                                    if heading.recording == recording and heading.variant_source != "ambiguous"]
                if len(matched_headings) == len(headings[opening]) == 1:
                    following = next((index for index in named_pages if index > opening
                                      and not any(heading.recording == recording for heading in headings[index])),
                                     len(pdf.pages) + 1)
                    related = set(range(opening, following))
                    related.update(index for index, items in headings.items()
                                   if any(heading.recording == recording for heading in items))
                    if all(index in words and len(words[index]) >= 12
                           and not has_printed_action_clock(words[index], pdf.pages[index - 1].width, alignment)
                           for index in related):
                        result[-1]["untimedScorePage"] = opening
            if function := song.get("sectionFunction"):
                heading = heading_for_song(song, headings.get(function["page"], ()))
                result[-1]["sectionFunctionCheck"] = check_section_function(song, heading)
        return len(pdf.pages), result, [*warnings, *reader.warnings]
