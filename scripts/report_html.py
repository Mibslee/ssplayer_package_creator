"""Render the full offline result as a self-contained visual review page."""

from base64 import b64encode
from html import escape
from io import BytesIO
from PIL import Image

from delivery_policy import CHECK_NAMES
from music_phrases import split_legacy_music
from qa_phone import (clock_overlap_label, cycling_headers, cycling_reading, has_sprint_intro,
                      is_music_reference, level_rgb, repeat_title)
from ssroutine import cycling_layout
from subtitle_check import subtitle_summary

CSS = """
:root{color-scheme:light;--page:#eef1f5;--ink:#152338;--muted:#526178;--line:#dce3eb;
--paper:#fff;--primary:#19604c;--warn:#884006}
*{box-sizing:border-box}body{margin:0;background:var(--page);color:var(--ink);
font:15px/1.58 -apple-system,BlinkMacSystemFont,"Segoe UI","Microsoft YaHei",sans-serif}
main{max-width:1160px;margin:auto;padding:32px clamp(14px,4vw,42px) 46px}
header,.panel{background:var(--paper);border:1px solid var(--line);border-radius:16px;padding:24px;margin-bottom:20px}
h1,h2,p{margin:0}h1{font-size:clamp(30px,5vw,56px);line-height:1.13;margin:7px 0 12px}
h2{font-size:22px;margin-bottom:10px}.muted{color:var(--muted)}.kicker{letter-spacing:.08em;color:var(--primary);font-weight:700}
.stats{display:grid;grid-template-columns:repeat(auto-fit,minmax(132px,1fr));gap:10px;margin-top:18px}
.stat{background:var(--page);border-radius:9px;padding:10px 12px}.stat strong{display:block;font-size:22px}
img{width:100%;height:auto;display:block;border-radius:10px}
details{border:1px solid var(--line);border-radius:10px;margin:8px 0;overflow:hidden}
summary{cursor:pointer;padding:12px 14px;font-weight:600}.body{padding:0 14px 14px}
.track{display:grid;grid-template-columns:minmax(95px,auto) 1fr auto;gap:10px;align-items:start}
.track span:last-child{font-weight:600;color:var(--primary)}.review span:last-child{color:var(--warn)}
dl{display:grid;grid-template-columns:max-content 1fr;column-gap:16px;row-gap:3px;margin:4px 0}
dt{color:var(--muted)}dd{margin:0;overflow-wrap:anywhere}.cues{padding-left:22px}
.rpm-cues{width:100%;table-layout:fixed;border-collapse:collapse;text-align:left}
.rpm-cues th,.rpm-cues td{padding:8px 9px;border-bottom:1px solid var(--line);vertical-align:top}
.rpm-cues thead{background:var(--page);color:var(--muted)}
.rpm-cues th:first-child{width:58px}.rpm-cues th:nth-child(3){width:110px}
.rpm-cues th:nth-child(4){width:94px}.rpm-cues th:nth-child(5){width:64px}
.rpm-cues tr:last-child td{border-bottom:0}
.rpm-cues time{font-variant-numeric:tabular-nums;font-weight:650}
.rpm-action{white-space:pre-line;overflow-wrap:anywhere}
.rpm-meta{color:var(--muted);font-size:.85em;white-space:pre-line;overflow-wrap:anywhere}
.rpm-resistance{font-weight:650;overflow-wrap:anywhere}
.rpm-pace,.rpm-pi{overflow-wrap:anywhere}
.rpm-cues .rpm-pi{position:relative;padding-right:15px}
.rpm-cues .cycling-focus{color:var(--primary);font-weight:700}
.rpm-pi span{position:absolute;right:5px;top:0;bottom:-1px;width:4px;background:var(--pi-color)}
.rpm-block td{background:var(--page);font-size:.9em;font-weight:650;vertical-align:middle}
.note{padding:12px 14px;border-radius:8px;background:#fff6e8;color:#773600;margin-bottom:9px}
.note.blocked{background:#fff0f0;color:#91232b}.delivery{margin-top:12px;font-weight:700}
.delivery.blocked{color:#91232b}.delivery.ready{color:var(--primary)}.delivery.limited{color:var(--warn)}
footer{color:var(--muted);font-size:13px;overflow-wrap:anywhere}
@media(max-width:550px){header,.panel{padding:16px}.track{grid-template-columns:1fr auto}
.track span:nth-child(2){grid-row:2;grid-column:1/-1}.track span:last-child{grid-column:2;grid-row:1}
.rpm-cues th,.rpm-cues td{padding:7px 4px;font-size:.9em}.rpm-cues th:first-child{width:38px}
.rpm-cues th:nth-child(3){width:66px}.rpm-cues th:nth-child(4){width:48px}
.rpm-cues th:nth-child(5){width:36px}.rpm-pi span{right:3px}}
"""

