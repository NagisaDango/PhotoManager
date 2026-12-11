"""On-disk thumbnails shared by the photo grid and cover strip."""
from collections import OrderedDict
from contextlib import ExitStack, closing
from io import BytesIO
import os
import sqlite3
from threading import Lock

from PIL import Image, ImageOps

from .cache import clear_database
from photomanager.vision.photo_decode import open_photo


def normalized_path(path):
    return os.path.normcase(os.path.abspath(path))


def thumbnail_key(path):
    stat = path.stat()
    key = normalized_path(path)
    version = f"1:{stat.st_dev}:{stat.st_ino}:{stat.st_size}:{stat.st_mtime_ns}"
    return key, version


def read_thumbnail(connection, key, version):
    row = connection.execute(
        "SELECT jpeg FROM thumbnails WHERE path=? AND version=?", (key, version)
    ).fetchone()
    if row:
        try:
            with Image.open(BytesIO(row[0])) as cached:
                return cached.convert("RGB")
        except (OSError, ValueError):
            return None
    return None


def decode_thumbnail(path):
    with open_photo(path, preview=True) as source:
        if source.format == "JPEG":
            source.draft("RGB", (420, 280))
        image = ImageOps.exif_transpose(source).convert("RGB")
        image.thumbnail((350, 228), Image.Resampling.LANCZOS)
        return image


class ThumbnailCache:
    def __init__(self, database):
        self.database = database
        self.enabled = True
        self.memory = OrderedDict()
        self.memory_lock = Lock()
        self.locks = tuple(Lock() for _ in range(32))

    def clear(self):
        self.enabled = False
        with self.memory_lock:
            self.memory.clear()
        with ExitStack() as stack:
            for lock in self.locks:
                stack.enter_context(lock)
            clear_database(self.database)

    def relocate(self, moves):
        """Move cached JPEGs whose file identity survived a rename."""
        if not moves or not self.enabled or not self.database.is_file():
            return
        with ExitStack() as stack:
            for lock in self.locks:
                stack.enter_context(lock)
            if not self.enabled:
                return
            rows = []
            for source, target in moves:
                try:
                    destination, version = thumbnail_key(target)
                except FileNotFoundError:
                    continue
                rows.append((destination, normalized_path(source), version))
            with closing(sqlite3.connect(self.database, timeout=0.5)) as connection, connection:
                table = connection.execute(
                    "SELECT 1 FROM sqlite_master WHERE type='table' AND name='thumbnails'"
                ).fetchone()
                if table:
                    connection.executemany(
                        "UPDATE OR REPLACE thumbnails SET path=? WHERE path=? AND version=?", rows
                    )

    def cached_image(self, key, version):
        with self.memory_lock:
            image = self.memory.get((key, version))
            if image is not None:
                self.memory.move_to_end((key, version))
                return image.copy()
        return None

    def remember_image(self, key, version, image):
        with self.memory_lock:
            self.memory[key, version] = image.copy()
            self.memory.move_to_end((key, version))
            while len(self.memory) > 192:
                self.memory.popitem(last=False)
        return image

    def peek(self, path):
        """Read a saved preview without decoding the source image on a cache miss."""
        if not self.enabled or not self.database.is_file():
            return None
        try:
            key, version = thumbnail_key(path)
            with closing(sqlite3.connect(self.database, timeout=0.1)) as connection:
                image = self.cached_image(key, version)
                if image is not None:
                    return image
                image = read_thumbnail(connection, key, version)
                return self.remember_image(key, version, image) if image is not None else None
        except (OSError, sqlite3.Error):
            return None

    def get(self, path):
        key, version = thumbnail_key(path)
        with self.locks[hash(key) % len(self.locks)]:
            if not self.enabled:
                return decode_thumbnail(path)
            image = self.cached_image(key, version)
            if image is not None:
                return image
            try:
                self.database.parent.mkdir(parents=True, exist_ok=True)
                connection = sqlite3.connect(self.database, timeout=0.5)
                with closing(connection), connection:
                    connection.execute(
                        "CREATE TABLE IF NOT EXISTS thumbnails (path TEXT PRIMARY KEY, version TEXT, jpeg BLOB)"
                    )
                    cached = read_thumbnail(connection, key, version)
            except (OSError, sqlite3.Error):
                return decode_thumbnail(path)
            if cached is not None:
                return self.remember_image(key, version, cached)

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
            return self.remember_image(key, version, image)
