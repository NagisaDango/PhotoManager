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

from photomanager.ui.controls import RoundedAction, SegmentedSwitch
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
    tool = "画笔"

    def __init__(self, editor, parent, image, saved):
        self.editor, self.window, self.image = editor, editor.window, image
        self.key = art.image_key(image)
        self.frame = ttk.Frame(parent)
        self.pixels = layout_pixels(parent)
        self.selected = set()
        self.brush_size, self.brush_hardness, self.mask_opacity = 40, 80, 35
        self.box = None
        self.closed_groups = set()
        self.group_previews = {}
        self.wide = None
        self.collapsed = {"外观", "边缘调整"}
        self.cache = LayerPreviewCache()
        key = self.key
        self.assets = lru_cache(12)(lambda options: art.asset(image, key, options))

        def thumbnail(version, brush):
            mask = art.painted_mask(key, version, brush)
            bounds = mask.getbbox()
            if not bounds:
                return Image.new("RGBA", (self.pixels(29), self.pixels(29)))
            thumb = image.crop(bounds)
            thumb.putalpha(mask.crop(bounds))
            return ImageOps.contain(thumb, (self.pixels(29), self.pixels(29)))

        self.thumbnail = lru_cache(64)(thumbnail)
        self.frame.bind("<Destroy>", self.close)
        self.body = ttk.Frame(self.frame)
        self.body.pack(fill="both", expand=True)
        self.tool_panel = ttk.Frame(self.body, padding=px(7), style="Design.Surface.TFrame")
        self.left = ttk.Frame(self.body, padding=px(7), style="Design.Surface.TFrame")
        title = line(self.tool_panel)
        ttk.Label(title, text="抠像工具", style="Section.TLabel").pack(side="left")
        self.count = ttk.Label(title, style="Muted.TLabel")
        self.count.pack(side="right")
        actions = line(self.tool_panel)
        self.auto = button(actions, "自动抠像", self.detect, "Primary.TButton")
        self.hand = button(actions, "手动抠像", self.begin_manual, "TButton")
        self.message = ttk.Label(self.tool_panel, style="Muted.TLabel", wraplength=px(210))
        self.tools = ttk.Frame(self.tool_panel)
        if (art.directory(self.key) / "saved.json").is_file():
            button(line(self.tool_panel), "复用已保存抠像", self.reuse)
        self.filters = line(self.tool_panel)
        self.mask_row = line(self.tool_panel)
        self.show = check(self.mask_row, "显示蒙版", False, lambda _: editor._schedule())
        ttk.Label(self.left, text="图层管理", style="Section.TLabel").pack(anchor="w")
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
        self.props = ttk.Frame(self.body, padding=px(7), style="Design.Surface.TFrame")
        self.narrow = True
        self.frame.bind("<Configure>", self.layout_panels, add=True)
        editor.canvas.bind("<Motion>", self.brush_cursor, add=True)
        editor.canvas.bind("<Leave>", lambda _: editor.canvas.delete("brush-outline"), add=True)
        self.restore(saved)
        self.layout_panels()

    def close(self, event):
        if event.widget is self.frame:
            for callback in (self.poll, self.preview_poll):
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
        if not keep_manual:
            self.selected.clear()
        self.rendered = None
        for child in self.filters.winfo_children():
            if child != self.count:
                child.destroy()
        self.number(self.filters, "识别阈值", self.state["threshold"], 0, 100, self.threshold, "%")
        self.update()

    def reflow(self, narrow):
        self.narrow = narrow
        self.layout_panels()

    def layout_panels(self, _=None):
        wide = not self.narrow and self.frame.winfo_width() >= self.pixels(790)
        if wide == self.wide:
            return
        self.wide = wide
        for index, panel in enumerate((self.tool_panel, self.left, self.props)):
            panel.grid(row=0 if wide else index, column=index if wide else 0,
                       sticky="nsew", padx=px(3), pady=px(3))
        for column, minimum in enumerate((235, 180, 340)):
            self.body.columnconfigure(column, minsize=self.pixels(minimum) if wide else 0,
                                      weight=int(column == (2 if wide else 0)))
        self.properties(self.targets())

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
        box = (event.x - radius, event.y - radius, event.x + radius, event.y + radius)
        canvas.create_oval(*box, outline="#182120", width=3, tags="brush-outline")
        canvas.create_oval(*box, outline="#ffffff", tags="brush-outline")

    def remember(self):
        self.editor._record_history(self.editor._snapshot(), tab=2)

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
        entry = RoundedEntry(row, width=6, textvariable=text, capsule=True)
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
            "自动抠像", "重新识别会更新人物图层，已有画笔编辑将保留。继续吗？", parent=self.window
        ):
            return
        self.stop_manual()
        snapshot = deepcopy(self.state["layers"])

        def install(records):
            if snapshot != self.state["layers"]:
                self.status("图层已有新修改，已保留当前编辑。")
                return
            self.remember()
            painted = [item for item in snapshot if item.get("brush")]
            matched = set()
            for item in painted:
                best = max(records, key=lambda record: art.overlap(item, record), default=None)
                if best is not None and art.overlap(item, best) >= 0.3:
                    self.replace_base(item, best)
                    matched.add(best["instance"])
            fresh = [art.layer(record, n) for n, record in enumerate(records, 1)
                     if record["instance"] not in matched]
            self.state["layers"] = fresh[::-1] + painted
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
        self.filters.pack_forget()
        self.tools.pack(fill="x", before=self.mask_row)
        toolbar = line(self.tools)
        self.box_tool = button(toolbar, "框选", lambda: self.set_tool("矩形框选"), "TButton")
        self.brush_switch = SegmentedSwitch(
            toolbar, ("画笔", "橡皮擦"), lambda index: self.set_tool("橡皮擦" if index else "画笔"),
            secondary=True, width=116, compact=True,
        )
        self.brush_switch.pack(side="left", padx=px(2))
        history = line(self.tools)
        button(history, "完成", self.finish_manual, "Primary.TButton", side="right")
        button(history, "↷", lambda: self.editor._restore_history(True), side="right")
        button(history, "↶", self.editor._restore_history, side="right")
        self.number(line(self.tools), "蒙版显示透明度", self.mask_opacity, 0, 100,
                    self.set_mask_opacity, "%", history=False)
        self.brush_tools = ttk.Frame(self.tools)
        self.number(line(self.brush_tools), "画笔大小", self.brush_size, 2, 150,
                    lambda v: setattr(self, "brush_size", v), "px", history=False)
        self.number(line(self.brush_tools), "硬度", self.brush_hardness, 0, 100,
                    lambda v: setattr(self, "brush_hardness", v), "%", history=False)
        self.set_tool("画笔")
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
        self.cancel_pending()
        if self.manual:
            self.show.set(False)
            self.editor.canvas.delete("人物框选")
        self.manual = False
        self.gesture = self.box = None
        self.tools.pack_forget()
        self.filters.pack(fill="x", before=self.mask_row)
        self.editor.canvas.delete("brush-outline")
        for widget in self.tools.winfo_children():
            widget.destroy()
        self.status("")

    def finish_manual(self):
        if not self.job:
            self.stop_manual()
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
                item = art.layer(result, len(layers) + 1)
                item["id"] = target_id
                layers.append(item)
            self.selected = {target_id}

        self.submit(art.correct, (self.image, self.key, [], box, item), apply)

    @staticmethod
    def replace_base(item, record):
        x, y, width, height, _ = record["origin"]
        bounds = x - width / 2, y - height / 2, x + width / 2, y + height / 2
        item["rect"] = art.projected(item, bounds, (0, 0))
        item.update(record, instance=item["instance"], edited=True)
        item.pop("matte", None)

    def paint(self, item, points):
        self.remember()
        if item is None:
            blank = Image.new("L", self.image.size)
            record = {
                "instance": uuid4().hex, "version": art.save_mask(self.key, blank),
                "model": "manual", "score": None, "prompts": [], "box": None,
                "origin": [*points[0], self.brush_size, self.brush_size, 0],
            }
            item = art.layer(record, len(self.state["layers"]) + 1)
            self.state["layers"].append(item)
        item.setdefault("brush", []).append(
            [self.tool == "画笔", self.brush_size, self.brush_hardness, points]
        )
        item["edited"] = True
        self.selected = {item["id"]}
        self.update()

    def select_background(self, _):
        self.selected.clear()
        self.update()

    def select(self, item, multiple=False, whole_group=False):
        ids = {
            i["id"]
            for i in self.items()
            if i is item or (whole_group and item.get("group") and i.get("group") == item["group"])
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
            if group:
                self.closed_groups.add(group)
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
        if not self.selected and items and not self.manual:
            self.selected.add(items[-1]["id"])
        self.count.configure(text=f"识别 {len({i['instance'] for i in items})} 人")
        self.group_previews.clear()
        for row in self.layers.winfo_children():
            row.destroy()
        groups = {}
        for item in reversed(items):
            if group := item.get("group"):
                groups.setdefault(group, []).append(item)
        seen = set()
        for item in reversed(items):
            group = item.get("group")
            members = groups.get(group, ())
            if len(members) > 1:
                if group in seen:
                    continue
                seen.add(group)
                self.group_row(group, members)
                if group in self.closed_groups:
                    continue
                for member in members:
                    self.layer_row(member, indent=True)
            else:
                self.layer_row(item)
        background = ttk.Label(self.layers, text="▣   实拍背景", style="Muted.TLabel")
        background.pack(anchor="w", padx=px(8))
        if self.manual:
            background.bind("<Button-1>", self.select_background)
        targets = self.targets()
        unlocked = targets and not any(i["locked"] for i in targets)
        for n, widget in enumerate(self.buttons):
            allowed = unlocked and (n != 2 or len(targets) > 1)
            widget.state(["!disabled" if allowed else "disabled"])
        self.properties(targets if unlocked else [])
        self.editor._schedule()

    def group_row(self, group, members):
        closed = group in self.closed_groups
        row = line(self.layers)

        def toggle():
            self.closed_groups.symmetric_difference_update({group})
            self.update()

        button(row, "▸" if closed else "▾", toggle)
        label = RoundedAction(row, text=f"组合 · {len(members)}", width=1, style="TButton")
        label.pack(side="left", fill="x", expand=True)
        if all(i["id"] in self.selected for i in members):
            label.state(["selected"])
        label.bind("<ButtonRelease-1>", lambda e: self.select(members[0], bool(e.state & 5), True))
        if closed:
            preview = ttk.Label(row)
            preview.pack(side="right")
            self.group_previews[group] = (preview, members, None)
            self.update_group_previews()
            preview.bind("<ButtonRelease-1>", lambda e: self.select(members[0], bool(e.state & 5), True))

    def update_group_previews(self):
        for group, (preview, members, previous) in self.group_previews.items():
            current = deepcopy(members)
            if current == previous:
                continue
            size = self.pixels(29)
            image = Image.new("RGBA", (size, size))
            rects = [i["rect"] for i in members]
            (left, _, right), (top, _, bottom) = TemplateEditor.alignment_bounds(rects)
            scale = size / max(1, right - left, bottom - top)
            offset = (size / scale / 2 - (left + right) / 2, size / scale / 2 - (top + bottom) / 2)
            for item in reversed(members):
                if not item["visible"]:
                    continue
                try:
                    photo, bounds = self.assets(art.mask_key(item))
                    if photo is not None:
                        art.place(image, photo, art.projected(item, bounds, offset),
                                  scale, layer=item, alpha_artwork=True)
                except (OSError, ValueError):
                    continue
            preview.image = ImageTk.PhotoImage(image, master=preview)
            preview.configure(image=preview.image)
            self.group_previews[group] = (preview, members, current)

    def layer_row(self, item, indent=False):
        row = line(self.layers)
        if indent:
            ttk.Label(row, text=" ").pack(side="left", padx=px(4))
        self.layer_icon(row, item, "visible", "visible" if item["visible"] else "hidden", "left")
        preview = ttk.Label(row)
        preview.pack(side="left")
        try:
            thumb = self.thumbnail(item.get("matte") or item["version"], art.brush_key(item))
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

    def section(self, name, reset, parent=None):
        def toggle():
            self.collapsed.symmetric_difference_update({name})
            self.update()

        row = line(parent if parent is not None else self.props)
        button(row, ("▸ " if name in self.collapsed else "▾ ") + name, toggle)
        button(row, "恢复原位" if name == "变换" else "重置", reset, side="right")
        return name not in self.collapsed

    def properties(self, targets):
        for child in self.props.winfo_children():
            child.destroy()
        if not targets:
            return
        item = targets[0]
        title = item["name"] if len(targets) == 1 else f"已选 {len(targets)} 个图层"
        ttk.Label(self.props, text=title + " · 属性", style="Section.TLabel").pack(anchor="w")
        ttk.Separator(self.props).pack(fill="x", pady=px(5))

        top = line(self.props)
        transforms = ttk.Frame(top)
        appearance = ttk.Frame(top)
        for panel in (transforms, appearance):
            panel.pack(side="left" if self.wide else "top", fill="both", expand=True,
                       padx=px(3) if self.wide else 0, anchor="n")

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

        if self.section("变换", lambda: reset(["rect", "flip_x", "flip_y", "aspect"]), transforms):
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
                    row = line(transforms)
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

            scale_row = line(transforms)
            self.number(scale_row, "缩放", 100 * rect[2] / item["origin"][2], 1, 400, scale, "%")
            scale_widget = next(w for w in scale_row.winfo_children() if isinstance(w, CanvasScale))

            def finish_scale(event):
                scale_widget.release(event)
                self.update()
                return "break"

            scale_widget.bind("<ButtonRelease-1>", finish_scale)
            row = line(transforms)
            for key, label in (("aspect", "锁定比例"), ("flip_x", "水平翻转"), ("flip_y", "垂直翻转")):
                check(row, label, item.get(key, key == "aspect"), lambda v, k=key: flag(k, v))
        effects = {"shadow", "stroke", "opacity", "asset_blur"}
        effects.update(k for i in targets for k in i if k.startswith(("shadow_", "stroke_")))
        if self.section("外观", lambda: reset(effects), appearance):
            TemplateEditor.show_layer_appearance(self, appearance, targets)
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
        opacity = self.mask_opacity / 100
        signature = (background, reference, state, show, selected, opacity, matrix.tobytes())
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
                        mask = art.painted_mask(self.key, item.get("matte") or item["version"], art.brush_key(item))
                        warped = cv2.warpPerspective(np.asarray(mask), matrix, reference.size)
                        strength = opacity if item["id"] in selected else opacity * 0.4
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
                self.update_group_previews()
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
        if not panel or self.editor.before or not hasattr(self, "matrix"):
            return
        x, y = self.point(event, panel)
        if self.reference_panel(panel):
            if self.manual and not self.job and 0 <= x < self.image.width and 0 <= y < self.image.height:
                targets = self.targets()
                if targets and (len(targets) != 1 or targets[0]["locked"]):
                    self.status("请选择一个未锁定的人物，或选中实拍背景来新增人物。")
                    return
                item = targets[0] if targets else None
                if self.tool == "矩形框选":
                    self.gesture = ("box", panel, (x, y), item)
                elif item is not None or self.tool == "画笔":
                    self.gesture = ("brush", panel, (x, y), item, [[x, y]])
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
        if kind == "brush":
            _, points = params
            if math.dist(points[-1], (a, b)) >= 1:
                canvas = self.editor.canvas
                canvas.create_line(*self.screen(points[-1], panel), event.x, event.y,
                                   width=max(1, self.brush_size * self.matrix[0, 0]),
                                   capstyle="round", stipple="gray50",
                                   fill="#54dba2" if self.tool == "画笔" else "#ff6464",
                                   tags="人物框选")
                points.append([a, b])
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