VARIANTS = {"standard": "正曲", "alternative": "替换曲", "bonus": "加曲"}
STATES = {"measured": "对位吻合", "review": "对位待核对", "unlocated": "无定位",
          "approximate": "近似定位", "visuallyConfirmed": "按画面定位"}


def show(value):
    return escape(str(value), quote=True)


def clock(seconds):
    whole = int(seconds)
    return f"{whole // 60}:{whole % 60:02d}"


def card(label, value):
    return f'<div class="stat"><strong>{show(value)}</strong>{show(label)}</div>'


def cycling_cue_table(cues, *, sprint=False, music_range=None):
    labels = [label for label, _ in cycling_headers(sprint)]
    entries = []
    if sprint and has_sprint_intro(cues):
        entries.append(f'<tr class="rpm-block"><td colspan="{len(labels)}">Intro</td></tr>')
    for cue in cues:
        if cue.get("block") is not None:
            title = repeat_title(cue, sprint=sprint, english=True)
            entries.append(f'<tr class="rpm-block"><td colspan="{len(labels)}">{show(title)}</td></tr>')
        cycling, coaching = cycling_reading(cue, sprint=sprint)
        metadata = " · ".join(value for value in (cue.get("counts"), f"Score p. {cue['page']}") if value)
        note = f'<div class="rpm-meta">{show(coaching)}</div>' if coaching else ""
        intensity = ""
        if not sprint:
            rgb = level_rgb(cue)
            color = "#" + "".join(f"{component:02x}" for component in rgb) if rgb else None
            stripe = f'<span aria-hidden="true" style="--pi-color:{color}"></span>' if color else ""
            intensity_value = cycling.get("intensity")
            emphasis = " cycling-focus" if intensity_value else ""
            intensity = f'<td class="rpm-pi{emphasis}">{show(intensity_value or "—")}{stripe}</td>'
        resistance_emphasis = " cycling-focus" if sprint and cycling.get("resistance") else ""
        reference = '<div class="rpm-meta">Music time</div>' if is_music_reference(cue["time"], music_range) else ""
        entries.append(
            f'<tr><td><time datetime="PT{show(cue["time"])}S">{show(clock(cue["time"]))}</time>{reference}</td>'
            f'<td><strong class="rpm-action">{show(cue["action"])}</strong>'
            f'<div class="rpm-meta">{show(metadata)}</div>{note}</td>'
            f'<td class="rpm-resistance{resistance_emphasis}">{show(cycling.get("resistance") or "—")}</td>'
            f'<td class="rpm-pace">{show(cycling.get("pace") or "—")}</td>{intensity}</tr>'
        )
    headers = "".join(f'<th scope="col">{label}</th>' for label in labels)
    return f'<table class="rpm-cues"><thead><tr>{headers}</tr></thead><tbody>{"".join(entries)}</tbody></table>'



