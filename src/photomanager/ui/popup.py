"""Keep application dialogs inside the current monitor's usable area."""
import sys
import tkinter as tk
from tkinter import ttk

from .dpi import layout_units


def work_area(widget, x, y):
    if sys.platform == "win32":
        import ctypes
        from ctypes import wintypes

        class MonitorInfo(ctypes.Structure):
            _fields_ = [("size", wintypes.DWORD), ("monitor", wintypes.RECT),
                        ("work", wintypes.RECT), ("flags", wintypes.DWORD)]

        user32 = ctypes.windll.user32
        user32.MonitorFromPoint.argtypes = (wintypes.POINT, wintypes.DWORD)
        user32.MonitorFromPoint.restype = wintypes.HMONITOR
        user32.GetMonitorInfoW.argtypes = (wintypes.HMONITOR, ctypes.POINTER(MonitorInfo))
        user32.GetMonitorInfoW.restype = wintypes.BOOL
        info = MonitorInfo(size=ctypes.sizeof(MonitorInfo))
        monitor = user32.MonitorFromPoint(wintypes.POINT(x, y), 2)
        if user32.GetMonitorInfoW(monitor, ctypes.byref(info)):
            return info.work.left, info.work.top, info.work.right, info.work.bottom
    return 0, 0, widget.winfo_screenwidth(), widget.winfo_screenheight()


def fit_size(area, width, height, *, frame_width=0, frame_height=0):
    left, top, right, bottom = area
    return (max(1, min(width, right - left - frame_width)),
            max(1, min(height, bottom - top - frame_height)))


def fit_position(area, size, candidates):
    left, top, right, bottom = area
    width, height = size
    for x, y in candidates:
        if left <= x <= right - width and top <= y <= bottom - height:
            return x, y
    x, y = candidates[0]
    return max(left, min(x, right - width)), max(top, min(y, bottom - height))


