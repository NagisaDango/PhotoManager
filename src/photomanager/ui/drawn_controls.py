"""Canvas control surfaces with native text editing and shared theme colors."""
import tkinter as tk
from tkinter import ttk

from .controls import round_box
from .dpi import layout_pixels
from .theme import DIMENSIONS, RADIUS_NONE, SCROLLBAR_WIDTH, SLIDER_HEIGHT, SLIDER_INPUT_WIDTH


def bind_numeric_scrub(handles, read, apply, *, step=1, minimum=None, maximum=None,
                       begin=None, finish=None):
    """Use a caption or unit as a handle for horizontally adjusting a number."""
    drag = None

    def press(event):
        nonlocal drag
        value = read()
        drag = None if value is None else (event.x_root, value, value, False)
        return "break"

    def motion(event):
        nonlocal drag
        if drag is None:
            return "break"
        x, initial, previous, started = drag
        delta = event.x_root - x
        if not started and abs(delta) < layout_pixels(event.widget)(3):
            return "break"
        value = initial + round(delta / max(1, layout_pixels(event.widget)(1))) * step
        if minimum is not None:
            value = max(minimum, value)
        if maximum is not None:
            value = min(maximum, value)
        if value != previous:
            if not started and begin is not None:
                begin()
            drag = x, initial, value, True
            apply(value)
        return "break"

    def release(_):
        nonlocal drag
        started = drag is not None and drag[3]
        drag = None
        if started and finish is not None:
            finish()
        return "break"

    for handle in handles:
        handle.configure(cursor="sb_h_double_arrow")
        handle.bind("<ButtonPress-1>", press)
        handle.bind("<B1-Motion>", motion)
        handle.bind("<ButtonRelease-1>", release)


class RoundedEntry(tk.Canvas):
    """Draw the field border around a native ttk text editor."""

    def __init__(self, parent, *, name=None, style="TEntry", numeric=False, logical_width=None, **options):
        super().__init__(parent, name=name, borderwidth=0, highlightthickness=0)
        if numeric:
            options.setdefault("justify", "right")
        self.editor = ttk.Entry(self, style="Design.Inset.TEntry", **options)
        self.logical_width = logical_width
        self.styler = ttk.Style(self)
        self.role, self.numeric = style, numeric
        self.border = self.create_polygon(0, 0, 0, 0, smooth=True, splinesteps=8)
        self.editor_window = self.create_window(0, 0, window=self.editor)
        self.editor.bind("<FocusIn>", self.paint, add=True)
        self.editor.bind("<FocusOut>", self.paint, add=True)
        self.bind("<Configure>", self.paint)
        self.bind("<<ThemeChanged>>", self.refresh)
        self.bind("<<LayoutDpiChanged>>", self.refresh)
        self.bind("<Button-1>", lambda _: self.editor.focus_set())
        self.refresh()

    def refresh(self, _=None):
        px = layout_pixels(self)
        styles = getattr(self._root(), "component_styles", None)
        dims = styles.dimensions if styles else DIMENSIONS
        self.margin, self.radius = px(6 if self.numeric else 12), px(dims["radius"])
        width = px(self.logical_width) if self.logical_width else self.editor.winfo_reqwidth() + 2*self.margin
        super().configure(width=width, height=px(dims["button"]),
                          background=self.styler.lookup("TFrame", "background"))
        self.paint()

    def paint(self, _=None):
        width, height = self.winfo_width(), self.winfo_height()
        if width < 3 or height < 3:
            return
        states = self.editor.state()
        if self.focus_get() is self.editor and "focus" not in states:
            states += ("focus",)
        fill = self.styler.lookup(self.role, "fieldbackground", states) or self.cget("background")
        self.itemconfigure(self.border, fill=fill, outline=self.styler.lookup(self.role, "bordercolor", states))
        round_box(self, self.border, 1, 1, width - 1, height - 1, self.radius)
        self.coords(self.editor_window, width / 2, height / 2)
        self.itemconfigure(self.editor_window, width=max(1, width - 2*self.margin))

    def bind(self, sequence=None, func=None, add=None):
        if sequence in ("<FocusIn>", "<FocusOut>", "<Return>", "<Escape>"):
            return self.editor.bind(sequence, func, add)
        return super().bind(sequence, func, add)

    def bind_commit(self, callback):
        """Apply a draft with Enter, on focus loss or on a click outside the field."""
        top = self.winfo_toplevel()
        click_binding = None

        def submit(_):
            callback()
            return "break"

        def outside(event):
            if event.widget not in (self, self.editor) and self.focus_get() is self.editor:
                callback()
                if self.winfo_exists() and event.widget.winfo_exists():
                    event.widget.focus_set()

        def start(_):
            nonlocal click_binding
            if click_binding is None:
                click_binding = top.bind("<ButtonPress-1>", outside, add=True)

        def stop(_):
            nonlocal click_binding
            if click_binding is not None and top.winfo_exists():
                top.unbind("<ButtonPress-1>", click_binding)
                click_binding = None

        def finish(event):
            stop(event)
            callback()

        self.bind("<Return>", submit)
        self.bind("<FocusIn>", start, add=True)
        self.bind("<FocusOut>", finish, add=True)
        self.bind("<Destroy>", stop, add=True)

    def configure(self, cnf=None, **options):
        if "state" in options:
            self.editor.configure(state=options.pop("state"))
            self.paint()
        if cnf is not None or options:
            return super().configure(cnf, **options)

    config = configure

    def state(self, states=None):
        result = self.editor.state(states)
        if states is not None:
            self.paint()
        return result

    def instate(self, states):
        return self.editor.instate(states)

    def focus_set(self):
        return self.editor.focus_set()

    def selection_range(self, first, last):
        return self.editor.selection_range(first, last)

    def get(self):
        return self.editor.get()

    def delete(self, first, last=None):
        return self.editor.delete(first, last)

    def insert(self, index, text):
        return self.editor.insert(index, text)


