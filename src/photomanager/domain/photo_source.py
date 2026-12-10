"""Photo source selection, discovery, and deterministic RAW/JPEG pairing."""
from collections import defaultdict
from dataclasses import dataclass
from pathlib import Path

from photomanager.vision.photo_decode import JPEG_FORMATS, RAW_FORMATS

SOURCE_MODES = ("自动识别", "RAW", "RAW + JPEG", "JPEG")


def asset_name(root, path):
    return str(path.relative_to(root)) if path.is_relative_to(root) else str(path)


@dataclass(frozen=True)
class PhotoSource:
    mode: str = SOURCE_MODES[0]
    raw_folder: Path | None = None

    def __post_init__(self):
        if self.mode not in SOURCE_MODES or (self.raw_folder and self.mode != "RAW + JPEG"):
            raise ValueError("照片读取模式无效。")

    def serialize(self):
        return {"mode": self.mode, "raw_folder": str(self.raw_folder) if self.raw_folder else None}

    @classmethod
    def load(cls, data):
        raw = data.get("raw_folder")
        return cls(data.get("mode", SOURCE_MODES[0]), Path(raw).resolve() if raw else None)


@dataclass
class SourceScan:
    photos: list[Path]
    folders: list[Path]
    pairs: dict[Path, Path]
    ambiguous: list[str]
    raw_only: int = 0
    jpeg_only: int = 0

    def summary(self):
        return f"已配对 {len(self.pairs)} 张 · 仅 RAW {self.raw_only} 张 · 仅 JPEG {self.jpeg_only} 张"


def scan_source(root, source, formats):
    paths = list(root.iterdir())
    folders = [path for path in paths if path.is_dir()]
    primary = [path for path in paths if path.suffix.lower() in formats | RAW_FORMATS and path.is_file()]
    raw = [path for path in primary if path.suffix.lower() in RAW_FORMATS]
    jpeg = [path for path in primary if path.suffix.lower() in JPEG_FORMATS]
    if source.mode == "RAW":
        return SourceScan(raw, folders, {}, [], raw_only=len(raw))
    if source.mode == "JPEG":
        return SourceScan(jpeg, folders, {}, [], jpeg_only=len(jpeg))

    if source.raw_folder:
        raw = [path for path in source.raw_folder.iterdir()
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
    if source.mode == SOURCE_MODES[0]:
        photos.extend(other)
    return SourceScan(photos, folders, pairs, ambiguous, len(raw) - len(pairs), len(jpeg) - len(pairs))
