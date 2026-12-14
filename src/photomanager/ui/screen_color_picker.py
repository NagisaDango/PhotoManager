"""One-shot screen color sampling for the shared color picker."""
import sys
import tkinter as tk

from PIL import ImageGrab, ImageTk


def pick_screen_color(parent, on_pick):
    windows = sys.platform == "win32"
    screen = ImageGrab.grab(all_screens=windows).convert("RGB")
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

    previous_grab = parent.grab_current()
    previous_focus = parent.focus_get()
    overlay = tk.Toplevel(parent)
    overlay.withdraw()
    overlay.overrideredirect(True)
    overlay.attributes("-topmost", True)
    overlay.geometry(f"{screen.width}x{screen.height}+0+0")
    canvas = tk.Canvas(overlay, cursor="crosshair", borderwidth=0, highlightthickness=0)
    canvas.pack(fill="both", expand=True)
    image = ImageTk.PhotoImage(screen, master=canvas)
    canvas.create_image(0, 0, anchor="nw", image=image)
    canvas.snapshot = image

    def finish(event=None):
        color = None
        if event is not None and event.num == 1:
            x, y = event.x_root-left, event.y_root-top
            if 0 <= x < screen.width and 0 <= y < screen.height:
                color = "#%02x%02x%02x" % screen.getpixel((x, y))
        overlay.destroy()
        if previous_grab is not None and previous_grab.winfo_exists():
            previous_grab.grab_set()
        if previous_focus is not None and previous_focus.winfo_exists():
            previous_focus.focus_force()
        if color is not None:
            on_pick(color)
        return "break"

    canvas.bind("<ButtonRelease-1>", finish)
    canvas.bind("<ButtonRelease-3>", finish)
    overlay.bind("<Escape>", finish)
    overlay.deiconify()
    overlay.update_idletasks()
    if windows:
        # Tk's negative geometry offsets are relative to the right/bottom edges.
        handle = user32.GetAncestor(overlay.winfo_id(), 2) or overlay.winfo_id()
        user32.SetWindowPos(handle, -1, left, top, screen.width, screen.height, 0x0040)
    overlay.grab_set()
    overlay.focus_force()
    return overlay
