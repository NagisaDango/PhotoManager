"""Character layers for the embedded pilgrimage editor."""

import math
import tkinter as tk
from concurrent.futures import ThreadPoolExecutor
from copy import deepcopy
from functools import lru_cache
from tkinter import messagebox, simpledialog, ttk
from uuid import uuid4

import cv2
import numpy as np
from PIL import Image, ImageOps, ImageTk

from photomanager.ui.component_styles import SurfaceCanvas
from photomanager.ui.controls import RoundedAction, SegmentedSwitch, section_toggle
from photomanager.ui.dpi import layout_pixels
from photomanager.ui.dpi import layout_units as px
from photomanager.ui.drawn_controls import CanvasScale, CanvasScrollbar, RoundedEntry
from photomanager.ui.export_template_editor import (
    TemplateEditor,
    Tooltip,
)
from photomanager.ui.export_templates import LayerPreviewCache

from . import characters as art
from .adjustments import resize_matrix

_INFERENCE = ThreadPoolExecutor(1, thread_name_prefix="character-ai")
_RENDER = ThreadPoolExecutor(1, thread_name_prefix="character-preview")


def line(parent):
    row = ttk.Frame(parent)
    row.pack(fill="x", pady=px(2))
    return row


def button(parent, text, action, style="Ghost.TButton", side="left"):
    widget = RoundedAction(parent, text=text, command=action, style=style)
    widget.pack(side=side, padx=px(2))
    return widget


def check(parent, label, initial, change):
    value = tk.BooleanVar(parent, value=initial)
    ttk.Checkbutton(parent, text=label, variable=value, command=lambda: change(value.get())).pack(side="left")
    return value


