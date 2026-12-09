"""On-disk thumbnails shared by the photo grid and cover strip."""
from contextlib import ExitStack, closing
from io import BytesIO
import os
import sqlite3
from threading import Lock

from PIL import Image, ImageOps

from .cache import clear_database


def decode_thumbnail(path):
    with Image.open(path) as source:
        if source.format == "JPEG":
            source.draft("RGB", (420, 280))
        image = ImageOps.exif_transpose(source).convert("RGB")
        image.thumbnail((350, 228), Image.Resampling.LANCZOS)
        return image


class ThumbnailCache:
    def __init__(self, database):
        self.database = database
        self.enabled = True
        self.locks = tuple(Lock() for _ in range(32))

    def clear(self):
        self.enabled = False
        with ExitStack() as stack:
            for lock in self.locks:
                stack.enter_context(lock)
            clear_database(self.database)

    def get(self, path):
        stat = path.stat()
        key = os.path.normcase(os.path.abspath(path))
        version = f"1:{stat.st_dev}:{stat.st_ino}:{stat.st_size}:{stat.st_mtime_ns}"
        with self.locks[hash(key) % len(self.locks)]:
            if not self.enabled:
                return decode_thumbnail(path)
            try:
                self.database.parent.mkdir(parents=True, exist_ok=True)
                connection = sqlite3.connect(self.database, timeout=0.5)
                with closing(connection), connection:
                    connection.execute(
                        "CREATE TABLE IF NOT EXISTS thumbnails (path TEXT PRIMARY KEY, version TEXT, jpeg BLOB)"
                    )
                    row = connection.execute(
                        "SELECT jpeg FROM thumbnails WHERE path=? AND version=?", (key, version)
                    ).fetchone()
            except (OSError, sqlite3.Error):
                return decode_thumbnail(path)
            if row:
                try:
                    with Image.open(BytesIO(row[0])) as cached:
                        return cached.convert("RGB")
                except (OSError, ValueError):
                    pass

            image = decode_thumbnail(path)
            data = BytesIO()
            image.save(data, format="JPEG", quality=88)
            try:
                connection = sqlite3.connect(self.database, timeout=0.5)
                with closing(connection), connection:
                    connection.execute("INSERT OR REPLACE INTO thumbnails VALUES (?, ?, ?)",
                                       (key, version, data.getvalue()))
            except sqlite3.Error:
                pass
            return image
