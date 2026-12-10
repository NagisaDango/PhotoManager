"""Give Tk physical display pixels while keeping window sizes DPI-scaled."""
from functools import lru_cache
import sys
import tkinter as tk


def create_root():
    if sys.platform == "win32":
        from ctypes import c_void_p, windll

        set_context = getattr(windll.user32, "SetThreadDpiAwarenessContext", None)
        if set_context is not None:
            set_context.argtypes = [c_void_p]
            set_context.restype = c_void_p
            per_monitor_aware_v2 = -4
            set_context(per_monitor_aware_v2)
    return tk.Tk()


@lru_cache(maxsize=1)
def _get_window_dpi():
    if sys.platform == "win32":
        from ctypes import windll
        from ctypes.wintypes import HWND, UINT

        native = getattr(windll.user32, "GetDpiForWindow", None)
        if native is not None:
            native.argtypes = [HWND]
            native.restype = UINT
            return native
    return None


def window_dpi(widget):
    native = _get_window_dpi()
    return native(widget.winfo_id()) if native is not None else 0


def layout_font(widget, family, points, *style):
    # Explicit sizes avoid Tk retaining old font metrics under a reused point-size name.
    pixels = round(points * widget.winfo_fpixels("1p"))
    return family, -max(1, pixels), *style


def refresh_layout_units(widget):
    """Reapply the point-based distances Tk resolved at widget construction."""
    def is_point_distance(value):
        units = value if isinstance(value, tuple) else widget.tk.splitlist(str(value))
        return bool(units) and all(str(unit).endswith("p") for unit in units)

    options = set(widget.keys())
    for option in ("padding", "wraplength", "length"):
        if option in options and is_point_distance(value := widget.cget(option)):
            widget.configure(**{option: value})
    manager = widget.winfo_manager()
    if manager in ("pack", "grid"):
        info = getattr(widget, f"{manager}_info")()
        padding = {name: info[name] for name in ("padx", "pady") if is_point_distance(info[name])}
        if padding:
            getattr(widget, f"{manager}_configure")(**padding)

    widget.event_generate("<<LayoutDpiChanged>>", when="tail")
    for child in widget.winfo_children():
        refresh_layout_units(child)


def layout_pixels(widget):
    """Convert application layout units into pixels, independently of image magnification."""
    scale = round(widget.winfo_fpixels("1i")) / 96
    return lambda distance: round(distance * scale)


def layout_units(distance):
    """Express fixed widget spacing in Tk points so it follows the window DPI."""
    if isinstance(distance, tuple):
        return tuple(layout_units(value) for value in distance)
    return f"{distance * .75:g}p"


def window_size(window, width, height):
    pixels = layout_pixels(window)
    return pixels(width), pixels(height)