def track_panel(track, song, has_video, *, layout=None):
    section = f"{track['section']} · {VARIANTS.get(track['variant'], track['variant'])}"
    title = track["title"] or track["section"]
    status = STATES[track["status"]]
    needs_review = track["status"] == "review" or (has_video and track["chapter"] is None) or not track["decoded"]
    overlap = track.get("partialClockOverlap")
    music_range = (overlap["trackStart"], overlap["trackEnd"]) if overlap else None
    if track.get("recoverableActionSeek"):
        needs_review = True
        status = "可校准 · 待更新包内证据"
    elif overlap and track["status"] != "review":
        status = "视频与音乐部分对齐"
    elif track["status"] == "visuallyConfirmed" and track["cueRows"]:
        status = "视频章节可打开 · 动作仅供参照"
    if not track["decoded"]:
        status = "解码待核对"
    rows = [("音乐时长", clock(track["duration"])),
            ("原谱入口", f"第 {track['pdfPage']} 个物理页" if track["pdfPage"] else "无指定页"),
            ("动作提示", f"{track['cueRows']} 条")]
    if track["cueRows"] and "videoTargets" in track:
        rows.append(("动作对应的视频位置", f"{track['videoTargets']} / {track['cueRows']} 条（离线推演）"))
    if function := track.get("sectionFunction"):
        function_status = track.get("sectionFunctionCheck")
        evidence = f"{function['name']} · 原谱第 {function['page']} 页"
        if function_status in {"manual", "contradiction"}:
            needs_review = True
            evidence += " · 待人工复核" if function_status == "manual" else " · 与原谱矛盾"
        rows.append(("小节功能", evidence))
    if chapter := track["chapter"]:
        rows.append(("视频位置", f"{clock(chapter['start'])}–{clock(chapter['end'])}"))
    if overlap:
        rows.extend([("音乐对齐范围", clock_overlap_label(*music_range)),
                     ("视频对齐范围", clock_overlap_label(overlap["videoStart"], overlap["videoEnd"])),
                     ("视频备课", "范围内可跟随并跳转视频，范围外动作保留音乐时间。")])
    if track["windows"]:
        rows.append(("前／中／尾偏差", " / ".join(f"{window['offsetMS']:+.1f} ms（相关 {window['correlation']:.3f}、次峰差 {window['runnerUpGap']:.3f}）"
                                                for window in track["windows"])))
    if proof := track.get("packetClock"):
        rows.append(("音频包与时间戳", f"{proof['packetsVerified']:,} 个逐包匹配"))
    if track["decoded"]:
        rows.append(("音乐响度与峰值", f"{track['lufs']:.2f} LUFS · {track['truePeakDBTP']:.2f} dBTP"))
    content = "".join(f"<dt>{show(key)}</dt><dd>{show(value)}</dd>" for key, value in rows)
    actions = ""
    if song.get("cues"):
        if layout:
            rows_html = cycling_cue_table(song["cues"], sprint=layout == "load-tempo", music_range=music_range)
        else:
            entries = []
            for cue in song["cues"]:
                metadata = [f"原谱第 {cue['page']} 页"]
                if is_music_reference(cue["time"], music_range):
                    metadata.insert(0, "音乐时间")
                if cue.get("block") is not None:
                    metadata.insert(0, f"Block {cue['block']}")
                if lyric := split_legacy_music(cue):
                    metadata.append(lyric)
                if phrases := cue.get("musicPhraseCounts"):
                    metadata.append("乐句 " + " + ".join(phrases))
                metadata.extend(str(cue[key]) for key in ("counts", "repetitions") if cue.get(key))
                details = show(" · ".join(metadata))
                note = f"<br>{show(cue['coaching'])}" if cue.get("coaching") else ""
                entries.append(f"<li><strong>{show(clock(cue['time']))}</strong> {show(cue['action'])}"
                               f"<br><span class='muted'>{details}</span>{note}</li>")
            rows_html = f'<ol class="cues">{"".join(entries)}</ol>'
        label = "Action timeline and score pages" if layout else "查看包内动作时间线与原谱页"
        actions = f'<details><summary>{label}</summary>{rows_html}</details>'
    if points := track.get("actionTextReviewPoints"):
        comparison = "".join(
            f"<li>第 {point['page']} 页 · {show(clock(point['trackSecond']))}"
            f"<br>原谱候选 {show(point['sourceAction'])}<br>包内动作 {show(point['deliveredAction'])}</li>"
            for point in points)
        actions += f'<details><summary>原谱动作文字待比较（{len(points)}）</summary><ol>{comparison}</ol></details>'
    cls = "track review" if needs_review else "track"
    return needs_review, (f'<details><summary class="{cls}"><span>{show(section)}</span>'
                          f'<span>{show(title)}</span><span>{show(status)}</span></summary>'
                          f'<div class="body"><dl>{content}</dl>{actions}</div></details>')


def delivery_notes(items, heading, *, blocked=False):
    if not items:
        return ""
    style = "note blocked" if blocked else "note"
    notes = "".join(
        f'<p class="{style}"><strong>{show(CHECK_NAMES.get(row["check"], row["check"]))}</strong>'
        f' · {show(row["detail"])}</p>'
        for row in items
    )
    return f'<section class="panel"><h2>{heading}</h2>{notes}</section>'


