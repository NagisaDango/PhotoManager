"""Exercise the frozen application without opening user files."""
from pathlib import Path
import sys
from tempfile import TemporaryDirectory
import traceback


def main():
    index = sys.argv.index("--smoke-test")
    report = Path(sys.argv[index + 1])
    try:
        import cv2
        from PIL import Image
        from photomanager.registration.gui import CONFIG
        from photomanager.registration.engine import read_config
        from photomanager.vision.composition import CompositionEngine
        from photomanager.ui.app import PhotoManager
        from photomanager.ui.dpi import create_root

        read_config(CONFIG)
        if getattr(sys, "frozen", False):
            root = create_root()
            try:
                root.withdraw()
                app = PhotoManager(root)
                assert app.window_icon.width() > 0
            finally:
                root.destroy()
        with TemporaryDirectory() as temp:
            folder = Path(temp)
            path = folder / "test.jpg"
            Image.new("RGB", (80, 60), "#6495ed").save(path)
            engine = CompositionEngine()
            engine.cache = folder / "features.sqlite3"
            paths, vectors, skipped, device = engine.features([path], .4, None)
            assert paths == [path] and vectors.shape == (1, 3840) and not skipped
        report.write_text(
            f"PASS | OpenCV {cv2.__version__} | DINOv3 device {device} | {PhotoManager.__name__}\n"
            f"Application source: {__file__}\n",
            encoding="utf-8",
        )
    except Exception:
        report.write_text(traceback.format_exc(), encoding="utf-8")
        return 1
    return 0
