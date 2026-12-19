"""Seal a batch of checked SSplayer packages for handoff."""

from argparse import Namespace
from collections import Counter
from contextlib import redirect_stdout
from datetime import datetime
from io import StringIO
from pathlib import Path
import shutil
from uuid import uuid4
import hashlib
import json
import re
import subprocess
import sys
import tempfile

from app_catalog import require_catalogue_match
from ssroutine import MAX_PACKAGE, author_identity, digest, read_json, read_manifest, require, validate_manifest, write_json
from media_analysis import unresolved_repeat_times
from delivery_policy import assess_delivery, blocker_lines
from package_revision import package_stem


ITEM_ERRORS = (ValueError, KeyError, TypeError, OSError, subprocess.SubprocessError)


def delivery_batch_id(args):
    batch = args.batch_id or f"SSplayer-{datetime.now():%Y%m%d}-{uuid4().hex[:8]}"
    require(re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9-]{0,63}", batch), "Invalid batch ID")
    require(not (args.output_dir / batch).exists(), f"Batch already exists: {batch}")
    return batch


def subtitle_observations(args):
    path = getattr(args, "subtitle_observations", None)
    if path is None:
        return {}
    require(getattr(args, "screen_subtitles", None) is None,
            "Choose either a per-package subtitle record or --screen-subtitles")
    rows = read_json(path)
    require(isinstance(rows, dict) and rows, "Expected a nonempty subtitle observation object")
    for name, entry in rows.items():
        require(Path(name).name == name and name.endswith(".ssroutine") and isinstance(entry, dict)
                and set(entry) == {"sha256", "status"}
                and isinstance(entry["sha256"], str) and re.fullmatch("[0-9a-f]{64}", entry["sha256"])
                and entry["status"] in ("present", "absent"),
                "Bind each subtitle observation to the exact package name and SHA-256")
    return rows


def record_block(blocked, source, stage, error, keep_going):
    if not keep_going:
        raise ValueError(f"{source.name} · {stage}\n{error}") from error
    blocked.append({"source": str(source.resolve()), "stage": stage, "reason": str(error)})
    print(f"{source.name} · {stage} · 暂缓交付\n{error}", file=sys.stderr, flush=True)


def package_header(source):
    require(source.is_file() and not source.is_symlink(), f"Select a regular package file: {source.name}")
    require(source.stat().st_size <= MAX_PACKAGE, f"Package exceeds size limit: {source.name}")
    with source.open("rb") as stream:
        encoded, manifest = read_manifest(stream)
    validate_manifest(manifest)
    require_catalogue_match(manifest["program"], manifest["routine"], manifest["music"])
    for song in manifest["music"]:
        require(not unresolved_repeat_times(song.get("cues") or []),
                f"{source.name} {song['section']} 仍有未展开的重复段")
    program, routine, revision = (manifest[key] for key in ("program", "routine", "revision"))
    require((program, routine) == author_identity(program, routine),
            f"Rebuild with canonical identifiers: {source.name}")
    return package_stem(manifest) + ".ssroutine", encoded, manifest


def seal_package(source, header, work, font, source_limited, observation, observations, allow_non_hevc, qa_dir=None):
    from qa_preview import generate

    name, encoded, manifest = header
    program, routine, revision = (manifest[key] for key in ("program", "routine", "revision"))
    stem = Path(name).stem
    package = work / name
    observed = observations.get(name)
    if observed:
        observation = observed["status"]
    print(f"质检 {name}", file=sys.stderr, flush=True)
    with redirect_stdout(StringIO()):
        passed = generate(Namespace(package=source, output_dir=work, credit=None, made_at=None,
                                    font=font, screen_subtitles=observation, source_limited=source_limited,
                                    allow_non_hevc=allow_non_hevc),
                          sealed_copy=package, overview_only=qa_dir is None)
    evidence = work / (stem + ".qa")
    report = read_json(evidence / "qa.json")
    for note in report.get("appReadiness", {}).get("observations", []):
        print(f"{name} · {note}", file=sys.stderr, flush=True)
    require(report["manifestSHA256"] == hashlib.sha256(encoded).hexdigest(),
            f"Package identity changed during review: {source.name}")
    if qa_dir is not None:
        qa_dir.mkdir(parents=True, exist_ok=True)
        # Retain the same actual offline evidence, including blocked items.
        # A fresh suffix avoids overwriting a prior review during retries.
        target = qa_dir / evidence.name
        if target.exists():
            target = qa_dir / f"{stem}-{uuid4().hex[:8]}.qa"
        shutil.copytree(evidence, target)
        print(f"{name} · 本地离线质检证据 {target}", file=sys.stderr, flush=True)
    if observed:
        require(report["sha256"] == observed["sha256"],
                f"{name} 的字幕确认对应不同指纹，请复核当前资源包。")
    delivery = assess_delivery(manifest, report, source_limited=source_limited)
    require(passed is True and report["offlineMediaPassed"] is True and delivery["status"] != "blocked",
            f"{name} 未达到投稿交付要求。请修复以下项目后重新质检：\n"
            + "\n".join(blocker_lines(delivery) or report["blockingIssues"]))
    if delivery["status"] == "readyWithLimitations":
        print(f"{name} · 可交付，可运行 qa_preview 查看已核实的资料范围。", file=sys.stderr, flush=True)
    overview = evidence / "3x3-overview.png"
    require(overview.is_file(), f"Missing 3×3 QA image: {name}")
    return ({
        "program": program, "routine": routine, "revision": revision,
        "filename": f"{program}_{routine}_{revision}.ssroutine",
        **({"displayFilename": name} if "revisionLabel" in manifest else {}),
        "bytes": report["bytes"], "sha256": report["sha256"],
        "manifestSHA256": report["manifestSHA256"], "overviewSHA256": digest(overview),
    }, package)


