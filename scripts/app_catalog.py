"""Compare local native recordings with the target SSplayer catalogue."""

from collections import Counter
from functools import lru_cache
from hashlib import sha256
import json
import os
from pathlib import Path
import unicodedata


NAMES = {"BP": "bodypump", "BC": "bodycombat", "BJ": "bodyjam", "RPM": "rpm"}
NATIVE_PROGRAMS = frozenset(NAMES)
ALTERNATES = {"bonus", "alternative", "combo45Bonus", "combo45Alternative"}


def config_directory():
    if directory := os.environ.get("SSPLAYER_CREATOR_CONFIG_DIR"):
        return Path(directory).expanduser()
    return Path(os.environ.get("XDG_CONFIG_HOME") or Path.home() / ".config") / "ssplayer_package_creator"


def catalogue_path(program):
    folder = os.environ.get("SSPLAYER_CATALOG_DIR")
    directory = Path(folder).expanduser() if folder else config_directory() / "catalog"
    return directory / f"{NAMES[program]}-catalog-v2.json"


@lru_cache(maxsize=8)
def _load(path, mtime_ns, size, inode, program):
    # Key by file identity as a batch may switch to another App build.
    if size > 32 * 1024 * 1024:
        raise ValueError(f"{path.name} 超出曲库文件的读取范围。")
    document = json.loads(path.read_bytes())
    if document.get("schemaVersion") != 2 or document.get("programID") != NAMES[program]:
        raise ValueError(f"{path.name} 的项目或曲库格式不匹配。")
    declared = document.pop("hash")
    encoded = json.dumps(document, sort_keys=True, ensure_ascii=False, separators=(",", ":"), allow_nan=False)
    if sha256(encoded.encode()).hexdigest() != declared.lower():
        raise ValueError(f"{path.name} 曲库摘要不符，请核对目标 App 的原始曲库。")
    releases = {}
    for item in document["releases"]:
        key = item["releaseKey"]
        number = key["releaseID"]
        if number in releases or key["programID"] != NAMES[program]:
            raise ValueError(f"{path.name} 套路身份冲突。")
        releases[number] = item["tracks"]
    return declared, releases, document.get("snapshotBuild")


def load_catalogue(program):
    path = catalogue_path(program)
    try:
        info = path.stat()
    except FileNotFoundError:
        if os.environ.get("SSPLAYER_CATALOG_DIR"):
            raise ValueError(f"指定的目标曲库缺少 {path.name}。") from None
        return None, {}, None
    try:
        return _load(path, info.st_mtime_ns, info.st_size, info.st_ino, program)
    except (KeyError, TypeError, AttributeError) as error:
        raise ValueError(f"{path.name} 曲库结构无法读取。") from error


def canonical_release(program, routine):
    for prefix in (NAMES[program].upper(), program):
        number = routine.removeprefix(prefix)
        if number.isdigit() and int(number) > 0:
            return str(int(number))
    return routine.lower()


def same_section(program, song, track):
    section = song["section"]
    segments = track["segmentCodes"]
    return (section == track["sectionCode"] or section in segments
            or (program == "RPM" and section == "T9" and song["variant"] == "outro"
                and track["sectionCode"] == "OUTRO" and "9" in segments))


def title_key(text):
    return "".join(c for c in unicodedata.normalize("NFKC", text).casefold() if c.isalnum())


def title_matches(song, track):
    key = title_key(song.get("title") or "")
    names = [track["canonicalTitle"], *track.get("titleAliases", ())]
    return bool(key) and any(title_key(name) == key for name in names)


def candidates_for_review(tracks):
    return [{"section": t["sectionCode"], "variant": t["variantType"], "catalogTrackID": t["catalogTrackID"],
             "title": t["canonicalTitle"], "role": t["sectionRole"]} for t in tracks]


def custom_conflicts(songs):
    seen_slots, seen_audio = set(), set()
    problems = []
    for song in songs:
        slot = song["section"], song["variant"]
        digest = (song.get("asset") or {}).get("sha256")
        if slot in seen_slots:
            problems.append(f"{slot[0]} {slot[1]} · 自建项目同一位置有多条录音。")
        if digest and digest in seen_audio:
            problems.append(f"{slot[0]} · 自建项目有重复音频，请核对实际文件。")
        seen_slots.add(slot)
        if digest:
            seen_audio.add(digest)
    return problems


