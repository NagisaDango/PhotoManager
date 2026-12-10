"""Decode camera RAWs while preserving the ordinary Pillow paths."""
from contextlib import contextmanager
from io import BytesIO
import subprocess
from tempfile import TemporaryFile
from threading import BoundedSemaphore

from PIL import Image, ImageOps

from photomanager.storage.paths import raw_decoder_path

RAW_FORMATS = {".nef", ".nrw", ".cr2", ".cr3", ".arw", ".dng", ".raf", ".rw2", ".orf", ".pef", ".srw"}
JPEG_FORMATS = {".jpg", ".jpeg"}

# A full Nikon HE decode can allocate several hundred MB of working memory.
NIKON_DECODE = BoundedSemaphore(1)


def decode_nikon_raw(path, decoder):
    with NIKON_DECODE, TemporaryFile() as output:
        try:
            result = subprocess.run([decoder, path], stdout=output, stderr=subprocess.PIPE,
                                    creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
                                    timeout=90, check=False)
        except subprocess.TimeoutExpired as error:
            raise OSError("Nikon RAW 解码超时。") from error
        if result.returncode:
            reason = result.stderr.decode("utf-8", errors="replace").strip()
            raise OSError(f"新版 LibRaw 无法解码 {path.name} · {reason}")
        output.seek(0)
        with Image.open(output, formats=["PPM"]) as image:
            image.load()
            return image.copy()


def reduce_raw_color_noise(image):
    """Smooth small chroma speckles while retaining the original luminance."""
    import cv2
    import numpy as np

    width, height = image.size
    radius = 2
    for top in range(0, height, 256):
        bottom = min(height, top + 256)
        start, end = max(0, top - radius), min(height, bottom + radius)
        rows = np.asarray(image.crop((0, start, width, end)))
        ycc = cv2.cvtColor(rows, cv2.COLOR_RGB2YCrCb)
        for channel in (1, 2):
            ycc[:, :, channel] = cv2.medianBlur(ycc[:, :, channel], radius * 2 + 1)
        # Keep the original (unfiltered) overlap for the next band.
        rgb = cv2.cvtColor(ycc[top - start:bottom - start], cv2.COLOR_YCrCb2RGB)
        if top:
            image.paste(previous, (0, top - previous.height))
        previous = Image.fromarray(rgb)
    image.paste(previous, (0, height - previous.height))
    return image


@contextmanager
def open_photo(path, *, preview=False):
    if path.suffix.lower() not in RAW_FORMATS:
        with Image.open(path) as image:
            yield image
        return
    try:
        import rawpy
    except ImportError as error:
        raise OSError("RAW 解码需要 rawpy。") from error

    try:
        with path.open("rb") as stream, rawpy.imread(stream) as raw:
            thumbnail = None
            if preview:
                try:
                    thumbnail = raw.extract_thumb()
                except (rawpy.LibRawNoThumbnailError, rawpy.LibRawUnsupportedThumbnailError):
                    pass
            if thumbnail is None:
                rendering = {} if preview else {
                    "median_filter_passes": 2,
                    "auto_bright_thr": 0.001,
                    "highlight_mode": rawpy.HighlightMode.Blend,
                }
                image = Image.fromarray(raw.postprocess(use_camera_wb=True, output_bps=8,
                                                        half_size=preview, **rendering))
            elif thumbnail.format == rawpy.ThumbFormat.JPEG:
                with Image.open(BytesIO(thumbnail.data)) as jpeg:
                    image = ImageOps.exif_transpose(jpeg).convert("RGB")
            else:
                image = Image.fromarray(thumbnail.data)
            if thumbnail is not None:
                image.info["raw_embedded_preview"] = True
    except rawpy.LibRawError as error:
        if (not preview and path.suffix.lower() == ".nef"
                and isinstance(error, rawpy.LibRawFileUnsupportedError)
                and (decoder := raw_decoder_path()).is_file()):
            image = decode_nikon_raw(path, decoder)
        else:
            raise OSError(f"无法解码 RAW：{path.name} · {error}") from error
    with image:
        yield image if preview else reduce_raw_color_noise(image)
