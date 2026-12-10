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


def window_size(window, width, height):
    scale = round(window.winfo_fpixels("1i")) / 96
    return round(width * scale), round(height * scale)
