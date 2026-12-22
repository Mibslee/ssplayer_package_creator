#!/usr/bin/env python3
"""Author and verify a single unencrypted SSplayer routine package."""

from __future__ import annotations

import argparse
from datetime import date
import hashlib
import json
import math
import os
import re
import shutil
import struct
import subprocess
import sys
import tempfile
import unicodedata
from collections import Counter
from contextlib import closing
from dataclasses import dataclass
from io import BytesIO
from pathlib import Path
from time import perf_counter

from app_catalog import NATIVE_PROGRAMS, catalog_check, catalogue_path, config_directory, require_catalogue_match
from cover_artwork import music_with_cover, prominent_qr
from delivery_policy import class_recording_demands, class_recording_findings, class_slot_recordings
from grit_evidence import check_grit_section_function, grit_song_key, grit_source_evidence
from grit_intervals import (read_interval_pages, interval_projection, reviewed_interval_durations,
                            validate_interval_review)
from media_analysis import (alignment_module, audio_packet_hash, class_format_suggestions, compression_bitrate,
                            compression_gain, reviewed_compression_picture,
                            efficient_video, extract_cues, has_visual_action_chapter, inspect_section_functions, locate_chapters,
                            map_recordings, measure, mismatched_rpm_parameters, original_peak_notice, probe, run,
                            recheck_visual_action_clock, timing_failure_detail, timing_windows, unresolved_repeat_times, verify_video_conversion,
                            video_info, video_quality_samples)
from rpm_score import read_rpm_outros, rpm_outro_roster_issues, rpm_title_key
from score_evidence import export_score_overview, export_score_pages, ocr_languages
from score_review import (check_format_reading, check_source_corrections, checked_format_decisions,
                          corrected_observations, reviewed_function_finding, reviewed_timeline_pages, reviewed_untimed,
                          unreviewed_rows, validate_corrections, valid_chapter_review as valid_source_chapter_review,
                          verify_timeline_recording)
from sprint_score import sprint_source_mismatches
from muscle_growth import (PROGRAM as MUSCLE_GROWTH, audio_slot as muscle_growth_slot,
                           printed_cover_numbers, read_score as read_muscle_growth_score,
                           score_mismatches as muscle_growth_mismatches)
from music_phrases import PHRASE as MUSIC_PHRASE, legacy_music, split_legacy_music
from package_revision import label_parts, package_stem, revision_fields
from score_clock import (lead_in_review, recording_rows, reference_pair, timing_evidence,
                         validate_clock, verify_recordings)


MAGIC = b"SSRT0001"
VERSION = "1.10.1"
MIB = 1024 * 1024
MAX_MANIFEST = 4 * MIB
MAX_PACKAGE = 12 * 1024 * MIB
MAX_PDF_MIB = 64
CYCLING_LAYOUT_FOR_PROGRAM = {"SPRINT": "load-tempo", "RPM": "resistance-pace-intensity"}
AUDIO = {"aac", "aif", "aiff", "flac", "m4a", "mp3", "wav"}
VIDEO = {"mp4", "m4v", "mov"}
PICTURE = {"jpg", "jpeg", "png"}
VARIANTS = {"standard", "bonus", "alternative", "combo45", "combo45Alternative", "combo45Bonus", "outro", "preClass"}
PROGRAM_ALBUMS = {
    "BODYCOMBAT": "BC", "BODYJAM": "BJ", "BODYPUMP": "BP", "BODYATTACK": "BA", "RPM": "RPM",
    "BODYPUMPHEAVY": "BPH", "BPHEAVY": "BPH", "BPH": "BPH",
    "BODYBALANCE": "BB", "BODYFLOW": "BB", "BODYSTEP": "BS",
    "BC": "BC", "BJ": "BJ", "BP": "BP", "BA": "BA", "BB": "BB", "BS": "BS",
    "CORE": "CORE", "TONE": "TONE", "GRIT": "GRIT", "DANCE": "DANCE", "LMDANCE": "DANCE",
}
PROGRAM_ALIASES = {**PROGRAM_ALBUMS, **{f"LESMILLS{name}": code for name, code in PROGRAM_ALBUMS.items()},
                   "莱美核心": "CORE", "莱美核心训练": "CORE", "莱美GRIT": "GRIT", "莱美TONE": "TONE",
                   "莱美有氧": "BA", "莱美有氧训练": "BA", "MUSCLEGROWTH": MUSCLE_GROWTH,
                   "肌肉塑造": MUSCLE_GROWTH, "乐刻自研肌肉塑造": MUSCLE_GROWTH}
# CustomProjectIcon raw values accepted by SSplayer, including legacy choices.
PROJECT_ICONS = frozenset({
    "battleRopes", "trampoline", "dance", "rowing", "boxing", "strength", "cycling", "running",
    "yoga", "swimming", "hiit", "music", "pilates", "core", "elliptical", "stairs", "climbing",
    "martialArts", "tennis", "badminton", "tableTennis", "basketball", "soccer", "volleyball",
    "skiing", "skating", "suspension", "medicineBall", "sled", "skiErg", "taiChi", "kettlebell",
    "stepAerobics", "jumpRope", "stretching", "barre", "functional", "crossTraining", "cooldown",
    "mindBody", "treadmill",
})
VIDEO_PROFILES = {"efficient": (None, None), "ipad": (1080, 1800), "compact": (720, 950)}


class RejectAudioEdit(argparse.Action):
    def __call__(self, parser, namespace, values, option_string=None):
        parser.error(f"{option_string} 已停用。制包保留原音频，响度或峰值调整请使用 App 的 Mix「歌单响度一致化」。")


def require(condition, reason):
    if not condition:
        raise ValueError(reason)


def extension(path):
    value = path.suffix.lower().lstrip(".")
    return "jpg" if value == "jpeg" else value


def digest(path):
    with path.open("rb") as source:
        with_hash = hashlib.sha256()
        while chunk := source.read(MIB):
            with_hash.update(chunk)
    return with_hash.hexdigest()


def identity(path):
    require(path.is_file(), f"Not a regular file: {path}")
    before = path.stat()
    value = {"ext": extension(path), "bytes": before.st_size, "sha256": digest(path)}
    after = path.stat()
    require((before.st_ino, before.st_size, before.st_mtime_ns) ==
            (after.st_ino, after.st_size, after.st_mtime_ns), f"File changed during analysis: {path.name}")
    return value


def checked_pdf_path(value):
    path = Path(value).resolve(strict=True)
    require(path.is_file() and extension(path) == "pdf",
            f"请选择可读取的原谱 PDF：{path.name}")
    size = path.stat().st_size
    require(size > 0, f"原谱 PDF 是空文件：{path.name}")
    require(size <= MAX_PDF_MIB * MIB,
            f"原谱 PDF 超过 {MAX_PDF_MIB} MiB：{path.name}。请使用保留页序和文字的压缩副本。")
    return path


def write_json(path, data):
    with path.open("x", encoding="utf-8") as output:
        json.dump(data, output, ensure_ascii=False, allow_nan=False, indent=2)
        output.write("\n")


def read_json(path):
    return json.loads(path.read_text(encoding="utf-8"))


def read_identity(value):
    program, routine, revision = value["program"], value["routine"], value["revision"]
    require(re.fullmatch(r"[A-Z][A-Z0-9]{1,15}", program) is not None, "Invalid program code")
    require(re.fullmatch(r"[A-Z0-9][A-Z0-9-]{0,15}", routine) is not None
            and (not routine.isdigit() or int(routine) > 0), "Invalid routine number")
    require(type(revision) is int and 0 < revision <= 2147483647, "Revision must be a positive integer")
    if "revisionLabel" in value:
        label_parts(value["revisionLabel"])
    if (text := value.get("releaseDate")) is not None:
        match = re.fullmatch(r"([0-9]{4})(?:Q[1-4]|-([0-9]{2})(?:-([0-9]{2}))?)?", text)
        require(match, "Use YYYY, YYYYQn, YYYY-MM or YYYY-MM-DD for the release date")
        date(int(match[1]), int(match[2] or 1), int(match[3] or 1))
    return program, routine, revision


def author_identity(project, routine):
    raw = project.strip().upper()
    key = re.sub(r"[\s._™®-]", "", raw)
    program = PROGRAM_ALIASES.get(key, raw)
    number = routine.strip().upper()
    prefixes = (key, program)
    if program == "BPH":
        number = re.sub(r"[\s._™®-]", "", number)
        prefixes += tuple(name for name, code in PROGRAM_ALIASES.items() if code == program)
    for prefix in prefixes:
        remainder = number.removeprefix(prefix).lstrip(" -_")
        if re.fullmatch(r"[0-9]+", remainder) and int(remainder) > 0:
            return program, str(int(remainder))
    return program, number


def labeled_album(path, program, routine, *, source=None):
    duration, media = source if source is not None else probe(path, "audio")
    tags = {key.lower(): value for key, value in media["format"].get("tags", {}).items()}
    album = re.sub("[^A-Z0-9]", "", tags.get("album", "").upper())
    names = "|".join(PROGRAM_ALBUMS)
    label = re.match(rf"^(?:LESMILLS)?({names})0*([1-9][0-9]{{0,2}})(?![0-9])", album)
    if program in PROGRAM_ALBUMS.values() and routine.isdigit() and label:
        source = PROGRAM_ALBUMS[label[1]], int(label[2])
        if source != (program, int(routine)):
            return duration, f"The album tag points to {source[0]} {source[1]}.", []
    attached = [stream["index"] for stream in media["streams"]
                if stream["codec_type"] == "video" and stream.get("disposition", {}).get("attached_pic")]
    return duration, None, attached


def track_stem(stem, program, routine):
    aliases = {program} | {name for name, code in PROGRAM_ALIASES.items() if code == program}
    names = "|".join(re.escape(name) for name in sorted(aliases, key=lambda name: (-len(name), name)))
    if program == "BPH":
        names += r"|(?:LES[ ._-]*MILLS[ ._-]*)?(?:BODY[ ._-]*PUMP|BP)[ ._-]*HEAVY[™®]?"
    release = ("0*" if routine.isdigit() else "") + re.escape(routine)
    match = re.match(rf"^(?:{names})[ ._-]*{release}[ ._-]+(.+)$", stem, re.I)
    return match[1] if match else stem


CORE_45_RECORDING = re.compile(r"^CR[ ._-]*45[ ._-]+(\d{1,2})[ ._-]+(.+)$", re.I)
BP_FORMAT_RECORDING = re.compile(
    r"^(?:\d{1,3}[ ._-]+)?(?:A[ ._-]*)?"
    r"(?:BP[ ._-]*45(?=$|[AB0-9 ._-])|EXPRESS(?=$|[ ._-]))", re.I)
UNFILMED_VARIANTS = {"alternative", "bonus", "combo45", "combo45Alternative", "combo45Bonus"}


def core_45_track_order(templates):
    """The CR45 filename uses class positions, not the printed track numbers."""
    orders = set()
    for template in templates:
        slots = template["slots"]
        if template["minutes"] != 45 or len(slots) != 9:
            continue
        if any(len(slot["sectionNumbers"]) != 1
               and not (len(slot["sectionNumbers"]) == 2 and slot["sectionNumbers"][1] == 1
                        and slot.get("name", "").strip().lower().startswith("bonus glute isolation"))
               for slot in slots):
            continue
        order = tuple(slot["sectionNumbers"][0] for slot in slots)
        if len(set(order)) == len(order):
            orders.add(order)
    return next(iter(orders)) if len(orders) == 1 else ()


def core_recording_stem(stem, track_order, track_tag=""):
    if match := CORE_45_RECORDING.fullmatch(stem):
        position, title = match.groups()
        position = int(position)
        if not 1 <= position <= len(track_order):
            return None
        number = track_order[position - 1]
        # A CR45 disc may be numbered in a different order from the printed
        # teaching sequence. Preserve its tagged discography track identity.
        if number >= 7 and (tag := re.fullmatch(r"0*(\d{1,2})(?:/\d{1,2})?", track_tag.strip())):
            candidate = int(tag[1])
            if candidate >= 7 and candidate in track_order:
                number = candidate
        return f"T{number} {title}"

    # CORE albums sometimes attach the song title directly to a two-digit
    # slot, including titles that begin with the single word "I".
    if match := re.match(r"^(0[1-9]|10)([A-Za-zÀ-ÖØ-öø-ÿ].+)$", stem):
        number, title = match.groups()
        if not re.match(r"^[AB](?:[ ._-]|$)", title, re.I):
            return f"T{int(number)} {title}"
    return stem


def cover_extension(source, names=None):
    from PIL import Image

    try:
        with Image.open(source) as image:
            ext = {"JPEG": "jpg", "PNG": "png"}.get(image.format)
            require(ext and all(1 <= size <= 8192 for size in image.size),
                    "Choose a JPEG or PNG image up to 8192 pixels per side.")
            image.load()
            if names:
                from text_cover import NAME_KEYS

                artwork_names = tuple(image.info.get(key) for key in NAME_KEYS)
                require(not any(artwork_names) or artwork_names == names,
                        "课程或套路名称已变更，请重新生成并确认文字封面。")
            return ext
    except (OSError, Image.DecompressionBombError) as error:
        raise ValueError("The cover image cannot be decoded.") from error


def cover_asset(path, names=None):
    require(path.is_file(), "Choose a local cover image.")
    with path.open("rb") as artwork:
        data = artwork.read(8 * MIB + 1)
    require(0 < len(data) <= 8 * MIB, "Choose a cover image of at most 8 MiB.")
    ext = cover_extension(BytesIO(data), names)
    require(extension(path) == ext, "The cover extension must match the image format.")
    return {"ext": ext, "bytes": len(data), "sha256": hashlib.sha256(data).hexdigest()}


def list_cover_candidates(files, songs, embedded, plan_path):
    candidates = {}
    for path in files:
        try:
            asset = cover_asset(path)
        except (ValueError, OSError):
            continue
        candidates.setdefault(asset["sha256"], {"file": str(path), "source": "image",
                                                "bytes": asset["bytes"],
                                                "prominentQRCode": prominent_qr(path.read_bytes())})
    for song in songs:
        for index in embedded.get(song["file"], ()):
            try:
                data = run("ffmpeg", "-nostdin", "-v", "error", "-i", song["file"], "-map", f"0:{index}",
                           "-c:v", "copy", "-frames:v", "1", "-f", "image2pipe", "-")
                require(0 < len(data) <= 8 * MIB, "Embedded artwork is too large.")
                sha = hashlib.sha256(data).hexdigest()
                recording = {"section": song["section"], "variant": song["variant"]}
                if sha in candidates:
                    recordings = candidates[sha].setdefault("recordings", [])
                    if recording not in recordings:
                        recordings.append(recording)
                    continue
                ext = cover_extension(BytesIO(data))
            except (ValueError, OSError):
                continue
            previews = plan_path.resolve().with_name(f".{plan_path.stem}-covers")
            previews.mkdir(parents=True, exist_ok=True)
            path = previews / f"{sha}.{ext}"
            if path.exists():
                require(digest(path) == sha, "A saved cover preview was modified. Choose a different plan filename.")
            else:
                with path.open("xb") as output:
                    output.write(data)
            candidates[sha] = {"file": str(path), "source": "embedded", "section": song["section"],
                               "bytes": len(data),
                               "prominentQRCode": prominent_qr(data), "recordings": [recording]}
    return list(candidates.values())


def set_cover_selection(config, choice):
    if choice is None:
        config.pop("cover", None)
        config["coverSelection"] = {"omit": True}
        return None
    path = choice.resolve(strict=True)
    asset = cover_asset(path, (config.get("projectName"), config.get("routineName")))
    require(not prominent_qr(path.read_bytes()), "封面主体包含二维码。查找同一期官方图，展示并确认后再选用。")
    config["cover"] = str(path)
    config["coverSelection"] = {"sha256": asset["sha256"]}
    return asset


def selected_cover(config):
    selected = config.get("coverSelection")
    if path := config.get("cover"):
        require(selected and selected.get("sha256"),
                "Show the artwork to the creator and run select-cover with the confirmed image.")
        asset = cover_asset(Path(path), (config.get("projectName"), config.get("routineName")))
        require(selected == {"sha256": asset["sha256"]},
                "The confirmed artwork changed. Show it again and run select-cover.")
        require(not prominent_qr(Path(path).read_bytes()), "已选封面主体包含二维码，请重新确认同一期官方图。")
        return asset
    if config.get("coverCandidates") or selected:
        require(selected == {"omit": True},
                "Show the cover candidates to the creator. Run select-cover with the approved image or --without-cover.")
    return None


def select_cover(args):
    document = read_json(args.input)
    config = document.get("plan", document)
    read_identity(config)
    confirmed = config.get("identityConfirmation") is not None
    if confirmed:
        validate_confirmation(config)
    asset = set_cover_selection(config, args.cover)
    if confirmed:
        config["identityConfirmation"].update(confirmation_values(config))
    if config is not document:
        if asset:
            document["cover"] = asset
        else:
            document.pop("cover", None)
    write_json(args.output, document)


def attribution_path():
    return config_directory() / "attribution.json"


def default_credit():
    try:
        credit = read_json(attribution_path())["credit"]
        return credit if valid_text(credit, 128, single_line=True) and credit.strip() == credit else None
    except (OSError, KeyError, TypeError, ValueError):
        return None


def save_default_credit(credit):
    path = attribution_path()
    path.parent.mkdir(parents=True, exist_ok=True, mode=0o700)
    with tempfile.NamedTemporaryFile(mode="w", encoding="utf-8", dir=path.parent, delete=False) as output:
        temporary = Path(output.name)
        try:
            json.dump({"credit": credit}, output, ensure_ascii=False)
            output.write("\n")
            output.close()
            temporary.replace(path)
        finally:
            temporary.unlink(missing_ok=True)


