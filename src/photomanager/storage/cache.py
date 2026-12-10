"""Maintenance operations for the two regenerable SQLite caches."""
from contextlib import closing
import sqlite3
from pathlib import Path
from tempfile import TemporaryDirectory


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
    with TemporaryDirectory(dir=destination) as directory:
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
