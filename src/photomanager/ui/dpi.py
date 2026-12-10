"""Give Tk physical display pixels while keeping window sizes DPI-scaled."""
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
