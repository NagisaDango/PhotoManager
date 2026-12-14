"""Import and edit static export templates."""
from copy import deepcopy
from pathlib import Path
from functools import lru_cache
import math
import tkinter as tk
from tkinter import colorchooser, filedialog, messagebox, simpledialog, ttk

from PIL import Image, ImageTk

from . import export_templates as model
from .component_styles import canvas_colors
from .controls import RoundedAction, round_box
from .dpi import layout_pixels, layout_units, window_size
from .drawn_controls import CanvasScrollbar, RoundedEntry


@lru_cache(maxsize=4)
def read_import(path, revision):
    with Image.open(path) as source:
        if source.format != "PNG":
            raise ValueError("请选择带透明窗口的 PNG。")
        rgba = source.convert("RGBA")
    return rgba.size, model.recognize(rgba)


def edit_template(parent, photos, saved, *, importing=False, template=None):
    TemplateEditor(parent, photos, saved, importing, template)


class TemplateEditor:
    def __init__(self, parent, photos, saved, importing, template):
        self.window = window = tk.Toplevel(parent)
        window.title("导入现成模板" if importing else "自由创建模板")
        window.transient(parent)
        w, h = window_size(window, 1120, 730)
        window.geometry(f"{min(w, window.winfo_screenwidth()-40)}x{min(h, window.winfo_screenheight()-90)}")
        self.photos, self.saved, self.importing = photos, saved, importing
        self.item = deepcopy(template) if template else model.default_template()
        self.errors, self.boxes, self.background = "", [], None
        self.history, self.redo, self.drag = [], [], None
        self.selected, self.role = 0, 0
        self.space_down = False
        self.handles = []
        self.transform = None
        self.zoom, self.offset = 1., (0, 0)
        self.name = tk.StringVar(window, self.item["name"])
        self.guides = tk.BooleanVar(window)
        self.snap = tk.BooleanVar(window)
        self.status = tk.StringVar(window)
        self.body = ttk.Frame(window, padding=layout_units(10))
        self.body.pack(fill="both", expand=True)
        self.build()
        if importing:
            self.pick_background()

    def button(self, parent, title, command, *, side="left", primary=False):
        button = RoundedAction(parent, text=title, command=command,
                               style="Accent.TButton" if primary else "TButton")
        button.pack(side=side, padx=layout_units(3))
        return button

    def build(self):
        for child in self.body.winfo_children():
            child.destroy()
        top = ttk.Frame(self.body)
        top.pack(fill="x")
        RoundedEntry(top, textvariable=self.name, width=22).pack(side="left", padx=layout_units(4))
        if self.importing:
            self.button(top, "选择背景 PNG", self.pick_background)
            ttk.Checkbutton(top, text="显示识别框", variable=self.guides, command=self.paint).pack(side="left")
        else:
            self.button(top, "导入素材", self.add_images)
            self.button(top, "画布尺寸", self.resize_canvas)
            self.button(top, "底色", self.choose_color)
            self.button(top, "透明背景", lambda: self.set_color("#00000000"))
            self.button(top, "撤销", lambda: self.restore(self.history, self.redo))
            self.button(top, "重做", lambda: self.restore(self.redo, self.history))
            for text, var in (("辅助线", self.guides), ("吸附", self.snap)):
                ttk.Checkbutton(top, text=text, variable=var, command=self.paint).pack(side="left")
        self.zoom_label = ttk.Label(top, width=6, anchor="center")
        self.button(top, "+", lambda: self.set_zoom(1.15), side="right")
        self.zoom_label.pack(side="right")
        self.button(top, "−", lambda: self.set_zoom(1/1.15), side="right")
        self.button(top, "适应窗口", self.fit, side="right")
        footer = ttk.Frame(self.body)
        footer.pack(side="bottom", fill="x")
        ttk.Label(footer, textvariable=self.status).pack(side="left")
        self.button(footer, "取消", self.window.destroy, side="right")
        self.submit = self.button(footer, "保存模板", self.save, primary=True, side="right")
        self.button(footer, "在自由编辑器中打开" if self.importing else "另存为模板",
                    self.to_free if self.importing else lambda: self.save(copy=True), side="right")
        editor = ttk.Panedwindow(self.body, orient="horizontal")
        editor.pack(fill="both", expand=True, pady=layout_units(6))
        if not self.importing:
            left = ttk.Frame(editor, width=190, style="Notice.TFrame")
            editor.add(left, weight=0)
            heading = ttk.Frame(left, style="Notice.TFrame")
            heading.pack(fill="x")
            ttk.Label(heading, text="图层", style="Notice.TLabel").pack(side="left", padx=layout_units(8))
            self.button(heading, "+", self.add_images, side="right")
            layer_actions = ttk.Frame(left, style="Notice.TFrame")
            layer_actions.pack(side="bottom", fill="x")
            for label, delta in (("↑", -1), ("↓", 1)):
                self.button(layer_actions, label, lambda d=delta: self.reorder(d))
            self.layers = tk.Canvas(left, width=layout_units(180), highlightthickness=0, yscrollincrement=1)
            scroll = CanvasScrollbar(left, command=self.layers.yview)
            self.layers.configure(yscrollcommand=scroll.set_auto)
            self.layers.pack(fill="both", expand=True)
            self.layers.bind("<Configure>", lambda _: self.draw_layers())
            self.layers.bind("<<ThemeChanged>>", lambda _: self.draw_layers())
            self.layers.bind("<ButtonPress-1>", self.select)
            self.layers.bind("<ButtonRelease-1>", self.reorder_drag)
            self.layers.bind("<MouseWheel>", lambda e: self.layers.yview_scroll(-int(e.delta/120)*40, "units"))
        self.canvas = tk.Canvas(editor, highlightthickness=0)
        editor.add(self.canvas, weight=5)
        self.canvas.bind("<Configure>", lambda _: self.paint())
        self.canvas.bind("<MouseWheel>", self.zoom_canvas)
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
            self.window.bind("<Control-z>", lambda _: self.restore(self.history, self.redo))
            self.window.bind("<Control-y>", lambda _: self.restore(self.redo, self.history))
        side = ttk.Frame(editor, style="Notice.TFrame")
        editor.add(side, weight=1)
        viewport = tk.Canvas(side, width=layout_units(275), highlightthickness=0)
        scroll = CanvasScrollbar(side, command=viewport.yview)
        viewport.configure(yscrollcommand=scroll.set_auto, background=ttk.Style(side).lookup("Notice.TFrame", "background"))
        viewport.pack(side="left", fill="both", expand=True)
        self.properties = ttk.Frame(viewport, padding=layout_units(10), style="Notice.TFrame")
        window = viewport.create_window(0, 0, window=self.properties, anchor="nw")
        self.properties.bind("<Configure>", lambda _: viewport.configure(scrollregion=viewport.bbox(window)))
        viewport.bind("<Configure>", lambda e: viewport.itemconfigure(window, width=e.width))
        self.update()

    def remember(self):
        self.history.append(deepcopy(self.item))
        self.redo.clear()

    def restore(self, source, target):
        if source:
            target.append(deepcopy(self.item))
            self.item = source.pop()
            self.selected = min(self.selected, len(self.item["layers"])-1)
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
                    if self.importing and (image.size != tuple(self.item["size"])
                                           or image.convert("RGBA").getchannel("A").getextrema()[0] == 255):
                        raise ValueError("前景需要与画布尺寸一致，并包含透明区域。")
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
        self.update()

    def to_free(self):
        self.importing = False
        self.item["imported"] = False
        self.errors = ""
        self.boxes = []
        self.build()

    def fit(self):
        self.zoom, self.offset = 1., (0, 0)
        self.paint()

    def zoom_canvas(self, event):
        self.set_zoom(1.15 if event.delta > 0 else 1/1.15)

    def set_zoom(self, factor):
        self.zoom = min(8, max(.25, self.zoom * factor))
        self.paint()

    def resize_canvas(self):
        w, h = self.item["size"]
        width = simpledialog.askinteger("画布尺寸", "宽度", initialvalue=w, minvalue=16, maxvalue=16000, parent=self.window)
        if width is None:
            return
        height = simpledialog.askinteger("画布尺寸", "高度", initialvalue=h, minvalue=16, maxvalue=16000, parent=self.window)
        if height:
            self.remember()
            self.item["size"] = [width, height]
            self.update()

    def choose_color(self):
        _, color = colorchooser.askcolor(parent=self.window)
        if color:
            self.set_color(color)

    def set_color(self, color):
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
        self.layer_thumbs = []
        layers = self.item["layers"]
        width = max(px(140), canvas.winfo_width())
        y = px(6)
        photos_index = next(i for i, layer in enumerate(layers) if layer["kind"] == "photos")
        for label, indices in (("前景", range(len(layers)-1, photos_index, -1)),
                               ("", (photos_index,)), ("背景", range(photos_index-1, -1, -1))):
            if not indices:
                continue
            if label:
                canvas.create_text(px(8), y+px(10), text=label, fill=fg, anchor="w")
                y += px(23)
            for index in indices:
                layer = layers[index]
                selected = index == self.selected
                fill = style.lookup("Accent.TButton", "background", ("selected",)) if selected else style.lookup("TButton", "background")
                shape = canvas.create_polygon(0, 0, 0, 0, smooth=True, fill=fill or bg)
                round_box(canvas, shape, px(4), y, width-px(4), y+px(41), px(6))
                center = y+px(20)
                canvas.create_text(px(18), center, text="◉" if layer.get("visible", True) else "○", fill=fg)
                if layer["kind"] == "image":
                    path = Path(layer["path"])
                    try:
                        image = model.preview_asset(path, path.stat().st_mtime_ns).copy()
                        image.thumbnail((px(30), px(28)))
                        thumb = ImageTk.PhotoImage(image, master=canvas)
                        self.layer_thumbs.append(thumb)
                        canvas.create_image(px(45), center, image=thumb)
                    except OSError:
                        pass
                else:
                    canvas.create_text(px(45), center, text="▣", fill=fg)
                canvas.create_text(px(66), center, text=layer["name"], fill=fg, anchor="w",
                                   width=max(1, width-px(93)))
                canvas.create_text(width-px(15), center, text="⋮", fill=fg)
                self.layer_regions.append((y, y+px(41), index))
                y += px(47)
        canvas.configure(scrollregion=(0, 0, width, y))

    def layer_at(self, y):
        y = self.layers.canvasy(y)
        return next((index for top, bottom, index in self.layer_regions if top <= y < bottom), None)

    def select(self, event):
        self.layer_start = self.layer_at(event.y)
        if self.layer_start is None:
            return
        self.selected = self.layer_start
        if event.x < layout_pixels(self.layers)(29):
            self.flag(self.item["layers"][self.selected], "visible", True)
        else:
            self.update()

    def reorder_drag(self, event):
        target = self.layer_at(event.y)
        if self.layer_start is not None and target is not None and target != self.layer_start:
            self.reorder(self.layer_start-target)

    def reorder(self, delta):
        layers = self.item["layers"]
        src = self.selected
        dst = src-delta
        if src != dst and 0 <= dst < len(layers):
            self.remember()
            layers.insert(dst, layers.pop(src))
            self.selected = dst
            self.update()

    def start_drag(self, event):
        self.canvas.focus_set()
        if self.space_down:
            self.drag = (event.x, event.y, False, True)
            return
        if not hasattr(self, "origin"):
            return
        for hx, hy, rect_index, u, v in self.handles:
            if math.hypot(event.x-hx, event.y-hy) <= layout_pixels(self.canvas)(8):
                if u is None:
                    self.start_transform(event, rotate=True)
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
                    self.selected, self.role = index, role
                    self.update()
                    if not layer.get("locked"):
                        self.drag = (event.x, event.y, False, False)
                    return

    def move_drag(self, event):
        if self.transform:
            self.transform_drag(event)
            return
        if getattr(self, "resize_drag", None):
            self.resize_motion(event)
            return
        if self.drag is None:
            return
        x, y, changed, panning = self.drag
        dx, dy = event.x-x, event.y-y
        layer = self.item["layers"][self.selected]
        if panning:
            self.offset = self.offset[0]+dx, self.offset[1]+dy
        elif not layer.get("locked") and self.scale:
            if not changed:
                self.remember()
            for rect in self.rects(layer):
                rect[0] += dx/self.scale
                rect[1] += dy/self.scale
            changed = True
            self.sync_transform_fields()
        self.drag = event.x, event.y, changed, panning
        self.paint()

    def finish_drag(self, _):
        self.transform = self.resize_drag = None
        if self.drag and self.drag[2] and self.snap.get():
            rects = self.rects(self.item["layers"][self.selected])
            for axis, extent in enumerate(self.item["size"]):
                shift = extent/2-sum(rect[axis] for rect in rects)/len(rects)
                if abs(shift*self.scale) <= 12:
                    for rect in rects:
                        rect[axis] += shift
            self.paint()
        self.drag = None
        self.show_properties()

    def start_transform(self, event, *, rotate=False):
        layer = self.item["layers"][self.selected]
        self.transform = None
        if layer.get("locked"):
            return
        if not hasattr(self, "origin"):
            return
        x, y = self.origin
        rects = self.rects(layer)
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
        for rect, prev in zip(self.rects(self.item["layers"][self.selected]), original, strict=True):
            u, v = (prev[0]-cx)*factor, (prev[1]-cy)*factor
            rect[:5] = [cx+u*math.cos(delta)-v*math.sin(delta), cy+u*math.sin(delta)+v*math.cos(delta),
                        prev[2]*factor, prev[3]*factor, prev[4]+math.degrees(delta)]
        self.sync_transform_fields()
        self.paint()

    def finish_transform(self, _):
        self.transform = None
        self.show_properties()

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
        self.paint()

    def sync_transform_fields(self):
        rect = self.rects(self.item["layers"][self.selected])[0]
        for entry, value in zip(self.transform_fields, rect[:5], strict=True):
            entry.delete(0, "end")
            entry.insert(0, f"{value:.1f}")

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
            for key in ("opacity", "flip_x", "flip_y"):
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
            self.show_properties()
            return
        rects = self.rects(layer)
        old = rects[0][index]
        if value == old or layer.get("locked"):
            return
        self.remember()
        for rect in rects:
            if index in (2, 3):
                factor = value/old
                rect[index] *= factor
                if layer["kind"] == "photos" or layer.get("aspect", True):
                    rect[5-index] *= factor
            else:
                rect[index] += value-old
        self.update()

    def show_properties(self):
        panel = self.properties
        self.transform_fields = []
        for child in panel.winfo_children():
            child.destroy()

        def label(text, *, heading=False):
            ttk.Label(panel, text=text, style="Section.TLabel" if heading else "Notice.TLabel",
                      wraplength=layout_pixels(panel)(250)).pack(anchor="w", pady=layout_units((4, 2)))

        def divider():
            ttk.Separator(panel).pack(fill="x", pady=layout_units(8))

        def buttons(*options):
            row = ttk.Frame(panel, style="Notice.TFrame")
            row.pack(fill="x", pady=layout_units(2))
            for text, command in options:
                self.button(row, text, command)

        if self.importing:
            label("背景模板", heading=True)
            label(self.background.name if self.background else "请选择背景素材")
            if self.background:
                w, h = self.item["size"]
                label(f"{w} × {h} · PNG")
            divider()
            label(self.errors or getattr(self, "warning", "") or ("✓ 识别成功" if self.background else ""))
            if self.background and not self.errors:
                for title, rect in zip(("动画截图", "实拍照片"), model.photo_layer(self.item)["windows"], strict=True):
                    card = ttk.Frame(panel, style="Notice.TFrame", padding=layout_units(8))
                    card.pack(fill="x", pady=layout_units(3))
                    ttk.Label(card, text=title, style="Notice.TLabel").pack(anchor="w")
                    ratio = "16:9" if rect[-1] > 1.5 else "4:3"
                    ttk.Label(card, text=f"{rect[2]:.0f} × {rect[3]:.0f} · {ratio}",
                              style="Notice.TLabel").pack(anchor="w")
                buttons(("⇅ 交换照片位置", self.swap))
                divider()
                label("前景素材", heading=True)
                if len(self.item["layers"]) > 2:
                    label(Path(self.item["layers"][2]["path"]).name)
                buttons(("+ 添加前景素材", self.add_images))
            return
        layer = self.item["layers"][self.selected]
        photos = layer["kind"] == "photos"
        label("照片模板" if photos else "普通素材", heading=True)
        label("动画截图 + 实拍照片" if photos else layer["name"])
        actions = [("隐藏" if layer.get("visible", True) else "显示", lambda: self.flag(layer, "visible", True)),
                   ("解锁" if layer.get("locked") else "锁定", lambda: self.flag(layer, "locked"))]
        if not photos:
            actions.extend((("复制", lambda: self.copy_layer(layer)), ("删除", self.delete_layer)))
        buttons(*actions)
        if layer.get("locked"):
            return
        divider()
        if photos:
            label("照片比例")
            buttons(("4:3", lambda: self.ratio(layer, 4/3)), ("16:9", lambda: self.ratio(layer, 16/9)))
            label("排列方式")
            buttons(("上下", lambda: self.layout(layer)), ("左右", lambda: self.layout(layer, True)))
            label("调整方式")
            buttons(("切换为独立" if layer.get("linked", True) else "切换为联动",
                     lambda: self.flag(layer, "linked", True)),
                    ("编辑截图" if self.role else "编辑实拍", self.toggle_role))
            buttons(("⇅ 交换位置", self.swap), ("居中对齐", lambda: self.center_layer(layer)))
            buttons(("截图置前" if not layer.get("reference_front") else "实拍置前",
                     lambda: self.flag(layer, "reference_front")))
            label("照片间距")
            slider = ttk.Scale(panel, from_=0, to=max(self.item["size"])/2)
            slider.set(self.photo_gap(layer))
            slider.pack(fill="x")
            slider.bind("<ButtonPress-1>", lambda _: self.remember(), add=True)
            slider.configure(command=lambda value: self.set_photo_gap(layer, float(value)))
            divider()
        label("变换", heading=True)
        rect = self.rects(layer)[0]
        fields = ttk.Frame(panel, style="Notice.TFrame")
        fields.pack(fill="x")
        for column in (0, 1):
            fields.columnconfigure(column, weight=1, uniform="transform")
        for index, caption in enumerate(("X", "Y", "W", "H", "旋转角度")):
            row = ttk.Frame(fields, style="Notice.TFrame", padding=layout_units(2))
            row.grid(row=index//2, column=index%2, sticky="ew", columnspan=2 if index==4 else 1)
            ttk.Label(row, text=caption, style="Notice.TLabel").pack(anchor="w")
            entry = ttk.Entry(row, width=1)
            entry.insert(0, f"{rect[index]:.1f}")
            entry.pack(fill="x")
            entry.bind("<Return>", lambda _, i=index, e=entry: self.modify(layer, i, e))
            self.transform_fields.append(entry)
        if not photos:
            aspect = ttk.Checkbutton(panel, text="锁定宽高比", command=lambda: self.flag(layer, "aspect", True))
            aspect.state(["selected"] if layer.get("aspect", True) else ["!selected"])
            aspect.pack(anchor="w")
            buttons(("水平翻转", lambda: self.flag(layer, "flip_x")),
                    ("垂直翻转", lambda: self.flag(layer, "flip_y")), ("重命名", lambda: self.rename_layer(layer)))
            divider()
            label("不透明度")
            slider = ttk.Scale(panel, from_=0, to=100)
            slider.set(layer.get("opacity", 100))
            slider.pack(fill="x")
            slider.bind("<ButtonPress-1>", lambda _: self.remember(), add=True)
            def opacity(value):
                layer["opacity"] = float(value)
                self.paint()
            slider.configure(command=opacity)
        buttons(("重置变换", lambda: self.reset_layer(layer)))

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
        for axis, extent in enumerate(self.item["size"]):
            centers = [rect[axis] for rect in layer["windows"]]
            delta = (extent-sum(centers))/2
            for rect in layer["windows"]:
                rect[axis] += delta
        self.update()

    def toggle_role(self):
        self.role = 1-self.role
        self.update()

    def copy_layer(self, layer):
        self.remember()
        self.selected += 1
        self.item["layers"].insert(self.selected, deepcopy(layer))
        self.update()

    def delete_layer(self):
        self.remember()
        self.item["layers"].pop(self.selected)
        self.selected = max(0, self.selected-1)
        self.update()

    def rename_layer(self, layer):
        name = simpledialog.askstring("重命名图层", "名称", initialvalue=layer["name"], parent=self.window)
        if name and name.strip():
            self.remember()
            layer["name"] = name.strip()
            self.update()

    def update(self):
        if not self.importing:
            self.draw_layers()
        self.show_properties()
        self.submit.state(["disabled" if self.importing and (self.errors or not self.background) else "!disabled"])
        w, h = self.item["size"]
        self.status.set(f"{len(self.item['layers'])} 个图层 · {w} × {h}" +
                        (" · 示例占位图" if not all(self.photos) else ""))
        self.paint()

    def paint(self):
        canvas = self.canvas
        canvas.delete("all")
        self.handles = []
        self.zoom_label.configure(text=f"{self.zoom:.0%}")
        bg, _ = canvas_colors(canvas)
        canvas.configure(background=bg)
        w, h = self.item["size"]
        self.scale = max(.001, min((canvas.winfo_width()-20)/w, (canvas.winfo_height()-20)/h))*self.zoom
        try:
            if self.importing and self.errors and self.background:
                picture = model.preview_asset(self.background, self.background.stat().st_mtime_ns)
                picture = picture.resize((max(1, round(w*self.scale)), max(1, round(h*self.scale))))
            else:
                picture = model.render(self.item, self.photos, self.scale)
        except (OSError, ValueError) as error:
            canvas.create_text(10, 10, text=str(error), anchor="nw", fill="#ef8484")
            return
        x = (canvas.winfo_width()-picture.width)/2+self.offset[0]
        y = (canvas.winfo_height()-picture.height)/2+self.offset[1]
        self.origin = x, y
        self.preview = ImageTk.PhotoImage(picture, master=canvas)
        canvas.create_image(x, y, image=self.preview, anchor="nw")
        if self.importing and (self.guides.get() or self.errors):
            for box in self.boxes:
                canvas.create_polygon(*(v for a,b in box for v in (x+a*self.scale,y+b*self.scale)),
                                      outline="#ef7180" if self.errors else "#79d6ad", fill="", width=2, dash=(5,3))
        if not self.importing:
            if self.guides.get():
                canvas.create_line(x+w*self.scale/2,y,x+w*self.scale/2,y+h*self.scale,fill="#81a3cf",dash=(4,4))
                canvas.create_line(x,y+h*self.scale/2,x+w*self.scale,y+h*self.scale/2,fill="#81a3cf",dash=(4,4))
            layer = self.item["layers"][self.selected]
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

    def save(self, copy=False):
        name = self.name.get().strip()
        if not name:
            messagebox.showinfo("保存模板", "请输入模板名称。", parent=self.window)
            return
        self.item["name"] = name
        self.item["imported"] = self.importing
        try:
            result = model.save(self.item, copy=copy)
        except (OSError, ValueError) as error:
            messagebox.showerror("无法保存模板", str(error), parent=self.window)
            return
        self.window.destroy()
        self.saved(result)