def attribution(args):
    if args.reset:
        attribution_path().unlink(missing_ok=True)
    credit = default_credit()
    state = "name" if credit else "none" if credit == "" else "unset"
    print(json.dumps({"state": state, "credit": credit or None}, ensure_ascii=False))


def public_credit(value):
    name = value.strip()
    if not name or not valid_text(name, 128, single_line=True):
        raise argparse.ArgumentTypeError("Enter the public name, or use --no-credit for no attribution.")
    return name


def confirm_plan(args):
    config = read_json(args.input)
    config["projectName"] = args.project_name.strip()
    config["routineName"] = args.routine_name.strip()
    appearance = {}
    if args.project_icon is not None:
        appearance["icon"] = args.project_icon
    if args.project_color is not None:
        color = args.project_color
        appearance["colorHex"] = color.upper() if color.isascii() else color
    if appearance:
        require(not args.without_project_appearance, "Choose project appearance or --without-project-appearance.")
        config["projectAppearance"] = appearance
    elif args.without_project_appearance:
        config.pop("projectAppearance", None)
    if args.credit is not None:
        config["credit"] = args.credit.strip() or None
    elif "credit" not in config and (credit := default_credit()) is not None:
        config["credit"] = credit or None
    require("credit" in config, "Enter the public name with --credit, or explicitly select --no-credit.")
    require(not args.remember_credit or args.credit is not None,
            "To save a new default, enter the public name with --credit or explicitly select --no-credit.")
    if args.cover or args.without_cover:
        set_cover_selection(config, args.cover)
    require(config.get("coverSelection"), "Confirm the artwork or use --without-cover.")
    selected_cover(config)
    native = require_catalogue_match(config["program"], config["routine"], config["music"])
    if native["status"] != "custom":
        config["catalogReview"] = native
    else:
        config.pop("catalogReview", None)
    config["identityConfirmation"] = confirm_recording_plan(config)
    write_json(args.output, config)
    if args.remember_credit:
        save_default_credit(config["credit"] or "")


def text_cover(args):
    from text_cover import render

    config = read_json(args.input)
    program, _, _ = read_identity(config)
    for argument, key in (("project_name", "projectName"), ("routine_name", "routineName")):
        if getattr(args, argument) is not None:
            config[key] = getattr(args, argument).strip()
    validate_display_metadata(config)
    require(config.get("projectName") and config.get("routineName"), "请填写课程名称和套路名称。")
    render(args.output, program=program, project=config["projectName"], routine=config["routineName"], font_path=args.font)


def canonical_duplicate(items):
    paths = [Path(item["file"]) for item, _ in items]
    durations = [duration for _, duration in items]
    if len({extension(path) for path in paths}) != 1 or max(durations) - min(durations) > 0.025:
        return None
    try:
        if len({audio_packet_hash(path) for path in paths}) == 1:
            return min((item for item, _ in items), key=lambda item: (len(Path(item["file"]).stem), item["file"]))
    except (ValueError, OSError):
        return None
    return None


def pending_source_choices(config):
    """List unresolved media that may change the course the user receives."""
    music = {str(Path(row["file"]).resolve()) for row in config.get("music", []) if row.get("file")}
    decisions = config.get("sourceDecisions", {})
    require(isinstance(decisions, dict) and all(
        isinstance(path, str) and isinstance(basis, str) and basis.strip() and valid_text(basis, 1000)
        for path, basis in decisions.items()), "sourceDecisions must record a source path and its reviewed reason.")
    decided = {str(Path(path).resolve()) for path in decisions}
    sources = dict.fromkeys([*config.get("sourceAudioFiles", []), *config.get("reviewSources", [])])
    pending = []
    for file in sources:
        path = Path(file).resolve()
        if str(path) in music or str(path) in decided:
            continue
        suffix = extension(path)
        if suffix in AUDIO or (suffix in VIDEO and not config.get("video")) or (
                suffix == "pdf" and not config.get("pdf")):
            pending.append(str(path))
    return pending


def previous_routine_manifest(program, routine, roots):
    """Inspect nearby routine deliveries, reading only the candidate manifest headers."""
    pattern = f"{program}_{routine}_*.ssroutine"
    paths = set()
    for root in set(roots):
        paths.update(root.glob(pattern))
        paths.update((root / "套路资源包").glob(pattern))
        delivery = root if root.name == "交付" else root / "交付"
        paths.update(delivery.glob("*/套路资源包/" + pattern))
        paths.update((delivery / "套路资源包").glob(pattern))
    editions = {}
    for path in sorted(paths):
        if not path.is_file():
            continue
        with path.open("rb") as source:
            header, manifest = read_manifest(source)
        if read_identity(manifest)[:2] == (program, routine):
            editions.setdefault(manifest["revision"], {})[hashlib.sha256(header).digest()] = manifest
    if editions:
        latest = editions[max(editions)]
        require(len(latest) == 1, "Different prior packages share the newest revision. Select the correct --previous-package.")
        return next(iter(latest.values()))
    return None


def plan(args):
    root = args.source.resolve(strict=True)
    require(root.is_dir(), "Select a source folder")
    require(not args.output.exists(), "Choose a new output path for the plan.")
    program, routine = author_identity(args.program, args.routine)
    if prior_file := getattr(args, "previous_package", None):
        with prior_file.open("rb") as source:
            _, previous = read_manifest(source)
        require(read_identity(previous)[:2] == (program, routine), "Select the previous package for this routine")
    else:
        roots = [root, args.output.parent.resolve()]
        if workspace := getattr(args, "workspace", None):
            roots.append(workspace.resolve(strict=True))
        previous = previous_routine_manifest(program, routine, roots)
    value = {"program": program, "routine": routine, **revision_fields(args.revision, previous), "music": [],
             "projectName": args.project_name or args.program.strip(),
             "routineName": args.routine_name or f"{program} {routine}",
             "identityConfirmation": None}
    credit = args.credit if args.credit is not None else default_credit()
    if credit is not None:
        value["credit"] = credit.strip() or None
    if args.release_date:
        value["releaseDate"] = args.release_date
    note_fields = (("video", "video_note"), ("timeline", "timeline_note"))
    notes = {name: note.strip() for name, field in note_fields if (note := getattr(args, field, None))}
    if notes:
        validate_quality_notes(notes)
        value["qualityNotes"] = notes
    read_identity(value)
    recognized = {}
    files = [file for file in sorted(root.rglob("*")) if file.is_file() and not file.is_symlink()
             and not any(part.startswith(".") for part in file.relative_to(root).parts)]
    assets = {"video": [], "pdf": [str(file) for file in files if extension(file) == "pdf"]}
    value["sourceAudioFiles"] = [str(file) for file in files if extension(file) in AUDIO]
    source_decisions = {}
    explicit_pdf = getattr(args, "score_pdf", None)
    if explicit_pdf:
        selected = checked_pdf_path(explicit_pdf)
        require(str(selected) in assets["pdf"], "Choose a score PDF from the selected source folder.")
        value["pdf"] = str(selected)
    elif len(assets["pdf"]) == 1:
        value["pdf"] = assets["pdf"][0]

    outros = (read_rpm_outros(checked_pdf_path(value["pdf"]))
              if program == "RPM" and value.get("pdf") else [])
    titles = {rpm_title_key(title): title for _, title in outros}
    outro_title = next(iter(titles.values())) if len(titles) == 1 else None

    core_order = ()
    if program == "CORE" and value.get("pdf") and any(
            extension(file) in AUDIO and CORE_45_RECORDING.fullmatch(track_stem(file.stem, program, routine))
            for file in files):
        core_order = core_45_track_order(
            class_format_suggestions(checked_pdf_path(value["pdf"]), pages=getattr(args, "class_format_pages", None))
        )

    cover_images, embedded = [], {}
    review = []
    warnings = []
    for file in files:
        suffix = extension(file)
        if suffix in AUDIO:
            stem = track_stem(file.stem, program, routine)
            if program == "BP" and BP_FORMAT_RECORDING.match(stem):
                review.append(str(file))
                warnings.append({"file": file.name, "reason":
                    "BODYPUMP format recording. Match its printed music and choreography to a class slot "
                    "before confirming the music roster. Filename position and A/B/C labels can be disc order."})
                continue
            audio_source = None
            if program == "CORE":
                track_tag = ""
                if CORE_45_RECORDING.fullmatch(stem) and core_order:
                    try:
                        audio_source = probe(file, "audio")
                        tags = audio_source[1]["format"].get("tags", {})
                        track_tag = str(next((value for key, value in tags.items()
                                              if key.casefold() == "track"), ""))
                    except (ValueError, TypeError, KeyError):
                        pass
                inferred = core_recording_stem(stem, core_order)
                stem = core_recording_stem(stem, core_order, track_tag)
                if stem is None:
                    review.append(str(file))
                    warnings.append({"file": file.name, "reason": "Confirm the position in the printed CORE 45-minute format."})
                    continue
                if inferred != stem:
                    warnings.append({"file": file.name, "section": stem.split()[0],
                                     "reason": "The album track tag differs from the 45-minute filename position. "
                                               "Confirm against the printed music list and teaching sequence."})
            if (outro_title and (named_outro := re.fullmatch(r"OUTRO[ ._-]+(.+)", stem, re.I))
                    and rpm_title_key(named_outro[1]) == rpm_title_key(outro_title)):
                stem = f"T9 {outro_title}"
            if program == MUSCLE_GROWTH and not re.match(r"^T[1-9]", stem):
                local_slot = muscle_growth_slot(stem)
                if local_slot is None:
                    review.append(str(file))
                    continue
                stem = " ".join(local_slot)
            match = re.match(r"^(?:(ALTERNATIVE|ALT|EXPRESS|BNS|BONUS|替换曲|替换|备选|A|B|E)[ ._-]*)?(?:T[ ._-]*)?(\d{1,3})([A-Z]?)(?:[ ._-]+(.*)|$)",
                             stem, re.I)
            if not match or not 1 <= int(match[2]) <= 128:
                review.append(str(file))
                continue
            prefix, number, letter, title = match.groups()
            markers = {"ALT": "alternative", "ALTERNATIVE": "alternative", "A": "alternative",
                       "替换曲": "alternative", "替换": "alternative", "备选": "alternative",
                       "EXPRESS": "alternative", "E": "alternative",
                       "BNS": "bonus", "B": "bonus", "BONUS": "bonus"}
            variant = markers.get((prefix or "").upper(), "standard")
            suffix = re.match(r"^(ALTERNATIVE|ALT|BONUS|BNS|替换曲|替换|备选)(?:[ ._-]+(.*)|$)",
                              title or "", re.I)
            if suffix:
                explicit = markers[suffix[1].upper()]
                if prefix and explicit != variant:
                    review.append(str(file))
                    warnings.append({"file": file.name, "reason": "Conflicting variant labels."})
                    continue
                variant, title = explicit, suffix[2]
            section = f"T{int(number)}{letter.upper()}"
            if (outro_title and section == "T9" and variant == "standard"
                    and rpm_title_key(title or "") == rpm_title_key(outro_title)):
                variant, title = "outro", outro_title
            if value["program"] in NATIVE_PROGRAMS - {"BJ"} and letter:
                review.append(str(file))
                warnings.append({"file": file.name, "section": section,
                                 "reason": "This native catalogue requires a whole section. Check the source."})
                continue
            try:
                if audio_source is None:
                    duration, conflict, attached = labeled_album(file, value["program"], value["routine"])
                else:
                    duration, conflict, attached = labeled_album(file, value["program"], value["routine"], source=audio_source)
            except (ValueError, TypeError, KeyError):
                duration, conflict, attached = 0, "Audio tracks or duration could not be verified.", []
            if conflict:
                review.append(str(file))
                warnings.append({"file": file.name, "section": section, "reason": conflict})
                continue
            item = {"section": section, "variant": variant, "file": str(file), "title": title or section}
            recognized.setdefault((section, variant), []).append((item, duration))
            if attached:
                embedded[str(file)] = attached
        elif suffix in VIDEO:
            assets["video"].append(str(file))
        elif suffix in PICTURE:
            cover_images.append(file)
    for items in recognized.values():
        if len(items) == 1:
            value["music"].append(items[0][0])
        elif choice := canonical_duplicate(items):
            value["music"].append(choice)
            for item, _ in items:
                if item["file"] != choice["file"]:
                    source_decisions[item["file"]] = f"与 {Path(choice['file']).name} 编码音频数据一致的副本。"
            warnings.append({"file": Path(choice["file"]).name, "section": choice["section"],
                             "reason": f"Kept one of {len(items)} copies with identical encoded audio."})
        else:
            review.extend(item["file"] for item, _ in items)
    def song_key(row):
        section = re.fullmatch(r"T(\d+)([A-Z]?)", row["section"])
        return (row["variant"] != "standard", int(section[1]), section[2], row["variant"])
    value["music"].sort(key=song_key)
    if outros:
        warnings.extend({"file": Path(value["pdf"]).name, "section": "T9", "reason": issue}
                        for issue in rpm_outro_roster_issues(outros, value["music"]))
    for name, paths in assets.items():
        if name in value:
            continue
        if len(paths) == 1:
            value[name] = paths[0]
        elif paths:
            review.extend(paths)
    for field, name in (("cue_pages", "cuePages"), ("class_format_pages", "classFormatPages")):
        if pages := getattr(args, field, None):
            require("pdf" in value, "Select the source PDF before choosing physical pages.")
            value[name] = pages
    if args.cover or args.without_cover:
        set_cover_selection(value, args.cover)
    else:
        value["coverCandidates"] = list_cover_candidates(cover_images, value["music"], embedded, args.output)
    value["reviewSources"] = review
    value["musicWarnings"] = warnings
    if source_decisions:
        value["sourceDecisions"] = source_decisions
    if args.project_name and args.routine_name and args.credit is not None and value.get("coverSelection"):
        value["identityConfirmation"] = confirm_recording_plan(value)
    native = catalog_check(program, routine, value["music"])
    if native["status"] != "custom":
        value["catalogReview"] = native
    write_json(args.output, value)
    print(json.dumps({"musicProposed": len(value["music"]), "reviewSources": len(review),
                      "pendingMediaChoices": len(pending_source_choices(value)),
                      "catalog": native["status"], "catalogBlockers": native["blockers"],
                      "musicWarnings": len(warnings),
                      "coverCandidates": len(value.get("coverCandidates", [])),
                      "projectName": value["projectName"], "routineName": value["routineName"],
                      "credit": value.get("credit"), "hasCreditChoice": "credit" in value}, ensure_ascii=False))


def grit_interval_proposals(pdf, songs, evidence):
    if not evidence:
        return {}
    import pdfplumber

    results = {}
    with pdfplumber.open(pdf) as document:
        for song in songs:
            key = grit_song_key(song)
            record = evidence["tracks"].get(key, {})
            editions = []
            for page in sorted(record.get("exercisePages", [])):
                if not editions or page != editions[-1][-1] + 1:
                    editions.append([])
                editions[-1].append(page)
            choices = []
            durations = song.get("intervalDurationReviews")
            if durations is not None:
                require(isinstance(durations, list) and durations and all(isinstance(item, dict) for item in durations),
                        f"{key} · 无效的区间核时记录。")
            for pages in editions:
                source = read_interval_pages([(page, document.pages[page - 1].extract_text(layout=True) or "")
                                              for page in pages])
                if source:
                    if durations is not None:
                        if not all(item.get("page") in pages for item in durations):
                            continue
                        source = reviewed_interval_durations(source, durations)
                    choices.append(interval_projection(source, song["duration"]))
            if durations is not None:
                require(choices, f"{key} · 区间核时记录的原谱页未找到。")
            if choices:
                # A second language is another edition of the same score, not
                # another part of the music. Prefer the complete readable table.
                pinned = {cue["page"] for cue in song.get("cues", ())}
                selected = [choice for choice in choices if pinned and pinned <= set(choice["pages"])]
                if selected:
                    choices = selected
                results[key] = min(choices, key=lambda choice: (
                    bool(choice["unresolvedRows"]), abs(choice["endDifferenceSeconds"]),
                    -len(choice["rows"]), -choice["page"]))
    return results


def verify_grit_duration_reviews(pdf, songs, evidence):
    reviewed = [song for song in songs if "intervalDurationReviews" in song]
    if not reviewed:
        return
    require(pdf and evidence, "Reviewed interval durations require their original score and course structure.")
    proposals = grit_interval_proposals(pdf, reviewed, evidence)
    for song in reviewed:
        key = grit_song_key(song)
        require(key in proposals, f"{key} · 原谱区间核时记录无法复现。")
        state, detail = validate_interval_review(proposals[key], song.get("cues") or [])
        require(state == "matched", f"{key} · {detail}")


def video_coverage_review(tracks, duration):
    pending = [{"section": track["selection"]["section"], "variant": track["selection"]["variant"],
                "duration": track["duration"]} for track in tracks if not (track.get("chapter") or {}).get("approved")]
    if not pending:
        return None
    confirmed = sorted((track["chapter"]["start"], track["chapter"]["end"]) for track in tracks
                       if (track.get("chapter") or {}).get("approved"))
    edge = 0
    gaps = []
    for start, end in (*confirmed, (duration, duration)):
        if start > edge:
            gaps.append({"start": round(edge, 3), "end": round(start, 3)})
        edge = max(edge, end)
    return {"recordingsToReview": pending, "unassignedRanges": gaps}


