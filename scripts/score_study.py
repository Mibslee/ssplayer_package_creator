"""Make a private, source-linked study of a particular recording, independent of sport and language."""

import subprocess

import numpy as np
from PIL import Image, ImageDraw, ImageFont

from app_readiness import video_second
from score_clock import recording_rows, reference_pair
from score_evidence import export_score_pages
from subtitle_check import read_frame


def envelope(audio, duration, width):
    """Peak bins of the actual recording. Bound memory even for an entire class."""
    peaks = np.zeros(width)
    rate = 8000
    position = 0
    with subprocess.Popen(["ffmpeg", "-nostdin", "-v", "error", "-i", str(audio), "-map", "0:a:0",
                           "-ac", "1", "-ar", str(rate), "-f", "s16le", "-"], stdout=subprocess.PIPE) as proc:
        while block := proc.stdout.read(128 * 1024):
            samples = np.frombuffer(block, dtype="<i2").astype(np.float32)
            bins = ((position + np.arange(len(samples))) * (width / (duration * rate))).astype(int)
            np.maximum.at(peaks, bins.clip(0, width - 1), np.abs(samples))
            position += len(samples)
        if proc.wait() or not position:
            raise ValueError(f"Cannot decode audio for visual comparison: {audio.name}")
    return peaks / max(1, peaks.max()), position / rate


