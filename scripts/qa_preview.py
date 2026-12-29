#!/usr/bin/env python3
"""Generate nine offline evidence cards from a verified .ssroutine file."""

from __future__ import annotations

import argparse
from bisect import bisect_left
from contextlib import ExitStack
from datetime import datetime
import hashlib
import json
from pathlib import Path
import re
import subprocess
import struct
import tempfile

import pypdfium2
from PIL import Image, ImageDraw, ImageFont, ImageOps

from bodypump import heavy_timeline_mismatches
from cover_artwork import inspect_music_artwork, prominent_qr
from delivery_policy import assess_delivery, class_recording_conditions, class_recording_findings, class_slot_label
from grit_evidence import check_grit_section_function, grit_song_key, grit_source_evidence
from grit_intervals import validate_interval_review
from media_analysis import (SAMPLE_POSITIONS, alignment_module, extract_cues, map_recordings, measure,
                            mismatched_rpm_parameters, original_peak_notice, probe, rpm_parameter_rows,
                            recheck_visual_action_clock, timing_failure_detail, timing_windows,
                            unresolved_repeat_times, video_info)
from qa_phone import (FONT_PATHS, PhonePreview, clock, clock_overlap_label, cycling_reading, level_rgb,
                      partial_clock_overlap, score_metadata, section_title, select_preview_tracks, timeline_sample,
                      video_position, wrapped_lines)
from report_html import write_html
from score_evidence import compare_assigned_rows, score_observations
from rpm_score import read_rpm_outros, rpm_outro_roster_issues
from ssroutine import (MAGIC, MAX_PACKAGE, RejectAudioEdit, check_class_template_sources, compatible_phrase_cue, consume, container_digest,
                       cycling_layout, grit_interval_proposals, read_class_template_document, read_manifest, require,
                       validate_manifest, muscle_growth_delivery_checks,
                       verify_source_chapter_limits)
from sprint_score import sprint_source_mismatches
from subtitle_check import inspect_screen_subtitles, read_frame, subtitle_summary
from package_revision import package_stem
from score_clock import recording_rows, reference_pair, timing_evidence, verify_recordings
from score_review import (check_source_corrections, reviewed_function_finding, reviewed_timeline_pages, reviewed_untimed,
                          unreviewed_rows, verify_timeline_recording)
from music_phrases import mismatched_printed_phrases, phrase_footer, misplaced_bound_phrases
from muscle_growth import PROGRAM as MUSCLE_GROWTH

SIZE = (1200, 810)
BACKGROUND = "#0b1521"
PANEL = "#162638"
PRIMARY = "#f4f6fb"
SECONDARY = "#b6c5d5"
ACCENT = "#75efc0"
WARNING = "#ffcc93"
STYLES = {
    "passed": ("通过", ACCENT, "#183833"),
    "conditional": ("资料受限", WARNING, "#3c2e24"),
    "failed": ("暂缓交付", "#ffa5a8", "#412730"),
}
CHECK_LABELS = {"contents": "包内资料", "audio": "音乐", "video": "视频定位", "subtitles": "字幕",
                "timeline": "动作时间线", "pdf": "原版波形图", "structure": "小节功能", "formats": "课型识别"}
TIMING_STATES = {"measured": "音画复测吻合", "review": "音画对位需复核", "unlocated": "未指定小节定位",
                 "approximate": "近似定位", "visuallyConfirmed": "按画面定位"}
def add_issue(report, check, detail):
    report["checks"][check]["issues"].append(detail)
    report["blockingIssues"].append(detail)


def add_condition(report, check, detail):
    report["checks"][check]["conditions"].append(detail)


def add_source_limitation(report, check, code, detail):
    add_condition(report, check, detail)
    report.setdefault("sourceLimitations", []).append({"check": check, "code": code, "detail": detail})


def delivery_display(manifest, report, *keys):
    selected = {key: report["checks"][key] for key in keys} if keys else report["checks"]
    outcome = assess_delivery(manifest, {**report, "checks": selected},
                              source_limited=report.get("sourceLimited", False))
    state = {"ready": "passed", "readyWithLimitations": "conditional", "blocked": "failed"}[outcome["status"]]
    if state == "conditional" and all(item["code"] == "supplementary_outro" for item in outcome["limitations"]):
        state = "passed"
    return state, outcome


def inspect_loudness(report):
    report["loudnessPolicy"] = "keepOriginalDynamics"
    for row in report["tracks"]:
        if row["decoded"] and row["durationMatches"]:
            if notice := original_peak_notice(section_title(row), row["truePeakDBTP"]):
                row["originalPeakAboveZero"] = True
                report.setdefault("advisories", []).append({"check": "audio", "detail": notice})


def check_state(report, *keys):
    checks = [report["checks"][key] for key in keys] if keys else report["checks"].values()
    if any(check["issues"] for check in checks):
        return "failed"
    if any(check["conditions"] for check in checks):
        return "conditional"
    return "passed"


def sections_for(tracks):
    return "、".join(dict.fromkeys(section_title(track) for track in tracks))


def review_cycling_columns(manifest, report):
    """Check what a coach can read in dedicated cells, including legacy notes."""
    layout = cycling_layout(manifest)
    if not layout:
        return
    sprint = layout == "load-tempo"
    hints = (r"\b(?:sprint|strength|power|tempo|load)\b" if sprint else
             r"(?:[↗↘↑●]|\b(?:1/2|3/4|1/1)\+?\s+[EMH]\b)")
    for song in manifest["music"]:
        rows = song.get("cues") or []
        if not rows or any(cycling_reading(c, sprint=sprint)[0] for c in rows):
            continue
        candidates = [c for c in rows if re.search(hints, c.get("action", ""), re.I)]
        if len(candidates) >= 2:
            report["advisories"].append({"check": "timeline", "code": "emptyCyclingColumns",
                "detail": f"{song['section']} 动作里有骑行参数线索，专用列却全部为空。核对分栏、原谱图例和实际预览，"
                          "把有依据的参数移入对应字段，保留休息行和未标值的空格。"})


def audit_assigned_pages(pdf, manifest, report):
    """Independently cross-check delivered pages, including unrecognized score editions."""
    songs = manifest["music"]
    assigned = {row["page"] for song in songs for row in song.get("cues", ())}
    suspect, tables, headings = score_observations(pdf, assigned)
    if suspect:
        report["advisories"].append({"check": "pdf", "code": "possibleAdvertisement", "pages": suspect,
            "detail": "原谱可能含推广或联系方式。核对页眉、正文、批注及二维码，并保留正式署名和课程信息。物理页 "
                      + "、".join(map(str, suspect))})
    for song in songs:
        reviewed = reviewed_timeline_pages(song, manifest["pdf"])
        for page in sorted({c["page"] for c in song.get("cues", ())} - set(reviewed)):
            prefix = f"{song['section']} · p{page}"
            if page in headings and not any(c.get("block") for c in song["cues"] if c["page"] == page):
                report["advisories"].append({"check": "timeline", "code": "printedGroupHeading",
                    "detail": prefix + " 有多个分组标题。核对分栏、课型与实际录音，确认是否需要分组。"})
            if page not in tables:
                continue
            misplaced, missing = compare_assigned_rows(song, page, tables[page])
            if misplaced:
                points = "、".join(clock(t) for t in misplaced)
                if (not any(c.get("block") for c in song["cues"]) and len(misplaced) >= 2
                        and song.get("timelineLayout") != "continuous"):
                    add_condition(report, "timeline", f"{prefix} 多个编号单元与录音时点吻合，成品未分组（{points}）。"
                                  "核实引入、组间转换和实际录音，补上分组或记录本页复核依据。")
                else:
                    report["advisories"].append({"check": "timeline", "code": "checkGroupStarts",
                        "detail": f"{prefix} 核实编号单元起点（{points}）和实际编排。"})
            if missing:
                points = "、".join(clock(t) for t in missing[:6])
                report["advisories"].append({"check": "timeline", "code": "checkPrintedClocks",
                    "detail": f"{prefix} 复核成品未对应的印刷时点（{points}），尤其是末组、勘误或不同剪辑。"})


def missing_printed_cue_times(source_rows, packaged_rows):
    recorded = {}
    for cue in packaged_rows:
        recorded.setdefault(cue.get("page"), []).append(cue["time"])
    for times in recorded.values():
        times.sort()
    missed = []
    for cue in source_rows:
        time = cue["time"]
        times = recorded.get(cue.get("page"), [])
        index = bisect_left(times, time - 0.5)
        if index == len(times) or times[index] > time + 0.5:
            missed.append(time)
    return sorted(set(missed))


def mismatched_action_counts(source_rows, packaged_rows):
    sources = {}
    for cue in source_rows:
        sources.setdefault((cue["page"], cue["time"], cue["action"]), []).append(cue)
    mismatches = []
    for cue in packaged_rows:
        same_action = sources.get((cue["page"], cue["time"], cue["action"]), [])
        if len(same_action) == 1 and (printed := same_action[0].get("actionRows")):
            if actual := cue.get("actionRows"):
                if actual != printed:
                    mismatches.append(cue["time"])
            elif [row["actionLine"] for row in printed] != list(range(len(cue["action"].splitlines()))):
                # Simple one-count-per-line arrangements can use the reader's
                # ordinary presentation; headings and skipped lines need the
                # actual association to keep the coach's counts aligned.
                mismatches.append(cue["time"])
    return mismatches