def muscle_growth_candidates(pdf, songs, routine, *, ocr=False, page_numbers=None):
    """Use the known layout when it describes this actual source edition."""
    if hasattr(pdf, "seek"):
        pdf.seek(0)
    try:
        count, rows, warnings = read_muscle_growth_score(pdf, songs, routine)
        return count, rows, warnings, True
    except ValueError as error:
        import pdfplumber

        if hasattr(pdf, "seek"):
            pdf.seek(0)
        with pdfplumber.open(pdf) as original:
            numbers = printed_cover_numbers(original.pages[0].extract_text(x_tolerance=1) or "")
        require(not numbers or numbers == {routine},
                f"原谱封面明确对应肌肉塑造 {'、'.join(sorted(numbers))}，核对本次套路 {routine} 的实际原件。")
        if hasattr(pdf, "seek"):
            pdf.seek(0)
        count, rows, warnings = extract_cues(pdf, songs, ocr=ocr, page_numbers=page_numbers,
                                            program=MUSCLE_GROWTH)
        warnings = [*warnings, f"肌肉塑造已知版式无法核对：{error}。按本套实际原页和录音研判。"]
        return count, rows, warnings, False


def muscle_growth_delivery_checks(pdf, songs, routine):
    count, proposals, warnings, known_layout = muscle_growth_candidates(pdf, songs, routine)
    if known_layout:
        return count, proposals, warnings, muscle_growth_mismatches(songs, proposals), True
    issues = []
    for song in songs:
        reviewed = {page["page"] for page in (song.get("sourceTimelineReview") or {}).get("pages", ())}
        needed = {song.get("pdfPage"), *(row["page"] for row in song.get("cues") or ())}
        if not needed.issubset(reviewed) or not song.get("sectionFunctionReview"):
            issues.append(f"{song['section']} · 原有课程版式无法核对，需按实际原页、录音和功能标题提供研判。")
    return count, proposals, warnings, issues, False


def analyze(args):
    started = perf_counter()
    config = read_json(args.plan)
    program, routine, _ = read_identity(config)
    validate_confirmation(config)
    cover = selected_cover(config)
    pdf = checked_pdf_path(config["pdf"]) if config.get("pdf") else None
    require(not args.output.exists(), "Choose a new review path. Keep the previous review for comparison.")
    songs = config["music"]
    require(1 <= len(songs) <= 128, "Choose the music files in the plan")
    validate_slots(program, songs)
    require_catalogue_match(program, routine, songs)
    def inspect_audio(row):
        path = Path(row["file"]).resolve(strict=True)
        require(extension(path) in AUDIO, f"Unsupported audio: {path.name}")
        duration, _ = probe(path, "audio")
        return {**row, "file": path, "duration": duration, "source": identity(path)}

    audio = map_recordings(inspect_audio, songs)
    validate_confirmed_recordings(config, audio)
    review = {"plan": config, "programRoutine": [config["program"], config["routine"]],
              "tracks": [{"source": row["source"], "duration": row["duration"], "selection": source_selection(row)}
                         for row in audio]}
    if pdf:
        known_muscle_layout = False
        if program == MUSCLE_GROWTH:
            page_count, cues, warnings, known_muscle_layout = muscle_growth_candidates(
                pdf, audio, routine, ocr=args.ocr, page_numbers=config.get("cuePages"))
        else:
            page_count, cues, warnings = extract_cues(pdf, audio, ocr=args.ocr, page_numbers=config.get("cuePages"),
                                                      program=program)
        review.update(pdf={"source": identity(pdf), "pageCount": page_count}, pdfWarnings=warnings)
        review["classTemplates"] = class_format_suggestions(pdf, pages=config.get("classFormatPages"))
        grit = grit_source_evidence(pdf, audio, config["routine"]) if program == "GRIT" else None
        intervals = grit_interval_proposals(pdf, audio, grit)
        if grit:
            resolved_pages = {page for pages in grit["templatePages"].values() for page in pages}
            review["classTemplates"] = [template for template in review["classTemplates"]
                                        if not (template.get("sourceTrackReferences")
                                                and resolved_pages.intersection(template["sourcePages"]))]
            review["classTemplates"].extend(grit["templates"])
            review["sourceStructureWarnings"] = grit["issues"]
        for song, record, rows in zip(songs, review["tracks"], cues):
            if function := rows.pop("sectionFunction", None):
                record["sectionFunction"] = function
            record["cues"] = rows
            if not known_muscle_layout:
                if lead_in := lead_in_review(song["file"], rows["rows"]):
                    record["leadInReview"] = lead_in
            else:
                record["pdfOpeningPage"] = rows["pages"][0]
            if grit and (source := grit["tracks"].get(grit_song_key(song))):
                record.update(pdfOpeningPage=source["pdfPage"], supplementary=source["supplement"])
                if function := source.get("sectionFunction"):
                    record["sectionFunction"] = function
                if intervals_for_track := intervals.get(grit_song_key(song)):
                    record["intervalReview"] = intervals_for_track
                    record["pdfOpeningPage"] = intervals_for_track["page"]
            stem = track_stem(Path(song["file"]).stem, program, config["routine"])
            if song.get("scoreVariant", song["variant"]) in {"combo45", "combo45Alternative", "combo45Bonus"} and (
                    record.get("sectionFunction") or {}).get("page"):
                record["classEdition"] = {"minutes": 45, "page": record["sectionFunction"]["page"], "approved": False}
            elif song["variant"] == "alternative" and re.match(r"(?i)^(?:EXPRESS|E)[ ._-]*\d+", stem):
                number = int(re.search(r"\d+", song["section"])[0])
                editions = {(slot["requiredDurationMinutes"], template["page"])
                            for template in review["classTemplates"] for slot in template["slots"]
                            if slot.get("requiredDurationMinutes") and number in slot["sectionNumbers"]}
                durations = {minutes for minutes, _ in editions}
                if len(durations) == 1:
                    minutes = durations.pop()
                    page = min(source_page for _, source_page in editions)
                    record["classEdition"] = {"minutes": minutes, "page": page, "approved": False}
    if config.get("video"):
        video = Path(config["video"]).resolve(strict=True)
        duration, metadata = probe(video, "video")
        review["video"] = {"source": identity(video), "duration": duration}
        video_audio = next((s for s in metadata["streams"] if s["codec_type"] == "audio"), None)
        if video_audio and not args.skip_alignment:
            print("正在核对各小节的音画定位", file=sys.stderr, flush=True)
            try:
                audio_duration = float(video_audio.get("duration", duration))
            except (TypeError, ValueError):
                audio_duration = duration
            chapters, warnings = locate_chapters(video, audio, duration, audio_duration)
            review["videoWarnings"] = warnings
            for record, chapter in zip(review["tracks"], chapters):
                record["chapter"] = chapter
            if coverage := video_coverage_review(review["tracks"], duration):
                review["videoCoverageReview"] = coverage
    if cover:
        review["cover"] = cover
    write_json(args.output, review)
    print(json.dumps({"music": len(audio),
                      "audioMatched": sum(bool((x.get("chapter") or {}).get("approved")) for x in review["tracks"]),
                      "chaptersProposed": sum(bool(x.get("chapter")) for x in review["tracks"]),
                      "cueRowsProposed": sum(len(x.get("cues", {}).get("rows", [])) for x in review["tracks"]),
                      "intervalCueRowsToReview": sum(len(x.get("intervalReview", {}).get("rows", []))
                                                      for x in review["tracks"]),
                      "sectionFunctionsProposed": sum("sectionFunction" in record for record in review["tracks"]),
                      "classTemplatesProposed": sum(not item.get("sourceReview") for item in review.get("classTemplates", [])),
                      "classTemplateManualReview": [item["name"] for item in review.get("classTemplates", [])
                                                    if item.get("sourceReview")],
                      "seconds": round(perf_counter() - started, 2)}))


def same_source(value, expected):
    path = Path(value).resolve(strict=True)
    require(identity(path) == expected, f"Source changed since review: {path.name}")
    return path


def source_selection(song):
    return {key: song[key] for key in ("section", "variant", "catalogTrackID", "scoreVariant", "pdfPages") if key in song}


def reviewed_recording_roster(config, reviewed):
    return [
        {
            "selection": {key: song[key] for key in ("section", "variant", "catalogTrackID", "scoreVariant") if key in song},
            "source": track["source"],
        }
        for song, track in zip(config["music"], reviewed, strict=True)
    ]


def validate_confirmed_recordings(config, reviewed):
    confirmation = config.get("identityConfirmation") or {}
    if "recordings" in confirmation:
        require(confirmation["recordings"] == reviewed_recording_roster(config, reviewed),
                "曲目清单与已确认计划不符。保留已确认的音乐；若交付范围有变，请重新确认原计划。")


def confirm_recording_plan(config):
    confirmed = confirmation_values(config)
    reviewed = [{"source": identity(Path(song["file"]).resolve(strict=True))} for song in config["music"]]
    return {**confirmed, "recordings": reviewed_recording_roster(config, reviewed)}


def confirmed_visual_clock(chapter, sightings, duration):
    """Accept distinct early, middle and late sightings of the printed video clock."""
    if not chapter or chapter.get("evidence") != "visuallyConfirmed" or not isinstance(sightings, list):
        return False
    if not 3 <= len(sightings) <= 15 or not isinstance(duration, (int, float)) or duration <= 0:
        return False
    covered = set()
    for row in sightings:
        if not isinstance(row, dict):
            return False
        observed, video_at = row.get("trackSecond"), row.get("videoSecond")
        if (type(observed) not in (int, float) or type(video_at) not in (int, float)
                or not 0 <= observed < duration or not chapter["start"] <= video_at <= chapter["end"]
                or abs(video_at - chapter["start"] - observed) > 1.1):
            return False
        covered.add(min(2, int(observed * 3 / duration)))
    return len(covered) == 3


def audio_only_score_variant(song, findings):
    return (song["variant"] in UNFILMED_VARIANTS
            and findings.get("sourceVariantWithoutVideo") is True
            and (findings.get("chapter") or {}).get("approved") is not True
            and findings.get("sectionFunction", {}).get("approved") is True
            and (song["variant"] != "combo45" or (edition := findings.get("classEdition", {})).get("approved") is True
                 and edition.get("minutes") == 45))


def approved_timeline(song, findings):
    analysis = findings.get("cues")
    if not analysis or analysis.get("approved") is not True:
        return None
    label = f"{song['section']} ({song['variant']})"
    rows = analysis["rows"]
    pages = analysis["pages"]
    require(rows and pages and all(row["page"] in pages for row in rows),
            f"{label}: verify the complete timed rows against the selected PDF pages")
    repeats = unresolved_repeat_times(rows)
    require(not repeats, f"{label}: expand the structural repeat at {', '.join(map(str, repeats))} seconds before packing")
    clocks = {row["time"] for row in rows}
    missing = [start for start in analysis.get("structuralRepeatTimes", []) if start not in clocks]
    require(not missing, f"{label}: preserve the printed repeat opening at {', '.join(map(str, missing))} seconds")
    return rows


def valid_text(value, limit, *, single_line=False):
    return (isinstance(value, str) and len(value.encode("utf-8")) <= limit
            and all(unicodedata.category(character) not in {"Cc", "Cf"}
                    or (not single_line and character in "\n\t") for character in value))


def validate_display_metadata(value):
    for key in ("projectName", "routineName"):
        if (name := value.get(key)) is not None:
            require(valid_text(name, 240, single_line=True) and 0 < len(name) <= 68
                    and name.strip() == name and not any(unicodedata.category(character) in {"Zl", "Zp"} for character in name),
                    f"Invalid {key}. Use a single line of up to 68 characters and 240 UTF-8 bytes.")
    if (credit := value.get("credit")) is not None:
        require(valid_text(credit, 128, single_line=True) and credit, "Invalid contributor credit")
    if "projectAppearance" in value:
        appearance = value["projectAppearance"]
        require(isinstance(appearance, dict) and appearance and appearance.keys() <= {"icon", "colorHex"},
                "projectAppearance must contain an icon or a colorHex.")
        if "icon" in appearance:
            icon = appearance["icon"]
            require(isinstance(icon, str) and icon in PROJECT_ICONS, "Invalid projectAppearance icon.")
        if "colorHex" in appearance:
            color = appearance["colorHex"]
            require(isinstance(color, str) and re.fullmatch(r"[0-9A-Fa-f]{6}", color) is not None,
                    "projectAppearance colorHex requires six hexadecimal digits without #.")


def confirmation_values(value):
    read_identity(value)
    validate_display_metadata(value)
    require(value.get("projectName") and value.get("routineName"), "Confirm both display names.")
    fields = ("program", "routine", "revision", "projectName", "routineName", "credit", "releaseDate", "coverSelection")
    confirmed = {key: value.get(key) for key in fields}
    if "revisionLabel" in value:
        confirmed["revisionLabel"] = value["revisionLabel"]
    if "projectAppearance" in value:
        confirmed["projectAppearance"] = dict(value["projectAppearance"])
    return confirmed


def validate_confirmation(value):
    if "identityConfirmation" in value:
        observed = value["identityConfirmation"]
        require(isinstance(observed, dict)
                and {key: item for key, item in observed.items() if key != "recordings"} == confirmation_values(value),
                "Confirm display names, project appearance and credit with confirm-plan before analysis or build.")
    else:
        validate_display_metadata(value)  # Existing review files remain usable.


def validate_section_function(function, pdf, section):
    require(isinstance(function, dict) and set(function) == {"name", "page"},
            f"Invalid section function for {section}")
    name, page = function["name"], function["page"]
    require(valid_text(name, 240, single_line=True) and 0 < len(name) <= 68 and name.strip() == name
            and not any(unicodedata.category(character) in {"Zl", "Zp"} for character in name),
            f"Use the printed single-line section function for {section}.")
    require(pdf and type(page) is int and 1 <= page <= pdf["pageCount"],
            f"Section function for {section} requires a physical page in the source PDF.")


def validate_section_function_review(evidence, function, section):
    require(function and isinstance(evidence, dict)
            and evidence.get("page") == function["page"]
            and all(isinstance(evidence.get(key), str) and evidence[key].strip()
                    and valid_text(evidence[key], 1000) for key in ("observedHeading", "recordingBasis")),
            f"{section}: manual function review needs the physical page, visible heading and recording evidence.")


def approved_section_function(song, findings, pdf):
    function = findings.get("sectionFunction")
    if not isinstance(function, dict) or function.get("approved") is not True:
        return None
    value = {key: function[key] for key in ("name", "page") if key in function}
    validate_section_function(value, pdf, song["section"])
    return value


def validate_slots(program, songs):
    program = PROGRAM_ALIASES.get(program, program)
    slots = set()
    recordings = set()
    for song in songs:
        section = re.fullmatch(r"T([1-9][0-9]{0,2})([A-Z]?)", song["section"])
        require(section and int(section[1]) <= 128 and song["variant"] in VARIANTS,
                f"Invalid music section or variant: {song['section']}")
        require(not section[2] or program == "BJ" or program not in NATIVE_PROGRAMS,
                f"{program} requires a whole section: {song['section']}")
        if "scoreVariant" in song:
            require(song["scoreVariant"] in VARIANTS and song["scoreVariant"] != song["variant"],
                    f"{song['section']} · 原谱版别必须是已核对的实际谱面身份。")
            if program in NATIVE_PROGRAMS:
                require(song.get("catalogTrackID"),
                        f"{song['section']} · 原生曲库版别差异须绑定已核实的 catalogTrackID。")
        for key, limit in (("catalogTrackID", 128), ("title", 256)):
            if (value := song.get(key)) is not None:
                require(value and valid_text(value, limit), f"Invalid {key} in {song['section']}")
        key = (song["section"], song["variant"], song.get("catalogTrackID") if program in NATIVE_PROGRAMS else None)
        require(key not in slots, f"Duplicate music slot: {key[0]} · {key[1]}")
        slots.add(key)
        if program not in NATIVE_PROGRAMS and "asset" in song:
            sha = song["asset"]["sha256"]
            require(sha not in recordings, f"The same audio bytes occupy two slots: {song['section']}")
            recordings.add(sha)


def validate_quality_notes(notes):
    require(isinstance(notes, dict) and set(notes) <= {"video", "timeline"}
            and all(isinstance(text, str) and text.strip() and valid_text(text, 256, single_line=True)
                    for text in notes.values()), "Invalid quality note")


