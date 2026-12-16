"""Compact themed dropdowns with mouse and keyboard access."""
import tkinter as tk
from tkinter import font, ttk

from .component_styles import SurfaceCanvas
from .dpi import layout_pixels
from .icons import draw_icon
from .theme import (COMPACT_HEIGHT, CONTROL_BORDER, DIMENSIONS, MENU_PADDING, MENU_ROW_HEIGHT, RADIUS_FULL, RADIUS_MD, SEGMENT_GAP, SEGMENT_HEIGHT, SEGMENT_INSET,
                    SWITCH_HEIGHT, SWITCH_INSET, SWITCH_THUMB, SWITCH_WIDTH)


def round_box(canvas, item, x0, y0, x1, y1, radius):
    r = max(0, min(radius, (x1 - x0) / 2, (y1 - y0) / 2))
    canvas.coords(item, x0+r, y0, x0+r, y0, x1-r, y0, x1-r, y0, x1, y0,
                  x1, y0+r, x1, y0+r, x1, y1-r, x1, y1-r, x1, y1,
                  x1-r, y1, x1-r, y1, x0+r, y1, x0+r, y1, x0, y1,
                  x0, y1-r, x0, y1-r, x0, y0+r, x0, y0+r, x0, y0)


class RoundedAction(SurfaceCanvas):
    """An action button drawn with Canvas primitives."""

    def __init__(self, parent, *, text="", command=None, style="TButton", width=0,
                 textvariable=None, state="normal", name=None, min_width=0, height=None, icon=None):
        super().__init__(parent, highlightthickness=0, borderwidth=0, takefocus=True, name=name)
        self.command = command
        self.style = ttk.Style(self)
        self.role = style
        self.char_width = width
        self.min_width, self.logical_height = min_width, height
        self.disabled = self.hovered = self.pressed = self.focused = self.selected = False
        self.pointer_focus = False
        self.textvariable = textvariable
        self.image = None
        self.icon = icon
        self.shape = self.create_polygon(0, 0, 0, 0, smooth=True, splinesteps=8)
        self.label = self.create_text(0, 0, text=text)
        self.art = self.create_image(0, 0)
        self.indicator = self.create_line(0, 0, 0, 0, state="hidden")
        if textvariable is not None:
            trace = textvariable.trace_add("write", self.update_text)
            self.bind("<Destroy>", lambda _: textvariable.trace_remove("write", trace), add=True)
            self.itemconfigure(self.label, text=textvariable.get())
        self.bind("<Configure>", self.position)
        self.bind("<<ThemeChanged>>", self.apply_theme)
        self.bind("<<LayoutDpiChanged>>", self.apply_theme)
        self.bind("<Enter>", lambda _: self.set_flag("hovered", True))
        self.bind("<Leave>", lambda _: self.set_flag("hovered", False))
        self.bind("<FocusIn>", lambda _: self.set_flag("focused", True))
        self.bind("<FocusOut>", self.blur)
        self.bind("<ButtonPress-1>", self.press)
        self.bind("<ButtonRelease-1>", self.release)
        self.bind("<KeyPress-space>", self.press)
        self.bind("<KeyRelease-space>", self.release)
        self.bind("<Return>", lambda _: self.invoke())
        self.apply_theme()
        if state == "disabled":
            self.state(["disabled"])

    def update_text(self, *_):
        self.configure(text=self.textvariable.get())

    def configure(self, cnf=None, **options):
        if cnf is not None or not options:
            return super().configure(cnf, **options)
        changed = False
        if "text" in options:
            text = options.pop("text")
            if text != self.itemcget(self.label, "text"):
                self.itemconfigure(self.label, text=text)
                changed = True
        if "style" in options:
            role = options.pop("style")
            if role != self.role:
                self.role = role
                changed = True
        if "image" in options:
            self.image = options.pop("image")
            self.itemconfigure(self.art, image=self.image or "")
            changed = True
        if "command" in options:
            self.command = options.pop("command")
        if "state" in options:
            self.state(["disabled" if options.pop("state") == "disabled" else "!disabled"])
        if options:
            super().configure(**options)
        if changed:
            self.apply_theme()

    config = configure

    def cget(self, key):
        if key == "style":
            return self.role
        if key == "text":
            return self.itemcget(self.label, "text")
        return super().cget(key)

    def apply_theme(self, _=None):
        px = layout_pixels(self)
        components = getattr(self._root(), "component_styles", None)
        dimensions = components.dimensions if components else DIMENSIONS
        self.tab = self.role == "Design.Tab.TButton"
        is_icon = self.icon is not None or self.role in ("Icon.TButton", "Design.Icon.TButton", "Nav.Icon.TButton")
        self.radius = px(dimensions["radius"])
        self.stroke = px(CONTROL_BORDER)
        self.alignment = "left" if self.role == "Design.Menu.TButton" else "center"
        face = self.style.lookup(self.role, "font") or "TkDefaultFont"
        metrics = font.Font(root=self, font=face)
        self.itemconfigure(self.label, font=face)
        natural = metrics.measure(self.itemcget(self.label, "text"))
        if self.image:
            natural = max(natural, self.image.width())
        characters = self.char_width * metrics.measure("0")
        spacing = self.style.lookup(self.role, "padding")
        padding = self.tk.splitlist(spacing) if isinstance(spacing, (str, tuple)) else (spacing,)
        inset = self.winfo_pixels(padding[0]) if padding else px(12)
        # ttk treats positive widths as fixed text widths and negative widths as minimums.
        width = characters if characters > 0 else max(natural, -characters)
        height = (px(self.logical_height) if self.logical_height is not None
                  else px(dimensions["navigation" if self.tab else "button"]))
        if is_icon and not self.itemcget(self.label, "text") and self.role != "Nav.Icon.TButton":
            width = 0
            inset = 0
        default_width = (self.logical_height or dimensions["button"]) if is_icon and self.role != "Nav.Icon.TButton" else 0
        super().configure(width=max(1, px(self.min_width), px(default_width), width + 2 * inset + 2),
                          height=height)
        self.sync_parent_surface()
        self.itemconfigure(self.indicator, width=max(1, px(2)))
        self.position()
        self.paint()

    def position(self, _=None):
        right, bottom = self.winfo_width() - 1, self.winfo_height() - 1
        if right < 2 or bottom < 2:
            return
        r = min(self.radius, right // 2, bottom // 2)
        round_box(self, self.shape, 1, 1, right, bottom, r)
        center = (right + 1) / 2, (bottom + 1) / 2
        anchor = {"left": "w", "center": "center", "right": "e"}[self.alignment]
        padding = layout_pixels(self)(6)
        x = {"w": padding, "e": right-padding}.get(anchor, center[0])
        self.coords(self.label, x, center[1])
        self.itemconfigure(self.label, anchor=anchor)
        self.coords(self.art, *center)
        if self.icon:
            self.delete("action-icon")
            draw_icon(self, self.icon, *center, self.itemcget(self.label, "fill"), tags="action-icon")
        self.coords(self.indicator, 0, bottom, right + 1, bottom)

    def paint(self):
        states = tuple(name for name, enabled in (
            ("disabled", self.disabled), ("pressed", self.pressed and self.hovered),
            ("active", self.hovered), ("focus", self.focused and not self.pointer_focus),
            ("selected", self.selected),
        ) if enabled)
        fill = self.style.lookup(self.role, "background", states)
        ink = self.style.lookup(self.role, "foreground", states)
        edge = self.style.lookup(self.role, "bordercolor", tuple(state for state in states if state != "selected"))
        if self.tab:
            fill = self.style.lookup(self.role, "background", ("active",) if self.hovered else ())
            edge = self.style.lookup(self.role, "bordercolor", ("focus",)) if "focus" in states else fill
        transparent = self.tk.getboolean(self.style.lookup(self.role, "transparentnormal") or False)
        if transparent and (self.disabled or not self.hovered and not self.selected):
            fill = ""
            edge = edge if "focus" in states and not self.disabled else ""
        self.itemconfigure(self.shape, fill=fill, outline=edge if self.stroke else "", width=self.stroke)
        self.itemconfigure(self.label, fill=ink or "black")
        if self.icon:
            self.itemconfigure("action-icon", fill=ink or "black")
        self.itemconfigure(self.indicator, fill=ink or "black",
                           state="normal" if self.tab and self.selected else "hidden")

    def set_flag(self, name, value):
        if getattr(self, name) != value:
            setattr(self, name, value)
            self.paint()

    def state(self, states=None):
        if states is None:
            return tuple(name for name in ("disabled", "selected") if getattr(self, name))
        if "disabled" in states or "!disabled" in states:
            self.set_flag("disabled", "disabled" in states)
            self.pressed = False
            super().configure(takefocus=not self.disabled)
        if "selected" in states or "!selected" in states:
            self.set_flag("selected", "selected" in states)

    def instate(self, states):
        return all(bool(getattr(self, name.lstrip("!"))) != name.startswith("!") for name in states)

    def blur(self, _):
        self.pressed = self.pointer_focus = False
        self.set_flag("focused", False)

    def press(self, event):
        if not self.disabled:
            self.pointer_focus = event.type == tk.EventType.ButtonPress
            if self.pointer_focus:
                self.hovered = True
            self.focus_set()
            self.pressed = True
            self.paint()
        if event.type != tk.EventType.ButtonPress:
            return "break"

    def release(self, event):
        pressed = self.pressed
        self.set_flag("pressed", False)
        if pressed and (event.keysym == "space" or 0 <= event.x < self.winfo_width()
                        and 0 <= event.y < self.winfo_height()):
            self.invoke()
        return "break"

    def invoke(self):
        if not self.disabled and self.command:
            return self.command()


def section_toggle(parent, collapsed, command):
    """Disclosure control used by parameter sections that own their expanded state."""
    return RoundedAction(parent, text="⌄" if collapsed else "⌃", style="Icon.TButton",
                         height=COMPACT_HEIGHT, command=command)


class SegmentedSwitch(SurfaceCanvas):
    """A segmented switch with a shared capsule and keyboard selection."""

    def __init__(self, parent, labels, command, *, secondary=False, width=196, compact=False, stretch=False,
                 icon_rects=None):
        super().__init__(parent, highlightthickness=0, borderwidth=0, takefocus=True)
        self.command = command
        self.secondary, self.logical_width, self.compact = secondary, width, compact
        self.index, self.stretch = 0, stretch
        self.disabled_segments = set()
        self.hovered_segment = None
        self.track = self.create_polygon(0, 0, 0, 0, smooth=True, splinesteps=18)
        self.active = self.create_polygon(0, 0, 0, 0, smooth=True, splinesteps=18)
        self.hover_shape = self.create_polygon(0, 0, 0, 0, smooth=True, state="hidden")
        self.labels = [self.create_text(0, 0, text=label, state="hidden" if icon_rects else "normal")
                       for label in labels]
        self.icons = [
            [(self.create_polygon(0, 0, 0, 0, fill="", smooth=True), rect) for rect in icon]
            for icon in (icon_rects or ())
        ]
        for event in ("<Configure>", "<<ThemeChanged>>", "<<LayoutDpiChanged>>", "<FocusIn>", "<FocusOut>"):
            self.bind(event, self.paint)
        self.bind("<ButtonRelease-1>", self.click)
        self.bind("<Motion>", lambda event: self.hover_segment(self.segment_at(event.x)))
        self.bind("<Leave>", lambda _: self.hover_segment(None))
        self.bind("<Left>", lambda _: self.choose(max(0, self.index - 1)))
        self.bind("<Right>", lambda _: self.choose(min(len(self.labels) - 1, self.index + 1)))
        self.bind("<space>", lambda _: self.choose((self.index + 1) % len(self.labels)))
        self.paint()

    @classmethod
    def for_variable(cls, parent, variable, labels, changed, *, width):
        def choose(index):
            variable.set(labels[index])
            changed()

        switch = cls(parent, labels, choose, secondary=True, width=width)

        def sync(*_):
            value = variable.get()
            switch.select(labels.index(value) if value in labels else 0)

        trace = variable.trace_add("write", sync)
        switch.bind("<Destroy>", lambda _: variable.trace_remove("write", trace), add=True)
        sync()
        return switch

    def click(self, event):
        if 0 <= event.x < self.winfo_width() and 0 <= event.y < self.winfo_height():
            self.focus_set()
            return self.choose(self.segment_at(event.x))

    def segment_at(self, x):
        return next((i for i, (_, end) in enumerate(self.segments) if x < end), len(self.labels)-1)

    def hover_segment(self, index):
        if self.hovered_segment != index:
            self.hovered_segment = index
            self.paint()

    def choose(self, index):
        if index != self.index and index not in self.disabled_segments:
            self.command(bool(index) if len(self.labels) == 2 else index)
        return "break"

    def set_enabled(self, index, enabled):
        if enabled:
            self.disabled_segments.discard(index)
        else:
            self.disabled_segments.add(index)
        self.paint()

    def select(self, index):
        if index != self.index:
            self.index = index
            self.paint()

    def paint(self, _=None):
        styles = self._root().component_styles
        palette, px = styles.palette, styles.px
        width, height = px(self.logical_width), px(SEGMENT_HEIGHT)
        outer = px(RADIUS_MD)
        inner = px(styles.dimensions["radius"])
        self.configure(width=width, height=height)
        self.sync_parent_surface()
        if self.stretch and self.winfo_width() > 1:
            width = self.winfo_width()
        round_box(self, self.track, 1, 1, width - 1, height - 1, outer)
        focus = "Accent"
        self.itemconfigure(self.track, fill=palette.get("SegmentTrack", palette["Control"]),
                           outline=palette[focus] if self.focus_get() is self else (
                               palette["Border"]))
        count = len(self.labels)
        inset = min(px(SEGMENT_INSET+1), (height-2)/2)
        gap = min(px(SEGMENT_GAP), max(0, (width-2*inset-1)/count))
        span = max(1, width-2*inset-gap*(count-1))
        self.segments = []
        start = inset
        for _ in self.labels:
            end = start + span / count
            self.segments.append((start, end))
            start = end + gap
        start, end = self.segments[self.index]
        round_box(self, self.active, start, inset, end, height - inset, inner)
        active_fill = "Pressed" if self.secondary and "Pressed" in palette else "SelectedBackground"
        active_text = "TextPrimary" if self.secondary else "Accent"
        self.itemconfigure(self.active, fill=palette[active_fill])
        hover = self.hovered_segment
        show_hover = hover is not None and hover != self.index and hover not in self.disabled_segments
        self.itemconfigure(self.hover_shape, fill=palette["Hover"], state="normal" if show_hover else "hidden")
        if show_hover:
            start, end = self.segments[hover]
            round_box(self, self.hover_shape, start, inset, end, height-inset, inner)
        for index, label in enumerate(self.labels):
            start, end = self.segments[index]
            self.coords(label, (start+end)/2, height / 2)
            self.itemconfigure(label, font=styles.font(),
                               fill=palette["TextDisabled"] if index in self.disabled_segments else (
                                   palette[active_text] if index == self.index
                                   else palette["TextPrimary"]))

        scale = px(20) / 24
        for index, icon in enumerate(self.icons):
            start, end = self.segments[index]
            left, top = (start+end)/2 - 12 * scale, height / 2 - 12 * scale
            ink = palette["Accent"] if index == self.index else palette["TextSecondary"]
            for item, (x, y, wide, tall, dashed) in icon:
                round_box(self, item, left + x * scale, top + y * scale,
                          left + (x + wide) * scale, top + (y + tall) * scale, scale)
                self.itemconfigure(item, outline=ink, width=1.5 * scale,
                                   dash=(max(1, round(2.2 * scale)), max(1, round(1.8 * scale))) if dashed else ())


class Choice(RoundedAction):
    def __init__(self, parent, value, options, action=None, width=12, style=None, *,
                 menu_style="Design.Menu.TButton", selected_menu_style="Accent.TButton",
                 indicator="▼", option_enabled=None):
        self.menu_style, self.selected_menu_style = menu_style, selected_menu_style
        self.option_enabled = option_enabled
        self.arrow = indicator
        super().__init__(parent, width=width, command=self.open_menu, style=style or "TButton")
        self.value, self.options, self.action = value, options, action
        self.popup = self.hover = self.dismiss = None
        self.menu_frame = None
        self.menu_buttons = ()
        self.menu_options = ()
        self.menu_theme = None
        self.outside_binding = None
        self.host = self.winfo_toplevel()
        self.trace = value.trace_add("write", self.update_caption)
        self.update_caption()
        self.bind("<Enter>", self.queue_open, add=True)
        self.bind("<Leave>", self.queue_close, add=True)
        self.bind("<Down>", lambda _: self.open_menu(keyboard=True))
        self.bind("<Escape>", lambda _: self.close_menu())
        self.bind("<Unmap>", lambda _: self.close_menu())
        self.bind("<Destroy>", self.cleanup)

    def press(self, event):
        self.cancel("hover")
        return super().press(event)

    def update_caption(self, *_):
        self.configure(text=f"{self.value.get()}  {self.arrow}")

    def cancel(self, name):
        task = getattr(self, name)
        if task is not None:
            self.after_cancel(task)
            setattr(self, name, None)

    def queue_open(self, _):
        self.cancel("dismiss")
        if self.popup is None and self.hover is None:
            self.hover = self.after(150, self.open_menu)

    def queue_close(self, _):
        self.cancel("hover")
        self.cancel("dismiss")
        self.dismiss = self.after(180, self.close_if_outside)

    def close_if_outside(self):
        self.dismiss = None
        target = self.winfo_containing(*self.winfo_pointerxy())
        self.close_if_other_widget(target)

    def close_if_other_widget(self, widget):
        while widget is not None:
            if widget is self or widget is self.popup:
                return
            widget = widget.master
        self.close_menu()

    def prepare_menu(self):
        options = tuple(self.options)
        style = ttk.Style(self)
        theme = style.theme_use()
        if self.menu_frame is None:
            self.menu_frame = ttk.Frame(self.host, style="Menu.TFrame",
                                        padding=layout_pixels(self)(MENU_PADDING))
            self.menu_frame.bind("<Enter>", lambda _: self.cancel("dismiss"))
            self.menu_frame.bind("<Leave>", self.queue_close)
            self.menu_frame.bind("<Escape>", lambda _: self.close_menu())
        rebuild = options != self.menu_options
        if rebuild:
            for button in self.menu_buttons:
                button.destroy()
            self.menu_options = options
            self.menu_buttons = tuple(RoundedAction(
                self.menu_frame, text=option, height=MENU_ROW_HEIGHT, command=lambda value=option: self.choose(value),
            ) for option in options)
            count = len(self.menu_buttons)
            for i, button in enumerate(self.menu_buttons):
                button.pack(fill="x")
                button.bind("<Down>", lambda _, j=i: self.menu_buttons[(j + 1) % count].focus_set())
                button.bind("<Up>", lambda _, j=i: self.menu_buttons[(j - 1) % count].focus_set())
                button.bind("<Return>", lambda _, control=button: control.invoke())
        current = self.value.get()
        for option, button in zip(options, self.menu_buttons, strict=True):
            if self.option_enabled:
                button.state(["!disabled" if self.option_enabled(option) else "disabled"])
                button.configure(text=option + ("  ✓" if option == current else ""))
            role = self.selected_menu_style if option == current else self.menu_style
            if button.cget("style") != role:
                button.configure(style=role)
        if rebuild or theme != self.menu_theme:
            self.menu_theme = theme
            self.menu_frame.update_idletasks()

    def open_menu(self, keyboard=False):
        self.cancel("hover")
        if self.popup is not None or not self.options or not self.winfo_ismapped() or self.instate(["disabled"]):
            return
        self.prepare_menu()
        if not self.winfo_exists() or not self.winfo_ismapped():
            return
        popup = self.popup = self.menu_frame
        width = max(self.winfo_width(), popup.winfo_reqwidth())
        height = popup.winfo_reqheight()
        x = self.winfo_rootx() - self.host.winfo_rootx()
        top = self.winfo_rooty() - self.host.winfo_rooty()
        y = top + self.winfo_height()
        if y + height > self.host.winfo_height() and top >= height:
            y = top - height
        x = max(0, min(x, self.host.winfo_width() - width))
        y = max(0, min(y, self.host.winfo_height() - height))
        popup.place(x=x, y=y, width=width, height=height)
        popup.lift()
        self.outside_binding = self.host.bind(
            "<ButtonPress-1>", lambda event: self.close_if_other_widget(event.widget), add=True,
        )
        if keyboard:
            current = self.value.get()
            position = self.menu_options.index(current) if current in self.menu_options else 0
            self.menu_buttons[position].focus_set()

    def close_menu(self):
        self.cancel("hover")
        self.cancel("dismiss")
        if self.outside_binding is not None:
            self.host.unbind("<ButtonPress-1>", self.outside_binding)
            self.outside_binding = None
        if self.popup is not None:
            popup, self.popup = self.popup, None
            if popup.winfo_exists():
                popup.place_forget()

    def choose(self, option):
        self.close_menu()
        if self.option_enabled and (option == self.value.get() or not self.option_enabled(option)):
            return
        self.value.set(option)
        if self.action:
            self.action()

    def cleanup(self, event):
        if event.widget is self:
            self.close_menu()
            if self.menu_frame is not None and self.menu_frame.winfo_exists():
                self.menu_frame.destroy()
            self.value.trace_remove("write", self.trace)


class ToggleSwitch(RoundedAction):
    """Boolean switch with the same keyboard and focus behavior as an action."""

    def __init__(self, parent, variable, *, text="", command=None):
        self.variable = variable
        self.caption = text
        def activate():
            variable.set(not variable.get())
            if command:
                command()

        super().__init__(parent, text=text, style="Ghost.TButton", command=activate)
        trace = variable.trace_add("write", lambda *_: self.paint())
        self.bind("<Destroy>", lambda _: variable.trace_remove("write", trace), add=True)

    def apply_theme(self, event=None):
        super().apply_theme(event)
        px = layout_pixels(self)
        width = px(SWITCH_WIDTH)
        height = px(SWITCH_HEIGHT)
        gap = px(7) if self.caption else 0
        caption = font.Font(root=self, font=self.itemcget(self.label, "font")).measure(self.caption)
        self.configure(width=width + caption + gap + px(6), height=max(height + px(6), self.winfo_reqheight()))

    def paint(self):
        super().paint()
        self.itemconfigure(self.shape, fill="", outline=self.style.lookup(self.role, "bordercolor", ("focus",))
                           if self.focused and not self.pointer_focus and not self.disabled else "")
        self.delete("toggle")
        palette = self._root().component_styles.palette
        px = layout_pixels(self)
        width, height = px(SWITCH_WIDTH), px(SWITCH_HEIGHT)
        inset = min(px(SWITCH_INSET), (height-2)/2)
        thumb = min(px(SWITCH_THUMB), height-2*inset, width-2*inset)
        on = self.variable.get()
        x, y = px(3), (self.winfo_height()-height)/2
        color = palette["Accent"] if on else palette["SwitchOff"]
        track = self.create_polygon(0, 0, 0, 0, fill=color, smooth=True, tags="toggle")
        round_box(self, track, x, y, x+width, y+height, px(RADIUS_FULL))
        left = x+width-inset-thumb if on else x+inset
        top = y+(height-thumb)/2
        self.create_oval(left, top, left+thumb, top+thumb, fill=palette.get("PrimaryText" if on else "SwitchThumb", palette["TextPrimary"]),
                         outline="", tags="toggle")
        self.coords(self.label, x+width+px(7), self.winfo_height()/2)
        self.itemconfigure(self.label, anchor="w")

    def position(self, event=None):
        super().position(event)
        self.paint()
