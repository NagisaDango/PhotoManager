"""Dock an existing canvas and its controls without replacing either widget."""
import tkinter as tk
from photomanager.ui.drawn_controls import CanvasScrollbar
from tkinter import ttk

from .theme import SPLITTER_WIDTH
from .controls import Choice, RoundedAction
from .dpi import layout_pixels, layout_units


POSITIONS = ("自动布局", "停靠底部", "停靠右侧")


class PanelToggle(RoundedAction):
    """Draw the dock edge and the current expand/collapse direction."""

    def __init__(self, parent, command):
        self.side = "bottom"
        super().__init__(parent, text="", command=command, width=1, min_width=34, height=32)
        self.frame_icon = self.create_rectangle(0, 0, 0, 0)
        self.division = self.create_line(0, 0, 0, 0)
        self.arrow = self.create_line(0, 0, 0, 0, 0, 0, 0, 0, capstyle="round", joinstyle="round")

    def sync(self, side, folded):
        self.side = side
        self.state(["!selected" if folded else "selected"])
        self.paint()

    def paint(self):
        super().paint()
        if not hasattr(self, "frame_icon"):
            return
        unit = layout_pixels(self)(20) / 20
        cx, cy = self.winfo_width() / 2, self.winfo_height() / 2

        def place(item, *points):
            self.coords(item, *(value for x, y in points for value in (cx + x * unit, cy + y * unit)))

        if self.side == "right":
            place(self.frame_icon, (-9, -6), (9, 6))
            place(self.division, (3, -6), (3, 6))
            start, end = (-6, -1) if not self.selected else (-1, -6)
            place(self.arrow, (start, 0), (end, 0), (end + (start - end) / 2, -2.5),
                  (end, 0), (end + (start - end) / 2, 2.5))
        else:
            place(self.frame_icon, (-6, -9), (6, 9))
            place(self.division, (-6, 3), (6, 3))
            start, end = (-6, -1) if not self.selected else (-1, -6)
            place(self.arrow, (0, start), (0, end), (-2.5, end + (start - end) / 2),
                  (0, end), (2.5, end + (start - end) / 2))
        palette = self._root().component_styles.palette
        color = palette["Accent" if self.selected else "TextPrimary"]
        self.itemconfigure(self.frame_icon, outline=color, width=1.35 * unit)
        for item in (self.division, self.arrow):
            self.itemconfigure(item, fill=color, width=1.35 * unit)


