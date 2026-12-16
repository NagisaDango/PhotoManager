"""Durable comparison pairs, independent of saved group records."""
from contextlib import closing, contextmanager
from os.path import normcase
import sqlite3


class AdjustmentStore:
    def __init__(self, database):
        self.database = database

    @contextmanager
    def connect(self):
        self.database.parent.mkdir(parents=True, exist_ok=True)
        with closing(sqlite3.connect(self.database)) as db, db:
            db.execute(
                "CREATE TABLE IF NOT EXISTS pairs (folder TEXT NOT NULL, source TEXT NOT NULL, "
                "reference TEXT NOT NULL, path TEXT NOT NULL, reference_source TEXT NOT NULL, "
                "PRIMARY KEY (folder, path))"
            )
            db.execute("CREATE TABLE IF NOT EXISTS superseded (folder TEXT NOT NULL, path TEXT NOT NULL, "
                       "PRIMARY KEY (folder, path))")
            yield db

    def save(self, root, pair, *, replace_path=None):
        with self.connect() as db:
            if replace_path is not None:
                folder = normcase(str(root))
                db.execute("INSERT OR IGNORE INTO superseded VALUES (?, ?)", (folder, replace_path))
                changed = db.execute("UPDATE pairs SET source=?, reference=?, path=?, reference_source=? "
                                     "WHERE folder=? AND path=?",
                                     (pair["source"], pair["reference"], pair["path"], pair["reference_source"],
                                      folder, replace_path))
                if changed.rowcount:
                    return
            db.execute("INSERT OR IGNORE INTO pairs VALUES (?, ?, ?, ?, ?)",
                       (normcase(str(root)), pair["source"], pair["reference"], pair["path"],
                        pair["reference_source"]))

    def remove(self, root, path):
        folder = normcase(str(root))
        with self.connect() as db:
            db.execute("INSERT OR IGNORE INTO superseded VALUES (?, ?)", (folder, path))
            db.execute("DELETE FROM pairs WHERE folder = ? AND path = ?", (folder, path))

    def load(self, root):
        with self.connect() as db:
            db.row_factory = sqlite3.Row
            return [dict(row) for row in db.execute(
                "SELECT source, reference, path, reference_source FROM pairs WHERE folder = ? ORDER BY rowid",
                (normcase(str(root)),),
            )]

    def active_by_folder(self):
        if not self.database.is_file():
            return {}
        results = {}
        with self.connect() as db:
            db.row_factory = sqlite3.Row
            for row in db.execute(
                "SELECT p.* FROM pairs p LEFT JOIN superseded s USING (folder, path) "
                "WHERE s.path IS NULL ORDER BY p.rowid"
            ):
                pair = dict(row)
                results.setdefault(pair.pop("folder"), []).append(pair)
        return results

    def superseded(self, root):
        with self.connect() as db:
            return {row[0] for row in db.execute("SELECT path FROM superseded WHERE folder = ?",
                                                 (normcase(str(root)),))}

    def move(self, root, replacements):
        folder = normcase(str(root))
        with self.connect() as db:
            db.executemany("UPDATE pairs SET source = ? WHERE folder = ? AND source = ?",
                           ((new, folder, old) for old, new in replacements.items()))
            db.executemany("UPDATE pairs SET reference_source = ? WHERE folder = ? AND reference_source = ?",
                           ((str(root / new), folder, str(root / old)) for old, new in replacements.items()))
