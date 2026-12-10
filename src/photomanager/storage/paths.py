"""Platform paths shared by the desktop application and packaging entry point."""
import os
from pathlib import Path
import sys


def data_dir():
    base = Path(os.environ.get("LOCALAPPDATA") or Path.home())
    return base / "PhotoManagerDesktop"


def cache_dir():
    return data_dir() / "Cache"


def model_dir():
    root = Path(sys.executable).resolve().parent if getattr(sys, "frozen", False) else Path(__file__).resolve().parents[3]
    return root / "models" / "dinov3-vits16"


def raw_decoder_path():
    if getattr(sys, "frozen", False):
        root = Path(sys.executable).resolve().parent
    else:
        root = Path(__file__).resolve().parents[3] / "build"
    return root / "raw-decoder" / "PhotoRawDecoder.exe"