def write_html(folder, manifest, report):
    tracks = report["tracks"]
    layout = cycling_layout(manifest)
    panels = [track_panel(track, song, bool(manifest.get("video")), layout=layout)
              for track, song in zip(tracks, manifest["music"])]
    delivery_sections = ""
    review = "".join(panel for problem, panel in panels if problem)
    if delivery := report.get("delivery"):
        status, label = {"ready": ("ready", "离线交付检查通过"),
                         "readyWithLimitations": ("limited", "离线可交付 · 已核实原始资料限制"),
                         "blocked": ("blocked", "待修订 · 暂不可提交")}[delivery["status"]]
        verification = f'<p class="delivery {status}">{label} · 实际 App 导入与操作需独立验收</p>'
        delivery_sections += delivery_notes(delivery["blockers"], "交付前需要修正", blocked=True)
        delivery_sections += delivery_notes(delivery["limitations"], "原始资料限制")
    else:
        verification = '<p class="delivery">离线质检 · 投稿资格待核验</p>'
        review = ("".join(f'<p class="note blocked">{show(issue)}</p>' for issue in report["blockingIssues"])
                  + "".join(f'<p class="note">{show(reason)}</p>'
                            for check in report["checks"].values() for reason in check["conditions"])
                  + review)
    advisory = report.get("advisories", [])
    delivery_sections += delivery_notes([item for item in advisory if item.get("code") != "appReadiness"],
                                        "音频与视频观察")
    delivery_sections += delivery_notes([item for item in advisory if item.get("code") == "appReadiness"],
                                        "课表与 App 读取提示")
    if review:
        review = f'<section class="panel"><h2>需要复核的曲目和发现</h2>{review}</section>'
    normal = "".join(panel for problem, panel in panels if not problem)
    gaps = ""
    if report["sectionGaps"]:
        numbers = "、".join(f"T{number}" for number in report["sectionGaps"])
        gaps = f'<p class="muted">包内未使用的小节编号 · {show(numbers)}</p>'
    compact = BytesIO()
    with Image.open(folder / "3x3-overview.png") as source:
        source.convert("RGB").save(compact, format="JPEG", quality=85, optimize=True)
    image = b64encode(compact.getvalue()).decode("ascii")
    identity = f"{report['program']} {report['routine']}"
    stats = "".join([card("音乐解码", f"{sum(track['decoded'] for track in tracks)}/{len(tracks)}"),
                     card("实测对位吻合", f"{sum(track['status'] == 'measured' for track in tracks)} 个定位"),
                     card("原谱入口", sum(bool(track["pdfPage"]) for track in tracks)),
                     card("包内动作时间线", f"{sum(track['cueRows'] > 0 for track in tracks)}/{len(tracks)} 首")])
    if partial := sum(bool(track.get("partialClockOverlap")) for track in tracks):
        stats += card("已声明部分对齐", f"{partial} 个小节")
    picture = report.get("videoInfo")
    subtitle_panel = ""
    if picture:
        video = f"{picture['width']}×{picture['height']} · {picture['codec'].upper()} · {picture['bitrateKbps']:,} kb/s"
        stats += card(f"视频 · {picture['bytes'] / (1024 * 1024):,.0f} MiB", video)
        track_subtitles, screen_subtitles = subtitle_summary(picture, report["screenSubtitles"])
        samples = folder / "subtitle-samples.jpg"
        sample_image = ""
        if samples.is_file():
            encoded = b64encode(samples.read_bytes()).decode("ascii")
            sample_image = f'<details><summary>查看有取样时间的画面</summary><img alt="字幕采样帧" src="data:image/jpeg;base64,{encoded}"></details>'
        subtitle_panel = (f'<section class="panel"><h2>字幕</h2><p>{show(track_subtitles)}</p>'
                          f'<p>{show(screen_subtitles)}</p>{sample_image}</section>')
    meta = " · ".join([report["credit"] or "未署名", f"版本 {report.get('revisionLabel', report['revision'])}",
                       report["releaseDate"] or "发行时间待核对",
                       f"{report['madeAtLabel']} {report['madeAt'][:19].replace('T', ' ')}"])
    html = f"""<!doctype html>
<html lang="zh-Hans"><meta charset="utf-8"><meta name="viewport" content="width=device-width, initial-scale=1">
<title>{show(identity)} · SSplayer 资源包质检</title><style>{CSS}</style>
<main>
<header><div class="kicker">SSplayer · 离线资源包质检</div><h1>{show(identity)}</h1>
<p>{show(meta)}</p><div class="stats">{stats}</div>{verification}</header>
{delivery_sections}
<section class="panel"><h2>九宫格总览</h2><img alt="九宫格质检图" src="data:image/jpeg;base64,{image}"></section>
{subtitle_panel}
{review}
<section class="panel"><h2>其他曲目</h2>{normal or '<p class="muted">曲目都已列在复核区。</p>'}{gaps}</section>
<footer><p>本页使用包内文件进行离线检查。App 导入、播放和排课结果由实际安装验收确认。</p>
<p>完整文件 SHA-256 {show(report['sha256'])}</p></footer>
</main></html>
"""
    (folder / "report.html").write_text(html, encoding="utf-8")
