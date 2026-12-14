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
from .controls import RoundedAction
from .dpi import layout_units, window_size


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
        self.zoom, self.offset = 1., (0, 0)
        self.name = tk.StringVar(window, self.item["name"])
        self.guides = tk.BooleanVar(window)
        self.snap = tk.BooleanVar(window)
        self.pan = tk.BooleanVar(window)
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
        ttk.Entry(top, textvariable=self.name).pack(side="left", padx=layout_units(4))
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
            self.button(top, "适应窗口", self.fit)
            for text, var in (("平移", self.pan), ("辅助线", self.guides), ("吸附", self.snap)):
                ttk.Checkbutton(top, text=text, variable=var, command=self.paint).pack(side="left")
        footer = ttk.Frame(self.body)
        footer.pack(side="bottom", fill="x")
        ttk.Label(footer, textvariable=self.status).pack(side="left")
        self.button(footer, "取消", self.window.destroy, side="right")
        self.submit = self.button(footer, "保存模板", self.save, primary=True, side="right")
        self.button(footer, "自由创建模板" if self.importing else "另存为模板",
                    self.to_free if self.importing else lambda: self.save(copy=True), side="right")
        editor = ttk.Panedwindow(self.body, orient="horizontal")
        editor.pack(fill="both", expand=True, pady=layout_units(6))
        if not self.importing:
            left = ttk.Frame(editor, width=175)
            editor.add(left, weight=0)
            self.layers = tk.Listbox(left, exportselection=False, width=22)
            scroll = ttk.Scrollbar(left, command=self.layers.yview)
            self.layers.configure(yscrollcommand=scroll.set)
            scroll.pack(side="right", fill="y")
            self.layers.pack(fill="both", expand=True)
            self.layers.bind("<<ListboxSelect>>", self.select)
            self.layers.bind("<ButtonPress-1>", lambda e: setattr(self, "layer_start", self.layers.nearest(e.y)))
            self.layers.bind("<ButtonRelease-1>", self.reorder_drag)
        self.canvas = tk.Canvas(editor, highlightthickness=0)
        editor.add(self.canvas, weight=5)
        self.canvas.bind("<Configure>", lambda _: self.paint())
        if not self.importing:
            self.canvas.bind("<MouseWheel>", self.zoom_canvas)
            self.canvas.bind("<ButtonPress-1>", self.start_drag)
            self.canvas.bind("<B1-Motion>", self.move_drag)
            self.canvas.bind("<ButtonRelease-1>", self.finish_drag)
            self.canvas.bind("<ButtonPress-3>", self.start_transform)
            self.canvas.bind("<B3-Motion>", self.transform_drag)
            self.canvas.bind("<ButtonRelease-3>", self.finish_transform)
            self.window.bind("<Control-z>", lambda _: self.restore(self.history, self.redo))
            self.window.bind("<Control-y>", lambda _: self.restore(self.redo, self.history))
        self.properties = ttk.Frame(editor, padding=layout_units(8), width=270)
        editor.add(self.properties, weight=1)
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
        self.zoom = min(8, max(.25, self.zoom * (1.15 if event.delta > 0 else 1/1.15)))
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

    def select(self, _):
        selection = self.layers.curselection()
        if selection:
            self.selected = len(self.item["layers"])-1-selection[0]
            self.show_properties()
            self.paint()

    def reorder_drag(self, event):
        self.reorder(self.layers.nearest(event.y) - self.layer_start, self.layer_start)

    def reorder(self, delta, start=None):
        layers = self.item["layers"]
        src = self.selected if start is None else len(layers)-1-start
        dst = src-delta
        if src != dst and 0 <= dst < len(layers):
            self.remember()
            layers.insert(dst, layers.pop(src))
            self.selected = dst
            self.update()

    def start_drag(self, event):
        if self.pan.get():
            self.drag = (event.x, event.y, False)
            return
        if not hasattr(self, "origin"):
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
                        self.drag = (event.x, event.y, False)
                    return

    def move_drag(self, event):
        if self.drag is None:
            return
        x, y, changed = self.drag
        dx, dy = event.x-x, event.y-y
        layer = self.item["layers"][self.selected]
        if self.pan.get():
            self.offset = self.offset[0]+dx, self.offset[1]+dy
        elif not layer.get("locked") and self.scale:
            if not changed:
                self.remember()
            for rect in self.rects(layer):
                rect[0] += dx/self.scale
                rect[1] += dy/self.scale
            changed = True
        self.drag = event.x, event.y, changed
        self.paint()

    def finish_drag(self, _):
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

    def start_transform(self, event):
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
            self.transform = (cx, cy, distance, math.atan2(dy, dx), deepcopy(rects), bool(event.state & 1))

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
        self.paint()

    def finish_transform(self, _):
        self.transform = None
        self.show_properties()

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
        for child in panel.winfo_children():
            child.destroy()
        if self.importing:
            ttk.Label(panel, text=self.background.name if self.background else "请选择背景素材").pack(anchor="w")
            ttk.Label(panel, text=self.errors or getattr(self, "warning", "") or
                      ("识别成功" if self.background else ""), wraplength=layout_units(260)).pack(anchor="w")
            if self.background and not self.errors:
                for index, rect in enumerate(model.photo_layer(self.item)["windows"], 1):
                    ttk.Label(panel, text=f"窗口 {index} · {rect[2]:.0f} × {rect[3]:.0f}").pack(anchor="w")
                self.button(panel, "交换照片位置", self.swap, side="top")
                self.button(panel, "添加前景素材", self.add_images, side="top")
            return
        layer = self.item["layers"][self.selected]
        ttk.Label(panel, text=layer["name"], style="Section.TLabel").pack(anchor="w")
        self.button(panel, "隐藏" if layer.get("visible", True) else "显示",
                    lambda: self.flag(layer, "visible", True), side="top")
        self.button(panel, "解锁" if layer.get("locked") else "锁定", lambda: self.flag(layer, "locked"), side="top")
        if layer.get("locked"):
            return
        if layer["kind"] == "photos":
            for text, cmd in (("4:3", lambda: self.ratio(layer, 4/3)), ("16:9", lambda: self.ratio(layer, 16/9)),
                              ("上下", lambda: self.layout(layer)), ("左右", lambda: self.layout(layer, True)),
                              ("联动" if not layer.get("linked", True) else "独立", lambda: self.flag(layer, "linked", True)),
                              ("编辑截图" if self.role else "编辑实拍", self.toggle_role),
                              ("交换照片位置", self.swap),
                              ("截图在前" if not layer.get("reference_front") else "实拍在前",
                               lambda: self.flag(layer, "reference_front"))):
                self.button(panel, text, cmd, side="top")
        else:
            for text, cmd in (("复制", lambda: self.copy_layer(layer)), ("删除", self.delete_layer),
                              ("重命名", lambda: self.rename_layer(layer)),
                              ("水平翻转", lambda: self.flag(layer, "flip_x")),
                              ("垂直翻转", lambda: self.flag(layer, "flip_y")),
                              ("锁定比例 / 解锁", lambda: self.flag(layer, "aspect", True))):
                self.button(panel, text, cmd, side="top")
            ttk.Label(panel, text="透明度").pack(anchor="w")
            opacity = ttk.Entry(panel, width=10)
            opacity.insert(0, str(layer.get("opacity", 100)))
            opacity.pack(anchor="w")
            opacity.bind("<Return>", lambda _: self.set_opacity(layer, opacity))
        rect = self.rects(layer)[0]
        for index, label in enumerate(("水平位置", "垂直位置", "宽", "高", "旋转")):
            row = ttk.Frame(panel)
            row.pack(fill="x")
            ttk.Label(row, text=label).pack(side="left")
            entry = ttk.Entry(row, width=10)
            entry.insert(0, f"{rect[index]:.1f}")
            entry.pack(side="right")
            entry.bind("<Return>", lambda _, i=index, e=entry: self.modify(layer, i, e))
        self.button(panel, "重置变换", lambda: self.reset_layer(layer), side="top")

    def set_opacity(self, layer, entry):
        try:
            value = max(0, min(100, float(entry.get())))
        except ValueError:
            return
        self.remember()
        layer["opacity"] = value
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
            self.layers.delete(0, "end")
            for layer in reversed(self.item["layers"]):
                self.layers.insert("end", layer["name"])
            self.layers.selection_set(len(self.item["layers"])-1-self.selected)
        self.show_properties()
        self.submit.state(["disabled" if self.importing and (self.errors or not self.background) else "!disabled"])
        w, h = self.item["size"]
        self.status.set(f"{len(self.item['layers'])} 个图层 · {w} × {h}" +
                        (" · 示例占位图" if not all(self.photos) else ""))
        self.paint()

    def paint(self):
        canvas = self.canvas
        canvas.delete("all")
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
            for cx, cy, rw, rh, angle, *_ in self.rects(self.item["layers"][self.selected]):
                theta = math.radians(angle)
                corners = [(cx + u*math.cos(theta)-v*math.sin(theta), cy+u*math.sin(theta)+v*math.cos(theta))
                           for u,v in ((-rw/2,-rh/2),(rw/2,-rh/2),(rw/2,rh/2),(-rw/2,rh/2))]
                canvas.create_polygon(*(v for a,b in corners for v in (x+a*self.scale,y+b*self.scale)),
                                      outline="#73aaff", fill="", width=2)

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
