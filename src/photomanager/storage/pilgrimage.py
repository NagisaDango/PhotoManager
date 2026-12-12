"""Persistent screenshot collection and photo relationships for one catalog."""
from hashlib import sha256
from io import BytesIO
import json
from os import replace
from os.path import normcase
from pathlib import Path
from tempfile import NamedTemporaryFile

from PIL import Image

MODES = ("分组检索", "逐图检索")
OLD_MODES = dict(zip(("快速检索", "深度检索"), MODES))
# Initial defaults from the existing case2 reference and unrelated real photographs.
DEFAULT_THRESHOLDS = dict(zip(MODES, (.65, .65)))
SCREENSHOT_FORMATS = {".jpg", ".jpeg", ".png", ".webp", ".bmp", ".tif", ".tiff"}


def save_json(path, value):
    path.parent.mkdir(parents=True, exist_ok=True)
    temporary = None
    try:
        with NamedTemporaryFile(mode="w", encoding="utf-8", dir=path.parent, delete=False) as stream:
            temporary = Path(stream.name)
            json.dump(value, stream, ensure_ascii=False)
        replace(temporary, path)
    finally:
        if temporary is not None:
            temporary.unlink(missing_ok=True)


def clear_recommendations(path, data=None):
    if data is None:
        data = json.loads(path.read_text(encoding="utf-8"))
    shots = data.get("screenshots", {})
    if not data.get("index") and not any(shot.get("results") for shot in shots.values()):
        return
    updated = {**data, "index": {}, "screenshots": {
        key: {**shot, "results": {}} for key, shot in shots.items()
    }}
    save_json(path, updated)
    # Keep live screenshot objects in place for the open workspace.
    data["index"] = {}
    for shot in shots.values():
        shot["results"] = {}


def manage_all_catalogs(directory, loaded, adjustments, *, batch, undo=False):
    """Apply the same reversible operation to stored catalogs, including unopened ones."""
    errors, changed = [], {}
    directories = set(loaded) | set(adjustments)
    directories.update(path.parent.name for path in directory.glob("*/pilgrimage.json"))
    for key in sorted(directories):
        folder = directory / key
        if folder.is_symlink() or folder.is_junction() or (folder / "pilgrimage.json").is_symlink():
            continue
        try:
            store = loaded.get(key) or PilgrimageStore.from_directory(folder)
            if undo:
                record = store.undo_deletion(batch)
                if record is not None:
                    changed[key] = record["adjustments"]
            else:
                archived = store.archived_adjustment_paths()
                pairs = [item for item in adjustments.get(key, ()) if item["path"] not in archived]
                if store.clear_catalog(pairs, batch):
                    changed[key] = pairs
        except (OSError, TypeError, ValueError, KeyError, AttributeError) as error:
            errors.append(str(error))
    return changed, errors


def latest_clear_batch(directory):
    batches = []
    for path in directory.glob("*/pilgrimage.json"):
        if path.is_symlink() or path.parent.is_symlink() or path.parent.is_junction():
            continue
        try:
            data = json.loads(path.read_text(encoding="utf-8"))
            batches.extend(record["batch"] for record in data.get("deletions", ()) if record.get("batch"))
        except (OSError, ValueError, TypeError, AttributeError):
            continue
    return max(batches, default=None)


class PilgrimagePreferences:
    def __init__(self, directory):
        self.file = directory / "ai-settings.json"
        self.thresholds = DEFAULT_THRESHOLDS.copy()
        if self.file.is_file():
            saved = json.loads(self.file.read_text(encoding="utf-8"))
            self.thresholds.update({OLD_MODES.get(key, key): value for key, value in saved.items()})

    def set_threshold(self, mode, value):
        updated = {**self.thresholds, mode: value}
        save_json(self.file, updated)
        self.thresholds = updated


def catalog_key(root):
    return sha256(normcase(str(root.resolve())).encode()).hexdigest()


