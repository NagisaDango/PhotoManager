"""Maintenance operations for the two regenerable SQLite caches."""
from contextlib import closing
import sqlite3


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
