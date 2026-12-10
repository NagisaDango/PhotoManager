"""Decode camera RAWs while preserving the ordinary Pillow paths."""
from contextlib import contextmanager
from io import BytesIO

from PIL import Image, ImageOps

RAW_FORMATS = {".nef", ".nrw", ".cr2", ".cr3", ".arw", ".dng", ".raf", ".rw2", ".orf", ".pef", ".srw"}
JPEG_FORMATS = {".jpg", ".jpeg"}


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
                image = Image.fromarray(raw.postprocess(use_camera_wb=True, output_bps=8,
                                                        half_size=preview))
            elif thumbnail.format == rawpy.ThumbFormat.JPEG:
                with Image.open(BytesIO(thumbnail.data)) as jpeg:
                    image = ImageOps.exif_transpose(jpeg).convert("RGB")
            else:
                image = Image.fromarray(thumbnail.data)
            if thumbnail is not None:
                image.info["raw_embedded_preview"] = True
    except rawpy.LibRawError as error:
        raise OSError(f"无法解码 RAW：{path.name} · {error}") from error
    with image:
        yield image
