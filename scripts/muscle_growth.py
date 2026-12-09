"""Read the Chinese score layout for LeFit Muscle Growth courses."""

import re
import unicodedata


PROGRAM = "LKMG"
ROSTER = (
    ("T1", "热身", r"1[. _-]+热身", r"1[. ]+热身"),
    ("T2", "增强式", r"2[. _-]+增强式", r"2[. ]+增强式"),
    ("T3A", "下肢 A1", r"3[. _-]+下肢[ ]*A1", r"A1[. ]+下肢"),
    ("T3B", "下肢 A2", r"3[. _-]+下肢[ ]*A2", r"A2[. ]+下肢"),
    ("T4A", "上肢推 B1", r"4[. ]1[. _-]*上肢推[ ]*B1", r"B1[. ]+上肢推"),
    ("T4B", "上肢拉 C1", r"4[. ]2[. _-]*上肢拉[ ]*C1", r"C1[. ]+上肢拉"),
    ("T5", "拉伸", r"5[. _-]+拉伸", r"5[. ]+拉伸"),
)
CLOCK = r"(\d{1,3}):([0-5]\d)"
TIMED = re.compile(rf"{CLOCK}(?:\s*[-–—]\s*{CLOCK})?")
SECONDS = re.compile(r"([1-9]\d{0,2})\s*(?:s|秒)", re.I)
MUSIC_TITLE = re.compile(rf"^\*?音乐\s*[-：:]?\s*(.*?)\s*\({CLOCK}\)\s*$", re.M)
GROUPS = {"第一轮": 1, "第二轮": 2, "第三轮": 3, "第四轮": 4}


def text_key(value):
    return re.sub(r"[^\w]", "", unicodedata.normalize("NFKC", value).casefold())


def title_key(value):
    return text_key(value).replace("headsintheclouds", "headintheclouds")


def audio_slot(stem):
    """Use whole role prefixes; A1/A2 and B1/C1 are consecutive recordings."""
    for code, _, prefix, _ in ROSTER:
        matched = re.fullmatch(rf"{prefix}\s*[-–—_]\s*(\S.*)", stem, re.I)
        if matched:
            return code, matched[1].strip()
    return None


def score_cover(text, routine):
    title = re.search(r"(?im)^MUSCLE\s*GROWTH\s*(\d+)\s*$", text)
    chinese = re.search(r"(?m)^肌肉塑造\s*(\d+)\s*$", text)
    return bool(title and chinese and int(title[1]) == int(chinese[1]) == int(routine))


def cue(time, page, action, **fields):
    return {"time": time, "page": page, "action": action, **fields}


def seconds_text(seconds):
    return f"{seconds} 秒"


def interval_rows(code, entries, page, notes, duration):
    if not all(len(row) == 2 and row[1] and SECONDS.fullmatch(row[0] or "") for row in entries):
        raise ValueError(f"{code} · 时长表有无法读取的动作或时长。")
    steps = [(row[1], int(SECONDS.fullmatch(row[0])[1])) for row in entries]
    cycle = sum(seconds for _, seconds in steps)
    if code == "T2":
        matched = re.search(r"完成\s*1\s*轮休息.*?共([两二三]|\d+)\s*轮", notes)
        if not matched or matched[1] not in {"两", "二", "2"} or cycle * 2 > duration + 1:
            raise ValueError("T2 · 原谱没有证实两轮动作结构，请复核。")
        # The score gives durations only. No opening or rest clock is printed.
        durations = [seconds_text(length) for _, length in steps]
        timing = (f"每个动作 {durations[0]}" if len(set(durations)) == 1
                  else "按动作顺序计时 " + "／".join(durations))
        return [cue(0, page, "\n".join(name for name, _ in steps),
                    coaching=f"{timing}，动作之间无间歇。完成一轮后休息，共两轮。")]

    if code != "T5" or cycle > duration + 1:
        raise ValueError(f"{code} · 仅有时长的表格需要确认时间轴起点。")
    rows, start = [], 0
    for name, length in steps:
        rows.append(cue(start, page, name, coaching=seconds_text(length)))
        start += length
    rows[0]["coaching"] += " · 从音乐起点按原谱顺序计时"
    return rows