def validate_class_templates(templates, pdf):
    require(isinstance(templates, list) and len(templates) <= 12, "The pack can contain up to 12 class templates.")
    require(not templates or pdf, "Class templates require the original course PDF.")
    keys = set()
    for template in templates:
        key, name, minutes, page, slots = (template[k] for k in ("key", "name", "minutes", "page", "slots"))
        require(isinstance(key, str) and re.fullmatch(r"[a-z0-9][a-z0-9-]{0,39}", key) and key not in keys
                and valid_text(name, 240, single_line=True) and name and name.strip() == name and len(name) <= 68
                and type(minutes) is int and 5 <= minutes <= 180 and type(page) is int and 1 <= page <= pdf["pageCount"]
                and isinstance(slots, list) and 1 <= len(slots) <= 64, "Invalid class template identity, duration, or source page.")
        keys.add(key)
        if "selectionNote" in template:
            note = template["selectionNote"]
            require(isinstance(note, dict) and "source" in note and set(note) <= {"source", "zhHans"}
                    and all(valid_text(value, 240, single_line=True) and value and value.strip() == value
                            for value in note.values()),
                    f"{name}: selectionNote needs a short printed source and an optional Chinese translation.")

        if "selectionScope" in template:
            require(template["selectionScope"] == "crossRelease"
                    and ("跨套路" in name or re.search(r"\bcross[- ]release\b", name, re.I)),
                    f"课型 {name} 的跨套路范围须在 App 中可见。")
        for slot in slots:
            numbers = slot["sectionNumbers"]
            edition = slot.get("requiredDurationMinutes")
            mode = slot.get("selectionMode", "single")
            require(isinstance(numbers, list) and 1 <= len(numbers) <= 20
                    and all(type(x) is int and 1 <= x <= 128 for x in numbers) and len(set(numbers)) == len(numbers)
                    and slot.get("variantPreference", "any") in ("standard", "alternative", "any")
                    and mode in ("single", "consecutive")
                    and type(slot.get("enforcesVariant", False)) is bool
                    and type(slot.get("isOptional", False)) is bool
                    and (edition is None or (type(edition) is int and 5 <= edition <= 180))
                    and valid_text(slot.get("name", ""), 160, single_line=True),
                    f"Invalid section or edition in class template {key}.")
            if "printedSectionNumber" in slot:
                printed = slot["printedSectionNumber"]
                require(type(printed) is int and 1 <= printed <= 128 and len(numbers) == 1
                        and printed != numbers[0] and not slot.get("sectionCodes") and mode == "single",
                        f"{name} · 原谱编号映射需要一个印刷编号和一个实际小节。")
            if (codes := slot.get("sectionCodes")) is not None:
                require(isinstance(codes, list) and 1 <= len(codes) <= 20
                        and all(isinstance(code, str) and re.fullmatch(r"T[1-9][0-9]{0,2}[A-Z]?", code) for code in codes)
                        and len(set(codes)) == len(codes)
                        and {int(code[1:].rstrip("ABCDEFGHIJKLMNOPQRSTUVWXYZ")) for code in codes} == set(numbers)
                        and (mode != "consecutive" or (len(codes) > 1 and len(numbers) == 1
                             and all(code[-1].isalpha() for code in codes))),
                        f"Invalid exact section codes in class template {key}.")
        check_format_reading(template, pdf)


def read_class_template_document(stream, pdf):
    value = json.load(stream)
    require(isinstance(value, dict) and type(value.get("schemaVersion")) is int and value["schemaVersion"] == 1,
            "Unsupported class-templates.json schema.")
    templates = value["templates"]
    validate_class_templates(templates, pdf)
    require(bool(templates), "The class template file must contain at least one format.")
    return templates


def verify_selection_notes(path, templates, *, pdf_metadata=None):
    noted = [item for item in templates if item.get("selectionNote")]
    if not noted:
        return
    from contextlib import closing
    import pypdfium2

    def normalized(text):
        return " ".join(unicodedata.normalize("NFKC", text).casefold().split())

    position = path.tell() if hasattr(path, "tell") else None
    try:
        if position is not None:
            path.seek(0)
        with pypdfium2.PdfDocument(path) as pdf:
            for item in noted:
                with closing(pdf[item["page"] - 1]) as page, closing(page.get_textpage()) as text_page:
                    text = normalized(text_page.get_text_bounded())
                printed = normalized(item["selectionNote"]["source"])
                reading = item.get("sourceFormatReview")
                if reading and pdf_metadata is not None:
                    check_format_reading(item, pdf_metadata)
                visual_note = bool(reading and pdf_metadata is not None
                                   and printed in normalized(reading["sourceReading"]))
                require(printed in text or visual_note,
                        f"{item['name']}: cannot verify selectionNote on the declared format page {item['page']}.")
    finally:
        if position is not None:
            path.seek(position)


def check_class_template_sources(path, templates, *, include_omissions=False, source_evidence=None,
                                 source_limited_songs=None, source_limitations=None, songs=None,
                                 source_format_decisions=None, reviewed_format_limitations=None, pdf=None):
    from class_templates import matches_printed_role

    verify_selection_notes(path, templates, pdf_metadata=pdf)
    decisions = checked_format_decisions(source_format_decisions, pdf)
    if not templates and not include_omissions and not decisions:
        return []
    formats = class_format_suggestions(path, None if include_omissions else [template["page"] for template in templates])
    expected = {row["key"]: row for row in source_evidence["templates"]} if source_evidence else {}
    verified_pages = source_evidence["templatePages"] if source_evidence else {}
    resolved_pages = {page for pages in verified_pages.values() for page in pages}
    formats = [row for row in formats if not (row.get("sourceTrackReferences")
                                              and resolved_pages.intersection(row["sourcePages"]))]
    grouped = {}
    for index, item in enumerate(formats):
        for page in item.get("sourcePages", [item["page"]]):
            grouped.setdefault(page, []).append((index, item))
    manual = []
    matched = set()
    matched_expected = set()
    applied_decisions = set()

    def apply_decision(item, location, pages):
        decision = decisions.get(item["key"])
        if decision is None or decision["page"] not in pages:
            return False
        applied_decisions.add(item["key"])
        if decision["disposition"] == "pdfOnly" and reviewed_format_limitations is not None:
            detail = f"{location} · {decision['basis']}。保留原谱课型页供教练选择。"
            reviewed_format_limitations.append(detail)
        return True

    def rule(slot):
        numbers = [slot["printedSectionNumber"]] if "printedSectionNumber" in slot else slot["sectionNumbers"]
        return (numbers, slot.get("requiredDurationMinutes"),
                slot.get("sectionCodes"), slot.get("selectionMode", "single"), slot.get("isOptional", False),
                slot.get("variantPreference") if slot.get("enforcesVariant") else None)

    def verified_role_map(template, printed_slots):
        if not any("printedSectionNumber" in slot for slot in template["slots"]):
            return True
        if not songs:
            return False
        for slot, printed in zip(template["slots"], printed_slots, strict=True):
            if "printedSectionNumber" not in slot:
                continue
            original = printed.get("name", "")
            candidates = class_slot_recordings(slot, songs)[0]
            if not any(matches_printed_role(original, songs[index].get("sectionFunction", {}).get("name", ""))
                       for index in candidates):
                return False
        return True

    for template in templates:
        require(template["key"] not in decisions, f"{template['name']} · 已制作课型与省略声明冲突。")
        if reading := template.get("sourceFormatReview"):
            check_format_reading(template, pdf)
            keys = {*reading.get("candidateKeys", []), template["key"]}
            pages = set(reading["pages"])
            require(not keys.intersection(decisions), f"{template['name']} · 已制作课型与省略声明冲突。")
            for index, item in enumerate(formats):
                if item["key"] in keys and pages.intersection(item.get("sourcePages", [item["page"]])):
                    matched.add(index)
            matched_expected.update(key for key in keys if key in expected
                                    and pages.intersection(verified_pages[key]))
            continue
        if template["key"] in expected:
            original = expected[template["key"]]
            require(template["page"] in verified_pages[template["key"]]
                    and template["minutes"] == original["minutes"]
                    and (not template.get("selectionScope")
                         or template.get("selectionScope") == original.get("selectionScope"))
                    and list(map(rule, template["slots"])) == list(map(rule, original["slots"]))
                    and verified_role_map(template, original["slots"]),
                    f"{template['name']} · 课长、来源页或课型顺序与原谱不符。")
            matched_expected.add(template["key"])
            continue
        choices = grouped.get(template["page"], [])
        named = [(index, item) for index, item in choices if item.get("sourceTrackReferences")]
        course_name = " ".join(template["name"].casefold().split()) + " "
        named_matches = [(index, item) for index, item in named
                         if course_name.startswith(item["name"].casefold() + " ")]
        choices = [(index, item) for index, item in choices if not item.get("sourceTrackReferences")]
        if named_matches:
            verified_shape = [(index, item) for index, item in named_matches
                              if item["minutes"] == template["minutes"]
                              and len(item["sourceTrackReferences"]) == len(template["slots"])]
            require(verified_shape, f"{template['name']} · 课长或小节数量与原谱第 {template['page']} 页不符。")
            index, item = verified_shape[0]
            matched.add(index)
            references = "、".join(f"{ref['sourceCourse'].removeprefix('GRIT ')} "
                                  f"{ref['sourceRelease']} {ref['sourceTrack']}"
                                  for ref in item["sourceTrackReferences"])
            manual.append(f"{template['name']} · 原谱第 {template['page']} 页按来源课型核对曲目映射 · {references}")
            continue
        if not choices:
            require(not template.get("selectionScope"),
                    f"{template['name']} · 原谱第 {template['page']} 页未核实跨套路范围。")
            manual.append(f"{template['name']} · 原谱第 {template['page']} 页需人工核对课型。")
            continue
        template_rules = list(map(rule, template["slots"]))
        matching = [index for index, item in choices if not item.get("sourceReview")
                    and item["minutes"] == template["minutes"] and list(map(rule, item["slots"])) == template_rules
                    and verified_role_map(template, item["slots"])
                    and (not template.get("selectionScope")
                         or item.get("selectionScope") == template["selectionScope"])]
        if not matching and any(item["minutes"] == template["minutes"] and item.get("sourceReview") for _, item in choices):
            raise ValueError(f"{template['name']} · 原谱第 {template['page']} 页有当前模板无法完整表达的组合选曲。")
        require(matching, f"{template['name']} · 课长、选曲顺序或指定版本与原谱第 {template['page']} 页不符。")
        matched.add(next((index for index in matching if index not in matched), matching[0]))
    if include_omissions:
        for key, row in expected.items():
            if key not in matched_expected and not apply_decision(row, row["name"], verified_pages[key]):
                manual.append(f"{row['name']} · 原谱第 {row['page']} 页的课型尚未写入包。")
        if source_evidence:
            manual.extend(source_evidence["issues"])
        for index, item in enumerate(formats):
            location = f"{item['name']} · 原谱第 {item['page']} 页"
            if index in matched:
                continue
            if apply_decision(item, location, item.get("sourcePages", [item["page"]])):
                continue
            if item.get("sourceTrackReferences"):
                manual.append(f"{location} 有可识别课型，待核对来源课型与包内曲目后补入。")
            elif item.get("sourceReview"):
                manual.append(f"{location} 有组合选曲需人工复核 · {' / '.join(item['sourceReview'])}")
            else:
                missing = class_recording_demands(item, source_limited_songs)[0] if source_limited_songs is not None else []
                if missing:
                    if source_limitations is not None:
                        source_limitations.append(f"{location} · 缺 {'、'.join(missing)} 的录音，未提供此课型。")
                else:
                    manual.append(f"{location} 有可识别课型，包内未提供对应模板。")
        if reviewed_format_limitations is not None:
            reviewed_format_limitations.extend(
                f"原谱第 {item['page']} 页 · {item['basis']}。保留原谱课型页供教练选择。"
                for key, item in decisions.items()
                if key not in applied_decisions and item["disposition"] == "pdfOnly")
    return manual


def cycling_layout(value):
    if "cyclingLayout" not in value:
        return CYCLING_LAYOUT_FOR_PROGRAM.get(value["program"])
    declared = value["cyclingLayout"]
    require(isinstance(declared, str) and declared in CYCLING_LAYOUT_FOR_PROGRAM.values(),
            "Invalid cycling timeline layout")
    return declared


def has_declared_chapter_clock(chapter):
    return chapter.get("clockAnchors") is not None or chapter.get("partialClockAnchors") is not None


def validate_chapter_clock(chapter, duration):
    full = chapter.get("clockAnchors")
    partial = chapter.get("partialClockAnchors")
    require(full is None or partial is None, "A chapter cannot declare both full and partial clock anchors")
    anchors = full if full is not None else partial
    if anchors is None:
        return
    require(chapter.get("evidence") == "visuallyConfirmed" and isinstance(anchors, list)
            and 2 <= len(anchors) <= 64, "Calibrated chapter needs 2–64 reviewed clock anchors")
    start, end = chapter.get("start"), chapter.get("end")
    require(all(type(bound) is int or (type(bound) is float and math.isfinite(bound))
                for bound in (start, end)) and 0 <= start < end, "Invalid calibrated chapter bounds")
    for anchor in anchors:
        require(isinstance(anchor, dict) and set(anchor) == {"trackTime", "videoTime"}
                and all(type(second) is int or (type(second) is float and math.isfinite(second))
                        for second in anchor.values()),
                "Invalid chapter clock anchor")
    require(all(left["trackTime"] < right["trackTime"] and left["videoTime"] < right["videoTime"]
                for left, right in zip(anchors, anchors[1:])),
            "Chapter clock anchors must strictly increase on both recordings")
    first, last = anchors[0], anchors[-1]
    if partial is not None:
        require(0 <= first["trackTime"] < last["trackTime"] <= duration
                and (first["trackTime"] > 0 or last["trackTime"] < duration)
                and start <= first["videoTime"] < last["videoTime"] <= end,
                "Partial chapter clock must cover a proper interval of the recording inside the video chapter")
    else:
        require(first == {"trackTime": 0, "videoTime": start}
                and last == {"trackTime": duration, "videoTime": end},
                "Chapter clock must span both recordings")


def validate_manifest(value):
    program, _, _ = read_identity(value)
    songs = value["music"]
    require(type(value["schemaVersion"]) is int and value["schemaVersion"] == 1
            and isinstance(songs, list) and 1 <= len(songs) <= 128, "Unsupported package manifest")
    validate_display_metadata(value)
    cycling_layout(value)
    if "qualityNotes" in value:
        validate_quality_notes(value["qualityNotes"])
    validate_slots(program, songs)
    video, pdf, cover = (value.get(k) for k in ("video", "pdf", "cover"))
    checked_format_decisions(value.get("sourceFormatDecisions"), pdf)
    assets = [item["asset"] for item in songs]
    allowed = [(AUDIO, 384)] * len(songs)
    if video:
        assets.append(video["asset"])
        allowed.append((VIDEO, 8192))
        require(0 < video["duration"] <= 43200, "Invalid video duration")
    if pdf:
        assets.append(pdf["asset"])
        allowed.append(({"pdf"}, MAX_PDF_MIB))
        require(type(pdf["pageCount"]) is int and 1 <= pdf["pageCount"] <= 2000, "Invalid PDF page count")
    if cover:
        assets.append(cover)
        allowed.append(({"png", "jpg"}, 8))
    if class_file := value.get("classTemplatesFile"):
        require(pdf and type(class_file["bytes"]) is int and class_file["bytes"] <= 256 * 1024,
                "Class template file requires an original PDF and is limited to 256 KiB.")
        assets.append(class_file)
        allowed.append(({"json"}, 1))
    for asset, (extensions, max_mib) in zip(assets, allowed):
        require(asset["ext"] in extensions and type(asset["bytes"]) is int and 0 < asset["bytes"] <= max_mib * MIB
                and re.fullmatch(r"[a-f0-9]{64}", asset["sha256"]) is not None, "Invalid media entry")
    for item in songs:
        require(type(item["duration"]) in (int, float) and 0 < item["duration"] <= 43200, "Invalid music duration")
        if "scoreVariant" in item:
            require(item.get("sectionFunction") and pdf, f"{item['section']} · 版别映射需要可核实的功能页。")
        if (edition := item.get("classDurationMinutes")) is not None:
            require(type(edition) is int and 5 <= edition <= 180, "Invalid recording edition.")
        if (chapter := item.get("chapter")) is not None:
            require(video and 0 <= chapter["start"] < chapter["end"] <= video["duration"] and
                    chapter["evidence"] in {"audioMatched", "visuallyConfirmed", "approximate"},
                    "Invalid chapter timing")
            validate_chapter_clock(chapter, item["duration"])
            if chapter["evidence"] == "audioMatched":
                require(abs(chapter["end"] - chapter["start"] - item["duration"]) <= 0.25,
                        "Audio match is not a complete unit-rate video window")
        if (page := item.get("pdfPage")) is not None:
            require(pdf and type(page) is int and 1 <= page <= pdf["pageCount"],
                    f"Invalid original PDF opening page for {item['section']}")
        if (function := item.get("sectionFunction")) is not None:
            validate_section_function(function, pdf, item["section"])
        if evidence := item.get("sectionFunctionReview"):
            validate_section_function_review(evidence, function, item["section"])
        if sightings := item.get("visualClockSightings"):
            require(confirmed_visual_clock(item.get("chapter"), sightings, item["duration"]),
                    f"{item['section']} does not have consistent early, middle and late video clock evidence")
        if item.get("sourceVariantWithoutVideo") is not None:
            require(item["sourceVariantWithoutVideo"] is True and video and not item.get("chapter")
                    and item.get("sectionFunction")
                    and item["variant"] in UNFILMED_VARIANTS
                    and (item["variant"] != "combo45" or edition == 45),
                    "Only a reviewed alternate recording may omit its chapter")
        validate_source_chapter_limit(item, video, pdf, program)
        if "sourceChapterReview" in item:
            require(valid_source_chapter_review(item, video),
                    f"{item['section']} · 教学段须提供与原谱对应的画面抽查。")
        validate_cues(item, pdf)
    return assets