def missing_printed_columns(source_rows, packaged_rows):
    """Find actual omitted information where the source and delivered action agree."""
    source = {}
    for cue in source_rows:
        source.setdefault((cue["page"], cue["time"], " ".join(cue["action"].split())), []).append(cue)
    findings = []
    for cue in packaged_rows:
        candidates = source.get((cue["page"], cue["time"], " ".join(cue["action"].split())), ())
        if len(candidates) != 1:
            continue
        printed = candidates[0]
        for field in ("counts", "repetitions", "musicPhraseCounts"):
            if printed.get(field) and not cue.get(field):
                if field == "musicPhraseCounts":
                    value = phrase_footer(printed[field])
                    if (cue.get("music") or "").split("\n")[-1] == value:
                        continue
                    # Older scores stored a single music phrase as counts.
                    # Do not consume a real action count or forgive missing REPS.
                    if not printed.get("counts") and cue.get("counts") == value:
                        continue
                findings.append((cue["page"], cue["time"], field))
    return findings


def missing_rpm_details(source_rows, packaged_rows):
    evidence = rpm_parameter_rows(source_rows, packaged_rows)
    missing = []
    for cue in packaged_rows:
        expected = evidence.get((cue["page"], cue["time"]), {})
        fields = [field for field in (expected.get("cycling") or {}) if field not in (cue.get("cycling") or {})]
        if expected.get("level") and not cue.get("level"):
            fields.append("level")
        if fields:
            missing.append((cue["page"], cue["time"], fields))
    return missing


def action_text_review_points(source_rows, packaged_rows):
    """Surface differences without forcing a model's verified reading into OCR text."""
    source = {}
    actual = {}
    for row in source_rows:
        source.setdefault((row["page"], row["time"]), []).append(row)
    for row in packaged_rows:
        actual.setdefault((row["page"], row["time"]), []).append(row)
    findings = []
    for (page, second), printed in source.items():
        delivered = actual.get((page, second), ())
        if len(printed) != 1 or len(delivered) != 1:
            continue
        left, right = printed[0]["action"], delivered[0]["action"]
        if " ".join(left.split()).casefold() != " ".join(right.split()).casefold():
            findings.append({"page": page, "trackSecond": second, "sourceAction": left, "deliveredAction": right})
    return findings


def readable_untimed_score(pdf, tracks):
    """Corroborate an explicitly limited course against its readable original."""
    import pdfplumber

    opening_pages = {track["pdfPage"] for track in tracks}
    if not opening_pages or None in opening_pages:
        return False
    clock = re.compile(r"\b\d{1,3}\s*[:：.]\s*[0-5]\d\b"
                       r"|\b\d+\s*(?:secs?(?:onds?)?|mins?(?:utes?)?)\b"
                       r"|\d+\s*(?:分钟|秒钟|分\s*\d|秒)"
                       r"|\bDURATION\b|时长", re.I)
    with pdfplumber.open(pdf) as document:
        for page_number, page in enumerate(document.pages, 1):
            content = (page.extract_text() or "").strip()
            if (not content and (page_number != 1 or page_number in opening_pages)) or clock.search(content):
                return False
    return True


def source_files(package, work, sealed_copy=None):
    before = package.stat()
    require(before.st_size <= MAX_PACKAGE, "Package too large")
    with ExitStack() as stack:
        stream = stack.enter_context(package.open("rb"))
        encoded, manifest = read_manifest(stream)
        mirror = stack.enter_context(sealed_copy.open("xb")) if sealed_copy else None
        if mirror:
            mirror.write(MAGIC + struct.pack(">I", len(encoded)) + encoded)
        full_digest = container_digest(encoded)
        paths = []
        for index, asset in enumerate(validate_manifest(manifest)):
            path = work / f"{index}.{asset['ext']}"
            with path.open("xb") as destination:
                consume(stream, asset, destination=destination, package_digest=full_digest, mirror=mirror)
            paths.append(path)
        require(not stream.read(1), "Trailing data in package")
    after = package.stat()
    require((before.st_ino, before.st_size, before.st_mtime_ns) ==
            (after.st_ino, after.st_size, after.st_mtime_ns), "Package changed during inspection")
    music_count = len(manifest["music"])
    others = iter(paths[music_count:])
    optional = {key: next(others) for key in ("video", "pdf", "cover", "classTemplatesFile") if manifest.get(key)}
    return (manifest, paths[:music_count], optional, after.st_size,
            full_digest.hexdigest(), hashlib.sha256(encoded).hexdigest())


def inspect_tracks(manifest, paths, optional):
    alignment = alignment_module() if optional.get("video") else None
    expected_cover = optional["cover"].read_bytes() if "cover" in optional else None

    def inspect(item):
        song, path = item
        measured = {}
        try:
            loudness, peak = measure(path)
            duration, _ = probe(path, "audio")
            measured.update(lufs=loudness, truePeakDBTP=peak, decoded=True, measuredDuration=duration,
                            durationMatches=abs(duration - song["duration"]) <= 0.25)
        except (ValueError, OSError, subprocess.SubprocessError):
            measured.update(decoded=False)
        try:
            artwork_problem = inspect_music_artwork(path, expected_cover)
        except (ValueError, OSError):
            artwork_problem = "unreadable"
        chapter = song.get("chapter")
        overlap = partial_clock_overlap(chapter)
        try:
            timing = timing_windows(song, path, optional["video"], alignment) if chapter else {"status": "unlocated", "windows": []}
        except (ValueError, OSError):
            timing = {"status": "review", "windows": []}
        rows = len(song.get("cues") or [])
        if overlap:
            timing["partialClockOverlap"] = overlap
        elif timing["status"] == "visuallyConfirmed" and not (chapter or {}).get("clockAnchors"):
            proof = recheck_visual_action_clock(song, path, optional["video"], alignment)
            if proof:
                timing["recoverableActionSeek"] = proof
        return {"program": manifest["program"], "section": song["section"], "variant": song["variant"],
                "classDurationMinutes": song.get("classDurationMinutes"), "title": song.get("title"),
                "duration": song["duration"], "pdfPage": song.get("pdfPage")
                or (song["cues"][0]["page"] if rows else None), "cueRows": rows,
                "timelineLayout": song.get("timelineLayout"),
                "blockTitles": [cue["blockTitle"] for cue in (song.get("cues") or []) if "blockTitle" in cue],
                "sectionFunction": song.get("sectionFunction"), "chapter": chapter,
                "artworkProblem": artwork_problem,
                "sourceVariantWithoutVideo": song.get("sourceVariantWithoutVideo"),
                "sourceWithoutChapter": song.get("sourceWithoutChapter"),
                "visualClockSightings": song.get("visualClockSightings"),
                "sourceChapterReview": song.get("sourceChapterReview"), **measured, **timing}

    return map_recordings(inspect, zip(manifest["music"], paths))


