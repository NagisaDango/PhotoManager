import sys
from copy import deepcopy
import tkinter as tk
from photomanager.ui.popup import PopupWindow
from tkinter import font as tkfont
from photomanager.ui.drawn_controls import RoundedEntry, CanvasScale, bind_numeric_scrub
from photomanager.ui.controls import Choice, RoundedAction, SegmentedSwitch
from photomanager.ui.component_styles import canvas_colors
from photomanager.ui.dock import DockedWorkspace
from photomanager.ui.dpi import layout_pixels, layout_units, window_size
from tkinter import messagebox, ttk

import cv2
import numpy as np
from PIL import Image, ImageTk

from .adjustments import (
    CONTROLS, DEFAULTS, adjustment_matrix, drag_adjustment, preview_view_matrix,
    resize_matrix, translation, zoom_offset,
)
from .color_match import apply_match, enabled as color_enabled, to_lab
from .color_panel import ColorPanel
from .geometry import export_frame, guide_crop
from .grid_warp import HANDLES, REGULAR, drag_surface, grid_covers_frame, grid_lines, preview_grid, surface
from .frame_guide import GUIDE_BLUE, GUIDE_RED, guide_edges, guide_is_covered, screenshot_outline
from .interaction import SpringBack, bounded_pan, jump_slider
from .visuals import make_thumbnail


if sys.platform == "win32":
    from ctypes import windll

    get_key_state = windll.user32.GetAsyncKeyState
else:
    get_key_state = None


