"""One-shot screen color sampling for the shared color picker."""
import sys
import tkinter as tk

from PIL import ImageGrab, ImageTk

from .dpi import layout_pixels


def preview_axis(pointer, low, high, diameter, gap):
    start = pointer + gap
    if start + diameter > high:
        start = pointer - gap - diameter
    return max(low, min(start, high - diameter))


def capture_screen():
    return ImageGrab.grab(all_screens=sys.platform == "win32").convert("RGB")


def pick_screen_color(parent, on_pick, current_color, screen):
    windows = sys.platform == "win32"
    left = top = 0
    if windows:
        import ctypes
        from ctypes import wintypes
        user32 = ctypes.windll.user32
        user32.GetAncestor.argtypes = (wintypes.HWND, wintypes.UINT)
        user32.GetAncestor.restype = wintypes.HWND
        user32.SetWindowPos.argtypes = (wintypes.HWND, wintypes.HWND, ctypes.c_int, ctypes.c_int,
                                        ctypes.c_int, ctypes.c_int, wintypes.UINT)
        left, top = user32.GetSystemMetrics(76), user32.GetSystemMetrics(77)
        user32.MonitorFromPoint.argtypes = (wintypes.POINT, wintypes.DWORD)
        user32.MonitorFromPoint.restype = wintypes.HMONITOR

        class MonitorInfo(ctypes.Structure):
            _fields_ = [("size", wintypes.DWORD), ("monitor", wintypes.RECT),
                        ("work", wintypes.RECT), ("flags", wintypes.DWORD)]

        user32.GetMonitorInfoW.argtypes = (wintypes.HMONITOR, ctypes.POINTER(MonitorInfo))
        user32.GetMonitorInfoW.restype = wintypes.BOOL

    previous_grab = parent.grab_current()
    previous_focus = parent.focus_get()
    overlay = tk.Toplevel(parent)
    overlay.withdraw()
    overlay.overrideredirect(True)
    owner = parent.winfo_toplevel()
    overlay.transient(owner)
    overlay.attributes("-topmost", True)
    overlay.geometry(f"{screen.width}x{screen.height}+0+0")
    canvas = tk.Canvas(overlay, cursor="crosshair", borderwidth=0, highlightthickness=0)
    canvas.pack(fill="both", expand=True)
    image = ImageTk.PhotoImage(screen, master=canvas)
    canvas.create_image(0, 0, anchor="nw", image=image)
    canvas.snapshot = image

    px = layout_pixels(parent)
    diameter, gap = px(64), px(8)
    upper = canvas.create_arc(0, 0, 1, 1, start=0, extent=180, outline="")
    lower = canvas.create_arc(0, 0, 1, 1, start=180, extent=180, fill=current_color, outline="")
    outline = canvas.create_oval(0, 0, 1, 1, outline="#111317", width=px(3))
    rim = canvas.create_oval(0, 0, 1, 1, outline="#f1f3f5", width=px(1))

    def compare(x_root, y_root):
        x, y = x_root - left, y_root - top
        if not (0 <= x < screen.width and 0 <= y < screen.height):
            return
        x_min, y_min, x_max, y_max = 0, 0, screen.width, screen.height
        if windows:
            monitor = user32.MonitorFromPoint(wintypes.POINT(x_root, y_root), 2)
            info = MonitorInfo(size=ctypes.sizeof(MonitorInfo))
            if user32.GetMonitorInfoW(monitor, ctypes.byref(info)):
                rect = info.monitor
                x_min, y_min = max(0, rect.left - left), max(0, rect.top - top)
                x_max, y_max = min(screen.width, rect.right - left), min(screen.height, rect.bottom - top)
        margin = px(2)
        bx = preview_axis(x, x_min + margin, x_max - margin, diameter, gap)
        by = preview_axis(y, y_min + margin, y_max - margin, diameter, gap)
        bounds = bx, by, bx + diameter, by + diameter
        for item in (upper, lower, outline, rim):
            canvas.coords(item, *bounds)
        canvas.itemconfigure(upper, fill="#%02x%02x%02x" % screen.getpixel((x, y)))

    canvas.bind("<Motion>", lambda event: compare(event.x_root, event.y_root))

    def finish(event=None):
        color = None
        if event is not None and event.num == 1:
            x, y = event.x_root-left, event.y_root-top
            if 0 <= x < screen.width and 0 <= y < screen.height:
                color = "#%02x%02x%02x" % screen.getpixel((x, y))
        overlay.destroy()
        if owner.winfo_exists():
            owner.lift()
        if previous_grab is not None and previous_grab.winfo_exists():
            previous_grab.grab_set()
        if previous_focus is not None and previous_focus.winfo_exists():
            previous_focus.focus_force()
        if color is not None:
            on_pick(color)
        return "break"

    overlay.bind("<ButtonRelease-1>", finish)
    overlay.bind("<ButtonRelease-3>", finish)
    overlay.bind("<Escape>", finish)
    overlay.deiconify()
    overlay.update_idletasks()
    if windows:
        # Tk's negative geometry offsets are relative to the right/bottom edges.
        handle = user32.GetAncestor(overlay.winfo_id(), 2) or overlay.winfo_id()
        user32.SetWindowPos(handle, -1, left, top, screen.width, screen.height, 0x0040)
    try:
        overlay.lift(owner)
        overlay.focus_force()
        compare(*overlay.winfo_pointerxy())
        overlay.grab_set()
    except tk.TclError:
        finish()
        raise
    return overlay
