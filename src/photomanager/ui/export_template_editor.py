"""Import and edit static export templates."""
from concurrent.futures import ThreadPoolExecutor
from copy import deepcopy
from pathlib import Path
from functools import lru_cache
import math
import re
import tkinter as tk
from photomanager.ui.popup import PopupWindow, drag_inline_popup, place_inline_popup
from tkinter import filedialog, messagebox, ttk

from PIL import Image, ImageTk

from . import export_templates as model
from .component_styles import canvas_colors
from .controls import RoundedAction, SegmentedSwitch, round_box
from .color_picker import ColorPicker, HEX_COLOR
from .dpi import layout_pixels, layout_units, window_size
from .drawn_controls import CanvasScale, CanvasScrollbar, RoundedEntry, bind_numeric_scrub
from .pilgrimage_cards import Tooltip
from ..registration.interaction import SpringBack, bounded_pan


@lru_cache(maxsize=4)
def read_import(path, revision):
    with Image.open(path) as source:
        if source.format != "PNG":
            raise ValueError("请选择带透明窗口的 PNG。")
        rgba = source.convert("RGBA")
    return rgba.size, model.recognize(rgba)


def edit_template(parent, photos, saved, *, importing=False, template=None, optimizations=None):
    return TemplateEditor(parent, photos, saved, importing, template, optimizations)


def draw_layer_icon(canvas, icon, x, y, color, *, tag="layer-icon"):
    unit = layout_pixels(canvas)(18)/18
    def coords(points):
        return [value for a, b in points for value in (x+(a-9)*unit, y+(b-9)*unit)]

    def line(*points, smooth=False):
        canvas.create_line(*coords(points), fill=color, width=1.45*unit, capstyle="round",
                           joinstyle="round", smooth=smooth, tags=tag)

    def oval(a, b, c, d):
        canvas.create_oval(*coords(((a,b),(c,d))), outline=color, width=1.45*unit, tags=tag)

    if icon in ("visible", "hidden"):
        line((1,9),(4,4),(9,3),(14,4),(17,9),(14,14),(9,15),(4,14),(1,9), smooth=True)
        oval(6.5,6.5,11.5,11.5)
        if icon == "hidden":
            line((2,2),(16,16))
    elif icon in ("locked", "unlocked"):
        line((4,8),(14,8),(14,16),(4,16),(4,8))
        end = 12 if icon == "locked" else 15
        line((6,8),(6,4),(8,2),(end-1,2),(end,4),(end,6), smooth=True)
        if icon == "locked":
            line((9,11),(9,13))
    elif icon == "replace":
        line((4,6),(15,6))
        line((7,3),(4,6),(7,9))
        line((3,12),(14,12))
        line((11,9),(14,12),(11,15))
    elif icon in ("up", "down"):
        tip, base = (4,14) if icon == "up" else (14,4)
        line((9,base),(9,tip))
        line((5,9),(9,tip),(13,9))
    elif icon == "group":
        for a,b in ((5,7),(13,7),(9,12)):
            oval(a-2,b-2,a+2,b+2)
        line((2,14),(2,11),(5,10))
        line((16,14),(16,11),(13,10))
    elif icon == "copy":
        line((6,5),(6,3),(15,3),(15,12),(13,12))
        line((3,6),(12,6),(12,15),(3,15),(3,6))
    elif icon == "delete":
        line((3,5),(15,5))
        line((7,5),(7,3),(11,3),(11,5))
        line((5,5),(6,15),(12,15),(13,5))
        for a in (8,10):
            line((a,8),(a,12))


def ask_template_copy_name(parent, initial):
    previous_focus = parent.focus_get()
    previous_grab = parent.grab_current()
    dialog = ttk.Frame(parent, padding=1, style="Viewport.TFrame")
    width, height = window_size(parent, 400, 180)
    surface = ttk.Frame(dialog, style="Notice.TFrame")
    surface.pack(fill="both", expand=True)
    header = ttk.Frame(surface, padding=layout_units((14, 5)), style="Notice.TFrame")
    header.pack(fill="x")
    caption = ttk.Label(header, text="另存模板", style="Notice.TLabel")
    caption.pack(side="left")
    drag_inline_popup(dialog, header, caption)
    RoundedAction(header, text="×", command=dialog.destroy, style="Ghost.TButton", height=24).pack(side="right")
    ttk.Separator(surface, style="Design.TSeparator").pack(fill="x")
    value = tk.StringVar(dialog, initial)
    result = None

    def confirm(_=None):
        nonlocal result
        name = value.get().strip()
        if name:
            result = name
            dialog.destroy()
        return "break"

    footer = ttk.Frame(surface, padding=layout_units((14, 6)), style="Notice.TFrame")
    footer.pack(side="bottom", fill="x")
    submit = RoundedAction(footer, text="确定", command=confirm, style="Primary.TButton", min_width=66)
    submit.pack(side="right")
    RoundedAction(footer, text="取消", command=dialog.destroy, min_width=66).pack(side="right", padx=layout_units(6))
    ttk.Separator(surface, style="Design.TSeparator").pack(side="bottom", fill="x")
    body = ttk.Frame(surface, padding=layout_units((14, 6)), style="Notice.TFrame")
    body.pack(fill="both", expand=True)
    ttk.Label(body, text="模板名称", style="Notice.TLabel").pack(anchor="w")
    entry = RoundedEntry(body, textvariable=value)
    entry.pack(fill="x", pady=layout_units((3, 0)))
    value.trace_add("write", lambda *_: submit.state(["!disabled" if value.get().strip() else "disabled"]))
    entry.bind("<Return>", confirm)
    entry.bind("<Escape>", lambda _: dialog.destroy())
    place_inline_popup(dialog, width, height)
    dialog.update_idletasks()
    dialog.grab_set()
    entry.editor.focus_set()
    entry.editor.selection_range(0, "end")
    parent.wait_window(dialog)
    if previous_grab is not None and previous_grab.winfo_exists():
        previous_grab.grab_set()
    if previous_focus is not None and previous_focus.winfo_exists():
        previous_focus.focus_set()
    return result


