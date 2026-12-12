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


class PilgrimageStore:
    def __init__(self, directory, root, preferences=None):
        self.preferences = preferences or PilgrimagePreferences(directory)
        key = sha256(normcase(str(root.resolve())).encode()).hexdigest()
        self.directory = directory / key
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
        if self.data.get("legacy_imported"):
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
        if not self.screenshots:
            return
        for item in self.screenshots.values():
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
