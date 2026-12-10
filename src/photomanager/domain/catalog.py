"""Persistent composition groups and explicit filesystem operations."""
from copy import deepcopy
from dataclasses import asdict, dataclass, field
import json
import os
from pathlib import Path
import re
from tempfile import NamedTemporaryFile
from uuid import uuid4

FORMATS = {".jpg", ".jpeg", ".png", ".webp", ".tif", ".tiff", ".bmp"}


@dataclass
class Group:
    name: str
    members: list[str]
    cover: str
    id: str = field(default_factory=lambda: uuid4().hex)
    screenshot: str = ""
    manual_cover: bool = False


@dataclass
class Catalog:
    root: Path
    groups: list[Group] = field(default_factory=list)
    assets: list[str] = field(default_factory=list)

    ratings: dict = field(default_factory=dict)
    adjustments: list = field(default_factory=list)
    references: dict = field(default_factory=dict)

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
        payload = {"version": 2, "ratings": self.ratings, "adjustments": self.adjustments,
                   "references": self.references, "root": str(self.root), "assets": self.assets,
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
        if data["version"] not in (1, 2):
            raise ValueError("暂不支持这个记录版本。")
        root = Path(data["root"]).resolve()
        if not root.is_dir():
            raise ValueError(f"照片目录不存在：{root}")
        groups = [Group(**item) for item in data["groups"]]
        seen, ids = set(), set()
        for group in groups:
            if group.id in ids or not group.members or group.cover not in group.members:
                raise ValueError("记录的分组、封面或编号无效。")
            ids.add(group.id)
            for name in group.members:
                path = Path(name)
                if path.is_absolute() or ".." in path.parts or not path.parts:
                    raise ValueError("记录含无效照片路径。")
                if name.casefold() in seen:
                    raise ValueError("记录中有重复的分组成员。")
                seen.add(name.casefold())
        assets = list(dict.fromkeys([*data.get("assets", []), *(name for g in groups for name in g.members)]))
        for name in assets:
            path = Path(name)
            if path.is_absolute() or path.drive or ".." in path.parts or not path.parts:
                raise ValueError("记录含无效照片路径。")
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
        return cls(root, groups, assets, ratings, results, references)

    def move_plan(self):
        plan, targets, folders = [], set(), set()
        for group in self.groups:
            safe = re.sub(r'[<>:"/\\|?*\x00-\x1f]', "_", group.name).strip(" .")
            folder = self.root / f"分组 - {safe[:80] or group.id[:8]}"
            key = str(folder).casefold()
            if key in folders:
                raise ValueError(f"有两个组使用同一个目标文件夹：{folder.name}")
            folders.add(key)
            if folder.is_symlink() or (folder.exists() and not folder.is_dir()):
                raise ValueError(f"目标位置不是可以使用的文件夹：{folder}")
            if not folder.resolve().is_relative_to(self.root):
                raise ValueError(f"目标文件夹不在原目录内：{folder}")
            for member in group.members:
                source = self.root / member
                if source.is_symlink() or not source.is_file() or not source.resolve().is_relative_to(self.root):
                    raise ValueError(f"找不到可移动的原片：{source}")
                target = folder / source.name
                key = str(target).casefold()
                if key in targets:
                    raise ValueError(f"目标有重名文件：{target}")
                targets.add(key)
                if str(source).casefold() == key:
                    continue
                if target.exists() or target.is_symlink():
                    raise ValueError(f"目标已有同名文件：{target}")
                plan.append((source, target))
        return plan

    def apply_moves(self, approved, record=None, *, create_folder=None):
        if approved != self.move_plan():
            raise ValueError("目录内容已变化，请重新预览。")
        self.relocate(approved, record, create_folder=create_folder)

    def relocate(self, approved, record=None, *, create_folder=None):
        moved, created = [], []
        updated = deepcopy(self)
        replacements = {str(a.relative_to(self.root)): str(b.relative_to(self.root)) for a, b in approved}
        moved_paths = {str(a): str(b) for a, b in approved}
        updated.assets = [replacements.get(name, name) for name in updated.assets]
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
                source.rename(target)
                moved.append((source, target))
            if record:
                updated.save(record)
        except OSError as error:
            failures = []
            for source, target in reversed(moved):
                try:
                    if source.exists():
                        raise FileExistsError(source)
                    target.rename(source)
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
