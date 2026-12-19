"""Describe how one routine would be read on a fresh library. Never certify an actual import."""

from hashlib import sha256
from io import BytesIO

from app_catalog import ALTERNATES, catalog_check
from custom_classes import custom_formats
from qa_phone import video_time_at
from score_clock import recording_rows, reference_pair
from score_review import reviewed_untimed


def native_placements(template, songs, matches):
    """Simulate automatic choices separately from the printed class's available recordings."""
    used = set()
    result = []
    for slot in template["slots"]:
        codes = slot.get("sectionCodes") or [f"T{i}" for i in slot["sectionNumbers"]]
        groups = [[code] for code in codes] if slot.get("selectionMode") == "consecutive" else [codes]
        alternate = slot.get("variantPreference") == "alternative"
        picks, ties = [], []
        for group in groups:
            candidates, preferred = [], []
            for index, (song, match) in enumerate(zip(songs, matches, strict=True), start=1):
                if index in used or index in picks or match["section"] not in group:
                    continue
                default = 45 if song["variant"].startswith("combo45") else None
                if song.get("classDurationMinutes", default) != slot.get("requiredDurationMinutes"):
                    continue
                candidates.append(index)
                if (song["variant"] in ALTERNATES) == alternate:
                    preferred.append(index)
            eligible = preferred or ([] if slot.get("enforcesVariant") else candidates)
            if eligible:
                picks.append(eligible[0])
                if len(eligible) > 1:
                    ties.append(eligible)
        complete = len(picks) == len(groups)
        if complete:
            used.update(picks)
        result.append({"codes": codes, "name": slot.get("name") or "/".join(codes),
                       "positions": picks if complete else [], "ties": ties if complete else [],
                       "missing": not complete and not slot.get("isOptional", False)})
    return result


def native_formats(templates, songs, matches, observations):
    classes = []
    for template in templates:
        slots = native_placements(template, songs, matches)
        classes.append({"key": template["key"], "name": template["name"], "slots": slots})
        for slot in slots:
            label = f"{template['name']} · {slot['name']} ({'/'.join(slot['codes'])})"
            if slot["missing"]:
                observations.append(f"{label} · 原生自动排课会留空，对照原谱核实版别、时长及手选曲目。")
            for group in slot["ties"]:
                names = " / ".join(songs[i - 1].get("title") or f"#{i}" for i in group)
                observations.append(f"{label} · 多首都符合，曲库顺序会影响自动选择。对照原谱核实 {names}。")
    return classes


def video_second(chapter, second):
    if not chapter:
        return None
    if anchors := chapter.get("partialClockAnchors") or chapter.get("clockAnchors"):
        return video_time_at(anchors, second)
    if chapter.get("evidence") == "audioMatched":
        value = chapter["start"] + second
        if chapter["start"] <= value <= chapter["end"]:
            return value
    return None


