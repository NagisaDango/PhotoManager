"""Persistent composition groups and explicit filesystem operations."""
from copy import deepcopy
from dataclasses import asdict, dataclass, field
import json
import errno
import shutil
import os
from pathlib import Path, PureWindowsPath
import re
from tempfile import NamedTemporaryFile
from uuid import uuid4

from .photo_source import PhotoSource, asset_name
from photomanager.vision.photo_decode import RAW_FORMATS, JPEG_FORMATS

FORMATS = {".jpg", ".jpeg", ".png", ".webp", ".tif", ".tiff", ".bmp"}


def move_file(source, target):
    try:
        source.rename(target)
        return
    except OSError as error:
        if error.errno != errno.EXDEV and getattr(error, "winerror", None) != 17:
            raise
    # Stage on the destination volume before publishing the copy and removing the original.
    with NamedTemporaryFile(dir=target.parent, prefix=".photomanager-copy-", delete=False) as stream:
        temporary = Path(stream.name)
    try:
        before = source.stat()
        shutil.copy2(source, temporary)
        after = source.stat()
        if (before.st_size, before.st_mtime_ns) != (after.st_size, after.st_mtime_ns):
            raise OSError(f"复制期间原片发生变化：{source}")
        if target.exists() or target.is_symlink():
            raise FileExistsError(target)
        temporary.rename(target)
        try:
            source.unlink()
        except OSError:
            target.unlink()
            raise
    finally:
        temporary.unlink(missing_ok=True)


@dataclass
class Group:
    name: str
    members: list[str]
    cover: str
    id: str = field(default_factory=lambda: uuid4().hex)
    screenshot: str = ""
    manual_cover: bool = False


class MissingGroupFiles(ValueError):
    def __init__(self, groups):
        self.groups = groups
        super().__init__("请先恢复或移出缺失的原片，再重新预览。")