class AlignmentEditor:
    def __init__(self, parent, reference, photo, bases, fitted_values, initial=None, *, inline=False, view=None, dock_preferences=None, fixed_dock=False, embedded=False, toolbar=None):
        self.result = None
        self.fixed_dock = fixed_dock
        self.embedded = embedded
        self.before = False
        self.preview_stage = "final"
        self.on_parameters_changed = None
        self.people_tab = False
        self.people = None
        self.color_tab = False
        self.color_panel = None
        self.color_cache = None
        self.color_render = None
        self.single_reference = bool(view and view.get("single_reference", False))
        self.history = []
        self.redo_history = []
        self.tab_history = {tab: ([], []) for tab in range(3)}
        self.gesture = None
        self.pending = None
        self.settle_pending = None
        self.draft = False
        self.view = view if view is not None else {}
        self.closed_by_editor = False
        self.zoom = self.view.get("zoom", 1.0)
        self.pan = self.view.get("pan", (0.0, 0.0))
        self.drag = None
        self.photo_drag = None
        self.keys = set()
        self.control_limits = {key: (low, high) for key, _, low, high, _ in CONTROLS}
        self.panel_bounds = []
        self.preview_controls_state = None
        self.badge = None
        reference_preview = make_thumbnail(reference)
        self.reference = np.asarray(reference_preview)
        self.photo = np.asarray(make_thumbnail(photo))
        self.reference_mask = self._source_mask(reference, reference_preview.size)
        self.photo_mask = self._source_mask(photo, self.photo.shape[1::-1])
        self.source_map = np.linalg.inv(resize_matrix(photo.size, self.photo.shape[1::-1]))
        self.reference_source_map = np.linalg.inv(resize_matrix(reference.size, reference_preview.size))
        self.reference_size = reference.size
        self.photo_size = photo.size
        self.photo_caption = ""
        self.export_size, self.reference_map = export_frame(reference.size, photo.size)
        self.bases = bases
        self.fitted_values = fitted_values
        initial = {**(initial or {}), **self.view.get("draft", {})}
        self.settings = {
            mode: {"values": self._rounded(settings["values"]), "shape": settings["shape"]}
            for mode, settings in {**fitted_values, **(initial or {})}.items()
        }
        self.canvas_items = []
        self.reference_cache = None
        self.aligned_cache = None

        window = self.window = ttk.Frame(parent) if inline else PopupWindow(parent)
        style = ttk.Style(window)
        canvas_background, self.foreground = canvas_colors(window)
        self.background = style.lookup("TFrame", "background") or "#121922"
        if not inline:
            window.configure(background=self.background)
            window.title("实时对比与手动调整")
            width, height = window_size(window, 1200, 760)
            window.geometry(f"{width}x{height}")
            window.minsize(*window_size(window, 780, 580))
            window.grab_set()
            window.protocol("WM_DELETE_WINDOW", self._close)
        window.bind("<Destroy>", self._destroy, add=True)
        self.spring = SpringBack(window)
        window.bind("<KeyPress>", self._key_down)
        window.bind("<KeyRelease>", self._key_up)

        self.view_mode = tk.StringVar(master=window, value=self.view.get("layout", "左右对比"))
        active = self.view.get("base")
        self.base_mode = tk.StringVar(master=window, value=active if active in bases else next(iter(bases)))
        self.active_mode = self.base_mode.get()
        self.opacity = tk.DoubleVar(master=window, value=self.view.get("opacity", 50))
        self.show_reference = tk.BooleanVar(master=window, value=self.view.get("show_reference", True))
        self.values = self.settings[self.active_mode]["values"]
        saved = (initial or {}).get(self.active_mode, {})
        self.grid = np.asarray(saved.get("warp_controls", REGULAR), dtype=float).copy()
        self.grid_enabled = tk.BooleanVar(master=window, value=saved.get("warp_enabled", False))
        self.grid_drag = None
        self.fields = {}
        self.sliders = {}
        self.scales = {}
        self.loading_controls = False

        top = ttk.Frame(toolbar if toolbar is not None else window,
                        padding=layout_units((4, 0) if toolbar is not None else (12, 10, 12, 0)))
        top.pack(fill="x")
        modes = ("左右对比", "上下对比", "重叠模式")
        if fixed_dock:
            modes += ("单图",)
        if embedded:
            from photomanager.ui.popup import Tooltip
            labels = ("左右对比", "上下对比", "叠加对比", "单图调整")
            # Rectangle geometry from the four supplied 24 × 24 SVG view boxes.
            icons = (
                ((2, 5, 8.5, 14, False), (13.5, 5, 8.5, 14, False)),
                ((3, 2, 18, 8.5, False), (3, 13.5, 18, 8.5, False)),
                ((2, 4, 16, 14, True), (6, 7, 16, 14, False)),
                ((2, 5, 20, 14, False),),
            )
            self.view_switch = SegmentedSwitch(top, labels, lambda index: self.view_mode.set(modes[index]),
                                               width=184, icon_rects=icons)
            self.view_switch.pack(side="left")
            tip = Tooltip(self.view_switch)

            def tooltip_mode(event):
                index = event.x * len(labels) // max(1, self.view_switch.winfo_width())
                tip.set(labels[index] if 0 <= index < len(labels) else "")

            def show_mode(*_):
                value = self.view_mode.get()
                self.view_switch.select(modes.index(value) if value in modes else 0)
                self._schedule()

            self.view_switch.bind("<Motion>", tooltip_mode, add=True)
            self.view_mode.trace_add("write", show_mode)
            value = self.view_mode.get()
            self.view_switch.select(modes.index(value) if value in modes else 0)
            ttk.Label(top, text="同步缩放", style="Muted.TLabel").pack(side="left", padx=layout_units(8))
        else:
            for title in modes:
                ttk.Radiobutton(top, text=title, variable=self.view_mode, value=title,
                                command=self._schedule).pack(side="left", padx=layout_units((0, 12)))
        if fixed_dock:
            if not embedded:
                self.before_button = RoundedAction(top, text="恢复调整前", command=self._toggle_before)
                self.before_button.pack(side="left", padx=layout_units(3))
            if embedded:
                actual_button = RoundedAction(top, text="100%", command=self._actual_view)
                actual_button.pack(side="right", padx=layout_units(3))
                RoundedAction(top, text="适应窗口", command=self._reset_view).pack(side="right", padx=layout_units(3))
            self.single_button = RoundedAction(top, text="切换单图", command=self._toggle_single)
            if not embedded:
                self.single_button.pack(side="left")
            window.bind("<KeyPress-backslash>", self._toggle_before, add=True)
            canvas_undo = lambda _: self._restore_history()
            canvas_redo = lambda _: self._restore_history(redo=True)
        if not embedded:
            if len(bases) > 1:
                Choice(top, self.base_mode, tuple(bases), self._change_base,
                       width=17).pack(side="left", padx=layout_units((0, 12)))
            self.base_status = ttk.Label(top)
            self.base_status.pack(side="left", padx=layout_units((0, 8)))
        dock = DockedWorkspace(window, dock_preferences if dock_preferences is not None
                               else self.view.setdefault("dock", {}), name="调整参数", fit_controls=embedded, toggle_parent=top if embedded else None)
        dock.pack(fill="both", expand=True, padx=layout_units(10), pady=layout_units(6))
        self.dock = dock
        if embedded:
            dock.toggle_button.pack_configure(before=actual_button)
        self.overlay_controls = ttk.Frame(dock.preview if embedded else top)
        self.reference_check = ttk.Checkbutton(
            self.overlay_controls, text="显示动漫截图", variable=self.show_reference, command=self._schedule,
        )
        self.reference_check.pack(side="right", padx=layout_units((8, 0)))
        self.opacity_label = ttk.Label(self.overlay_controls, text="截图 50%")
        self.opacity_label.pack(side="right", padx=layout_units((0, 6)))
        self.opacity_slider = CanvasScale(self.overlay_controls, from_=0, to=100, variable=self.opacity,
                                        command=lambda _: self._schedule(), length=layout_units(110))
        self.opacity_slider.pack(side="right", padx=layout_units((0, 8)))
        jump_slider(self.opacity_slider)
        self.canvas = tk.Canvas(dock.preview, bg=canvas_background, highlightthickness=0)
        self.preview_background = tuple(channel // 257 for channel in self.canvas.winfo_rgb(canvas_background))
        self.canvas.bind("<<ThemeChanged>>", self.update_canvas_theme, add=True)
        self.canvas.pack(fill="both", expand=True)
        self.canvas.bind("<Configure>", lambda _: self._schedule())
        self.canvas.bind("<MouseWheel>", self._wheel)
        self.canvas.bind("<ButtonPress-3>", self._begin_pan)
        self.canvas.bind("<B3-Motion>", self._pan)
        self.canvas.bind("<ButtonRelease-3>", self._end_pan)
        self.canvas.bind("<ButtonPress-1>", self._begin_adjust)
        self.canvas.bind("<B1-Motion>", self._adjust_drag)
        self.canvas.bind("<ButtonRelease-1>", self._end_adjust)
        self.canvas.bind("<FocusOut>", lambda _: self.keys.clear())
        self.canvas.bind("<KeyPress>", self._key_down)
        self.canvas.bind("<KeyRelease>", self._key_up)
        self.canvas.bind("<Map>", lambda _: self.canvas.focus_set())
        if fixed_dock:
            self.canvas.bind("<Control-z>", canvas_undo)
            self.canvas.bind("<Control-Shift-Z>", canvas_redo)

        controls = dock.controls
        if fixed_dock and not embedded:
            RoundedAction(dock.toggle_button.master, text="默认尺寸",
                          command=dock.reset_size).pack(side="right", padx=layout_units(4))
        titles = ("平移", "旋转与缩放", "透视")
        groups = [ttk.Frame(controls, padding=layout_units((5, 2))) for _ in titles]
        for group in groups:
            group.columnconfigure(1, weight=1)
            ttk.Separator(group, style="Design.TSeparator").grid(row=0, column=0, columnspan=3, sticky="ew")
        rows = [[] for _ in groups]
        for index, control in enumerate(CONTROLS):
            group = index // 2
            rows[group].append(self._control(groups[group], *control))
        headings = [ttk.Label(group, text=title, style="Section.TLabel")
                    for group, title in zip(groups, titles, strict=True)]
        hidden = set()

        def toggle_group(index):
            hidden.symmetric_difference_update({index})
            reflow(dock.side)

        toggles = [RoundedAction(group, command=lambda index=index: toggle_group(index), style="Design.Section.TButton")
                   for index, group in enumerate(groups)]

        def reflow(side):
            right = side == "right"
            for index, (group, title, toggle, heading) in enumerate(zip(groups, titles, toggles, headings, strict=True)):
                controls.columnconfigure(index, weight=0 if right and index else 1)
                group.grid(row=index if right else 0, column=0 if right else index, sticky="nsew",
                           padx=layout_units(2), pady=layout_units(2))
                if right:
                    heading.grid_remove()
                    toggle.configure(text=("▸ " if index in hidden else "▾ ") + title)
                    toggle.grid(row=1, column=0, columnspan=3, sticky="ew")
                else:
                    toggle.grid_remove()
                    heading.grid(row=1, column=0, columnspan=3, sticky="w", pady=layout_units((4, 3)))
                for offset, (label, slider, entry) in enumerate(rows[index]):
                    if right and index in hidden:
                        for widget in (label, slider, entry):
                            widget.grid_remove()
                        continue
                    stacked = embedded and right
                    row = 2 + offset * (2 if stacked else 1)
                    label.grid(row=row, column=0, columnspan=2 if stacked else 1, sticky="w")
                    entry.grid(row=row, column=2, sticky="e")
                    slider.grid(row=row + 1 if stacked else row, column=0 if stacked else 1,
                                columnspan=3 if stacked else 1, sticky="ew",
                                padx=layout_units(0 if stacked else 8),
                                pady=layout_units((0, 5) if stacked else 0))

        dock.reflow = reflow
        if embedded:
            mesh = ttk.Frame(controls)
            ttk.Checkbutton(mesh, text="启用 3×3 自由变形", variable=self.grid_enabled,
                            command=self._toggle_grid).pack(side="left")
            RoundedAction(mesh, text="重置网格", command=self._reset_grid).pack(side="left", padx=layout_units(4))
            saved_color = next((item["color_match"] for item in initial.values()
                                if item.get("color_match", {}).get("version") == 1), None)
            self.color_panel = ColorPanel(controls, self, saved_color)
            from .character_panel import CharacterPanel
            self.people = CharacterPanel(self, controls, reference, saved.get("characters"))
            header_actions = ttk.Frame(dock.header)
            self.adjustment_tabs = SegmentedSwitch(
                dock.header, ("几何调整", "色彩调整", "抠图合成"), self._set_adjustment_tab, secondary=False, width=236,
            )
            self.preview_stages = ("original", "before", "final")
            comparison = self.preview_switch = SegmentedSwitch(
                header_actions, ("原始照片", "当前调整前", "最终效果"),
                lambda index: self._set_preview_stage(self.preview_stages[index]),
                secondary=True, width=264,
            )
            comparison.select(2)
            history = ttk.Frame(header_actions)
            from photomanager.ui.popup import Tooltip
            for icon, label, callback in (
                ("undo", "撤销", self._restore_history),
                ("redo", "重做", lambda: self._restore_history(redo=True)),
                ("reset", "重置当前", self._reset),
            ):
                control = RoundedAction(history, icon=icon, command=callback, style="Icon.TButton")
                control.pack(side="left", padx=layout_units(2))
                tip = Tooltip(control)
                control.bind("<Enter>", lambda _, tooltip=tip, text=label: tooltip.set(text), add=True)

            def reflow_embedded(side):
                reflow(side)
                right = side == "right"
                mesh.grid(row=3 if right else 1, column=0, columnspan=1 if right else 3,
                          sticky="ew", padx=layout_units(5), pady=layout_units((6, 4)))
                self.color_panel.grid_remove()
                self.people.frame.grid_remove()
                dock.fit_controls = not self.people_tab
                dock.controls.rowconfigure(0, weight=int(self.people_tab))
                dock.set_outer_scroll(not self.people_tab)
                dock.content_minimum = self.people.bottom_minimum if self.people_tab else None
                if self.color_tab or self.people_tab:
                    for widget in [*groups, mesh]:
                        widget.grid_remove()
                    panel = self.people if self.people_tab else self.color_panel
                    panel.reflow(right)
                    widget = self.people.frame if self.people_tab else self.color_panel
                    widget.grid(row=0, column=0, columnspan=3, sticky="nsew" if self.people_tab else "ew")
                dock.fit_panel()
                dock.title.pack_forget()
                self.adjustment_tabs.pack_forget()
                self.adjustment_tabs.pack(side="top" if right else "left", anchor="w", padx=layout_units(6))
                header_actions.pack_forget()
                header_actions.pack(side="bottom" if right else "right", fill="x" if right else "none",
                                    padx=layout_units(6), pady=layout_units((2, 4)))
                comparison.logical_width = 204 if right else 264
                comparison.paint()
                comparison.pack_forget()
                history.pack_forget()
                history.pack(side="right")
                comparison.pack(side="left")

            def bind_wheel(parent):
                for widget in parent.winfo_children():
                    widget.bind("<MouseWheel>", dock.scroll_controls, add=True)
                    bind_wheel(widget)

            bind_wheel(controls)
            dock.reflow = reflow_embedded
        self.update_dock()
        self.view_mode.trace_add("write", lambda *_: self.update_dock())

        if not embedded:
            ttk.Label(
                window, text="实拍区：左拖平移 · R＋左拖旋转 · S＋左拖缩放 · P＋左拖透视",
                padding=layout_units((12, 6, 12, 0)),
            ).pack(anchor="w")
            mesh = ttk.Frame(window, padding=layout_units((12, 4, 12, 0)))
            mesh.pack(fill="x")
            ttk.Checkbutton(mesh, text="启用 3×3 自由变形", variable=self.grid_enabled,
                            command=self._toggle_grid).pack(side="left")
            RoundedAction(mesh, text="重置网格", command=self._reset_grid).pack(side="left", padx=layout_units(8))
            ttk.Label(mesh, text="左右对比时，在右侧实拍框内按住左键拖动").pack(side="left")
            actions = ttk.Frame(window, padding=layout_units((12, 8)))
            actions.pack(fill="x")
            RoundedAction(actions, text="重置全部" if fixed_dock else "恢复原图", command=self._reset).pack(side="left")
            if fixed_dock:
                RoundedAction(actions, text="撤销", command=self._restore_history).pack(side="left", padx=layout_units(4))
                RoundedAction(actions, text="重做", command=lambda: self._restore_history(redo=True)).pack(side="left")
                if not embedded:
                    RoundedAction(actions, text="保留草稿", command=window.destroy).pack(side="right")
            if not embedded:
                RoundedAction(actions, text="恢复选点值", command=self._reset_fit).pack(side="left", padx=layout_units(8))
            RoundedAction(actions, text="适应画面", command=self._reset_view).pack(side="left")
            ttk.Label(actions, text="滚轮缩放预览 · 右键拖动").pack(side="left", padx=layout_units(10))
            if not embedded:
                RoundedAction(actions, text="取消", command=self._close).pack(side="right")
                RoundedAction(actions, text="保存调整方案" if fixed_dock else "保存调整",
                              command=self._save, style="Primary.TButton").pack(side="right", padx=layout_units(8))
        self._schedule()

    @staticmethod
    def _source_mask(image, size):
        alpha = image.info.get("alignment_alpha")
        if alpha is None:
            return np.full(size[::-1], 255, np.uint8)
        return np.asarray(alpha.resize(size, Image.Resampling.BILINEAR))

    def _set_adjustment_tab(self, index):
        self.color_tab = index == 1
        self.people_tab = index == 2
        if not self.people_tab and self.people.manual:
            self.people.stop_manual()
        self.dock.scroller.yview_moveto(0)
        self.adjustment_tabs.select(index)
        self.dock.reflow(self.dock.side)
        self._schedule()

    def _color_geometry(self):
        size, crop = guide_crop(self.reference_size, self.reference_map, width=1024)
        shape = np.asarray(self.settings[self.active_mode]["shape"])
        photo_map = (crop @ adjustment_matrix(self.values, self.export_size, shape)
                     @ self.reference_map @ self.bases[self.active_mode][0] @ self.source_map)
        reference_map = crop @ self.reference_map @ self.reference_source_map
        grid = self.grid.copy() if self.grid_enabled.get() and not np.array_equal(self.grid, REGULAR) else None
        return size, reference_map, photo_map, grid

    def _store_effects(self, settings):
        if self.people and self.people.state["layers"]:
            state = self.people.state
            layers = [item for item in state["layers"] if not item.get("pending")]
            if layers:
                settings["characters"] = deepcopy(dict(state, layers=layers))
            else:
                settings.pop("characters", None)
        else:
            settings.pop("characters", None)
        settings.pop("color_match", None)
        if self.color_panel and self.color_panel.settings:
            settings["color_match"] = dict(self.color_panel.settings)

    def _actual_view(self):
        if hasattr(self, "native_preview_size") and self.native_preview_size[0] > 0:
            self.zoom = self.export_size[0] / self.native_preview_size[0]
            self.pan = (0, 0)
            self._schedule()

    def update_dock(self):
        mode = self.view_mode.get()
        self.dock.fixed = self.fixed_dock
        if self.embedded:
            if mode == "单图":
                self.single_button.pack(side="left")
            else:
                self.single_button.pack_forget()
        self.dock.set_mode(mode, "bottom" if mode == "左右对比" else "right")

    def _control(self, parent, key, label, minimum, maximum, default):
        caption = ttk.Label(parent, text=label)
        field = self.fields[key] = tk.StringVar(master=self.window, value=f"{self.values[key]:.2f}")
        slider = self.sliders[key] = tk.DoubleVar(master=self.window)
        widget = self.scales[key] = CanvasScale(
            parent, variable=slider, command=lambda value: self._slide(key, value),
        )
        if self.fixed_dock:
            def press(event):
                self._start_history()
                return widget.drag(event)

            def release(event):
                widget.release(event)
                self._finish_history()
                return "break"

            widget.bind("<ButtonPress-1>", press)
            widget.bind("<ButtonRelease-1>", release)
        else:
            jump_slider(widget)
        self._update_slider(key, minimum, maximum)
        entry = RoundedEntry(parent, textvariable=field, width=9, numeric=True)
        if self.fixed_dock:
            def commit():
                self._change(key, minimum, maximum)
                self._format_value(key)

            entry.bind_commit(commit)
        else:
            entry.bind("<FocusOut>", lambda _: self._format_value(key))
            entry.bind("<Return>", lambda _: self._format_value(key))
            field.trace_add("write", lambda *_: self._change(key, minimum, maximum))
        bind_numeric_scrub((caption,), lambda: self.values[key], lambda value: self._slide(key, value),
                           step=(maximum - minimum) / 200,
                           minimum=min(minimum, self.values[key]), maximum=max(maximum, self.values[key]),
                           begin=self._start_history, finish=self._finish_history)
        return caption, widget, entry

    @staticmethod
    def _rounded(values):
        return {key: round(float(values.get(key, default)), 2) for key, default in DEFAULTS.items()}

    def _slide(self, key, position):
        text = f"{float(position):.2f}"
        if text != self.fields[key].get():
            self.fields[key].set(text)
            if self.fixed_dock:
                _, _, low, high, _ = next(control for control in CONTROLS if control[0] == key)
                self._change(key, low, high)

    def _format_value(self, key):
        try:
            value = float(self.fields[key].get())
        except ValueError:
            return
        if np.isfinite(value):
            self.fields[key].set(f"{value:.2f}")

    def _change(self, key, low, high):
        if self.loading_controls:
            return
        try:
            value = round(float(self.fields[key].get()), 2)
        except ValueError:
            return
        if np.isfinite(value) and (key != "scale" or value > 0):
            if value == self.values[key]:
                return
            if self.fixed_dock and self.gesture is None:
                self._record_history(self._snapshot())
            self.values[key] = value
            self._update_slider(key, low, high, sync=False)
            self._interact()

    def _update_slider(self, key, low, high, *, sync=True):
        value = self.values[key]
        widget = self.scales[key]
        lower = min(low, value)
        upper = max(high, value)
        if float(widget.cget("from")) != lower or float(widget.cget("to")) != upper:
            widget.configure(from_=lower, to=upper)
        position = value
        if sync or abs(self.sliders[key].get() - position) > 0.01:
            self.sliders[key].set(position)

    def _change_base(self, _=None):
        self.active_mode = self.base_mode.get()
        self._load_controls()

    def _load_controls(self):
        self.values = self.settings[self.active_mode]["values"]
        self.loading_controls = True
        try:
            for key, _, low, high, _ in CONTROLS:
                self.fields[key].set(f"{self.values[key]:.2f}")
                self._update_slider(key, low, high)
        finally:
            self.loading_controls = False
        self._schedule()

    def _schedule(self):
        if self.pending is None:
            self.pending = self.window.after(16, self._render)

    def _interact(self):
        self.show_final_for_edit()
        self.draft = True
        self._schedule()
        if self.settle_pending is not None:
            self.window.after_cancel(self.settle_pending)
        self.settle_pending = self.window.after(130, self._settle)

    def _settle(self):
        self.settle_pending = None
        self.draft = False
        self._schedule()

    def _panel_at(self, event):
        return next((
            (x, y, width, height) for x, y, width, height in self.panel_bounds
            if x <= event.x < x + width and y <= event.y < y + height
        ), None)

    def _wheel(self, event):
        bounds = self._panel_at(event)
        if bounds is None or not event.delta:
            return
        x, y, width, height = bounds
        zoom = min(8.0, max(1.0, self.zoom * 1.2 ** (event.delta / 120)))
        if zoom != self.zoom:
            self.spring.cancel()
            anchor = (
                (event.x - x - (width - 1) / 2) / width,
                (event.y - y - (height - 1) / 2) / height,
            )
            pan = zoom_offset(self.pan, anchor, self.zoom, zoom)
            self.zoom = zoom
            self.pan = self._bound_pan(pan, (width, height))
            self._interact()
        return "break"

    def _begin_pan(self, event):
        bounds = self._panel_at(event)
        if bounds is not None:
            self.spring.cancel()
            self.drag = (event.x, event.y, bounds[2:], self.pan)
            self.canvas.configure(cursor="fleur")

    def _pan(self, event):
        if self.drag is not None:
            x, y, size, start = self.drag
            pan = (start[0] + (event.x - x) / size[0], start[1] + (event.y - y) / size[1])
            self.pan = self._bound_pan(pan, size, elastic=True)
            self._interact()

    def _end_pan(self, _):
        if self.drag is not None:
            size = self.drag[2]
            self.drag = None
            self.spring.start(self.pan, self._bound_pan(self.pan, size), self._spring_step)
        self.canvas.configure(cursor="")

    def _bound_pan(self, pan, size, *, elastic=False):
        offset = tuple(p * n for p, n in zip(pan, size, strict=True))
        content = tuple(self.zoom * n for n in size)
        return tuple(p / n for p, n in zip(bounded_pan(offset, size, content, elastic=elastic), size))

    def _spring_step(self, pan):
        self.pan = pan
        self._interact()

    def _reset_view(self):
        self.spring.cancel()
        self.zoom = 1.0
        self.pan = (0.0, 0.0)
        self._schedule()

    def _key_down(self, event):
        key = event.keysym.lower()
        if key in ("r", "s", "p"):
            self.keys.add(key)

    def _key_up(self, event):
        self.keys.discard(event.keysym.lower())

    def _snapshot(self):
        mode = self.active_mode
        color = self.color_panel.settings if self.color_panel else None
        return (mode, dict(self.values), self.settings[mode]["shape"], self.grid.tolist(),
                self.grid_enabled.get(), dict(color) if color else None,
                deepcopy(self.people.state) if self.people else None)

    def _histories(self, tab=None):
        if self.embedded:
            if tab is None:
                tab = 2 if self.people_tab else int(self.color_tab)
            return self.tab_history[tab]
        return self.history, self.redo_history

    def _record_history(self, previous, *, tab=None):
        self.show_final_for_edit()
        history, redo = self._histories(tab)
        history.append(previous)
        del history[:-50]
        redo.clear()

    def _start_history(self, _event=None):
        if self.fixed_dock and self.gesture is None:
            self.gesture = self._snapshot()

    def _finish_history(self, _event=None):
        if self.gesture is not None:
            if self.gesture != self._snapshot():
                self._record_history(self.gesture)
            self.gesture = None

    def _restore_history(self, redo=False):
        history, redo_history = self._histories()
        source, target = (redo_history, history) if redo else (history, redo_history)
        if not source:
            return "break"
        if self.embedded and self.people_tab and self.people.job:
            return "break"
        self.show_final_for_edit()
        target.append(self._snapshot())
        mode, values, shape, grid, enabled, color, people = source.pop()
        if self.people and (not self.embedded or self.people_tab):
            self.people.restore(people, keep_manual=True)
        if self.color_panel and (not self.embedded or self.color_tab):
            self.color_panel.settings = color
            self.color_panel.sync()
        if not self.embedded or not (self.color_tab or self.people_tab):
            self.settings[mode] = {"values": values, "shape": shape}
            self.active_mode = mode
            self.base_mode.set(mode)
            self.grid = np.asarray(grid, dtype=float)
            self.grid_enabled.set(enabled)
            self._load_controls()
        self._schedule()
        return "break"

    def show_final_for_edit(self):
        if self.embedded and self.before:
            self._set_preview_stage("final")

    def _set_preview_stage(self, stage):
        if stage == self.preview_stage:
            return
        self.preview_stage = stage
        self.before = stage != "final"
        self.preview_switch.select(self.preview_stages.index(stage))
        self._schedule()

    def _toggle_before(self, _event=None):
        self._set_before(not self.before)

    def _set_before(self, value):
        if self.embedded:
            self._set_preview_stage("before" if value else "final")
            return
        if value != self.before:
            self.before = value
            self.before_button.configure(text="显示调整后" if value else "恢复调整前")
            self._schedule()

    def _toggle_single(self):
        self.single_reference = not self.single_reference
        self.view_mode.set("单图")
        self._schedule()

    def _begin_adjust(self, event):
        if self.people_tab:
            return self.people.press(event)
        if (self.before and not self.embedded) or (self.single_reference and self.view_mode.get() == "单图"):
            return
        panel = self._panel_at(event)
        if panel is None or panel != self.panel_bounds[-1]:
            return
        x, y, width, height = panel
        self.show_final_for_edit()
        self._start_history()
        # The first drag can start after S was pressed while another widget had focus.
        keys = self.keys
        if get_key_state is not None:
            keys = {key for key in ("r", "s", "p") if get_key_state(ord(key.upper())) & 0x8000}
        if self.grid_enabled.get() and not keys:
            position = np.asarray(self._grid_position(event))
            left, top, right, bottom = self.grid_rect
            extent = np.array([right - left, bottom - top])
            nodes = [*HANDLES, *(node for pair in HANDLES.values() for node in pair)]
            distances = [np.linalg.norm((self.grid[node] - position) * extent) for node in nodes]
            nearest = int(np.argmin(distances))
            node = nodes[nearest] if distances[nearest] <= 10 else None
            uv = position.copy()
            for _ in range(20):
                uv += position - surface(uv, self.grid)
            tolerance = 7 / extent
            if node is not None or np.all((uv >= -tolerance) & (uv <= 1 + tolerance)):
                self.spring.cancel()
                self.canvas.focus_set()
                self.canvas.configure(cursor="fleur")
                self.grid_drag = (position, self.grid.copy(), node, np.clip(uv, 0, 1))
                return
        self.spring.cancel()
        self.pan = self._bound_pan(self.pan, (width, height))
        tool = next((key for key in ("r", "s", "p") if key in keys), "move")
        self.canvas.focus_set()
        preview_width, preview_height = self.native_preview_size
        pivot = (
            x + (width - 1) / 2 + width * self.pan[0]
            + preview_width * self.zoom * self.values["translate_x"] / 100,
            y + (height - 1) / 2 + height * self.pan[1]
            + preview_height * self.zoom * self.values["translate_y"] / 100,
        )
        self.photo_drag = (tool, (event.x, event.y), pivot, self.native_preview_size,
                           self.zoom, dict(self.values))
        self.canvas.configure(cursor="fleur" if tool == "move" else "crosshair")

    def _adjust_drag(self, event):
        if self.people_tab:
            return self.people.drag(event)
        if self.grid_drag is not None:
            start, original, node, uv = self.grid_drag
            moved = drag_surface(original, np.asarray(self._grid_position(event)) - start,
                                 node=node, uv=uv)
            if moved is not None:
                self.grid = moved
            self._interact()
            return
        if self.photo_drag is None:
            return
        tool, start, pivot, size, zoom, initial = self.photo_drag
        updates = drag_adjustment(initial, tool, start, (event.x, event.y), pivot, size, zoom)
        for key, value in updates.items():
            low, high = self.control_limits[key]
            value = min(max(high, initial[key]), max(min(low, initial[key]), value))
            self._slide(key, value)

    def _grid_position(self, event):
        x, y, _, _ = self.panel_bounds[-1]
        left, top, right, bottom = self.grid_rect
        return ((event.x - x - left) / (right - left), (event.y - y - top) / (bottom - top))

    def _end_adjust(self, _):
        if self.people_tab:
            return self.people.release(_)
        self._finish_history()
        self.grid_drag = None
        self.photo_drag = None
        self.canvas.configure(cursor="")

    def update_canvas_theme(self, _event):
        background, self.foreground = canvas_colors(self.canvas)
        if self.canvas.cget("background") == background:
            return
        self.canvas.configure(background=background)
        self.preview_background = tuple(channel // 257 for channel in self.canvas.winfo_rgb(background))
        self.reference_cache = self.aligned_cache = None
        for text_id, *_ in self.canvas_items:
            self.canvas.itemconfigure(text_id, fill=self.foreground)
        self._schedule()

    def _warp_preview(self, image, matrix, size, *, draft):
        interpolation = cv2.INTER_NEAREST if draft else cv2.INTER_LINEAR
        if np.allclose(matrix[2, :2], 0, atol=1e-12) and abs(matrix[2, 2]) > 1e-12:
            result = cv2.warpAffine(
                image, matrix[:2] / matrix[2, 2], size,
                flags=interpolation, borderValue=self.preview_background,
            )
        else:
            result = cv2.warpPerspective(
                image, matrix, size, flags=interpolation, borderValue=self.preview_background,
            )
        return Image.fromarray(result)

    def _render(self):
        if self.on_parameters_changed is not None and not self.draft:
            self.on_parameters_changed()
        self.pending = None
        vertical = self.view_mode.get() == "上下对比"
        single = self.view_mode.get() == "单图"
        side_by_side = self.view_mode.get() in ("左右对比", "上下对比")
        show_reference = self.show_reference.get()
        opacity = round(self.opacity.get()) if show_reference else 0
        if not side_by_side and self.grid_enabled.get() and opacity == 100:
            self.opacity.set(50)
            opacity = 50
        controls = (side_by_side or single, show_reference, opacity)
        if self.preview_controls_state != controls:
            if side_by_side or single:
                self.overlay_controls.pack_forget()
            elif self.embedded:
                self.overlay_controls.pack(side="top", fill="x", before=self.canvas)
            else:
                self.overlay_controls.pack(side="right")
            self.opacity_slider.state(["disabled"] if not show_reference else ["!disabled"])
            self.opacity_label.configure(text=f"截图 {opacity}%")
            self.preview_controls_state = controls
        count = 2 if side_by_side else 1
        cw, ch = self.canvas.winfo_width(), self.canvas.winfo_height()
        width, height = self.export_size
        left, top, right, bottom = screenshot_outline(self.reference_size, self.reference_map)
        fit_width = max(width, right - left)
        fit_height = max(height, bottom - top)
        px = layout_pixels(self.canvas)
        header_height = px(27)
        if self.embedded:
            font_height = tkfont.nametofont("TkDefaultFont", root=self.canvas).metrics("linespace")
            header_height = max(header_height, font_height + px(10))
        rows = count if vertical else 1
        reserved_height = max(72 if vertical else 40, rows * header_height + px(8))
        factor = min(max(1, cw - 40) / ((1 if vertical else count) * fit_width),
                     max(1, ch - reserved_height) / (rows * fit_height))
        size = (max(1, round(fit_width * factor)), max(1, round(fit_height * factor)))
        margin = 20 if self.grid_enabled.get() else 8
        fit = min(max(1, size[0] - margin) / max(width, right - left),
                  max(1, size[1] - margin) / max(height, bottom - top))
        self.native_preview_size = (width * fit, height * fit)
        inset = (np.asarray(size) - self.native_preview_size) / 2
        preview_map = (preview_view_matrix(size, self.zoom, self.pan) @ translation(*inset)
                       @ resize_matrix(self.export_size, self.native_preview_size))
        guide = screenshot_outline(self.reference_size, preview_map @ self.reference_map)
        self.grid_rect = guide
        view_key = (size, self.zoom, self.pan, margin)
        if (self.reference_cache is None or self.reference_cache[0] != view_key
                or (not self.draft and self.reference_cache[1])):
            reference_matrix = preview_map @ self.reference_map @ self.reference_source_map
            reference = self._warp_preview(self.reference, reference_matrix, size, draft=self.draft)
            self.reference_cache = (view_key, self.draft, reference)
        reference = self.reference_cache[2]

        base, badge = self.bases[self.active_mode]
        if not self.embedded and badge != self.badge:
            self.base_status.configure(text=badge)
            self.badge = badge
        shape = np.asarray(self.settings[self.active_mode]["shape"])
        key = (view_key, self.draft, self.active_mode, tuple(self.values.values()), tuple(shape.ravel()))
        original = self.preview_stage == "original"
        before_geometry = self.before and not (self.color_tab or self.people_tab)
        before_geometry = before_geometry or original
        grid_visible = self.grid_enabled.get() and not before_geometry
        key += (self.grid.tobytes() if grid_visible else None, before_geometry, original)
        if self.aligned_cache is None or self.aligned_cache[0] != key:
            if original:
                photo_width, photo_height = self.photo.shape[1::-1]
                ratio = min(size[0] / photo_width, size[1] / photo_height)
                dimensions = (photo_width * ratio, photo_height * ratio)
                offset = (np.asarray(size) - dimensions) / 2
                matrix = (preview_view_matrix(size, self.zoom, self.pan) @ translation(*offset)
                          @ resize_matrix((photo_width, photo_height), dimensions))
            else:
                matrix = (
                    preview_map @ (np.eye(3) if before_geometry else adjustment_matrix(self.values, self.export_size, shape))
                    @ self.reference_map @ base @ self.source_map
                )
            if grid_visible and not np.array_equal(self.grid, REGULAR):
                aligned = Image.fromarray(preview_grid(
                    self.photo, matrix, size, guide, self.grid, draft=self.draft, border=self.preview_background,
                ))
                photo_covered = grid_covers_frame(matrix, self.photo.shape[1::-1], guide, self.grid)
            else:
                aligned = self._warp_preview(self.photo, matrix, size, draft=self.draft)
                photo_covered = guide_is_covered(matrix, self.photo.shape[1::-1], guide)
            self.aligned_cache = (key, aligned, photo_covered, matrix)
        aligned = self.aligned_cache[1]
        photo_covered = self.aligned_cache[2]
        color = self.color_panel.settings if self.color_panel else None
        if self.color_tab:
            self.color_panel.refresh_geometry_status()
        fast_geometry = self.draft and self.embedded and not (self.color_tab or self.people_tab)
        if not fast_geometry and (not self.before or (self.people_tab and not original)) and color_enabled(color):
            if self.color_cache is None or self.color_cache[0] is not aligned:
                solid = self.photo_mask
                matrix = self.aligned_cache[3]
                if grid_visible and not np.array_equal(self.grid, REGULAR):
                    mask = preview_grid(solid, matrix, size, guide, self.grid, draft=self.draft, border=0)
                else:
                    mask = cv2.warpPerspective(solid, matrix, size)
                self.color_cache = (aligned, mask, to_lab(aligned))
                self.color_render = None
            if self.color_render is None or self.color_render[0] != color:
                _, mask, lab = self.color_cache
                self.color_render = (dict(color), Image.fromarray(apply_match(aligned, color, mask, lab=lab)))
            aligned = self.color_render[1]
        if (self.people and not fast_geometry and not self.before
                and (self.people.state["layers"] or self.people.gesture)):
            reference, aligned = self.people.preview(reference, aligned, preview_map @ self.reference_map)
        elif self.people:
            self.people.matrix = preview_map @ self.reference_map
        if side_by_side:
            real_title = ("实拍照片 · " + self.photo_caption) if self.embedded else ("调整前" if self.before else "调整后")
            panels = [("动漫参考截图" if self.embedded else "动漫截图", reference, True),
                      (real_title, aligned, photo_covered)]
        elif single:
            panels = [("动漫截图", reference, True)] if self.single_reference else [
                ("调整前" if self.before else "实拍照片", aligned, photo_covered)]
        else:
            overlay = (
                aligned if opacity == 0 else reference if opacity == 100
                else Image.blend(aligned, reference, opacity / 100)
            )
            panels = [("重叠预览 · 动漫截图与实拍", overlay, photo_covered)]
        self._paint(panels, cw, ch, size, guide, header_height)
        self.canvas.delete("warp_grid")
        self.canvas.delete("人物")
        if self.people_tab and not self.before:
            self.people.guides()
        elif grid_visible:
            self._paint_grid()

    def _paint_grid(self):
        x, y, width, height = self.panel_bounds[-1]
        left, top, right, bottom = self.grid_rect
        origin = np.array([left, top])
        extent = np.array([right - left, bottom - top])
        for uv in grid_lines():
            line = surface(uv, self.grid) * extent + origin
            segments = []
            for start, end in zip(line[:-1], line[1:], strict=True):
                visible, a, b = cv2.clipLine((0, 0, width, height), tuple(map(round, start)),
                                             tuple(map(round, end)))
                if visible:
                    if segments and segments[-1][-2:] == [a[0] + x, a[1] + y]:
                        segments[-1].extend((b[0] + x, b[1] + y))
                    else:
                        segments.append([a[0] + x, a[1] + y, b[0] + x, b[1] + y])
            for segment in segments:
                self.canvas.create_line(*segment, fill="#ffcf64", tags="warp_grid")

        controls = self.grid * extent + origin
        for corner, handles in HANDLES.items():
            px, py = controls[corner]
            for handle in handles:
                hx, hy = controls[handle]
                visible, start, end = cv2.clipLine((0, 0, width, height),
                                                     (round(px), round(py)), (round(hx), round(hy)))
                if visible:
                    self.canvas.create_line(x + start[0], y + start[1], x + end[0], y + end[1],
                                            fill="#78dbd5", dash=(3, 2), tags="warp_grid")
                if 5 <= hx < width - 5 and 5 <= hy < height - 5:
                    self.canvas.create_oval(x + hx - 4, y + hy - 4, x + hx + 4, y + hy + 4,
                                            fill="#78dbd5", tags="warp_grid")
            if 5 <= px < width - 5 and 5 <= py < height - 5:
                self.canvas.create_rectangle(x + px - 4, y + py - 4, x + px + 4, y + py + 4,
                                             fill="#ffcf64", tags="warp_grid")

    def _toggle_grid(self):
        self.show_final_for_edit()
        self.keys.clear()
        self.canvas.focus_set()
        self._schedule()

    def _reset_grid(self):
        self.show_final_for_edit()
        self.grid = REGULAR.copy()
        self._schedule()

    def _paint(self, panels, cw, ch, size, guide, header_height):
        width, height = size
        count = len(panels)
        count_changed = len(self.canvas_items) != count
        while len(self.canvas_items) > count:
            text_id, image_id, _, _, frame_ids = self.canvas_items.pop()
            self.canvas.delete(text_id, image_id, *frame_ids)
        while len(self.canvas_items) < count:
            text_id = self.canvas.create_text(0, 0, anchor="w", fill=self.foreground)
            image_id = self.canvas.create_image(0, 0, anchor="nw")
            frame_ids = tuple(self.canvas.create_line(0, 0, 0, 0, width=2, state="hidden")
                              for _ in range(4))
            self.canvas_items.append((text_id, image_id, None, None, frame_ids))
        gap = 16
        left = (cw - count * width - (count - 1) * gap) // 2
        top = max(header_height, (ch - height) // 2)
        previous_bounds = self.panel_bounds
        self.panel_bounds = [(left + i * (width + gap), top, width, height) for i in range(count)]
        if self.view_mode.get() == "上下对比":
            left = (cw - width) // 2
            row_gap = max(30, header_height)
            top = max(header_height, (ch - count * height - (count - 1) * row_gap) // 2)
            self.panel_bounds = [(left, top + i * (height + row_gap), width, height) for i in range(count)]
        edges = guide_edges(guide, size)
        self.canvas.delete("panel_header")
        for i, ((title, image, covered), (text_id, image_id, preview, previous, frame_ids)) in enumerate(
            zip(panels, self.canvas_items, strict=True)
        ):
            if count_changed or self.panel_bounds != previous_bounds:
                x, top = self.panel_bounds[i][:2]
                self.canvas.coords(text_id, x, top - 17)
                self.canvas.coords(image_id, x, top)
            self.canvas.itemconfigure(text_id, text="" if self.embedded else title)
            x, top = self.panel_bounds[i][:2]
            if self.embedded:
                px = layout_pixels(self.canvas)
                header_top = top - header_height
                header_bottom = top - px(4)
                header_y = (header_top + header_bottom) / 2
                style = ttk.Style(self.canvas)
                self.canvas.create_rectangle(x, header_top, x + width, header_bottom,
                                             outline="", fill=style.lookup("TFrame", "background"), tags="panel_header")
                self.canvas.create_text(x + px(6), header_y, text=title, anchor="w",
                                        fill=self.foreground, tags="panel_header")
                if width > px(250):
                    source = self.reference_size if (count == 2 and i == 0) or self.single_reference and count == 1 else self.photo_size
                    self.canvas.create_text(x + width - px(6), header_y, anchor="e",
                                            text=f"{source[0]} × {source[1]}",
                                            fill=style.lookup("Muted.TLabel", "foreground"), tags="panel_header")
            color = GUIDE_BLUE if covered else GUIDE_RED
            for line_id, edge in zip(frame_ids, edges, strict=True):
                if edge is None:
                    self.canvas.itemconfigure(line_id, state="hidden")
                else:
                    a, b, c, d = edge
                    self.canvas.coords(line_id, x + a, top + b, x + c, top + d)
                    self.canvas.itemconfigure(line_id, fill=color, state="normal")
            if preview is None or previous.size != size:
                preview = ImageTk.PhotoImage(image, master=self.canvas)
                self.canvas.itemconfigure(image_id, image=preview)
            elif image is not previous:
                preview.paste(image)
            self.canvas_items[i] = (text_id, image_id, preview, image, frame_ids)

    def _reset(self):
        if self.fixed_dock:
            self._record_history(self._snapshot())
        if self.embedded and self.people_tab:
            self.people.restore(None)
            self._schedule()
            return
        if self.embedded and self.color_tab:
            self.color_panel.settings = None
            self.color_panel.sync()
            self._schedule()
            return
        self.grid_enabled.set(False)
        self._reset_grid()
        if self.color_panel and not self.embedded:
            self.people.restore(None)
            self.color_panel.settings = None
            self.color_panel.sync()
        self.settings[self.active_mode] = {"values": dict(DEFAULTS), "shape": np.eye(3).tolist()}
        self._load_controls()

    def _reset_fit(self):
        self.show_final_for_edit()
        settings = self.fitted_values[self.active_mode]
        self.settings[self.active_mode] = {"values": self._rounded(settings["values"]), "shape": settings["shape"]}
        self._load_controls()

    def _save(self, *, close=True):
        if self.people and self.people.job:
            self.people.status("请等待人物处理完成后保存。")
            return False
        try:
            values = self._rounded({key: field.get() for key, field in self.fields.items()})
            adjustment_matrix(values, self.export_size, np.asarray(self.settings[self.active_mode]["shape"]))
        except ValueError as error:
            messagebox.showerror("调整参数无效", str(error), parent=self.window)
            return
        if self.people and self.people.pending_layer() is not None:
            self.people.stop_manual()
            self.people.update()
        self.settings[self.active_mode]["values"] = self.values = values
        self.settings[self.active_mode]["warp_controls"] = self.grid.tolist()
        self.settings[self.active_mode]["warp_enabled"] = self.grid_enabled.get()
        for settings in self.settings.values():
            self._store_effects(settings)
        self.result = self.settings
        if close:
            self._close()
        return True

    def _close(self):
        self.closed_by_editor = True
        self.view.pop("draft", None)
        self.window.destroy()

    def cache_draft(self):
        if not self.closed_by_editor:
            current = dict(self.settings[self.active_mode], values=dict(self.values))
            current["warp_controls"] = self.grid.tolist()
            current["warp_enabled"] = self.grid_enabled.get()
            self._store_effects(current)
            self.view["draft"] = {self.active_mode: current}

    def _destroy(self, event):
        if event.widget is not self.window:
            return
        self.view.update(layout=self.view_mode.get(), base=self.active_mode, zoom=self.zoom, pan=self.pan,
                         opacity=self.opacity.get(), show_reference=self.show_reference.get(),
                         single_reference=self.single_reference)
        self.cache_draft()
        self.spring.cancel()
        if self.pending is not None:
            self.window.after_cancel(self.pending)
        if self.settle_pending is not None:
            self.window.after_cancel(self.settle_pending)