class TemplateEditor:
    def __init__(self, parent, photos, saved, importing, template, optimizations=None):
        self.embedded = parent.winfo_toplevel() is not parent
        if self.embedded:
            window = ttk.Frame(parent)
            window.pack(fill="both", expand=True)
        else:
            window = PopupWindow(parent)
        self.window = window
        self.editing_import = importing and template is not None
        self.import_title = "编辑导入模板" if self.editing_import else "导入现成模板"
        if not self.embedded:
            window.title(self.import_title if importing else "自由创建模板")
            window.transient(parent)
            w, h = window_size(window, 1120, 730)
            window.geometry(f"{min(w, window.winfo_screenwidth()-40)}x{min(h, window.winfo_screenheight()-90)}")
        self.photos, self.saved, self.importing = photos, saved, importing
        self.item = deepcopy(template) if template else model.default_template()
        self.errors, self.boxes, self.background = "", [], None
        if self.editing_import:
            self.background = Path(self.item["layers"][0]["path"])
            for x, y, width, height, angle, _ in model.photo_layer(self.item)["windows"]:
                theta = math.radians(angle)
                c, s = math.cos(theta), math.sin(theta)
                corners = ((-width/2, -height/2), (width/2, -height/2),
                           (width/2, height/2), (-width/2, height/2))
                self.boxes.append([(x + u*c-v*s, y + u*s+v*c) for u, v in corners])
        self.history, self.redo, self.drag = [], [], None
        self.selected, self.role = 0, 0
        self.multi_selection = set()
        self.multi_transform_independent = False
        self.group_preview = self.group_preview_transform = None
        self.selection_anchor = 0
        self.space_down = False
        self.canvas_settings = False
        self.collapsed_asset_sections = set()
        self.collapsed_photo_sections = set()
        self.canvas_aspect = tk.BooleanVar(window)
        self.canvas_solid = self.item["color"] if self.item["color"] != "#00000000" else "#000000"
        self.canvas_color_picker = None
        self.effect_color_preview = None
        self.resize_mode = tk.StringVar(window, "自适应缩放图层")
        self.handles = []
        self.snap_guides = {}
        self.snap_offset = (0, 0)
        self.transform = self.resize_drag = None
        self.zoom, self.offset = 1., (0, 0)
        self.preview_cache_key = self.preview_cache = self.zoom_task = None
        self.preview_interactive = False
        self.optimizations = dict.fromkeys((key for key, _ in model.PREVIEW_OPTIMIZATIONS), True)
        self.optimizations.update(optimizations or {})
        self.layer_preview_cache = model.LayerPreviewCache() if self.optimizations["preview_layer_cache"] else None
        self.shadow_cache = model.ShadowMaskCache() if self.optimizations["preview_shadow_mask"] else None
        self.layer_stack_preview = model.LayerStackPreview()
        self.draft_stack = model.LayerStackPreview()
        self.warm_active = self.warm_poll = self.warm_target = None
        self.drag_properties_pending = False
        self.render_pool = None
        self.render_active = self.render_pending = self.render_poll = None
        self.display_key = None
        window.bind("<Destroy>", self.close_render_queue, add=True)
        self.layer_thumbnail_cache = {}
        self.name = tk.StringVar(window, self.item["name"])
        self.guides = tk.BooleanVar(window)
        self.snap = tk.BooleanVar(window, value=True)
        self.status = tk.StringVar(window)
        self.body = ttk.Frame(window, padding=layout_units(10))
        self.body.pack(fill="both", expand=True)
        self.build()
        if self.embedded:
            window.update_idletasks()
            window.grab_set()
            self.canvas.focus_set()
        if importing and not self.editing_import and not self.embedded:
            self.pick_background()

    def button(self, parent, title, command, *, side="left", primary=False):
        button = RoundedAction(parent, text=title, command=command,
                               style="Accent.TButton" if primary else "TButton")
        button.pack(side=side, padx=layout_units(3))
        return button

    def build(self):
        for child in self.body.winfo_children():
            child.destroy()
        bar_style = "Notice.TFrame" if self.importing else "TFrame"
        top = ttk.Frame(self.body, style=bar_style, padding=layout_units((8, 6)) if self.importing else 0)
        top.pack(fill="x", pady=layout_units((1, 0)) if self.importing else 0)
        RoundedEntry(top, textvariable=self.name, width=22).pack(side="left", padx=layout_units(4))
        if self.importing:
            if not self.editing_import:
                self.button(top, "选择背景 PNG", self.pick_background)
            ttk.Checkbutton(top, text="显示识别框", variable=self.guides, command=self.paint).pack(side="left")
        else:
            self.button(top, "+ 导入素材", self.add_images)
            self.canvas_settings_button = self.button(top, "⚙ 画布设置", self.toggle_canvas_settings)
            ttk.Separator(top, orient="vertical").pack(side="left", fill="y", padx=layout_units(5))
            self.button(top, "↶", lambda: self.restore(self.history, self.redo))
            self.button(top, "↻", lambda: self.restore(self.redo, self.history))
            for text, var in (("辅助线", self.guides), ("吸附", self.snap)):
                ttk.Checkbutton(top, text=text, variable=var, command=self.paint).pack(side="left")
        self.zoom_label = ttk.Label(top, width=6, anchor="center",
                                   style="Notice.TLabel" if self.importing else "TLabel")
        self.button(top, "+", lambda: self.set_zoom(1.15), side="right")
        self.zoom_label.pack(side="right")
        self.button(top, "−", lambda: self.set_zoom(1/1.15), side="right")
        self.button(top, "适应窗口", self.fit, side="right")
        footer = ttk.Frame(self.body, style=bar_style, padding=layout_units((8, 6)) if self.importing else 0)
        footer.pack(side="bottom", fill="x")
        ttk.Label(footer, textvariable=self.status,
                  style="Notice.TLabel" if self.importing else "TLabel").pack(side="left")
        self.button(footer, "取消", self.window.destroy, side="right")
        self.submit = self.button(footer, "保存模板", self.save, primary=True, side="right")
        self.save_copy = self.button(footer, "另存模板", lambda: self.save(copy=True), side="right")
        if self.importing and not self.editing_import:
            self.button(footer, "在自由编辑器中打开", self.to_free, side="right")
        editor = tk.PanedWindow(self.body, orient="horizontal", borderwidth=0, sashrelief="flat",
                                sashwidth=layout_units(6),
                                background=ttk.Style(self.body).lookup("TFrame", "background"))
        editor.pack(fill="both", expand=True, pady=layout_units(6))
        sidebar_min = 300
        if not self.importing:
            left = ttk.Frame(editor, style="Notice.TFrame")
            editor.add(left, minsize=layout_pixels(editor)(sidebar_min), stretch="never")
            heading = ttk.Frame(left, style="Notice.TFrame")
            heading.pack(fill="x")
            ttk.Label(heading, text="图层", style="Notice.TLabel").pack(side="left", padx=layout_units(8))
            self.button(heading, "+", self.add_images, side="right")
            layer_actions = ttk.Frame(left, style="Notice.TFrame")
            layer_actions.pack(side="bottom", fill="x")
            ttk.Separator(layer_actions).grid(row=0, column=0, columnspan=5, sticky="ew", pady=layout_units((4, 2)))
            self.layer_buttons = {}
            for column, (icon, label, command) in enumerate((
                ("replace", "替换素材", self.replace_selected_image),
                ("up", "上移", lambda: self.reorder(-1)), ("down", "下移", lambda: self.reorder(1)),
                ("copy", "复制", self.copy_selected_image), ("delete", "删除", self.delete_selected_image),
            )):
                layer_actions.columnconfigure(column, weight=1, uniform="layer-actions")
                button = RoundedAction(layer_actions, width=1, height=28, command=command,
                                       style="Ghost.TButton")
                button.grid(row=1, column=column, sticky="ew")
                tip = Tooltip(button)
                button.bind("<Enter>", lambda _, t=tip, text=label: t.set(text), add=True)
                for event in ("<Configure>", "<<ThemeChanged>>", "<<LayoutDpiChanged>>"):
                    button.bind(event, lambda _, b=button, key=icon: self.paint_layer_button(b, key), add=True)
                self.layer_buttons[label] = button, icon
            self.layers = tk.Canvas(left, width=layout_units(sidebar_min), highlightthickness=0, yscrollincrement=1)
            scroll = CanvasScrollbar(left, command=self.layers.yview)
            self.layers.pack(side="left", fill="both", expand=True)
            self.layers.configure(yscrollcommand=lambda first, last, bar=scroll: bar.set_auto(
                first, last, side="right", fill="y", before=self.layers))
            self.layers.bind("<Configure>", lambda _: self.draw_layers())
            self.layers.bind("<<ThemeChanged>>", lambda _: self.draw_layers())
            self.layers.bind("<ButtonPress-1>", self.select)
            self.layers.bind("<ButtonRelease-1>", self.reorder_drag)
            self.layers.bind("<Button-3>", self.open_layer_menu)
            self.bind_sidebar_scroll(self.layers)
        self.canvas = tk.Canvas(editor, highlightthickness=0)
        editor.add(self.canvas, minsize=layout_pixels(editor)(180), stretch="always")
        self.canvas.bind("<Configure>", lambda _: self.paint())
        self.canvas.bind("<MouseWheel>", self.zoom_canvas)
        self.pan_spring = SpringBack(self.canvas)
        self.pan_drag = None
        for mouse in ((2, 1) if self.importing else (2,)):
            self.canvas.bind(f"<ButtonPress-{mouse}>", self.start_pan)
            self.canvas.bind(f"<B{mouse}-Motion>", self.move_pan)
            self.canvas.bind(f"<ButtonRelease-{mouse}>", self.finish_pan)
        if not self.importing:
            self.canvas.bind("<ButtonPress-1>", self.start_drag)
            self.canvas.bind("<B1-Motion>", self.move_drag)
            self.canvas.bind("<ButtonRelease-1>", self.finish_drag)
            self.canvas.bind("<KeyPress-space>", lambda _: setattr(self, "space_down", True))
            self.canvas.bind("<KeyRelease-space>", lambda _: setattr(self, "space_down", False))
            self.canvas.bind("<FocusOut>", lambda _: setattr(self, "space_down", False))
            self.canvas.bind("<ButtonPress-3>", self.start_transform)
            self.canvas.bind("<B3-Motion>", self.transform_drag)
            self.canvas.bind("<ButtonRelease-3>", self.finish_transform)
            keyboard = self.canvas if self.embedded else self.window
            keyboard.bind("<Control-z>", lambda _: self.restore(self.history, self.redo))
            keyboard.bind("<Control-y>", lambda _: self.restore(self.redo, self.history))
        side = ttk.Frame(editor, style="Notice.TFrame")
        sidebar_min = 240 if self.importing else sidebar_min
        editor.add(side, minsize=layout_pixels(editor)(sidebar_min), stretch="never")
        viewport = self.properties_viewport = tk.Canvas(
            side, width=layout_units(max(275, sidebar_min)), highlightthickness=0, yscrollincrement=1
        )
        scroll = CanvasScrollbar(side, command=viewport.yview)
        viewport.pack(side="left", fill="both", expand=True)
        viewport.configure(background=ttk.Style(side).lookup("Notice.TFrame", "background"),
                           yscrollcommand=lambda first, last: scroll.set_auto(
                               first, last, side="right", fill="y", before=viewport))
        self.properties = ttk.Frame(viewport, padding=layout_units(10), style="Notice.TFrame")
        window = viewport.create_window(0, 0, window=self.properties, anchor="nw")
        def fit_properties(_=None):
            width, height = viewport.winfo_width(), viewport.winfo_height()
            viewport.itemconfigure(window, width=width)
            content_height = self.properties.winfo_reqheight()
            viewport.configure(scrollregion=(0, 0, width, max(height, content_height)))
            if content_height <= height:
                viewport.yview_moveto(0)

        self.properties.bind("<Configure>", fit_properties)
        viewport.bind("<Configure>", fit_properties)
        self.bind_sidebar_scroll(viewport)
        self.update()

    @staticmethod
    def bind_sidebar_scroll(canvas):
        def wheel(event):
            if canvas.yview() == (0.0, 1.0):
                return "break"
            canvas.yview_scroll(round(-event.delta / 120 * layout_pixels(canvas)(40)), "units")
            return "break"

        tag = f"SidebarScroll:{canvas}"
        callback_id = canvas.bind_class(tag, "<MouseWheel>", wheel)
        canvas.bindtags((tag, *canvas.bindtags()))

        def cleanup(_):
            canvas.unbind_class(tag, "<MouseWheel>")
            canvas._root().deletecommand(callback_id)

        canvas.bind("<Destroy>", cleanup, add=True)

    def remember(self):
        self.history.append(deepcopy(self.item))
        self.redo.clear()

    def restore(self, source, target):
        if source:
            target.append(deepcopy(self.item))
            self.item = source.pop()
            if self.canvas_settings and len(self.history) < self.canvas_resize_history_start:
                self.canvas_settings = False
            self.selected = min(self.selected, len(self.item["layers"])-1)
            self.multi_selection.clear()
            self.update()

    def files(self, multiple=False, png=False):
        choose = filedialog.askopenfilenames if multiple else filedialog.askopenfilename
        return choose(parent=self.window, filetypes=[("PNG", "*.png")] if png else
                      [("图片", "*.png *.jpg *.jpeg *.webp")])

    def pick_background(self):
        path = self.files(png=True)
        if not path:
            return
        try:
            self.background = Path(path)
            size, result = read_import(self.background, self.background.stat().st_mtime_ns)
            self.item = model.default_template(size)
            self.item["color"] = "#00000000"
            self.item["imported"] = True
            self.item["window_geometry"] = 2
            self.item["layers"][:0] = [self.image_layer(path, size)]
            windows, self.boxes, self.errors, self.warning = deepcopy(result)
            if not self.errors:
                model.photo_layer(self.item)["windows"] = windows
            if not self.name.get() or self.name.get() == "新模板":
                self.name.set(Path(path).stem)
        except (OSError, ValueError) as error:
            self.errors = str(error)
        self.update()

    def image_layer(self, path, size):
        w, h = self.item["size"]
        scale = min(w/size[0], h/size[1])
        return {"kind": "image", "name": Path(path).stem, "path": str(path),
                "rect": [w/2, h/2, size[0]*scale, size[1]*scale, 0]}

    def add_images(self):
        paths = self.files(multiple=not self.importing, png=self.importing)
        if not paths:
            return
        if isinstance(paths, str):
            paths = (paths,)
        layers = []
        try:
            for path in paths:
                with Image.open(path) as image:
                    image.load()
                    if self.importing:
                        width, height = image.size
                        canvas_width, canvas_height = self.item["size"]
                        if (width, height) != (canvas_width, canvas_height):
                            raise ValueError(f"前景尺寸为 {width} × {height}，与画布尺寸 "
                                             f"{canvas_width} × {canvas_height} 不一致。")
                        if image.convert("RGBA").getchannel("A").getextrema()[0] == 255:
                            raise ValueError("前景 PNG 没有透明区域，会完全盖住照片。")
                    layers.append(self.image_layer(path, image.size))
        except (OSError, ValueError) as error:
            messagebox.showerror("无法导入素材", str(error), parent=self.window)
            return
        self.remember()
        if self.importing:
            self.item["layers"][2:] = layers
        else:
            self.item["layers"].extend(layers)
            self.selected = len(self.item["layers"])-1
            self.multi_selection.clear()
            self.selection_anchor = self.selected
        self.update()

    def to_free(self):
        self.importing = False
        self.item["imported"] = False
        self.errors = ""
        self.boxes = []
        self.build()

    def fit(self):
        self.pan_spring.cancel()
        self.zoom, self.offset = 1., (0, 0)
        self.paint()

    def zoom_canvas(self, event):
        self.set_zoom(1.15 if event.delta > 0 else 1/1.15)

    def set_zoom(self, factor):
        self.pan_spring.cancel()
        self.zoom = min(8, max(.25, self.zoom * factor))
        self.offset = self.bound_pan(self.offset)
        self.queue_canvas_paint()

    def bound_pan(self, offset, *, elastic=False):
        viewport = self.canvas.winfo_width(), self.canvas.winfo_height()
        w, h = self.item["size"]
        scale = max(.001, min((viewport[0]-20)/w, (viewport[1]-20)/h)) * self.zoom
        return bounded_pan(offset, viewport, (w*scale, h*scale), elastic=elastic)

    def start_pan(self, event):
        self.pan_spring.cancel()
        self.canvas.focus_set()
        self.pan_drag = event.x, event.y, self.bound_pan(self.offset)
        self.canvas.configure(cursor="fleur")
        return "break"

    def move_pan(self, event):
        if self.pan_drag is not None:
            x, y, (left, top) = self.pan_drag
            self.offset = self.bound_pan((left + event.x - x, top + event.y - y), elastic=True)
            self.queue_canvas_paint()
        return "break"

    def finish_pan(self, _event):
        if self.pan_drag is not None:
            self.pan_drag = None
            self.canvas.configure(cursor="")
            target = self.bound_pan(self.offset)

            def animate(offset):
                self.offset = offset
                if offset == target:
                    self.settle_preview()
                else:
                    self.paint(interactive=True)

            self.pan_spring.start(self.offset, target, animate)
        return "break"

    def queue_canvas_paint(self):
        if not self.optimizations["preview_batch_paint"]:
            self.paint(interactive=True)
        elif self.zoom_task is None:
            self.zoom_task = self.window.after(16, self.paint_zoom)

    def paint_zoom(self):
        self.zoom_task = None
        self.paint(interactive=True)

    def settle_preview(self, *, immediate=False):
        self.group_preview = self.group_preview_transform = None
        if self.zoom_task is not None:
            self.window.after_cancel(self.zoom_task)
            self.zoom_task = None
        background = self.optimizations["preview_latest_render"]
        self.paint(interactive=background, settle=background, immediate=immediate and background)

    def enqueue_final_preview(self, key, item, scale):
        if self.render_active is not None and self.render_active[0] == key:
            self.render_pending = None
            return
        self.render_pending = key, deepcopy(item), scale
        if self.render_active is None:
            self.start_final_preview()

    def ensure_render_pool(self):
        if self.render_pool is None:
            self.render_pool = ThreadPoolExecutor(max_workers=1, thread_name_prefix="template-preview")
            self.final_layer_cache = model.LayerPreviewCache() if self.layer_preview_cache is not None else None
            self.final_shadow_cache = model.ShadowMaskCache() if self.shadow_cache is not None else None

    def warm_stack(self, item, scale):
        key = model.LayerStackPreview.cache_key(item, self.photos, scale, self.selected)
        self.warm_target = key
        if self.layer_stack_preview.key == key or self.warm_active is not None:
            return
        self.ensure_render_pool()
        stack = model.LayerStackPreview()
        future = self.render_pool.submit(stack.prepare, deepcopy(item), self.photos, scale, self.selected,
                                         self.final_layer_cache, self.final_shadow_cache)
        self.warm_active = key, stack, future
        self.warm_poll = self.window.after(20, self.poll_warm_stack)

    def poll_warm_stack(self):
        self.warm_poll = None
        key, stack, future = self.warm_active
        if not future.done():
            self.warm_poll = self.window.after(20, self.poll_warm_stack)
            return
        self.warm_active = None
        if key == self.warm_target:
            if future.exception() is None:
                self.layer_stack_preview = stack
                if self.drag is not None or self.resize_drag or self.transform:
                    self.paint(interactive=True, upgrade=True)
        elif self.drag is not None or self.resize_drag or self.transform:
            self.paint(interactive=True)

    def start_final_preview(self):
        if self.render_pending is None:
            return
        key, item, scale = self.render_pending
        self.render_pending = None
        self.ensure_render_pool()
        future = self.render_pool.submit(model.render, item, self.photos, scale,
                                         layer_cache=self.final_layer_cache, shadow_cache=self.final_shadow_cache)
        self.render_active = key, future
        self.render_poll = self.window.after(20, self.poll_final_preview)

    def poll_final_preview(self):
        self.render_poll = None
        key, future = self.render_active
        if not future.done():
            self.render_poll = self.window.after(20, self.poll_final_preview)
            return
        self.render_active = None
        if key == self.display_key and self.render_pending is None:
            try:
                image = future.result()
            except (OSError, ValueError):
                pass
            else:
                self.preview_cache, self.preview_cache_key = image, key
                self.preview_interactive = False
                self.paint(reuse=True)
        self.start_final_preview()

    def close_render_queue(self, event):
        if event.widget is not self.window:
            return
        self.pan_spring.cancel()
        for task in (self.render_poll, self.zoom_task, self.warm_poll):
            if task is not None:
                self.window.after_cancel(task)
        self.render_pending = None
        if self.render_pool is not None:
            self.render_pool.shutdown(wait=False, cancel_futures=True)

    def toggle_canvas_settings(self):
        self.canvas_settings = not self.canvas_settings
        if self.canvas_settings:
            self.canvas_resize_base = deepcopy(self.item)
            self.canvas_resize_history_start = len(self.history)
        self.update()

    def aspect_switch(self, panel, checked, command, title="锁定宽高比"):
        lock = ttk.Frame(panel, style="Notice.TFrame")
        lock.pack(fill="x", pady=layout_units((3, 6)))
        caption = ttk.Label(lock, text=title, style="Notice.TLabel")
        caption.pack(side="left")
        switch = tk.Canvas(lock, width=layout_units(32), height=layout_units(20), takefocus=True,
                           background=ttk.Style(panel).lookup("Notice.TFrame", "background"), highlightthickness=0)
        switch.pack(side="right")

        def paint_switch(_=None):
            switch.delete("all")
            px = layout_pixels(switch)
            track = switch.create_polygon(0, 0, 0, 0, smooth=True,
                                          fill="#797f85" if checked() else "#45494e",
                                          outline="#86dcb9" if switch.focus_get() == switch else "")
            round_box(switch, track, px(1), px(2), px(31), px(18), px(8))
            left = px(17 if checked() else 3)
            switch.create_oval(left, px(4), left+px(12), px(16), fill="#eceef0", outline="")

        def toggle(_):
            switch.focus_set()
            command()
            if switch.winfo_exists():
                paint_switch()
            return "break"

        switch.bind("<Button-1>", toggle)
        caption.bind("<Button-1>", toggle)
        switch.bind("<space>", toggle)
        for event in ("<Configure>", "<FocusIn>", "<FocusOut>"):
            switch.bind(event, paint_switch)

    def show_canvas_properties(self, panel):
        self.canvas_settings_button.state(["selected"])
        ttk.Label(panel, text="画布属性", style="Section.TLabel").pack(anchor="w")
        ttk.Separator(panel).pack(fill="x", pady=layout_units(8))
        ttk.Label(panel, text="画布尺寸", style="Notice.TLabel").pack(anchor="w")
        fields = ttk.Frame(panel, style="Notice.TFrame")
        fields.pack(fill="x", pady=layout_units(5))
        w, h = self.item["size"]
        values = [tk.StringVar(panel, str(size)) for size in (w, h)]
        resize_handles = []
        dimension_fields = []
        for column, caption in enumerate(("宽度 W", "高度 H")):
            fields.columnconfigure(column, weight=1, uniform="canvas-size")
            field = ttk.Frame(fields, style="Notice.TFrame", padding=layout_units(2))
            field.grid(row=0, column=column, sticky="ew")
            title = ttk.Label(field, text=caption, style="Notice.TLabel", cursor="sb_h_double_arrow")
            title.pack(anchor="w")
            row = ttk.Frame(field, style="Notice.TFrame")
            row.pack(fill="x")
            handle = ttk.Label(row, text="px", style="Notice.TLabel",
                               cursor="sb_h_double_arrow", padding=layout_units((6, 4)))
            handle.pack(side="right", fill="y")
            resize_handles.append((title, handle))
            entry = RoundedEntry(row, textvariable=values[column], width=6)
            dimension_fields.append(entry)
            entry.pack(side="left", fill="x", expand=True)
        updating = False

        def lock_dimension(index):
            nonlocal updating
            if updating or not self.canvas_aspect.get():
                return
            try:
                value = int(values[index].get())
            except ValueError:
                return
            updating = True
            values[1-index].set(str(round(value*(h/w if index == 0 else w/h))))
            updating = False

        for index, value in enumerate(values):
            value.trace_add("write", lambda *_, i=index: lock_dimension(i))
        self.aspect_switch(panel, self.canvas_aspect.get,
                           lambda: self.canvas_aspect.set(not self.canvas_aspect.get()))
        ttk.Label(panel, text="调整方式", style="Notice.TLabel").pack(anchor="w", pady=layout_units((4, 3)))
        SegmentedSwitch.for_variable(panel, self.resize_mode, ("仅调整画布", "自适应缩放图层"),
                                     lambda: self.resize_canvas(*self.item["size"]), width=240).pack(anchor="w")

        drag = None

        def start_drag(event, index):
            nonlocal drag
            drag = index, event.x_root, self.item
            event.widget.focus_set()

        def preview_drag(event):
            if drag is None:
                return
            index, start_x, original = drag
            delta = event.x_root - start_x
            pixels = layout_pixels(event.widget)
            if self.item is original and abs(delta) < pixels(3):
                return
            size = original["size"]
            value = min(16000, max(16, size[index] + round(delta / max(1, pixels(1)))))
            values[index].set(str(value))
            try:
                dimensions = [int(field.get()) for field in values]
            except ValueError:
                return "break"
            if not valid_size(*dimensions):
                return "break"
            self.item = deepcopy(original)
            self.apply_canvas_geometry(*dimensions)
            self.update_canvas_status()
            self.paint()
            return "break"

        def finish_drag(_):
            nonlocal drag
            if drag is None:
                return
            original = drag[2]
            drag = None
            if self.item is not original:
                dimensions = self.item["size"]
                self.item = original
                if dimensions == original["size"]:
                    self.update()
                else:
                    self.resize_canvas(*dimensions)
                return "break"

        for index, handles in enumerate(resize_handles):
            for handle in handles:
                handle.bind("<ButtonPress-1>", lambda event, i=index: start_drag(event, i))
                handle.bind("<B1-Motion>", preview_drag)
                handle.bind("<ButtonRelease-1>", finish_drag)

        def valid_size(width, height):
            return 16 <= width <= 16000 and 16 <= height <= 16000 and width * height <= model.MAX_PIXELS

        def apply(*, report_error=False):
            nonlocal updating
            try:
                width, height = (int(value.get()) for value in values)
                if not valid_size(width, height):
                    raise ValueError
            except ValueError:
                if report_error:
                    messagebox.showerror("画布尺寸", "请输入有效的宽度和高度。", parent=self.window)
                updating = True
                for field, size in zip(values, self.item["size"]):
                    field.set(str(size))
                updating = False
                return
            self.resize_canvas(width, height, refresh=False)

        for entry in dimension_fields:
            entry.bind_commit(apply)
        RoundedAction(panel, text="应用画布尺寸", command=lambda: apply(report_error=True)).pack(fill="x", pady=layout_units((8, 0)))
        ttk.Separator(panel, style="Design.TSeparator").pack(fill="x", pady=layout_units(10))
        ttk.Label(panel, text="画布背景", style="Notice.TLabel").pack(anchor="w")
        color = self.item["color"]
        if color != "#00000000":
            self.canvas_solid = color
        mode = tk.StringVar(panel, "透明" if color == "#00000000" else "纯色")
        color_row = ttk.Frame(panel, style="Notice.TFrame")
        swatch = tk.Canvas(color_row, width=layout_units(20), height=layout_units(20), highlightthickness=1, highlightbackground="#45494e",
                           cursor="hand2", takefocus=True)
        swatch.pack(side="left", padx=layout_units((5, 3)))
        hex_value = tk.StringVar(color_row)
        hex_entry = RoundedEntry(color_row, textvariable=hex_value, width=10)
        hex_entry.pack(side="left")

        def show_color(value):
            swatch.configure(background=value[:7])
            hex_value.set(value[:7].upper())

        def apply_hex(_=None):
            if self.canvas_color_picker is not None:
                return
            value = "#" + hex_value.get().strip().removeprefix("#").lower()
            if HEX_COLOR.fullmatch(value):
                self.canvas_solid = value
                self.set_color(value)
            show_color(self.canvas_solid)

        hex_entry.bind_commit(apply_hex)
        hex_entry.bind("<Escape>", lambda _: show_color(self.canvas_solid), add=True)

        def choose():
            if self.canvas_color_picker is not None:
                self.canvas_color_picker.cancel()
                return

            def preview(value):
                show_color(value)
                original = self.item["color"]
                self.item["color"] = value
                try:
                    self.paint()
                finally:
                    self.item["color"] = original

            def finish(value):
                self.canvas_color_picker = None
                if value:
                    self.canvas_solid = value
                    self.set_color(value)
                show_color(self.canvas_solid)
                self.paint()

            self.canvas_color_picker = ColorPicker(self.window, swatch, self.canvas_solid, preview, finish,
                                                   floating=True, title="画布背景颜色")

        def switch_background():
            if self.canvas_color_picker is not None:
                self.canvas_color_picker.cancel()
            transparent = mode.get() == "透明"
            self.set_color("#00000000" if transparent else self.canvas_solid)
            if transparent:
                color_row.pack_forget()
            else:
                show_color(self.canvas_solid)
                color_row.pack(fill="x", pady=layout_units((6, 0)))

        def open_picker(_):
            if self.canvas_color_picker is None:
                apply_hex()
            swatch.focus_set()
            choose()

        swatch.bind("<Button-1>", open_picker)
        swatch.bind("<space>", open_picker)
        SegmentedSwitch.for_variable(panel, mode, ("纯色", "透明"), switch_background,
                                     width=240).pack(anchor="w", pady=layout_units((4, 0)))
        switch_background()

    def resize_canvas(self, width, height, *, refresh=True):
        original = self.item
        self.item = deepcopy(original)
        self.apply_canvas_geometry(width, height)
        if self.item == original:
            self.item = original
            return
        self.history.append(original)
        self.redo.clear()
        if refresh:
            self.update()
        else:
            self.update_canvas_status()
            self.paint()

    def apply_canvas_geometry(self, width, height):
        base = self.canvas_resize_base
        old_width, old_height = base["size"]
        factor = 1
        if self.resize_mode.get() == "自适应缩放图层":
            factor = min(width / old_width, height / old_height)
        for layer, base_layer in zip(self.item["layers"], base["layers"], strict=True):
            if layer["kind"] == "photos":
                rects, base_rects = layer["windows"], base_layer["windows"]
            else:
                rects, base_rects = [layer["rect"]], [base_layer["rect"]]
            for rect, (x, y, w, h, *_) in zip(rects, base_rects, strict=True):
                rect[:4] = [(x - old_width / 2) * factor + width / 2,
                            (y - old_height / 2) * factor + height / 2,
                            w * factor, h * factor]
        self.item["size"] = [width, height]

    def set_color(self, color):
        if color != self.item["color"]:
            self.remember()
            self.item["color"] = color
            self.paint()

    def draw_layers(self):
        canvas = self.layers
        bg, fg = canvas_colors(canvas)
        style = ttk.Style(canvas)
        canvas.configure(background=style.lookup("Notice.TFrame", "background") or bg)
        canvas.delete("all")
        px = layout_pixels(canvas)
        self.layer_regions = []
        thumbnails = {}
        layers = self.item["layers"]
        width = max(px(140), canvas.winfo_width())
        y = px(6)
        photos_index = next(i for i, layer in enumerate(layers) if layer["kind"] == "photos")
        for label, indices in (("前景", range(len(layers)-1, photos_index, -1)),
                               ("照片模板", (photos_index,)), ("背景", range(photos_index-1, -1, -1))):
            if not indices:
                continue
            if label:
                canvas.create_text(px(8), y+px(10), text=label, fill=fg, anchor="w")
                y += px(23)
            for index in indices:
                layer = layers[index]
                selected = index in self.multi_selection or index == self.selected
                fill = style.lookup("Accent.TButton", "background", ("selected",)) if selected else style.lookup("TButton", "background")
                text_color = style.lookup("Accent.TButton", "foreground", ("selected",)) if selected else fg
                shape = canvas.create_polygon(0, 0, 0, 0, smooth=True, fill=fill or bg)
                round_box(canvas, shape, px(4), y, width-px(4), y+px(41), px(6))
                center = y+px(20)
                self.draw_visibility_icon(index, center, fg)
                if layer["kind"] == "image":
                    path = Path(layer["path"])
                    try:
                        size = px(30), px(28)
                        key = (path, path.stat().st_mtime_ns, size)
                        thumb = thumbnails.get(key)
                        if thumb is None and self.optimizations["preview_thumbnail_cache"]:
                            thumb = self.layer_thumbnail_cache.get(key)
                        if thumb is None:
                            image = model.preview_asset(path, key[1]).copy()
                            image.thumbnail(size)
                            thumb = ImageTk.PhotoImage(image, master=canvas)
                        thumbnails[key] = thumb
                        canvas.create_image(px(45), center, image=thumb)
                    except OSError:
                        pass
                else:
                    ratio = layer["windows"][0][-1]
                    icon_w = min(px(28), px(22) * ratio)
                    icon_h = icon_w / ratio
                    shade = style.lookup("TLabel", "foreground", ("disabled",)) or "#74797e"
                    canvas.create_rectangle(px(45)-icon_w/2, center-icon_h/2,
                                            px(45)+icon_w/2, center+icon_h/2,
                                            fill=shade, outline=fg)
                canvas.create_text(px(66), center, text=layer["name"], fill=text_color or fg, anchor="w",
                                   width=max(1, width-px(110)))
                draw_layer_icon(canvas, "locked" if layer.get("locked") else "unlocked",
                                width-px(37), center, fg)
                canvas.create_text(width-px(15), center, text="⋯", fill=fg,
                                   font=("Segoe UI", -px(23), "bold"))
                self.layer_regions.append((y, y+px(41), index))
                y += px(47)
        self.layer_thumbnail_cache = thumbnails
        viewport_height = canvas.winfo_height()
        canvas.configure(scrollregion=(0, 0, width, max(y, viewport_height)))
        if y <= viewport_height:
            canvas.yview_moveto(0)
        layer = layers[self.selected]
        states = {"上移": self.selected < len(layers)-1, "下移": self.selected > 0,
                  "替换素材": layer["kind"] == "image" and not layer.get("locked"),
                  "复制": layer["kind"] == "image", "删除": layer["kind"] == "image"}
        if self.multi_selection:
            selected = self.multi_selection
            images_only = all(layers[i]["kind"] == "image" for i in selected)
            states.update({"上移": any(i + 1 < len(layers) and i + 1 not in selected for i in selected),
                           "下移": any(i > 0 and i - 1 not in selected for i in selected),
                           "替换素材": False, "复制": images_only, "删除": images_only})
        for title, enabled in states.items():
            button, icon = self.layer_buttons[title]
            button.state(["!disabled" if enabled else "disabled"])
            self.paint_layer_button(button, icon)

    @staticmethod
    def paint_layer_button(button, icon):
        button.delete("layer-icon")
        color = button.itemcget(button.label, "fill")
        draw_layer_icon(button, icon, button.winfo_width()/2, button.winfo_height()/2, color)

    def replace_selected_image(self):
        if self.multi_selection:
            return
        layer = self.item["layers"][self.selected]
        if layer["kind"] == "image" and not layer.get("locked"):
            self.replace_layer_asset(layer)

    def layer_at(self, y):
        y = self.layers.canvasy(y)
        return next((index for top, bottom, index in self.layer_regions if top <= y < bottom), None)

    def draw_visibility_icon(self, index, center, foreground):
        canvas = self.layers
        tag = f"layer-visibility-{index}"
        canvas.delete(tag)
        visible = self.item["layers"][index].get("visible", True)
        draw_layer_icon(canvas, "visible" if visible else "hidden", layout_pixels(canvas)(18),
                        center, foreground if visible else "#818b95", tag=tag)

    def toggle_layer_visibility(self, index, selection_changed):
        self.remember()
        layer = self.item["layers"][index]
        layer["visible"] = not layer.get("visible", True)
        if selection_changed:
            self.draw_layers()
            self.show_properties()
        else:
            top = next(top for top, _, row in self.layer_regions if row == index)
            _, foreground = canvas_colors(self.layers)
            self.draw_visibility_icon(index, top + layout_pixels(self.layers)(20), foreground)
        self.settle_preview(immediate=True)

    def select(self, event):
        self.layer_start = self.layer_at(event.y)
        if self.layer_start is None:
            return
        index = self.layer_start
        if event.state & 0x0005:
            self.layer_start = None
            self.select_multiple(index, event.state)
            return
        if index in self.multi_selection and (event.x < layout_pixels(self.layers)(29)
                                                or event.x >= self.layers.winfo_width()-layout_pixels(self.layers)(49)):
            self.layer_start = None
            self.selected = index
            px = layout_pixels(self.layers)
            if event.x >= self.layers.winfo_width()-px(26):
                self.show_layer_menu(event)
            elif event.x >= self.layers.winfo_width()-px(49):
                self.batch_flag("locked")
            elif event.x < px(29):
                self.batch_flag("visible", True)
            return
        selection_changed = self.canvas_settings or self.selected != index or bool(self.multi_selection)
        self.multi_selection.clear()
        self.selection_anchor = index
        self.selected = index
        self.canvas_settings = False
        px = layout_pixels(self.layers)
        width = self.layers.winfo_width()
        layer = self.item["layers"][self.selected]
        if event.x < px(29):
            self.layer_start = None
            self.toggle_layer_visibility(self.selected, selection_changed)
        elif event.x >= width-px(26):
            self.layer_start = None
            self.show_layer_menu(event)
        elif event.x >= width-px(49):
            self.layer_start = None
            self.flag(layer, "locked")
        else:
            self.update()

    def open_layer_menu(self, event):
        index = self.layer_at(event.y)
        if index is not None:
            if index not in self.multi_selection:
                self.multi_selection.clear()
                self.selection_anchor = index
            self.selected = index
            self.canvas_settings = False
            self.show_layer_menu(event)

    def select_multiple(self, index, modifiers):
        selection = set(self.multi_selection) or {self.selected}
        if modifiers & 1:
            anchor = min(self.selection_anchor, len(self.item["layers"]) - 1)
            first, last = sorted((anchor, index))
            indices = set(range(first, last + 1))
            selection = selection | indices if modifiers & 4 else indices
        else:
            selection.symmetric_difference_update({index})
            self.selection_anchor = index
        self.selected = index if index in selection or not selection else min(selection)
        self.multi_selection = selection if len(selection) > 1 else set()
        self.canvas_settings = False
        self.update()

    def selected_layers(self):
        return [self.item["layers"][i] for i in sorted(self.multi_selection or {self.selected})]

    def selection_rects(self):
        if not self.multi_selection:
            return self.rects(self.item["layers"][self.selected])
        return [rect for layer in self.selected_layers()
                for rect in (layer["windows"] if layer["kind"] == "photos" else [layer["rect"]])]

    def selection_locked(self):
        return any(layer.get("locked") for layer in self.selected_layers())

    def batch_flag(self, key, default=False):
        layers = self.selected_layers()
        value = not all(layer.get(key, default) for layer in layers)
        self.remember()
        for layer in layers:
            layer[key] = value
        self.update()

    def batch_order(self, direction):
        layers = self.item["layers"]
        block = sorted(self.multi_selection)
        if direction in ("top", "bottom"):
            chosen = [layers[i] for i in block]
            rest = [layer for i, layer in enumerate(layers) if i not in self.multi_selection]
            result = rest + chosen if direction == "top" else chosen + rest
            start = len(rest) if direction == "top" else 0
            indices = set(range(start, start+len(chosen)))
        else:
            step = 1 if direction == "up" else -1
            result, indices = list(layers), set(block)
            for i in (reversed(block) if step > 0 else block):
                j = i + step
                if 0 <= j < len(result) and j not in indices:
                    result[i], result[j] = result[j], result[i]
                    indices.remove(i)
                    indices.add(j)
        if all(before is after for before, after in zip(layers, result)):
            return
        primary = layers[self.selected]
        self.remember()
        layers[:] = result
        self.multi_selection = indices
        self.selected = next(i for i, layer in enumerate(layers) if layer is primary)
        self.selection_anchor = self.selected
        self.update()

    def batch_copy_or_delete(self, *, copy=False):
        if any(layer["kind"] != "image" for layer in self.selected_layers()):
            return
        self.remember()
        layers = self.item["layers"]
        selected = sorted(self.multi_selection)
        if copy:
            copies = deepcopy([layers[i] for i in selected])
            names = {layer["name"] for layer in layers}
            for layer in copies:
                base = layer["name"] + " 副本"
                name, suffix = base, 2
                while name in names:
                    name = f"{base} {suffix}"
                    suffix += 1
                layer["name"] = name
                names.add(name)
            start = selected[-1] + 1
            layers[start:start] = copies
            self.multi_selection = set(range(start, start+len(copies)))
            self.selected = start
        else:
            for index in reversed(selected):
                layers.pop(index)
            self.multi_selection.clear()
            self.selected = min(selected[0], len(layers)-1)
        self.selection_anchor = self.selected
        self.update()

    def show_layer_menu(self, event):
        self.update()
        if self.multi_selection:
            images_only = all(layer["kind"] == "image" for layer in self.selected_layers())
            self.popup_layer_actions(event, [
                [("▢", "复制图层", lambda: self.batch_copy_or_delete(copy=True), images_only)],
                [(icon, title, lambda d=direction: self.batch_order(d), True)
                 for icon, title, direction in (("⤒", "置于顶层", "top"), ("↑", "上移一层", "up"),
                                                ("↓", "下移一层", "down"), ("⤓", "置于底层", "bottom"))],
                [("◉", "显示／隐藏", lambda: self.batch_flag("visible", True), True),
                 ("◇", "锁定／解锁", lambda: self.batch_flag("locked"), True),
                 ("⇆", "替换素材", lambda: None, False)],
                [("×", "删除图层", self.batch_copy_or_delete, images_only)],
            ])
            return
        layer = self.item["layers"][self.selected]
        locked = layer.get("locked")
        top = len(self.item["layers"]) - 1
        moves = [
            ("⤒", "置于顶层", lambda: self.reorder(self.selected - top), self.selected < top),
            ("↑", "上移一层", lambda: self.reorder(-1), self.selected < top),
            ("↓", "下移一层", lambda: self.reorder(1), self.selected > 0),
            ("⤓", "置于底层", lambda: self.reorder(self.selected), self.selected > 0),
        ]
        groups = [moves]
        if layer["kind"] == "image":
            groups = [
                [("✎", "重命名", self.edit_asset_name, not locked),
                 ("▢", "复制图层", self.copy_selected_image, True)],
                moves,
                [("⇆", "替换素材", lambda: self.replace_layer_asset(layer), not locked)],
                [("×", "删除图层", self.delete_selected_image, True)],
            ]
        self.popup_layer_actions(event, groups)

    def popup_layer_actions(self, event, groups):
        colors = self.window._root().component_styles.palette
        popup = PopupWindow(self.layers)
        popup.overrideredirect(True)
        px = layout_pixels(self.layers)
        width = px(198)
        height = px(8 + sum(len(group)*40 for group in groups) + (len(groups)-1)*10)
        menu = tk.Canvas(popup, background=colors["Border"], highlightthickness=0)
        menu.pack(fill="both", expand=True)
        shape = menu.create_polygon(0, 0, 0, 0, smooth=True, fill=colors["Surface"], outline=colors["Border"])
        round_box(menu, shape, 1, 1, width-1, height-1, px(10))
        rows = []
        y = px(4)
        for number, group in enumerate(groups):
            if number:
                menu.create_line(px(7), y+px(4), width-px(7), y+px(4), fill=colors["Border"])
                y += px(10)
            for icon, title, command, enabled in group:
                bottom = y + px(40)
                highlight = menu.create_polygon(0, 0, 0, 0, smooth=True, fill=colors["Hover"], state="hidden")
                round_box(menu, highlight, px(4), y, width-px(4), bottom, px(6))
                ink = colors["Error"] if title == "删除图层" else colors["TextPrimary"]
                if not enabled:
                    ink = colors["TextDisabled"]
                menu.create_text(px(23), (y+bottom)/2, text=icon, fill=ink)
                menu.create_text(px(44), (y+bottom)/2, text=title, fill=ink, anchor="w")
                rows.append((y, bottom, highlight, command if enabled else None))
                y = bottom
        active = None

        def set_active(index):
            nonlocal active
            if active is not None:
                menu.itemconfigure(rows[active][2], state="hidden")
            active = index
            if index is not None:
                menu.itemconfigure(rows[index][2], state="normal")

        def hit(pointer):
            if 0 <= pointer.x < width:
                return next((i for i, (top, bottom, _, action) in enumerate(rows)
                             if action and top <= pointer.y < bottom), None)

        def choose(index):
            if index is not None:
                command = rows[index][3]
                popup.destroy()
                command()

        enabled_rows = [i for i, row in enumerate(rows) if row[3]]

        def step(delta):
            if enabled_rows:
                position = enabled_rows.index(active) + delta if active is not None else (0 if delta > 0 else -1)
                set_active(enabled_rows[position % len(enabled_rows)])

        def dismiss_outside(pointer):
            x = pointer.x_root - popup.winfo_rootx()
            y = pointer.y_root - popup.winfo_rooty()
            if not (0 <= x < width and 0 <= y < height):
                popup.destroy()
                return "break"

        menu.bind("<Motion>", lambda pointer: set_active(hit(pointer)))
        menu.bind("<Leave>", lambda _: set_active(None))
        for button in (1, 2, 3):
            popup.bind(f"<ButtonPress-{button}>", dismiss_outside)
        menu.bind("<FocusOut>", lambda _: popup.destroy())
        menu.bind("<ButtonRelease-1>", lambda pointer: choose(hit(pointer)))
        popup.bind("<Escape>", lambda _: popup.destroy())
        popup.bind("<Up>", lambda _: step(-1))
        popup.bind("<Down>", lambda _: step(1))
        popup.bind("<Return>", lambda _: choose(active))
        popup.place_at(self.layers, width, height, point=(event.x_root, event.y_root))
        popup.wait_visibility()
        popup.lift()
        popup.grab_set()
        menu.focus_force()

    def replace_layer_asset(self, layer):
        path = self.files()
        if not path:
            return
        try:
            with Image.open(path) as source:
                source.load()
                size = source.size
        except (OSError, ValueError) as error:
            messagebox.showerror("无法替换素材", str(error), parent=self.window)
            return
        self.remember()
        layer["path"] = path
        if layer.get("aspect", True):
            layer["rect"][3] = layer["rect"][2]*size[1]/size[0]
        self.update()

    def copy_selected_image(self):
        if self.multi_selection:
            return self.batch_copy_or_delete(copy=True)
        layer = self.item["layers"][self.selected]
        if layer["kind"] == "image":
            self.copy_layer(layer)

    def delete_selected_image(self):
        if self.multi_selection:
            return self.batch_copy_or_delete()
        if self.item["layers"][self.selected]["kind"] == "image":
            self.delete_layer()

    def reorder_drag(self, event):
        target = self.layer_at(event.y)
        if self.layer_start is not None and target is not None and target != self.layer_start:
            self.reorder(self.layer_start-target)

    def reorder(self, delta):
        if self.multi_selection:
            return self.batch_order("up" if delta < 0 else "down") if delta else None
        layers = self.item["layers"]
        src = self.selected
        dst = src-delta
        if src != dst and 0 <= dst < len(layers):
            self.remember()
            layers.insert(dst, layers.pop(src))
            self.selected = dst
            self.update()

    def start_drag(self, event):
        self.pan_spring.cancel()
        self.offset = self.bound_pan(self.offset)
        self.canvas.focus_set()
        if self.space_down:
            return self.start_pan(event)
        if not hasattr(self, "origin"):
            return
        for hx, hy, rect_index, u, v in self.handles:
            if math.hypot(event.x-hx, event.y-hy) <= layout_pixels(self.canvas)(8):
                if u is None or self.multi_selection:
                    self.start_transform(event, rotate=u is None)
                else:
                    self.start_resize(rect_index, u, v)
                return
        x, y = self.origin
        px, py = (event.x-x)/self.scale, (event.y-y)/self.scale
        for index in reversed(range(len(self.item["layers"]))):
            layer = self.item["layers"][index]
            if not layer.get("visible", True):
                continue
            rects = layer["windows"] if layer["kind"] == "photos" else [layer["rect"]]
            for role, (cx, cy, w, h, angle, *_) in enumerate(rects):
                theta = math.radians(angle)
                dx, dy = px-cx, py-cy
                u, v = dx*math.cos(theta)+dy*math.sin(theta), -dx*math.sin(theta)+dy*math.cos(theta)
                if abs(u) <= w/2 and abs(v) <= h/2:
                    leaving_selection = bool(self.multi_selection and index not in self.multi_selection)
                    if leaving_selection:
                        self.multi_selection.clear()
                    changed_selection = leaving_selection or self.canvas_settings or (self.selected, self.role) != (index, role)
                    self.canvas_settings = False
                    self.selected, self.role = index, role
                    if self.selection_locked():
                        if changed_selection:
                            self.update()
                    else:
                        self.drag = (event.x, event.y, False)
                        self.drag_properties_pending = changed_selection
                        if changed_selection:
                            self.transform_fields = []
                        self.queue_canvas_paint()
                    return
        return self.start_pan(event)

    def move_drag(self, event):
        if self.pan_drag is not None:
            return self.move_pan(event)
        if self.transform:
            self.transform_drag(event)
            return
        if getattr(self, "resize_drag", None):
            self.resize_motion(event)
            return
        if self.drag is None:
            return
        x, y, changed = self.drag
        dx, dy = event.x-x, event.y-y
        layer = self.item["layers"][self.selected]
        if not self.selection_locked() and self.scale:
            if not changed:
                self.remember()
            rects = self.selection_rects()
            for rect in rects:
                rect[0] += dx/self.scale - self.snap_offset[0]
                rect[1] += dy/self.scale - self.snap_offset[1]
            self.snap_offset = self.snap_translation(rects, bypass=bool(event.state & 0x0004))
            changed = True
            self.sync_transform_fields()
        self.drag = event.x, event.y, changed
        self.queue_canvas_paint()

    @staticmethod
    def alignment_bounds(rects):
        bounds = [[], []]
        for x, y, width, height, angle, *_ in rects:
            c, s = abs(math.cos(math.radians(angle))), abs(math.sin(math.radians(angle)))
            for axis, center, radius in ((0, x, (c*width+s*height)/2),
                                         (1, y, (s*width+c*height)/2)):
                bounds[axis].extend((center-radius, center+radius))
        return [(min(edges), (min(edges)+max(edges))/2, max(edges)) for edges in bounds]

    def snap_translation(self, rects, *, bypass=False):
        self.snap_guides.clear()
        if bypass or not self.snap.get():
            return (0, 0)
        targets = [{extent*step/4 for step in range(5)} for extent in self.item["size"]]
        for index, layer in enumerate(self.item["layers"]):
            if not layer.get("visible", True):
                continue
            candidates = layer["windows"] if layer["kind"] == "photos" else [layer["rect"]]
            for candidate in candidates:
                if any(candidate is rect for rect in rects):
                    continue
                for axis, anchors in enumerate(self.alignment_bounds([candidate])):
                    targets[axis].update(anchors)
        offset = [0, 0]
        tolerance = layout_pixels(self.canvas)(14)
        for axis, anchors in enumerate(self.alignment_bounds(rects)):
            distance, target = min((abs(end-start), end) for start in anchors for end in targets[axis])
            if distance*self.scale <= tolerance:
                start = min(anchors, key=lambda value: abs(target-value))
                offset[axis] = target-start
                self.snap_guides[axis] = target
                for rect in rects:
                    rect[axis] += offset[axis]
        return tuple(offset)

    def finish_drag(self, event):
        if self.pan_drag is not None:
            return self.finish_pan(event)
        self.transform = self.resize_drag = None
        self.drag = None
        self.snap_offset = (0, 0)
        self.snap_guides.clear()
        if self.drag_properties_pending:
            self.drag_properties_pending = False
            self.draw_layers()
            self.show_properties()
        elif self.multi_selection:
            self.show_properties()
        elif self.optimizations["preview_keep_controls"]:
            self.sync_transform_fields()
        else:
            self.show_properties()
        self.settle_preview()

    def start_transform(self, event, *, rotate=False):
        self.transform = None
        if self.selection_locked() or not hasattr(self, "origin"):
            return
        x, y = self.origin
        rects = self.selection_rects()
        if self.multi_selection:
            cx, cy = (axis[1] for axis in self.alignment_bounds(rects))
        else:
            cx = sum(rect[0] for rect in rects)/len(rects)
            cy = sum(rect[1] for rect in rects)/len(rects)
        dx, dy = (event.x-x)/self.scale-cx, (event.y-y)/self.scale-cy
        distance = math.hypot(dx, dy)
        if distance >= 2:
            self.remember()
            self.transform = (cx, cy, distance, math.atan2(dy, dx), deepcopy(rects), rotate or bool(event.state & 1))

    def transform_drag(self, event):
        if not getattr(self, "transform", None):
            return
        cx, cy, distance, angle, original, rotate = self.transform
        x, y = self.origin
        dx, dy = (event.x-x)/self.scale-cx, (event.y-y)/self.scale-cy
        factor = 1 if rotate else max(.05, min(10, math.hypot(dx, dy)/distance))
        delta = math.atan2(dy, dx)-angle if rotate else 0
        self.transform_selection(original, (cx, cy), factor, delta)

    def transform_selection(self, original, center, factor, angle, *, shift=(0, 0)):
        if self.multi_selection:
            self.group_preview_transform = original, center, factor, angle, tuple(shift)
        cx, cy = center
        c, s = math.cos(angle), math.sin(angle)
        for rect, prev in zip(self.selection_rects(), original, strict=True):
            u, v = (prev[0]-cx)*factor, (prev[1]-cy)*factor
            rect[:5] = [cx+u*c-v*s+shift[0], cy+u*s+v*c+shift[1],
                        prev[2]*factor, prev[3]*factor, prev[4]+math.degrees(angle)]
        self.sync_transform_fields()
        self.queue_canvas_paint()

    def finish_transform(self, event):
        self.finish_drag(event)

    def start_resize(self, index, u, v):
        layer = self.item["layers"][self.selected]
        rects = self.rects(layer)
        self.remember()
        self.resize_drag = index, u, v, deepcopy(rects), layer["kind"] == "photos" or layer.get("aspect", True)

    def resize_motion(self, event):
        index, u, v, original, locked_ratio = self.resize_drag
        cx, cy, w, h, angle = original[index][:5]
        theta = math.radians(angle)
        c, s = math.cos(theta), math.sin(theta)
        x, y = self.origin
        dx, dy = (event.x-x)/self.scale-cx, (event.y-y)/self.scale-cy
        local_x, local_y = c*dx+s*dy, -s*dx+c*dy
        sx = max(.02, .5 + u*local_x/w) if u else 1
        sy = max(.02, .5 + v*local_y/h) if v else 1
        if locked_ratio:
            sx = sy = (sx+sy)/2 if u and v else sx if u else sy
        shift_x, shift_y = u*w*(sx-1)/2, v*h*(sy-1)/2
        anchor_x, anchor_y = cx+c*shift_x-s*shift_y, cy+s*shift_x+c*shift_y
        for rect, previous in zip(self.rects(self.item["layers"][self.selected]), original, strict=True):
            rect[:4] = [anchor_x+(previous[0]-cx)*sx, anchor_y+(previous[1]-cy)*sy,
                        previous[2]*sx, previous[3]*sy]
        self.sync_transform_fields()
        self.queue_canvas_paint()

    def sync_transform_fields(self):
        if not self.transform_fields:
            return
        rect = self.rects(self.item["layers"][self.selected])[0]
        for index, entry in enumerate(self.transform_fields):
            if entry is None:
                continue
            value = rect[index] - self.transform_origin(index)
            entry.delete(0, "end")
            entry.insert(0, f"{value:.1f}")

    def transform_origin(self, index):
        return self.item["size"][index] / 2 if index in (0, 1) else 0

    def rects(self, layer):
        if layer["kind"] == "image":
            return [layer["rect"]]
        return layer["windows"] if layer.get("linked", True) else [layer["windows"][self.role]]

    def flag(self, layer, key, default=False):
        self.remember()
        layer[key] = not layer.get(key, default)
        self.update()

    def reset_layer(self, layer):
        self.remember()
        if layer["kind"] == "photos":
            layer["windows"] = model.default_template(self.item["size"], layer["windows"][0][-1])["layers"][0]["windows"]
        else:
            with Image.open(layer["path"]) as source:
                layer["rect"] = self.image_layer(layer["path"], source.size)["rect"]
            for key in ("opacity", "flip_x", "flip_y", "asset_blur", "background_blur",
                        "stroke", "stroke_color", "stroke_width", "stroke_scope", "stroke_position",
                        "shadow", "shadow_color", "shadow_x", "shadow_y", "shadow_blur", "shadow_opacity", "shadow_density",
                        "shadow_angle", "shadow_distance", "shadow_spread", "shadow_size"):
                layer.pop(key, None)
        self.update()

    def layout(self, layer, horizontal=False):
        self.remember()
        w, h = self.item["size"]
        ratio = layer["windows"][0][-1]
        width = min(w*(.43 if horizontal else .8), h*.37*ratio)
        layer["windows"] = [[w*f if horizontal else w/2, h/2 if horizontal else h*f, width,
                              width/ratio, 0, ratio] for f in (.27, .73)]
        self.update()

    def swap(self):
        self.remember()
        model.photo_layer(self.item)["windows"].reverse()
        self.update()

    def ratio(self, layer, ratio):
        self.remember()
        for rect in layer["windows"]:
            rect[3], rect[-1] = rect[2]/ratio, ratio
        self.update()

    def modify(self, layer, index, entry):
        try:
            value = float(entry.get())
            if not -50000 <= value <= 50000 or (index in (2, 3) and value <= 0):
                raise ValueError
        except ValueError:
            self.sync_transform_fields()
            return
        original = self.rects(layer)[0][index] - self.transform_origin(index)
        if entry.get().strip() != f"{original:.1f}":
            self.apply_transform_value(layer, index, value)

    def apply_transform_value(self, layer, index, value, *, record=True):
        rects = self.rects(layer)
        value += self.transform_origin(index)
        old = rects[0][index]
        if value == old or layer.get("locked"):
            return
        if record:
            self.remember()
        for rect in rects:
            if index in (2, 3):
                factor = value/old
                rect[index] *= factor
                if layer["kind"] == "photos" or layer.get("aspect", True):
                    rect[5-index] *= factor
            else:
                rect[index] += value-old
        self.sync_transform_fields()
        self.queue_canvas_paint()

    def bind_transform_scrub(self, layer, index, *handles):
        bind_numeric_scrub(handles, lambda: self.rects(layer)[0][index] - self.transform_origin(index),
                           lambda value: self.apply_transform_value(layer, index, value, record=False),
                           minimum=.1 if index in (2, 3) else -50000, maximum=50000,
                           begin=self.remember, finish=self.settle_preview)

    def show_properties(self):
        self.rebuild_properties()
        scroll_tag = f"SidebarScroll:{self.properties_viewport}"

        def forward_scroll(widget):
            widget.bindtags((scroll_tag, *filter(lambda tag: tag != scroll_tag, widget.bindtags())))
            for child in widget.winfo_children():
                forward_scroll(child)

        forward_scroll(self.properties)

    def rebuild_properties(self):
        panel = self.properties
        if self.canvas_color_picker is not None:
            self.canvas_color_picker.cancel()
        self.transform_fields = []
        for child in panel.winfo_children():
            child.destroy()

        if self.importing:
            self.show_import_properties(panel)
            return
        if self.canvas_settings:
            self.show_canvas_properties(panel)
            return
        self.canvas_settings_button.state(["!selected"])
        layer = self.item["layers"][self.selected]
        if self.multi_selection:
            self.show_multi_properties(panel)
        elif layer["kind"] != "photos":
            self.show_asset_properties(panel, layer)
        elif layer.get("locked"):
            ttk.Label(panel, text="照片模板  ·  已锁定", style="Notice.TLabel").pack(anchor="w")
        else:
            self.show_photo_properties(panel, layer)

    def show_multi_properties(self, panel):
        layers = self.selected_layers()
        includes_photos = any(layer["kind"] == "photos" for layer in layers)
        locked = self.selection_locked()
        original = deepcopy(self.selection_rects())
        bounds = self.alignment_bounds(original)
        center = tuple(axis[1] for axis in bounds)
        template_note = " · 含照片模板" if includes_photos else ""
        ttk.Label(panel, text="多选图层", style="Notice.Section.TLabel").pack(anchor="w")
        ttk.Label(panel, text=f"已选 {len(layers)} 个图层{template_note}", style="Notice.TLabel").pack(anchor="w")

        def heading(text):
            ttk.Separator(panel, style="Design.TSeparator").pack(fill="x", pady=layout_units(10))
            ttk.Label(panel, text=text, style="Notice.Section.TLabel").pack(anchor="w", pady=layout_units((2, 5)))

        def row():
            frame = ttk.Frame(panel, style="Notice.TFrame")
            frame.pack(fill="x", pady=layout_units(3))
            return frame

        def action(parent, title, command, *, enabled=True, side="left"):
            button = RoundedAction(parent, text=title, command=command, style="Photo.Outline.TButton",
                                   capsule=True, state="normal" if enabled else "disabled", height=30)
            button.pack(side=side, fill="x", expand=True, padx=layout_units(2))
            return button

        def slider(title, initial, minimum, maximum, suffix, changed, *, enabled=True):
            line = row()
            ttk.Label(line, text=title, style="Notice.TLabel").pack(side="left")
            value = ttk.Label(line, text=f"{initial:g}{suffix}", style="Notice.TLabel")
            value.pack(side="right")
            track = CanvasScale(panel, from_=minimum, to=maximum, wide_track=True,
                                variable=tk.DoubleVar(panel, value=initial))
            track.pack(fill="x")
            track.state(["!disabled" if enabled else "disabled"])

            def change(raw):
                position = float(raw)
                if not track.pressed:
                    self.remember()
                changed(position)
                if not track.pressed:
                    self.settle_preview()
                value.configure(text=f"{position:.0f}{suffix}")

            def begin(event):
                if enabled:
                    self.remember()
                return track.drag(event)

            def finish(event):
                track.release(event)
                self.settle_preview()
                return "break"

            track.command = change
            track.bind("<ButtonPress-1>", begin)
            track.bind("<ButtonRelease-1>", finish)
            return track, value

        heading("变换")

        def set_mode(independent):
            self.multi_transform_independent = independent
            self.show_properties()

        switch = SegmentedSwitch(panel, ("整体", "分别"), set_mode, secondary=True, width=108, compact=True)
        switch.select(self.multi_transform_independent)
        switch.pack(anchor="w")
        if self.multi_transform_independent:
            self.show_independent_transform(panel, layers, locked)
        else:
            shift = [0.0, 0.0]
            factor, angle = 1.0, 0.0
            fields = []

            def values():
                extent = [high-low for low, _, high in self.alignment_bounds(self.selection_rects())]
                return [center[i]+shift[i]-self.transform_origin(i) for i in range(2)] + extent

            def apply():
                self.transform_selection(original, center, factor, math.radians(angle), shift=shift)
                for field, value in zip(fields, values(), strict=True):
                    field.delete(0, "end")
                    field.insert(0, f"{value:.1f}")

            def set_value(index, value):
                nonlocal factor
                if index < 2:
                    shift[index] = value + self.transform_origin(index) - center[index]
                else:
                    factor = max(.05, min(4, factor * value / values()[index]))
                    scale_track.variable.set(factor * 100)
                    scale_label.configure(text=f"{factor * 100:.0f}%")
                apply()

            def commit(index, field):
                current = values()[index]
                try:
                    value = float(field.get())
                except ValueError:
                    value = current
                if math.isfinite(value) and (-50000 if index < 2 else .1) <= value <= 50000 and abs(value-current) > .05:
                    self.remember()
                    set_value(index, value)
                    self.settle_preview()
                else:
                    field.delete(0, "end")
                    field.insert(0, f"{current:.1f}")

            position, dimensions = row(), row()
            for i, (caption, value) in enumerate(zip(("X", "Y", "W", "H"), values(), strict=True)):
                cell = ttk.Frame(position if i < 2 else dimensions, style="Notice.TFrame")
                cell.pack(side="left", fill="x", expand=True, padx=layout_units(2))
                handle = ttk.Label(cell, text=caption, style="Notice.TLabel")
                handle.pack(anchor="w")
                field = RoundedEntry(cell, width=1, capsule=True)
                field.insert(0, f"{value:.1f}")
                field.pack(fill="x")
                fields.append(field)
                if locked:
                    field.state(["disabled"])
                else:
                    field.bind_commit(lambda i=i, field=field: commit(i, field))
                    bind_numeric_scrub((handle,), lambda i=i: values()[i], lambda value, i=i: set_value(i, value),
                                       minimum=-50000 if i < 2 else .1, maximum=50000,
                                       begin=self.remember, finish=self.settle_preview)

            def scale(value):
                nonlocal factor
                factor = value / 100
                apply()

            def rotate(value):
                nonlocal angle
                angle = value
                apply()

            scale_track, scale_label = slider("整体缩放", 100, 5, 400, "%", scale, enabled=not locked)
            slider("旋转", 0, -180, 180, "°", rotate, enabled=not locked)

        def center_selection():
            self.remember()
            for axis, (_, middle, _) in enumerate(self.alignment_bounds(self.selection_rects())):
                delta = self.transform_origin(axis) - middle
                for rect in self.selection_rects():
                    rect[axis] += delta
            self.update()

        action(row(), "居中对齐", center_selection, enabled=not locked)
        if locked:
            ttk.Label(panel, text="请先解锁选中的图层再进行变换。", style="Notice.TLabel").pack(anchor="w")

        heading("外观")
        if includes_photos:
            ttk.Label(panel, text="所选图层包含照片模板，批量外观属性不可用。", style="Notice.TLabel",
                      wraplength=layout_units(230)).pack(anchor="w")
            return

        if locked:
            ttk.Label(panel, text="请先解锁选中的图层再编辑外观。", style="Notice.TLabel").pack(anchor="w")
            return
        self.show_layer_appearance(panel, layers)

    def show_independent_transform(self, panel, layers, locked):
        groups = [layer["windows"] if layer["kind"] == "photos" else [layer["rect"]] for layer in layers]
        fields = []
        snapshots = []
        initial = 0.0

        def parameters(rects):
            (left, x, right), (top, y, bottom) = self.alignment_bounds(rects)
            if len(rects) == 1:
                w, h = rects[0][2:4]
            else:
                w, h = right-left, bottom-top
            return x-self.transform_origin(0), y-self.transform_origin(1), w, h, rects[0][4]

        def shown(index):
            values = [parameters(rects)[index] for rects in groups]
            if not all(abs(value-values[0]) < .05 for value in values):
                return "—"
            suffix = "°" if index == 4 else ""
            return f"{values[0]:.1f}{suffix}"

        def refresh():
            for index, field in enumerate(fields):
                field.delete(0, "end")
                field.insert(0, shown(index))

        def apply(index, value, before, *, delta=False):
            for rects, previous in zip(groups, before, strict=True):
                values = parameters(previous)
                target = value + values[index] if delta else value
                if index in (2, 3):
                    target = max(.1, target)
                cx, cy = (axis[1] for axis in self.alignment_bounds(previous))
                factor = target / values[index] if index in (2, 3) else 1
                angle = math.radians(target-values[index]) if index == 4 else 0
                c, s = math.cos(angle), math.sin(angle)
                for rect, old in zip(rects, previous, strict=True):
                    x, y = (old[0]-cx)*factor, (old[1]-cy)*factor
                    rect[:5] = [
                        cx+x*c-y*s + (target-values[0] if index == 0 else 0),
                        cy+x*s+y*c + (target-values[1] if index == 1 else 0),
                        old[2]*factor, old[3]*factor, old[4]+math.degrees(angle),
                    ]
            refresh()
            self.queue_canvas_paint()

        def submit(index, field):
            text = field.get().strip()
            if text != shown(index):
                try:
                    value = float(text.removesuffix("°"))
                except ValueError:
                    value = float("nan")
                if math.isfinite(value) and (-50000 if index not in (2, 3) else .1) <= value <= 50000:
                    self.remember()
                    apply(index, value, deepcopy(groups))
                    self.settle_preview()
                    return
            refresh()

        def begin(index):
            nonlocal snapshots, initial
            self.remember()
            snapshots = deepcopy(groups)
            initial = parameters(snapshots[0])[index]

        for index, caption in enumerate(("X", "Y", "W", "H", "旋转角度")):
            if index % 2 == 0:
                row = ttk.Frame(panel, style="Notice.TFrame")
                row.pack(fill="x", pady=layout_units(3))
            cell = ttk.Frame(row, style="Notice.TFrame")
            cell.pack(side="left", fill="x", expand=True, padx=layout_units(2))
            handle = ttk.Label(cell, text=caption, style="Notice.TLabel")
            handle.pack(anchor="w")
            field = RoundedEntry(cell, width=1, capsule=True)
            field.insert(0, shown(index))
            field.pack(fill="x")
            fields.append(field)
            if locked:
                field.state(["disabled"])
            else:
                field.bind_commit(lambda i=index, field=field: submit(i, field))
                bind_numeric_scrub((handle,), lambda i=index: parameters(groups[0])[i],
                                   lambda value, i=index: apply(i, value-initial, snapshots, delta=True),
                                   minimum=.1 if index in (2, 3) else -50000, maximum=50000,
                                   begin=lambda i=index: begin(i), finish=self.settle_preview)

    def show_photo_properties(self, panel, layer):
        def row(parent):
            line = ttk.Frame(parent, style="Notice.TFrame")
            line.pack(fill="x")
            return line

        def label(parent, text):
            return ttk.Label(parent, text=text, style="Notice.TLabel")

        def section(title):
            ttk.Separator(panel, style="Design.TSeparator").pack(fill="x", pady=layout_units((10, 8)))
            collapsed = title in self.collapsed_photo_sections

            def toggle():
                if collapsed:
                    self.collapsed_photo_sections.remove(title)
                else:
                    self.collapsed_photo_sections.add(title)
                self.show_properties()

            header = row(panel)
            heading = label(header, title)
            heading.configure(style="Notice.Section.TLabel")
            heading.pack(side="left")
            RoundedAction(header, text="⌄" if collapsed else "⌃", command=toggle,
                          style="Ghost.TButton", height=24, min_width=24).pack(side="right")
            return not collapsed

        def segments(title, choices, index, action):
            label(panel, title).pack(anchor="w", pady=layout_units((7, 3)))
            switch = SegmentedSwitch(panel, choices, action, secondary=True, width=108, compact=True)
            switch.select(index)
            switch.pack(anchor="w")

        title = row(panel)
        label(title, "照片模板").pack(side="left")
        reset = RoundedAction(title, text="↶", command=lambda: self.reset_layer(layer),
                              style="Ghost.TButton", height=26, min_width=32)
        reset.pack(side="right")
        tip = Tooltip(reset)
        reset.bind("<Enter>", lambda _: tip.set("重置变换"), add=True)
        linked = layer.get("linked", True)
        if section("布局"):
            first, second = layer["windows"]
            aspect = self.rects(layer)[0][-1]
            horizontal = abs(second[0] - first[0]) > abs(second[1] - first[1])
            segments("照片比例", ("4:3", "16:9"), abs(aspect - 16/9) < abs(aspect - 4/3),
                     lambda wide: self.ratio(layer, 16/9 if wide else 4/3))
            segments("排列方式", ("上下", "左右"), horizontal, lambda across: self.layout(layer, across))
            segments("调整方式", ("联动", "独立"), not linked,
                     lambda _: self.flag(layer, "linked", True))
            if not linked:
                segments("编辑对象", ("截图", "实拍"), self.role, lambda _: self.toggle_role())

            gap = self.photo_gap(layer)
            gap_row = row(panel)
            gap_row.pack_configure(pady=layout_units((12, 5)))
            label(gap_row, "照片间距").pack(side="left")
            amount = label(gap_row, f"{gap:.0f} px")
            amount.pack(side="right")
            slider = CanvasScale(panel, from_=0, to=max(gap, max(self.item["size"])/2),
                                variable=tk.DoubleVar(panel, value=gap), wide_track=True)
            slider.pack(fill="x")

            def change_gap(value):
                gap = float(value)
                if abs(gap - self.photo_gap(layer)) < 1e-6:
                    return
                if not slider.pressed:
                    self.remember()
                self.set_photo_gap(layer, gap)
                amount.configure(text=f"{gap:.0f} px")

            def begin_gap(event):
                self.remember()
                return slider.drag(event)

            slider.command = change_gap
            slider.bind("<ButtonPress-1>", begin_gap)
            photo_actions = row(panel)
            photo_actions.pack_configure(pady=layout_units((6, 0)))
            stacking = "实拍置前" if layer.get("reference_front") else "截图置前"
            for column, (title, command) in enumerate((
                ("⇆ 交换位置", self.swap), (stacking, lambda: self.flag(layer, "reference_front")),
            )):
                photo_actions.columnconfigure(column, weight=1, uniform="photo_actions")
                RoundedAction(photo_actions, text=title, command=command, height=30,
                              style="Photo.Outline.TButton", capsule=True).grid(
                    row=0, column=column, sticky="ew", padx=layout_units((0, 4) if column == 0 else (4, 0)))

        if section("变换"):
            label(panel, "整体变换" if linked else ("实拍变换" if self.role else "截图变换")).pack(
                anchor="w", pady=layout_units((5, 3)))
            rect = self.rects(layer)[0]
            fields = row(panel)
            for column in (0, 1):
                fields.columnconfigure(column, weight=1, uniform="transform")
            for index, caption in enumerate(("X", "Y", "W", "H", "旋转角度")):
                cell = ttk.Frame(fields, style="Notice.TFrame")
                cell.grid(row=index//2, column=index%2, sticky="ew", columnspan=2 if index == 4 else 1,
                          padx=layout_units((0, 4) if index < 4 and index % 2 == 0 else 0),
                          pady=layout_units((4, 1)))
                handle = label(cell, caption)
                handle.pack(anchor="w", pady=layout_units((0, 2)))
                self.bind_transform_scrub(layer, index, handle)
                entry = RoundedEntry(cell, width=1, capsule=True)
                entry.insert(0, f"{rect[index] - self.transform_origin(index):.1f}")
                entry.pack(fill="x")
                entry.bind_commit(lambda i=index, e=entry: self.modify(layer, i, e))
                self.transform_fields.append(entry)

    def show_asset_properties(self, panel, layer, *, selection=None, header=None, sections=None):
        surface = "Design.Surface" if selection is not None else "Notice"
        heading = "Design.Surface.Section.TLabel" if selection is not None else "Section.TLabel"

        def row(parent):
            line = ttk.Frame(parent, style=f"{surface}.TFrame")
            line.pack(fill="x", pady=layout_units(3))
            return line

        def label(parent, text, side="left"):
            widget = ttk.Label(parent, text=text, style=f"{surface}.TLabel")
            widget.pack(side=side, padx=layout_units(3))
            return widget

        def section(container, title):
            ttk.Separator(container, style="Design.TSeparator").pack(fill="x", pady=layout_units(8))
            bar = row(container)
            label(bar, title).configure(style=heading)
            collapsed = title in self.collapsed_asset_sections

            def toggle():
                if collapsed:
                    self.collapsed_asset_sections.remove(title)
                else:
                    self.collapsed_asset_sections.add(title)
                self.show_properties()

            RoundedAction(bar, text="⌄" if collapsed else "⌃", command=toggle, style="Ghost.TButton",
                          height=24, min_width=26).pack(side="right")
            return not collapsed

        name = row(panel) if header is None else header
        locked = layer.get("locked")
        if not locked:
            reset = RoundedAction(name, text="↶", command=lambda: self.reset_layer(layer),
                                  style="Ghost.TButton", height=26, min_width=28)
            reset.pack(side="right")
            tip = Tooltip(reset)
            reset.bind("<Enter>", lambda _: tip.set("重置素材"), add=True)
        title = f"已选 {len(selection)} 个图层" if selection and len(selection) > 1 else layer["name"]
        name_label = ttk.Label(name, text="▧  " + title, style=f"{surface}.TLabel",
                               wraplength=layout_units(240))
        name_label.pack(side="left", fill="x", expand=True)
        if not locked and (not selection or len(selection) == 1):
            name_label.configure(cursor="xterm", takefocus=True)
            name_label.bind("<Button-1>", self.edit_asset_name)
            name_label.bind("<Return>", self.edit_asset_name)
        self.asset_name_label = name_label
        if layer.get("locked"):
            return

        transform, appearance = sections if sections is not None else (panel, panel)
        if section(transform, "变换"):
            self.show_asset_transform(transform, layer)

        if section(appearance, "外观"):
            self.show_layer_appearance(appearance, selection or [layer])

    def show_asset_transform(self, panel, layer):
        def row(parent):
            line = ttk.Frame(parent, style="Notice.TFrame")
            line.pack(fill="x", pady=layout_units(3))
            return line

        def label(parent, text, side="left"):
            widget = ttk.Label(parent, text=text, style="Notice.TLabel")
            widget.pack(side=side, padx=layout_units(3))
            return widget

        self.transform_fields = [None] * 5
        rect = layer["rect"]

        def transform_field(line, title, index, unit):
            caption = label(line, title)
            suffix = label(line, unit, side="right")
            self.bind_transform_scrub(layer, index, caption, suffix)
            entry = RoundedEntry(line, width=1 if index < 4 else 6)
            entry.insert(0, f"{rect[index] - self.transform_origin(index):.1f}")
            entry.pack(side="left" if index < 4 else "right", fill="x", expand=index < 4)
            entry.bind_commit(lambda: self.modify(layer, index, entry))
            self.transform_fields[index] = entry

        for index in (0, 2):
            pair = row(panel)
            for column, title in enumerate(("XY", "WH")[index//2]):
                pair.columnconfigure(column, weight=1, uniform="asset-transform")
                cell = ttk.Frame(pair, style="Notice.TFrame")
                cell.grid(row=0, column=column, sticky="ew", padx=layout_units(2))
                transform_field(cell, title, index+column, "px")

        aspect = ttk.Checkbutton(panel, text="锁定宽高比", command=lambda: self.flag(layer, "aspect", True))
        aspect.state(["selected"] if layer.get("aspect", True) else ["!selected"])
        aspect.pack(anchor="w", pady=layout_units(3))
        transform_field(row(panel), "旋转角度", 4, "°")
        flips = row(panel)
        for column, (title, key) in enumerate((("◫ 水平翻转", "flip_x"), ("⬒ 垂直翻转", "flip_y"))):
            flips.columnconfigure(column, weight=1, uniform="flip")
            RoundedAction(flips, text=title, command=lambda k=key: self.flag(layer, k)).grid(
                row=0, column=column, sticky="ew", padx=layout_units(2))
        RoundedAction(panel, text="⛶ 画布居中", command=lambda: self.center_layer(layer)).pack(
            fill="x", pady=layout_units(3))


    def show_layer_appearance(self, panel, layers):
        layer = layers[0]

        def row(parent):
            line = ttk.Frame(parent, style="Notice.TFrame")
            line.pack(fill="x", pady=layout_units(3))
            return line

        def label(parent, text, side="left"):
            widget = ttk.Label(parent, text=text, style="Notice.TLabel")
            widget.pack(side=side, padx=layout_units(3))
            return widget

        def apply(key, value):
            for target in layers:
                target[key] = value

        def differs(key, value, default):
            return any(target.get(key, default) != value for target in layers)

        def enabled(key):
            return all(target.get(key, False) for target in layers)

        def toggle(key):
            self.remember()
            apply(key, not enabled(key))
            self.update()

        def set_value(key, value):
            self.remember()
            apply(key, value)
            self.settle_preview()

        def number(parent, title, key, default, low, high, unit, *, slider=False, hint=""):
            line = row(parent)
            caption = label(line, title + ("  ⓘ" if hint else ""))
            if hint:
                tip = Tooltip(caption)
                caption.bind("<Enter>", lambda _: tip.set(hint), add=True)
            suffix = label(line, unit, side="right")
            field = RoundedEntry(line, width=6)
            field.pack(side="right")

            def show(value):
                field.delete(0, "end")
                field.insert(0, f"{value:g}")

            def submit():
                current = layer.get(key, default)
                try:
                    value = float(field.get())
                    if not low <= value <= high:
                        raise ValueError
                except ValueError:
                    value = min(high, max(low, current))
                if value != current:
                    set_value(key, value)
                    if slider:
                        scale.variable.set(value)
                show(value)

            initial = min(high, max(low, layer.get(key, default)))
            show(initial)
            field.bind_commit(submit)
            if slider:
                def slide(amount):
                    value = round(float(amount))
                    if differs(key, value, default):
                        apply(key, value)
                        show(value)
                        self.queue_canvas_paint()

                scale = CanvasScale(parent, from_=low, to=high, command=slide)
                scale.variable.set(initial)
                scale.pack(fill="x")

                def start(event):
                    self.remember()
                    return scale.drag(event)

                scale.bind("<ButtonPress-1>", start)

                def release(event):
                    scale.release(event)
                    self.settle_preview()
                    return "break"

                scale.bind("<ButtonRelease-1>", release)

                def key_step(command):
                    self.remember()
                    result = command()
                    self.settle_preview()
                    return result

                for key_name, delta in (("Left", -1), ("Right", 1), ("Down", -1), ("Up", 1)):
                    scale.bind(f"<{key_name}>", lambda _, step=delta: key_step(lambda: scale.increment(step)))
                scale.bind("<Home>", lambda _: key_step(lambda: scale.key_set(low)))
                scale.bind("<End>", lambda _: key_step(lambda: scale.key_set(high)))

            def scrub(value):
                apply(key, value)
                show(value)
                if slider:
                    scale.variable.set(value)
                self.queue_canvas_paint()

            bind_numeric_scrub((caption, suffix), lambda: layer.get(key, default), scrub,
                               minimum=low, maximum=high, begin=self.remember, finish=self.settle_preview)

        def effect_color(key, default):
            line = row(panel)
            label(line, "颜色")
            field = RoundedEntry(line, width=9)
            field.pack(side="right")
            swatch = tk.Canvas(line, width=layout_units(21), height=layout_units(21),
                               highlightthickness=1, highlightbackground="#45494e", cursor="hand2", takefocus=True)
            swatch.pack(side="right", padx=layout_units(4))

            def show(value):
                swatch.configure(background=value)
                field.delete(0, "end")
                field.insert(0, value.upper())

            def submit():
                if self.canvas_color_picker is not None:
                    return
                current = layer.get(key, default)
                value = "#" + field.get().strip().removeprefix("#").lower()
                if HEX_COLOR.fullmatch(value) and value != current.lower():
                    set_value(key, value)
                    current = value
                show(current)

            def choose(_):
                if self.canvas_color_picker is not None:
                    return
                submit()
                current = layer.get(key, default)

                def preview(value):
                    self.effect_color_preview = tuple(layers), key, value
                    show(value)
                    self.queue_canvas_paint()

                def finish(value):
                    self.canvas_color_picker = None
                    self.effect_color_preview = None
                    if value and differs(key, value, default):
                        self.remember()
                        apply(key, value)
                    show(layer.get(key, default))
                    self.settle_preview()

                self.canvas_color_picker = ColorPicker(self.window, swatch, current, preview, finish,
                                                       floating=True, title="素材效果颜色")

            show(layer.get(key, default))
            field.bind_commit(submit)
            swatch.bind("<Button-1>", choose)
            swatch.bind("<space>", choose)

        def options(title, key, choices, default):
            label(row(panel), title)
            line = row(panel)
            current = layer.get(key, default)
            selected = tk.StringVar(line, current if current in choices else default)
            for choice in choices:
                ttk.Radiobutton(line, text=choice, value=choice, variable=selected,
                                command=lambda: set_value(key, selected.get())).pack(side="left")

        number(panel, "不透明度", "opacity", 100, 0, 100, "%", slider=True)
        number(panel, "素材模糊", "asset_blur", 0, 0, model.MAX_ASSET_BLUR, "px", slider=True,
               hint="模糊当前素材及其边缘")
        for key, title in (("stroke", "描边"), ("shadow", "投影")):
            ttk.Separator(panel, style="Design.TSeparator").pack(fill="x", pady=layout_units(8))
            self.aspect_switch(panel, lambda k=key: enabled(k),
                               lambda k=key: toggle(k), title)
            if not enabled(key):
                continue
            if key == "stroke":
                effect_color("stroke_color", "#FFFFFF")
                number(panel, "宽度", "stroke_width", 2, 0, 100, "px")
                options("描边范围", "stroke_scope", ("全部轮廓", "仅外轮廓"), "全部轮廓")
                options("描边位置", "stroke_position", ("内侧", "居中", "外侧"), "外侧")
            else:
                effect_color("shadow_color", "#000000")
                shadow_fields = row(panel)
                angle, distance, spread, size = model.shadow_geometry(layer)
                settings = (("角度", "shadow_angle", round(angle, 1), -180, 180, "°"),
                            ("距离", "shadow_distance", round(distance, 1), 0, 750, "px"),
                            ("扩展", "shadow_spread", spread, 0, 100, "px"),
                            ("大小", "shadow_size", size, 0, 100, "px"))
                for index, setting in enumerate(settings):
                    column = index % 2
                    shadow_fields.columnconfigure(column, weight=1, uniform="shadow")
                    cell = ttk.Frame(shadow_fields, style="Notice.TFrame")
                    cell.grid(row=index//2, column=column, sticky="ew", padx=layout_units(2))
                    number(cell, *setting)
                number(panel, "不透明度", "shadow_opacity", 50, 0, 100, "%", slider=True)

    def show_import_properties(self, panel):
        style = ttk.Style(panel)
        bg = style.lookup("Notice.TFrame", "background")
        card_bg = style.lookup("TButton", "background") or bg
        fg = style.lookup("TLabel", "foreground")
        muted = style.lookup("Muted.TLabel", "foreground") or fg
        px = layout_pixels(panel)

        def text(parent, value, *, color=fg, bold=False, background=bg):
            widget = tk.Label(parent, text=value, background=background, foreground=color,
                              font=style.lookup("Section.TLabel" if bold else "TLabel", "font"),
                              anchor="w", justify="left", wraplength=px(240))
            widget.pack(fill="x", pady=layout_units((2, 2)))

        def divider():
            ttk.Separator(panel, style="Design.TSeparator").pack(fill="x", pady=layout_units(9))

        text(panel, "背景模板", bold=True)
        text(panel, self.background.name if self.background else "请选择背景 PNG")
        if not self.background and not self.errors:
            return
        if self.background:
            w, h = self.item["size"]
            text(panel, f"{w} × {h} · PNG", color=muted)
        divider()
        if self.errors:
            text(panel, "× 识别失败", color="#f27987", bold=True)
            text(panel, self.errors, color=muted)
            return
        warning = getattr(self, "warning", "")
        text(panel, "△ 存在提醒" if warning else "✓ 识别成功",
             color="#efbb67" if warning else "#79d6ad", bold=True)
        if warning:
            text(panel, warning, color=muted)
        roles = ("动画截图", "实拍照片")
        for index, (title, rect) in enumerate(zip(roles, model.photo_layer(self.item)["windows"], strict=True)):
            card = tk.Frame(panel, background=card_bg, padx=px(8), pady=px(8))
            card.pack(fill="x", pady=layout_units(4))
            thumbnail = tk.Canvas(card, width=px(56), height=px(37), background=card_bg, highlightthickness=0)
            thumbnail.pack(side="left", padx=layout_units((0, 8)))
            photo = self.photos[index]
            if photo is not None:
                preview = photo.copy()
                preview.thumbnail((px(56), px(37)))
                thumbnail.picture = ImageTk.PhotoImage(preview, master=thumbnail)
                thumbnail.create_image(px(28), px(18), image=thumbnail.picture)
            else:
                thumbnail.create_rectangle(1, 1, px(55), px(36), outline="", fill="#58677c")
            info = tk.Frame(card, background=card_bg)
            info.pack(side="left", fill="x", expand=True)
            text(info, title, background=card_bg)
            ratio = "16:9" if rect[-1] > 1.5 else "4:3"
            text(info, f"{rect[2]:.0f} × {rect[3]:.0f} · {ratio}", color=muted, background=card_bg)
        RoundedAction(panel, text="⇅  交换照片位置", command=self.swap).pack(fill="x", pady=layout_units(6))
        divider()
        text(panel, "前景素材", bold=True)
        text(panel, "可选 · 显示在照片上方", color=muted)
        foreground = self.item["layers"][2:]
        if foreground:
            text(panel, foreground[0]["name"], color=muted)
        button = RoundedAction(panel, text="重选前景素材" if foreground else "+ 添加前景素材",
                               command=self.add_images, height=42)
        button.pack(fill="x", pady=layout_units((6, 0)))
        button.itemconfigure(button.shape, dash=(4, 3))

    def photo_gap(self, layer):
        first, second = layer["windows"]
        axis = int(abs(first[1]-second[1]) >= abs(first[0]-second[0]))
        return max(0, abs(first[axis]-second[axis])-(first[axis+2]+second[axis+2])/2)

    def set_photo_gap(self, layer, gap):
        first, second = layer["windows"]
        axis = int(abs(first[1]-second[1]) >= abs(first[0]-second[0]))
        mid = (first[axis]+second[axis])/2
        distance = (gap + (first[axis+2]+second[axis+2])/2)/2
        sign = 1 if second[axis] >= first[axis] else -1
        first[axis], second[axis] = mid-distance*sign, mid+distance*sign
        self.sync_transform_fields()
        self.paint()

    def center_layer(self, layer):
        self.remember()
        rects = layer["windows"] if layer["kind"] == "photos" else [layer["rect"]]
        for axis, extent in enumerate(self.item["size"]):
            center = sum(rect[axis] for rect in rects) / len(rects)
            for rect in rects:
                rect[axis] += extent / 2 - center
        self.update()

    def toggle_role(self):
        self.role = 1-self.role
        self.update()

    def copy_layer(self, layer):
        self.remember()
        self.selected += 1
        copy = deepcopy(layer)
        base = re.sub(r" 副本(?: [0-9]+)?$", "", layer["name"])
        names = {item["name"] for item in self.item["layers"] if item["kind"] == "image"}
        copy["name"] = f"{base} 副本"
        index = 2
        while copy["name"] in names:
            copy["name"] = f"{base} 副本 {index}"
            index += 1
        self.item["layers"].insert(self.selected, copy)
        self.update()

    def delete_layer(self):
        self.remember()
        self.item["layers"].pop(self.selected)
        self.selected = max(0, self.selected-1)
        self.update()

    def edit_asset_name(self, _=None):
        layer = self.item["layers"][self.selected]
        caption = self.asset_name_label
        if layer.get("locked") or not caption.winfo_manager():
            return "break"
        caption.pack_forget()
        entry = RoundedEntry(caption.master, width=1)
        entry.insert(0, layer["name"])
        entry.pack(side="left", fill="x", expand=True)
        for widget in (entry, entry.editor):
            widget.bindtags((f"SidebarScroll:{self.properties_viewport}", *widget.bindtags()))
        finished = False

        def close(save):
            nonlocal finished
            if finished:
                return "break"
            finished = True
            name = entry.get().strip()
            if save and name and name != layer["name"]:
                self.remember()
                layer["name"] = name
                self.draw_layers()
                caption.configure(text="▧  " + name)
            entry.after_idle(entry.destroy)
            entry.pack_forget()
            caption.pack(side="left", fill="x", expand=True)
            return "break"

        entry.bind_commit(lambda: close(True))
        entry.bind("<Escape>", lambda _: close(False))
        entry.focus_set()
        entry.selection_range(0, "end")
        return "break"

    def update(self):
        self.group_preview = self.group_preview_transform = None
        if not self.importing:
            self.draw_layers()
        self.show_properties()
        disabled = self.importing and (self.errors or not self.background)
        for button in (self.submit, self.save_copy):
            button.state(["disabled" if disabled else "!disabled"])
        self.update_canvas_status()
        self.paint()

    def update_canvas_status(self):
        w, h = self.item["size"]
        self.status.set(f"{len(self.item['layers'])} 个图层 · {w} × {h}" +
                        (" · 示例占位图" if not all(self.photos) else ""))

    def paint(self, *, interactive=False, settle=False, reuse=False, upgrade=False, immediate=False):
        canvas = self.canvas
        self.handles = []
        self.zoom_label.configure(text=f"{self.zoom:.0%}")
        bg, _ = canvas_colors(canvas)
        canvas.configure(background=bg)
        w, h = self.item["size"]
        viewport = canvas.winfo_width(), canvas.winfo_height()
        fit = max(.001, min((viewport[0]-20)/w, (viewport[1]-20)/h))
        self.scale = fit * self.zoom
        x = (viewport[0]-w*self.scale)/2+self.offset[0]
        y = (viewport[1]-h*self.scale)/2+self.offset[1]
        self.origin = x, y
        left, top = max(0, math.floor(x)), max(0, math.floor(y))
        right = min(viewport[0], math.ceil(x+w*self.scale))
        bottom = min(viewport[1], math.ceil(y+h*self.scale))
        if right <= left or bottom <= top:
            canvas.delete("all")
            return
        try:
            # Keep the composite at a viewport-based resolution. Zoom and pan
            # only resample the visible rectangle, regardless of layer count.
            base_scale = min(1, fit * 1.25, 2304 / max(w, h))
            item = self.item
            if self.effect_color_preview is not None:
                layers, effect, color = self.effect_color_preview
                targets = {id(layer) for layer in layers}
                item = {**item, "layers": [{**entry, effect: color} if id(entry) in targets else entry
                                           for entry in item["layers"]]}
            key = base_scale, repr(item), self.importing, self.errors, self.background
            self.display_key = key
            if self.render_pending is not None and self.render_pending[0] != key:
                self.render_pending = None
            draft_group = bool(interactive and self.multi_selection and not settle)
            use_stack = (interactive and not self.multi_selection and self.optimizations["preview_layer_stacks"]
                         and not self.importing and not self.canvas_settings)
            warming = (self.optimizations["preview_warm_stack"] and self.optimizations["preview_layer_stacks"]
                       and not self.importing and not self.canvas_settings and not settle
                       and min(viewport) > 40
                       and not self.multi_selection and self.pan_drag is None)
            stack = self.layer_stack_preview
            stack_scale = base_scale
            if warming:
                self.warm_stack(item, base_scale)
                if use_stack and stack.key != self.warm_target:
                    stack = self.draft_stack
                    stack_scale = min(base_scale, 550 / max(w, h))
            if immediate and use_stack:
                stack_key = model.LayerStackPreview.cache_key(item, self.photos, base_scale, self.selected)
                if stack.key != stack_key:
                    stack = self.draft_stack
                    stack_scale = min(base_scale, 360 / max(w, h))
            refresh = (upgrade or key != self.preview_cache_key
                       or (self.preview_interactive and not (use_stack or draft_group))
                       or (not reuse and not self.optimizations["preview_view_cache"]))
            async_final = settle and not self.importing and (refresh or self.preview_interactive)
            waiting_for_final = any(request is not None and request[0] == key
                                    for request in (self.render_active, self.render_pending))
            keep_preview = self.preview_cache is not None and (async_final or waiting_for_final)
            if refresh and (not keep_preview or (immediate and use_stack and key != self.preview_cache_key)):
                if self.importing and self.errors and self.background:
                    preview = model.preview_asset(self.background, self.background.stat().st_mtime_ns)
                elif use_stack:
                    preview = stack.render(
                        item, self.photos, stack_scale, self.selected, self.layer_preview_cache, self.shadow_cache,
                    )
                else:
                    render_scale = min(base_scale, 560 / max(w, h)) if draft_group else base_scale
                    if draft_group and self.group_preview_transform is not None:
                        original, center, factor, angle, shift = self.group_preview_transform
                        cache_key = id(original), frozenset(self.multi_selection), render_scale
                        if self.group_preview is None or self.group_preview[0] != cache_key:
                            cached = model.GroupTransformPreview(
                                item, self.photos, self.multi_selection, original, render_scale,
                                self.layer_preview_cache, self.shadow_cache)
                            self.group_preview = cache_key, cached
                        preview = self.group_preview[1].frame(center, factor, angle, shift)
                    else:
                        preview = model.render(item, self.photos, render_scale, layer_cache=self.layer_preview_cache,
                                               shadow_cache=self.shadow_cache)
                self.preview_cache, self.preview_cache_key = preview, key
                self.preview_interactive = use_stack or draft_group
            if async_final:
                self.enqueue_final_preview(key, item, base_scale)
            preview = self.preview_cache
            sx, sy = preview.width/(w*self.scale), preview.height/(h*self.scale)
            picture = preview.transform((right-left, bottom-top), Image.Transform.EXTENT,
                                        ((left-x)*sx, (top-y)*sy, (right-x)*sx, (bottom-y)*sy),
                                        Image.Resampling.BILINEAR)
        except (OSError, ValueError) as error:
            canvas.delete("preview-error")
            canvas.create_text(10, 10, text=str(error), anchor="nw", fill="#ef8484", tags="preview-error")
            return
        self.preview = ImageTk.PhotoImage(picture, master=canvas)
        canvas.delete("all")
        canvas.create_image(left, top, image=self.preview, anchor="nw")
        if not self.importing and self.item["color"] == "#00000000":
            canvas.create_rectangle(x, y, x+w*self.scale, y+h*self.scale, outline="#a5aeb9",
                                    width=layout_pixels(canvas)(1), tags="canvas-boundary")
            import cv2
            import numpy as np
            alpha = np.asarray(picture.getchannel("A"))
            contours, hierarchy = cv2.findContours(
                (alpha >= 128).astype(np.uint8), cv2.RETR_CCOMP, cv2.CHAIN_APPROX_SIMPLE
            )
            if hierarchy is not None:
                for contour, relation in zip(contours, hierarchy[0]):
                    if relation[3] < 0 or len(contour) < 3:
                        continue
                    points = [(left + int(px), top + int(py)) for px, py in contour[:, 0]]
                    canvas.create_line(*points, points[0], fill="#a5aeb9",
                                       width=layout_pixels(canvas)(1), tags="canvas-boundary")
        if self.importing and (self.guides.get() or self.errors):
            self.draw_recognition_boxes(x, y)
        if not self.importing:
            if self.guides.get():
                for step in (1, 2, 3):
                    center = step == 2
                    ink = "#a1c4ef" if center else "#647b95"
                    width = 2 if center else 1
                    at_x = x+w*self.scale*step/4
                    at_y = y+h*self.scale*step/4
                    canvas.create_line(at_x, y, at_x, y+h*self.scale, fill=ink, width=width,
                                       dash=(5, 4), tags="layout-guide")
                    canvas.create_line(x, at_y, x+w*self.scale, at_y, fill=ink, width=width,
                                       dash=(5, 4), tags="layout-guide")
            for axis, position in self.snap_guides.items():
                if axis == 0:
                    at = x+position*self.scale
                    canvas.create_line(at, 0, at, viewport[1], fill="#66f0b5", width=3, tags="snap-guide")
                else:
                    at = y+position*self.scale
                    canvas.create_line(0, at, viewport[0], at, fill="#66f0b5", width=3, tags="snap-guide")
            if self.canvas_settings:
                return
            layer = self.item["layers"][self.selected]
            if self.multi_selection:
                (left, cx, right), (top, cy, bottom) = self.alignment_bounds(self.selection_rects())
                canvas.create_rectangle(x+left*self.scale, y+top*self.scale,
                                        x+right*self.scale, y+bottom*self.scale, outline="#73aaff", width=2)
                if not self.selection_locked():
                    radius = layout_pixels(canvas)(4)
                    points = ((left, top), (cx, top), (right, top), (right, cy),
                              (right, bottom), (cx, bottom), (left, bottom), (left, cy))
                    for px, py in points:
                        hx, hy = x+px*self.scale, y+py*self.scale
                        self.handles.append((hx, hy, 0, 1, 1))
                        canvas.create_oval(hx-radius, hy-radius, hx+radius, hy+radius,
                                           fill="#fff", outline="#73aaff", width=2)
                    hx = x+cx*self.scale
                    hy = y+top*self.scale-layout_pixels(canvas)(23)
                    self.handles.append((hx, hy, 0, None, None))
                    canvas.create_oval(hx-radius, hy-radius, hx+radius, hy+radius,
                                       fill="#fff", outline="#73aaff", width=2)
                return
            for index, (cx, cy, rw, rh, angle, *_) in enumerate(self.rects(layer)):
                theta = math.radians(angle)
                corners = [(cx + u*math.cos(theta)-v*math.sin(theta), cy+u*math.sin(theta)+v*math.cos(theta))
                           for u,v in ((-rw/2,-rh/2),(rw/2,-rh/2),(rw/2,rh/2),(-rw/2,rh/2))]
                canvas.create_polygon(*(v for a,b in corners for v in (x+a*self.scale,y+b*self.scale)),
                                      outline="#73aaff", fill="", width=2)
                if layer.get("locked"):
                    continue
                c, sine = math.cos(theta), math.sin(theta)
                def point(u, v):
                    return (x+(cx+u*c-v*sine)*self.scale, y+(cy+u*sine+v*c)*self.scale)
                px = layout_pixels(canvas)
                radius = px(4)
                for u, v in ((-1,-1),(0,-1),(1,-1),(1,0),(1,1),(0,1),(-1,1),(-1,0)):
                    hx, hy = point(u*rw/2, v*rh/2)
                    self.handles.append((hx, hy, index, u, v))
                    canvas.create_rectangle(hx-radius, hy-radius, hx+radius, hy+radius,
                                            fill="#ffffff", outline="#73aaff", width=2)
                tx, ty = point(0, -rh/2)
                hx, hy = point(0, -rh/2-px(23)/self.scale)
                self.handles.append((hx, hy, index, None, None))
                canvas.create_line(tx, ty, hx, hy, fill="#73aaff", width=2)
                canvas.create_oval(hx-radius, hy-radius, hx+radius, hy+radius,
                                   fill="#ffffff", outline="#73aaff", width=2)

    def draw_recognition_boxes(self, x, y):
        canvas = self.canvas
        px = layout_pixels(canvas)
        windows = model.photo_layer(self.item)["windows"]
        for index, box in enumerate(self.boxes):
            center = tuple(sum(point[axis] for point in box)/4 for axis in (0, 1))
            role = min(range(len(windows)), key=lambda i: math.dist(center, windows[i][:2]))
            accent = "#ff6578" if self.errors else ("#62f4b2", "#6bccff")[role]
            vertices = [(x+a*self.scale, y+b*self.scale) for a,b in box]
            path = [value for point in (*vertices, vertices[0]) for value in point]
            canvas.create_line(*path, fill="#101318", width=px(7), joinstyle="round")
            canvas.create_line(*path, fill=accent, width=px(4), dash=(9, 4), joinstyle="round")
            for cx, cy in vertices:
                r = px(4)
                canvas.create_oval(cx-r, cy-r, cx+r, cy+r, fill=accent, outline="#101318", width=2)
            ax, ay = min(vertices, key=lambda point: (point[1], point[0]))
            caption = f"窗口 {index+1} · 待确认" if self.errors else (
                f"{('动画截图', '实拍照片')[role]} · {windows[role][2]:.0f} × {windows[role][3]:.0f}")
            tag = canvas.create_text(ax+px(9), ay+px(9), text=caption, anchor="nw", fill=accent)
            left, top, right, bottom = canvas.bbox(tag)
            badge = canvas.create_rectangle(left-px(4), top-px(3), right+px(4), bottom+px(3),
                                            fill="#101318", outline=accent)
            canvas.tag_lower(badge, tag)

    def confirm_leave(self, *, closing=False, on_stay):
        if getattr(self, "leave_prompt", None) is not None:
            return
        prompt = self.leave_prompt = ttk.Frame(self.window, style="Notice.TFrame", padding=layout_units(14))
        caption = ttk.Label(prompt, text="保存模板？", style="Notice.TLabel")
        caption.pack(anchor="w")
        drag_inline_popup(prompt, caption)
        message = "关闭程序前，请保存模板或放弃本次编辑。" if closing else "切换功能前，请保存模板或放弃本次编辑。"
        ttk.Label(prompt, text=message, style="Notice.TLabel").pack(anchor="w", pady=layout_units((5, 10)))
        row = ttk.Frame(prompt, style="Notice.TFrame")
        row.pack(fill="x")

        def dismiss():
            self.leave_prompt = None
            prompt.destroy()
            self.window.grab_set()
            self.canvas.focus_set()

        def save():
            dismiss()
            self.save()
            if self.window.winfo_exists():
                on_stay()

        def abandon():
            dismiss()
            self.window.destroy()

        def stay():
            dismiss()
            on_stay()

        self.button(row, "继续编辑", stay)
        self.button(row, "放弃并继续", abandon)
        save_button = self.button(row, "保存并继续", save, primary=True)
        save_button.state(["disabled"] if self.submit.instate(["disabled"]) else ["!disabled"])
        for button in row.winfo_children():
            button.bind("<Escape>", lambda _: stay())
        place_inline_popup(prompt)
        prompt.update_idletasks()
        prompt.grab_set()
        row.winfo_children()[0].focus_set()

    def save(self, copy=False):
        name = self.name.get().strip()
        if not name:
            messagebox.showinfo("保存模板", "请输入模板名称。", parent=self.window)
            return
        if copy:
            name = ask_template_copy_name(self.window, f"{name} 副本")
            if not name or not name.strip():
                return
        template = dict(self.item, name=name.strip(), imported=self.importing)
        try:
            result = model.save(template, copy=copy)
        except (OSError, ValueError) as error:
            messagebox.showerror("无法保存模板", str(error), parent=self.window)
            return
        self.window.destroy()
        self.saved(result)
