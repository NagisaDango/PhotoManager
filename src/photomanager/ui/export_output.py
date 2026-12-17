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
CROP = "自动裁剪"
CONTAIN = "自适应"


def needs_hd_crop(size):
    return size[0] * FULL_HD[1] != size[1] * FULL_HD[0]


def original_dimensions(path):
    with open_photo(path) as image:
        return image.size[::-1] if image.getexif().get(274) in (5, 6, 7, 8) else image.size


def output_size(crop, original_width, percent, preset=None, *, reference_size=None):
    if preset == "hd":
        return FULL_HD
    if reference_size is not None:
        rw, rh = reference_size
        hd_width = min(FULL_HD[0], max(1, round(FULL_HD[1] * rw / rh)))
        width = (crop[0] if preset == "actual" else
                 round(hd_width + (original_width - hd_width) * percent / 100))
        return max(1, width), max(1, round(width * rh / rw))
    if preset == "actual":
        return crop
    basis = original_width, max(1, round(original_width * crop[1] / crop[0]))
    return tuple(max(1, round(start + (end - start) * percent / 100))
                 for start, end in zip(FULL_HD, basis))


def final_size(size, mode, border_percent):
    if mode in BORDER_MODES:
        from .studio import border_pixels, bordered_size
        return bordered_size(size, mode, border_pixels(size, border_percent))
    return size


def size_percent(crop, original_width, mode, border, axis, size, *, reference_size=None):
    # Search in the same rounded dimension model used to render and export.
    def dimension(percent):
        return final_size(output_size(crop, original_width, percent, reference_size=reference_size), mode, border)[axis]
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
    if mode in BORDER_MODES:
        w, h = photo.size
        from .studio import bordered_size
        canvas = Image.new("RGBA", bordered_size(photo.size, mode, border), color)
        canvas.paste(reference, (border, border))
        canvas.paste(photo, (border, h+2*border) if mode == "上下" else (w+2*border, border))
        return canvas
    return Image.blend(photo, reference, blend)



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
    screenshot = original_dimensions(Path(item["reference"])) if item.get("reference") else None
    return crop, original_width, pictures, screenshot


def fit(image, size, *, single=False, framing=CROP):
    if single:
        return ImageOps.fit(image, size, Image.Resampling.LANCZOS)
    image = image.convert("RGBA")
    if framing == CONTAIN:
        return ImageOps.pad(image, size, Image.Resampling.LANCZOS, color=(0, 0, 0, 0))
    return ImageOps.fit(image, size, Image.Resampling.LANCZOS)


def frame_pair(reference, photo, size, mode, framing):
    if mode == SINGLE:
        return None, fit(photo, size, single=True)
    return fit(reference, size), fit(photo, size, framing=framing)


def write_gif(stream, reference, photo, interval, loop):
    from .studio import GIF_HALF_CYCLE_FRAMES, gif_frame_delays
    count = GIF_HALF_CYCLE_FRAMES
    sequence = [*range(count + 1), *range(count - 1, 0, -1)]
    for i, (step, delay) in enumerate(zip(sequence, gif_frame_delays(interval * 2), strict=True)):
        rgba = Image.blend(photo, reference, step / count).convert("RGBA")
        frame = rgba.convert("RGB").quantize(colors=255)
        frame.paste(255, mask=rgba.getchannel("A").point(lambda value: 255 if value < 128 else 0))
        if i == 0:
            info = {"background": 255, "transparency": 255}
            if loop:
                info["loop"] = 0
            chunks, _ = GifImagePlugin.getheader(frame, info=info)
            stream.writelines(chunks)
        stream.writelines(GifImagePlugin.getdata(frame, duration=max(10, delay), include_color_table=i != 0,
                                                 transparency=255, disposal=2))
    stream.write(b";")


def export(item, directory, mode, size, *, fraction, angle, border_percent, color, interval, loop, framing=CROP):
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
    reference, real = frame_pair(reference, real, size, mode, framing)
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