class CanvasScale(tk.Canvas):
    """Horizontal parameter slider drawn as a four-pixel rail and circular handle."""

    def __init__(self, parent, *, from_=0, to=1, variable=None, length=100, command=None,
                 takefocus=True, name=None, style="Horizontal.TScale"):
        super().__init__(parent, name=name, borderwidth=0, highlightthickness=0, takefocus=takefocus)
        self.minimum, self.maximum = from_, to
        self.variable = variable if variable is not None else tk.DoubleVar(self, value=from_)
        self.command = command
        self.length, self.disabled = length, False
        self.hovered = self.pressed = False
        self.role, self.styler = style, ttk.Style(self)
        self.rail = self.create_line(0, 0, 0, 0, capstyle="round")
        self.filled = self.create_line(0, 0, 0, 0, capstyle="round")
        self.zero = self.create_line(0, 0, 0, 0, state="hidden")
        self.thumb = self.create_oval(0, 0, 0, 0, width=0)
        trace = self.variable.trace_add("write", self.paint)
        self.bind("<Destroy>", lambda _: self.variable.trace_remove("write", trace), add=True)
        for event in ("<Configure>", "<FocusIn>", "<FocusOut>"):
            self.bind(event, self.paint)
        self.bind("<<ThemeChanged>>", self.refresh)
        self.bind("<<LayoutDpiChanged>>", self.refresh)
        self.bind("<Enter>", lambda _: self.highlight(True))
        self.bind("<Leave>", lambda _: self.highlight(False))
        self.bind("<ButtonPress-1>", self.drag)
        self.bind("<B1-Motion>", self.drag)
        self.bind("<ButtonRelease-1>", self.release)
        for key, step in (("Left", -1), ("Right", 1), ("Down", -1), ("Up", 1)):
            self.bind(f"<{key}>", lambda _, n=step: self.increment(n))
        self.bind("<Home>", lambda _: self.key_set(self.minimum))
        self.bind("<End>", lambda _: self.key_set(self.maximum))
        self.refresh()

    def refresh(self, _=None):
        px = layout_pixels(self)
        styles = getattr(self._root(), "component_styles", None)
        dims = styles.dimensions if styles else DIMENSIONS
        thumb, track = dims["sliderThumb"], dims["sliderTrack"]
        self.radius = px(thumb) / 2
        for item in (self.rail, self.filled):
            self.itemconfigure(item, width=px(track))
        super().configure(width=self.length, height=px(SLIDER_HEIGHT),
                          background=self.styler.lookup("TFrame", "background"))
        self.paint()

    def configure(self, cnf=None, **options):
        self.minimum = float(options.pop("from_", self.minimum))
        self.maximum = float(options.pop("to", self.maximum))
        if "length" in options:
            length = options.pop("length")
            if self.length != length:
                self.length = length
                self.refresh()
        self.paint()
        if cnf is not None or options:
            return super().configure(cnf, **options)

    config = configure

    def cget(self, key):
        if key in ("from", "to", "length"):
            return {"from": self.minimum, "to": self.maximum, "length": self.length}[key]
        return super().cget(key)

    def state(self, states=None):
        if states is None:
            return ("disabled",) if self.disabled else ()
        self.disabled = "disabled" in states
        self.paint()

    def instate(self, states):
        return all(self.disabled == (state == "disabled") for state in states)

    def bounds(self):
        start = self.radius + 1
        return start, max(1, self.winfo_width() - 2*start)

    def get(self, x=None, y=None):
        if x is None:
            return self.variable.get()
        start, span = self.bounds()
        fraction = min(1, max(0, (x-start)/span))
        return self.minimum + (self.maximum-self.minimum)*fraction

    def set(self, value):
        value = max(min(self.minimum, self.maximum), min(value, max(self.minimum, self.maximum)))
        self.variable.set(value)
        if self.command:
            self.command(str(value))

    def paint(self, *_):
        start, span = self.bounds()
        y = self.winfo_height()/2
        fraction = (self.get()-self.minimum)/(self.maximum-self.minimum) if self.maximum != self.minimum else 0
        x = start + min(1, max(0, fraction))*span
        r = self.radius
        states = ("disabled",) if self.disabled else ("pressed",) if self.pressed else ("active",) if self.hovered else ()
        self.coords(self.rail, start, y, start+span, y)
        self.coords(self.thumb, x-r, y-r, x+r, y+r)
        track = self.styler.lookup(self.role, "troughcolor")
        self.itemconfigure(self.rail, fill=track)
        accent = self.styler.lookup(self.role, "background")
        bidirectional = min(self.minimum, self.maximum) < 0 < max(self.minimum, self.maximum)
        origin = start - self.minimum * span / (self.maximum-self.minimum) if bidirectional else start
        left, right = sorted((origin, x))
        tick = layout_pixels(self)(7)
        self.coords(self.zero, origin, y-tick, origin, y+tick)
        styles = getattr(self._root(), "component_styles", None)
        tick_color = styles.palette.get("SliderZero", "#777777") if styles else "#777777"
        self.itemconfigure(self.zero, fill=tick_color, state="normal" if bidirectional else "hidden")
        self.coords(self.filled, left, y, right, y)
        self.itemconfigure(self.filled, fill=accent,
                           state="normal" if not self.disabled and right > left else "hidden")
        color = self.styler.lookup(self.role, "background", states)
        if self.focus_get() is self and not self.disabled:
            states += ("focus",)
        edge = self.styler.lookup(self.role, "bordercolor", states) or color
        self.itemconfigure(self.thumb, fill=color, outline=edge, width=int(edge != color))

    def highlight(self, hovered):
        self.hovered = hovered
        self.paint()

    def drag(self, event):
        if not self.disabled:
            self.pressed = True
            if self.cget("takefocus") not in ("", "0", 0):
                self.focus_set()
            self.set(self.get(event.x))
        return "break"

    def release(self, _):
        self.pressed = False
        self.paint()
        return "break"

    def key_set(self, value):
        if not self.disabled:
            self.set(value)
        return "break"

    def increment(self, step):
        return self.key_set(self.get()+(self.maximum-self.minimum)*step/100)


