"""Maintenance operations for the two regenerable SQLite caches."""
from contextlib import closing, contextmanager
from hashlib import sha256
import os
import re
import shutil
import stat
import sqlite3
from pathlib import Path
from tempfile import TemporaryDirectory, gettempdir


CACHE_TABLES = {"thumbnails.sqlite3": "thumbnails", "features.sqlite3": "features"}


def clear_database(path):
    table = CACHE_TABLES.get(path.name)
    if table is None:
        raise ValueError("无法清理未知类型的缓存。")
    if not path.is_file():
        return
    with closing(sqlite3.connect(path.as_uri() + "?mode=rw", uri=True)) as db:
        exists = db.execute(
            "SELECT 1 FROM sqlite_master WHERE type = 'table' AND name = ?", (table,)
        ).fetchone()
        if exists is None:
            raise ValueError(f"缓存文件格式不符合预期，已跳过：{path.name}")
        with db:
            db.execute(f"DELETE FROM {table}")
        db.execute("VACUUM")

def copy_caches(source, destination):
    """Stage SQLite snapshots, preserving any cache entries in the destination."""
    source, destination = source.resolve(), destination.resolve()
    if source == destination:
        return ()
    destination.mkdir(parents=True, exist_ok=True)
    copied = []
    with tracked_temporary_directory(destination, "cache") as directory:
        for name, table in CACHE_TABLES.items():
            old, target = source / name, destination / name
            if not old.is_file():
                continue
            if old.is_symlink() or target.is_symlink() or (target.exists() and old.samefile(target)):
                raise ValueError(f"Cannot safely migrate {name}")
            staged = Path(directory) / name
            base = target if target.exists() else old
            with closing(sqlite3.connect(base.as_uri() + "?mode=ro", uri=True)) as db:
                with closing(sqlite3.connect(staged.as_uri(), uri=True)) as snapshot:
                    db.backup(snapshot)
                    if base == target:
                        snapshot.execute("ATTACH DATABASE ? AS previous", (old.as_uri() + "?mode=ro",))
                        with snapshot:
                            snapshot.execute(f"INSERT OR REPLACE INTO main.{table} SELECT * FROM previous.{table}")
            copied.append((staged, target, old))
        for staged, target, _ in copied:
            staged.replace(target)
    return tuple(old for _, _, old in copied)

_TEMP_ARTIFACT = re.compile(r"\.photomanager-(snapshot|cache|export|stage)-(\d+)-[a-z0-9_]{8}(?:\.(?:png|gif))?")


def marker_for(path):
    digest = sha256(os.fsencode(path)).hexdigest()
    return Path(gettempdir()) / f".photomanager-temp-{digest}.path"


@contextmanager
def track_temporary_path(path):
    path = path.resolve()
    marker = marker_for(path)
    marker.write_text(str(path), encoding="utf-8")
    try:
        yield
    finally:
        if not path.exists():
            marker.unlink(missing_ok=True)


@contextmanager
def tracked_temporary_directory(parent, kind):
    temporary = TemporaryDirectory(prefix=f".photomanager-{kind}-{os.getpid()}-", dir=parent)
    with track_temporary_path(Path(temporary.name)), temporary as directory:
        yield directory


def process_exists(pid):
    if os.name == "nt":
        import ctypes
        from ctypes import wintypes
        kernel = ctypes.WinDLL("kernel32", use_last_error=True)
        kernel.OpenProcess.argtypes = (wintypes.DWORD, wintypes.BOOL, wintypes.DWORD)
        kernel.OpenProcess.restype = wintypes.HANDLE
        kernel.CloseHandle.argtypes = (wintypes.HANDLE,)
        handle = kernel.OpenProcess(0x1000, False, pid)
        if handle:
            kernel.CloseHandle(handle)
            return True
        return ctypes.get_last_error() != 87  # ERROR_INVALID_PARAMETER: no such process
    try:
        os.kill(pid, 0)
    except ProcessLookupError:
        return False
    except (PermissionError, OverflowError):
        return True
    return True


def clear_abandoned_temporary_files(cache_dir, export_dirs=(), stage_dirs=()):
    roots = {}
    for directory, kind in [(Path(gettempdir()), "snapshot"), (cache_dir, "cache"),
                            *((path, "export") for path in export_dirs),
                            *((path, "stage") for path in stage_dirs)]:
        roots.setdefault(directory.resolve(), set()).add(kind)
    owners = {}
    candidates = {}
    for root, kinds in roots.items():
        if not root.is_dir():
            continue
        for path in root.glob(".photomanager-*"):
            match = _TEMP_ARTIFACT.fullmatch(path.name)
            if match and match[1] in kinds:
                candidates[path] = None
    for marker in Path(gettempdir()).glob(".photomanager-temp-*.path"):
        try:
            if marker.is_symlink() or marker.stat().st_size > 131072:
                continue
            path = Path(marker.read_text(encoding="utf-8"))
        except (OSError, UnicodeError, ValueError):
            continue
        if path.is_absolute() and marker_for(path) == marker and _TEMP_ARTIFACT.fullmatch(path.name):
            candidates[path] = marker
    for path, marker in candidates.items():
        match = _TEMP_ARTIFACT.fullmatch(path.name)
        pid = int(match[2])
        if not 0 < pid <= 0xffffffff:
            continue
        if pid not in owners:
            owners[pid] = process_exists(pid)
        if owners[pid]:
            continue
        try:
            info = path.lstat()
        except FileNotFoundError:
            if marker is not None:
                marker.unlink(missing_ok=True)
            continue
        if (getattr(info, "st_file_attributes", 0) & stat.FILE_ATTRIBUTE_REPARSE_POINT
                or path.is_symlink() or path.resolve() != path):
            continue
        if match[1] == "export" and path.is_file():
            path.unlink()
        elif match[1] != "export" and path.is_dir():
            shutil.rmtree(path)
        if marker is not None and not path.exists():
            marker.unlink(missing_ok=True)
