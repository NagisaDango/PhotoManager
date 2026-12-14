"""Shared output geometry and encoding for the export workspace."""
from contextlib import ExitStack
from datetime import datetime
from math import cos, radians, sin
import os
from pathlib import Path
from tempfile import NamedTemporaryFile

from PIL import GifImagePlugin, Image, ImageDraw, ImageOps

from photomanager.storage.cache import track_temporary_path
from photomanager.vision.photo_decode import open_photo

FULL_HD = (1920, 1080)
BORDER_MODES = ("上下", "左右")
GIF = "循环 GIF"
SINGLE = "单图导出"


def original_dimensions(path):
    with open_photo(path) as image:
        return image.size[::-1] if image.getexif().get(274) in (5, 6, 7, 8) else image.size


def output_size(crop, original_width, percent, preset=None):
    if preset == "actual":
        return crop
    if preset == "hd":
        return FULL_HD
    basis = original_width, max(1, round(original_width * crop[1] / crop[0]))
    return tuple(max(1, round(start + (end - start) * percent / 100))
                 for start, end in zip(FULL_HD, basis))


def final_size(size, mode, border_percent):
    if mode in BORDER_MODES:
        from .studio import border_pixels, bordered_size
        return bordered_size(size, mode, border_pixels(size, border_percent))
    return size


def size_percent(crop, original_width, mode, border, axis, size):
    # Search in the same rounded dimension model used to render and export.
    def dimension(percent):
        return final_size(output_size(crop, original_width, percent), mode, border)[axis]
    increasing = dimension(100) >= dimension(0)
    low, high = 0., 100.
    for _ in range(24):
        middle = (low + high) / 2
        if (dimension(middle) < size) == increasing:
            low = middle
        else:
            high = middle
    return min((0., low, high, 100.), key=lambda value: abs(dimension(value) - size))


def split_geometry(size, fraction, angle):
    w, h = size
    theta = radians(angle)
    normal = cos(theta), -sin(theta)
    corners = [(0, 0), (w, 0), (w, h), (0, h)]
    projections = [x * normal[0] + y * normal[1] for x, y in corners]
    edge = min(projections) + (max(projections) - min(projections)) * fraction
    polygon, line = [], []
    for i, a in enumerate(corners):
        b = corners[(i + 1) % 4]
        left, right = projections[i] - edge, projections[(i + 1) % 4] - edge
        if left <= 0:
            polygon.append(a)
        if (left <= 0) != (right <= 0):
            ratio = left / (left - right)
            point = tuple(start + ratio * (end - start) for start, end in zip(a, b))
            polygon.append(point)
            if point not in line:
                line.append(point)
    return polygon, line


def compose(reference, photo, mode, *, fraction=.5, angle=0, border=0, color="#b9dcf6", blend=0):
    if mode == SINGLE:
        return photo
    if mode == "分割":
        if fraction <= 0:
            return photo
        if fraction >= 1:
            return reference
        polygon, _ = split_geometry(photo.size, fraction, angle)
        mask = Image.new("L", photo.size)
        ImageDraw.Draw(mask).polygon(polygon, fill=255)
        return Image.composite(reference, photo, mask)
    from .studio import composition
    return composition(reference, photo, mode, blend, border, color)


def read_export_preview(item, original):
    from .studio import comparison_preview
    if item.get("reference"):
        crop, pictures = comparison_preview(item)
    else:
        with open_photo(Path(item["path"])) as source:
            image = ImageOps.exif_transpose(source).convert("RGB")
        crop = image.size
        image.thumbnail((800, 800), Image.Resampling.LANCZOS)
        pictures = None, image
    try:
        original_width = original_dimensions(original)[0] if not item.get("original") else crop[0]
    except (OSError, ValueError, RuntimeError, ImportError):
        original_width = crop[0]
    return crop, original_width, pictures


def fit(image, size, *, single=False):
    if single:
        return ImageOps.fit(image, size, Image.Resampling.LANCZOS)
    return ImageOps.pad(image, size, Image.Resampling.LANCZOS, color="#17191c")


def write_gif(stream, reference, photo, interval, loop):
    from .studio import GIF_HALF_CYCLE_FRAMES, gif_frame_delays
    count = GIF_HALF_CYCLE_FRAMES
    sequence = [*range(count + 1), *range(count - 1, 0, -1)]
    for i, (step, delay) in enumerate(zip(sequence, gif_frame_delays(interval * 2), strict=True)):
        frame = Image.blend(photo, reference, step / count).convert("P", palette=Image.Palette.ADAPTIVE)
        if i == 0:
            chunks, _ = GifImagePlugin.getheader(frame, info={"loop": 0} if loop else {"version": b"89a"})
            stream.writelines(chunks)
        stream.writelines(GifImagePlugin.getdata(frame, duration=max(10, delay), include_color_table=i != 0))
    stream.write(b";")


def export(item, directory, mode, size, *, fraction, angle, border_percent, color, interval, loop):
    from .studio import border_pixels, pair_images, read_original_pair
    path = Path(item["path"])
    reference = None
    if mode == SINGLE:
        if item.get("reference") and not item.get("original"):
            _, real = pair_images(item)
        else:
            with open_photo(path) as source:
                real = ImageOps.exif_transpose(source).convert("RGB")
    elif item.get("original"):
        _, (reference, real) = read_original_pair(item)
    else:
        reference, real = pair_images(item)
    real = fit(real, size, single=mode == SINGLE)
    if reference is not None:
        reference = fit(reference, size)
    suffix = ".gif" if mode == GIF else ".png"
    label = "实拍" if mode == SINGLE else mode
    target = directory / f"{Path(item['source']).stem}-{label}-{datetime.now():%Y%m%d-%H%M%S-%f}{suffix}"
    with NamedTemporaryFile(dir=directory, prefix=f".photomanager-export-{os.getpid()}-",
                            suffix=suffix, delete=False) as stream:
        temporary = Path(stream.name)
    with ExitStack() as cleanup:
        cleanup.callback(temporary.unlink, missing_ok=True)
        cleanup.enter_context(track_temporary_path(temporary))
        cleanup.callback(temporary.unlink, missing_ok=True)
        with temporary.open("wb") as stream:
            if mode == GIF:
                write_gif(stream, reference, real, interval, loop)
            else:
                image = compose(reference, real, mode, fraction=fraction, angle=angle,
                                border=border_pixels(size, border_percent), color=color)
                image.save(stream, format="PNG")
        temporary.replace(target)
    return target


def export_template(item, directory, template, scale):
    from . import export_templates as templates
    from .studio import pair_images, read_original_pair
    if item.get("original"):
        _, photos = read_original_pair(item)
    else:
        photos = pair_images(item)
    image = templates.render(template, photos, scale, preview=False)
    label = "".join(c if c not in '<>:"/\\|?*' and ord(c) >= 32 else "_" for c in template["name"])
    target = directory / f"{Path(item['source']).stem}-{label[:80]}-{datetime.now():%Y%m%d-%H%M%S-%f}.png"
    with NamedTemporaryFile(dir=directory, prefix=f".photomanager-export-{os.getpid()}-", suffix=".png",
                            delete=False) as stream:
        temporary = Path(stream.name)
    try:
        with track_temporary_path(temporary):
            image.save(temporary, format="PNG")
            temporary.replace(target)
    finally:
        temporary.unlink(missing_ok=True)
    return target