def slider_input(parent, textvariable, **scale_options):
    """Pair the common rail and numeric field while the caller owns value conversion and layout."""
    return (CanvasScale(parent, **scale_options),
            RoundedEntry(parent, textvariable=textvariable, numeric=True, logical_width=SLIDER_INPUT_WIDTH))


class CanvasScrollbar(tk.Canvas):
    """Theme-aware scrollbar with a rectangular thumb and center grip."""

    def __init__(self, parent, *, orient="vertical", command=None, always_large=False):
        super().__init__(parent, borderwidth=0, highlightthickness=0)
        self.horizontal = orient == "horizontal"
        self.always_large = always_large
        self.command = command
        self.role = f"Strip.{orient.title()}.TScrollbar"
        self.styler = ttk.Style(self)
        self.first, self.last = 0, 1
        self.drag_offset = None
        self.hovered = False
        self.thumb = self.create_polygon(0, 0, 0, 0, smooth=True, splinesteps=8)
        self.grip = tuple(self.create_line(0, 0, 0, 0, state="hidden") for _ in range(3))
        self.bind("<Configure>", self.paint)
        self.bind("<<ThemeChanged>>", self.refresh)
        self.bind("<<LayoutDpiChanged>>", self.refresh)
        self.bind("<Enter>", lambda _: self.highlight(True))
        self.bind("<Leave>", lambda _: self.highlight(False))
        self.bind("<ButtonPress-1>", self.press)
        self.bind("<B1-Motion>", self.drag)
        self.bind("<ButtonRelease-1>", self.release)
        self.refresh()

    def refresh(self, _=None):
        px = layout_pixels(self)
        styles = getattr(self._root(), "component_styles", None)
        self.thickness = px(styles.dimensions["scrollbar"] if styles else SCROLLBAR_WIDTH)
        self.small_thumb = px(48)
        self.large_thumb = px(128 if self.always_large else 80)
        self.large_track = px(600)
        self.configure(width=1 if self.horizontal else self.thickness,
                       height=self.thickness if self.horizontal else 1,
                       background=self.styler.lookup(self.role, "troughcolor") or self.styler.lookup("TFrame", "background"))
        self.paint()

    def bounds(self):
        length = self.winfo_width() if self.horizontal else self.winfo_height()
        minimum = self.large_thumb if self.always_large or length >= self.large_track else self.small_thumb
        visible = min(1.0, max(0.0, self.last - self.first))
        extent = min(max(minimum, visible * length), max(1, length - self.thickness))
        scrollable = 1 - visible
        start = min(1.0, max(0.0, self.first / scrollable)) * (length - extent) if scrollable else 0
        return start, extent, length

    def paint(self, _=None):
        start, extent, length = self.bounds()
        end = min(length, start+extent)
        if self.horizontal:
            round_box(self, self.thumb, start, 0, end, self.winfo_height(), RADIUS_NONE)
        else:
            round_box(self, self.thumb, 0, start, self.winfo_width(), end, RADIUS_NONE)
        self.itemconfigure(self.thumb, fill=self.styler.lookup(
            self.role, "background", ("active",) if self.hovered else ()) or "#808080")
        if self.grip:
            center = (start + end) / 2
            inset = max(2, self.thickness // 5)
            color = self.styler.lookup(self.role, "gripcolor") or "#396a58"
            for i, line in enumerate(self.grip, -1):
                axis = round(center + layout_pixels(self)(3)*i)
                coords = (axis, inset, axis, self.winfo_height()-inset) if self.horizontal else (
                    inset, axis, self.winfo_width()-inset, axis)
                self.coords(line, *coords)
                self.itemconfigure(line, fill=color, state="normal" if not self.horizontal and end-start >= 15 else "hidden")

    def set(self, first, last):
        values = float(first), float(last)
        if values != (self.first, self.last):
            self.first, self.last = values
            self.paint()

    def set_auto(self, first, last, *, overlay=False, **placement):
        self.set(first, last)
        overflow = self.first > 1e-6 or self.last < 1 - 1e-6
        if overflow and not self.winfo_manager():
            if overlay:
                self.place(**placement)
                self.tk.call("raise", self._w)
                return
            if not placement:
                placement = {"side": "bottom", "fill": "x"} if self.horizontal else {"side": "right", "fill": "y"}
            self.pack(**placement)
        elif not overflow and self.winfo_manager():
            self.drag_offset = None
            if overlay:
                self.place_forget()
            else:
                self.pack_forget()

    def cget(self, key):
        return self.role if key == "style" else super().cget(key)

    def identify(self, x, y):
        start, extent, _ = self.bounds()
        position = x if self.horizontal else y
        return "thumb" if start <= position <= start+extent else "trough"

    def highlight(self, hovered):
        self.hovered = hovered
        self.paint()

    def press(self, event):
        start, extent, _ = self.bounds()
        position = event.x if self.horizontal else event.y
        if start <= position <= start+extent:
            self.drag_offset = position-start
        else:
            self.drag_offset = extent / 2
            self.drag(event)
        return "break"

    def drag(self, event):
        _, extent, length = self.bounds()
        if self.drag_offset is not None and length > extent and self.command:
            position = event.x if self.horizontal else event.y
            fraction = min(1, max(0, (position-self.drag_offset)/(length-extent)))
            self.command("moveto", fraction*(1-(self.last-self.first)))
        return "break"

    def release(self, event):
        self.drag_offset = None
        return "break"