def action_coverage(song, position):
    rows, chapter = song.get("cues") or [], song.get("chapter")
    if not chapter:
        clock = "musicOnly"
    elif chapter.get("partialClockAnchors"):
        clock = "partial"
    elif chapter.get("clockAnchors") or chapter.get("evidence") == "audioMatched":
        clock = "full"
    else:
        clock = "chapterOnly"
    samples = {0, len(rows) // 2, len(rows) - 1}
    blocks, targets, mapped = [], [], 0
    previous = None
    for index, row in enumerate(rows):
        if row.get("block") is not None:
            blocks.append(index + 1)
            samples.add(index)
            if index:
                samples.add(index - 1)
        if index and row["page"] != rows[index - 1]["page"]:
            samples.update((index - 1, index))
        target = video_second(chapter, row["time"])
        if target is not None:
            mapped += 1
        if index and (target is None) != (previous is None):
            samples.update([index - 1, index])
        previous = target
    if rows:
        samples.add(max(range(len(rows)), key=lambda index: len(rows[index]["action"])))
        for field in ("musicPhraseCounts", "actionRows", "repetitions", "cycling"):
            representative = next((index for index, row in enumerate(rows) if row.get(field)), None)
            if representative is not None:
                samples.add(representative)
    for index in sorted(i for i in samples if 0 <= i < len(rows)):
        row = rows[index]
        target = video_second(chapter, row["time"])
        targets.append({"row": index + 1, "page": row["page"], "trackTime": row["time"],
                        "videoTime": round(target, 4) if target is not None else None,
                        **{key: row[key] for key in ("action", "block", "blockTitle", "musicPhraseCounts",
                                                     "counts", "repetitions", "actionRows", "cycling") if key in row}})
    return {"position": position, "section": song["section"], "variant": song["variant"],
            "scoreVariant": song.get("scoreVariant"), "catalogTrackID": song.get("catalogTrackID"),
            "columns": {field: sum(bool(r.get(field)) for r in rows) for field in
                        ("musicPhraseCounts", "counts", "repetitions", "actionRows", "cycling")},
            "title": song.get("title"), "pdfPage": song.get("pdfPage") or (rows[0]["page"] if rows else None),
            "pageSource": "explicit" if song.get("pdfPage") else "cue" if rows else None,
            "pages": sorted({cue["page"] for cue in rows}), "clock": clock,
            "actions": len(rows), "videoTargets": mapped, "blockRows": blocks,
            "layout": song.get("timelineLayout", "automatic"), "samples": targets}


def readiness(manifest, templates=(), *, stage="package"):
    songs = manifest["music"]
    catalog = catalog_check(manifest["program"], manifest["routine"], songs)
    observations = list(catalog["observations"])
    report = {"stage": stage, "program": manifest["program"], "routine": manifest["routine"],
              "appImportVerified": False, "catalog": catalog, "blockers": list(catalog["blockers"]),
              "observations": observations, "tracks": [], "nativeClasses": [], "customClasses": [],
              "releaseDate": manifest.get("releaseDate"), "revisionLabel": manifest.get("revisionLabel"),
              "hasCover": bool(manifest.get("cover")) and not (manifest.get("coverSelection") or {}).get("omit", False),
              "scope": "离线推演，按新资料库和包内顺序检查。未验证签名、实际解码、已有编辑、设备导入或点击。"}
    if stage == "plan":
        from ssroutine import pending_source_choices

        report["unassignedSources"] = len(manifest.get("reviewSources") or [])
        report["pendingMediaChoices"] = pending_source_choices(manifest)
        if report["pendingMediaChoices"]:
            observations.append("仍有可能影响录音完整性或视频、原谱选择的候选。对照整套课程决定采用或排除。")
    if not report["releaseDate"]:
        observations.append("包内未提供发行日期。先查原谱与可核实的发行资料；无法证实时如实保留空值。")
    if not report["hasCover"]:
        observations.append("包内无已选套路封面。检查可用的同版图、歌曲封面及 App 中的资料库卡片。")
    if stage == "plan":
        return report
    if catalog["status"] == "matched":
        report["nativeClasses"] = native_formats(templates, songs, catalog["matches"], observations)
    elif catalog["status"] in ("custom", "customFallback") and not catalog["blockers"]:
        report["customClasses"] = custom_formats(templates, songs, observations)
    by_key = {template["key"]: template for template in templates}
    for course in report["nativeClasses"] + report["customClasses"]:
        positions = [position for slot in course["slots"] for position in slot["positions"]]
        course["declaredMinutes"] = by_key[course["key"]]["minutes"]
        if all(isinstance(songs[position - 1].get("duration"), (int, float)) for position in positions):
            course["filledMusicSeconds"] = round(sum(songs[position - 1]["duration"] for position in positions), 3)
    for position, song in enumerate(songs, start=1):
        track = action_coverage(song, position)
        report["tracks"].append(track)
        label = f"#{position} {song['section']} {song.get('title') or ''}".strip()
        if manifest.get("pdf") and not track["pdfPage"]:
            observations.append(f"{label} · 尚未指定原谱入口，核对动作首页与续页。")
        if manifest.get("pdf") and not track["actions"]:
            if reviewed_untimed(song):
                observations.append(f"{label} · 已核实无可用动作时钟，可按原谱页阅读并播放音乐。")
            else:
                observations.append(f"{label} · 暂无动作。先看图例、持续时长和相邻页，区分扫描表、无计时讲解与纯音乐。")
        if track["layout"] == "automatic" and track["blockRows"]:
            observations.append(f"{label} · 有分段但未指定布局，检查自动显示，按原页决定是否显式选用 block-cards。")
        if track["clock"] == "chapterOnly" and track["actions"]:
            observations.append(f"{label} · 仅能打开章节。需要实测音频匹配或校准锚点才能按动作跳视频。")
        if track["clock"] == "partial":
            observations.append(f"{label} · {track['videoTargets']}/{track['actions']} 条动作在已校准视频内，范围外用音乐。")
        if track["clock"] == "full" and track["videoTargets"] < track["actions"]:
            observations.append(f"{label} · 声明完整视频时钟但仍有动作未落入视频，检查实际跳转和尾端范围。")
        if track["layout"] == "continuous" and len(track["blockRows"]) > 1:
            observations.append(f"{label} · 有多个分段起点，确认原谱是否适合连续展示。")
    return report


def review_projection(review):
    # Keep proposed and accepted values distinct. No approval flags are changed here.
    from ssroutine import source_selection, validate_slots
    plan = review["plan"]
    pairs = list(zip(plan["music"], review["tracks"], strict=True))
    songs, pending, conflicts = [], [], []
    if review.get("programRoutine", [plan["program"], plan["routine"]]) != [plan["program"], plan["routine"]]:
        conflicts.append("审核稿的项目或期号已改变，请重新分析。")
    for position, (song, record) in enumerate(pairs, start=1):
        if "selection" in record and record["selection"] != source_selection(song):
            conflicts.append(f"#{position} · 审核录音与计划中的位置、版本或谱页不再相同，重新分析后再用这些时点。")
        timeline = record.get("cues") or {}
        selected = {**song, "pdfPage": song.get("pdfPage") or record.get("pdfOpeningPage")}
        if digest := (record.get("source") or {}).get("sha256"):
            selected["asset"] = {"sha256": digest}
        for key in ("chapter", "classEdition", "sectionFunction", "cues"):
            if record.get(key) and record[key].get("approved") is not True:
                pending.append({"position": position, "field": key})
        if chapter := record.get("chapter"):
            if chapter.get("approved") is True:
                selected["chapter"] = chapter
        if edition := record.get("classEdition"):
            if edition.get("approved") is True:
                selected["classDurationMinutes"] = edition["minutes"]
        if rows := timeline.get("rows"):
            clock = record.get("scoreClock")
            reference = None
            if clock and clock.get("mappedEnding"):
                pair = reference_pair(clock, pairs)
                if pair:
                    reference = (pair[1].get("cues") or {}).get("rows")
            selected["cues"] = recording_rows(rows, clock, reference_rows=reference)
        if layout := record.get("timelineLayout"):
            selected["timelineLayout"] = layout
        songs.append(selected)
    approved = [t for t in review.get("classTemplates", []) if t.get("approved") is True]
    report = readiness({**plan, "music": songs}, approved, stage="review")
    try:
        validate_slots(plan["program"], songs)
    except ValueError as error:
        conflicts.append(str(error))
    report["blockers"].extend(conflicts)
    report.update(unconfirmed=pending, proposedTemplates=len(review.get("classTemplates", [])) - len(approved))
    report["observations"].insert(0, "草稿含候选动作，章节、录音时长版别及课表仅使用已确认项。交付前运行 check-review。")
    return report


def payload_integrity(stream, manifest, length):
    """Check the original payloads even when the app would refuse identity or cue metadata."""
    from ssroutine import consume
    assets = [(f"music[{i}]", row["asset"]) for i, row in enumerate(manifest["music"], 1)]
    assets.extend((key, manifest[key]["asset"]) for key in ("video", "pdf") if manifest.get(key))
    assets.extend((key, manifest[key]) for key in ("cover", "classTemplatesFile") if manifest.get(key))
    receipt = {"verified": [], "failures": []}
    if (not 1 <= len(manifest["music"]) <= 128
            or any(type(asset.get("bytes")) is not int or asset["bytes"] <= 0 for _, asset in assets)
            or stream.tell() + sum(asset["bytes"] for _, asset in assets) != length):
        receipt["failures"].append("清单与文件大小不符，未验证媒体摘要。")
        return receipt
    for name, asset in assets:
        try:
            if not isinstance(asset.get("sha256"), str):
                raise ValueError("Missing asset digest")
            consume(stream, asset)
            receipt["verified"].append(name)
        except ValueError as error:
            receipt["failures"].append(f"{name} · {error}")
            if "digest mismatch" not in str(error):
                break
    return receipt


def inspect_input(path, *, payloads=False):
    """Bounded header scan. No extraction, encoding, signing or writes to the input."""
    from ssroutine import (MAX_PACKAGE, read_class_template_document, read_json, read_manifest,
                           require, validate_manifest, validate_slots)
    if path.suffix.lower() == ".json":
        require(not payloads, "Use --payloads with a package file containing media.")
        document = read_json(path)
        if "plan" in document:
            return review_projection(document)
        if "schemaVersion" not in document:
            report = readiness(document, stage="plan")
            try:
                validate_slots(document["program"], document["music"])
                require(bool(document["music"]), "尚未选定录音。")
            except ValueError as error:
                report["blockers"].append(str(error))
            return report
        manifest, metadata, templates = document, {"stage": "manifest"}, []
    else:
        with path.open("rb") as stream:
            signed = stream.read(8) == b"SSRS0001"
            if signed:
                size = int.from_bytes(stream.read(4), "big")
                require(0 < size <= 512 * 1024, "Invalid approval length")
                stream.seek(12 + size)
            else:
                stream.seek(0)
            start = stream.tell()
            encoded, manifest = read_manifest(stream)
            length = path.stat().st_size
            require(length - start <= MAX_PACKAGE, "Package exceeds the supported size")
            metadata = {"stage": "package", "wrapped": signed, "manifestSHA256": sha256(encoded).hexdigest()}
            if payloads:
                location = stream.tell()
                metadata["payloads"] = payload_integrity(stream, manifest, length)
                stream.seek(location)
            templates = []
            try:
                assets = validate_manifest(manifest)
                require(length == stream.tell() + sum(asset["bytes"] for asset in assets),
                        "成品字节数与清单不符，检查下载是否完整。")
                if asset := manifest.get("classTemplatesFile"):
                    stream.seek(-asset["bytes"], 2)
                    data = stream.read(asset["bytes"])
                    require(sha256(data).hexdigest() == asset["sha256"], "课表内容摘要不符。")
                    templates = read_class_template_document(BytesIO(data), manifest["pdf"])
            except ValueError as error:
                return invalid_manifest(manifest, metadata, error)
    if metadata["stage"] == "manifest":
        try:
            validate_manifest(manifest)
        except ValueError as error:
            return invalid_manifest(manifest, metadata, error)
    result = {**readiness(manifest, templates, stage=metadata["stage"]), **metadata}
    result["blockers"].extend(metadata.get("payloads", {}).get("failures", []))
    return result


def invalid_manifest(manifest, metadata, error):
    catalog = catalog_check(manifest["program"], manifest["routine"], manifest["music"])
    return {**metadata, "appImportVerified": False, "catalog": catalog, "observations": catalog["observations"],
            "blockers": [str(error), *catalog["blockers"], *metadata.get("payloads", {}).get("failures", [])],
            "tracks": [], "nativeClasses": [], "customClasses": []}