class Card:
    def __init__(self, header, footer, font_path):
        self.image = Image.new("RGB", SIZE, BACKGROUND)
        self.draw = ImageDraw.Draw(self.image)
        self.font_path = font_path
        if header:
            self.text(48, 36, "SSplayer   /   离线资源包质检", 25, ACCENT)
            self.text(48, 83, header, 51)
            self.draw.line((48, 153, 1152, 153), fill=PANEL, width=3)
        if footer:
            self.text(48, 758, footer, 22, SECONDARY)

    def font(self, size):
        return ImageFont.truetype(self.font_path, size) if self.font_path else ImageFont.load_default(size=size)

    def text(self, x, y, value, size=31, color=PRIMARY, limit=1104):
        value = " ".join(str(value).split())
        font = self.font(size)
        while len(value) > 1 and self.draw.textlength(value, font=font) > limit:
            value = value[:-2].rstrip() + "…"
        self.draw.text((x, y), value, font=font, fill=color)

    def status(self, state, y, x=None, marker_only=False):
        name, color, background = STYLES[state]
        width = 58 if marker_only else int(self.draw.textlength(name, font=self.font(24))) + 62
        x = 1152 - width if x is None else x
        self.draw.rounded_rectangle((x, y, x + width, y + 43), 10, fill=background)
        left, top = x + 15, y + 10
        if state == "passed":
            self.draw.line(((left, top + 12), (left + 7, top + 19), (left + 21, top + 4)), fill=color, width=4)
        elif state == "conditional":
            self.draw.line(((left + 10, top + 2), (left + 10, top + 12)), fill=color, width=4)
            self.draw.ellipse((left + 8, top + 16, left + 12, top + 20), fill=color)
        else:
            self.draw.line(((left + 3, top + 4), (left + 19, top + 20)), fill=color, width=4)
            self.draw.line(((left + 19, top + 4), (left + 3, top + 20)), fill=color, width=4)
        if not marker_only:
            self.text(x + 43, y + 7, name, 24, color)

    def rows(self, values, *, top=180):
        columns = 2 if len(values) > 10 else 1
        width = 520 if columns == 2 else 1070
        visible = values[:20]
        for index, (label, detail) in enumerate(visible):
            column, row = divmod(index, 10)
            x, y = 48 + column * 552, top + row * 51
            self.draw.rounded_rectangle((x, y, x + width, y + 43), 8, fill=PANEL)
            self.text(x + 13, y + 7, label, 23, ACCENT, 170)
            self.text(x + 177, y + 7, detail, 23, PRIMARY, width - 195)
        if len(values) > len(visible):
            self.text(50, top + 521, f"另有 {len(values) - len(visible)} 项，见完整报告", 24, SECONDARY)

    def media(self, image, box=(48, 180, 1104, 515)):
        if image:
            x, y, width, height = box
            fitted = ImageOps.contain(image.convert("RGB"), (width, height), Image.Resampling.LANCZOS)
            self.image.paste(fitted, (x + (width - fitted.width) // 2, y + (height - fitted.height) // 2))


def file_size(size):
    for unit, scale in (("GB", 1_000_000_000), ("MB", 1_000_000), ("KB", 1_000)):
        if size >= scale:
            number = f"{size / scale:.2f}".rstrip("0").rstrip(".")
            return f"{number} {unit}"
    return f"{size} B"


def routine_overview(card, title, manifest, files, report):
    card.text(48, 36, "SSplayer   /   离线资源包质检", 25, ACCENT)
    card.draw.line((48, 88, 1152, 88), fill=PANEL, width=2)
    card.draw.rounded_rectangle((48, 117, 428, 551), 18, fill=PANEL)
    cover_status = "未附封面"
    if path := files.get("cover"):
        try:
            with Image.open(path) as source:
                expected = "JPEG" if manifest["cover"]["ext"] == "jpg" else "PNG"
                require(source.format == expected and all(1 <= value <= 8192 for value in source.size),
                        "Cover content, extension or dimensions do not match the App format")
                card.media(ImageOps.exif_transpose(source), (60, 129, 356, 410))
                cover_status = None
        except (ValueError, OSError, Image.DecompressionBombError):
            add_issue(report, "contents", "封面无法解码，或图片格式、尺寸不符合 App 要求。")
            cover_status = "封面需修正"
    if cover_status:
        card.draw.text((238, 334), cover_status, font=card.font(32), anchor="mm",
                       fill=WARNING if "cover" in files else SECONDARY)

    display_name = manifest.get("routineName") or title
    title_width = card.draw.textlength(display_name, font=card.font(78))
    title_size = max(36, min(78, int(78 * 684 / max(title_width, 1))))
    card.text(466, 127, display_name, title_size, limit=686)
    project = manifest.get("projectName")
    if project or display_name != title:
        card.text(466, 202, " · ".join(dict.fromkeys(filter(None, (project, title)))), 25, SECONDARY, limit=686)
    released = report["releaseDate"]
    release_label = f"发行 {released.replace('Q', ' Q')}" if released else "发行时间待核对"
    meta = [release_label, f"包版本 {manifest.get('revisionLabel', manifest['revision'])}"]
    picture = report.get("videoInfo")
    if picture:
        meta.append("视频 " + clock(picture["duration"]))
    card.text(466, 234 if project or display_name != title else 214, " · ".join(meta), 25, SECONDARY, limit=686)

    card.draw.rounded_rectangle((466, 271, 845, 392), 17, fill=PANEL)
    card.text(488, 286, "资源包大小", 24, SECONDARY)
    card.text(488, 321, file_size(report["bytes"]), 55, limit=335)
    state, outcome = delivery_display(manifest, report)
    status_label, status_color, status_background = STYLES[state]
    card.draw.rounded_rectangle((861, 271, 1152, 392), 17, fill=status_background)
    card.text(885, 286, "交付验收", 24, status_color)
    card.status(state, 327, x=870, marker_only=True)
    card.text(918, 325, "可交付" if state == "passed" else status_label, 39, status_color, limit=223)
    if state == "passed" and outcome["limitations"]:
        card.text(885, 365, "附加收尾曲见说明", 17, status_color, limit=247)

    if picture:
        codec = {"hevc": "H.265", "h264": "H.264"}.get(picture["codec"], picture["codec"].upper())
        video = f"{picture['width']}×{picture['height']} · {codec}"
        details = f"{file_size(picture['bytes'])} · 平均 {picture['bitrateKbps']:,} kb/s"
        subtitles, screen = subtitle_summary(picture, report["screenSubtitles"])
    else:
        video = "视频待核对" if "video" in files else "未附视频"
        details = None
        subtitles = "视频无法读取" if "video" in files else "未附视频，不适用"
        screen = None
    card.text(466, 426, "视频", 26, ACCENT)
    card.text(561, 421, video, 33, limit=591)
    if details:
        card.text(561, 463, details, 25, SECONDARY, limit=591)

    tracks = report["tracks"]
    music = [f"{len(tracks)} 首"]
    if all(row["decoded"] for row in tracks):
        music.append(clock(sum(row["measuredDuration"] for row in tracks)))
    music.append(file_size(sum(song["asset"]["bytes"] for song in manifest["music"])))
    original = "未附原谱"
    if pdf := manifest.get("pdf"):
        pages = report.get("pdfPageCount")
        page_label = f"{pages} 页" if pages else "待核对"
        original = f"{page_label} · {file_size(pdf['asset']['bytes'])}"
    for y, label, value in ((519, "字幕", subtitles), (585, "音乐", " · ".join(music)),
                            (651, "原谱", original)):
        card.draw.line((466, y - 15, 1152, y - 15), fill=PANEL, width=2)
        card.text(466, y + 2, label, 26, ACCENT)
        card.text(561, y, value, 26, limit=591)
        if label == "字幕" and screen:
            card.text(561, y + 28, screen, 22, SECONDARY, limit=591)

    card.text(48, 578, "制作者", 23, SECONDARY)
    card.text(48, 605, report["credit"] or "未署名", 30, limit=380)
    card.text(48, 650, report["madeAtLabel"], 23, SECONDARY)
    card.text(48, 676, report["madeAt"][:19].replace("T", " "), 28, limit=380)
    card.draw.line((48, 729, 1152, 729), fill=PANEL, width=2)


def opening_preview(path, page):
    with pypdfium2.PdfDocument(path) as document:
        require(1 <= page <= len(document), "Opening page out of range")
        source = document[page - 1]
        try:
            bitmap = source.render(scale=1.5)
            try:
                return bitmap.to_pil().copy()
            finally:
                bitmap.close()
        finally:
            source.close()


def measured_offsets(track):
    return {sample["position"]: sample["offsetMS"] for sample in track["windows"]}


def video_seek_card(card, routine, pair, files, report, *, layout=None):
    picture = report.get("videoInfo")
    song, track = pair or (None, None)
    position = None
    frame = None
    absent = "包中没有视频" if "video" not in files else "视频信息无法读取"
    if picture:
        position = video_position(song, track, picture["duration"])
        try:
            frame = read_frame(files["video"], position.source_seconds, 880)
        except (ValueError, OSError):
            add_issue(report, "video", "包内视频的抽查帧无法解码。")
            absent = "视频帧解码需复查"
    phone = PhonePreview(card, routine, section_title(song) if song else None,
                         "Video" if layout else "视频", 0,
                         frame=frame, unavailable_video=None if frame else absent, english=bool(layout))
    if frame and position:
        if position.uses_music_clock and song.get("cues"):
            phone.timeline(song["cues"], position.local_seconds, layout=layout,
                           presentation=song.get("timelineLayout"), music_range=position.music_range)
        elif track and track["status"] == "review":
            phone.empty("音画对位需复核", "画面取自包内声明的章节")
        elif not track:
            phone.empty("整课视频", "包内没有指定小节入口")
        elif not position.uses_music_clock:
            phone.empty("按视频章内时间预览")
        else:
            phone.empty("缺少可用动作时间线")
        phone.transport(position.local_seconds, position.local_duration)
    else:
        phone.empty("仍可播放音乐和排课")
        card.text(511, 160, absent, 41)
        return None

    card.text(511, 143, section_title(song) if song else "整课视频", 24, ACCENT)
    title = (song.get("title") or song["section"]) if song else routine
    card.text(511, 181, title, 40, limit=620)
    state = track["status"] if track else "unlocated"
    state_label = "视频与音乐部分对齐" if position.music_range and state != "review" else TIMING_STATES[state]
    card.text(511, 247, state_label, 26, WARNING if state == "review" else SECONDARY)
    label = "小节内时间" if position.uses_music_clock else "视频章内时间" if track else "全片时间"
    for x, title, value in ((511, label, clock(position.local_seconds)),
                            (835, "整课取帧时间", clock(position.source_seconds))):
        card.draw.rounded_rectangle((x, 303, x + 300, 420), 15, fill=PANEL)
        card.text(x + 20, 319, title, 23, SECONDARY)
        card.text(x + 20, 353, value, 42)
    if track:
        chapter = track["chapter"]
        card.text(511, 445, f"整课章节  {clock(chapter['start'])} – {clock(chapter['end'])}", 26)
        if overlap := partial_clock_overlap(chapter):
            card.text(511, 496, f"音乐对齐  {clock_overlap_label(overlap['trackStart'], overlap['trackEnd'])}", 25)
            card.text(511, 536, f"视频对齐  {clock_overlap_label(overlap['videoStart'], overlap['videoEnd'])}", 25)
            card.text(511, 584, "范围内可跟随并跳转视频，范围外动作保留音乐时间。", 23, SECONDARY, limit=624)
        elif packet_clock := track.get("packetClock"):
            card.text(511, 516, "完整音频流与音频包时间戳一致", 25, SECONDARY, limit=624)
            card.text(511, 565, f"已核对 {packet_clock['packetsVerified']:,} 个音频包", 29, limit=624)
        elif state in {"measured", "review"}:
            windows = measured_offsets(track)
            card.text(511, 516, "音画偏差（毫秒）", 25, SECONDARY)
            positions = sorted(windows) if len(windows) == 3 else [part for part, _ in SAMPLE_POSITIONS]
            for index, (fraction, (_, name)) in enumerate(zip(positions, SAMPLE_POSITIONS)):
                x = 511 + index * 210
                card.draw.line((x, 562, x + 177, 562), fill="#304458", width=2)
                card.text(x, 578, f"{name} {fraction:.0%}", 22, SECONDARY)
                deviation = windows.get(fraction)
                card.text(x, 610, f"{deviation:+.1f}" if deviation is not None else "未测得", 29,
                          ACCENT if state == "measured" else WARNING)
    return position


def action_timeline_card(card, routine, pair, video_pair, position, tracks, *, layout=None):
    if not pair:
        phone = PhonePreview(card, routine, None, "音乐", 0)
        phone.empty("本包未附动作时间线")
        card.text(511, 160, "本包未提供动作时间线", 36)
        card.text(511, 215, "音乐仍可按小节播放和排课。", 23, SECONDARY)
        pages = sum(bool(row["pdfPage"]) for row in tracks)
        if pages:
            card.text(511, 256, f"{pages} 首可从「波形图」查看原谱", 27, SECONDARY)
        return None
    song, _ = pair
    rows = song["cues"]
    linked = pair == video_pair and position is not None and position.uses_music_clock
    at = position.local_seconds if linked else timeline_sample(song)
    phone = PhonePreview(card, routine, section_title(song), "Music" if layout else "音乐", 0,
                         english=bool(layout))
    focus = phone.timeline(rows, at, layout=layout, presentation=song.get("timelineLayout"))
    phone.transport(at, song["duration"])
    cue = rows[focus] if focus is not None else rows[0]
    card.text(511, 143, section_title(song), 24, ACCENT)
    card.text(511, 181, song.get("title") or song["section"], 40, limit=620)
    clock_label = "Track" if layout else "小节内"
    card.text(511, 253, f"{clock_label} {clock(at)}  /  {clock(song['duration'])}", 28)
    if linked:
        card.text(511, 295, "Same time as the video preview" if layout else "与视频定位预览为同一时点",
                  23, SECONDARY)
    card.draw.rounded_rectangle((511, 353, 1135, 663), 15, fill=PANEL)
    caption = (("Current cue" if focus is not None else "First cue") if layout
               else ("当前动作" if focus is not None else "首个动作"))
    card.text(535, 374, f"{caption}   {clock(cue['time'])}", 26, ACCENT)
    y = 432
    for line in wrapped_lines(card.draw, cue["action"], card.font(26), 573, 3 if layout else 5):
        card.text(535, y, line, 26, limit=573)
        y += 33
    if layout:
        sprint = layout == "load-tempo"
        columns, _ = cycling_reading(cue, sprint=sprint)
        fields = ((535, "Load", "resistance", 216), (770, "Tempo", "pace", 330)) if sprint else (
            (535, "Resistance", "resistance", 217), (770, "Pace", "pace", 202), (984, "PI", "intensity", 120))
        for x, label, key, width in fields:
            card.text(x, 536, label, 19, SECONDARY)
            card.text(x, 568, columns.get(key) or "—", 23,
                      ACCENT if label in {"Load", "PI"} and columns.get(key) else PRIMARY, limit=width)
        if not sprint and (color := level_rgb(cue)):
            card.draw.rounded_rectangle((1118, 530, 1124, 603), 3, fill=color)
    details = [f"Score p. {cue['page']}" if layout else f"原谱第 {cue['page']} 页"]
    if counts := score_metadata(cue.get("counts")):
        details.append(counts if layout else f"{counts} 拍")
    if repetitions := score_metadata(cue.get("repetitions")):
        details.append(f"REPS {repetitions}")
    card.text(535, 620, "  ·  ".join(details), 23, SECONDARY, 573)
    with_cues = sum(row["cueRows"] > 0 for row in tracks)
    total = sum(row["cueRows"] for row in tracks)
    coverage = f"{with_cues} tracks · {total} cues" if layout else f"{with_cues} 首 · 共 {total} 条动作"
    card.text(511, 693, coverage, 24, SECONDARY)
    return at, cue["page"]


def original_pdf_card(card, routine, timeline, cue_position, files, pages, with_pages, report):
    at, cue_page = cue_position or (0, None)
    preferred = {**timeline[1], "pdfPage": cue_page} if timeline and cue_page else None
    samples = []
    for row in (preferred, *[with_pages[index] for index in (0, len(with_pages) // 2, -1) if with_pages]):
        if row and all(row["pdfPage"] != item["pdfPage"] for item in samples):
            samples.append(row)
    lead = samples[0] if samples else None
    page = lead["pdfPage"] if lead else 1
    phone = PhonePreview(card, routine, section_title(lead) if lead else None, "音乐", 1)
    if not pages:
        detail = "原谱需复查" if "pdf" in files else "包中没有原谱"
        phone.empty(detail)
        card.text(511, 160, detail, 40)
        return
    try:
        phone.pdf(opening_preview(files["pdf"], page), page, pages)
        if lead:
            phone.transport(at, lead["duration"])
        card.text(511, 143, section_title(lead) if lead else "原谱", 24, ACCENT)
        card.text(511, 181, f"第 {page} 页  /  共 {pages} 页", 40)
        card.text(511, 251, f"包内已标注 {len(with_pages)} 个小节入口", 24, SECONDARY)
        for index, row in enumerate(samples[1:]):
            x = 511 + index * 210
            card.media(opening_preview(files["pdf"], row["pdfPage"]), (x, 326, 190, 272))
            card.text(x, 626, f"{section_title(row)} · 第 {row['pdfPage']} 页", 22, limit=200)
    except (ValueError, OSError, pypdfium2.PdfiumError):
        add_issue(report, "pdf", "原谱抽查页无法渲染。")
        phone.empty("原谱需修正")
        card.text(511, 160, "原谱需修正", 40, WARNING)


def screenshot_cards(manifest, files, report, font_path):
    tracks = report["tracks"]
    art = f"{manifest['program']} {manifest['routine']}"
    chapter_set = [entry for entry in tracks if entry["chapter"]]
    measured = sum(entry["status"] == "measured" for entry in tracks)
    partial = sum(bool(entry.get("partialClockOverlap")) for entry in tracks)
    with_pages = [entry for entry in tracks if entry["pdfPage"]]
    with_cues = sum(entry["cueRows"] for entry in tracks)
    marker = report["sha256"][:12]
    def decorate(panel, y, *keys, reason_x=48, show_note=True):
        state, outcome = delivery_display(manifest, report, *keys)
        panel.status(state, y)
        notes = outcome["blockers"] or outcome["limitations"]
        if notes and show_note:
            prefix = f"{len(notes)} 项 · " if len(notes) > 1 else ""
            color = SECONDARY if state == "passed" else WARNING
            panel.text(reason_x, 724, prefix + notes[0]["detail"], 21, color, 1152 - reason_x)

    def card(number, title):
        return Card(title, f"{number:02d} / 09     {art}     SHA-256 {marker}", font_path)

    def preview_card(number, title):
        preview = card(number, None)
        preview.text(48, 30, title, 48)
        preview.draw.line((48, 96, 1152, 96), fill=PANEL, width=2)
        return preview

    counts = card(2, "包内资料")
    picture = report.get("videoInfo")
    pages = report.get("pdfPageCount")
    video_format = (f"{picture['width']}×{picture['height']} · {picture['codec'].upper()} · {picture['bitrateKbps']:,} kb/s"
                    if picture else "待核对" if "video" in files else "未附视频")
    caption = "未附视频，不适用"
    if picture:
        caption_parts = subtitle_summary(picture, report["screenSubtitles"])
        caption = " · ".join(caption_parts)
    templates = report.get("classTemplates", [])
    template_rows = [("排课模板", f"{len(templates)} 套 · " + " / ".join(t["name"] for t in templates))] if templates else []
    video_chapters = f"{len(chapter_set)} 个 · 实测吻合 {measured} 个"
    if partial:
        video_chapters += f" · 已声明部分对齐 {partial} 个"
    counts.rows([("音乐", f"{len(tracks)} 首"), ("视频", video_format), ("字幕", caption),
                 ("原谱", f"{pages} 页" if pages else "待核对" if "pdf" in files else "未附原谱"),
                 ("封面", "已包含" if "cover" in files else "App 会用占位图"),
                 ("视频定位", video_chapters),
                 ("原谱入口", f"{len(with_pages)} 个物理页入口"),
                 ("小节功能", f"{sum(bool(row['sectionFunction']) for row in tracks)} / {len(tracks)} 首已有定义"),
                 *template_rows,
                 ("动作", f"{with_cues} 条"),
                 ("完整性", f"{report['bytes']:,} 字节 · 所有载荷 SHA-256 已核对")])
    decorate(counts, 85, "contents", "subtitles")
    yield "02-inventory.png", counts.image

    names = {"standard": "正曲", "alternative": "替换", "bonus": "加曲"}
    music = card(3, "曲目与小节功能")
    music_rows = []
    for row in tracks:
        label = f"{row['section']}  {names.get(row['variant'], row['variant'])}"
        detail = f"{clock(row['duration'])}   {row['title'] or row['section']}"
        if function := row["sectionFunction"]:
            checked = row.get("sectionFunctionCheck")
            status = " · 需人工复核" if checked == "manual" else " · 与原谱矛盾" if checked == "contradiction" else ""
            detail = f"{function['name']} · 第 {function['page']} 页{status} · {detail}"
        music_rows.append((label, detail))
    music.rows(music_rows)
    decorate(music, 85, "audio", "structure")
    yield "03-track-list.png", music.image

    video_pair, timeline_pair = select_preview_tracks(manifest["music"], tracks)
    video = preview_card(4, "视频定位")
    layout = cycling_layout(manifest)
    position = video_seek_card(video, art, video_pair, files, report, layout=layout)
    decorate(video, 33, "video", reason_x=511)
    yield "04-video-seek.png", video.image

    timing = card(5, "音乐与视频时钟复测")
    if picture and measured:
        timing.text(48, 695, "逐包同钟或前／中／尾窗口 · 实测证据与包内定位对应", 23, SECONDARY)
    elif picture and partial:
        timing.text(48, 695, "部分对齐按包内声明展示可跟随视频的音乐时间范围。", 23, SECONDARY)
    timing_rows = []
    for row in tracks if picture else ():
        values = " / ".join(f"{window['offsetMS']:+.1f}" for window in row["windows"])
        if row.get("sourceVariantWithoutVideo"):
            result = "备选录音 · 仅音乐"
        elif row.get("sourceWithoutChapter"):
            result = "保留音乐与原谱 · 未附可靠视频定位"
        elif row.get("supplementary") and not row["chapter"]:
            result = "收尾曲 · 仅音乐"
        elif overlap := row.get("partialClockOverlap"):
            result = "部分对齐  " + clock_overlap_label(overlap["trackStart"], overlap["trackEnd"])
        elif proof := row.get("packetClock"):
            result = f"逐包同钟 · {proof['packetsVerified']:,} 个"
        elif row.get("recoverableActionSeek"):
            result = "可校准 · 待更新包内证据"
        elif row.get("visualClockSightings"):
            result = "视频章节已核实 · 动作仅供参照" if row["cueRows"] else "视频章节已核实"
        else:
            result = TIMING_STATES[row["status"]]
        timing_rows.append((section_title(row), values + " ms" if values else result))
    timing.rows(timing_rows or [("时钟复测", "本包未提供可复测的视频。")])
    decorate(timing, 85, "video", show_note=bool(delivery_display(manifest, report, "video")[1]["blockers"]))
    yield "05-timing.png", timing.image

    cues = preview_card(6, "Action Timeline" if layout else "动作时间线")
    cue_position = action_timeline_card(cues, art, timeline_pair, video_pair, position, tracks,
                                        layout=layout)
    if not layout:
        decorate(cues, 33, "timeline", reason_x=511)
    yield "06-action-timeline.png", cues.image

    pdf = preview_card(7, "原版波形图")
    original_pdf_card(pdf, art, timeline_pair, cue_position, files, pages, with_pages, report)
    decorate(pdf, 33, "pdf", reason_x=511)
    yield "07-source-pdf.png", pdf.image

    volume = card(8, "音乐响度与峰值")
    level_rows = []
    for row in tracks:
        detail = (f"{row['lufs']:.1f} LUFS    {row['truePeakDBTP']:.1f} dBTP"
                  if row["decoded"] else "解码或测量需复核")
        if row.get("originalPeakAboveZero"):
            detail += " · 原峰值保留"
        level_rows.append((section_title(row), detail))
    volume.text(43, 172, "原音乐保持不变 · 峰值仅记录 · 调整在 App 的 Mix「歌单响度一致化」", 20, SECONDARY)
    volume.rows(level_rows, top=204)
    decorate(volume, 85, "audio")
    yield "08-loudness.png", volume.image

    # Video frames and PDF previews can add issues during rendering.
    overview = Card(None, f"01 / 09     {art}     SHA-256 {marker}", font_path)
    routine_overview(overview, art, manifest, files, report)
    yield "01-identity.png", overview.image

    gaps = card(9, "课型识别")
    format_state, _ = delivery_display(manifest, report, "formats")
    if templates or format_state != "passed":
        gaps.status(format_state, 85)
    if templates:
        per_column = 7 if len(templates) <= 7 else 6
        width = 1070 if len(templates) <= 7 else 520
        row_height = 75 if len(templates) == 7 else 87
        checks = report["checks"]["formats"]
        for index, template in enumerate(templates):
            column, row = divmod(index, per_column)
            x, y = 48 + column * 552, 172 + row * row_height
            gaps.draw.rounded_rectangle((x, y, x + width, y + row_height - 6), 8, fill=PANEL)
            prefix = f"{template['name']} ·"
            notes = [note for note in checks["conditions"] if note.startswith(prefix)]
            failed = any(note.startswith(prefix) for note in checks["issues"])
            state = "failed" if failed or notes else "passed"
            gaps.text(x + 12, y + 5, f"{template['name']} · 原谱第 {template['page']} 页", 23, ACCENT, width - 82)
            gaps.status(state, y + 6, x=x + width - 64, marker_only=True)
            order = " → ".join(class_slot_label(slot, show_edition=True) for slot in template["slots"])
            gaps.text(x + 12, y + 31, order, 22, PRIMARY, width - 80)
            if notes or failed:
                note = notes[0].removeprefix(template["name"]).strip(" ·") if notes else "与原谱的选曲顺序不一致。"
                gaps.text(x + 12, y + (51 if row_height < 80 else 56), note, 18, WARNING, width - 22)
        pending = [note for note in checks["conditions"] if not any(
            note.startswith(f"{template['name']} ·") for template in templates)]
        if pending:
            marker = f"另有 {len(pending)} 项待复核 · " if len(pending) > 1 else ""
            gaps.text(48, 704, marker + pending[0], 21, WARNING, 1104)
        gaps.text(48, 733 if pending else 719, "在实际 App 验收导入和跨套路排课", 21, SECONDARY)
    else:
        checks = report["checks"]
        prioritized = ["formats", *(key for key in checks if key != "formats")]
        notes = [(CHECK_LABELS[key], reason) for key in prioritized
                 for reason in [*checks[key]["issues"], *checks[key]["conditions"]]]
        gaps.rows([("课型", "包内未提供已核对的原谱课型"), *notes,
                   *(("编号间隔", f"T{number} · 对照原谱确认") for number in report["sectionGaps"]),
                   ("App", "导入、播放与排课需在实际 App 中验收")])
    yield "09-review.png", gaps.image


def generate(args, *, sealed_copy=None, overview_only=False):
    from app_readiness import readiness
    templates = []
    root = args.output_dir
    root.mkdir(parents=True, exist_ok=True)
    with tempfile.TemporaryDirectory(prefix="ssroutine-qa-") as staging, \
         tempfile.TemporaryDirectory(dir=root, prefix=".ssroutine-report-") as report_staging:
        work = Path(staging)
        manifest, audio, optional, package_bytes, full_sha, manifest_sha = source_files(args.package, work, sealed_copy)
        name = package_stem(manifest) + ".qa"
        destination = root / name
        require(not destination.exists(), f"Evidence directory already exists: {name}")
        credit = args.credit if args.credit is not None else manifest.get("credit")
        require(credit is None or 0 < len(credit.encode("utf-8")) <= 128, "Credit is limited to 128 bytes")
        date = datetime.fromisoformat(args.made_at) if args.made_at else datetime.now().astimezone()
        font_path = str(args.font) if args.font else next((file for file in FONT_PATHS if Path(file).is_file()), None)
        sections = {int(song["section"][1:].rstrip("ABCDEFGHIJKLMNOPQRSTUVWXYZ")) for song in manifest["music"]}
        report = {"schema": "ssroutine.offline.qa.v1", "program": manifest["program"],
                  "routine": manifest["routine"], "revision": manifest["revision"], "credit": credit,
                  "releaseDate": manifest.get("releaseDate"), "madeAt": date.isoformat(timespec="seconds"),
                  "madeAtLabel": "制作时间" if args.made_at else "质检时间",
                  "bytes": package_bytes, "sha256": full_sha, "manifestSHA256": manifest_sha,
                  "sectionGaps": sorted(set(range(1, max(sections) + 1)) - sections),
                  "appImportVerified": False, "sourceLimited": bool(getattr(args, "source_limited", False)),
                  "tracks": inspect_tracks(manifest, audio, optional),
                  "blockingIssues": [], "advisories": [], "checks": {
                      key: {"issues": [], "conditions": []} for key in CHECK_LABELS
                  }}
        if "projectAppearance" in manifest:
            report["projectAppearance"] = manifest["projectAppearance"]
        if "revisionLabel" in manifest:
            report["revisionLabel"] = manifest["revisionLabel"]
        try:
            verify_recordings(manifest["music"], audio)
        except ValueError as error:
            add_issue(report, "timeline", str(error))
        output = Path(report_staging) / "evidence"
        output.mkdir()
        tracks = report["tracks"]
        grit = None
        preview_manifest = manifest
        review_cycling_columns(manifest, report)
        if "pdf" in optional:
            try:
                if manifest["program"] == "GRIT":
                    grit = grit_source_evidence(optional["pdf"], manifest["music"], manifest["routine"])
                if manifest["program"] == "RPM":
                    for issue in rpm_outro_roster_issues(read_rpm_outros(optional["pdf"]), manifest["music"]):
                        add_issue(report, "audio", issue)
            except (ValueError, OSError):
                add_issue(report, "pdf", "无法读取原谱，不能核实小节资料的覆盖范围。")
        supplemental = {section for section, record in grit["tracks"].items() if record["supplement"]} if grit else set()
        def is_supplement(track):
            return ((track.get("sourceWithoutChapter") or {}).get("reason") == "supplementaryOutro"
                    or track["variant"] == "standard" and track["section"] in supplemental)

        missing_chapters = [track for track in tracks if not track["chapter"] and not is_supplement(track)
                            and not track.get("sourceWithoutChapter")
                            and not track.get("sourceVariantWithoutVideo")]
        uncertain_chapters = [track for track in tracks if track["status"] in {"approximate", "visuallyConfirmed"}
                              and not (track.get("chapter") or {}).get("clockAnchors")
                              and not track.get("partialClockOverlap")
                              and not track.get("visualClockSightings") and not track.get("sourceChapterReview")]
        missing_cues = [track for track in tracks if not track["cueRows"] and not is_supplement(track)]
        missing_functions = [track for track in tracks if not track["sectionFunction"]]
        if missing_functions:
            detail = ("本包未提供可核实的小节功能。" if len(missing_functions) == len(tracks)
                      else f"{sections_for(missing_functions)} 未提供可核实的小节功能。")
            if "pdf" in optional:
                add_condition(report, "structure", detail)
            else:
                add_source_limitation(report, "structure", "no_source_functions", detail)
        if "video" not in optional:
            add_source_limitation(report, "video", "no_source_video", "本包未附视频。音乐可以播放和排课。")
        elif missing_chapters:
            add_condition(report, "video", f"{sections_for(missing_chapters)} 无可靠小节定位。可按整段视频观看。")
        if uncertain_chapters:
            add_condition(report, "video", f"{sections_for(uncertain_chapters)} 仅有近似或画面位置，音画时钟未对齐。")
        if recoverable := [track for track in tracks if track.get("recoverableActionSeek")]:
            add_issue(report, "video", f"{sections_for(recoverable)} 已复测到同钟，包仍只有章节定位。"
                      "核对边界并补录音频校准后，动作可用于视频跳转。")
        if "cover" in optional and prominent_qr(optional["cover"].read_bytes()):
            add_issue(report, "contents", "套路封面主体包含二维码，须换成经确认的官方同版图。")
        for code, message in {
            "qr": "音乐内嵌封面主体包含二维码，须更换。",
            "mismatch": "音乐内嵌封面与已确认的套路封面不一致。",
            "unreadable": "无法检查音乐内嵌封面。",
        }.items():
            if affected := [track for track in tracks if track["artworkProblem"] == code]:
                add_issue(report, "contents", f"{sections_for(affected)} · {message}")
        if missing_cues and "pdf" not in optional:
            detail = ("本包未附动作时间线。" if len(missing_cues) == len(tracks)
                      else f"{sections_for(missing_cues)} 未提供可用动作时间线。")
            add_source_limitation(report, "timeline", "no_timed_source", detail + "音乐仍可播放和排课。")
        for code, detail in (
            ("visualClockSightings", "可以打开已核实的视频小节。动作时间仅供参照，点按动作无法跳转视频。"),
            ("sourceVariantWithoutVideo", "备选录音仅供音乐备课和排课，原教学视频无对应片段。"),
        ):
            if affected := [track for track in tracks if track.get(code)
                            and not (code == "visualClockSightings" and track.get("partialClockOverlap"))]:
                report["advisories"].append({"check": "video", "code": code,
                    "detail": f"{sections_for(affected)} · {detail}"})
        if chapter_only := [track for track in tracks if track.get("sourceChapterReview")
                            and not track.get("partialClockOverlap")
                            and not (track.get("chapter") or {}).get("clockAnchors")]:
            add_source_limitation(report, "video", "source_visual_clock",
                                  f"{sections_for(chapter_only)} 可打开教学视频小节。独立音乐时间用于动作跳转。")
        if calibrated := [track for track in tracks if (track.get("chapter") or {}).get("clockAnchors")]:
            report["advisories"].append({"check": "video", "code": "calibrated_chapter_clock",
                "detail": f"{sections_for(calibrated)} 提供逐段校准。用支持该格式的 App 实测视频随播和音乐切换。"})
        if partial := [track for track in tracks if track.get("partialClockOverlap")]:
            report["advisories"].append({"check": "video", "code": "partial_video_clock",
                "detail": f"{sections_for(partial)} 提供部分对齐。仅在标注的音乐时间范围内跟随和跳转视频。"})
        for track in tracks:
            reason = (track.get("sourceWithoutChapter") or {}).get("reason")
            if reason == "missingStretchClip":
                add_source_limitation(report, "video", "source_chapter_unavailable",
                                      f"{section_title(track)} 原始素材只有音乐和原谱。")
            if reason == "videoTailTooShort":
                add_source_limitation(report, "video", "source_chapter_unavailable",
                                      f"{section_title(track)} 教学视频片尾不足以核实整首定位，保留音乐和原谱。")
            if reason == "reviewedSourceGap":
                add_source_limitation(report, "video", "source_chapter_unavailable",
                    f"{section_title(track)} · 按实际录音和教学视频未匹配区间复核，未找到可用对应片段；保留音乐和原谱。")
            if is_supplement(track):
                track["supplementary"] = True
                label = section_title(track)
                if "video" in optional and not track["chapter"]:
                    add_source_limitation(report, "video", "supplementary_outro",
                                          f"{label} 为原谱列出的收尾曲，保留音乐及原谱入口。")
                if not track["cueRows"]:
                    add_source_limitation(report, "timeline", "supplementary_outro",
                                          f"{label} 为原谱列出的收尾曲，无教学动作表。")
        if "pdf" not in optional:
            add_source_limitation(report, "pdf", "no_source_pdf", "本包未附原版波形图或教学讲义。")
        elif missing_pages := [track for track in tracks if not track["pdfPage"]]:
            add_condition(report, "pdf", f"{sections_for(missing_pages)} 无指定页入口。可浏览完整原谱。")
        for song, recording in zip(tracks, manifest["music"], strict=True):
            slot = f"{song['section']} · {song['variant']}"
            if repeats := unresolved_repeat_times(recording.get("cues") or []):
                points = "、".join(clock(time) for time in repeats[:4])
                add_issue(report, "timeline", f"{slot} 在 {points} 仍用段落引用代替实际动作。请按原谱和录音展开。")
            if not song["decoded"]:
                add_issue(report, "audio", f"{slot} 音乐无法解码或无可测声音。")
            elif not song["durationMatches"]:
                add_issue(report, "audio", f"{slot} 实际音乐时长与清单不符。")
            if song["status"] == "review":
                add_issue(report, "video", f"{slot} 包内音画复测未通过。{timing_failure_detail(song)}。")
        inspect_loudness(report)
        if "video" in optional:
            try:
                picture = video_info(optional["video"])
                require(abs(picture["duration"] - manifest["video"]["duration"]) <= 0.25,
                        "Video duration does not match")
            except (ValueError, OSError):
                add_issue(report, "video", "视频流无法读取，或实际视频时长与清单不符。")
            else:
                report["videoInfo"] = picture
                try:
                    verify_source_chapter_limits(optional.get("pdf"), manifest["music"],
                                                 {**manifest["video"], "duration": picture["duration"]})
                except (ValueError, OSError) as error:
                    add_issue(report, "video", str(error))
                if (not getattr(args, "allow_non_hevc", False)
                        and (picture["codec"] != "hevc" or picture["codecTag"] != "hvc1")):
                    add_issue(report, "contents", f"成品视频为 {picture['codec'].upper()}，交付要求为 H.265（hvc1）。")
                screen = inspect_screen_subtitles(optional["video"], picture["duration"],
                    None if overview_only else output / "subtitle-samples.jpg", getattr(args, "screen_subtitles", None),
                    section_names=((song.get("sectionFunction") or {}).get("name") for song in manifest["music"]))
                report["screenSubtitles"] = screen
                if screen["result"] in {"candidate", "review"}:
                    explanation = ("抽查发现疑似画面字幕。请看采样帧确认字幕、课程标题或水印。"
                                   if screen["result"] == "candidate" else
                                   "抽样的画面字幕需看帧确认。OCR 不可用或未完成全部采样。")
                    add_condition(report, "subtitles", explanation)
        if "pdf" in optional:
            try:
                with pypdfium2.PdfDocument(optional["pdf"]) as document:
                    require(len(document) == manifest["pdf"]["pageCount"], "Original PDF page count does not match")
                    report["pdfPageCount"] = len(document)
                audit_assigned_pages(optional["pdf"], manifest, report)
                if manifest["program"] == MUSCLE_GROWTH:
                    _, proposals, warnings, issues, known_layout = muscle_growth_delivery_checks(
                        optional["pdf"], manifest["music"], manifest["routine"])
                    for issue in issues:
                        add_issue(report, "timeline", issue)
                    if known_layout:
                        for proposal in proposals:
                            proposal["sectionFunctionCheck"] = ("matched", None)
                else:
                    _, proposals, warnings = extract_cues(optional["pdf"], manifest["music"],
                                                         program=manifest["program"])
                try:
                    proposals = check_source_corrections(optional["pdf"], manifest["music"], manifest["program"],
                                                         manifest["pdf"]["pageCount"], proposals)
                except ValueError as error:
                    add_issue(report, "timeline", str(error))
                source_recordings = list(zip(manifest["music"], proposals, strict=True))
                if warnings:
                    report["pdfWarnings"] = warnings
                for song, path in zip(manifest["music"], audio, strict=True):
                    try:
                        verify_timeline_recording(song, path)
                    except (ValueError, OSError) as error:
                        add_issue(report, "timeline", str(error))
                if missing_cues:
                    unmatched_cues = []
                    for song, source, track in zip(manifest["music"], proposals, tracks, strict=True):
                        if track not in missing_cues:
                            continue
                        if reviewed_untimed(song) and not unreviewed_rows(song, source["rows"]):
                            add_source_limitation(report, "timeline", "reviewed_untimed_score",
                                f"{section_title(track)} · 已复核原谱和录音，无可核实动作时钟；保留对应原谱入口。")
                        else:
                            unmatched_cues.append(track)
                    if report["sourceLimited"]:
                        unknown = []
                        for source, track in zip(proposals, tracks, strict=True):
                            if track not in unmatched_cues:
                                continue
                            if page := source.get("untimedScorePage"):
                                add_source_limitation(report, "timeline", "no_timed_score",
                                    f"{section_title(track)} 原谱第 {page} 页为教学说明，没有分段时点。")
                            else:
                                unknown.append(track)
                        if len(unknown) == len(tracks) and readable_untimed_score(optional["pdf"], tracks):
                            add_source_limitation(report, "timeline", "no_timed_score",
                                                  "本包未附动作时间线。可读原谱中没有分段时间。")
                            unknown = []
                        unmatched_cues = unknown
                    if unmatched_cues:
                        add_condition(report, "timeline",
                            f"{sections_for(unmatched_cues)} 未提供可用动作时间线。请核对原谱中的时间表或分段时长。")
                intervals = grit_interval_proposals(optional["pdf"], manifest["music"], grit)
                templates = []
                if source_file := optional.get("classTemplatesFile"):
                    with source_file.open("rb") as stream:
                        templates = read_class_template_document(stream, manifest["pdf"])
                    report["classTemplates"] = templates
                source_formats_verified = False
                unavailable_formats = []
                reviewed_pdf_formats = []
                role_sources = {"songs": manifest["music"]} if any(
                    "printedSectionNumber" in slot for template in templates for slot in template["slots"]) else {}
                try:
                    for note in check_class_template_sources(optional["pdf"], templates, include_omissions=True,
                            source_evidence=grit, source_limitations=unavailable_formats,
                            source_limited_songs=manifest["music"] if report["sourceLimited"] else None,
                            source_format_decisions=manifest.get("sourceFormatDecisions"),
                            reviewed_format_limitations=reviewed_pdf_formats, pdf=manifest["pdf"],
                            **role_sources):
                        add_condition(report, "formats", note)
                    source_formats_verified = True
                except ValueError as error:
                    add_issue(report, "formats", str(error))
                for note in unavailable_formats:
                    add_source_limitation(report, "formats", "source_class_recordings_unavailable", note)
                for note in reviewed_pdf_formats:
                    add_source_limitation(report, "formats", "reviewed_format_pdf_only", note)
                for template in templates:
                    if "sourceFormatReview" in template:
                        report["advisories"].append({"check": "formats", "code": "sourceFormatReview",
                            "detail": f"{template['name']} · 按真实原谱课时、逐槽选曲及已核实录音制作；实测 App 排课。"})
                for template in templates:
                    blockers, limitations = class_recording_findings(template, manifest["music"],
                        cross_release_verified=source_formats_verified and template.get("selectionScope") == "crossRelease")
                    for note in blockers:
                        add_condition(report, "formats", note)
                    for note in limitations:
                        add_source_limitation(report, "formats", "source_cross_release_format", note)
                for song, source, track in zip(manifest["music"], proposals, tracks):
                    reviewed_pages = reviewed_timeline_pages(song, manifest["pdf"])
                    if reviewed_pages:
                        track["sourceTimelineReviewPages"] = sorted(reviewed_pages)
                        report["advisories"].append({"check": "timeline", "code": "sourceTimelineReview",
                            "detail": f"{section_title(track)} · 原谱物理页 "
                                + "、".join(map(str, sorted(reviewed_pages)))
                                + " 已按实际原页、独立录音和交付动作复核。其他来源页仍逐项检查。"})
                    grit_record = grit["tracks"].get(grit_song_key(song)) if grit else None
                    if grit_record and track["pdfPage"] is not None and track["pdfPage"] not in grit_record["openingPages"]:
                        add_issue(report, "pdf", f"{song['section']} 的原谱入口与对应课型和录音不符。")
                    verified_role = check_grit_section_function(song, grit) if grit_record else None
                    if checked := verified_role or source.get("sectionFunctionCheck"):
                        status, message = reviewed_function_finding(song, checked)
                        track["sectionFunctionCheck"] = status
                        if status == "contradiction":
                            add_issue(report, "structure", message)
                        if status == "sourceReviewed":
                            evidence = song["sectionFunctionReview"]
                            report["advisories"].append({"check": "structure", "code": "sourceReviewed",
                                "detail": f"{section_title(track)} · 原谱第 {evidence['page']} 页 · "
                                          f"{evidence['observedHeading']} · {evidence['recordingBasis']}"})
                        elif status == "manual":
                            add_condition(report, "structure", message)
                    has_printed_timeline = bool(unreviewed_rows(song, source["rows"])) and source["status"] != "unresolved"
                    expected_rows = source["rows"]
                    # Keep model-facing evidence from the physical page even
                    # when the package carries its own source reading.
                    for reference in source.get("sequenceReferences", ()):
                        at = reference["time"]
                        finish = next((row["time"] for row in expected_rows if row["time"] > at), song["duration"])
                        actual_starts = {row["time"] for row in song.get("cues") or ()
                                         if at - .5 <= row["time"] < finish - .5}
                        if len(actual_starts) <= 1:
                            report["advisories"].append({"check": "timeline", "code": "sequenceTimingReview",
                                "detail": f"{section_title(track)} · 原谱第 {reference['page']} 页 {clock(at)} 有组合重复提示。"
                                          "核对原页和录音，能定位的子组合应可独立跳转。"})
                    if misplaced := misplaced_bound_phrases(expected_rows, song.get("cues") or []):
                        locations = "、".join(f"p{page} {clock(at)}" for page, at in misplaced[:6])
                        report["advisories"].append({"check": "timeline", "code": "musicPhraseColumnReview",
                            "detail": f"{section_title(track)} · {locations} 的来源乐句可能被绑定到动作拍数列。"
                                      "按实际原谱和 App 显示确认乐句与动作计数的归属。"})
                    if interval := intervals.get(grit_song_key(song)):
                        state, detail = validate_interval_review(interval, song.get("cues") or [])
                        if state == "contradiction":
                            add_issue(report, "timeline", f"{song['section']} · {detail}")
                        elif state != "matched":
                            add_condition(report, "timeline", f"{song['section']} · {detail}")
                    elif has_printed_timeline and not song.get("cues"):
                        add_condition(report, "timeline", f"{song['section']} 原谱有可读时间表，包内未提供对应的动作时间线。")
                    elif has_printed_timeline:
                        score_clock = timing_evidence(song)
                        reference_rows = None
                        mapped = (score_clock or {}).get("mappedEnding")
                        if mapped:
                            reference_song, reference = reference_pair(score_clock, source_recordings) or ({}, {})
                            shift = (timing_evidence(reference_song) or {}).get("offsetSeconds")
                            if shift is not None and reference["status"] != "unresolved":
                                first = mapped["referenceScoreSeconds"][0]
                                printed = [row for row in reference["rows"] if row["time"] >= first]
                                reviewed = [{**row, "time": row["time"] - shift} for row in reference_song.get("cues", [])
                                            if row["time"] >= first + shift]
                                fields = ("time", "page", "block", "action", "counts", "musicPhraseCounts")
                                if (len(printed) == len(reviewed) and all(
                                        all(a.get(key) == b.get(key) for key in fields)
                                        and str(a.get("repetitions", "")).split() == str(b.get("repetitions", "")).split()
                                        for a, b in zip(printed, reviewed))):
                                    reference_rows = reviewed
                        try:
                            expected_rows = recording_rows(source["rows"], score_clock, reference_rows=reference_rows)
                        except ValueError as error:
                            add_issue(report, "timeline", f"{song['section']} · {error}")
                            continue
                        remaining_expected = unreviewed_rows(song, expected_rows)
                        remaining_actual = unreviewed_rows(song, song["cues"])
                        missing = missing_printed_cue_times(remaining_expected, remaining_actual)
                        if missing:
                            at = "、".join(clock(time) for time in missing[:4])
                            add_condition(report, "timeline",
                                          f"{song['section']} 缺 {len(missing)} 个原谱动作起点（{at}）。核对时间和动作后补齐。")
                        if mismatched := mismatched_action_counts(remaining_expected, remaining_actual):
                            points = "、".join(clock(time) for time in mismatched[:4])
                            add_issue(report, "timeline", f"{song['section']} 的逐行动作拍数与原谱不符（{points}）。")
                        if mismatched := mismatched_printed_phrases(remaining_expected, remaining_actual):
                            points = "、".join(f"p{page} {clock(at)}" for page, at in mismatched[:4])
                            add_issue(report, "timeline", f"{song['section']} 的音乐乐句与原谱独立列不符（{points}）。")
                        if manifest["program"] == "BPH":
                            if mismatches := heavy_timeline_mismatches(remaining_expected, remaining_actual):
                                points = "、".join(f"{clock(at)} {field}" for at, field in mismatches[:6])
                                add_issue(report, "timeline", f"{song['section']} 的 Heavy 动作、恢复或计数栏与原谱不符（{points}）。")
                        if omissions := missing_printed_columns(remaining_expected, remaining_actual):
                            details = "、".join(f"p{page} {clock(time)} {field}" for page, time, field in omissions[:6])
                            add_condition(report, "timeline",
                                f"{song['section']} 对应原谱动作行缺独立栏位（{details}）。"
                                "核对原页并补回实际字段，或记录本页的真实阅读与录音对应。")
                        if differences := action_text_review_points(remaining_expected, remaining_actual):
                            track["actionTextReviewPoints"] = differences
                            report["advisories"].append({"check": "timeline", "code": "actionTextReview",
                                "detail": f"{section_title(track)} · {len(differences)} 个对应动作行的原谱候选文字与成品有差异。"
                                          "结合实际原页判读翻译、换行、组合与动作语义。"})
                        if score_clock:
                            track["scoreOffsetSeconds"] = score_clock["offsetSeconds"]
                            if mapped:
                                start = mapped["targetScoreSecond"] + score_clock["offsetSeconds"]
                                expected = [compatible_phrase_cue(row) for row in expected_rows if row["time"] >= start]
                                actual = [row for row in song["cues"] if row["time"] >= start]
                                compared = ("time", "page", "block", "action", "music", "counts", "repetitions",
                                            "musicPhraseCounts", "actionRows")
                                if len(actual) != len(expected) or any(
                                        a.get(key) != b.get(key)
                                        for a, b in zip(actual, expected) for key in compared):
                                    add_issue(report, "timeline", f"{section_title(track)} · 剪接尾段动作、原谱页、乐句或起点与对应的原谱栏不一致。")
                                else:
                                    scope = ("音乐提示取自" if mapped.get("mode") == "musicOnly" else "采用")
                                    action = "，动作和次数按短版原谱保留" if mapped.get("mode") == "musicOnly" else ""
                                    report["advisories"].append({"check": "timeline", "code": "verified_mapped_ending",
                                        "detail": f"{section_title(track)} · {clock(start)} 起{scope}已核实的 "
                                                  f"{score_clock['referenceSection']} Block {mapped['referenceBlock']}{action}。"})
                            grouped = score_clock.get("groupedEnding")
                            if grouped:
                                expected = expected_rows[-1]
                                actual = song["cues"][-1]
                                if (actual["time"], actual["page"], actual["action"]) != (
                                        expected["time"], expected["page"], expected["action"]):
                                    add_issue(report, "timeline", f"{song['section']} · 短版结尾须完整保留原谱动作及次数。")
                                else:
                                    add_source_limitation(report, "timeline", "alternate_edit_group",
                                        f"{section_title(track)} · 从 {clock(actual['time'])} 可跳到剪辑尾段；组内保留原谱动作顺序，逐动作时刻未能核实。")
                    if manifest["program"] == "SPRINT" and song.get("cues"):
                        if mismatched := sprint_source_mismatches(unreviewed_rows(song, expected_rows),
                                                                  unreviewed_rows(song, song["cues"])):
                            details = "、".join(f"p{page} {clock(time)} {field}" for page, time, field in mismatched[:5])
                            add_issue(report, "timeline", f"{song['section']} 的原谱时点、间歇或动作参数不符（{details}）。")
                    if manifest["program"] == "RPM" and song.get("cues"):
                        compared_source = unreviewed_rows(song, expected_rows)
                        compared_cues = unreviewed_rows(song, song["cues"])
                        if mismatched := mismatched_rpm_parameters(compared_source, compared_cues):
                            points = "、".join(clock(time) for time in mismatched[:4])
                            add_issue(report, "timeline",
                                      f"{song['section']} 的阻力、踏频或 PI 与原谱不符（{points}）。")
                        if missing := missing_rpm_details(compared_source, compared_cues):
                            details = "、".join(f"p{page} {clock(time)} {'/'.join(fields)}"
                                                for page, time, fields in missing[:6])
                            add_condition(report, "timeline",
                                f"{song['section']} 原谱参数尚未进入实际交付动作（{details}）。"
                                "补齐成品字段并确认 App 可读性。")
            except (ValueError, OSError, pypdfium2.PdfiumError):
                add_issue(report, "pdf", "原谱无法打开，或实际页数与清单不符。")
        simulation = report["appReadiness"] = readiness(manifest, templates)
        for detail in simulation["blockers"]:
            add_issue(report, "contents", detail)
        for detail in simulation["observations"]:
            report["advisories"].append({"check": "contents", "code": "appReadiness", "detail": detail})
        for row, coverage in zip(tracks, simulation["tracks"], strict=True):
            row["videoTargets"] = coverage["videoTargets"]
        for key, reason in manifest.get("qualityNotes", {}).items():
            if report["checks"][key]["conditions"]:
                add_condition(report, key, "制作者说明 · " + reason)
        width, height = SIZE
        gap = 16
        contact = Image.new("RGB", (3 * width + 4 * gap, 3 * height + 4 * gap), BACKGROUND)
        for file, frame in screenshot_cards(preview_manifest, optional, report, font_path):
            index = int(file[:2]) - 1
            if not overview_only:
                frame.save(output / file)
            contact.paste(frame, (gap + (index % 3) * (width + gap), gap + (index // 3) * (height + gap)))
        contact.save(output / "3x3-overview.png")
        report["qaStatus"] = check_state(report)
        report["offlineMediaPassed"] = report["qaStatus"] != "failed"
        report["delivery"] = assess_delivery(manifest, report, source_limited=report["sourceLimited"])
        report["offlineDeliveryReady"] = report["delivery"]["status"] != "blocked" and report["offlineMediaPassed"]
        if not overview_only:
            write_html(output, preview_manifest, report)
        (output / "qa.json").write_text(json.dumps(report, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
        output.rename(destination)
    print(json.dumps({"output": str(destination.resolve()), "screenshots": 9, "sha256": full_sha,
                      "measuredChapters": sum(row["status"] == "measured" for row in report["tracks"]),
                      "offlineMediaPassed": report["offlineMediaPassed"], "status": report["qaStatus"],
                      "offlineDeliveryReady": report["offlineDeliveryReady"], "appImportVerified": False,
                      "deliveryStatus": report["delivery"]["status"],
                      "blockingIssues": len(report["blockingIssues"])}))
    return report["offlineMediaPassed"] and (not getattr(args, "strict", False)
                                             or report["delivery"]["status"] != "blocked")


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("package", type=Path)
    parser.add_argument("--output-dir", type=Path, required=True)
    parser.add_argument("--credit", help="Display credit for this evidence set")
    parser.add_argument("--made-at", help="Verified creation time in ISO 8601; omit to use evidence generation time")
    parser.add_argument("--font", type=Path, help="Optional font with Chinese glyphs")
    parser.add_argument("--keep-music", action="store_true", help=argparse.SUPPRESS)
    parser.add_argument("--target-lufs", action=RejectAudioEdit, help=argparse.SUPPRESS)
    parser.add_argument("--source-limited", action="store_true",
                        help="Assess a creator-confirmed scope with genuinely absent original materials")
    parser.add_argument("--screen-subtitles", choices=("present", "absent"), metavar="RESULT",
                        help="Visual judgment after reviewing samples from this exact package")
    parser.add_argument("--allow-non-hevc", action="store_true", help="Creator confirmed an alternate codec")
    parser.add_argument("--strict", action="store_true", help="Write full evidence and exit 2 if delivery is blocked")
    args = parser.parse_args()
    try:
        passed = generate(args)
        if args.strict and not passed:
            parser.exit(2, "Package delivery is blocked. See report.html.\n")
    except (ValueError, OSError, TypeError, KeyError) as error:
        parser.exit(1, f"{error}\n")


if __name__ == "__main__":
    main()
