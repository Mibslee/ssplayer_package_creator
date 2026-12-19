"""Render an offline preview using the rehearsal screen's reading order."""

from dataclasses import dataclass
from math import ceil, isfinite
import re
from typing import Optional

from PIL import Image, ImageDraw, ImageOps
from music_phrases import split_legacy_music


INK = "#131821"
MUTED = "#616876"
SEPARATOR = "#e2e5eb"
PHONE = "#eff1f6"
RED = "#e9254b"
HIGHLIGHT = "#fbebee"
FONT_PATHS = (
    "/System/Library/Fonts/STHeiti Medium.ttc",
    "/System/Library/Fonts/STHeiti Light.ttc",
    "C:/Windows/Fonts/msyh.ttc",
    "/usr/share/fonts/opentype/noto/NotoSansCJK-Regular.ttc",
)
VARIANTS = {"alternative": "替换曲", "bonus": "加曲", "combo45": "45 分钟版",
            "combo45Alternative": "45 分钟替换曲", "combo45Bonus": "45 分钟加曲",
            "outro": "结束曲", "preClass": "课前曲"}
SPRINT_COLUMNS = (("Time", 42), ("Position", None), ("Load", 48), ("Tempo", 78))
RPM_COLUMNS = (("Time", 42), ("Position", None), ("Resistance", 69), ("Pace", 51), ("PI", 21))
SPRINT_LOAD = re.compile(r"[LMH]\+?(?:\s*[–—-]\s*[LMH]\+?)*")
SPRINT_TEMPOS = {"sprint", "power", "strength", "slow strength", "strength power", "power jump",
                 "speed", "free speed", "free tempo", "recovery", "slowing"}
RPM_RESISTANCE = re.compile(r"(?:Opt\.? )?(?:[ABCR]↑|[↗↘●])"
                            r"(?:\s*(?:or|and|then|[–+/, -])?\s*(?:[ABCR]↑|[↗↘●]))*", re.I)
RPM_PACE = re.compile(r"[1-9]/[1-9]\+{0,2}(?:\s*(?:[–—-]|or|to)\s*[1-9]/[1-9]\+{0,2})*")
LEGACY_RESISTANCE_LABELS = {"基础": "Base", "竞速": "Racing", "爬坡": "Climbing", "冲刺": "Attack",
                            "保持": "Maintain", "增加": "Increase", "减小": "Decrease",
                            "可选": "Optional", "或": "or", "随后": "then"}
LEGACY_RESISTANCE_SYMBOLS = {"基础": "B↑", "竞速": "R↑", "爬坡": "C↑", "冲刺": "A↑",
                             "保持": "●", "增加": "↗", "减小": "↘", "可选": "Opt",
                             "或": "or", "随后": "then"}
LEGACY_INTENSITY_LABELS = {"易": "E", "中": "M", "高": "H"}


def clock(seconds, *, precise=False):
    whole = int(max(0, seconds))
    if precise:
        whole, millis = divmod(round(max(0, seconds) * 1000), 1000)
    minutes, whole = divmod(whole, 60)
    hours, minutes = divmod(minutes, 60)
    time = f"{hours}:{minutes:02d}:{whole:02d}" if hours else f"{minutes}:{whole:02d}"
    return f"{time}.{millis:03d}" if precise else time


def partial_clock_overlap(chapter):
    anchors = (chapter or {}).get("partialClockAnchors")
    if anchors:
        first, last = anchors[0], anchors[-1]
        return {"trackStart": first["trackTime"], "trackEnd": last["trackTime"],
                "videoStart": first["videoTime"], "videoEnd": last["videoTime"]}


def clock_overlap_label(start, end):
    return f"{clock(start, precise=True)} – {clock(end, precise=True)}"


def section_title(song):
    if (song.get("program") == "BA" and song["section"] == "T5" and song["variant"] == "alternative"
            and song.get("classDurationMinutes") in (None, 30)):
        return "E5"
    variant = VARIANTS.get(song["variant"])
    return f"{song['section']} · {variant}" if variant else song["section"]


def active_row(rows, seconds):
    return next((index for index in range(len(rows) - 1, -1, -1) if rows[index]["time"] <= seconds), None)


