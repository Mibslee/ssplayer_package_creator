"""Inspect real source/candidate image samples before a course-length encode."""

import argparse
from io import BytesIO
import json
from pathlib import Path

from PIL import Image, ImageDraw

from media_analysis import compression_bitrate, picture_stream, probe, run, sample_video_compression, video_info


def candidate(value):
    try:
        height, rate = (int(part) for part in value.split(":"))
        if height < 2 or rate < 1:
            raise ValueError
    except (ValueError, TypeError):
        raise argparse.ArgumentTypeError("Use HEIGHT:AVERAGE_VIDEO_KBPS, for example 720:1200.") from None
    return height, rate


def frame(source, index, second):
    data = run("ffmpeg", "-nostdin", "-v", "error", "-ss", f"{second:.4f}", "-i", str(source),
               "-map", f"0:{index}", "-frames:v", "1", "-f", "image2pipe", "-vcodec", "png", "-")
    with Image.open(BytesIO(data)) as image:
        return image.convert("RGB")


def comparison(source, index, study, target):
    """Keep the source and encoded frames at identical reading size."""
    width, height = 500, 300
    sheet = Image.new("RGB", (2 * width, len(study["samples"]) * height), "#f2f5fa")
    draw = ImageDraw.Draw(sheet)
    for row, sample in enumerate(study["samples"]):
        sample_file = Path(sample["file"])
        duration, metadata = probe(sample_file, "video")
        inside = min(.6, duration / 3)
        encoded_index = picture_stream(metadata)["index"]
        pair = (frame(source, index, sample["sourceSecond"] + inside),
                frame(sample_file, encoded_index, inside))
        labels = (f"Source · {sample['sourceSecond']:.1f}s",
                  f"{study['codec'].upper()} · {sample['width']}x{sample['height']} · SSIM {sample['ssim']:.3f}")
        for col, (image, label) in enumerate(zip(pair, labels, strict=True)):
            image.thumbnail((width - 16, height - 34), Image.Resampling.LANCZOS)
            x, y = col * width, row * height
            draw.text((x + 8, y + 5), label, fill="#182a3d")
            sheet.paste(image, (x + (width - image.width) // 2, y + 28))
    sheet.save(target, quality=92)


def study(args):
    source = args.video.resolve(strict=True)
    dest = args.output_dir.resolve()
    dest.mkdir(parents=True, exist_ok=False)
    original = video_info(source)
    _, metadata = probe(source, "video")
    index = picture_stream(metadata)["index"]
    choices = args.candidate or [(original["height"], compression_bitrate(original, fraction))
                                 for fraction in (.8, .9, .95)]
    results = []
    for height, rate in dict.fromkeys(choices):
        folder = dest / f"{height}p-{rate}k"
        observation = sample_video_compression(source, folder, height, rate, args.codec)
        picture = folder / "comparison.jpg"
        comparison(source, index, observation, picture)
        observation["comparison"] = str(picture)
        if picture_rate := original.get("pictureBitrateKbps"):
            other_bytes = max(0, original["bytes"] - picture_rate * original["duration"] * 1000 / 8)
            estimated = round(other_bytes + rate * original["duration"] * 1000 / 8)
            observation["estimatedTotalBytes"] = estimated
            observation["estimatedSavedBytes"] = original["bytes"] - estimated
        results.append(observation)
        print(json.dumps(observation, ensure_ascii=False), flush=True)
    (dest / "study.json").write_text(json.dumps({"source": original, "candidates": results},
                                               ensure_ascii=False, indent=2) + "\n")
