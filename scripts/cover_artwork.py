"""Review artwork candidates and replace embedded images without encoding audio."""

from functools import lru_cache
from io import BytesIO
import json
from pathlib import Path
import shutil

from PIL import Image, ImageDraw, ImageOps
from mutagen import File
from mutagen.flac import FLAC, Picture
from mutagen.id3 import APIC, ID3
from mutagen.mp4 import MP4, MP4Cover
from zxingcpp import BarcodeFormat, read_barcodes

from media_analysis import audio_packet_hash, probe


@lru_cache(maxsize=64)
def prominent_qr(data):
    """Find a QR used as the main artwork, even when placed above a cover."""
    with Image.open(BytesIO(data)) as image:
        image.thumbnail((1000, 1000))
        for code in read_barcodes(image.convert("L"), formats=BarcodeFormat.QRCode):
            pos = code.position
            points = (pos.top_left, pos.top_right, pos.bottom_left, pos.bottom_right)
            width = max(point.x for point in points) - min(point.x for point in points)
            height = max(point.y for point in points) - min(point.y for point in points)
            if width * height >= image.width * image.height * 0.12:
                return True
    return False


def embedded_covers(audio):
    tags = getattr(audio, "tags", None)
    if isinstance(audio, FLAC):
        return [picture.data for picture in audio.pictures]
    if isinstance(audio, MP4):
        return [bytes(picture) for picture in (tags or {}).get("covr", [])]
    if isinstance(tags, ID3):
        return [picture.data for picture in tags.getall("APIC")]
    return []


def inspect_music_artwork(path, expected):
    try:
        pictures = embedded_covers(File(path))
        if any(prominent_qr(data) for data in pictures):
            return "qr"
    except (OSError, ValueError, Image.DecompressionBombError):
        return "unreadable"
    if expected and pictures != [expected] and path.suffix.lower() != ".aac":
        return "mismatch"
    return None


def music_with_cover(source, destination, artwork):
    """Keep audio packets and playback metadata while normalizing the cover tag."""
    audio = File(source)
    data = artwork.read_bytes()
    if embedded_covers(audio) == [data] or source.suffix.lower() == ".aac":
        return source
    mime = "image/png" if artwork.suffix.lower() == ".png" else "image/jpeg"
    shutil.copyfile(source, destination)
    try:
        edited = File(destination)
        if isinstance(edited, FLAC):
            with Image.open(BytesIO(data)) as image:
                picture = Picture()
                picture.type, picture.mime, picture.data = 3, mime, data
                picture.width, picture.height = image.size
                picture.depth = 8 * len(image.getbands())
            edited.clear_pictures()
            edited.add_picture(picture)
        elif isinstance(edited, MP4):
            if edited.tags is None:
                edited.add_tags()
            encoding = MP4Cover.FORMAT_PNG if mime == "image/png" else MP4Cover.FORMAT_JPEG
            edited.tags["covr"] = [MP4Cover(data, imageformat=encoding)]
        elif destination.suffix.lower() in {".mp3", ".aif", ".aiff", ".wav"} and edited is not None:
            if edited.tags is None:
                edited.add_tags()
            edited.tags.delall("APIC")
            edited.tags.add(APIC(mime=mime, type=3, desc="", data=data))
        else:
            raise ValueError(f"此音频格式无法写入封面：{source.name}")
        edited.save()
        previous, _ = probe(source, "audio")
        current, _ = probe(destination, "audio")
        if (embedded_covers(File(destination)) != [data] or abs(previous - current) > 0.001
                or audio_packet_hash(source) != audio_packet_hash(destination)):
            raise ValueError(f"更换封面后音频复测未通过：{source.name}")
        return destination
    except Exception:
        destination.unlink(missing_ok=True)
        raise


def study_cover(args):
    """Make size/readability alternatives while retaining the source artwork."""
    source, output = args.cover, args.output_dir
    if output.exists():
        raise ValueError("Choose a new local cover study directory.")
    if not 1 <= args.copies <= 129:
        raise ValueError("Use the actual number of cover copies expected in the package.")
    edges = sorted(set(args.edge or [1200, 800]), reverse=True)
    if not edges or any(not 128 <= edge <= 8192 for edge in edges):
        raise ValueError("Choose meaningful cover display sizes.")
    original_bytes = source.stat().st_size
    with Image.open(source) as image:
        compatible = (image.format in {"JPEG", "PNG"} and original_bytes <= 8 * 1024 * 1024
                      and max(image.size) <= 8192)
        original = ImageOps.exif_transpose(image)
        original.load()
    alpha = original.convert("RGBA").getchannel("A").getextrema()[0] < 255
    original = original.convert("RGBA" if alpha else "RGB")
    output.mkdir(parents=True)
    alternatives = []
    previews = [(original, f"Source {original.width} x {original.height} / {original_bytes:,} B")]
    for edge in edges:
        candidate = original.copy()
        candidate.thumbnail((edge, edge), Image.Resampling.LANCZOS)
        encoded = BytesIO()
        if alpha:
            candidate.save(encoded, "PNG", optimize=True)
            ext = "png"
        else:
            candidate.save(encoded, "JPEG", quality=92, optimize=True)
            ext = "jpg"
        payload = encoded.getvalue()
        saved = original_bytes - len(payload)
        if len(payload) > 8 * 1024 * 1024 or (compatible and saved <= 0):
            continue
        if any(entry["width"] == candidate.width and entry["height"] == candidate.height for entry in alternatives):
            continue
        path = output / f"cover-{candidate.width}x{candidate.height}.{ext}"
        path.write_bytes(payload)
        with Image.open(path) as decoded:
            previews.append((decoded.copy(), f"{decoded.width} x {decoded.height} / {len(payload):,} B"))
        alternatives.append({"file": str(path.resolve()), "width": candidate.width, "height": candidate.height,
                             "bytes": len(payload), "savedBytes": saved,
                             "estimatedCopiesSavedBytes": saved * args.copies,
                             "prominentQRCode": prominent_qr(payload)})
    width, height = 360, 396
    sheet = Image.new("RGB", (width * len(previews), height), "#eeeeee")
    draw = ImageDraw.Draw(sheet)
    for index, (picture, label) in enumerate(previews):
        sample = picture.convert("RGBA")
        sample.thumbnail((width - 16, height - 40), Image.Resampling.LANCZOS)
        sheet.paste(sample, (index * width + (width - sample.width) // 2,
                             (height - 32 - sample.height) // 2), sample)
        draw.text((index * width + 8, height - 26), label, fill="#222222")
    sheet.save(output / "comparison.jpg", quality=92)
    report = {"source": str(source.resolve()), "sourceBytes": original_bytes,
              "sourceAppCompatible": compatible, "copies": args.copies,
              "alternatives": alternatives, "comparison": str((output / "comparison.jpg").resolve())}
    (output / "cover-study.json").write_text(json.dumps(report, ensure_ascii=False, indent=2) + "\n")
    print(json.dumps(report, ensure_ascii=False, indent=2))