def validate_cues(item, pdf):
    validate_clock(item)
    rows = item.get("cues")
    if "scoreTimeCorrections" in item:
        require(pdf and rows, "Timing observations need a score and playable cues.")
        validate_corrections(item["scoreTimeCorrections"], pdf["pageCount"])
    if clock := item.get("scoreClock"):
        shift = clock["offsetSeconds"]
        require(0 < shift <= 30 and rows and all(row["time"] >= shift for row in rows),
                f"{item['section']} · App 的 scoreClock 只接受 0 到 30 秒的正片头偏移。"
                "变速映射用 sourceScoreClock 保存证据，动作使用换算后的录音时间。")
    if "sourceScoreClock" in item:
        require(rows, "A source tempo map needs timed recording cues")
    require(rows is None or (pdf and isinstance(rows, list) and 1 <= len(rows) <= 4096),
            "Cues require a bounded source PDF")
    if "timelineLayout" in item:
        layout = item["timelineLayout"]
        require(layout in ("continuous", "block-cards") and bool(rows), "Invalid recording timeline layout")
        require(layout == "continuous" or any(row.get("block") is not None for row in rows),
                "Block cards require an authored block boundary")
    previous = -1
    previous_block, block_time = 0, None
    known_blocks = set()
    for cue in rows or []:
        if "musicPhraseCounts" in cue:
            values = cue["musicPhraseCounts"]
            require(isinstance(values, list) and 1 <= len(values) <= 16
                    and all(isinstance(v, str) and len(v) <= 16 and MUSIC_PHRASE.fullmatch(v) for v in values),
                    f"Invalid printed music phrases for {item['section']}")
        require(type(cue["time"]) in (int, float) and previous <= cue["time"] <= item["duration"] and cue["time"] >= 0 and
                type(cue["page"]) is int and 1 <= cue["page"] <= pdf["pageCount"] and
                isinstance(cue["action"], str) and cue["action"].strip(), f"Invalid cue for {item['section']}")
        repeated = cue.get("repeatsBlock")
        if "blockTitle" in cue:
            title = cue["blockTitle"]
            require(cue.get("block") is not None and valid_text(title, 240, single_line=True)
                    and 0 < len(title) <= 68 and title.strip() == title
                    and not any(unicodedata.category(character) in {"Zl", "Zp"} for character in title),
                    f"Invalid block title for {item['section']}")
        if (block := cue.get("block")) is not None:
            require(type(block) is int and previous_block < block <= 128 and previous < cue["time"],
                    f"Invalid block boundary for {item['section']}")
            require(repeated is None or (type(repeated) is int and repeated in known_blocks),
                    f"The repeat in {item['section']} must refer to an earlier marked block")
            known_blocks.add(block)
            previous_block, block_time = block, cue["time"]
        else:
            require(cue["time"] != block_time, f"Combine cues sharing a block's opening clock in {item['section']}")
            require(repeated is None, f"Add the repeat reference only at the opening of {item['section']}'s block")
        previous = cue["time"]
        for key in ("action", "music", "counts", "repetitions", "coaching"):
            if (text := cue.get(key)) is not None:
                require(valid_text(text, 4096), f"Invalid cue field for {item['section']}")
        if (cycling := cue.get("cycling")) is not None:
            require(type(cycling) is dict and 0 < len(cycling) <= 3
                    and set(cycling) <= {"resistance", "pace", "intensity"}
                    and all(valid_text(value, 96, single_line=True) and value.strip() == value and value
                            for value in cycling.values()), f"Invalid RPM cue fields for {item['section']}")
        if (action_rows := cue.get("actionRows")) is not None:
            counts = [line.strip() for line in (cue.get("counts") or "").splitlines() if line.strip()]
            require(type(action_rows) is list and 0 < len(action_rows) == len(counts) <= 256,
                    f"Invalid action counts for {item['section']}")
            actions = cue["action"].splitlines()
            previous_line = -1
            for row, count in zip(action_rows, counts):
                require(type(row) is dict and type(row.get("actionLine")) is int
                        and previous_line < row["actionLine"] < len(actions)
                        and actions[row["actionLine"]].strip() and row.get("counts") == count,
                        f"Action count does not match a source line in {item['section']}")
                previous_line = row["actionLine"]
        if level := cue.get("level"):
            require(all(0 <= level[channel] <= 1 for channel in ("red", "green", "blue")), "Invalid PDF level color")
    reviewed_timeline_pages(item, pdf)

def validate_source_chapter_limit(song, video, pdf, program=None):
    if "sourceWithoutChapter" not in song:
        return
    evidence = song["sourceWithoutChapter"]
    label = song["section"]
    require(type(evidence) is dict and video and pdf and not song.get("chapter")
            and type(evidence.get("pdfPage")) is int and 1 <= evidence["pdfPage"] <= pdf["pageCount"]
            and song.get("sectionFunction", {}).get("page") == evidence["pdfPage"],
            f"{label} · 无定位说明须对应原谱功能页，且不能与视频定位并存。")
    fields = {"reason", "pdfPage"}
    if evidence.get("reason") == "videoTailTooShort":
        require(set(evidence) == fields | {"referenceSection"} and song["variant"] == "standard"
                and isinstance(evidence.get("referenceSection"), str)
                and re.fullmatch(r"T[1-9][0-9]{0,2}", evidence["referenceSection"])
                and re.fullmatch(r"T[1-9][0-9]{0,2}", label)
                and int(label[1:]) == int(evidence["referenceSection"][1:]) + 1,
                f"{label} · 片尾不足须以相邻正曲为时间依据。")
    elif evidence.get("reason") == "reviewedSourceGap":
        ranges = evidence.get("reviewedRanges")
        require(set(evidence) == fields | {"recordingBasis", "reviewedRanges"}
                and isinstance(evidence.get("recordingBasis"), str) and evidence["recordingBasis"].strip()
                and valid_text(evidence["recordingBasis"], 2048)
                and isinstance(ranges, list)
                and all(type(row) is dict and type(row.get("start")) in (int, float)
                        and type(row.get("end")) in (int, float)
                        and 0 <= row["start"] < row["end"] <= video["duration"]
                        and isinstance(row.get("content"), str) and row["content"].strip()
                        and valid_text(row["content"], 1000) for row in ranges),
                f"{label} · 核实实际录音和视频未匹配区间的内容，再判断确实没有可用教学片段。")
    elif evidence.get("reason") == "missingStretchClip":
        require(program == MUSCLE_GROWTH and label == "T5" and song["variant"] == "standard"
                and set(evidence) == fields and song["sectionFunction"]["name"] == "拉伸",
                "缺少拉伸视频的说明只适用于有原谱和独立拉伸录音的肌肉塑造。")
    else:
        require(set(evidence) == fields and evidence.get("reason") == "supplementaryOutro"
                and song["variant"] in {"standard", "outro"}
                and song["sectionFunction"]["name"].casefold() == "outro" and bool(song.get("title")),
                f"{label} · 仅接受原谱明确列出的附加收尾曲。")


def verify_source_chapter_limits(path, songs, video):
    marked = [(index, song) for index, song in enumerate(songs) if song.get("sourceWithoutChapter")]
    if not marked:
        return
    import pypdfium2

    def verify_reviewed_gap(song, evidence):
        # Known, independently reviewed chapters establish what the teaching
        # film actually contains. Review the remaining ranges regardless of
        # their length, position or project name.
        chapters = [item["chapter"] for item in songs if item.get("chapter")
                    and (item["chapter"]["evidence"] == "audioMatched" or
                         (item["chapter"]["evidence"] == "visuallyConfirmed" and (
                             has_declared_chapter_clock(item["chapter"]) or
                             item.get("visualClockSightings") or item.get("sourceChapterReview"))))]
        require(chapters, f"{song['section']} · 先确定真正存在的教学章节，再判断单首缺片。")
        ranges = sorted((row["start"], row["end"]) for row in chapters + evidence["reviewedRanges"])
        covered = 0.0
        for start, end in ranges:
            require(start <= covered + 0.05,
                    f"{song['section']} · 视频 {covered:.2f}–{start:.2f}s 尚未核实内容，可能包含对应教学片段。")
            covered = max(covered, end)
        require(covered + 0.05 >= video["duration"],
                f"{song['section']} · 视频尾端 {covered:.2f}s 后的内容尚未核实。")

    def words(value):
        return " ".join(re.findall(r"[^\W_]+", unicodedata.normalize("NFKC", value).casefold()))

    if hasattr(path, "seek"):
        path.seek(0)
    with pypdfium2.PdfDocument(path) as pdf:
        for index, song in marked:
            evidence = song["sourceWithoutChapter"]
            with closing(pdf[evidence["pdfPage"] - 1]) as page, closing(page.get_textpage()) as text_page:
                source_text = words(text_page.get_text_bounded())
            if evidence["reason"] == "reviewedSourceGap":
                verify_reviewed_gap(song, evidence)
            elif evidence["reason"] == "supplementaryOutro":
                title = words(song["title"])
                require(index == len(songs) - 1 and re.search(rf"\boutro\b.{{0,90}}\b{re.escape(title)}\b", source_text),
                        f"{song['section']} · 原谱未证实该附加收尾曲。")
            elif evidence["reason"] == "missingStretchClip":
                previous = songs[index - 1] if index else {}
                chapter = previous.get("chapter") or {}
                end = chapter.get("end", 0)
                require(index == len(songs) - 1 and previous.get("section") == "T4B"
                        and 0 < end <= video["duration"] and video["duration"] - end < 1
                        and re.search(r"\b5\s+拉伸\b", source_text),
                        "未能核实拉伸原谱，或上肢训练之后仍有待核实视频。")
            else:
                earlier = songs[index - 1] if index else {}
                chapter = earlier.get("chapter") or {}
                function = words(song["sectionFunction"]["name"])
                require(earlier.get("section") == evidence["referenceSection"] and earlier.get("variant") == "standard"
                        and chapter.get("evidence") == "audioMatched" and 0 < chapter["end"] <= video["duration"]
                        and video["duration"] - chapter["end"] + 0.25 < song["duration"]
                        and re.search(rf"\b0*{song['section'][1:]} {re.escape(function)}\b", source_text),
                        f"{song['section']} · 未证实该正曲片尾不足，或原谱功能页与曲目不符。")


def chapter_preflight(songs, paths, video, video_duration):
    matches = [(song, path) for song, path in zip(songs, paths, strict=True)
               if (chapter := song.get("chapter")) and (
                   chapter.get("evidence") == "audioMatched" or has_declared_chapter_clock(chapter)
                   or has_visual_action_chapter(song))]
    if not matches:
        return []
    alignment = (alignment_module()
                 if any(not has_declared_chapter_clock(song["chapter"]) for song, _ in matches)
                 else None)

    def inspect(item):
        song, path = item
        chapter = song["chapter"]
        label = f"{song['section']} · {song['variant']}"
        start, end = chapter["start"], chapter["end"]
        if not 0 <= start < end <= video_duration + 0.05:
            return f"{label} · 音画章节超出视频时长。"
        if has_declared_chapter_clock(chapter):
            validate_chapter_clock(chapter, song["duration"])
            return None
        if has_visual_action_chapter(song):
            if recheck_visual_action_clock(song, path, video, alignment):
                return f"{label} · 已复测到同钟，包仍只有章节定位。核对边界并补录音频校准后再制作。"
            return None
        try:
            evidence = timing_windows(song, path, video, alignment)
        except (ValueError, OSError) as error:
            return f"{label} · 无法读取音画复测窗口（{error}）。"
        if evidence["status"] != "measured":
            return f"{label} · 音画复测未通过。{timing_failure_detail(evidence)}。"
        return None

    return [failure for failure in map_recordings(inspect, matches) if failure]



@dataclass(frozen=True)
class ReviewedContent:
    identity: tuple
    songs: list
    source_pdf: dict | None
    pdf_path: Path | None
    manual_functions: list
    templates: list
    cover: dict | None
    format_decisions: list | None = None


def reviewed_song(song, findings, pdf, video, *, reference_rows=None, program=None):
    row = {key: song[key] for key in ("section", "variant", "catalogTrackID", "scoreVariant", "title", "pdfPage")
           if key in song}
    row["duration"] = findings["duration"]
    if "timelineLayout" in findings:
        row["timelineLayout"] = findings["timelineLayout"]
    require(type(row["duration"]) in (int, float) and 0 < row["duration"] <= 43200, "Invalid music duration")
    if "pdfPage" not in row and findings.get("pdfOpeningPage") is not None:
        row["pdfPage"] = findings["pdfOpeningPage"]
    if (page := row.get("pdfPage")) is not None:
        require(pdf and type(page) is int and 1 <= page <= pdf["pageCount"],
                f"Invalid original PDF opening page for {row['section']}")
    if (edition := findings.get("classEdition")) and edition.get("approved") is True:
        row["classDurationMinutes"] = edition["minutes"]
        require(type(edition["minutes"]) is int and 5 <= edition["minutes"] <= 180, "Invalid recording edition.")
    if (chapter := findings.get("chapter")) and chapter.get("approved") is True:
        row["chapter"] = {key: chapter[key] for key in ("start", "end", "evidence")}
        require(video and 0 <= chapter["start"] < chapter["end"] <= video["duration"] + 0.05
                and chapter["evidence"] in {"audioMatched", "visuallyConfirmed", "approximate"},
                f"{row['section']} · 音画章节超出视频时长或未经核实。")
        for key in ("clockAnchors", "partialClockAnchors"):
            if (anchors := chapter.get(key)) is not None:
                row["chapter"][key] = anchors
        validate_chapter_clock(row["chapter"], row["duration"])
        if chapter["evidence"] == "audioMatched":
            row["chapter"]["end"] = round(chapter["start"] + row["duration"], 6)
        elif ("clockAnchors" not in row["chapter"] and "partialClockAnchors" not in row["chapter"]
                and confirmed_visual_clock(chapter, findings.get("visualClockSightings"), row["duration"])):
            row["visualClockSightings"] = findings["visualClockSightings"]
    if audio_only_score_variant(song, findings):
        row["sourceVariantWithoutVideo"] = True
    if "sourceWithoutChapter" in findings:
        row["sourceWithoutChapter"] = findings["sourceWithoutChapter"]
    if "sourceTimelineReview" in findings:
        row["sourceTimelineReview"] = findings["sourceTimelineReview"]
    if timeline := approved_timeline(song, findings):
        if "scoreTimeCorrections" in findings:
            row["scoreTimeCorrections"] = findings["scoreTimeCorrections"]
        if "intervalDurationReviews" in findings:
            require(program == "GRIT", "Interval duration reviews require the original GRIT interval table.")
            row["intervalDurationReviews"] = findings["intervalDurationReviews"]
        if "pdfPage" not in row and timeline[0].get("page"):
            row["pdfPage"] = timeline[0]["page"]
        if "scoreClock" in findings:
            clock = findings["scoreClock"]
            field = "sourceScoreClock" if clock.get("basis") == "tempoMatchedRecording" else "scoreClock"
            row[field] = clock
            validate_clock(row)
        row["cues"] = recording_rows(timeline, timing_evidence(row), reference_rows=reference_rows)
        row["cues"] = [compatible_phrase_cue(cue) for cue in row["cues"]]
    if function := approved_section_function(song, findings, pdf):
        row["sectionFunction"] = function
        if evidence := findings.get("sectionFunctionReview"):
            validate_section_function_review(evidence, function, song["section"])
            row["sectionFunctionReview"] = evidence
    if "sourceChapterReview" in findings:
        row["sourceChapterReview"] = findings["sourceChapterReview"]
        require(valid_source_chapter_review(row, video),
                f"{song['section']} · 教学段须提供与原谱对应的画面抽查。")
    validate_source_chapter_limit(row, video, pdf, program)
    validate_cues(row, pdf)
    return row


def compatible_phrase_cue(cue):
    if not (phrases := cue.get("musicPhraseCounts")):
        return cue
    return {**cue, "music": legacy_music(split_legacy_music(cue), phrases)}