def repeat_title(row, *, sprint=False, english=False):
    if sprint and row.get("block") is None:
        return "Intro"
    title = row.get("blockTitle") or f"{'Interval' if sprint else 'Block'} {row['block']}"
    repeat = "Repeat" if english else "重复"
    return f"{title} · {repeat} Block {row['repeatsBlock']}" if row.get("repeatsBlock") is not None else title


def has_sprint_intro(rows):
    return bool(rows and rows[0].get("block") is None
                and next((row["block"] for row in rows if row.get("block") is not None), None) == 1)


def score_metadata(value):
    return " / ".join(line.strip() for line in (value or "").splitlines() if line.strip())


def cycling_reading(row, *, sprint=False):
    """Recover recognized legacy values and keep distinct coaching text."""
    columns = dict(row.get("cycling") or {})
    coaching = []
    known_fields = ({"负荷": "resistance", "训练": "pace", "训练节奏": "pace", "load": "resistance",
                     "tempo": "pace"} if sprint else
                    {"阻力": "resistance", "踏频": "pace", "强度": "intensity",
                     "resistance": "resistance", "pace": "pace", "pi": "intensity"})
    for part in (row.get("coaching") or "").split(" · "):
        if not part:
            continue
        label, _, value = part.partition(" ")
        field = known_fields.get(label.lower())
        if not field or not value.strip() or "\n" in part or "\r" in part:
            coaching.append(part)
        elif field in columns:
            if columns[field] != value and (sprint or not legacy_rpm_equivalent(field, value, columns[field])):
                coaching.append(part)
        elif recognized_cycling_value(field, value, sprint=sprint):
            columns[field] = value
        else:
            coaching.append(part)
    if not sprint and (resistance := columns.get("resistance")):
        columns["resistance"] = " ".join(LEGACY_RESISTANCE_LABELS.get(part, part)
                                         for part in resistance.split(" "))
    if not sprint and (intensity := columns.get("intensity")):
        columns["intensity"] = LEGACY_INTENSITY_LABELS.get(intensity, intensity)
    return columns, " · ".join(coaching)


def legacy_rpm_equivalent(field, legacy, original):
    if field == "intensity":
        return LEGACY_INTENSITY_LABELS.get(legacy) == original
    if field != "resistance":
        return False
    words = legacy.split()
    if not words or any(word not in LEGACY_RESISTANCE_SYMBOLS for word in words):
        return False
    translated = "".join(LEGACY_RESISTANCE_SYMBOLS[word] for word in words)
    printed = "".join(original.lower().replace("opt.", "opt").split())
    return translated.lower() == printed


def recognized_cycling_value(field, value, *, sprint):
    if sprint:
        if field == "resistance":
            return bool(SPRINT_LOAD.fullmatch(value))
        return value.lower() in SPRINT_TEMPOS
    if field == "resistance":
        return bool(RPM_RESISTANCE.fullmatch(value)) or all(part in LEGACY_RESISTANCE_LABELS for part in value.split())
    if field == "pace":
        return bool(RPM_PACE.fullmatch(value))
    return value.upper() in {"E", "M", "H"} or value in LEGACY_INTENSITY_LABELS


def cycling_headers(sprint):
    return SPRINT_COLUMNS if sprint else RPM_COLUMNS


def level_rgb(row):
    level = row.get("level")
    if level:
        return tuple(round(255 * level[key]) for key in ("red", "green", "blue"))


def is_music_reference(time, music_range):
    return music_range is not None and not music_range[0] <= time <= music_range[1]


def timeline_sample(song, music_range=None):
    rows = song.get("cues") or []
    if music_range is not None:
        rows = [row for row in rows if not is_music_reference(row["time"], music_range)]
    # Preview the actual row most likely to expose a presentation issue.
    # Prefer verified repeats, multi-line action/count associations, and
    # structured columns over otherwise equivalent opening rows.
    row = max(rows, key=lambda cue: (
        cue.get("repeatsBlock") is not None,
        len(cue.get("actionRows") or ()),
        len((cue.get("action") or "").splitlines()),
        sum(bool(cue.get(field)) for field in ("musicPhraseCounts", "counts", "repetitions", "cycling", "level")),
        bool(cue.get("block")), len(cue.get("action") or "")), default=None)
    if row is not None:
        return row["time"]
    return sum(music_range) / 2 if music_range else 0.0