def catalog_check(program, routine, songs):
    """Mirror Manifest.assignments. Titles are evidence for the reviewer only."""
    program = next((code for code, name in NAMES.items() if name == program.lower()), program)
    result = {"status": "custom", "blockers": [], "observations": [], "matches": []}
    if program not in NATIVE_PROGRAMS:
        result["blockers"] = custom_conflicts(songs)
        return result
    edition = canonical_release(program, routine)
    digest, releases, build = load_catalogue(program)
    result.update(status="matched" if digest else "unverified", catalogHash=digest, snapshotBuild=build)
    if digest and not build:
        result["observations"].append("本次按所给曲库检查。若目标 App 含运行时增补，请用生效快照复核。")
    release = releases.get(edition)
    if digest and release is None:
        # The normal import destination for an unlisted release is a custom project.
        result["status"] = "customFallback"
        result["observations"].append(f"{program} {routine} · 目标曲库未收录，本期按自建项目检查。核对项目和期号。")
        result["blockers"] = custom_conflicts(songs)
        return result
    if not digest:
        result["observations"].append(f"{program} · 未提供目标曲库，尚未验证原生匹配。可指定 SSPLAYER_CATALOG_DIR。")
    used = {}
    counts = Counter((s["section"], s["variant"]) for s in songs)
    for position, song in enumerate(songs, start=1):
        label = f"#{position} {song['section']} {song['variant']} {song.get('title') or ''}".strip()
        declared = song.get("catalogTrackID")
        entry = {"position": position}
        result["matches"].append(entry)
        if release is not None:
            section = [t for t in release if same_section(program, song, t)]
            same_variant = [t for t in section if t["variantType"] == song["variant"]]
            valid = [t for t in same_variant if declared is None or t["catalogTrackID"] == declared]
            if len(valid) != 1:
                choices = section + [t for t in release if t not in section and title_matches(song, t)]
                entry["candidates"] = candidates_for_review(choices)
                result["blockers"].append(f"{label} · 原生目录命中 {len(valid)} 项。对照同节候选、曲名与动作页，"
                                          "核实 variant 和 catalogTrackID 后重试。")
                continue
            chosen = valid[0]
            declared = chosen["catalogTrackID"]
            entry.update(catalogTrackID=declared, section=chosen["sectionCode"])
            if len(same_variant) > 1:
                entry["candidates"] = candidates_for_review(same_variant)
            if song.get("title") and not title_matches(song, chosen):
                alternatives = [t for t in release if title_matches(song, t)]
                if alternatives or len(same_variant) > 1:
                    entry["titleCandidates"] = candidates_for_review(alternatives)
                    result["observations"].append(f"{label} · 所选目录曲名为《{chosen['canonicalTitle']}》。核对是否同曲剪辑或选错录音。")
        elif not digest and counts[song["section"], song["variant"]] > 1 and not declared:
            result["blockers"].append(f"{label} · 同一原生位置有多条录音，逐首确认 catalogTrackID。")
        if declared:
            if declared in used:
                result["blockers"].append(f"{label} · 与第 {used[declared]} 首重复绑定 {declared}。")
            used[declared] = position
    if result["blockers"]:
        result["status"] = "conflict"
    return result


def require_catalogue_match(program, routine, songs):
    report = catalog_check(program, routine, songs)
    if report["blockers"]:
        raise ValueError("\n".join(report["blockers"]))
    return report


def verified_collision(program, song):
    """Recognize already published native slots that need a separate printed label."""
    if program not in NATIVE_PROGRAMS or not song.get("catalogTrackID"):
        return False
    identifier = song["catalogTrackID"]
    parts = identifier.split(":")
    if len(parts) < 2:
        return False
    _, releases, _ = load_catalogue(program)
    candidates = [track for track in releases.get(parts[1], ())
                  if same_section(program, song, track) and track["variantType"] == song["variant"]]
    named = [track for track in candidates if title_matches(song, track)]
    return len(candidates) > 1 and len(named) == 1 and named[0]["catalogTrackID"] == identifier
