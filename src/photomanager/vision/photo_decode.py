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
        if (not preview and path.suffix.lower() == ".nef"
                and isinstance(error, rawpy.LibRawFileUnsupportedError)
                and (decoder := raw_decoder_path()).is_file()):
            image = decode_nikon_raw(path, decoder)
        else:
            raise OSError(f"无法解码 RAW：{path.name} · {error}") from error
    with image:
        yield image
