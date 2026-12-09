"""Desktop entry point used by PyInstaller."""
import sys

if "--smoke-test" in sys.argv:
    from photomanager.smoke import main
else:
    from photomanager.ui.app import main

if __name__ == "__main__":
    raise SystemExit(main())
