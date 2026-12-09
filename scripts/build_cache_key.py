"""Keep incompatible PyInstaller work files in separate directories."""
from hashlib import sha256
from importlib.metadata import distributions
import json
from pathlib import Path
import sys


def main():
    patch_versions = sorted(
        (dist.metadata.get("Name", "").casefold(), dist.version)
        for dist in distributions()
    )
    build_script = Path(__file__).resolve().parents[1] / "build-exe.cmd"
    inputs = (
        str(Path(sys.executable).resolve()),
        sys.version,
        patch_versions,
        build_script.read_text(encoding="ascii"),
        Path(__file__).read_text(encoding="utf-8"),
    )
    return sha256(json.dumps(inputs, sort_keys=True).encode()).hexdigest()[:16]


if __name__ == "__main__":
    print(main())