def timeline(audio, duration, cues, output):
    width = 1360
    levels, length = envelope(audio, duration, width)
    image = Image.new("RGB", (1440, 246), "#f1f5fb")
    draw = ImageDraw.Draw(image)
    font = ImageFont.load_default(size=17)
    draw.text((38, 10), "Recording (seconds)     |     Blue = cue     |     Red = block opening",
              fill="#183553", font=font)
    for pixel, peak in enumerate(levels):
        extent = round(56 * peak)
        draw.line((40 + pixel, 126 - extent, 40 + pixel, 126 + extent), fill="#718796")
    previous_label = -90
    for i, cue in enumerate(cues, start=1):
        if not 0 <= cue["time"] <= duration:
            continue
        x = 40 + int(cue["time"] / duration * width)
        block = cue.get("block")
        draw.line((x, 65 if block else 168, x, 196), fill="#c5213e" if block else "#1370c2",
                  width=3 if block else 2)
        if x - previous_label >= 56:
            draw.text((x, 49), f"#{i}", anchor="mm", font=font, fill="#103658")
            previous_label = x
    for tick in range(11):
        draw.text((40 + width * tick // 10, 218), f"{duration * tick / 10:.1f}", anchor="mm",
                  font=font, fill="#103658")
    image.save(output)
    return round(length, 5)


def study(args):
    from ssroutine import checked_pdf_path, read_json, require, same_source, source_selection, write_json

    review = read_json(args.review)
    plan = review["plan"]
    pairs = list(zip(plan["music"], review["tracks"], strict=True))
    require(1 <= args.track <= len(pairs), "Select the 1-based recording position, including alternatives.")
    song, record = pairs[args.track - 1]
    require(record.get("selection", source_selection(song)) == source_selection(song), "Recording changed. Reanalyze.")
    audio = same_source(song["file"], record["source"])
    duration = record["duration"]
    require(0 < duration <= 43200, "Invalid recording duration")
    proposal = record.get("cues") or {}
    printed = proposal.get("rows", [])
    clock = record.get("scoreClock")
    reference = None
    if clock and clock.get("mappedEnding") and (pair := reference_pair(clock, pairs)):
        reference = (pair[1].get("cues") or {}).get("rows")
    cues = recording_rows(printed, clock, reference_rows=reference)
    chapter = record.get("chapter") or {}
    targets = []
    for i, row in enumerate(cues, 1):
        target = video_second(chapter, row["time"])
        targets.append({"row": i, "trackTime": row["time"], "page": row["page"],
                        "candidateVideoTime": round(target, 4) if target is not None else None})
    pages = args.pages or sorted(set(proposal.get("pages", [])) | {r["page"] for r in cues}
                                 | set(song.get("pdfPages") or [])
                                 | {p for p in (song.get("pdfPage"), record.get("pdfOpeningPage"),
                                    (record.get("sectionFunction") or {}).get("page")) if p})
    output = args.output_dir
    require(not output.is_symlink() and (not output.exists() or output.is_dir() and not any(output.iterdir())),
            "Choose an empty study directory to keep evidence from different recordings separate.")
    output.mkdir(parents=True)
    result = {"program": plan["program"], "routine": plan["routine"], "position": args.track,
              "selection": source_selection(song), "title": song.get("title"),
              "audioSHA256": record["source"]["sha256"], "duration": duration, "sectionFunction": record.get("sectionFunction"),
              "candidateStatus": proposal.get("status"), "cuesApproved": proposal.get("approved") is True,
              "chapterApproved": chapter.get("approved") is True, "printedRows": printed, "targets": targets,
              "classEdition": record.get("classEdition"), "chapter": chapter, "scoreClock": clock,
              "structuralRepeatTimes": proposal.get("structuralRepeatTimes", []),
              "observations": [], "samples": []}
    if pages:
        source = same_source(checked_pdf_path(plan["pdf"]), review["pdf"]["source"])
        index = read_json(export_score_pages(source, pages, output / "score"))
        result["observations"].extend(index.get("warnings", []))
        result["pages"] = pages
        result["pdfSHA256"] = review["pdf"]["source"]["sha256"]
    else:
        result["observations"].append("没有定位到动作页。先看整谱缩略图，再用 --pages 指定物理页。")
    result["decodedSeconds"] = timeline(audio, duration, cues, output / "waveform.png")
    if not cues:
        result["observations"].append("尚无动作候选。读原页的时间轴、计时单位、图例和录音，逐段重建。")
    if abs(result["decodedSeconds"] - duration) > 0.25:
        result["observations"].append("解码长度与分析时长不同，核实片头、尾帧与录音版本。")
    if args.frames or args.find_clock:
        video = same_source(plan["video"], review["video"]["source"]) if plan.get("video") else None
        if not video or not chapter or chapter.get("start") is None or chapter.get("end") is None:
            result["observations"].append("缺少视频或章节，保留音乐和原谱观察。")
        else:
            result["videoSHA256"] = review["video"]["source"]["sha256"]
            if args.find_clock:
                from clock_probe import investigate
                try:
                    probe = investigate(audio, video, duration, chapter, args.audio_stream)
                    write_json(output / "clock.json", probe)
                    result["clockProbe"] = {k: v for k, v in probe.items() if k != "observations"}
                except (OSError, ValueError, subprocess.SubprocessError) as error:
                    result["observations"].append(f"音轨探查未完成，仍可使用原谱和画面核对。{error}")
        if args.frames and result.get("videoSHA256"):
            available = [row for row in targets if row["candidateVideoTime"] is not None]
            if available:
                indices = {0, len(available) // 2, len(available) - 1}
                points = [(available[i]["candidateVideoTime"], available[i]["row"]) for i in sorted(indices)]
            else:
                span = chapter["end"] - chapter["start"]
                points = [(chapter["start"] + span * fraction, None) for fraction in (0.10, 0.50, 0.90)]
            for index, (when, row) in enumerate(points, start=1):
                # Show the actual sampled instant. A chapter-only observation has no implied cue.
                at = max(0, min(when, review["video"]["duration"] - 0.10))
                name = f"sample-{index}.jpg"
                try:
                    with read_frame(video, at, 720) as picture:
                        picture.save(output / name, quality=92)
                except (OSError, subprocess.SubprocessError, ValueError) as error:
                    result["observations"].append(f"{at:.3f}s · 取帧失败 {error}")
                    continue
                result["samples"].append({"image": name, "videoTime": at, "candidateRow": row})
    write_json(output / "study.json", result)
    print(output.resolve() / "study.json")