class PilgrimageStore:
    def __init__(self, directory, root, preferences=None):
        self.preferences = preferences or PilgrimagePreferences(directory)
        self.load_directory(directory / catalog_key(root))

    @classmethod
    def from_directory(cls, directory):
        store = cls.__new__(cls)
        store.preferences = PilgrimagePreferences(directory.parent)
        store.load_directory(directory)
        return store

    def load_directory(self, directory):
        self.directory = directory
        self.file = self.directory / "pilgrimage.json"
        self.images = self.directory / "screenshots"
        self.data = {"screenshots": {}, "view": {}, "index": {}}
        if self.file.is_file():
            self.data.update(json.loads(self.file.read_text(encoding="utf-8")))
            view = self.data["view"]
            if "mode" in view:
                view["mode"] = OLD_MODES.get(view["mode"], view["mode"])
            if view.get("filter") == "待选片":
                view["filter"] = "有推荐"
            records = [self.data["index"]]
            for shot in self.screenshots.values():
                records.extend((shot["results"], shot["thresholds"]))
                previous = shot.pop("candidates", [])
                shot["pairs"] = list(dict.fromkeys([*shot["pairs"], *previous]))
                if shot["pairs"]:
                    shot["missing"] = False
            for record in records:
                for old, new in OLD_MODES.items():
                    if old in record:
                        record.setdefault(new, record.pop(old))

    @property
    def screenshots(self):
        return self.data["screenshots"]

    def save(self):
        save_json(self.file, self.data)

    @property
    def deletions(self):
        return self.data.get("deletions", [])

    def archived_adjustment_paths(self):
        return {pair["path"] for record in self.deletions for pair in record.get("adjustments", ())}

    def apply_deletion_state(self, shots, history, *, index=None):
        updated = {**self.data, "screenshots": shots, "deletions": history}
        if index is not None:
            updated["index"] = index
        save_json(self.file, updated)
        self.data.update(updated)

    def delete_screenshots(self, keys, adjustments):
        removed = {key: shot for key, shot in self.screenshots.items() if key in keys}
        if not removed:
            return False
        record = {"screenshots": removed, "order": list(self.screenshots), "adjustments": adjustments}
        self.apply_deletion_state({key: shot for key, shot in self.screenshots.items() if key not in removed},
                                  [*self.deletions, record])
        return True

    def clear_catalog(self, adjustments, batch):
        if not (self.screenshots or adjustments or self.data["index"]):
            return False
        record = {"screenshots": self.screenshots, "order": list(self.screenshots), "adjustments": adjustments,
                  "batch": batch, "index": self.data["index"]}
        self.apply_deletion_state({}, [*self.deletions, record], index={})
        return True

    def delete_pairs(self, key, names):
        shot = self.screenshots.get(key)
        if shot is None:
            return False
        removed = [[index, name] for index, name in enumerate(shot["pairs"]) if name in names]
        if not removed:
            return False
        updated = {**shot, "pairs": [name for name in shot["pairs"] if name not in names]}
        self.apply_deletion_state({**self.screenshots, key: updated},
                                  [*self.deletions, {"key": key, "pairs": removed}])
        shot.update(updated)
        self.screenshots[key] = shot
        return True

    def undo_deletion(self, batch=None):
        if not self.deletions:
            return None
        position = len(self.deletions) - 1
        if batch is not None:
            position = next((i for i, record in reversed(list(enumerate(self.deletions)))
                             if record.get("batch") == batch), None)
            if position is None:
                return None
        record = self.deletions[position]
        shots = self.screenshots.copy()
        if "screenshots" in record:
            for key, deleted in record["screenshots"].items():
                current = shots.get(key)
                if current is None:
                    shots[key] = deleted
                    continue
                restored = {**deleted, **current}
                restored["pairs"] = list(dict.fromkeys([*deleted["pairs"], *current["pairs"]]))
                for field in ("drafts", "active_versions", "version_names", "version_parameters", "thresholds", "results"):
                    if field in deleted or field in current:
                        restored[field] = {**deleted.get(field, {}), **current.get(field, {})}
                if restored["pairs"]:
                    restored["missing"] = False
                shots[key] = restored
            shots = {key: shots[key] for key in dict.fromkeys([*record["order"], *shots]) if key in shots}
        else:
            key = record["key"]
            shot = shots[key]
            pairs = shot["pairs"].copy()
            for index, name in record["pairs"]:
                if name not in pairs:
                    pairs.insert(index, name)
            shots[key] = {**shot, "pairs": pairs, "missing": False}
        indexes = {**record["index"], **self.data["index"]} if "index" in record else None
        self.apply_deletion_state(shots, self.deletions[:position] + self.deletions[position + 1:], index=indexes)
        return record

    def import_image(self, path):
        content = path.read_bytes()
        key = sha256(content).hexdigest()
        if key in self.screenshots:
            return key
        with Image.open(BytesIO(content)) as image:
            size = list(image.size)
            image.verify()
        self.images.mkdir(parents=True, exist_ok=True)
        filename = key + path.suffix.lower()
        (self.images / filename).write_bytes(content)
        self.screenshots[key] = {
            "name": path.name, "file": filename, "size": size,
            "pairs": [], "results": {}, "thresholds": {}, "missing": False,
            "drafts": {},
        }
        return key

    def migrate_references(self, catalog):
        if self.data.get("legacy_imported") or any(record.get("batch") for record in self.deletions):
            return
        paths = dict.fromkeys([*catalog.references.values(), *(group.screenshot for group in catalog.groups),
                               *(item.get("reference_source") or item["reference"] for item in catalog.adjustments)])
        for name in paths:
            if name and Path(name).is_file():
                try:
                    self.import_image(Path(name))
                except (OSError, ValueError):
                    continue
        self.data["legacy_imported"] = True
        self.save()

    def picture(self, key):
        return self.images / self.screenshots[key]["file"]

    def move(self, replacements):
        if not self.screenshots and not self.deletions:
            return
        shots = list(self.screenshots.values())
        for record in self.deletions:
            shots.extend(record.get("screenshots", {}).values())
            for pair in record.get("adjustments", ()):
                pair["source"] = replacements.get(pair["source"], pair["source"])
            if "pairs" in record:
                record["pairs"] = [[index, replacements.get(name, name)] for index, name in record["pairs"]]
        for item in shots:
            item["pairs"] = list(dict.fromkeys(replacements.get(name, name) for name in item["pairs"]))
            if "active_versions" in item:
                item["active_versions"] = {replacements.get(name, name): path
                                           for name, path in item["active_versions"].items()}
            item["drafts"] = {replacements.get(name, name): draft for name, draft in item["drafts"].items()}
            if item.get("last_photo") in replacements:
                item["last_photo"] = replacements[item["last_photo"]]
            for ranking in item["results"].values():
                for row in ranking:
                    row[0] = replacements.get(row[0], row[0])
        for index in self.data["index"].values():
            index["photos"] = {replacements.get(name, name): stamp for name, stamp in index["photos"].items()}
        self.save()

    def update_index(self, mode, current):
        previous = self.data["index"].get(mode)
        if previous == current:
            return False
        if previous is not None:
            compatible = all(previous[key] == current[key] for key in ("feature_schema", "model"))
            same = {name for name, stamp in current["photos"].items() if previous["photos"].get(name) == stamp}
            for item in self.screenshots.values():
                if not compatible:
                    item["results"].pop(mode, None)
                elif mode in item["results"]:
                    item["results"][mode] = [row for row in item["results"][mode] if row[0] in same]
        self.data["index"][mode] = current
        return True

    def threshold(self, item, mode):
        return item["thresholds"].get(mode, self.preferences.thresholds[mode])

    def status(self, item, mode, ranking=None):
        if item["missing"]:
            return "无对应实拍"
        if item["pairs"]:
            return "已配对"
        if ranking is None:
            ranking = item["results"].get(mode, ())
        if any(score >= self.threshold(item, mode) for _, score in ranking):
            return "有推荐"
        return "未找到匹配" if mode in item["results"] else "待匹配"
