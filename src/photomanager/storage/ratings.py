"""Persistent manual ratings, independent of saved group records."""
from contextlib import contextmanager, closing
import os
import sqlite3


class RatingStore:
    def __init__(self, database):
        self.database = database

    @contextmanager
    def connect(self):
        self.database.parent.mkdir(parents=True, exist_ok=True)
        with closing(sqlite3.connect(self.database)) as connection, connection:
            connection.execute(
                "CREATE TABLE IF NOT EXISTS ratings (folder TEXT, photo TEXT, score INTEGER, "
                "PRIMARY KEY (folder, photo))"
            )
            yield connection

    def load(self, root, legacy):
        folder = os.path.normcase(str(root))
        with self.connect() as db:
            db.executemany("INSERT OR IGNORE INTO ratings VALUES (?, ?, ?)",
                           ((folder, name, score) for name, score in legacy.items()))
            return dict(db.execute("SELECT photo, score FROM ratings WHERE folder = ?", (folder,)))

    def save(self, root, names, score):
        self.save_files(((root, name) for name in names), score)

    def save_files(self, files, score):
        with self.connect() as db:
            db.executemany("INSERT OR REPLACE INTO ratings VALUES (?, ?, ?)",
                           ((os.path.normcase(str(folder)), name, score) for folder, name in files))

    def move(self, root, replacements):
        folder = os.path.normcase(str(root))
        with self.connect() as db:
            for old, new in replacements.items():
                db.execute("DELETE FROM ratings WHERE folder = ? AND photo = ?", (folder, new))
                db.execute("UPDATE ratings SET photo = ? WHERE folder = ? AND photo = ?", (new, folder, old))