def video_time_at(anchors, track_time):
    for left, right in zip(anchors, anchors[1:]):
        if left["trackTime"] <= track_time <= right["trackTime"]:
            fraction = (track_time - left["trackTime"]) / (right["trackTime"] - left["trackTime"])
            return left["videoTime"] + fraction * (right["videoTime"] - left["videoTime"])
    return None


@dataclass(frozen=True)
class VideoPosition:
    source_seconds: float
    local_seconds: float
    local_duration: float
    uses_music_clock: bool
    music_range: Optional[tuple[float, float]] = None


def video_position(song, track, video_duration):
    chapter = track["chapter"] if track else None
    if not chapter:
        point = min(3.0, video_duration / 2)
        return VideoPosition(point, point, video_duration, False)
    interval = chapter["end"] - chapter["start"]
    if overlap := partial_clock_overlap(chapter):
        music_range = overlap["trackStart"], overlap["trackEnd"]
        target = min(music_range[1], timeline_sample(song, music_range) + 0.25)
        video_time = video_time_at(chapter["partialClockAnchors"], target)
        return VideoPosition(video_time, target, music_range[1], True, music_range)
    if anchors := chapter.get("clockAnchors"):
        duration = song["duration"]
        target = min(duration, timeline_sample(song) + 0.25)
        return VideoPosition(video_time_at(anchors, target), target, duration, True)
    if track.get("packetClock") and track["status"] == "measured":
        target = min(song["duration"], timeline_sample(song) + 0.25)
        return VideoPosition(chapter["start"] + target, target, song["duration"], True)
    if track["status"] != "measured" or not track["windows"]:
        elapsed = min(interval / 2, 12.0)
        return VideoPosition(chapter["start"] + elapsed, elapsed, interval, False)
    duration = song["duration"]
    rows = song.get("cues") or []
    repeated = next((index for index, row in enumerate(rows) if row.get("repeatsBlock") is not None), None)
    preferred = duration / 2
    samples = [point["position"] * duration for point in track["windows"]]
    if repeated is not None:
        start = rows[repeated]["time"]
        end = next((row["time"] for row in rows[repeated + 1:] if row.get("block") is not None), duration)
        within_repeat = [point for point in samples if start <= point < end]
        if within_repeat:
            samples = within_repeat
            preferred = start
    elapsed = min(samples, key=lambda point: abs(point - preferred))
    return VideoPosition(chapter["start"] + elapsed, elapsed, duration, True)


def select_preview_tracks(songs, tracks):
    indexed = list(zip(songs, tracks))

    def cue_detail(song):
        rows = song.get("cues") or []
        return (sum(row.get("repeatsBlock") is not None for row in rows),
                sum(bool(row.get("level")) for row in rows),
                max((len(row.get("actionRows") or ()) for row in rows), default=0),
                sum(bool(row.get("musicPhraseCounts") or row.get("repetitions") or row.get("cycling"))
                    for row in rows), len(rows))

    def video_detail(pair):
        song, track = pair
        overlap = partial_clock_overlap(track["chapter"])
        rows = song.get("cues") or []
        shows_reference = bool(overlap and rows and rows[0]["time"] < overlap["trackStart"])
        return (track["status"] == "review", bool(overlap), shows_reference,
                track["status"] == "measured", cue_detail(song))

    video = max((pair for pair in indexed if pair[1]["chapter"]),
                key=video_detail, default=None)
    timeline = (video if video and video[0].get("cues") else
                max((pair for pair in indexed if pair[0].get("cues")),
                    key=lambda pair: cue_detail(pair[0]), default=None))
    return video, timeline