def submit(args, *, blocked=None):
    batch = delivery_batch_id(args)
    require(1 <= len(args.packages) <= 256, "Select between 1 and 256 packages")
    observation = getattr(args, "screen_subtitles", None)
    observations = subtitle_observations(args)
    source_limited = bool(getattr(args, "source_limited", False))
    qa_dir = getattr(args, "qa_dir", None)
    if qa_dir is not None:
        qa_dir = qa_dir.resolve() / batch
    keep_going = bool(getattr(args, "keep_going", False))
    if blocked is None:
        blocked = []
    require(observation is None or len(args.packages) == 1,
            "An explicit subtitle observation applies to one inspected package")
    root = args.output_dir
    destination = root / batch
    if qa_dir is not None:
        require(not qa_dir.is_relative_to(destination.resolve()),
                "请选择交付批次之外的本地质检证据目录。")
    root.mkdir(parents=True, exist_ok=True)
    require(not destination.exists(), f"Batch already exists: {batch}")
    with tempfile.TemporaryDirectory(dir=root, prefix=".ssplayer-batch-") as directory:
        work = Path(directory)
        submission = work / batch
        packages = submission / "套路资源包"
        packages.mkdir(parents=True)
        fingerprints = []
        entries = []
        for source in args.packages:
            try:
                entries.append((source, package_header(source)))
            except ITEM_ERRORS as error:
                record_block(blocked, source, "检查包清单", error, keep_going)
        names = Counter(header[0] for _, header in entries)
        identities = Counter(tuple(header[2][k] for k in ("program", "routine", "revision")) for _, header in entries)
        for source, header in entries:
            if names[header[0]] != 1 or identities[tuple(header[2][k] for k in ("program", "routine", "revision"))] != 1:
                record_block(blocked, source, "检查包清单", ValueError(f"同一项目、套路和修订重复：{header[0]}"), keep_going)
                continue
            with tempfile.TemporaryDirectory(dir=work, prefix="item-") as item:
                try:
                    fingerprint, package = seal_package(source, header, Path(item), args.font,
                        source_limited, observation, observations,
                        getattr(args, "allow_non_hevc", False) or
                        getattr(args, "video_quality", None) == "original" or
                        getattr(args, "video_codec", None) == "h264",
                        qa_dir=qa_dir)
                except ITEM_ERRORS as error:
                    record_block(blocked, source, "包内质检", error, keep_going)
                    continue
                package.rename(packages / package.name)
                fingerprints.append(fingerprint)
        require(fingerprints, "没有通过质检的资源包，未生成批次或指纹。")
        fingerprint_name = batch + ".ssfingerprints.json"
        write_json(submission / fingerprint_name, {
            "schemaVersion": 1, "batchID": batch,
            "packages": sorted(fingerprints, key=lambda item: item["filename"]),
        })
        require(not destination.exists(), f"Batch already exists: {batch}")
        submission.rename(destination)
    print(destination.resolve())
    if blocked:
        print(json_summary(destination, fingerprints, blocked), file=sys.stderr)
    return destination


def json_summary(destination, fingerprints, blocked):
    return json.dumps({"status": "partial", "delivery": str(destination.resolve()),
                       "ready": [row["filename"] for row in fingerprints], "blocked": blocked}, ensure_ascii=False)