def inspect_review_sources(review, *, for_delivery=False, source_limited=False):
    config = review["plan"]
    program, routine, revision = read_identity(config)
    require((program, routine) == author_identity(program, routine),
            "Use canonical project and routine identifiers in the plan.")
    validate_confirmation(config)
    validate_display_metadata(config)
    if "qualityNotes" in config:
        validate_quality_notes(config["qualityNotes"])
    require(len(config["music"]) == len(review["tracks"]), "Review does not cover every music file")
    validate_confirmed_recordings(config, review["tracks"])
    validate_slots(program, config["music"])
    require_catalogue_match(program, routine, config["music"])
    require(review.get("programRoutine", [program, routine]) == [program, routine],
            "Project or routine changed. Update the plan and run analyze again.")
    for song, findings in zip(config["music"], review["tracks"]):
        require(findings.get("selection", source_selection(song)) == source_selection(song),
                f"Section, variant, catalogue slot or cue pages changed for {song['section']}. Run analyze again.")
    source_pdf = review["pdf"] if config.get("pdf") else None
    source_video = review["video"] if config.get("video") else None
    pdf_path = same_source(checked_pdf_path(config["pdf"]), source_pdf["source"]) if source_pdf else None
    if program == "RPM" and pdf_path:
        outro_issues = rpm_outro_roster_issues(read_rpm_outros(pdf_path), config["music"])
        require(not outro_issues, "\n".join(outro_issues))
    selections = list(zip(config["music"], review["tracks"], strict=True))
    songs = []
    for song, findings in selections:
        reference_rows = None
        if (clock := findings.get("scoreClock")) and clock.get("mappedEnding"):
            pair = reference_pair(clock, selections)
            require(pair is not None, "The mapped final block needs a reviewed reference score")
            reference_rows = approved_timeline(*pair)
        songs.append(reviewed_song(song, findings, source_pdf, source_video, reference_rows=reference_rows,
                                  program=program))
        if "sourceTimelineReview" in findings:
            verify_timeline_recording(songs[-1], same_source(song["file"], findings["source"]))
    if source_pdf:
        check_source_corrections(pdf_path, songs, program, source_pdf["pageCount"])
    if any(timing_evidence(track) for track in songs):
        verify_recordings(songs, [same_source(Path(song["file"]), evidence["source"])
                                  for song, evidence in zip(config["music"], review["tracks"], strict=True)])
    if program == "RPM":
        claimed = [(song, sorted({cue["page"] for cue in song["cues"]}))
                   for song in songs if any(cue.get("cycling") or cue.get("level") for cue in song.get("cues", ()))]
        if claimed:
            pages = sorted({page for _, pinned in claimed for page in pinned})
            _, observations, _ = extract_cues(pdf_path, [{**song, "pdfPages": pinned}
                                                        for song, pinned in claimed], page_numbers=pages)
            for (song, _), observation in zip(claimed, observations, strict=True):
                observation = corrected_observations(song, observation, source_pdf["pageCount"])
                mismatches = mismatched_rpm_parameters(
                    unreviewed_rows(song, recording_rows(observation["rows"], timing_evidence(song))),
                    unreviewed_rows(song, song["cues"]))
                require(not mismatches, f"{song['section']} · 阻力、踏频或 PI 无法对应原谱，请核对时间与物理页。")
    if program == "SPRINT" and pdf_path:
        timed = [(song, sorted({cue["page"] for cue in song["cues"]})) for song in songs if song.get("cues")]
        if timed:
            pages = sorted({page for _, pinned in timed for page in pinned})
            _, observations, _ = extract_cues(pdf_path, [{**song, "pdfPages": pinned}
                                                        for song, pinned in timed], page_numbers=pages)
            for (song, _), observation in zip(timed, observations, strict=True):
                observation = corrected_observations(song, observation, source_pdf["pageCount"])
                if mismatches := sprint_source_mismatches(
                        unreviewed_rows(song, recording_rows(observation["rows"], timing_evidence(song))),
                        unreviewed_rows(song, song["cues"])):
                    require(False, f"{song['section']} · 原谱可读的页码、时点、间歇、动作或骑行参数与审核不符："
                                   + str(mismatches[:4]))
    verify_source_chapter_limits(pdf_path, songs, source_video)
    grit = grit_source_evidence(pdf_path, config["music"], routine) if pdf_path and program == "GRIT" else None
    verify_grit_duration_reviews(pdf_path, songs, grit)
    if program == MUSCLE_GROWTH and pdf_path:
        _, _, _, mismatches, known_layout = muscle_growth_delivery_checks(pdf_path, songs, routine)
        require(not mismatches, "\n".join(mismatches))
        checked_functions = ([("matched", None)] * len(songs) if known_layout else
                             section_function_checks(pdf_path, songs, program=program))
    else:
        checked_functions = section_function_checks(pdf_path, songs, grit, program=program)
    manual_functions = require_matching_section_functions(checked_functions)
    approved_templates = [item for item in review.get("classTemplates", []) if item.get("approved") is True]
    require(not any(item.get("sourceReview") for item in approved_templates),
            "Skip course formats marked sourceReview. Their printed choices do not fit this template schema.")
    templates = [{key: value for key, value in item.items() if key not in {"approved", "sourceReview"}}
                 for item in approved_templates]
    validate_class_templates(templates, source_pdf)
    format_decisions = review.get("sourceFormatDecisions")
    checked_format_decisions(format_decisions, source_pdf)
    format_notes = check_class_template_sources(pdf_path, templates, include_omissions=for_delivery,
                                                source_evidence=grit, songs=songs,
                                                source_limited_songs=songs if source_limited else None,
                                                source_format_decisions=format_decisions, pdf=source_pdf
                                                ) if pdf_path else []
    if for_delivery:
        recording_notes = [note for template in templates for note in class_recording_findings(
            template, songs, cross_release_verified=template.get("selectionScope") == "crossRelease")[0]]
        source_notes = manual_functions + format_notes + recording_notes
        untimed = [index for index, (song, track) in enumerate(zip(songs, review["tracks"], strict=True))
                   if not song.get("cues") and track.get("supplementary") is not True
                   and (song.get("sourceWithoutChapter") or {}).get("reason") != "supplementaryOutro"]
        if pdf_path and untimed and not source_notes:
            _, proposals, _ = extract_cues(pdf_path, songs, program=program)
            for index in untimed:
                song, proposal = songs[index], proposals[index]
                verified = reviewed_untimed(song) and not unreviewed_rows(song, proposal["rows"])
                if not verified and not (source_limited and proposal.get("untimedScorePage")):
                    source_notes.append(f"{song['section']} · 原谱无法证明这首没有动作计时，需回看动作页与续页。")
        require(not source_notes, "\n".join(source_notes))
    cover = selected_cover(config)
    if cover:
        require(review.get("cover") == cover, "Review no longer matches the confirmed cover image.")
    return ReviewedContent((program, routine, revision), songs, source_pdf, pdf_path,
                           manual_functions, templates, cover, format_decisions)


def cycling_compatible_cue(cue, *, sprint=False):
    """Keep the three fields readable in installed App versions using the coaching note."""
    cycling = cue.get("cycling")
    if not cycling:
        return cue
    labels = {"resistance": "Load", "pace": "Tempo"} if sprint else {
        "resistance": "Resistance", "pace": "Pace", "intensity": "PI"}
    aliases = {"负荷": "resistance", "训练": "pace", "训练节奏": "pace"} if sprint else {
        "阻力": "resistance", "踏频": "pace", "强度": "intensity"}
    aliases.update({label: key for key, label in labels.items()})
    note = cue.get("coaching") or ""
    parts = []
    for part in note.split(" · ") if note else ():
        label, _, text = part.partition(" ")
        if label not in aliases or cycling.get(aliases[label]) != text:
            parts.append(part)
    formatted = [f"{label} {cycling[key]}" for key, label in labels.items() if key in cycling]
    return {**cue, "coaching": " · ".join([*formatted, *parts])}


def package(args, *, review=None, content=None):
    started = perf_counter()
    if review is None:
        review = read_json(args.review)
    config = review["plan"]
    if content is None:
        content = inspect_review_sources(review)
    program, routine, revision = content.identity
    reuse_video = getattr(args, "reuse_video", None)
    if reuse_video:
        require(config.get("video") and args.video_quality != "original" and args.video_bitrate_kbps is None,
                "Reusing an encode requires a reviewed source video and its intended playback profile.")
    if args.video_quality == "original":
        require(args.video_max_height is None and args.video_bitrate_kbps is None and args.video_codec is None,
                "Choose efficient, ipad or compact before setting video encoding options")
    if args.video_max_height is not None:
        require(240 <= args.video_max_height <= 2160, "Choose a video height from 240 to 2160")
    if args.video_bitrate_kbps is not None:
        require(250 <= args.video_bitrate_kbps <= 12000, "Choose a video bitrate from 250 to 12000 kb/s")
    destination = args.output_dir
    destination.mkdir(parents=True, exist_ok=True)
    name = package_stem(config) + ".ssroutine"
    output = destination / name
    require(not output.exists(), f"Package already exists: {name}")
    with tempfile.TemporaryDirectory(dir=destination, prefix=".ssroutine-") as directory:
        work = Path(directory)
        manifest = {"schemaVersion": 1, "program": program, "routine": routine, "revision": revision, "music": []}
        layout = cycling_layout(config)
        if layout:
            manifest["cyclingLayout"] = layout
        for key in ("projectName", "routineName", "credit", "releaseDate", "qualityNotes", "projectAppearance", "revisionLabel"):
            if config.get(key) is not None:
                manifest[key] = config[key]
        files = []
        loudness = []
        preflight_problems = []
        video_quality = None
        preflight_seconds = 0.0
        print(f"{name} · 检查并保留 {len(content.songs)} 首原始音乐", file=sys.stderr, flush=True)

        artwork = same_source(config["cover"], content.cover) if content.cover else None

        def prepare_audio(item):
            index, (song, findings, projected) = item
            path = same_source(song["file"], findings["source"])
            lufs, peak = measure(path)
            duration, _ = probe(path, "audio")
            levels = {"inputLUFS": lufs, "outputLUFS": lufs, "truePeakDBTP": peak, "gainDB": 0}
            row = dict(projected)
            if artwork:
                path = music_with_cover(path, work / f"music-{index}.{extension(path)}", artwork)
            row.update(asset=identity(path), duration=round(duration, 6))
            if layout and row.get("cues"):
                row["cues"] = [cycling_compatible_cue(cue, sprint=layout == "load-tempo") for cue in row["cues"]]
            if (chapter := row.get("chapter")) and chapter["evidence"] == "audioMatched":
                row["chapter"] = {**chapter, "end": round(chapter["start"] + duration, 6)}
            elif chapter:
                validate_chapter_clock(chapter, row["duration"])
            validate_cues(row, content.source_pdf)
            return path, row, levels

        tracks = zip(config["music"], review["tracks"], content.songs, strict=True)
        for path, song, levels in map_recordings(prepare_audio, enumerate(tracks)):
            files.append(path)
            manifest["music"].append(song)
            loudness.append({"section": song["section"], "variant": song["variant"], **levels})
            label = f"{song['section']} · {song['variant']}"
            if notice := original_peak_notice(label, levels["truePeakDBTP"]):
                print(notice, file=sys.stderr, flush=True)
        audio_seconds = perf_counter() - started
        verify_recordings(manifest["music"], files)
        if config.get("video"):
            path = same_source(config["video"], review["video"]["source"])
            original_picture = video_info(path)
            verify_source_chapter_limits(content.pdf_path, manifest["music"], original_picture)
            print(f"{name} · 编码前复测各小节音画时钟", file=sys.stderr, flush=True)
            check_started = perf_counter()
            preflight_problems.extend(chapter_preflight(manifest["music"], files, path, original_picture["duration"]))
            preflight_seconds = perf_counter() - check_started
        require(not preflight_problems,
                f"{name} 暂缓制作，尚未开始视频编码。\n" + "\n".join(preflight_problems))
        if config.get("video"):
            print(f"{name} · 处理视频（{args.video_quality}）", file=sys.stderr, flush=True)
            reused_asset = None
            if args.video_quality != "original":
                height, bitrate = VIDEO_PROFILES[args.video_quality]
                codec = args.video_codec or "hevc"
                height = args.video_max_height or height
                minimum_similarity = .96 if args.video_quality == "efficient" else .90
                if reuse_video:
                    reused_asset = identity(reuse_video)
                    encoded_picture = verify_video_conversion(path, reuse_video, height, codec)
                    scores = video_quality_samples(path, reuse_video, original_picture["duration"],
                                                   encoded_picture["width"], encoded_picture["height"])
                    gain = ({"savedBytes": 0, "sizeReductionPercent": 0}
                            if reused_asset == review["video"]["source"]
                            else compression_gain(original_picture, encoded_picture))
                    if min(scores) < minimum_similarity:
                        require(args.video_quality != "efficient", "既有编码未达到高画质档位。请检查实际画面后选择合适质量档。")
                        encoded_picture["compressionVisualReview"] = reviewed_compression_picture(
                            review["video"].get("compressionVisualReview"), review["video"]["source"],
                            reused_asset, original_picture["duration"])
                    encoded_picture.update(compression="reusedVerifiedEncode",
                                           sampleSSIM=[round(score, 5) for score in scores], **gain)
                    path = reuse_video
                else:
                    target = args.video_bitrate_kbps
                    if target is None and bitrate is not None:
                        target = compression_bitrate(original_picture, ceiling=bitrate)
                    if minimum_similarity == .96:
                        path, encoded_picture = efficient_video(path, work / "encoded.mp4", height, target, codec)
                    else:
                        path, encoded_picture = efficient_video(path, work / "encoded.mp4", height, target, codec,
                                                                 minimum_similarity=minimum_similarity)
            else:
                encoded_picture = {**video_info(path), "compression": "keptOriginal", "savedBytes": 0,
                                   "sizeReductionPercent": 0}
            if args.video_quality != "original":
                require(encoded_picture["codec"] == codec and (codec != "hevc" or encoded_picture["codecTag"] == "hvc1"),
                        "成品视频编码与交付要求不符。请调整编码并重新验证。")
            video_quality = {"preset": args.video_quality, "source": original_picture, "output": encoded_picture}
            manifest["video"] = {"asset": reused_asset or identity(path), "duration": round(encoded_picture["duration"], 6)}
            files.append(path)
        video_seconds = perf_counter() - started - audio_seconds - preflight_seconds
        if content.pdf_path:
            manifest["pdf"] = {"asset": content.source_pdf["source"], "pageCount": content.source_pdf["pageCount"]}
            files.append(content.pdf_path)
        if artwork:
            manifest["cover"] = content.cover
            files.append(artwork)
        if content.templates:
            path = work / "class-templates.json"
            write_json(path, {"schemaVersion": 1, "templates": content.templates})
            manifest["classTemplatesFile"] = identity(path)
            files.append(path)
        if content.format_decisions:
            manifest["sourceFormatDecisions"] = content.format_decisions
        assets = validate_manifest(manifest)
        require_catalogue_match(manifest["program"], manifest["routine"], manifest["music"])
        encoded = json.dumps(manifest, ensure_ascii=False, allow_nan=False, separators=(",", ":")).encode()
        require(len(encoded) <= MAX_MANIFEST and 12 + len(encoded) + sum(a["bytes"] for a in assets) <= MAX_PACKAGE,
                "Package exceeds the format size limit")
        pending = work / name
        with pending.open("xb") as stream:
            os.chmod(pending, 0o600)
            stream.write(MAGIC + struct.pack(">I", len(encoded)) + encoded)
            for asset, file in zip(assets, files):
                with file.open("rb") as source:
                    consume(source, asset, destination=stream)
                    require(not source.read(1), f"Source grew while packing: {file.name}")
            stream.flush()
            os.fsync(stream.fileno())
        receipt = verify(pending, manual_functions=content.manual_functions)
        os.link(pending, output)
    receipt.update(output=str(output.resolve()), loudness=loudness, videoQuality=video_quality,
                   seconds=round(perf_counter() - started, 2), audioSeconds=round(audio_seconds, 2),
                   videoSeconds=round(video_seconds, 2), mediaPreflightSeconds=round(preflight_seconds, 2),
                   musicPolicy="keepOriginalDynamics", musicArtworkUpdated=bool(content.cover),
                   originalMusicBytes=sum(track["source"]["bytes"] for track in review["tracks"]),
                   deliveredMusicBytes=sum(track["asset"]["bytes"] for track in manifest["music"]),
                   sharedCoverBytes=content.cover["bytes"] if content.cover else 0)
    print(json.dumps(receipt, ensure_ascii=False, indent=2))
    return output


def consume(stream, asset, destination=None, package_digest=None, mirror=None):
    remaining = asset["bytes"]
    observed = hashlib.sha256()
    while remaining:
        chunk = stream.read(min(MIB, remaining))
        require(bool(chunk), "Truncated media payload")
        observed.update(chunk)
        if package_digest is not None:
            package_digest.update(chunk)
        if destination is not None:
            destination.write(chunk)
        if mirror is not None:
            mirror.write(chunk)
        remaining -= len(chunk)
    require(observed.hexdigest() == asset["sha256"], "Media payload digest mismatch")


def read_manifest(stream):
    require(stream.read(8) == MAGIC, "Invalid package header")
    size = int.from_bytes(stream.read(4), "big")
    require(0 < size <= MAX_MANIFEST, "Invalid manifest length")
    encoded = stream.read(size)
    require(len(encoded) == size, "Truncated manifest")
    return encoded, json.loads(encoded)


def container_digest(encoded):
    return hashlib.sha256(MAGIC + struct.pack(">I", len(encoded)) + encoded)


def require_matching_section_functions(checks):
    contradictions = [message for status, message in checks if status == "contradiction"]
    require(not contradictions, "\n".join(contradictions))
    return [message for status, message in checks if status == "manual"]


def section_function_checks(pdf, songs, grit=None, *, program=None):
    songs = [song for song in songs if song.get("sectionFunction")]
    checked = [check_grit_section_function(song, grit) for song in songs]
    generic_songs = [song for song, result in zip(songs, checked) if result is None]
    generic = iter(inspect_section_functions(pdf, generic_songs, program=program)) if generic_songs else iter(())
    actual = [result if result is not None else next(generic) for result in checked]
    return [reviewed_function_finding(song, finding) for song, finding in zip(songs, actual, strict=True)]


def verify(path, *, manual_functions=None):
    before = path.stat()
    require(before.st_size <= MAX_PACKAGE, "Package too large")
    with (path.open("rb") as stream, tempfile.SpooledTemporaryFile(max_size=4 * MIB) as pdf,
          tempfile.SpooledTemporaryFile(max_size=MIB) as class_file):
        encoded, manifest = read_manifest(stream)
        package_digest = container_digest(encoded)
        assets = validate_manifest(manifest)
        catalog = require_catalogue_match(manifest["program"], manifest["routine"], manifest["music"])
        template_asset = manifest.get("classTemplatesFile")
        checks_functions = manual_functions is None and any(item.get("sectionFunction") for item in manifest["music"])
        has_chapter_limits = any(song.get("sourceWithoutChapter") for song in manifest["music"])
        edits = any("scoreTimeCorrections" in song for song in manifest["music"])
        format_decisions = manifest.get("sourceFormatDecisions")
        pdf_asset = manifest["pdf"]["asset"] if checks_functions or template_asset or has_chapter_limits or edits or format_decisions else None
        for index, asset in enumerate(assets):
            mirror = pdf if asset is pdf_asset else class_file if asset is template_asset else None
            song = manifest["music"][index] if index < len(manifest["music"]) else None
            if song and song.get("sourceTimelineReview"):
                with tempfile.TemporaryDirectory(prefix="ssroutine-recording-review-") as directory:
                    audio = Path(directory) / f"recording.{asset['ext']}"
                    with audio.open("xb") as destination:
                        consume(stream, asset, destination=destination, package_digest=package_digest)
                    verify_timeline_recording(song, audio)
            else:
                consume(stream, asset, package_digest=package_digest, mirror=mirror)
        require(not stream.read(1), "Trailing data in package")
        templates, manual_formats = [], []
        if template_asset:
            class_file.seek(0)
            templates = read_class_template_document(class_file, manifest["pdf"])
        if pdf_asset is not None:
            if edits:
                pdf.seek(0)
                check_source_corrections(pdf, manifest["music"], manifest["program"], manifest["pdf"]["pageCount"])
                pdf.seek(0)
            verify_source_chapter_limits(pdf, manifest["music"], manifest.get("video"))
            pdf.seek(0)
            grit = grit_source_evidence(pdf, manifest["music"], manifest["routine"]) if manifest["program"] == "GRIT" else None
            verify_grit_duration_reviews(pdf, manifest["music"], grit)
            pdf.seek(0)
            manual_formats = check_class_template_sources(pdf, templates, source_evidence=grit, songs=manifest["music"],
                source_format_decisions=format_decisions, pdf=manifest["pdf"])
            if manifest["program"] == MUSCLE_GROWTH:
                pdf.seek(0)
                _, _, _, issues, known_layout = muscle_growth_delivery_checks(pdf, manifest["music"], manifest["routine"])
                require(not issues, "\n".join(issues))
                if not known_layout and checks_functions:
                    pdf.seek(0)
                    manual_functions = require_matching_section_functions(
                        section_function_checks(pdf, manifest["music"], program=manifest["program"]))
            elif checks_functions:
                pdf.seek(0)
                manual_functions = require_matching_section_functions(
                    section_function_checks(pdf, manifest["music"], grit, program=manifest["program"]))
    after = path.stat()
    require((before.st_ino, before.st_size, before.st_mtime_ns) ==
            (after.st_ino, after.st_size, after.st_mtime_ns), "Package changed during verification")
    return {"file": path.name, "bytes": before.st_size, "sha256": package_digest.hexdigest(),
            "manifestSHA256": hashlib.sha256(encoded).hexdigest(),
            "releaseDate": manifest.get("releaseDate"), "catalog": catalog,
            **({"projectAppearance": manifest["projectAppearance"]} if "projectAppearance" in manifest else {}),
            "music": len(manifest["music"]), "video": bool(manifest.get("video")), "pdf": bool(manifest.get("pdf")),
            "cover": bool(manifest.get("cover")), "chapters": sum("chapter" in m for m in manifest["music"]),
            "pdfOpeningPages": sum(m.get("pdfPage") is not None for m in manifest["music"]),
            "cueRows": sum(len(m.get("cues") or []) for m in manifest["music"]),
            "sectionFunctionManualReview": manual_functions or [],
            "classTemplates": len(templates),
            "classTemplateManualReview": manual_formats if templates else []}