def wrapped_lines(draw, value, font, width, limit):
    """Keep written action breaks and wrap both spaced and unspaced text."""
    lines = []
    for paragraph in str(value).splitlines():
        remaining = " ".join(paragraph.split())
        while remaining:
            if len(lines) == limit:
                last = lines[-1]
                while last and draw.textlength(last + "…", font=font) > width:
                    last = last[:-1].rstrip()
                return [*lines[:-1], last + "…"]
            end = 1
            while end < len(remaining) and draw.textlength(remaining[:end + 1], font=font) <= width:
                end += 1
            if end < len(remaining) and (space := remaining.rfind(" ", 0, end + 1)) > 0:
                end = space
            lines.append(remaining[:end].strip())
            remaining = remaining[end:].lstrip()
    return lines


class PhonePreview:
    x, y, width, height = 64, 110, 382, 620
    padding = 12

    def __init__(self, card, routine, section, mode, selected_tab, frame=None, unavailable_video=None, *, english=False):
        self.card = card
        self.draw = card.draw
        self.left = self.x + self.padding
        self.right = self.x + self.width - self.padding
        self.bottom = self.y + self.height - 56
        self.draw.rounded_rectangle((self.x, self.y, self.x + self.width, self.y + self.height),
                                    25, fill=PHONE, outline="#a4abb8", width=2)
        self.header(routine, section, mode)
        tabs_y = self.y + 66
        if frame or unavailable_video:
            media_y, media_height = self.y + 62, 199 if frame else 94
            self.media(frame, (self.left, media_y, self.right - self.left, media_height),
                       background="#17202d" if frame else "#e0e4eb")
            if unavailable_video:
                self.text(self.left + 15, media_y + 36, unavailable_video, 19, MUTED)
            tabs_y = media_y + media_height + 12
        tabs = ("Timeline", "Score", "Notes") if english else ("动作时间线", "波形图", "笔记")
        for index, title in enumerate(tabs):
            tab_width = (self.right - self.left) // 3
            tab_x = self.left + index * tab_width
            self.text(tab_x + tab_width // 2, tabs_y + 12, title, 19,
                      INK if index == selected_tab else MUTED, anchor="mt")
            if index == selected_tab:
                self.draw.rounded_rectangle((tab_x + 4, tabs_y + 38, tab_x + tab_width - 4, tabs_y + 41),
                                            2, fill=RED)
        self.content_y = tabs_y + 51

    def text(self, x, y, value, size, color=INK, width=None, anchor="lt"):
        font = self.card.font(size)
        if width is not None:
            lines = wrapped_lines(self.draw, value, font, width, 1)
            value = lines[0] if lines else ""
        self.draw.text((x, y), value, font=font, fill=color, anchor=anchor)

    def header(self, routine, section, mode):
        top = self.y + 13
        self.draw.rounded_rectangle((self.left, top, self.left + 103, top + 37), 18, fill="white", outline=SEPARATOR)
        self.draw.line([(self.left + 22, top + 11), (self.left + 15, top + 18), (self.left + 22, top + 25)],
                       fill=INK, width=3)
        for x, direction in ((self.left + 52, -1), (self.left + 85, 1)):
            self.draw.polygon([(x - 5 * direction, top + 12), (x + 5 * direction, top + 18),
                               (x - 5 * direction, top + 24)], fill=INK)
            self.draw.line((x + 7 * direction, top + 11, x + 7 * direction, top + 25), fill=INK, width=2)
        group_x = self.left + 117
        self.draw.rounded_rectangle((group_x, top, self.right, top + 37), 18, fill="white", outline=SEPARATOR)
        mode_width = ceil(self.draw.textlength(mode, font=self.card.font(18)))
        chevron = group_x + max(58, mode_width + 22)
        self.text(group_x + 12, top + 10, mode, 18, RED)
        self.draw.line([(chevron - 5, top + 16), (chevron, top + 21), (chevron + 5, top + 16)],
                       fill=RED, width=2)
        self.text(chevron + 15, top + 11, routine + (" · " + section if section else ""),
                  15, RED, self.right - chevron - 28)

    def media(self, image, box, background):
        x, y, width, height = box
        surface = Image.new("RGB", (width, height), background)
        if image:
            fitted = ImageOps.contain(image.convert("RGB"), (width, height), Image.Resampling.LANCZOS)
            surface.paste(fitted, ((width - fitted.width) // 2, (height - fitted.height) // 2))
        mask = Image.new("L", (width, height))
        ImageDraw.Draw(mask).rounded_rectangle((0, 0, width - 1, height - 1), 14, fill=255)
        self.card.image.paste(surface, (x, y), mask)

    def timeline(self, rows, at, linked=True, *, layout=None, presentation=None, music_range=None):
        focus = active_row(rows, at) if linked and not is_music_reference(at, music_range) else None
        if focus is not None and is_music_reference(rows[focus]["time"], music_range):
            focus = None
        if not rows:
            self.empty("缺少可用动作时间线")
            return focus

        start = 0
        if presentation == "block-cards":
            selected = focus or 0
            start = next((index for index in range(selected, -1, -1)
                          if rows[index].get("block") is not None), 0)
            end = next((index for index in range(selected + 1, len(rows))
                        if rows[index].get("block") is not None), len(rows))
            rows = rows[start:end]
            if focus is not None:
                focus -= start
        if layout:
            self.cycling_timeline(rows, focus, sprint=layout == "load-tempo", music_range=music_range)
            return None if focus is None else focus + start

        reading_right = self.right - 15
        width = reading_right - self.left - 19
        has_phrase_column = any(row.get("musicPhraseCounts") for row in rows)

        def uses_phrase_columns(row):
            return row.get("musicPhraseCounts") or (has_phrase_column and score_metadata(row.get("repetitions")))

        def phrase_header_extra(row):
            if not uses_phrase_columns(row):
                return 0
            extra = 21 * max(0, len(row.get("musicPhraseCounts") or []) - 1)
            return extra + (16 if not row.get("actionRows") and score_metadata(row.get("counts")) else 0)

        def header_extra(row):
            return max(phrase_header_extra(row), 15 if is_music_reference(row["time"], music_range) else 0)

        def row_text(row):
            mapped = {value["actionLine"]: value["counts"] for value in row.get("actionRows", [])}
            action = []
            if mapped:
                for index, line in enumerate(row["action"].splitlines()):
                    count = mapped.get(index)
                    wrapped = wrapped_lines(self.draw, line, self.card.font(18), width - (56 if count else 0), 4)
                    action.extend((value, count if i == 0 else None) for i, value in enumerate(wrapped))
                action = action[:max(1, min(12, (self.bottom - self.content_y - 110) // 21))]
            else:
                action = [(value, None) for value in wrapped_lines(self.draw, row["action"], self.card.font(18), width, 4)]
            note = wrapped_lines(self.draw, row.get("coaching") or "", self.card.font(14), width, 2)
            return action, note, 35 + header_extra(row) + len(action) * 21 + len(note) * 16

        first = self.visible_timeline_start(rows, focus, row_text)
        y = self.content_y
        self.draw.rounded_rectangle((self.left, y, self.right, self.bottom - 6), 14, fill="white")
        block = next((index for index in range(first, -1, -1) if rows[index].get("block") is not None), None)
        if block is not None and block < first:
            y = self.block_header(rows[block], y)
        for index in range(first, len(rows)):
            row = rows[index]
            current = index == focus
            action, note, height = row_text(row)
            has_header = row.get("block") is not None
            if y + height + (26 if has_header else 0) > self.bottom - 8:
                break
            if has_header:
                y = self.block_header(row, y)
            self.timeline_row_background(row, y, height, current)
            self.text(self.left + 13, y + 10, clock(row["time"]), 17, RED if current else MUTED)
            if is_music_reference(row["time"], music_range):
                self.text(self.left + 13, y + 29, "音乐时间", 12, MUTED)
            counts = "" if row.get("actionRows") else score_metadata(row.get("counts"))
            repetitions = score_metadata(row.get("repetitions"))
            if uses_phrase_columns(row):
                phrases = row.get("musicPhraseCounts") or []
                reps_left = reading_right - 64
                phrase_center = reps_left - 33
                lyric_right = phrase_center - 32
                for j, value in enumerate(phrases):
                    phrase = value.replace("x", "×").replace("X", "×")
                    half = min(28, self.draw.textlength(phrase, font=self.card.font(13)) / 2 + 6)
                    top = y + 21 * j
                    self.draw.rounded_rectangle((phrase_center-half, top+7, phrase_center+half, top+26), 8, fill="#eceef1")
                    self.text(phrase_center, top+10, phrase, 13, MUTED, half*2-8, "mt")
                if repetitions:
                    self.text(reps_left, y+11, f"REPS {repetitions}", 14, MUTED, 64)
                if counts:
                    self.text(reading_right, y+8+21*max(1, len(phrases)), counts, 14, MUTED, 126, "rt")
            else:
                if repetitions:
                    counts = f"{counts}  REPS {repetitions}".lstrip()
                if counts:
                    self.text(reading_right, y+11, counts, 14, MUTED, 126, "rt")
                lyric_right = reading_right - (132 if counts else 0)
            if lyric := split_legacy_music(row):
                self.text(self.left + 65, y + 11, lyric, 14,
                          RED if current else MUTED, max(1, lyric_right - self.left - 65))
            detail_y = y + 32 + header_extra(row)
            for value, count in action:
                self.text(self.left + 13, detail_y, value, 18)
                if count:
                    self.text(reading_right, detail_y, count, 14, MUTED, anchor="rt")
                detail_y += 21
            for value in note:
                self.text(self.left + 13, detail_y, value, 14, MUTED)
                detail_y += 16
            y += height
        return None if focus is None else focus + start

    def cycling_timeline(self, rows, focus, *, sprint, music_range=None):
        columns = cycling_headers(sprint)
        gutter = 7
        left, right = self.left + 13, self.right - 13
        position_width = right - left - gutter * (len(columns) - 1) - sum(width or 0 for _, width in columns)
        slots = []
        x = left
        for label, width in columns:
            width = width or position_width
            slots.append((label, x, width))
            x += width + gutter

        def row_text(row):
            cycling, coaching = cycling_reading(row, sprint=sprint)
            action = wrapped_lines(self.draw, row["action"], self.card.font(17), position_width, 5)
            context = " · ".join(filter(None, (row.get("music"), score_metadata(row.get("counts")),
                                              score_metadata(row.get("repetitions")), coaching)))
            note = wrapped_lines(self.draw, context, self.card.font(13), position_width, 3)
            keys = ("resistance", "pace") if sprint else ("resistance", "pace", "intensity")
            parameters = [wrapped_lines(self.draw, cycling.get(key) or "—", self.card.font(14), width, 4)
                          for key, (_, _, width) in zip(keys, slots[2:])]
            reference_height = 27 if is_music_reference(row["time"], music_range) else 0
            height = 22 + max(len(action) * 19 + len(note) * 15, max(map(len, parameters)) * 16, reference_height)
            return action, note, parameters, height

        first = self.visible_timeline_start(rows, focus, row_text)
        y = self.content_y
        self.draw.rounded_rectangle((self.left, y, self.right, self.bottom - 6), 14, fill="white")
        block = next((index for index in range(first, -1, -1) if rows[index].get("block") is not None), None)
        if block is not None and block < first:
            y = self.block_header(rows[block], y, sprint=sprint, english=True)
        elif block is None and sprint and has_sprint_intro(rows):
            y = self.block_header(rows[0], y, sprint=True, english=True)
        for index in range(first, len(rows)):
            row = rows[index]
            current = index == focus
            action, note, parameters, height = row_text(row)
            has_header = row.get("block") is not None
            if y + height + (26 if has_header else 0) > self.bottom - 8:
                break
            if has_header:
                y = self.block_header(row, y, sprint=sprint, english=True)
            self.timeline_row_background(row, y, height, current, shows_level=not sprint, connected_level=True)
            self.text(slots[0][1], y + 10, clock(row["time"]), 15, RED if current else MUTED)
            if is_music_reference(row["time"], music_range):
                self.text(slots[0][1], y + 28, "Music", 11, MUTED)
            detail_y = y + 10
            for line in action:
                self.text(slots[1][1], detail_y, line, 17)
                detail_y += 19
            for line in note:
                self.text(slots[1][1], detail_y, line, 13, MUTED)
                detail_y += 15
            for lines, (label, x, _) in zip(parameters, slots[2:]):
                emphasized = label in {"Load", "PI"} and lines != ["—"]
                if emphasized:
                    text_width = max(self.draw.textlength(line, font=self.card.font(14)) for line in lines)
                    self.draw.rounded_rectangle((x - 4, y + 7, x + text_width + 4, y + 9 + 16 * len(lines)),
                                                4, fill=HIGHLIGHT if not current else "white")
                for offset, line in enumerate(lines):
                    color = RED if emphasized else MUTED if line == "—" else INK
                    self.text(x, y + 10 + offset * 16, line, 14, color)
            y += height

    def visible_timeline_start(self, rows, focus, row_text):
        if focus is None:
            return 0
        first = max(0, focus - 2)
        available = self.bottom - self.content_y - 8
        while first < focus:
            visible = rows[first:focus + 1]
            header_space = 26 * (sum(row.get("block") is not None for row in visible)
                                 + (visible[0].get("block") is None))
            if sum(row_text(row)[-1] for row in visible) + header_space <= available:
                break
            first += 1
        return first

    def timeline_row_background(self, row, y, height, current, *, shows_level=True, connected_level=False):
        if current:
            self.draw.rounded_rectangle((self.left + 2, y, self.right - 2, y + height), 10, fill=HIGHLIGHT)
            self.draw.polygon([(self.left + 5, y + 14), (self.left + 5, y + 22), (self.left + 11, y + 18)],
                              fill=RED)
        else:
            self.draw.line((self.left + 13, y + height, self.right - 13, y + height), fill=SEPARATOR)
        if shows_level and (color := level_rgb(row)):
            if connected_level:
                self.draw.rectangle((self.right - 8, y, self.right - 4, y + height - 1), fill=color)
            else:
                self.draw.rounded_rectangle((self.right - 8, y + 5, self.right - 4, y + height - 5), 2, fill=color)

    def block_header(self, row, y, *, sprint=False, english=False):
        self.text(self.left + 13, y + 7, repeat_title(row, sprint=sprint, english=english),
                  15, MUTED, self.right - self.left - 26)
        self.draw.line((self.left + 13, y + 24, self.right - 13, y + 24), fill=SEPARATOR)
        return y + 26

    def pdf(self, image, page, total):
        y = self.content_y
        self.text(self.left + 3, y + 4, "原版波形图", 19)
        self.text(self.right - 3, y + 5, f"{page} / {total}", 16, MUTED, anchor="rt")
        self.media(image, (self.left, y + 28, self.right - self.left, self.bottom - y - 37), background="white")

    def empty(self, message, detail=None):
        y = self.content_y
        self.draw.rounded_rectangle((self.left, y, self.right, self.bottom - 6), 14, fill="white")
        self.text(self.left + 15, y + 22, message, 19, INK, self.right - self.left - 30)
        if detail:
            self.text(self.left + 15, y + 56, detail, 15, MUTED, self.right - self.left - 30)

    def transport(self, at, duration):
        if not isfinite(duration) or duration <= 0:
            return
        y = self.bottom
        self.draw.rectangle((self.x + 3, y, self.x + self.width - 3, y + 32), fill="#f7f8fa")
        center = (self.left + 18, y + 24)
        self.draw.ellipse((center[0] - 17, center[1] - 17, center[0] + 17, center[1] + 17), fill=RED)
        self.draw.polygon([(center[0] - 4, center[1] - 7), (center[0] - 4, center[1] + 7),
                           (center[0] + 7, center[1])], fill="white")
        start, end = self.left + 49, self.left + 194
        dot = round(start + (end - start) * min(1, max(0, at / duration)))
        self.draw.rounded_rectangle((start, y + 22, end, y + 26), 2, fill="#c9ced6")
        if dot > start:
            self.draw.line((start, y + 24, dot, y + 24), fill=RED, width=4)
        self.draw.ellipse((dot - 7, y + 17, dot + 7, y + 31), fill="white", outline="#d8dce3")
        self.text(self.left + 209, y + 17, f"{clock(at)} / {clock(duration)}", 15, MUTED, 111)
        right = self.right - 5
        self.draw.line([(right - 15, y + 14), (right - 15, y + 33), (right - 9, y + 28),
                        (right - 3, y + 33), (right - 3, y + 14), (right - 15, y + 14)],
                       fill=INK, width=2)