class DockedWorkspace(ttk.Frame):
    def __init__(self, parent, preferences, *, name, fixed=False, fit_controls=False, toggle_parent=None):
        super().__init__(parent)
        self.preferences = preferences
        self.fixed = fixed
        self.fit_controls = fit_controls
        self.scroll_outer = True
        self.content_minimum = None
        self.external_toggle = toggle_parent is not None
        self.mode = None
        self.side = None
        self.reflow = lambda side: None
        self.preview = ttk.Frame(self)
        self.panel = ttk.Frame(self)
        self.divider = ttk.Frame(self, style="Viewport.TFrame")
        self.divider.bind("<B1-Motion>", self.resize_panel)
        header = ttk.Frame(self.panel, padding=layout_units((4, 2)))
        header.pack(fill="x")
        self.header = header
        self.title = ttk.Label(header, text=name, style="Section.TLabel")
        self.position = tk.StringVar(master=self, value=POSITIONS[0])
        self.position_choice = Choice(header, self.position, POSITIONS, self.change_position, width=10)
        if self.external_toggle:
            from .popup import Tooltip

            self.toggle_button = PanelToggle(toggle_parent, self.toggle)
            tip = Tooltip(self.toggle_button)

            def describe_panel(_):
                side = "右侧" if self.side == "right" else "底部"
                action = "展开" if self.folded else "收起"
                tip.set(f"{action}{side}调整面板")

            self.toggle_button.bind("<Enter>", describe_panel, add=True)
        else:
            self.toggle_button = RoundedAction(header, text="折叠", command=self.toggle)
        self.toggle_button.pack(side="right", padx=layout_units(4))
        self.scroller = tk.Canvas(self.panel, width=1, height=1, highlightthickness=0)
        self.update_surface()
        self.scroller.bind("<<ThemeChanged>>", self.update_surface, add=True)
        self.scroller.bind("<Map>", self.update_surface, add=True)
        self.scrollbar = CanvasScrollbar(self.panel, command=self.scroller.yview)
        self.scroller.configure(yscrollcommand=self.update_scrollbar)
        self.controls = ttk.Frame(self.scroller, padding=layout_units(4))
        self.content = self.scroller.create_window(0, 0, window=self.controls, anchor="nw")
        owner = self.winfo_toplevel()
        wheel_binding = owner.bind("<MouseWheel>", self.scroll_controls, add=True)
        fit_task = None

        def refresh_content():
            nonlocal fit_task
            fit_task = None
            self.fit_content()

        def content_visibility(event):
            nonlocal fit_task
            widget = event.widget
            while widget is not None and widget is not self.controls:
                widget = widget.master
            if widget is self.controls and fit_task is None:
                fit_task = self.after_idle(refresh_content)

        visibility_bindings = [(sequence, owner.bind(sequence, content_visibility, add=True))
                               for sequence in ("<Map>", "<Unmap>")]

        def unbind_events(event):
            if event.widget is not self:
                return
            if fit_task is not None:
                self.after_cancel(fit_task)
            if owner.winfo_exists():
                owner.unbind("<MouseWheel>", wheel_binding)
                for sequence, binding in visibility_bindings:
                    owner.unbind(sequence, binding)

        self.bind("<Destroy>", unbind_events, add=True)
        self.controls.bind("<Configure>", self.fit_content)
        self.scroller.bind("<Configure>", self.fit_content)
        self.bind("<Configure>", lambda _: self.fit_panel())
        self.bind("<<LayoutDpiChanged>>", lambda _: self.fit_panel())

    def scroll_controls(self, event):
        if not self.scroller.winfo_ismapped():
            return
        widget = self.winfo_containing(event.x_root, event.y_root)
        while widget is not None and widget is not self.scroller and widget is not self.scrollbar:
            inner = getattr(widget, "panel_scroller", None)
            if inner is not None:
                if inner.yview() != (0.0, 1.0):
                    inner.yview_scroll(-int(event.delta / 120), "units")
                return "break"
            widget = widget.master
        if widget is None:
            return
        if self.scroll_outer and self.scroller.yview() != (0.0, 1.0):
            self.scroller.yview_scroll(-int(event.delta / 120), "units")
        return "break"

    def update_surface(self, _event=None):
        surface = ttk.Style(self).lookup("TFrame", "background")
        if self.scroller.cget("background") != surface:
            self.scroller.configure(background=surface)

    def set_mode(self, mode, default_side):
        if mode == self.mode:
            return
        self.mode = mode
        self.default_side = default_side
        self.state = self.preferences.get(mode)
        if not isinstance(self.state, dict):
            self.state = self.preferences[mode] = {}
        position = self.state.get("position")
        self.position.set(position if not self.fixed and position in POSITIONS else POSITIONS[0])
        self.layout_panel()

    def change_position(self):
        self.state["position"] = self.position.get()
        self.layout_panel()

    @property
    def folded(self):
        if self.external_toggle:
            return self.preferences.get("panel_hidden", False)
        return self.state.get("folded", False)

    def toggle(self):
        if self.external_toggle:
            self.preferences["panel_hidden"] = not self.folded
        else:
            self.state["folded"] = not self.folded
        self.layout_panel()

    def layout_panel(self):
        position = self.position.get()
        side = self.default_side if position == POSITIONS[0] else ("right" if position == POSITIONS[2] else "bottom")
        if self.side != side:
            self.side = side
            self.reflow(side)
        folded = self.folded
        compact = folded and side == "right"
        if self.external_toggle:
            self.toggle_button.sync(side, folded)
        else:
            self.toggle_button.configure(text="展开" if folded else "折叠")
        self.title.pack_forget()
        self.position_choice.pack_forget()
        if not compact:
            if self.external_toggle and side == "right":
                self.title.pack(side="top", anchor="w", padx=layout_units(6), pady=layout_units((5, 3)))
            else:
                self.title.pack(side="left")
            if not self.fixed:
                self.position_choice.pack(side="right", before=self.toggle_button)
        for widget in (self.preview, self.panel, self.divider, self.scroller, self.scrollbar):
            widget.pack_forget()
        if not folded:
            dimension = "width" if side == "right" else "height"
            cursor = "sb_h_double_arrow" if side == "right" else "sb_v_double_arrow"
            self.divider.configure(width=1, height=1, cursor=cursor)
            self.divider.configure(**{dimension: layout_units(SPLITTER_WIDTH)})
            self.scroller.pack(side="left", fill="both", expand=True)
        if not folded or not self.external_toggle:
            self.panel.pack(side=side, fill="y" if side == "right" else "x")
        if not folded:
            self.divider.pack(side=side, fill="y" if side == "right" else "x")
        self.preview.pack(fill="both", expand=True)
        self.fit_panel()

    def reset_size(self):
        self.state.pop(self.side, None)
        self.fit_panel()

    def resize_panel(self, event):
        px = layout_pixels(self)
        size = (self.winfo_rootx() + self.winfo_width() - event.x_root if self.side == "right"
                else self.winfo_rooty() + self.winfo_height() - event.y_root)
        scale = px(100) / 100
        self.state[self.side] = round(size / scale)
        self.fit_panel()

    def fit_panel(self):
        if self.side is None:
            return
        px = layout_pixels(self)
        right = self.side == "right"
        if self.folded:
            if not self.external_toggle:
                self.panel.pack_propagate(True)
            return
        def preferred(key, default):
            value = self.state.get(key)
            return value if type(value) is int and 0 < value <= 3000 else default

        minimum_width = px(350 if self.external_toggle else 320 if self.fit_controls else 278)
        minimum_height = px(180 if self.external_toggle else 100)
        if not right and self.content_minimum is not None:
            minimum_height = max(minimum_height, self.content_minimum() + self.header.winfo_reqheight())
        if self.fit_controls and not right:
            minimum_height = max(minimum_height, self.controls.winfo_reqheight() + self.header.winfo_reqheight())
        width = max(minimum_width, min(px(preferred("right", 320)), self.winfo_width() - px(280)))
        default_height = 310 if self.external_toggle and not self.fit_controls else 146
        height = max(minimum_height, min(px(preferred("bottom", default_height)), self.winfo_height() - px(185)))
        self.panel.pack_propagate(False)
        target = (width, 1) if right else (1, height)
        if (int(self.panel.cget("width")), int(self.panel.cget("height"))) != target:
            self.panel.configure(width=target[0], height=target[1])

    def set_outer_scroll(self, enabled):
        if self.scroll_outer != enabled:
            self.scroll_outer = enabled
            if not enabled:
                self.scrollbar.pack_forget()
                self.scroller.yview_moveto(0)
            self.fit_content()

    def fit_content(self, _=None):
        width = max(1, self.scroller.winfo_width())
        visible_height = self.scroller.winfo_height()
        self.scroller.itemconfigure(self.content, width=width,
                                    height=0 if self.scroll_outer else visible_height)
        height = self.controls.winfo_reqheight() if self.scroll_outer else visible_height
        self.scroller.configure(scrollregion=(0, 0, width, max(height, visible_height)))
        if height <= visible_height:
            self.scroller.yview_moveto(0)
        if self.fit_controls and self.side == "bottom":
            self.fit_panel()

    def update_scrollbar(self, first, last):
        if self.scroll_outer and self.side is not None and not self.folded and self.scroller.winfo_manager():
            self.scrollbar.set_auto(first, last, side="right", fill="y", before=self.scroller)
