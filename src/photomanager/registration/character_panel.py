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

from photomanager.ui.controls import RoundedAction
from photomanager.ui.dpi import layout_pixels
from photomanager.ui.dpi import layout_units as px
from photomanager.ui.drawn_controls import CanvasScale, RoundedEntry
from photomanager.ui.export_template_editor import (
    TemplateEditor,
    Tooltip,
)
from photomanager.ui.export_templates import LayerPreviewCache

from . import characters as art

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
    tool = "添加点"

    def __init__(self, editor, parent, image, saved):
        self.editor, self.window, self.image = editor, editor.window, image
        self.key = art.image_key(image)
        self.frame = ttk.Frame(parent)
        self.pixels = layout_pixels(parent)
        self.selected = set()
        self.collapsed = {"外观", "边缘调整"}
        self.cache = LayerPreviewCache()
        key = self.key
        self.assets = lru_cache(12)(lambda options: art.asset(image, key, options))

        def thumbnail(version):
            mask = art.read_mask(key, version)
            bounds = mask.getbbox()
            thumb = image.crop(bounds)
            thumb.putalpha(mask.crop(bounds))
            return ImageOps.contain(thumb, (self.pixels(29), self.pixels(29)))

        self.thumbnail = lru_cache(64)(thumbnail)
        self.frame.bind("<Destroy>", self.close)
        actions = line(self.frame)
        self.auto = button(actions, "自动抠像", self.detect, "Primary.TButton")
        self.hand = button(actions, "手动抠像", self.begin_manual, "TButton")
        self.show = check(actions, "显示蒙版", False, lambda _: editor._schedule())
        self.message = ttk.Label(self.frame, style="Muted.TLabel", wraplength=px(275))
        self.tools = ttk.Frame(self.frame)
        if (art.directory(self.key) / "saved.json").is_file():
            button(line(self.frame), "复用此截图已保存的抠像", self.reuse)
        self.filters = line(self.frame)
        self.count = ttk.Label(self.filters)
        self.count.pack(side="right")
        self.body = ttk.Frame(self.frame)
        self.body.pack(fill="both", expand=True)
        self.left = ttk.Frame(self.body)
        self.layers = ttk.Frame(self.left)
        self.layers.pack(fill="x")
        toolbar = line(self.left)
        self.buttons = []
        for icon, title, op in (
            ("up", "上移", "up"),
            ("down", "下移", "down"),
            ("group", "组合 / 取消组合", "group"),
            ("copy", "复制", "copy"),
            ("delete", "删除", "delete"),
        ):
            widget = RoundedAction(
                toolbar, width=1, height=28, style="Ghost.TButton", command=lambda op=op: self.action(op)
            )
            widget.pack(side="left", fill="x", expand=True)
            self.buttons.append(widget)
            tip = Tooltip(widget)
            widget.bind("<Enter>", lambda _, t=tip, label=title: t.set(label), add=True)
            for event in ("<Configure>", "<<ThemeChanged>>", "<<LayoutDpiChanged>>"):
                widget.bind(
                    event, lambda _, w=widget, i=icon: TemplateEditor.paint_layer_button(w, i), add=True
                )
        self.props = ttk.Frame(self.body)
        self.restore(saved)

    def close(self, event):
        if event.widget is self.frame:
            for callback in (self.poll, self.preview_poll):
                if callback:
                    self.window.after_cancel(callback)
            for future in (self.job, self.preview_job):
                if future:
                    future.cancel()

    def restore(self, saved):
        self.stop_manual()
        self.state = (
            deepcopy(saved)
            if saved and saved.get("key") == self.key
            else {"key": self.key, "threshold": 50, "layers": []}
        )
        self.selected.clear()
        self.rendered = None
        for child in self.filters.winfo_children():
            if child != self.count:
                child.destroy()
        self.number(self.filters, "识别阈值", self.state["threshold"], 0, 100, self.threshold, "%")
        self.update()

    def reflow(self, narrow):
        self.left.grid(row=0, column=0, sticky="new", padx=px(3))
        self.props.grid(row=int(narrow), column=int(not narrow), sticky="new", padx=px(4))
        self.body.columnconfigure(0, weight=int(narrow), minsize=px(0 if narrow else 210))
        self.body.columnconfigure(1, weight=int(not narrow))
        self.editor.dock.scroller.yview_moveto(0)

    def remember(self):
        self.editor._record_history(self.editor._snapshot())

    def queue_canvas_paint(self):
        for item in self.targets():
            item["edited"] = True
        self.editor._schedule()

    def settle_preview(self):
        self.queue_canvas_paint()

    def items(self):
        return [i for i in self.state["layers"] if art.included(i, self.state["threshold"])]

    def targets(self):
        return [i for i in self.items() if i["id"] in self.selected]

    def threshold(self, value):
        if value != self.state["threshold"]:
            self.state["threshold"] = value
            if self.items() and self.message.cget("text").startswith("未找到"):
                self.status("")
            self.update()

    def number(self, row, label, value, low, high, command, unit="", slider=True, digits=0):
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
            if commit:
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
                self.remember()
                return scale.drag(event)

            scale.bind("<ButtonPress-1>", start)
        entry = RoundedEntry(row, width=6, textvariable=text)
        entry.pack(side="left")
        entry.bind_commit(lambda: change(text.get(), True) if entry.winfo_exists() else None)

    def status(self, text):
        self.message.configure(text=text)
        if text:
            self.message.pack(fill="x", before=self.filters)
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

    def reuse(self):
        if self.job or (
            self.state["layers"]
            and not messagebox.askyesno(
                "复用抠像", "用此截图最近保存的人物替换当前图层？", parent=self.window
            )
        ):
            return
        self.stop_manual()

        def install(items):
            self.remember()
            self.state["layers"] = items
            self.selected.clear()

        self.submit(art.shared_masks, (self.key,), install)

    def detect(self):
        refresh = bool(self.state["layers"])
        if refresh and not messagebox.askyesno(
            "自动抠像", "重新识别会替换本方案的人物图层，继续吗？", parent=self.window
        ):
            return
        self.stop_manual()
        snapshot = deepcopy(self.state["layers"])

        def install(records):
            if snapshot != self.state["layers"]:
                self.status("图层已有新修改，已保留当前编辑。")
                return
            self.remember()
            self.state["layers"] = [art.layer(record, n) for n, record in enumerate(records, 1)][::-1]
            self.selected.clear()
            if not self.items():
                self.status("未找到符合阈值的人物，可降低阈值或手动框选。")
            elif records:
                self.status("SAM 3" if "sam3" in records[0]["model"] else "Mask R-CNN · 手动修正使用 SAM 2.1")

        self.submit(art.detect, (self.image, self.key, refresh), install)

    def begin_manual(self):
        if self.manual or self.job:
            return
        self.manual = True
        self.editor._set_before(False)
        self.show.set(True)
        self.tools.pack(fill="x", before=self.filters)
        first = line(self.tools)
        button(first, "新增人物", lambda: self.manual_target(None))
        button(first, "修正当前人物", self.edit_selected)
        second = line(self.tools)
        self.tool_buttons = {}
        for title in ("添加点", "排除点", "矩形框选"):
            self.tool_buttons[title] = button(second, title, lambda t=title: self.set_tool(t))
        third = line(self.tools)
        button(third, "撤销", lambda: self.replay(False))
        button(third, "重做", lambda: self.replay(True))
        button(third, "清除提示点", lambda: self.prompt([], None))
        button(third, "完成", self.finish_manual, "Primary.TButton")
        chosen = self.targets()
        self.manual_target(chosen[0] if len(chosen) == 1 and not chosen[0]["locked"] else None)
        self.set_tool("添加点")
        if len(self.editor.panel_bounds) < 2:
            self.editor.view_mode.set("左右对比")
        self.editor._schedule()

    def edit_selected(self):
        chosen = self.targets()
        if len(chosen) == 1 and not chosen[0]["locked"]:
            self.manual_target(chosen[0])
        else:
            self.status("请选中一个未锁定的人物。")

    def manual_target(self, item):
        self.cancel_pending()
        self.original = deepcopy(item)
        self.target = item["id"] if item else uuid4().hex
        self.points = list(item["prompts"]) if item else []
        self.box = item["box"] if item else None
        self.undo, self.redo = [], []
        self.status("在截图上修正 " + item["name"] if item else "在截图上添加人物")
        self.editor._schedule()

    def set_tool(self, title):
        self.tool = title
        for name, widget in self.tool_buttons.items():
            widget.state(["selected" if title == name else "!selected"])

    def stop_manual(self):
        self.cancel_pending()
        if self.manual:
            self.show.set(False)
            self.editor.canvas.delete("人物框选")
        self.manual = False
        self.gesture = None
        self.tools.pack_forget()
        for widget in self.tools.winfo_children():
            widget.destroy()
        self.status("")

    def finish_manual(self):
        if not self.job:
            self.stop_manual()
            self.show.set(False)
            self.editor._schedule()

    def replay(self, redo):
        source, dest = (self.redo, self.undo) if redo else (self.undo, self.redo)
        if source:
            dest.append((self.points, self.box))
            self.prompt(*source.pop(), record=False)

    def prompt(self, points, box, record=True):
        self.cancel_pending()
        if record:
            self.undo.append((self.points, self.box))
            self.redo.clear()
        self.points, self.box = points, box
        self.editor._schedule()
        layers = self.state["layers"]
        if not points and not box:
            self.remember()
            if self.original:
                for target in layers:
                    if target["id"] == self.target:
                        for key in ("version", "model", "origin", "prompts", "box", "matte", "score"):
                            if key in self.original:
                                target[key] = deepcopy(self.original[key])
                            else:
                                target.pop(key, None)
                        target["rect"] = list(self.original["rect"])
            else:
                layers[:] = [i for i in layers if i["id"] != self.target]
            self.update()
            return

        def apply(result):
            current = next((i for i in layers if i["id"] == self.target), None)
            self.remember()
            if current:
                old = current["origin"]
                rect = current["rect"]
                new = result["origin"]
                if rect == old:
                    current["rect"] = list(new)
                else:
                    # Preserve the transform of screenshot pixels when the mask bounds change.
                    box = (new[0] - new[2] / 2, new[1] - new[3] / 2, new[0] + new[2] / 2, new[1] + new[3] / 2)
                    current["rect"] = art.projected(current, box, (0, 0))
                current.update(result, edited=True)
                current.pop("matte", None)
            else:
                item = art.layer(result, len(layers) + 1)
                item["id"] = self.target
                layers.append(item)
            self.selected = {self.target}

        region = box
        if self.original and not region:
            x, y, w, h, _ = self.original["origin"]
            region = [x - w / 2, y - h / 2, x + w / 2, y + h / 2]
        self.submit(art.correct, (self.image, self.key, points, region, self.original), apply)

    def select(self, item, multiple=False):
        ids = {
            i["id"]
            for i in self.items()
            if i is item or (item.get("group") and i.get("group") == item["group"])
        }
        self.selected = self.selected ^ ids if multiple else ids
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
        elif op == "group":
            groups = {i.get("group") for i in chosen}
            group = None if len(groups) == 1 and None not in groups else uuid4().hex
            for i in chosen:
                i["group"] = group
        elif op == "copy":
            copies = deepcopy(chosen)
            group = uuid4().hex if len(copies) > 1 else None
            for i in copies:
                i.update(id=uuid4().hex, name=i["name"] + " 副本", group=group)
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
                [option("✎", "重命名", "rename", len(self.selected) == 1), option("▢", "复制图层", "copy")],
                [
                    option("⤒", "置于顶层", "top"),
                    option("↑", "上移一层", "up"),
                    option("↓", "下移一层", "down"),
                    option("⤓", "置于底层", "bottom"),
                ],
                [option("×", "删除图层", "delete")],
            ],
        )

    def layer_icon(self, row, item, key, icon, side):
        widget = RoundedAction(
            row, width=1, height=26, style="Ghost.TButton", command=lambda: self.toggle(item, key)
        )
        widget.pack(side=side)
        for event in ("<Configure>", "<<ThemeChanged>>", "<<LayoutDpiChanged>>"):
            widget.bind(event, lambda _: TemplateEditor.paint_layer_button(widget, icon), add=True)

    def toggle(self, item, key):
        if item["id"] not in self.selected:
            self.select(item)
        self.action(key)

    def update(self):
        items = self.items()
        self.selected.intersection_update(i["id"] for i in items)
        if not self.selected and items:
            self.selected.add(items[-1]["id"])
        self.count.configure(text=f"识别 {len({i['instance'] for i in items})} 人")
        for row in self.layers.winfo_children():
            row.destroy()
        for item in reversed(items):
            row = line(self.layers)
            self.layer_icon(row, item, "visible", "visible" if item["visible"] else "hidden", "left")
            preview = ttk.Label(row)
            preview.pack(side="left")
            try:
                thumb = self.thumbnail(item["version"])
                preview.image = ImageTk.PhotoImage(thumb, master=row)
                preview.configure(image=preview.image)
            except (ValueError, OSError) as exc:
                self.status(str(exc))
            more = button(row, "⋯", None, side="right")
            more.bind("<ButtonRelease-1>", lambda e, i=item: self.menu(e, i))
            self.layer_icon(row, item, "locked", "locked" if item["locked"] else "unlocked", "right")
            name = ("⊞ " if item.get("group") else "") + item["name"]
            label = RoundedAction(row, text=name, width=1, style="TButton")
            label.pack(side="left", fill="x", expand=True)
            if item["id"] in self.selected:
                label.state(["selected"])
            for widget in (label, preview):
                widget.bind("<ButtonRelease-1>", lambda e, i=item: self.select(i, bool(e.state & 5)))
                widget.bind("<Button-3>", lambda e, i=item: self.menu(e, i))
        ttk.Label(self.layers, text="▣   实拍背景", style="Muted.TLabel").pack(anchor="w", padx=px(8))
        targets = self.targets()
        unlocked = targets and not any(i["locked"] for i in targets)
        for n, widget in enumerate(self.buttons):
            allowed = unlocked and (n != 2 or len(targets) > 1)
            widget.state(["!disabled" if allowed else "disabled"])
        self.properties(targets if unlocked else [])
        self.editor._schedule()

    def section(self, name, reset):
        def toggle():
            self.collapsed.symmetric_difference_update({name})
            self.update()

        row = line(self.props)
        button(row, ("▸ " if name in self.collapsed else "▾ ") + name, toggle)
        button(row, "恢复原位" if name == "变换" else "重置", reset, side="right")
        return name not in self.collapsed

    def properties(self, targets):
        for child in self.props.winfo_children():
            child.destroy()
        if not targets:
            return
        item = targets[0]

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

        if self.section("变换", lambda: reset(["rect", "flip_x", "flip_y", "aspect"])):
            rect = item["rect"]

            def edit(index, value):
                values = item["rect"]
                if value == values[index]:
                    return
                ratio = value / values[index] if index in (2, 3) else 1
                for target in targets:
                    coords = target["rect"]
                    if index in (2, 3) and target.get("aspect", True):
                        coords[5 - index] *= ratio
                    coords[index] = value
                self.queue_canvas_paint()
                self.props.after_idle(self.update)

            for index, label in enumerate(("X", "Y", "W", "H", "旋转")):
                if index % 2 == 0:
                    row = line(self.props)
                bound = 360 if index == 4 else max(self.image.size) * 4
                self.number(
                    row,
                    label,
                    rect[index],
                    1 if index in (2, 3) else -bound,
                    bound,
                    lambda v, k=index: edit(k, v),
                    "°" if index == 4 else "",
                    False,
                    1,
                )

            def scale(value):
                for target in targets:
                    coords = target["rect"]
                    coords[3] *= target["origin"][2] * value / 100 / coords[2]
                    coords[2] = target["origin"][2] * value / 100
                self.queue_canvas_paint()
                if not scale_widget.pressed:
                    self.props.after_idle(self.update)

            scale_row = line(self.props)
            self.number(scale_row, "缩放", 100 * rect[2] / item["origin"][2], 1, 400, scale, "%")
            scale_widget = next(w for w in scale_row.winfo_children() if isinstance(w, CanvasScale))

            def finish_scale(event):
                scale_widget.release(event)
                self.update()
                return "break"

            scale_widget.bind("<ButtonRelease-1>", finish_scale)
            row = line(self.props)
            for key, label in (("aspect", "锁定比例"), ("flip_x", "水平翻转"), ("flip_y", "垂直翻转")):
                check(row, label, item.get(key, key == "aspect"), lambda v, k=key: flag(k, v))
        effects = {"shadow", "stroke", "opacity", "asset_blur"}
        effects.update(k for i in targets for k in i if k.startswith(("shadow_", "stroke_")))
        if self.section("外观", lambda: reset(effects)):
            TemplateEditor.show_layer_appearance(self, self.props, targets)
        if self.section("边缘调整", lambda: reset(["expand", "feather", "matte", "clean"])):
            for key, label, low in (("expand", "收缩 / 扩张", -5), ("feather", "羽化", 0)):
                self.number(
                    line(self.props),
                    label,
                    item.get(key, 0),
                    low,
                    5,
                    lambda value, k=key: change(k, value),
                    " px",
                    digits=int(key == "feather"),
                )
            row = line(self.props)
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
        for widget in self.props.winfo_children():
            widget.bind("<MouseWheel>", self.editor.dock.scroll_controls, add=True)

    def preview(self, reference, background, matrix):
        self.matrix = matrix
        state = deepcopy(self.state)
        if self.effect_color_preview:
            layers, key, value = self.effect_color_preview
            for item in state["layers"]:
                if item["id"] in {i["id"] for i in layers}:
                    item[key] = value
        show = self.editor.people_tab and self.show.get()
        selected = self.selected.copy() if show else set()
        signature = (background, reference, state, show, selected)
        if not self.items():
            return reference, background
        if self.rendered and self.rendered[0][0] is background and self.rendered[0] == signature:
            return self.rendered[1]
        if not self.preview_job:

            def render():
                output = art.compose(background, self.image, state, matrix, self.cache, self.assets).convert(
                    "RGB"
                )
                overlay = reference
                if show:
                    pixels = np.array(reference)
                    for item in state["layers"]:
                        if not art.included(item, state["threshold"]):
                            continue
                        mask = art.read_mask(self.key, item["version"])
                        warped = cv2.warpPerspective(np.asarray(mask), matrix, reference.size)
                        strength = 0.45 if item["id"] in selected else 0.18
                        alpha = warped[:, :, None].astype(np.float32) * (strength / 255)
                        pixels[:] = pixels * (1 - alpha) + np.array([54, 223, 146], np.float32) * alpha
                        if item["id"] in selected:
                            contours, _ = cv2.findContours(warped, cv2.RETR_EXTERNAL, cv2.CHAIN_APPROX_SIMPLE)
                            cv2.drawContours(pixels, contours, -1, (82, 255, 165), 2)
                    overlay = Image.fromarray(pixels)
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
            for a, b, positive in self.points:
                x, y = self.screen((a, b), panels[0])
                canvas.create_oval(
                    x - 5,
                    y - 5,
                    x + 5,
                    y + 5,
                    fill="#41dc90" if positive else "#ff5050",
                    outline="white",
                    **opts,
                )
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

    def press(self, event, right=False):
        panel = self.editor._panel_at(event)
        if not panel or self.editor.before or not hasattr(self, "matrix"):
            return
        x, y = self.point(event, panel)
        if self.reference_panel(panel):
            if self.manual and 0 <= x < self.image.width and 0 <= y < self.image.height:
                if self.tool == "矩形框选" and not right:
                    self.gesture = ("box", panel, (x, y))
                else:
                    self.prompt(self.points + [[x, y, not right and self.tool != "排除点"]], self.box)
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
                mask = art.read_mask(self.key, item["version"])
                if 0 <= a < mask.width and 0 <= b < mask.height and mask.getpixel((a, b)):
                    if event.state & 5 or item["id"] not in self.selected:
                        self.select(item, bool(event.state & 5))
                    break
            else:
                return
        bounds = self.bounds()
        if bounds and not any(i["locked"] for i in self.targets()):
            self.editor._start_history()
            self.gesture = (kind, panel, (x, y), bounds[0], deepcopy(self.selection_rects()))

    multi_selection = False

    def sync_transform_fields(self):
        # Refresh the fields once at pointer release.
        pass

    def drag(self, event):
        if not self.gesture:
            return
        kind, panel, (x, y), *params = self.gesture
        a, b = self.point(event, panel)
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
        kind, panel, (x, y), *_ = self.gesture
        self.gesture = None
        if kind == "box":
            self.editor.canvas.delete("人物框选")
            a, b = self.point(event, panel)
            a, b = min(self.image.width, max(0, a)), min(self.image.height, max(0, b))
            if abs(x - a) > 2 and abs(y - b) > 2:
                self.prompt(self.points, [min(x, a), min(y, b), max(x, a), max(y, b)])
        else:
            self.editor._finish_history()
            self.update()
