"""Photo source selection, discovery, and deterministic RAW/JPEG pairing."""
from collections import defaultdict
from dataclasses import dataclass
from pathlib import Path

from photomanager.vision.photo_decode import JPEG_FORMATS, RAW_FORMATS

AUTO_FORMAT = "自动识别"
SOURCE_MODES = ("JPEG", "RAW", "RAW + JPEG")


def detect_format(paths):
    extensions = {path.suffix.lower() for path in paths}
    raw, jpeg = bool(extensions & RAW_FORMATS), bool(extensions & JPEG_FORMATS)
    if raw and jpeg:
        return "RAW + JPEG"
    if raw:
        return "RAW"
    if jpeg:
        return "JPEG"
    return ""


def asset_name(root, path):
    return str(path.relative_to(root)) if path.is_relative_to(root) else str(path)


@dataclass(frozen=True)
class PhotoSource:
    mode: str = AUTO_FORMAT
    raw_folder: Path | None = None

    def __post_init__(self):
        if self.mode not in (*SOURCE_MODES, AUTO_FORMAT) or (self.raw_folder and self.mode != "RAW + JPEG"):
            raise ValueError("照片读取模式无效。")

    def accepts_split_path(self, root, path):
        if self.raw_folder is None:
            return True
        suffix = path.suffix.lower()
        if path.is_relative_to(self.raw_folder):
            return suffix in RAW_FORMATS
        return path.is_relative_to(root) and suffix in JPEG_FORMATS

    def serialize(self):
        return {"mode": self.mode, "raw_folder": str(self.raw_folder) if self.raw_folder else None}

    @classmethod
    def load(cls, data):
        raw = data.get("raw_folder")
        return cls(data.get("mode", AUTO_FORMAT), Path(raw).resolve() if raw else None)


@dataclass
class SourceScan:
    photos: list[Path]
    folders: list[Path]
    pairs: dict[Path, Path]
    ambiguous: list[str]
    raw_only: int = 0
    jpeg_only: int = 0
    format_mode: str = ""

    def summary(self):
        return f"已配对 {len(self.pairs)} 张 · 仅 RAW {self.raw_only} 张 · 仅 JPEG {self.jpeg_only} 张"


def scan_source(root, source, formats):
    paths = [] if source.raw_folder and not root.is_dir() else list(root.iterdir())
    folders = [path for path in paths if path.is_dir()]
    primary_formats = {
        "RAW": RAW_FORMATS,
        "JPEG": JPEG_FORMATS,
        "RAW + JPEG": JPEG_FORMATS if source.raw_folder else RAW_FORMATS | JPEG_FORMATS,
    }.get(source.mode, formats | RAW_FORMATS)
    primary = [path for path in paths if path.suffix.lower() in primary_formats and path.is_file()]
    raw = [path for path in primary if path.suffix.lower() in RAW_FORMATS]
    jpeg = [path for path in primary if path.suffix.lower() in JPEG_FORMATS]
    if source.mode == "RAW":
        return SourceScan(raw, folders, {}, [], raw_only=len(raw), format_mode=source.mode)
    if source.mode == "JPEG":
        return SourceScan(jpeg, folders, {}, [], jpeg_only=len(jpeg), format_mode=source.mode)

    if source.raw_folder:
        raw = [path for path in (source.raw_folder.iterdir() if source.raw_folder.is_dir() else ())
               if path.suffix.lower() in RAW_FORMATS and path.is_file()]
    pairs, ambiguous = {}, []
    by_raw, by_jpeg = defaultdict(list), defaultdict(list)
    for path in raw:
        by_raw[path.stem.casefold()].append(path)
    for path in jpeg:
        by_jpeg[path.stem.casefold()].append(path)
    for stem in sorted(by_raw.keys() & by_jpeg.keys()):
        if len(by_raw[stem]) == len(by_jpeg[stem]) == 1:
            pairs[by_jpeg[stem][0]] = by_raw[stem][0]
        else:
            ambiguous.append(stem)
    other = [path for path in primary if path.suffix.lower() not in RAW_FORMATS | JPEG_FORMATS]
    paired_raw = set(pairs.values())
    photos = jpeg + [path for path in raw if path not in paired_raw]
    if source.mode == AUTO_FORMAT:
        photos.extend(other)
    return SourceScan(photos, folders, pairs, ambiguous, len(raw) - len(pairs), len(jpeg) - len(pairs),
                      detect_format([*raw, *jpeg]) if source.mode == AUTO_FORMAT else source.mode)
