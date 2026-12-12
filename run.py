"""Desktop entry point used by PyInstaller."""
from contextlib import ExitStack
import os
from pathlib import Path
from tempfile import TemporaryDirectory
from zipfile import ZipFile
import sys


def launch():
    with ExitStack() as resources:
        if getattr(sys, "frozen", False):
            bundle = Path(sys.executable).with_name("app.zip")
            if bundle.is_file():
                # Load each process from a private copy and close the archive before Tk starts.
                snapshot = resources.enter_context(TemporaryDirectory(
                    prefix=f".photomanager-snapshot-{os.getpid()}-", ignore_cleanup_errors=True,
                ))
                with ZipFile(bundle) as archive:
                    archive.extractall(snapshot)
                sys.path.insert(0, snapshot)
                resources.callback(sys.path.remove, snapshot)

        if "--smoke-test" in sys.argv:
            from photomanager.smoke import main
        else:
            from photomanager.ui.app import main
        return main()


if __name__ == "__main__":
    raise SystemExit(launch())
