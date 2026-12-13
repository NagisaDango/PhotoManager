"""The last workspace, independent of preferences and group records."""
from dataclasses import dataclass, field
import json
from pathlib import Path
from tempfile import NamedTemporaryFile


@dataclass(frozen=True)
class WorkspaceSession:
    folder: Path
    record: Path | None = None
    organized: bool = False
    group_id: str | None = None
    sources: dict = field(default_factory=dict)
    docks: dict = field(default_factory=dict)

    @classmethod
    def load(cls, path):
        try:
            data = json.loads(path.read_text(encoding="utf-8"))
            folder = Path(data["folder"]).resolve()
            if not folder.is_dir():
                sources = data.get("sources")
                if not isinstance(sources, dict) or not sources:
                    return None
                linked = sources.get(str(folder))
                if not isinstance(linked, dict) or not linked.get("raw_folder"):
                    folder = Path.home()
                    data["organized"] = False
                    data["record"] = None
            record = Path(data["record"]).resolve() if data.get("record") else None
            group_id = data.get("group_id")
            return cls(folder, record, data.get("organized") is True,
                       group_id if isinstance(group_id, str) else None,
                       data.get("sources") if isinstance(data.get("sources"), dict) else {},
                       data.get("docks") if isinstance(data.get("docks"), dict) else {})
        except (KeyError, OSError, TypeError, ValueError):
            return None

    def save(self, path):
        path.parent.mkdir(parents=True, exist_ok=True)
        pending = None
        try:
            with NamedTemporaryFile(mode="w", encoding="utf-8", dir=path.parent,
                                    prefix=".session-", suffix=".tmp", delete=False) as stream:
                pending = Path(stream.name)
                json.dump({"folder": str(self.folder), "record": str(self.record) if self.record else None,
                           "organized": self.organized, "group_id": self.group_id, "sources": self.sources,
                           "docks": self.docks},
                          stream, ensure_ascii=False)
            pending.replace(path)
        finally:
            if pending is not None:
                pending.unlink(missing_ok=True)
