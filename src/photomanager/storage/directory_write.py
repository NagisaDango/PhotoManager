"""Journaled writes to photo folders and Windows folder icons."""
import ctypes
import hashlib
import json
import os
from pathlib import Path
import stat
import time
from .cache import tracked_temporary_directory

from PIL import Image, ImageOps
from photomanager.domain.photo_source import asset_name
from photomanager.vision.photo_decode import RAW_FORMATS, JPEG_FORMATS, open_photo


ICON = "PhotoManager-cover.ico"
INI = "desktop.ini"


def identity(path):
    info = path.stat(follow_symlinks=False)
    if not stat.S_ISREG(info.st_mode):
        raise ValueError(f"不是普通文件：{path}")
    return [info.st_dev, info.st_ino, info.st_size, info.st_mtime_ns]


def content_signature(path):
    identity(path)
    with path.open("rb") as stream:
        digest = hashlib.sha256()
        for block in iter(lambda: stream.read(1024 * 1024), b""):
            digest.update(block)
    return {"sha256": digest.hexdigest()}


def move_signature(source, target):
    base = target.parent if target.parent.exists() else target.parent.parent
    if source.stat().st_dev != base.stat().st_dev:
        return content_signature(source)
    return identity(source)


def attributes(path, flags):
    if not ctypes.windll.kernel32.SetFileAttributesW(str(path), flags):
        raise OSError(f"无法设置文件属性：{path}")


def notify_folder(folder, *, contents=False):
    event = 0x00001000 if contents else 0x00002000  # SHCNE_UPDATEDIR / SHCNE_UPDATEITEM
    flags = 0x0005 | (0x1000 if contents else 0)  # SHCNF_PATHW / SHCNF_FLUSH
    ctypes.windll.shell32.SHChangeNotify(event, flags, ctypes.c_wchar_p(str(folder)), None)


def invalidate_shell_images():
    # SHCNE_ASSOCCHANGED invalidates the Shell icon and thumbnail caches.
    ctypes.windll.shell32.SHChangeNotify(0x08000000, 0x1000, None, None)