def time_rows(code, entries, page, notes, duration):
    lower_body = code in {"T3A", "T3B"}
    if lower_body and (len(entries) != 6 or not re.search(r"3\s*个动作为\s*1\s*组.*?共完成\s*2\s*组", notes, re.S)):
        raise ValueError(f"{code} · 两组各三动作须有原谱说明。")
    parsed = []
    for index, row in enumerate(entries):
        lead = row[0] if len(row) == 4 else None
        contents = row[1:] if len(row) == 4 else row
        clock, action = contents[:2]
        pace = contents[2] if len(contents) == 3 else None
        timing = TIMED.fullmatch(clock or "")
        if not timing or not action:
            raise ValueError(f"{code} · 动作表有无法读取的动作或时间。")
        start = 60 * int(timing[1]) + int(timing[2])
        end = 60 * int(timing[3]) + int(timing[4]) if timing[3] else None
        group = GROUPS.get(lead) if lead else None
        if lower_body and index % 3 == 0:
            group = index // 3 + 1
        if (lead and not group) or (parsed and start <= parsed[-1][0]) or start >= duration:
            raise ValueError(f"{code} · 动作开始时间或轮次异常。")
        if end is not None and (end <= start or (index < len(entries) - 1 and end > duration)):
            raise ValueError(f"{code} · 动作结束时间异常。")
        parsed.append((start, end, action, pace, group))

    rows = []
    if parsed[0][0] > 0:
        equipment = re.search(r"器械准备：([^。\n]+)", notes)
        info = {"coaching": equipment[1].strip()} if equipment else {}
        if parsed[0][-1] == 1:
            info["block"] = 1
        rows.append(cue(0, page, "准备", **info))
    group, last_group = None, 0
    for index, (start, end, action, pace, new_group) in enumerate(parsed):
        fields = {}
        if new_group is not None:
            if new_group != last_group + 1:
                raise ValueError(f"{code} · 轮次顺序待复核。")
            group = last_group = new_group
            if index or not rows:
                fields["block"] = last_group
        details = []
        if end is not None:
            details.append(seconds_text(end - start))
        if pace:
            details.append("节奏 " + pace)
        if group == 3 and "15 次以上" in notes:
            details.append("目标 15 次以上")
        if end is not None and end > duration:
            if index != len(parsed) - 1 or end - duration > 5:
                raise ValueError(f"{code} · 原谱动作明显超出录音，需核对录音版本。")
            details.append(f"音乐约提前 {round(end - duration)} 秒结束")
        if details:
            fields["coaching"] = " · ".join(details)
        rows.append(cue(start, page, action, **fields))
        if index == len(parsed) - 1 or end is None:
            continue
        next_start, _, _, _, next_group = parsed[index + 1]
        if end > next_start:
            raise ValueError(f"{code} · 原谱动作时段重叠。")
        if end < next_start:
            rows.append(cue(end, page, "组间休息" if next_group else "休息／换动作",
                            coaching=seconds_text(next_start - end)))
    return rows


def read_score(path, songs, routine):
    """Read each physical table under its nearest named recording heading."""
    import pdfplumber

    by_section = {}
    with pdfplumber.open(path) as pdf:
        if not score_cover(pdf.pages[0].extract_text(x_tolerance=1) or "", routine):
            raise ValueError("原谱封面的 MUSCLE GROWTH 与肌肉塑造编号必须一致。")
        for number, page in enumerate(pdf.pages[1:], 2):
            prior_bottom = 0
            for table in sorted(page.find_tables(), key=lambda item: item.bbox[1]):
                cells = table.extract(x_tolerance=1)
                top, bottom = table.bbox[1], table.bbox[3]
                headers = tuple(cell or "" for cell in cells[0])
                if headers not in {("音乐", "动作"), ("音乐", "动作", "节奏"), ("音乐", "", "动作", "节奏")}:
                    prior_bottom = bottom
                    continue
                heading = page.crop((0, prior_bottom, page.width, top)).extract_text(x_tolerance=1) or ""
                prior_bottom = bottom
                matched = [(code, role) for code, role, _, label in ROSTER
                           if re.search(rf"(?m)^\s*{label}\s*$", heading)]
                titles = list(MUSIC_TITLE.finditer(heading))
                if len(matched) != 1 or len(titles) != 1:
                    raise ValueError(f"原谱第 {number} 页动作表缺少唯一的段落或曲名。")
                code, role = matched[0]
                if code in by_section:
                    raise ValueError(f"{code} · 原谱有多个动作表，需核对所属录音。")
                title = titles[0]
                by_section[code] = (role, number, title[1], 60 * int(title[2]) + int(title[3]), heading, cells[1:])

        expected = [entry[0] for entry in ROSTER]
        if list(by_section) != expected or [song["section"] for song in songs] != expected:
            raise ValueError("必须按原谱顺序保留热身、增强式、两首下肢、推、拉、拉伸。")
        track_rows = []
        for song in songs:
            code = song["section"]
            role, page, title, printed_duration, heading, entries = by_section[code]
            if song["variant"] != "standard" or title_key(song.get("title", "")) != title_key(title):
                raise ValueError(f"{code} · 曲名或录音类型与原谱第 {page} 页不匹配。")
            if abs(printed_duration - song["duration"]) > 2:
                raise ValueError(f"{code} · 录音时长与原谱第 {page} 页不匹配。")
            build = interval_rows if code in {"T2", "T5"} else time_rows
            rows = build(code, entries, page, heading, song["duration"])
            track_rows.append({"pages": [page], "rows": rows, "approved": False, "status": "review",
                               "sectionFunction": {"name": role, "page": page, "approved": False}})
        return len(pdf.pages), track_rows, []


def score_mismatches(songs, proposals):
    issues = []
    for song, proposal in zip(songs, proposals, strict=True):
        function = {key: proposal["sectionFunction"][key] for key in ("name", "page")}
        if song.get("sectionFunction") != function or song.get("pdfPage") != proposal["pages"][0]:
            issues.append(f"{song['section']} · 小节或原谱入口与对应动作表不符。")
        if song.get("cues") != proposal["rows"]:
            issues.append(f"{song['section']} · 原谱动作、时间、节奏或轮次与包内时间线不符。")
    return issues


def valid_chapter_review(song, video):
    """Chapter-level review must name real score actions observed across the clip."""
    observations = song.get("sourceChapterReview")
    chapter = song.get("chapter") or {}
    if not video or chapter.get("evidence") != "visuallyConfirmed":
        return False
    if not isinstance(observations, list) or not 3 <= len(observations) <= 12:
        return False
    actions = {action for row in song.get("cues") or [] for action in row["action"].splitlines()
               if action not in {"准备", "休息／换动作", "组间休息", "结束"}}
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
    return len(observed_actions) >= 2 and thirds == {0, 1, 2}