@dataclass
class Catalog:
    root: Path
    groups: list[Group] = field(default_factory=list)
    assets: list[str] = field(default_factory=list)

    ratings: dict = field(default_factory=dict)
    adjustments: list = field(default_factory=list)
    references: dict = field(default_factory=dict)
    source: PhotoSource = field(default_factory=PhotoSource)
    pairs: dict[str, str] = field(default_factory=dict)

    written_folders: list[str] = field(default_factory=list)

    def name(self, path):
        return asset_name(self.root, path)

    def file_root(self, path):
        other = self.source.raw_folder
        return other if other and path.is_relative_to(other) else self.root

    def checked_asset(self, name):
        relative = Path(name)
        if not relative.parts or ".." in relative.parts or relative.drive and not relative.is_absolute():
            raise ValueError("记录含无效照片路径。")
        path = self.root / relative
        if (str(path.parent) in self.written_folders
                and path.resolve() == path and path.suffix.lower() in FORMATS | RAW_FORMATS):
            return path
        if relative.anchor:
            raw_folder = self.source.raw_folder
            if (not relative.is_absolute() or not raw_folder or not relative.is_relative_to(raw_folder)
                    or relative.suffix.lower() not in RAW_FORMATS):
                raise ValueError("记录含无效的外部 RAW 路径。")
        path = self.root / relative
        mixed_raw = (path.suffix.lower() in RAW_FORMATS and path.parent.parent == self.root
                     and path.parent.name.startswith("分组 - "))
        if not mixed_raw and not self.source.accepts_split_path(self.root, path):
            raise ValueError(f"照片格式与选定目录不匹配：{path}")
        if not path.resolve().is_relative_to(self.file_root(path)):
            raise ValueError(f"照片路径不在已选目录内：{path}")
        return path

    def assign(self, members, destination=None, *, new=False):
        members = list(dict.fromkeys(members))
        if not members:
            return
        target = next((g for g in self.groups if g.id == destination), None)
        if destination and target is None:
            raise ValueError("目标分组已不存在。")
        self.assets = list(dict.fromkeys([*self.assets, *members]))
        selected = set(members)
        for group in self.groups:
            if group is not target:
                group.members = [name for name in group.members if name not in selected]
                if group.members and group.cover not in group.members:
                    group.cover = group.members[0]
                    group.manual_cover = False
        self.groups = [g for g in self.groups if g.members]
        if new:
            existing = {g.name.casefold() for g in self.groups}
            number = 0
            while f"组 {number:03d}".casefold() in existing:
                number += 1
            self.groups.append(Group(f"组 {number:03d}", members, members[0]))
        elif target:
            target.members = list(dict.fromkeys([*target.members, *members]))

    def renumber_groups(self):
        for index, group in enumerate(self.groups):
            group.name = f"组 {index:03d}"

    def save(self, file):
        payload = {"version": 3, "source": self.source.serialize(), "pairs": self.pairs, "ratings": self.ratings, "adjustments": self.adjustments,
                   "written_folders": self.written_folders, "references": self.references, "root": str(self.root), "assets": self.assets,
                   "groups": [asdict(g) for g in self.groups]}
        temporary = None
        try:
            with NamedTemporaryFile(mode="w", encoding="utf-8", dir=file.parent,
                                    prefix=".groups-", suffix=".tmp", delete=False) as stream:
                temporary = Path(stream.name)
                json.dump(payload, stream, ensure_ascii=False, indent=2)
            os.replace(temporary, file)
        finally:
            if temporary:
                temporary.unlink(missing_ok=True)

    @classmethod
    def load(cls, file):
        data = json.loads(file.read_text(encoding="utf-8"))
        if data["version"] not in (1, 2, 3):
            raise ValueError("暂不支持这个记录版本。")
        root = Path(data["root"]).resolve()
        if not root.is_dir():
            raise ValueError(f"照片目录不存在：{root}")
        groups = [Group(**item) for item in data["groups"]]
        source = PhotoSource.load(data.get("source", {}))
        if source.raw_folder and not source.raw_folder.is_dir():
            raise ValueError(f"RAW 目录不存在：{source.raw_folder}")
        catalog = cls(root, source=source, written_folders=data.get("written_folders", []))
        seen, ids = set(), set()
        for group in groups:
            if group.id in ids or not group.members or group.cover not in group.members:
                raise ValueError("记录的分组、封面或编号无效。")
            ids.add(group.id)
            for name in group.members:
                catalog.checked_asset(name)
                if name.casefold() in seen:
                    raise ValueError("记录中有重复的分组成员。")
                seen.add(name.casefold())
        assets = list(dict.fromkeys([*data.get("assets", []), *(name for g in groups for name in g.members)]))
        for name in assets:
            catalog.checked_asset(name)
        ratings = data.get("ratings", {})
        if not isinstance(ratings, dict) or any(type(v) is not int or not 0 <= v <= 5
                                                for v in ratings.values()):
            raise ValueError("无效的照片评分")
        results = data.get("adjustments", [])
        if not isinstance(results, list) or any(
            not isinstance(item, dict) or item.get("source") not in assets
            or not all(isinstance(item.get(k), str) and item[k] for k in ("reference", "path"))
            or not isinstance(item.get("reference_source", ""), str)
            for item in results
        ):
            raise ValueError("无效的调整版本记录")
        references = data.get("references", {})
        if not isinstance(references, dict) or any(not isinstance(v, str) for v in references.values()):
            raise ValueError("无效的截图关联")
        pairs = data.get("pairs", {})
        if not isinstance(pairs, dict) or len(set(pairs.values())) != len(pairs):
            raise ValueError("无效的 RAW 配对记录。")
        for jpeg, raw in pairs.items():
            if (jpeg not in assets or catalog.checked_asset(jpeg).suffix.lower() not in JPEG_FORMATS
                    or catalog.checked_asset(raw).suffix.lower() not in RAW_FORMATS):
                raise ValueError("无效的 RAW 配对记录。")
        return cls(root, groups, assets, ratings, results, references, source, pairs, catalog.written_folders)

    def group_folder(self, group, root):
        safe = re.sub(r'[<>:"/\\|?*\x00-\x1f]', "_", group.name).strip(" .")
        name = safe[:80].rstrip(" .") or group.id[:8]
        if PureWindowsPath(name).is_reserved():
            name = "_" + name
        return root / name

    @staticmethod
    def xmp_files(source):
        return (side for side in (source.with_suffix(".xmp"), source.with_name(source.name + ".xmp"))
                if side.is_file())

    def missing_group_files(self, mode="original"):
        extensions = {"jpeg": JPEG_FORMATS, "raw": RAW_FORMATS}.get(mode)
        missing = {}
        for group in self.groups:
            absent = []
            for member in group.members:
                for name in (member, self.pairs.get(member)):
                    if name:
                        path = self.root / name
                        if (extensions is None or path.suffix.lower() in extensions) and not path.is_file():
                            absent.append(name)
            if absent:
                missing[group.id] = list(dict.fromkeys(absent))
        return missing

    def move_plan(self, mode="original", sidecars=False, destination=None):
        if destination is not None and (mode != "mixed" or not destination.is_dir()):
            raise ValueError("请选择存在的混合存放目标目录。")
        missing = self.missing_group_files(mode)
        if missing:
            raise MissingGroupFiles([(group.name, missing[group.id]) for group in self.groups if group.id in missing])
        plan, targets, folders = [], set(), {}
        companions = {}
        for group in self.groups:
            names = [name for member in group.members for name in (member, self.pairs.get(member)) if name]
            for name in names:
                source = self.checked_asset(name)
                is_raw = source.suffix.lower() in RAW_FORMATS
                if mode == "jpeg" and source.suffix.lower() not in JPEG_FORMATS:
                    continue
                if mode == "raw" and not is_raw:
                    continue
                root = self.file_root(source)
                if mode == "separate":
                    root = self.root
                if mode == "mixed":
                    root = destination or self.root
                elif mode == "separate" and is_raw and self.source.raw_folder:
                    root = self.source.raw_folder
                folder = self.group_folder(group, root)
                if mode == "separate" and is_raw and not self.source.raw_folder:
                    folder = folder.with_name(folder.name + " (RAW)")
                key = str(folder).casefold()
                if folders.setdefault(key, group.id) != group.id:
                    raise ValueError(f"有两个组使用同一个目标文件夹：{folder.name}")
                if (folder.is_symlink() or (folder.exists() and not folder.is_dir())
                        or not folder.resolve().is_relative_to(root)):
                    raise ValueError(f"目标位置不是可以使用的文件夹：{folder}")
                if source.is_symlink() or not source.is_file():
                    raise ValueError(f"找不到可移动的原片：{source}")
                target = folder / source.name
                key = str(target).casefold()
                if key in targets:
                    raise ValueError(f"目标有重名文件：{target}")
                targets.add(key)
                if sidecars:
                    for side in self.xmp_files(source):
                        dest = folder / side.name
                        if side.is_symlink():
                            raise ValueError(f"附属文件归属不明确：{side}")
                        owner, previous = companions.setdefault(side, (name, dest))
                        if previous == dest:
                            continue
                        if mode == "separate" and self.pairs.get(owner) == name:
                            companions[side] = name, dest
                        elif mode != "separate" or self.pairs.get(name) != owner:
                            raise ValueError(f"附属文件归属不明确：{side}")
                if str(source).casefold() == key:
                    continue
                if target.exists() or target.is_symlink():
                    raise ValueError(f"目标已有同名文件：{target}")
                plan.append((source, target))
        for side, (_, dest) in companions.items():
            key = str(dest).casefold()
            if key in targets or (side != dest and (dest.exists() or dest.is_symlink())):
                raise ValueError(f"附属文件目标重名：{dest}")
            targets.add(key)
            if side != dest:
                plan.append((side, dest))
        return plan

    def apply_moves(self, approved, record=None, *, create_folder=None, mode="original", sidecars=False, destination=None):
        if approved != self.move_plan(mode, sidecars, destination):
            raise ValueError("目录内容已变化，请重新预览。")
        folders = list(self.written_folders)
        if destination:
            folders = sorted(set(folders).union(str(target.parent) for _, target in approved))
        self.relocate(approved, record, create_folder=create_folder, written_folders=folders)

    def relocate(self, approved, record=None, *, create_folder=None, written_folders=None):
        moved, created = [], []
        updated = deepcopy(self)
        if written_folders is not None:
            updated.written_folders = written_folders
        replacements = {self.name(a): self.name(b) for a, b in approved}
        moved_paths = {str(a): str(b) for a, b in approved}
        updated.assets = [replacements.get(name, name) for name in updated.assets]
        updated.pairs = {replacements.get(jpeg, jpeg): replacements.get(raw, raw)
                         for jpeg, raw in updated.pairs.items()}
        updated.ratings = {replacements.get(k, k): v for k, v in updated.ratings.items()}
        updated.references = {replacements.get(k, k): moved_paths.get(v, v)
                              for k, v in updated.references.items()}
        for item in updated.adjustments:
            item["source"] = replacements.get(item["source"], item["source"])
            item["reference"] = moved_paths.get(item["reference"], item["reference"])
            if "reference_source" in item:
                item["reference_source"] = moved_paths.get(item["reference_source"], item["reference_source"])
        for group in updated.groups:
            group.screenshot = moved_paths.get(group.screenshot, group.screenshot)
            group.members = [replacements.get(name, name) for name in group.members]
            group.cover = replacements.get(group.cover, group.cover)
        try:
            for source, target in approved:
                if not target.parent.exists():
                    if create_folder is None:
                        target.parent.mkdir()
                    else:
                        create_folder(target.parent)
                    created.append(target.parent)
                if target.exists():
                    raise FileExistsError(target)
                # Windows rename fails if the destination appears concurrently.
                move_file(source, target)
                moved.append((source, target))
            if record:
                updated.save(record)
        except OSError as error:
            failures = []
            for source, target in reversed(moved):
                try:
                    if source.exists():
                        raise FileExistsError(source)
                    move_file(target, source)
                except OSError:
                    failures.append(f"{target} → {source}")
            for folder in reversed(created):
                try:
                    folder.rmdir()
                except OSError:
                    pass
            if failures:
                raise OSError(f"{error}\n以下文件未能移回，请检查：\n" + "\n".join(failures)) from error
            raise
        self.assets, self.groups = updated.assets, updated.groups
        self.ratings, self.adjustments = updated.ratings, updated.adjustments
        self.references = updated.references
        self.written_folders = updated.written_folders
        self.pairs = updated.pairs