class PopupWindow(tk.Toplevel):
    def __init__(self, parent, **options):
        super().__init__(parent, **options)
        self.transient(parent.winfo_toplevel())
        self.attributes("-topmost", True)
        self.anchor = None
        self.anchor_point = None
        self.dragged = None
        self.popup_size = None
        self.bind("<Map>", self._initial_position, add=True)

    def _initial_position(self, event):
        if event.widget is not self:
            return
        if self.anchor is not None:
            self.place_at(self.anchor, *self.popup_size, point=self.anchor_point)
        else:
            owner = self.master.winfo_toplevel()
            x = owner.winfo_rootx() + owner.winfo_width() // 2
            y = owner.winfo_rooty() + owner.winfo_height() // 2
            width, height = self.winfo_width(), self.winfo_height()
            area = work_area(self, x, y)
            frame_width, frame_height = (0, 0) if self.overrideredirect() else (16, 42)
            width, height = fit_size(area, width, height, frame_width=frame_width, frame_height=frame_height)
            position = fit_position(area, (width+frame_width, height+frame_height),
                                    [(x-width//2, y-height//2)])
            if (width, height) != (self.winfo_width(), self.winfo_height()):
                self.geometry(f"{width}x{height}")
            self.move_to(*position)
        self.lift()

    def move_to(self, x, y):
        if sys.platform == "win32":
            import ctypes
            from ctypes import wintypes

            user32 = ctypes.windll.user32
            user32.GetAncestor.argtypes = (wintypes.HWND, wintypes.UINT)
            user32.GetAncestor.restype = wintypes.HWND
            user32.SetWindowPos.argtypes = (wintypes.HWND, wintypes.HWND, ctypes.c_int, ctypes.c_int,
                                            ctypes.c_int, ctypes.c_int, wintypes.UINT)
            handle = user32.GetAncestor(self.winfo_id(), 2) or self.winfo_id()
            user32.SetWindowPos(handle, None, x, y, 0, 0, 0x15)
        else:
            self.geometry(f"+{x}+{y}")

    def place_at(self, anchor, width, height, *, prefer_left=None, point=None):
        self.anchor = anchor
        self.anchor_point = point
        if point is None:
            x, y = anchor.winfo_rootx(), anchor.winfo_rooty()
            right, bottom = x + anchor.winfo_width(), y + anchor.winfo_height()
        else:
            x, y = point[0] - 8, point[1] - 8
            right, bottom = point[0] + 8, point[1] + 18
        area = work_area(anchor, *(point or ((x+right)//2, (y+bottom)//2)))
        width, height = self.popup_size = fit_size(area, width, height)
        if prefer_left is not None:
            self.prefer_left = prefer_left
        sides = [(x-width, y), (right, y), (x-width, bottom-height), (right, bottom-height)]
        vertical = [(x, bottom), (x, y-height), (right-width, bottom), (right-width, y-height)]
        if point is not None:
            vertical = [(right, bottom), (right, y-height), (x-width, bottom), (x-width, y-height)]
        candidates = sides + vertical if getattr(self, "prefer_left", False) else vertical + sides
        if self.dragged is not None:
            candidates = [self.dragged]
        self.geometry(f"{width}x{height}")
        self.move_to(*fit_position(area, self.popup_size, candidates))

    def drag_from(self, *handles):
        def press(event):
            self.drag_offset = (event.x_root - self.winfo_rootx(), event.y_root - self.winfo_rooty())

        def motion(event):
            dx, dy = self.drag_offset
            area = work_area(self, event.x_root, event.y_root)
            self.dragged = fit_position(area, self.popup_size,
                                        [(event.x_root-dx, event.y_root-dy)])
            self.move_to(*self.dragged)

        for handle in handles:
            handle.configure(cursor="fleur")
            handle.bind("<ButtonPress-1>", press, add=True)
            handle.bind("<B1-Motion>", motion, add=True)


def place_inline_popup(popup, width=None, height=None):
    parent = popup.master
    popup.update_idletasks()
    area = 0, 0, parent.winfo_width(), parent.winfo_height()
    width, height = fit_size(area, width or popup.winfo_reqwidth(), height or popup.winfo_reqheight())
    popup.place(relx=.5, rely=.5, anchor="center", width=width, height=height)
    popup.lift()


def drag_inline_popup(popup, *handles):
    parent = popup.master
    offset = (0, 0)

    def press(event):
        nonlocal offset
        offset = event.x_root-popup.winfo_rootx(), event.y_root-popup.winfo_rooty()

    def motion(event):
        dx, dy = offset
        area = 0, 0, parent.winfo_width(), parent.winfo_height()
        size = popup.winfo_width(), popup.winfo_height()
        x, y = fit_position(area, size, [(event.x_root-dx-parent.winfo_rootx(),
                                          event.y_root-dy-parent.winfo_rooty())])
        popup.place_configure(relx=0, rely=0, x=x, y=y, anchor="nw")

    for handle in handles:
        handle.configure(cursor="fleur")
        handle.bind("<ButtonPress-1>", press, add=True)
        handle.bind("<B1-Motion>", motion, add=True)


class Tooltip:
    def __init__(self, widget):
        self.widget = widget
        self.window = self.pending = None
        self.text = ""
        for event in ("<Leave>", "<Unmap>", "<Destroy>", "<ButtonPress-1>"):
            widget.bind(event, lambda _: self.set(""), add=True)

    def set(self, text):
        if text == self.text:
            return
        self.text = text
        if self.pending is not None:
            self.widget.after_cancel(self.pending)
            self.pending = None
        if self.window is not None:
            self.window.destroy()
            self.window = None
        if text:
            self.pending = self.widget.after(550, self.show)

    def show(self):
        self.pending = None
        popup = self.window = PopupWindow(self.widget)
        popup.withdraw()
        popup.overrideredirect(True)
        popup.transient(self.widget.winfo_toplevel())
        point = self.widget.winfo_pointerxy()
        left, _, right, _ = work_area(self.widget, *point)
        wrap = min(self.widget.winfo_pixels(layout_units(360)), max(1, right-left-24))
        popup.configure(background=ttk.Style(popup).lookup("TFrame", "background"))
        surface = ttk.Frame(popup, style="Tooltip.TFrame", padding=layout_units((9, 6)))
        surface.pack(fill="both", expand=True)
        ttk.Label(surface, text=self.text, style="Tooltip.TLabel", wraplength=wrap).pack()
        popup.update_idletasks()
        popup.place_at(self.widget, popup.winfo_reqwidth(), popup.winfo_reqheight(), point=point)
        popup.deiconify()