def move_tempo_evidence(manifest):
    # Old authoring versions wrote tempo adjustments into the reader's positive lead-in field.
    # Cue times already use the recording clock. Reapplying the transformation would shift them twice.
    for song in manifest["music"]:
        if (song.get("scoreClock") or {}).get("basis") == "tempoMatchedRecording":
            require("sourceScoreClock" not in song, "Conflicting source clock declarations")
            song["sourceScoreClock"] = song.pop("scoreClock")


def extract_manifest(args):
    with args.package.open("rb") as stream:
        _, manifest = read_manifest(stream)
    move_tempo_evidence(manifest)
    validate_manifest(manifest)
    write_json(args.output, manifest)


def revise(args):
    updated = read_json(args.manifest)
    program, routine, _ = read_identity(updated)
    require((program, routine) == author_identity(program, routine), "Use canonical project and routine identifiers")
    with args.package.open("rb") as original:
        _, previous_manifest = read_manifest(original)
    require(read_identity(updated) == read_identity(previous_manifest)
            and updated.get("revisionLabel") == previous_manifest.get("revisionLabel"),
            "Revise the manifest from this exact prior edition")
    updated.update(revision_fields(args.revision, previous_manifest))
    replacement_pdf = getattr(args, "pdf", None)
    if replacement_pdf is not None:
        import pypdfium2

        replacement_pdf = checked_pdf_path(replacement_pdf)
        require(previous_manifest.get("pdf") and updated.get("pdf"),
                "原谱替换需要本版原谱与已复核的新清单。")
        with pypdfium2.PdfDocument(replacement_pdf) as document:
            require(updated["pdf"]["pageCount"] == len(document), "新原谱的物理页数与复核清单不一致。")
        require(updated["pdf"]["asset"] == identity(replacement_pdf),
                "复核清单必须绑定实际替换原谱的摘要。")
    move_tempo_evidence(updated)
    reviewed_assets = validate_manifest(updated)
    require_catalogue_match(program, routine, updated["music"])
    for song in updated["music"]:
        require(not unresolved_repeat_times(song.get("cues") or []),
                f"Finish structural repeats before submitting {song['section']}")
    require(not args.original_video or args.hevc_video, "--original-video requires --hevc-video.")
    replacing_cover = args.cover is not None or args.without_cover
    require(not (args.music_artwork and args.without_cover), "选择确认过的封面后才能统一音乐封面。")
    if replacing_cover:
        if args.cover is not None:
            updated["cover"] = cover_asset(args.cover)
            require(not prominent_qr(args.cover.read_bytes()), "封面主体包含二维码，须更换为经确认的同版图。")
        else:
            updated.pop("cover", None)
    if args.class_templates:
        with args.class_templates.open("rb") as document:
            read_class_template_document(document, updated.get("pdf"))
        updated["classTemplatesFile"] = identity(args.class_templates)
    args.output_dir.mkdir(parents=True, exist_ok=True)
    name = package_stem(updated) + ".ssroutine"
    output = args.output_dir / name
    require(not output.exists(), f"Package already exists: {name}")
    with args.package.open("rb") as source, tempfile.TemporaryDirectory(
            dir=args.output_dir, prefix=".ssroutine-revision-") as directory:
        _, old = read_manifest(source)
        require((program, routine) == (old["program"], old["routine"]) and updated["revision"] > old["revision"],
                "A revision must retain the package identity and increase its version")
        move_tempo_evidence(old)
        old_assets = validate_manifest(old)
        comparison_assets = list(reviewed_assets)
        if replacement_pdf is not None:
            pdf_index = len(old["music"]) + bool(old.get("video"))
            require(comparison_assets[pdf_index] == updated["pdf"]["asset"], "新原谱载荷位置不正确。")
            comparison_assets[pdf_index] = old["pdf"]["asset"]
        require(old_assets == comparison_assets, "Changing media requires building a new package from source")
        scratch = Path(directory)
        audio_replacements = []
        if args.music_artwork:
            artwork = args.cover
            if artwork is None and (original := old.get("cover")):
                artwork = scratch / f"cover.{original['ext']}"
                first = source.tell()
                cover_index = len(old["music"]) + bool(old.get("video")) + bool(old.get("pdf"))
                source.seek(sum(asset["bytes"] for asset in old_assets[:cover_index]), 1)
                with artwork.open("xb") as destination:
                    consume(source, original, destination=destination)
                source.seek(first)
            require(artwork is not None and not prominent_qr(artwork.read_bytes()),
                    "请指定确认过的无广告封面。")
            for index, asset in enumerate(old_assets[:len(old["music"])]):
                path = scratch / f"audio-{index}.{asset['ext']}"
                with path.open("xb") as destination:
                    consume(source, asset, destination=destination)
                replacement = music_with_cover(path, scratch / f"updated-{index}.{asset['ext']}", artwork)
                audio_replacements.append(replacement)
                updated["music"][index]["asset"] = identity(replacement)
        if args.hevc_video:
            require(old.get("video"), "找不到可替换的源视频。")
            original = old["video"]["asset"]
            if args.original_video:
                original_video = same_source(str(args.original_video), original)
            else:
                original_video = scratch / f"original.{original['ext']}"
                first = source.tell()
                if not audio_replacements:
                    source.seek(sum(asset["bytes"] for asset in old_assets[:len(old["music"])]), 1)
                with original_video.open("xb") as destination:
                    consume(source, original, destination=destination)
                source.seek(first)
            verified = verify_video_conversion(original_video, args.hevc_video, None, "hevc")
            compression_gain(video_info(original_video), verified)
            scores = video_quality_samples(original_video, args.hevc_video, verified["duration"],
                                           verified["width"], verified["height"])
            require(min(scores) >= 0.96, "替换的 H.265 未通过对比画质抽检。")
            updated["video"] = {"asset": identity(args.hevc_video), "duration": round(verified["duration"], 6)}
        assets = validate_manifest(updated)
        encoded = json.dumps(updated, ensure_ascii=False, allow_nan=False, separators=(",", ":")).encode()
        require(0 < len(encoded) <= MAX_MANIFEST and
                12 + len(encoded) + sum(asset["bytes"] for asset in assets) <= MAX_PACKAGE,
                "Package exceeds the format size limit")
        temporary = Path(directory) / name
        with temporary.open("xb") as stream:
            os.chmod(temporary, 0o600)
            stream.write(MAGIC + struct.pack(">I", len(encoded)) + encoded)
            music_count = len(old["music"])
            if audio_replacements:
                for song, path in zip(updated["music"], audio_replacements, strict=True):
                    with path.open("rb") as media:
                        consume(media, song["asset"], destination=stream)
                        require(not media.read(1), "Restaged music changed while packing")
            else:
                for asset in old_assets[:music_count]:
                    consume(source, asset, destination=stream)
            if original := old.get("video"):
                consume(source, original["asset"], destination=None if args.hevc_video else stream)
                if args.hevc_video:
                    with args.hevc_video.open("rb") as video:
                        consume(video, updated["video"]["asset"], destination=stream)
                        require(not video.read(1), "Replacement video changed while packing")
            if original := old.get("pdf"):
                consume(source, original["asset"], destination=None if replacement_pdf is not None else stream)
                if replacement_pdf is not None:
                    with replacement_pdf.open("rb") as score:
                        consume(score, updated["pdf"]["asset"], destination=stream)
                        require(not score.read(1), "Replacement PDF changed while packing")
            if original_cover := old.get("cover"):
                consume(source, original_cover, destination=None if replacing_cover else stream)
            if args.cover is not None:
                with args.cover.open("rb") as artwork:
                    consume(artwork, updated["cover"], destination=stream)
                    require(not artwork.read(1), "Cover changed while packing")
            if original_template := old.get("classTemplatesFile"):
                consume(source, original_template, destination=None if args.class_templates else stream)
            if args.class_templates:
                with args.class_templates.open("rb") as document:
                    consume(document, updated["classTemplatesFile"], destination=stream)
                    require(not document.read(1), "Class template file changed while packing")
            require(not source.read(1), "Trailing data in the source package")
            stream.flush()
            os.fsync(stream.fileno())
        receipt = verify(temporary)
        os.link(temporary, output)
    print(json.dumps(receipt, ensure_ascii=False, indent=2))


def doctor():
    from app_catalog import load_catalogue
    import numpy
    import pdfplumber

    for name in ("ffmpeg", "ffprobe"):
        require(shutil.which(name), f"Install {name} and add it to the agent terminal's PATH")
    alignment_module()
    root = Path(__file__).resolve().parents[1]
    fingerprints = hashlib.sha256()
    files = [root / "SKILL.md", root / "requirements.txt", *root.glob("scripts/*.py"),
             *root.glob("references/*.md")]
    for path in sorted(files):
        fingerprints.update(path.relative_to(root).as_posix().encode("utf-8") + b"\0")
        fingerprints.update(hashlib.sha256(path.read_bytes()).digest())
    available, issues = {}, {}
    for program in sorted(NATIVE_PROGRAMS):
        if not catalogue_path(program).is_file():
            continue
        try:
            digest, releases, build = load_catalogue(program)
            available[program] = {"snapshotBuild": build, "releases": len(releases), "sha256": digest}
        except (ValueError, OSError) as error:
            issues[program] = str(error)
    print(json.dumps({"version": VERSION, "implementationSHA256": fingerprints.hexdigest(),
                      "localCatalogs": list(available), "catalogDetails": available, "catalogIssues": issues,
                      "python": sys.version.split()[0], "numpy": numpy.__version__,
                      "pdfplumber": pdfplumber.__version__,
                      "ocr": bool(shutil.which("tesseract")), "ocrLanguages": ocr_languages(),
                      "screenSubtitleOCR": bool(shutil.which("tesseract"))}))


def add_media_options(command):
    command.add_argument("--keep-music", action="store_true", help=argparse.SUPPRESS)
    command.add_argument("--lufs", action=RejectAudioEdit, help=argparse.SUPPRESS)
    command.add_argument("--repair-music-peaks", nargs=0, action=RejectAudioEdit, help=argparse.SUPPRESS)
    command.add_argument("--balance-video", nargs=0, action=RejectAudioEdit, help=argparse.SUPPRESS)
    command.add_argument("--video-quality", choices=("efficient", "original", "ipad", "compact"), default="efficient")
    command.add_argument("--video-max-height", type=int, help="Override the selected preset's height limit")
    command.add_argument("--video-bitrate-kbps", type=int, help="Override the selected preset's video bitrate")
    command.add_argument("--video-codec", choices=("hevc", "h264"), help="Require this codec when encoding (default: HEVC)")


def add_delivery_location(command):
    location = command.add_mutually_exclusive_group(required=True)
    location.add_argument("--workspace", type=Path, help="Current project's workspace; deliver under its 交付 folder")
    location.add_argument("--output-dir", type=Path, help="Delivery folder explicitly chosen for this batch")


def physical_pages(value):
    pages = set()
    for item in value.split(","):
        match = re.fullmatch(r"(\d{1,4})(?:-(\d{1,4}))?", item.strip())
        if not match:
            raise argparse.ArgumentTypeError("Use physical PDF pages such as 4,6-18")
        first, last = int(match[1]), int(match[2] or match[1])
        if not 1 <= first <= last <= 2000:
            raise argparse.ArgumentTypeError("Physical PDF pages must be in 1–2000")
        pages.update(range(first, last + 1))
    return sorted(pages)


def inspect_score(args):
    source = checked_pdf_path(args.score)
    if getattr(args, "overview", False):
        index = export_score_overview(source, args.output_dir)
    else:
        index = export_score_pages(source, args.pages, args.output_dir)
    print(json.dumps({"index": str(index.resolve()), "pages": args.pages or read_json(index)["pageCount"]},
                     ensure_ascii=False))


def app_check(args):
    from app_readiness import inspect_input
    try:
        result = inspect_input(args.input, payloads=args.payloads)
    except (ValueError, TypeError, KeyError, AttributeError, IndexError, OSError) as error:
        result = {"appImportVerified": False, "blockers": [str(error)]}
    if args.output:
        require(not args.output.exists() and not args.output.is_symlink(), "Choose a new report path.")
        write_json(args.output, result)
    print(json.dumps(result, ensure_ascii=False, indent=2))
    if result["blockers"]:
        raise SystemExit(2)


def review_problems(review, *, source_limited=False):
    plan = review["plan"]
    pdf, video = bool(plan.get("pdf")), bool(plan.get("video"))
    problems = []
    if pending := pending_source_choices(plan):
        problems.append("仍有可能影响课程完整性的素材未核实："
                        + "、".join(Path(path).name for path in pending)
                        + "。对照目录和录音补入清单，或在 sourceDecisions 说明实际取舍依据。")
    if not source_limited:
        if not pdf:
            problems.append("未选原谱。若原始资料确实没有，请先确认课程的交付范围。")
        if not video:
            problems.append("未选视频。若原始资料确实没有，请先确认课程的交付范围。")
    for song, record in zip(plan["music"], review["tracks"], strict=True):
        section = song["section"] if song["variant"] == "standard" else f"{song['section']} ({song['variant']})"
        source_limit = record.get("sourceWithoutChapter") or {}
        supplement = record.get("supplementary") is True or source_limit.get("reason") == "supplementaryOutro"
        chapter = record.get("chapter") or {}
        chapter_review = {**record, "cues": (record.get("cues") or {}).get("rows")}
        declared_clock = has_declared_chapter_clock(chapter)
        if video and chapter.get("approved") is True and declared_clock:
            try:
                validate_chapter_clock(chapter, record["duration"])
            except ValueError as error:
                problems.append(f"{section} · {error}")
        video_clock = chapter.get("approved") is True and (chapter.get("evidence") == "audioMatched"
            or declared_clock
            or confirmed_visual_clock(chapter, record.get("visualClockSightings"), record["duration"])
            or valid_source_chapter_review(chapter_review, video))
        if video and not supplement and not source_limit and not audio_only_score_variant(song, record) and not video_clock:
            problems.append(f"{section} · 教学视频的曲内时钟未核实。")
        if pdf and (record.get("sectionFunction") or {}).get("approved") is not True:
            problems.append(f"{section} · 尚未核实小节功能。")
        cues = record.get("cues") or {}
        if pdf and not (song.get("pdfPage") or record.get("pdfOpeningPage") or cues.get("rows")):
            problems.append(f"{section} · 尚未指定原谱入口。")
        has_clock_evidence = cues.get("rows") or record.get("intervalReview")
        untimed_review = reviewed_untimed({**record, "cues": cues.get("rows"),
                                           "pdfPage": song.get("pdfPage") or record.get("pdfOpeningPage")})
        if (pdf and not supplement and (has_clock_evidence or not source_limited)
                and not untimed_review and (not cues.get("rows") or cues.get("approved") is not True)):
            problems.append(f"{section} · 补齐并核实动作时间线。")
        elif proposal := record.get("intervalReview"):
            clock = record.get("intervalClock") or {}
            anchor = clock.get("anchorSeconds")
            positions = set()
            if type(anchor) in (int, float) and math.isfinite(anchor):
                for observation in clock.get("observations", ()):
                    music_second = observation.get("musicSecond")
                    score_second = observation.get("scoreSecond")
                    if (type(music_second) in (int, float) and type(score_second) in (int, float)
                            and 0 <= music_second < record["duration"]
                            and abs(music_second - anchor - score_second) <= 1.25):
                        positions.add(min(2, int(music_second / record["duration"] * 3)))
            if positions != {0, 1, 2}:
                problems.append(f"{section} · 核实开头、中段、尾段的原谱与曲内时钟，再确认分段时间。")
            else:
                status, reason = validate_interval_review(proposal, cues.get("rows") or [],
                                                          observed_anchor_seconds=anchor)
                if status != "matched":
                    problems.append(f"{section} · {reason}")
    decided_formats = {item["key"] for item in review.get("sourceFormatDecisions", ())}
    for template in review.get("classTemplates", ()):
        if template.get("approved") is True:
            decided_formats.add(template["key"])
            decided_formats.update((template.get("sourceFormatReview") or {}).get("candidateKeys", ()))
    for template in review.get("classTemplates", ()):
        if template.get("approved") is not True and template["key"] not in decided_formats:
            problems.append(f"{template['name']} · 核实原谱顺序及实际录音后再确认课型。")
    return list(dict.fromkeys(problems))


