"""Create the replaceable application archive for a quick build."""
from ast import Import, ImportFrom, parse, walk
from hashlib import sha256
from pathlib import Path
from tempfile import NamedTemporaryFile
from zipfile import ZIP_DEFLATED, ZipFile
import os
import sys

from build_cache_key import main as build_environment_key


ROOT = Path(__file__).resolve().parents[1]
SOURCE = ROOT / "src" / "photomanager"


def runtime_key():
    """Start a fresh runtime when the app requires new frozen imports."""
    imports = set()
    for path in SOURCE.rglob("*.py"):
        for node in walk(parse(path.read_bytes(), filename=str(path))):
            if isinstance(node, Import):
                imports.update(alias.name for alias in node.names
                               if alias.name.split(".")[0] != "photomanager")
            elif isinstance(node, ImportFrom) and node.level == 0:
                if node.module.split(".")[0] != "photomanager":
                    imports.update(f"{node.module}:{alias.name}" for alias in node.names)

    model = ROOT / "models" / "dinov3-vits16"
    weights = (model / "model.safetensors").stat()
    parts = [
        build_environment_key(),
        (ROOT / "run.py").read_bytes(),
        (ROOT / "pyproject.toml").read_bytes(),
        (ROOT / "build" / "raw-decoder" / ".build-key").read_bytes(),
        Path(__file__).read_bytes(),
        (SOURCE / "assets" / "dango.ico").read_bytes(),
        (model / "config.json").read_bytes(),
        str((weights.st_size, weights.st_mtime_ns)),
        *sorted(imports),
    ]
    digest = sha256()
    for part in parts:
        data = part if isinstance(part, bytes) else part.encode("utf-8")
        digest.update(sha256(data).digest())
    return digest.hexdigest()[:16]


def write_bundle(destination, source=SOURCE):
    """Publish the archive in one replace so a failed write leaves the old one usable."""
    with NamedTemporaryFile(dir=destination.parent, delete=False) as temporary:
        pending = Path(temporary.name)
    try:
        with ZipFile(pending, "w", compression=ZIP_DEFLATED) as archive:
            for path in sorted(source.rglob("*")):
                if path.is_file() and path.suffix in {".py", ".json", ".png", ".ico"}:
                    archive.write(path, Path("photomanager") / path.relative_to(source))
        os.replace(pending, destination)
    finally:
        pending.unlink(missing_ok=True)


if __name__ == "__main__":
    if sys.argv[1] == "key":
        print(runtime_key())
    else:
        write_bundle(Path(sys.argv[1]))