class CharacterPanel:
    aspect_switch = TemplateEditor.aspect_switch
    canvas_color_picker = effect_color_preview = None
    gesture = job = poll = preview_job = preview_poll = rendered = None
    manual = False
    tool = "画笔"

    def __init__(self, editor, parent, image, saved):
        self.editor, self.window, self.image = editor, editor.window, image
        self.key = art.image_key(image)
        self.frame = ttk.Frame(parent)
        self.pixels = layout_pixels(parent)
        self.selected = set()
        self.brush_size, self.brush_hardness, self.mask_opacity = 40, 80, 35
        self.box = None
        self.brush_cursor_image = None
        self.wide = None
        self.layout_mode = None
        self.viewport_task = None
        self.property_sections = None
        self.collapsed = {"边缘调整"}
        self.collapsed_asset_sections = set()
        self.blank_mask_version = None
        self.cache = LayerPreviewCache()
        key = self.key
        self.assets = lru_cache(12)(lambda options: art.asset(image, key, options))

        def thumbnail(version, brush, size):
            mask = art.painted_mask(key, version, brush)
            bounds = mask.getbbox()
            if not bounds:
                return Image.new("RGBA", (size, size))
            thumb = image.crop(bounds)
            thumb.putalpha(mask.crop(bounds))
            return ImageOps.pad(thumb, (size, size), Image.Resampling.LANCZOS, color=(0, 0, 0, 0))

        self.thumbnail = lru_cache(64)(thumbnail)
        self.frame.bind("<Destroy>", self.close)
        self.body = ttk.Frame(self.frame)
        self.body.pack(fill="both", expand=True)
        self.tool_panel = ttk.Frame(self.body, padding=px(7), style="Design.Surface.TFrame")
        self.layer_view, self.layer_scroll, self.left = self.scrolling_panel(7)
        title = line(self.tool_panel)
        ttk.Label(title, text="抠像工具", style="Section.TLabel").pack(side="left")
        actions = line(self.tool_panel)
        self.mask_mode = SegmentedSwitch(
            actions, ("自动抠像", "手动抠像"), self.switch_mask_mode, width=190, compact=True,
        )
        self.mask_mode.pack(side="left")
        self.message = ttk.Label(self.tool_panel, style="Muted.TLabel", wraplength=px(210))
        self.tools = ttk.Frame(self.tool_panel)
        self.auto_tools = line(self.tool_panel)
        self.filters = line(self.auto_tools)
        self.auto = button(line(self.auto_tools), "识别", self.detect, "Primary.TButton")
        self.mask_row = line(self.tool_panel)
        self.show = check(self.mask_row, "显示蒙版", True, lambda _: editor._schedule())
        layer_header = ttk.Frame(self.layer_view, style="Design.Surface.TFrame", padding=px((7, 3)))
        layer_header.pack(side="top", fill="x", before=self.layer_scroll)
        ttk.Label(layer_header, text="图层管理", style="Section.TLabel").pack(side="left")
        self.layer_count = ttk.Label(layer_header, style="Muted.TLabel")
        self.layer_count.pack(side="right")
        self.layers = ttk.Frame(self.left)
        self.layers.pack(fill="both", expand=True)
        for area in (self.layer_view, self.layer_scroll, self.left, self.layers):
            area.bind("<Button-1>", self.deselect_all)
        toolbar = ttk.Frame(self.layer_view, style="Design.Surface.TFrame", padding=px((7, 3)))
        toolbar.pack(side="bottom", fill="x", before=self.layer_scroll)
        self.layer_fixed_rows = (layer_header, toolbar)
        self.buttons = []
        for icon, title, op in (
            ("up", "上移", "up"),
            ("down", "下移", "down"),
            ("copy", "复制", "copy"),
            ("delete", "删除", "delete"),
        ):
            widget = RoundedAction(
                toolbar, icon=icon, height=28, style="Danger.TButton" if icon == "delete" else "Icon.TButton",
                command=lambda op=op: self.action(op)
            )
            widget.pack(side="left", padx=px(2))
            self.buttons.append(widget)
            tip = Tooltip(widget)
            widget.bind("<Enter>", lambda _, t=tip, label=title: t.set(label), add=True)
        self.props_view, self.props_scroll, self.props = self.scrolling_panel(10)
        self.props_header = ttk.Frame(self.props_view, style="Design.Surface.TFrame", padding=px((10, 3)))
        self.props_header.pack(side="top", fill="x", before=self.props_scroll)
        self.props_scroll.bind("<Configure>", self.layout_property_sections, add=True)
        self.expanded_tool_height = 0
        self.manual_toolbar = None
        self.manual_tool_width = 322
        self.tool_panel.bind("<Configure>", self.measure_manual_tools, add=True)
        self.tool_separator = ttk.Separator(self.body, style="Design.TSeparator")
        self.splitter = SurfaceCanvas(self.body, highlightthickness=0, borderwidth=0)
        self.splitter_line = self.splitter.create_line(0, 0, 0, 0)
        self.splitter_grip = self.splitter.create_line(0, 0, 0, 0, capstyle="round")
        self.splitter_hovered = False
        self.splitter.bind("<Configure>", self.paint_splitter)
        self.splitter.bind("<<ThemeChanged>>", self.paint_splitter)
        self.splitter.bind("<Enter>", lambda _: self.highlight_splitter(True))
        self.splitter.bind("<Leave>", lambda _: self.highlight_splitter(False))
        self.splitter.bind("<ButtonPress-1>", self.start_panel_resize)
        self.splitter.bind("<B1-Motion>", self.resize_panels)
        self.layer_width = self.layer_height = None
        self.narrow = True
        self.frame.bind("<Configure>", self.layout_panels, add=True)
        self.body.bind("<Configure>", self.queue_viewport_resize, add=True)
        editor.canvas.bind("<Motion>", self.brush_cursor, add=True)
        editor.canvas.bind("<Leave>", lambda _: editor.canvas.delete("brush-outline"), add=True)
        self.restore(saved)
        self.layout_panels()

    def close(self, event):
        if event.widget is self.frame:
            for callback in (self.viewport_task, self.poll, self.preview_poll):
                if callback:
                    self.window.after_cancel(callback)
            for future in (self.job, self.preview_job):
                if future:
                    future.cancel()

    def restore(self, saved, keep_manual=False):
        if keep_manual and self.manual:
            self.cancel_pending()
            self.gesture = self.box = None
        else:
            self.stop_manual()
        self.state = (
            deepcopy(saved)
            if saved and saved.get("key") == self.key
            else {"key": self.key, "threshold": 50, "layers": []}
        )
        if not self.manual:
            self.state["layers"][:] = [item for item in self.state["layers"] if not item.get("pending")]
        for item in self.state["layers"]:
            item.pop("group", None)
        if not keep_manual:
            self.selected.clear()
        self.rendered = None
        for child in self.filters.winfo_children():
            child.destroy()
        self.number(self.filters, "识别阈值", self.state["threshold"], 0, 100, self.threshold, "%")
        self.update()

    def reflow(self, narrow):
        self.narrow = narrow
        self.layout_panels()

    def scrolling_panel(self, padding):
        host = ttk.Frame(self.body, style="Design.Surface.TFrame")
        color = ttk.Style(host).lookup("Design.Surface.TFrame", "background")
        canvas = tk.Canvas(host, width=1, height=1, highlightthickness=0, background=color)
        canvas.pack(side="top", fill="both", expand=True)
        bar = CanvasScrollbar(canvas, command=canvas.yview)
        bar.panel_scroller = canvas
        canvas.configure(yscrollcommand=lambda first, last: bar.set_auto(
            first, last, overlay=True, relx=1, rely=0, relheight=1, anchor="ne"
        ))
        content = ttk.Frame(canvas, padding=px(padding), style="Design.Surface.TFrame")
        item = canvas.create_window(0, 0, window=content, anchor="nw")

        def fit(_=None):
            width = max(1, canvas.winfo_width() - self.pixels(12))
            canvas.itemconfigure(item, width=width)
            height = max(canvas.winfo_height(), content.winfo_reqheight())
            canvas.configure(scrollregion=(0, 0, width, height))
            if height == canvas.winfo_height() and canvas.yview()[0]:
                canvas.yview_moveto(0)
            self.queue_viewport_resize()

        canvas.bind("<Configure>", fit)
        content.bind("<Configure>", fit)
        canvas.bind("<<ThemeChanged>>", lambda _: canvas.configure(
            background=ttk.Style(host).lookup("Design.Surface.TFrame", "background")
        ))
        host.panel_scroller = canvas
        return host, canvas, content

    def tools_minimum_width(self):
        if self.manual_toolbar is not None:
            required = self.manual_toolbar.winfo_reqwidth() + self.pixels(14)
            units = math.ceil(required * 100 / self.pixels(100))
            self.manual_tool_width = max(self.manual_tool_width, units)
        return self.pixels(self.manual_tool_width)

    def bottom_tools_width(self):
        return max(self.pixels(370), self.tools_minimum_width() + self.pixels(30))

    def layout_panels(self, _=None):
        width = self.frame.winfo_width()
        tools = self.tools_minimum_width() if self.narrow else self.bottom_tools_width()
        wide_minimum = tools + self.pixels(340 + 340 + 46)
        medium_minimum = max(self.pixels(700), tools + self.pixels(300 + 22))
        mode = "stacked"
        if width >= wide_minimum:
            mode = "wide"
        elif self.narrow and width >= medium_minimum:
            mode = "medium"
        if mode != self.layout_mode:
            self.layout_mode = mode
            self.wide = mode == "wide"
            inline_tools = mode != "stacked"
            self.tool_panel.grid(row=0, column=0, sticky="nsew", padx=px(3), pady=px(3))
            self.tool_separator.configure(orient="vertical" if inline_tools else "horizontal")
            self.tool_separator.grid(row=0 if inline_tools else 1, column=1 if inline_tools else 0,
                                     sticky="ns" if inline_tools else "ew", padx=px(3))
            self.layer_view.grid(row=0 if inline_tools else 2, column=2 if inline_tools else 0,
                                 sticky="nsew", padx=px((3, 8) if self.wide else 3))
            cursor = "sb_h_double_arrow" if self.wide else "sb_v_double_arrow"
            self.splitter.configure(cursor=cursor, width=self.pixels(11), height=self.pixels(11))
            self.splitter.grid(row={"wide": 0, "medium": 1, "stacked": 3}[mode],
                               column=3 if self.wide else 0, columnspan=3 if mode == "medium" else 1,
                               sticky="ns" if self.wide else "ew", padx=px(1))
            self.props_view.grid(row={"wide": 0, "medium": 2, "stacked": 4}[mode],
                                 column=4 if self.wide else 0, columnspan=3 if mode == "medium" else 1,
                                 sticky="nsew", padx=px((8, 3) if self.wide else 3))
        self.paint_splitter()
        self.apply_panel_sizes()
        self.layout_property_sections()

    def apply_panel_sizes(self):
        pixels = self.pixels
        if self.wide:
            tools = self.tools_minimum_width() if self.narrow else self.bottom_tools_width()
            available = max(pixels(340), self.body.winfo_width() - tools - pixels(386))
            layer_width = max(pixels(340), min(self.layer_width or pixels(400), available))
            columns, fill = (tools, pixels(7), layer_width, pixels(11), pixels(340)), 4
        elif self.layout_mode == "medium":
            columns, fill = (self.tools_minimum_width(), pixels(7), pixels(300), 0, 0), 2
        else:
            columns, fill = (self.tools_minimum_width(), 0, 0, 0, 0), 0
        for column, minimum in enumerate(columns):
            self.body.columnconfigure(column, minsize=minimum, weight=int(column == fill))
        self.queue_viewport_resize()

    def queue_viewport_resize(self, _=None):
        if self.viewport_task is None:
            self.viewport_task = self.frame.after_idle(self.resize_viewports)

    def pane_heights(self):
        fixed = (sum(row.winfo_reqheight() for row in self.layer_fixed_rows),
                 self.props_header.winfo_reqheight())
        content = (self.left.winfo_reqheight(), self.props.winfo_reqheight())
        preferred = tuple(header + height for header, height in zip(fixed, content))
        minimum = tuple(header + min(height, self.pixels(132)) for header, height in zip(fixed, content))
        if self.layout_mode == "medium":
            tools = self.tool_panel.winfo_reqheight() + 2 * self.frame.winfo_pixels(px(3))
            minimum = max(minimum[0], tools), minimum[1]
            preferred = max(preferred[0], tools), preferred[1]
        return fixed, minimum, preferred

    def tools_row_height(self):
        if self.layout_mode != "stacked":
            return 0
        return (self.tool_panel.winfo_reqheight() + 2 * self.frame.winfo_pixels(px(3))
                + self.tool_separator.winfo_reqheight())

    def resize_viewports(self, _=None):
        self.viewport_task = None
        if not self.frame.winfo_ismapped():
            return
        fixed, minimum, preferred = self.pane_heights()
        available = self.body.winfo_height()
        if self.wide:
            heights = (available, available)
        else:
            available = max(2, available - self.tools_row_height() - self.splitter.winfo_reqheight())
            # Fit full content when possible. In a constrained viewport both panes can
            # scroll independently and the resize handle still has a useful travel range.
            fits = self.layer_height is not None and sum(preferred) <= available
            limits = preferred if fits else minimum
            if sum(limits) > available:
                limits = tuple(available * height // sum(limits) for height in limits)
            target = available // 2 if self.layer_height is None else self.layer_height
            layers = min(available - limits[1], max(limits[0], target))
            heights = layers, available - layers
        for canvas, height, header in zip((self.layer_scroll, self.props_scroll), heights, fixed):
            height = max(1, height - header)
            if int(canvas.cget("height")) != height:
                canvas.configure(height=height)

    def layout_property_sections(self, _=None):
        if self.property_sections is None:
            return
        panels, edge = self.property_sections
        width = self.props_scroll.winfo_width()
        # Measure the properties viewport independently of the sidebar breakpoint.
        side_by_side = self.narrow and width >= self.pixels(670)
        if side_by_side == self.properties_side_by_side:
            return
        self.properties_side_by_side = side_by_side
        for index, panel in enumerate(panels):
            panel.grid(row=0 if side_by_side else index, column=index if side_by_side else 0,
                       sticky="new", padx=px(4) if side_by_side else 0)
        self.props.columnconfigure(0, weight=1, uniform="property" if side_by_side else "")
        self.props.columnconfigure(1, weight=int(side_by_side), uniform="property" if side_by_side else "")
        edge.grid(row=1 if side_by_side else 2, column=0, columnspan=2 if side_by_side else 1, sticky="ew")

    def measure_manual_tools(self, _=None):
        if self.manual and self.tool != "矩形框选":
            height = self.tool_panel.winfo_reqheight()
            if height > self.expanded_tool_height:
                self.expanded_tool_height = height
                self.editor.dock.fit_panel()

    def bottom_minimum(self):
        _, minimum, _ = self.pane_heights()
        if self.wide:
            height = max(*minimum, self.tool_panel.winfo_reqheight() + 2*self.frame.winfo_pixels(px(3)))
        else:
            height = sum(minimum) + self.tools_row_height() + self.splitter.winfo_reqheight()
        return max(self.pixels(225), height + self.pixels(8), self.expanded_tool_height + self.pixels(12))

    def highlight_splitter(self, hovered):
        self.splitter_hovered = hovered
        self.paint_splitter()

    def paint_splitter(self, _=None):
        canvas = self.splitter
        canvas.sync_parent_surface()
        width, height = canvas.winfo_width(), canvas.winfo_height()
        span = height if self.wide else width
        center = width / 2 if self.wide else height / 2
        grip_half = min(self.pixels(13), span / 2)
        if self.wide:
            canvas.coords(self.splitter_line, center, 0, center, span)
            canvas.coords(self.splitter_grip, center, span/2-grip_half, center, span/2+grip_half)
        else:
            canvas.coords(self.splitter_line, 0, center, span, center)
            canvas.coords(self.splitter_grip, span/2-grip_half, center, span/2+grip_half, center)
        colors = canvas._root().component_styles.palette
        canvas.itemconfigure(self.splitter_line, width=self.pixels(2), fill=colors["Border"])
        accent = "Accent" if self.splitter_hovered else "TextSecondary"
        canvas.itemconfigure(self.splitter_grip, width=self.pixels(4), fill=colors[accent])

    def start_panel_resize(self, event):
        self.panel_drag = ((event.x_root, self.layer_view.winfo_width()) if self.wide
                           else (event.y_root, self.layer_view.winfo_height()))

    def resize_panels(self, event):
        start, size = self.panel_drag
        if self.wide:
            self.layer_width = size + event.x_root - start
        else:
            self.layer_height = size + event.y_root - start
        self.apply_panel_sizes()

    def brush_cursor(self, event):
        canvas = self.editor.canvas
        canvas.delete("brush-outline")
        if not (self.manual and self.editor.people_tab and self.tool != "矩形框选"
                and not self.editor.before and hasattr(self, "matrix")):
            return
        panel = self.editor._panel_at(event)
        if panel is None or not self.reference_panel(panel):
            return
        x, y = self.point(event, panel)
        if not (0 <= x < self.image.width and 0 <= y < self.image.height):
            return
        radius = max(2, self.brush_size * self.matrix[0, 0] / 2)
        stamp_radius = min(240, round(radius))
        color = (84, 219, 162) if self.tool == "画笔" else (255, 100, 100)
        key = (stamp_radius, self.brush_hardness, color)
        if self.brush_cursor_image is None or self.brush_cursor_image[0] != key:
            sigma = stamp_radius * (1 - self.brush_hardness / 100) / 2
            extent = stamp_radius + math.ceil(3 * sigma) + 2
            mask = np.zeros((extent * 2 + 1,) * 2, np.uint8)
            cv2.circle(mask, (extent, extent), stamp_radius, 116, -1, cv2.LINE_AA)
            if sigma >= .35:
                mask = cv2.GaussianBlur(mask, (0, 0), sigma)
            stamp = Image.new("RGBA", mask.shape[::-1], color)
            stamp.putalpha(Image.fromarray(mask))
            self.brush_cursor_image = key, ImageTk.PhotoImage(stamp, master=canvas)
        canvas.create_image(event.x, event.y, image=self.brush_cursor_image[1], tags="brush-outline")
        box = (event.x - radius, event.y - radius, event.x + radius, event.y + radius)
        canvas.create_oval(*box, outline="#ffffff", dash=(2, 2), tags="brush-outline")

    def pending_layer(self):
        return next((item for item in self.state["layers"] if item.get("pending")), None)

    def remember(self):
        self.editor._record_history(self.editor._snapshot(), tab=2)

    def queue_canvas_paint(self):
        for item in self.targets():
            item["edited"] = True
        self.editor._schedule()

    def settle_preview(self):
        self.queue_canvas_paint()

    def items(self):
        return [i for i in self.state["layers"] if not i.get("pending") and art.included(i, self.state["threshold"])]

    def targets(self):
        return [i for i in self.items() if i["id"] in self.selected]

    def threshold(self, value):
        if value != self.state["threshold"]:
            self.state["threshold"] = value
            if self.items() and self.message.cget("text").startswith("未找到"):
                self.status("")
            self.update()

    def number(self, row, label, value, low, high, command, unit="", slider=True, digits=0, history=True):
        ttk.Label(row, text=label).pack(side="left", padx=px(3))
        text = tk.StringVar(row, value=f"{value:g}{unit}")
        var = tk.DoubleVar(row, value=value)

        def change(raw, commit=False):
            try:
                number = round(min(high, max(low, float(str(raw).strip().removesuffix(unit)))), digits)
            except ValueError:
                number = var.get()
            if commit and number == var.get():
                text.set(f"{number:g}{unit}")
                return
            if commit and history:
                self.remember()
            if not digits:
                number = int(number)
            text.set(f"{number:g}{unit}")
            var.set(number)
            command(number)

        if slider:
            scale = CanvasScale(row, from_=low, to=high, length=self.pixels(52), variable=var, command=change)
            # Break the scale -> callback -> scale cycle on the Tk thread.
            # Otherwise model loading can collect its Tk variables on a worker.
            scale.bind("<Destroy>", lambda _: setattr(scale, "command", None), add=True)
            scale.pack(side="left", fill="x", expand=True, padx=px(5))

            def start(event):
                if history:
                    self.remember()
                return scale.drag(event)

            scale.bind("<ButtonPress-1>", start)
        entry = RoundedEntry(row, width=6, textvariable=text, numeric=True)
        entry.pack(side="left")
        entry.bind_commit(lambda: change(text.get(), True) if entry.winfo_exists() else None)

    def status(self, text):
        self.message.configure(text=text)
        if text:
            self.message.pack(fill="x", before=self.mask_row)
        else:
            self.message.pack_forget()

    def submit(self, function, args, done):
        self.cancel_pending()
        self.status("处理中…")
        self.auto.state(["disabled"])
        self.job = _INFERENCE.submit(function, *args)

        def poll():
            if not self.job.done():
                self.poll = self.window.after(35, poll)
                return
            task, self.job, self.poll = self.job, None, None
            self.auto.state(["!disabled"])
            self.status("")
            try:
                result = task.result()
            except Exception as error:  # noqa: BLE001 - report worker failures on the UI thread
                self.update()
                self.status("处理失败 · " + str(error)[:200])
                return
            done(result)
            self.editor._set_before(False)
            self.update()

        self.poll = self.window.after(35, poll)

    def cancel_pending(self):
        if self.poll:
            self.window.after_cancel(self.poll)
            self.job.cancel()
            self.poll = self.job = None
            self.auto.state(["!disabled"])
            self.status("")

    def detect(self):
        if self.manual or self.job:
            return

        def install(records):
            if not records:
                self.status("未找到人物，可用手动抠像添加图层。")
                return
            layers = self.state["layers"]
            names = {item["name"] for item in layers}
            fresh = []
            number = 1
            for record in records:
                while f"图层 {number:02d}" in names:
                    number += 1
                fresh.append(art.layer(record, number))
                number += 1
            self.remember()
            layers.extend(reversed(fresh))
            if not any(art.included(item, self.state["threshold"]) for item in fresh):
                self.status("新识别的人物低于当前阈值，可降低阈值查看。")
            else:
                self.status("SAM 3" if "sam3" in records[0]["model"] else "Mask R-CNN · 手动修正使用 SAM 2.1")

        self.submit(art.detect, (self.image, self.key, True), install)

    def switch_mask_mode(self, manual):
        if self.job:
            return
        if manual:
            self.begin_manual()
        else:
            self.stop_manual()
            self.update()

    def begin_manual(self):
        if self.manual or self.job:
            return
        self.manual = True
        self.mask_mode.select(1)
        self.editor._set_before(False)
        self.auto_tools.pack_forget()
        self.tools.pack(fill="x", before=self.mask_row)
        toolbar = self.manual_toolbar = line(self.tools)
        toolbar.bind("<Configure>", self.layout_panels, add=True)
        self.box_tool = button(toolbar, "框选", lambda: self.set_tool("矩形框选"), "TButton")
        self.brush_switch = SegmentedSwitch(
            toolbar, ("画笔", "橡皮擦"), lambda index: self.set_tool("橡皮擦" if index else "画笔"),
            secondary=True, width=116, compact=True,
        )
        self.brush_switch.pack(side="left", padx=px(2))
        for glyph, title, callback, style in (
            ("新建", "新建图层", self.finish_manual, "Primary.TButton"),
            ("redo", "重做", lambda: self.editor._restore_history(True), "Icon.TButton"),
            ("undo", "撤销", self.editor._restore_history, "Icon.TButton"),
        ):
            if glyph == "新建":
                tool = self.manual_confirm = button(toolbar, glyph, callback, style, side="right")
            else:
                tool = RoundedAction(toolbar, icon=glyph, command=callback, style=style)
                tool.pack(side="right", padx=px(2))
            tip = Tooltip(tool)
            tool.bind("<Enter>", lambda _, t=tip, text=title, control=tool:
                      t.set(control.cget("text") if text == "新建图层" else text), add=True)
        self.number(line(self.tools), "蒙版显示透明度", self.mask_opacity, 0, 100,
                    self.set_mask_opacity, "%", history=False)
        self.brush_tools = ttk.Frame(self.tools)
        self.number(line(self.brush_tools), "画笔大小", self.brush_size, 2, 150,
                    lambda v: setattr(self, "brush_size", v), "px", history=False)
        self.number(line(self.brush_tools), "硬度", self.brush_hardness, 0, 100,
                    lambda v: setattr(self, "brush_hardness", v), "%", history=False)
        self.set_tool("画笔")
        self.frame.after_idle(self.editor.dock.fit_panel)
        if len(self.editor.panel_bounds) < 2:
            self.editor.view_mode.set("左右对比")
        self.update()

    def set_mask_opacity(self, value):
        self.mask_opacity = value
        self.editor._schedule()

    def set_tool(self, title):
        self.tool = title
        if title == "矩形框选":
            self.brush_tools.pack_forget()
        else:
            self.box = None
            self.brush_tools.pack(fill="x")
        self.box_tool.state(["selected" if title == "矩形框选" else "!selected"])
        if title == "矩形框选":
            self.brush_switch.select(-1)
            self.brush_switch.itemconfigure(self.brush_switch.active, state="hidden")
        else:
            self.brush_switch.select(int(title == "橡皮擦"))
            self.brush_switch.itemconfigure(self.brush_switch.active, state="normal")
        self.editor.canvas.delete("brush-outline")
        self.editor._schedule()

    def stop_manual(self):
        self.discard_manual_mask()
        if self.manual:
            self.editor.canvas.delete("人物框选")
        self.manual = False
        self.gesture = self.box = None
        self.tools.pack_forget()
        self.mask_mode.select(0)
        self.auto_tools.pack(fill="x", before=self.mask_row)
        self.editor.canvas.delete("brush-outline")
        self.manual_toolbar = None
        for widget in self.tools.winfo_children():
            widget.destroy()
        self.status("")

    def discard_manual_mask(self):
        self.cancel_pending()
        if hasattr(self, "state"):
            self.state["layers"][:] = [item for item in self.state["layers"] if not item.get("pending")]
        self.gesture = self.box = None

    def manual_source(self):
        targets = self.targets()
        return targets[0] if len(targets) == 1 and not targets[0]["locked"] else None

    def manual_working_layer(self):
        if pending := self.pending_layer():
            return pending
        if source := self.manual_source():
            return dict(deepcopy(source), id=uuid4().hex, pending=True, edit_target=source["id"])
        return None

    def finish_manual(self):
        if self.job:
            return
        pending = self.pending_layer()
        if pending is None:
            self.status("请先用框选或画笔创建蒙版。")
            return
        mask = art.painted_mask(self.key, pending["version"], art.brush_key(pending))
        if not mask.getbbox():
            self.status("当前蒙版为空，请先添加人物区域。")
            return
        self.remember()
        pending.pop("pending")
        target = pending.pop("edit_target", None)
        if target:
            layers = self.state["layers"]
            layers.remove(pending)
            index = next(i for i, layer in enumerate(layers) if layer["id"] == target)
            pending["id"] = target
            layers[index] = pending
            self.selected = {target}
        else:
            self.selected.clear()
        self.box = None
        self.status("")
        self.update()

    def box_segment(self, box, item):
        self.box = box
        self.editor._schedule()
        layers = self.state["layers"]
        target_id = item["id"] if item else uuid4().hex

        def apply(result):
            current = next((i for i in layers if i["id"] == target_id), None)
            self.remember()
            if current:
                self.replace_base(current, result)
            else:
                if item is None:
                    draft = art.layer(result, len(layers) + 1)
                    draft.update(id=target_id, pending=True)
                else:
                    draft = item
                    self.replace_base(draft, result)
                layers.append(draft)

        self.submit(art.correct, (self.image, self.key, [], box, item), apply)

    @staticmethod
    def replace_base(item, record):
        x, y, width, height, _ = record["origin"]
        bounds = x - width / 2, y - height / 2, x + width / 2, y + height / 2
        item["rect"] = art.projected(item, bounds, (0, 0))
        item.update(record, instance=item["instance"], edited=True)
        item.pop("matte", None)

    def new_brush_layer(self, point):
        if self.blank_mask_version is None:
            self.blank_mask_version = art.save_mask(self.key, Image.new("L", self.image.size))
        record = {
            "instance": uuid4().hex, "version": self.blank_mask_version,
            "model": "manual", "score": None, "prompts": [], "box": None,
            "origin": [*point, self.brush_size, self.brush_size, 0],
        }
        return dict(art.layer(record, len(self.state["layers"]) + 1), pending=True)

    def brush_stroke(self, points):
        return [self.tool == "画笔", self.brush_size, self.brush_hardness, points]

    def paint(self, item, points):
        self.remember()
        if item is None:
            item = self.new_brush_layer(points[0])
        if item is not self.pending_layer():
            self.state["layers"].append(item)
        item.setdefault("brush", []).append(self.brush_stroke(points))
        item["edited"] = True
        self.update()

    def deselect_all(self, _event=None):
        if self.selected:
            if self.manual:
                self.discard_manual_mask()
            self.selected.clear()
            self.update()
        return "break"

    def select(self, item, multiple=False):
        ids = {item["id"]}
        selection = self.selected ^ ids if multiple else ids
        if self.manual and selection != self.selected:
            self.discard_manual_mask()
        self.selected = selection
        self.update()

    def action(self, op):
        chosen = self.targets()
        if not chosen or (op not in ("visible", "locked") and any(i["locked"] for i in chosen)):
            return
        if op == "rename":
            name = simpledialog.askstring(
                "重命名", "人物名称", initialvalue=chosen[0]["name"], parent=self.window
            )
            if not name or not name.strip():
                return
        self.stop_manual()
        self.remember()
        layers = self.state["layers"]
        for item in chosen:
            item["edited"] = True
        others = [i for i in layers if i not in chosen]
        if op in ("visible", "locked"):
            value = not all(i[op] for i in chosen)
            for i in chosen:
                i[op] = value
        elif op == "rename":
            chosen[0]["name"] = name.strip()
        elif op == "copy":
            copies = deepcopy(chosen)
            for i in copies:
                i.update(id=uuid4().hex, name=i["name"] + " 副本")
            layers.extend(copies)
            self.selected = {i["id"] for i in copies}
        elif op == "delete":
            layers[:] = others
            self.selected.clear()
        elif op in ("top", "bottom"):
            layers[:] = others + chosen if op == "top" else chosen + others
        else:
            step = 1 if op == "up" else -1
            visible = self.items()
            for i in chosen[::-1] if step == 1 else chosen:
                pos = visible.index(i) + step
                if 0 <= pos < len(visible) and visible[pos] not in chosen:
                    a, b = layers.index(i), layers.index(visible[pos])
                    layers[a], layers[b] = layers[b], layers[a]
                    visible = self.items()
        self.update()

    def menu(self, event, item):
        if item["id"] not in self.selected:
            self.select(item)
        unlocked = not any(i["locked"] for i in self.targets())

        def option(icon, label, op, enabled=True):
            return icon, label, lambda: self.action(op), unlocked and enabled

        TemplateEditor.popup_layer_actions(
            self,
            event,
            [
                [option("✎", "重命名", "rename", len(self.selected) == 1), option("copy", "复制图层", "copy")],
                [
                    option("⤒", "置于顶层", "top"),
                    option("up", "上移一层", "up"),
                    option("down", "下移一层", "down"),
                    option("⤓", "置于底层", "bottom"),
                ],
                [option("delete", "删除图层", "delete")],
            ],
        )

    def layer_icon(self, row, item, key, icon, side):
        widget = RoundedAction(
            row, icon=icon, height=26, style="Icon.TButton", command=lambda: self.toggle(item, key)
        )
        widget.pack(side=side)

    def toggle(self, item, key):
        if item["id"] not in self.selected:
            self.select(item)
        self.action(key)

    def empty_state(self, parent, icon, title, hint):
        block = ttk.Frame(parent, style="Design.Surface.TFrame", padding=px((6, 14)))
        block.pack(fill="x", expand=True)
        block.bind("<Button-1>", self.deselect_all)
        for text in (icon, title, hint):
            label = ttk.Label(block, text=text, anchor="center", justify="center",
                              style="Muted.TLabel")
            label.pack(fill="x", pady=px(2))
            label.bind("<Button-1>", self.deselect_all)

    def update(self):
        items = self.items()
        self.selected.intersection_update(i["id"] for i in items)
        if self.manual:
            self.manual_confirm.configure(text="完成" if self.manual_source() else "新建")
            self.manual_confirm.state(["disabled" if self.selected and self.manual_source() is None else "!disabled"])
        for row in self.layers.winfo_children():
            row.destroy()
        self.layer_count.configure(text=f"{len(items)} 个图层")
        if not items:
            self.empty_state(self.layers, "▱", "暂无人物图层", "使用自动抠像或手动抠像添加人物")
        for item in reversed(items):
            self.layer_row(item)
        space = ttk.Frame(self.layers, height=self.pixels(22), style="Design.Surface.TFrame")
        space.pack(fill="both", expand=True)
        space.bind("<Button-1>", self.deselect_all)
        targets = self.targets()
        unlocked = targets and not any(i["locked"] for i in targets)
        for widget in self.buttons:
            widget.state(["!disabled" if unlocked else "disabled"])
        self.properties(targets if unlocked else [])
        self.editor._schedule()

    def layer_row(self, item):
        row = line(self.layers)
        self.layer_icon(row, item, "visible", "visible" if item["visible"] else "hidden", "left")
        preview = ttk.Label(row)
        preview.pack(side="left")
        try:
            thumb = self.thumbnail(item.get("matte") or item["version"], art.brush_key(item), self.pixels(29))
            preview.image = ImageTk.PhotoImage(thumb, master=row)
            preview.configure(image=preview.image)
        except (ValueError, OSError) as exc:
            self.status(str(exc))
        more = button(row, "⋯", None, side="right")
        more.bind("<ButtonRelease-1>", lambda e: self.menu(e, item))
        self.layer_icon(row, item, "locked", "locked" if item["locked"] else "unlocked", "right")
        label = RoundedAction(row, text=item["name"], width=1, style="TButton")
        label.pack(side="left", fill="x", expand=True)
        if item["id"] in self.selected:
            label.state(["selected"])
        for widget in (label, preview):
            widget.bind("<ButtonRelease-1>", lambda e: self.select(item, bool(e.state & 5)))
            widget.bind("<Button-3>", lambda e: self.menu(e, item))

    def section(self, name, parent=None):
        def toggle():
            self.collapsed.symmetric_difference_update({name})
            self.update()

        host = parent if parent is not None else self.props
        ttk.Separator(host, style="Design.TSeparator").pack(fill="x", pady=px(8))
        row = ttk.Frame(host, style="Design.Surface.TFrame")
        row.pack(fill="x", pady=px(3))
        ttk.Label(row, text=name, style="Design.Surface.Section.TLabel").pack(side="left", padx=px(3))
        section_toggle(row, name in self.collapsed, toggle).pack(side="right")
        return name not in self.collapsed

    def properties(self, targets):
        self.property_sections = None
        for child in self.props.winfo_children() + self.props_header.winfo_children():
            child.destroy()
        if not targets:
            ttk.Label(self.props_header, text="参数调整", style="Design.Surface.Section.TLabel").pack(side="left")
            if self.targets():
                self.empty_state(self.props, "▧", "图层已锁定", "解锁图层以调整属性")
            else:
                self.empty_state(self.props, "↖", "未选中图层", "选择人物图层以调整属性")
            return
        item = targets[0]
        transform = ttk.Frame(self.props, style="Design.Surface.TFrame")
        appearance = ttk.Frame(self.props, style="Design.Surface.TFrame")
        edge = ttk.Frame(self.props, style="Design.Surface.TFrame")
        self.property_sections = ((transform, appearance), edge)
        self.properties_side_by_side = None
        TemplateEditor.show_asset_properties(self, self.props, item, selection=targets, header=self.props_header,
                                             sections=(transform, appearance))
        self.layout_property_sections()

        def reset(keys):
            self.remember()
            for target in targets:
                for k in keys:
                    target.pop(k, None)
                if "rect" in keys:
                    target["rect"] = list(target["origin"])
            self.queue_canvas_paint()
            self.update()

        def change(key, value):
            for target in targets:
                target[key] = value
            self.queue_canvas_paint()

        def flag(key, value):
            self.remember()
            change(key, value)

        if self.section("边缘调整", edge):
            for key, label, low in (("expand", "收缩 / 扩张", -5), ("feather", "羽化", 0)):
                self.number(
                    line(edge),
                    label,
                    item.get(key, 0),
                    low,
                    5,
                    lambda value, k=key: change(k, value),
                    " px",
                    digits=int(key == "feather"),
                )
            row = line(edge)
            check(row, "边缘杂色去除", item.get("clean", False), lambda v: flag("clean", v))

            def matte(enable):
                if not enable:
                    reset(["matte"])
                    return

                def apply(results):
                    self.remember()
                    for target, version in zip(targets, results):
                        target.update(matte=version, edited=True)

                versions = [t["version"] for t in targets]
                self.submit(lambda: [art.refine(self.image, self.key, v) for v in versions], (), apply)

            check(row, "精细边缘优化", bool(item.get("matte")), matte)

    def show_properties(self):
        self.properties(self.targets())

    def edit_asset_name(self, _):
        self.action("rename")

    def reset_layer(self, _):
        self.remember()
        for item in self.targets():
            item["rect"] = list(item["origin"])
            for key in tuple(item):
                if key in ("aspect", "flip_x", "flip_y", "opacity", "asset_blur", "stroke", "shadow") or key.startswith(("stroke_", "shadow_")):
                    item.pop(key)
        self.queue_canvas_paint()
        self.update()

    show_asset_transform = TemplateEditor.show_asset_transform
    show_layer_appearance = TemplateEditor.show_layer_appearance

    def live_brush_item(self):
        if not self.gesture or self.gesture[0] != "brush":
            return None
        item, points = self.gesture[3:]
        preview = deepcopy(item)
        preview.setdefault("brush", []).append(self.brush_stroke([point[:] for point in points]))
        return preview

    def preview(self, reference, background, matrix):
        self.matrix = matrix
        state = deepcopy(self.state)
        live_brush = self.live_brush_item()
        if live_brush is not None:
            state["layers"] = [layer for layer in state["layers"] if layer["id"] != live_brush["id"]]
            state["layers"].append(live_brush)
        if self.effect_color_preview:
            layers, key, value = self.effect_color_preview
            for item in state["layers"]:
                if item["id"] in {i["id"] for i in layers}:
                    item[key] = value
        show = self.editor.people_tab and self.show.get()
        selected = self.selected.copy() if show else set()
        pending = live_brush or self.pending_layer()
        if pending and show:
            selected.add(pending["id"])
        if pending and pending.get("edit_target"):
            state["layers"] = [
                pending if i["id"] == pending["edit_target"] else i
                for i in state["layers"] if i["id"] != pending["id"]
            ]
        opacity = self.mask_opacity / 100
        signature = (background, reference, state, show, selected, opacity, matrix.tobytes(), live_brush is not None)
        if not self.items() and pending is None:
            return reference, background
        if self.rendered and self.rendered[0][0] is background and self.rendered[0] == signature:
            return self.rendered[1]
        if not self.preview_job:

            def render():
                source, ground, transform = reference, background, matrix
                if live_brush is not None and max(background.size) > 960:
                    factor = 960 / max(background.size)
                    size = tuple(max(1, round(n * factor)) for n in background.size)
                    source = reference.resize(size, Image.Resampling.BILINEAR)
                    ground = background.resize(size, Image.Resampling.BILINEAR)
                    transform = resize_matrix(background.size, size) @ matrix
                output = art.compose(ground, self.image, state, transform, self.cache, self.assets).convert("RGB")
                overlay = source
                if show:
                    pixels = np.array(source)
                    for item in state["layers"]:
                        if not art.included(item, state["threshold"]):
                            continue
                        mask = art.painted_mask(self.key, item.get("matte") or item["version"], art.brush_key(item))
                        warped = cv2.warpPerspective(np.asarray(mask), transform, source.size)
                        strength = opacity if item["id"] in selected else opacity * 0.4
                        alpha = warped[:, :, None].astype(np.float32) * (strength / 255)
                        pixels[:] = pixels * (1 - alpha) + np.array([54, 223, 146], np.float32) * alpha
                        if item["id"] in selected:
                            contours, _ = cv2.findContours(warped, cv2.RETR_LIST, cv2.CHAIN_APPROX_SIMPLE)
                            cv2.drawContours(pixels, contours, -1, (82, 255, 165), 2)
                    overlay = Image.fromarray(pixels)
                if ground.size != background.size:
                    overlay = overlay.resize(reference.size, Image.Resampling.BILINEAR)
                    output = output.resize(background.size, Image.Resampling.BILINEAR)
                return overlay, output

            self.preview_job = _RENDER.submit(render)

            def poll():
                if not self.preview_job.done():
                    self.preview_poll = self.window.after(16, poll)
                    return
                task, self.preview_job, self.preview_poll = self.preview_job, None, None
                try:
                    result = task.result()
                except Exception as error:  # noqa: BLE001 - report worker failures on the UI thread
                    self.status(str(error)[:150])
                    result = reference, background
                self.rendered = signature, result
                self.editor._schedule()

            self.preview_poll = self.window.after(16, poll)
        if self.rendered and self.rendered[0][0] is background and self.rendered[0][3] == show:
            return self.rendered[1]
        return reference, background

    def selection_rects(self):
        return [i["rect"] for i in self.targets() if i["visible"]]

    def bounds(self):
        rects = self.selection_rects()
        if not rects:
            return None
        (a, x, b), (c, y, d) = TemplateEditor.alignment_bounds(rects)
        return (x, y), [(a, c), (a, d), (b, c), (b, d), (x, c - self.pixels(18) / self.matrix[0, 0])]

    def screen(self, point, panel):
        return tuple((self.matrix @ (*point, 1))[:2] + np.array(panel[:2]))

    def point(self, event, panel):
        return tuple((np.linalg.inv(self.matrix) @ (event.x - panel[0], event.y - panel[1], 1))[:2].tolist())

    def guides(self):
        canvas = self.editor.canvas
        panels = self.editor.panel_bounds
        opts = {"tags": "人物"}
        if self.manual and len(panels) == 2 and self.show.get():
            if self.box:
                canvas.create_rectangle(
                    *self.screen(self.box[:2], panels[0]),
                    *self.screen(self.box[2:], panels[0]),
                    outline="#73e0ac",
                    width=2,
                    **opts,
                )
        bounds = self.bounds()
        if bounds and not self.reference_panel(panels[-1]):
            corners = [self.screen(p, panels[-1]) for p in bounds[1]]
            canvas.create_rectangle(*corners[0], *corners[3], outline="#80d5ae", **opts)
            for x, y in corners:
                canvas.create_oval(x - 4, y - 4, x + 4, y + 4, fill="white", outline="#56b993", **opts)

    def reference_panel(self, panel):
        if len(self.editor.panel_bounds) == 2:
            return panel == self.editor.panel_bounds[0]
        return self.editor.view_mode.get() == "单图" and self.editor.single_reference

    def press(self, event):
        panel = self.editor._panel_at(event)
        if not panel:
            return self.deselect_all()
        if not hasattr(self, "matrix"):
            return
        self.editor.show_final_for_edit()
        x, y = self.point(event, panel)
        if self.reference_panel(panel):
            if self.manual and not self.job and 0 <= x < self.image.width and 0 <= y < self.image.height:
                if self.selected and self.manual_source() is None:
                    return
                item = self.manual_working_layer()
                if self.tool == "矩形框选":
                    self.gesture = ("box", panel, (x, y), item)
                elif item is not None or self.tool == "画笔":
                    item = item or self.new_brush_layer((x, y))
                    self.gesture = ("brush", panel, (x, y), item, [[x, y]])
                    self.editor._schedule()
            return
        bounds = self.bounds()
        kind = "move"
        if bounds:
            for index, point in enumerate(bounds[1]):
                if math.dist(self.screen(point, panel), (event.x, event.y)) < self.pixels(9):
                    kind = "rotate" if index == 4 else "scale"
                    break
        if kind == "move":
            for item in reversed(self.items()):
                if not item["visible"]:
                    continue
                cx, cy, w, h, angle = item["rect"]
                rad = math.radians(angle)
                u = ((x - cx) * math.cos(rad) + (y - cy) * math.sin(rad)) / w
                v = ((y - cy) * math.cos(rad) - (x - cx) * math.sin(rad)) / h
                ox, oy, ow, oh, _ = item["origin"]
                a = int(ox + u * ow * (-1 if item.get("flip_x") else 1))
                b = int(oy + v * oh * (-1 if item.get("flip_y") else 1))
                mask = art.painted_mask(self.key, item.get("matte") or item["version"], art.brush_key(item))
                if 0 <= a < mask.width and 0 <= b < mask.height and mask.getpixel((a, b)):
                    if event.state & 5 or item["id"] not in self.selected:
                        self.select(item, bool(event.state & 5))
                    break
            else:
                return self.deselect_all()
        bounds = self.bounds()
        if bounds and not any(i["locked"] for i in self.targets()):
            self.editor._start_history()
            self.gesture = (kind, panel, (x, y), bounds[0], deepcopy(self.selection_rects()))

    multi_selection = False

    def transform_origin(self, index):
        return self.image.size[index] / 2 if index in (0, 1) else 0

    def rects(self, layer):
        return [layer["rect"]]

    modify = TemplateEditor.modify
    bind_transform_scrub = TemplateEditor.bind_transform_scrub

    def apply_transform_value(self, layer, index, value, *, record=True):
        value += self.transform_origin(index)
        old = layer["rect"][index]
        if value == old or (index in (2, 3) and value <= 0):
            return
        if record:
            self.remember()
        for item in self.targets():
            rect = item["rect"]
            if index in (2, 3):
                factor = value / old
                rect[index] *= factor
                if item.get("aspect", True):
                    rect[5-index] *= factor
            else:
                rect[index] += value - old
        self.sync_transform_fields()
        self.queue_canvas_paint()

    def flag(self, layer, key, default=False):
        self.remember()
        value = not layer.get(key, default)
        for item in self.targets():
            item[key] = value
        self.queue_canvas_paint()
        self.update()

    def center_layer(self, _):
        bounds = self.bounds()
        if bounds:
            self.remember()
            center, _ = bounds
            for item in self.targets():
                for index in (0, 1):
                    item["rect"][index] += self.transform_origin(index) - center[index]
            self.queue_canvas_paint()
            self.update()

    def sync_transform_fields(self):
        if self.gesture is not None:
            return
        targets = self.targets()
        if not targets:
            return
        for index, field in enumerate(getattr(self, "transform_fields", ())):
            if field is not None and field.winfo_exists():
                field.delete(0, "end")
                field.insert(0, f"{targets[0]['rect'][index] - self.transform_origin(index):.1f}")

    def drag(self, event):
        if not self.gesture:
            return
        kind, panel, (x, y), *params = self.gesture
        a, b = self.point(event, panel)
        if kind == "brush":
            _, points = params
            if math.dist(points[-1], (a, b)) >= 1:
                self.brush_cursor(event)
                points.append([a, b])
                if not self.preview_job:
                    self.editor._schedule()
            return
        if kind == "box":
            canvas = self.editor.canvas
            canvas.delete("人物框选")
            canvas.create_rectangle(
                *self.screen((x, y), panel), event.x, event.y, outline="#80d5ae", tags="人物框选"
            )
            return
        center, original = params
        scale = angle = 0
        shift = (0, 0)
        if kind == "move":
            shift = (a - x, b - y)
        if kind == "scale":
            scale = min(4, max(0.01, math.dist(center, (a, b)) / max(0.01, math.dist(center, (x, y)))))
        if kind == "rotate":
            cx, cy = center
            angle = math.atan2(b - cy, a - cx) - math.atan2(y - cy, x - cx)
        TemplateEditor.transform_selection(self, original, center, scale or 1, angle, shift=shift)

    def release(self, event):
        if not self.gesture:
            return
        kind, panel, (x, y), *params = self.gesture
        self.gesture = None
        if kind == "brush":
            self.editor.canvas.delete("人物框选")
            self.paint(*params)
        elif kind == "box":
            self.editor.canvas.delete("人物框选")
            a, b = self.point(event, panel)
            a, b = min(self.image.width, max(0, a)), min(self.image.height, max(0, b))
            if abs(x - a) > 2 and abs(y - b) > 2:
                self.box_segment([min(x, a), min(y, b), max(x, a), max(y, b)], params[0])
        else:
            self.editor._finish_history()
            self.update()