def set_cover(folder, photo):
    icon, ini = folder / ICON, folder / INI
    original = folder.stat().st_file_attributes
    created = []
    try:
        with open_photo(photo, preview=True) as image:
            if image.format == "JPEG":
                image.draft("RGB", (256, 256))
            preview = ImageOps.exif_transpose(image)
            preview.thumbnail((256, 256), Image.Resampling.LANCZOS)
            preview = preview.convert("RGBA")
            canvas = Image.new("RGBA", (256, 256))
            canvas.paste(preview, ((256 - preview.width) // 2, (256 - preview.height) // 2))
            with icon.open("xb") as stream:
                created.append(icon)
                canvas.save(stream, format="ICO")
        with ini.open("xb") as stream:
            created.append(ini)
            stream.write(f"[.ShellClassInfo]\r\nIconResource={ICON},0\r\n".encode("utf-16"))
        for path in created:
            attributes(path, stat.FILE_ATTRIBUTE_HIDDEN | stat.FILE_ATTRIBUTE_SYSTEM)
        attributes(folder, original | stat.FILE_ATTRIBUTE_READONLY)
    except (OSError, ValueError):
        for path in reversed(created):
            path.unlink(missing_ok=True)
        raise
    return {"attributes": original, "files": {path.name: identity(path) for path in created}}


class DirectoryWrite:
    def __init__(self, root, raw_folder=None):
        self.root = root.resolve()
        self.raw_folder = raw_folder
        self.written_folders = set()

    @property
    def pending(self):
        return max(self.root.glob(".photomanager-write-*.json"), key=lambda path: path.name, default=None)

    def relative(self, path):
        return asset_name(self.root, path)

    def checked_path(self, name):
        relative = Path(name)
        if ".." in relative.parts or not relative.parts:
            raise ValueError(f"撤销记录包含无效路径：{name}")
        root = self.raw_folder if relative.is_absolute() else self.root
        path = self.root / relative
        if (path == path.resolve() and any(str(folder) in self.written_folders and folder.name.startswith("分组 - ")
                                          for folder in (path, path.parent))):
            return path
        if root is None or (relative.anchor and not relative.is_absolute()):
            raise ValueError(f"撤销记录包含无效路径：{name}")
        path = self.root / relative
        if path.resolve() != path or not path.resolve().is_relative_to(root):
            raise ValueError(f"撤销路径已重定向：{path}")
        return path

    def cover_folders(self, catalog, plan, mode="original", destination=None):
        targets = dict(plan)
        for group in catalog.groups:
            destinations = {}
            for member in group.members:
                for name in (member, catalog.pairs.get(member)):
                    if name:
                        source = self.root / name
                        if mode == "jpeg" and source.suffix.lower() not in JPEG_FORMATS:
                            continue
                        if mode == "raw" and source.suffix.lower() not in RAW_FORMATS:
                            continue
                        target = targets.get(source, source)
                        root = catalog.file_root(source)
                        primary = catalog.group_folder(group, self.root)
                        if mode == "mixed" and target.parent != catalog.group_folder(group, destination or self.root):
                            continue
                        if target.parent in (catalog.group_folder(group, destination or self.root), catalog.group_folder(group, root), primary,
                                             primary.with_name(primary.name + " (RAW)")):
                            if target.parent not in destinations or member == group.cover:
                                destinations[target.parent] = target
            for folder, photo in destinations.items():
                yield group, folder, photo

    def apply(self, catalog, plan, record, use_cover, *, mode="original", sidecars=False, destination=None):
        folders = {target.parent for _, target in plan}
        created = sorted(self.relative(folder) for folder in folders if not folder.exists())
        self.written_folders = set(catalog.written_folders)
        if destination:
            self.written_folders.update(str(folder) for folder in folders)
        journal = {
            "previous_folders": catalog.written_folders.copy(),
            "written_folders": sorted(self.written_folders),
            "moves": [[self.relative(source), self.relative(target), move_signature(source, target)]
                      for source, target in plan],
            "created": created,
            "icons": {},
        }
        path = self.root / f".photomanager-write-{time.time_ns()}.json"
        with path.open("x", encoding="utf-8") as stream:
            json.dump(journal, stream, ensure_ascii=False)
        errors = []
        cover_sources = {}
        if use_cover and os.name == "nt":
            before = dict((target, source) for source, target in plan)
            cover_sources = {folder: before.get(photo, photo)
                             for _, folder, photo in self.cover_folders(catalog, plan, mode, destination)}

        def save_journal():
            temporary = path.with_suffix(".tmp")
            temporary.write_text(json.dumps(journal, ensure_ascii=False), encoding="utf-8")
            temporary.replace(path)

        unpublished = []

        def create_folder(folder):
            if folder not in cover_sources:
                folder.mkdir()
                return
            with tracked_temporary_directory(folder.parent, "stage") as temporary:
                staging_root = Path(temporary)
                attributes(staging_root, stat.FILE_ATTRIBUTE_HIDDEN)
                staging = staging_root / folder.name
                staging.mkdir()
                try:
                    cover = set_cover(staging, cover_sources[folder])
                except (OSError, ValueError):
                    folder.mkdir()
                    return
                name = self.relative(folder)
                journal["icons"][name] = cover
                try:
                    save_journal()
                    attributes(staging, cover["attributes"] | stat.FILE_ATTRIBUTE_READONLY
                               | stat.FILE_ATTRIBUTE_HIDDEN)
                    staging.rename(folder)
                    unpublished.append((folder, cover["attributes"] | stat.FILE_ATTRIBUTE_READONLY))
                except OSError:
                    journal["icons"].pop(name)
                    attributes(staging, cover["attributes"])
                    raise

        try:
            catalog.apply_moves(plan, record, create_folder=create_folder, mode=mode, sidecars=sidecars, destination=destination)
        except (OSError, ValueError):
            if all(source.is_file() and not target.exists() for source, target in plan):
                self.clean_folders(journal, errors)
                if not errors:
                    path.unlink()
            raise
        finally:
            for folder, flags in unpublished:
                if folder.is_dir():
                    try:
                        attributes(folder, flags)
                    except OSError as error:
                        errors.append(str(error))
        if use_cover and os.name == "nt":
            refreshed = []
            for group, folder, photo in self.cover_folders(catalog, [], mode, destination):
                try:
                    existing = folder / INI
                    if existing.is_file() and (folder / ICON).is_file():
                        try:
                            if existing.read_text(encoding="utf-16") == f"[.ShellClassInfo]\nIconResource={ICON},0\n":
                                refreshed.append(folder)
                                continue
                        except UnicodeError:
                            pass
                    journal["icons"][self.relative(folder)] = set_cover(folder, photo)
                    refreshed.append(folder)
                    save_journal()
                except (OSError, ValueError) as error:
                    errors.append(f"{group.name}：{error}")
            for folder in refreshed:
                notify_folder(folder)
            if refreshed:
                invalidate_shell_images()
                for parent in {folder.parent for folder in refreshed}:
                    notify_folder(parent, contents=True)
        if not plan and not journal["icons"]:
            path.unlink()
        return errors

    def undo_plan(self):
        return self.read_undo(self.pending)[1]

    def read_undo(self, path):
        if not path or path.is_symlink():
            raise ValueError("找不到有效的撤销记录。")
        data = json.loads(path.read_text(encoding="utf-8"))
        self.written_folders = set(data.get("written_folders", []))
        plan = []
        for before, after, signature in data["moves"]:
            source, target = self.checked_path(after), self.checked_path(before)
            signature_for = content_signature if isinstance(signature, dict) else identity
            if target.is_file() and signature_for(target) == signature and not source.exists():
                continue
            if target.exists() or target.is_symlink():
                raise FileExistsError(f"原位置已有文件：{target}")
            if signature_for(source) != signature:
                raise ValueError(f"照片已修改或替换：{source}")
            plan.append((source, target))
        return data, plan

    def undo(self, catalog, approved, record):
        path = self.pending
        data, plan = self.read_undo(path)
        if approved != plan:
            raise ValueError("目录内容已变化，请重新预览。")
        catalog.relocate(plan, record, written_folders=data.get("previous_folders"))
        errors = []
        self.clean_folders(data, errors)
        try:
            path.rename(path.with_name(path.name.replace(".photomanager-write-", ".photomanager-restored-", 1)))
        except OSError as error:
            errors.append(str(error))
        return errors


    def clean_folders(self, data, errors):
        for name, cover in data["icons"].items():
            try:
                folder = self.checked_path(name)
                if all(identity(folder / filename) == cover["files"][filename]
                       for filename in (ICON, INI)):
                    for filename in (INI, ICON):
                        (folder / filename).unlink()
                    attributes(folder, cover["attributes"])
                    notify_folder(folder)
                else:
                    errors.append(f"文件夹图标已被修改，保留当前设置：{folder}")
            except (OSError, ValueError, KeyError) as error:
                errors.append(str(error))
        if data["icons"] and os.name == "nt":
            invalidate_shell_images()
            notify_folder(self.root, contents=True)
            if self.raw_folder is not None:
                notify_folder(self.raw_folder, contents=True)
        for name in reversed(data["created"]):
            try:
                folder = self.checked_path(name)
                if folder.is_dir() and not any(folder.iterdir()):
                    folder.rmdir()
            except (OSError, ValueError) as error:
                errors.append(str(error))