def check_review(args):
    from app_readiness import readiness
    review = read_json(args.review)
    blockers = review_problems(review, source_limited=args.source_limited)
    content = None
    if not blockers:
        try:
            content = inspect_review_sources(review, for_delivery=True, source_limited=args.source_limited)
        except ValueError as error:
            blockers.extend(str(error).splitlines())
    if not blockers and getattr(args, "measure_video", False) and review["plan"].get("video"):
        video = same_source(review["plan"]["video"], review["video"]["source"])
        songs, paths = [], []
        for song, record in zip(review["plan"]["music"], review["tracks"], strict=True):
            chapter = record.get("chapter") or {}
            if chapter.get("approved") is not True:
                continue
            cues = record.get("cues") or {}
            candidate = {**song, "duration": record["duration"], "chapter": chapter,
                         "cues": cues.get("rows") if cues.get("approved") is True else None}
            if (chapter.get("evidence") == "audioMatched" or has_declared_chapter_clock(chapter)
                    or has_visual_action_chapter(candidate)):
                paths.append(same_source(song["file"], record["source"]))
                songs.append(candidate)
        blockers.extend(chapter_preflight(songs, paths, video, review["video"]["duration"]))
    result = {"readyToBuild": not blockers, "blockers": blockers}
    if content:
        simulation = readiness({**review["plan"], "music": content.songs}, content.templates, stage="reviewed")
        result.update(catalog=simulation["catalog"]["status"], observations=simulation["observations"])
    print(json.dumps(result, ensure_ascii=False, indent=2))
    if blockers:
        raise SystemExit(2)


def finish(args):
    from batch_submission import (ITEM_ERRORS, delivery_batch_id, package_header, record_block, submit,
                                  subtitle_observations)

    started = perf_counter()
    existing = list(getattr(args, "include_package", None) or [])
    require(1 <= len(args.reviews) + len(existing) <= 256, "Select between 1 and 256 routines")
    require(getattr(args, "screen_subtitles", None) is None or len(args.reviews) + len(existing) == 1,
            "An explicit subtitle observation applies to one inspected package")
    subtitle_observations(args)
    args.batch_id = delivery_batch_id(args)
    keep_going = bool(getattr(args, "keep_going", False))
    source_limited = bool(getattr(args, "source_limited", False))
    blocked, reviewed, included = [], [], []
    for path in existing:
        try:
            included.append((path, package_header(path)[0]))
        except ITEM_ERRORS as error:
            record_block(blocked, path, "检查复用资源包", error, keep_going)
    for path in args.reviews:
        try:
            review = read_json(path)
            blockers = review_problems(review, source_limited=source_limited)
            require(not blockers, "\n".join(blockers))
            content = inspect_review_sources(review, for_delivery=True, source_limited=source_limited)
        except ITEM_ERRORS as error:
            record_block(blocked, path, "编码前核对", error, keep_going)
            continue
        program, routine, revision = content.identity
        reviewed.append((path, review, content, package_stem(review["plan"]) + ".ssroutine"))
    names = Counter([name for _, name in included] + [name for _, _, _, name in reviewed])
    for path, name in included + [(path, name) for path, _, _, name in reviewed]:
        if names[name] > 1:
            record_block(blocked, path, "检查批次", ValueError(f"同一项目、套路和修订重复：{name}"), keep_going)
    existing = [path for path, name in included if names[name] == 1]
    reviewed = [item for item in reviewed if names[item[3]] == 1]
    require(reviewed or existing, "没有完成预检的套路，尚未开始编码。")
    work = Path(tempfile.mkdtemp(prefix="ssroutine-production-"))
    outputs = []
    try:
        for path, review, content, _ in reviewed:
            options = argparse.Namespace(**vars(args))
            options.review = path
            options.output_dir = work
            try:
                outputs.append(package(options, review=review, content=content))
            except ITEM_ERRORS as error:
                record_block(blocked, path, "制作", error, keep_going)
        require(outputs or existing, "本轮没有可质检的资源包。")
        args.packages = existing + outputs
        submit(args, blocked=blocked)
    except BaseException:
        if outputs:
            print(f"已完成的资源包保存在 {work}；可检查后用 submit 继续交付。", file=sys.stderr)
        else:
            work.rmdir()
        raise
    if blocked and outputs:
        print(f"本轮构建副本仍保存在 {work}。补齐后可加入同一份新的批次指纹。", file=sys.stderr)
    else:
        shutil.rmtree(work)
    print(f"制作与质检合计 {perf_counter() - started:.1f}s", file=sys.stderr)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--version", action="version", version=VERSION)
    commands = parser.add_subparsers(dest="command", required=True)
    commands.add_parser("doctor")
    p = commands.add_parser("app-check", help="Read-only import, class placement and action target diagnostics")
    p.add_argument("input", type=Path, help="Plan, review, manifest, .ssroutine or .ssroutinesigned")
    p.add_argument("--output", type=Path, help="Optional new private JSON report")
    p.add_argument("--payloads", action="store_true", help="Stream and verify asset hashes independently of identity")
    p = commands.add_parser("study", help="Compare one recording's score, waveform, actions and video frames locally")
    p.add_argument("review", type=Path)
    p.add_argument("--track", type=int, required=True, help="Recording position in review, starting at 1")
    p.add_argument("--pages", type=physical_pages, help="Override the proposed physical pages for inspection only")
    p.add_argument("--frames", action="store_true", help="Extract early, middle and late chapter observations")
    p.add_argument("--find-clock", action="store_true", help="Compare bands around an approximate chapter without editing it")
    p.add_argument("--audio-stream", type=int, default=0, help="Video audio track for --find-clock, starting at 0")
    p.add_argument("--output-dir", type=Path, required=True, help="A new private evidence directory")
    p = commands.add_parser("plan")
    p.add_argument("source", type=Path)
    p.add_argument("--program", required=True)
    p.add_argument("--routine", required=True)
    p.add_argument("--revision", help="Dated edition such as 261203a, or a legacy positive integer")
    p.add_argument("--previous-package", type=Path, help="Continue this routine's edition letters across dates")
    p.add_argument("--workspace", type=Path, help="Look up the routine's previous edition in this project's 交付 folder")
    p.add_argument("--project-name")
    p.add_argument("--routine-name")
    credit = p.add_mutually_exclusive_group()
    credit.add_argument("--credit", type=public_credit, help="Confirmed public creator name")
    credit.add_argument("--no-credit", dest="credit", action="store_const", const="")
    p.add_argument("--release-date", help="A confirmed release date or quarter, such as 2024Q3")
    p.add_argument("--video-note", help="Known reason for intentionally missing or unlocated video")
    p.add_argument("--timeline-note", help="Known reason for an omitted action timeline")
    p.add_argument("--score-pdf", type=Path, help="Selected original choreography PDF from this source folder")
    p.add_argument("--cue-pages", type=physical_pages, help="Physical PDF pages for action analysis, for example 6-34")
    p.add_argument("--class-format-pages", type=physical_pages, help="Physical pages for class formats, for example 4,6-7")
    cover = p.add_mutually_exclusive_group()
    cover.add_argument("--cover", type=Path, help="A JPEG or PNG confirmed by the creator")
    cover.add_argument("--without-cover", action="store_true")
    p.add_argument("--output", required=True, type=Path)
    p = commands.add_parser("confirm-plan", help="Record approved display names, appearance, attribution and artwork")
    p.add_argument("input", type=Path)
    p.add_argument("--project-name", required=True)
    p.add_argument("--routine-name", required=True)
    p.add_argument("--project-icon", choices=sorted(PROJECT_ICONS), help="Reviewed SSplayer icon for a new project")
    p.add_argument("--project-color", help="Reviewed project color as six hexadecimal digits without #")
    p.add_argument("--without-project-appearance", action="store_true", help="Clear any proposed icon and color")
    credit = p.add_mutually_exclusive_group()
    credit.add_argument("--credit", type=public_credit, help="Use this public creator name for this package")
    credit.add_argument("--no-credit", dest="credit", action="store_const", const="")
    p.add_argument("--remember-credit", action="store_true", help="Save this attribution choice as the local default")
    cover = p.add_mutually_exclusive_group()
    cover.add_argument("--cover", type=Path)
    cover.add_argument("--without-cover", action="store_true")
    p.add_argument("--output", required=True, type=Path)
    p = commands.add_parser("text-cover", help="Preview a square cover using the course and routine names")
    p.add_argument("input", type=Path, help="Routine plan with the proposed display names")
    p.add_argument("--project-name", help="Course name for the preview")
    p.add_argument("--routine-name", help="Routine name for the preview")
    p.add_argument("--font", type=Path, help="Font file when the system font lacks the needed characters")
    p.add_argument("--output", required=True, type=Path)
    p = commands.add_parser("attribution", help="Show or reset the local default attribution choice")
    p.add_argument("--reset", action="store_true")
    p = commands.add_parser("select-cover", help="Record the creator's artwork selection in a plan or review")
    p.add_argument("input", type=Path)
    choice = p.add_mutually_exclusive_group(required=True)
    choice.add_argument("--cover", type=Path, help="The confirmed artwork file")
    choice.add_argument("--without-cover", action="store_true", help="The creator chose to omit artwork")
    p.add_argument("--output", required=True, type=Path)
    p = commands.add_parser("analyze")
    p.add_argument("plan", type=Path)
    p.add_argument("--output", required=True, type=Path)
    p.add_argument("--ocr", action="store_true", help="Compatibility flag; sparse scanned pages are detected automatically")
    p.add_argument("--skip-alignment", action="store_true")
    p = commands.add_parser("inspect-score", help="Render selected original score pages and positioned text for review")
    p.add_argument("score", type=Path)
    scope = p.add_mutually_exclusive_group(required=True)
    scope.add_argument("--pages", type=physical_pages, help="Physical PDF pages such as 4,6-8")
    scope.add_argument("--overview", action="store_true", help="Numbered contact sheets of every physical page")
    p.add_argument("--output-dir", type=Path, required=True, help="New local folder for the page images and text")
    p = commands.add_parser("cover-study", help="Compare compatible artwork at useful display sizes and actual byte costs")
    p.add_argument("cover", type=Path)
    p.add_argument("--output-dir", type=Path, required=True)
    p.add_argument("--edge", type=int, action="append", help="Maximum edge of a candidate; repeat for useful display sizes")
    p.add_argument("--copies", type=int, default=1, help="Number of planned artwork copies including the routine cover")
    p = commands.add_parser("pdf-study", help="Compare actual page renders, readable text and bytes after score processing")
    p.add_argument("original", type=Path)
    p.add_argument("candidate", type=Path)
    p.add_argument("--output-dir", type=Path, required=True)
    p.add_argument("--pages", type=physical_pages, help="Compare selected physical pages; defaults to the full PDF")
    from video_study import candidate as compression_candidate
    p = commands.add_parser("video-study", help="Compare actual picture samples and average bitrate before compression")
    p.add_argument("video", type=Path)
    p.add_argument("--output-dir", type=Path, required=True, help="New local folder for comparison images and short clips")
    p.add_argument("--candidate", type=compression_candidate, action="append", help="HEIGHT:AVERAGE_VIDEO_KBPS, repeat for candidates")
    p.add_argument("--codec", choices=("hevc", "h264"), default="hevc")
    p = commands.add_parser("build")
    p.add_argument("review", type=Path)
    p.add_argument("--output-dir", required=True, type=Path)
    add_media_options(p)
    p.add_argument("--reuse-video", type=Path,
                   help="Reuse an existing video encode after checking it against the reviewed original")
    p = commands.add_parser("finish", help="Build reviewed routines and seal one verified submission in a single run")
    p.add_argument("reviews", type=Path, nargs="+")
    add_delivery_location(p)
    p.add_argument("--batch-id")
    p.add_argument("--font", type=Path, help="CJK font for the visual QA cards")
    p.add_argument("--qa-dir", type=Path, help="Keep local offline QA evidence outside the contribution batch")
    p.add_argument("--source-limited", action="store_true",
                   help="Deliver a creator-confirmed limited scope when original materials are genuinely absent")
    p.add_argument("--screen-subtitles", choices=("present", "absent"),
                   help="Visual judgment after examining the frames of the output video")
    p.add_argument("--subtitle-observations", type=Path, help="Per-package subtitle observations bound to SHA-256")
    p.add_argument("--keep-going", action="store_true", help="Deliver verified routines and report individual blockers")
    p.add_argument("--include-package", type=Path, action="append",
                   help="Reuse a previously built package in this new batch; repeat for multiple packages")
    add_media_options(p)
    p = commands.add_parser("check-review", help="List unfinished source checks before encoding")
    p.add_argument("review", type=Path)
    p.add_argument("--source-limited", action="store_true")
    p.add_argument("--measure-video", action="store_true",
                   help="Remeasure approved video chapters against the selected source files")
    p = commands.add_parser("verify")
    p.add_argument("package", type=Path)
    p = commands.add_parser("manifest", help="Extract a private editable copy of a package manifest")
    p.add_argument("package", type=Path)
    p.add_argument("--output", required=True, type=Path)
    p = commands.add_parser("revise", help="Create a higher version using the verified original media bytes")
    p.add_argument("package", type=Path)
    p.add_argument("manifest", type=Path)
    p.add_argument("--revision", help="Defaults to today's date and the next letter of the prior package")
    p.add_argument("--output-dir", required=True, type=Path)
    cover_options = p.add_mutually_exclusive_group()
    cover_options.add_argument("--cover", type=Path, help="Use an explicitly approved replacement cover")
    cover_options.add_argument("--without-cover", action="store_true", help="Remove the previous cover")
    p.add_argument("--class-templates", type=Path, help="Reviewed class-templates.json file to add or replace")
    p.add_argument("--music-artwork", action="store_true", help="Apply the confirmed cover to every supported music file")
    p.add_argument("--pdf", type=Path, help="Install a reviewed replacement score described by the supplied manifest")
    p.add_argument("--hevc-video", type=Path, help="Verify and install a losslessly timed H.265 conversion of the packaged video")
    p.add_argument("--original-video", type=Path, help="Exact original video, to reuse if it is already staged")
    for option in ("--rebalance", "--reduce-peak", "--lufs"):
        p.add_argument(option, action=RejectAudioEdit, help=argparse.SUPPRESS)
    p = commands.add_parser("submit", help="Create a contribution batch with unsigned packages and reviewed fingerprints")
    p.add_argument("--allow-non-hevc", action="store_true", help="Only for a creator-confirmed alternate codec")
    p.add_argument("packages", type=Path, nargs="+")
    add_delivery_location(p)
    p.add_argument("--batch-id")
    p.add_argument("--font", type=Path, help="CJK font for the visual QA cards")
    p.add_argument("--qa-dir", type=Path, help="Keep local offline QA evidence outside the contribution batch")
    p.add_argument("--source-limited", action="store_true",
                   help="Deliver a creator-confirmed limited scope when original materials are genuinely absent")
    p.add_argument("--screen-subtitles", choices=("present", "absent"),
                   help="Visual judgment after examining the samples of a single exact package")
    p.add_argument("--subtitle-observations", type=Path, help="Per-package subtitle observations bound to SHA-256")
    p.add_argument("--keep-going", action="store_true", help="Deliver verified packages and report individual blockers")
    p.add_argument("--keep-music", action="store_true", help=argparse.SUPPRESS)
    p.add_argument("--target-lufs", action=RejectAudioEdit, help=argparse.SUPPRESS)
    args = parser.parse_args()
    try:
        if args.command in {"finish", "submit"} and args.workspace is not None:
            workspace = args.workspace.expanduser().resolve(strict=True)
            require(workspace.is_dir(), "Choose the current project's workspace folder")
            args.output_dir = workspace / "交付"
            require(not args.output_dir.is_symlink(), "The workspace delivery folder points elsewhere. Confirm the destination explicitly.")
        if args.command == "doctor":
            doctor()
        elif args.command == "verify":
            print(json.dumps(verify(args.package), ensure_ascii=False, indent=2))
        elif args.command == "study":
            from score_study import study
            study(args)
        elif args.command == "video-study":
            from video_study import study as study_video
            study_video(args)
        elif args.command == "cover-study":
            from cover_artwork import study_cover
            study_cover(args)
        elif args.command == "pdf-study":
            from score_evidence import compare_score_pdfs
            compare_score_pdfs(args.original, args.candidate, args.output_dir, args.pages)
        elif args.command == "submit":
            from batch_submission import submit
            submit(args)
        else:
            {"plan": plan, "confirm-plan": confirm_plan, "text-cover": text_cover, "attribution": attribution,
             "select-cover": select_cover, "analyze": analyze, "inspect-score": inspect_score, "build": package,
             "app-check": app_check,
             "manifest": extract_manifest, "revise": revise, "finish": finish, "check-review": check_review}[args.command](args)
    except (ValueError, KeyError, TypeError, OSError, ImportError, subprocess.SubprocessError) as error:
        parser.exit(1, f"{error}\n")


if __name__ == "__main__":
    main()
