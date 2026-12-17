"""Export settings and a bounded interactive preview."""
from math import atan2, degrees, isfinite
import os
from pathlib import Path
import tkinter as tk
from tkinter import filedialog, messagebox, ttk

from PIL import Image, ImageTk

from . import export_output as output
from . import export_templates as templates
from .export_template_editor import edit_template
from .color_picker import ColorPicker, HEX_COLOR
from .component_styles import canvas_colors
from .controls import RoundedAction, SegmentedSwitch
from .dock import DockedWorkspace
from .dpi import layout_pixels, layout_units
from .popup import Tooltip
from .drawn_controls import CanvasScale, RoundedEntry, bind_numeric_scrub
from .theme import ERROR


class ExportPanel:
    def __init__(self, studio, parent, state):
        self.studio, self.state = studio, state
        self.app = studio.app
        self.item = self.data = None
        self.preview_task = self.timer = self.color_picker = self.pending_export = None
        self.frame = 0
        self.bounds = None
        self.rendered_frames = 72
        self.color = state.get("color", "#b9dcf6")
        self.seen_color = None

        self.workspace = ttk.Frame(parent)
        self.workspace.pack(fill="both", expand=True)
        self.editor_host = None
        self.dock = DockedWorkspace(self.workspace, self.app.workspace_docks.setdefault("对比图", {}),
                                    name="作品参数", fixed=True, fit_controls=True)
        self.dock.pack(fill="both", expand=True)
        tools = self.dock.controls
        actions = ttk.Frame(self.dock.panel, padding=layout_units((8, 4, 8, 8)))
        actions.pack(side="bottom", fill="x")
        self.export_button = RoundedAction(actions, text="导出对比图", command=self.save, style="Primary.TButton")
        self.export_button.pack(fill="x", pady=layout_units(3))
        self.folder_button = RoundedAction(actions, text="打开结果文件夹", command=self.open_folder)
        self.folder_button.pack(fill="x")
        self.folder_button.state(["!disabled" if self.studio.state.get("last_export_folder") else "disabled"])
        self.export_feedback = ttk.Label(actions, style="Muted.TLabel", anchor="center")
        feedback_tip = Tooltip(self.export_feedback)
        self.export_feedback.bind("<Enter>", lambda _: feedback_tip.set(self.last_export_path), add=True)
        self.last_export_path = ""


        self.kind = tk.StringVar(master=tools, value=state.get("kind", "对比图"))
        self.mode = tk.StringVar(master=tools, value=state.get("mode", "上下"))
        self.percent = tk.DoubleVar(master=tools, value=0 if state.get("full_hd") else state.get("size_percent", state.get("export_scale", 100)))
        self.preset = "hd" if self.percent.get() == 0 else state.get("size_preset")
        self.custom_template_scale = state.get("custom_template_scale", 1.0)
        if self.preset == "template":
            self.preset = "original"
            self.percent.set(100)
        if self.preset is None and self.percent.get() == 100:
            self.preset = "original"
        self.border = tk.DoubleVar(master=tools, value=state.get("border_percent", 2))
        self.fraction = tk.DoubleVar(master=tools, value=state.get("fraction", .5))
        self.angle = tk.DoubleVar(master=tools, value=state.get("angle", 0))
        self.interval = tk.DoubleVar(master=tools, value=state.get("interval", state.get("gif_seconds", 2) / 2))
        self.loop = tk.BooleanVar(master=tools, value=state.get("loop", True))

        self.kind_switch = SegmentedSwitch(tools, ("对比图", "单图导出"),
                                           lambda single: self.kind.set(output.SINGLE if single else "对比图"),
                                           stretch=True)
        self.kind_switch.pack(fill="x", pady=layout_units(3))
        self.appearance = state.get("appearance", "普通边框")
        self.template_items = templates.templates()
        self.template = next((item for item in self.template_items if item["id"] == state.get("template")), None)
        self.appearance_bar = ttk.Frame(tools)
        self.appearance_switch = SegmentedSwitch(
            self.appearance_bar, ("默认边框", "自定义边框"),
            lambda custom: self.set_appearance("自定义模板" if custom else "普通边框"), stretch=True)
        self.appearance_switch.pack(fill="x", pady=layout_units(3))
        self.template_panel = ttk.Frame(tools)
        self.template_cards = ttk.Frame(self.template_panel)
        self.template_cards.pack(fill="x")
        self.template_notice = ttk.Label(self.template_panel, style="Muted.TLabel", wraplength=layout_units(280))
        self.template_notice.pack(fill="x")
        self.buttons(self.template_panel, (("导入模板", "import"), ("新建模板", "new")), self.template_action)
        self.refresh_templates()
        self.compare = ttk.Frame(tools)
        self.compare.pack(fill="x")
        framing = state.get("photo_framing", output.CROP)
        self.photo_framing = tk.StringVar(tools, value=output.CONTAIN if framing == output.CONTAIN else output.CROP)
        self.framing_row = ttk.Frame(self.compare)
        ttk.Label(self.framing_row, text="实拍适配").pack(anchor="w", pady=layout_units((8, 2)))
        self.framing_switch = SegmentedSwitch(
            self.framing_row, (output.CROP, output.CONTAIN),
            lambda contain: self.photo_framing.set(output.CONTAIN if contain else output.CROP), stretch=True)
        self.framing_switch.pack(fill="x")
        self.compare_heading = ttk.Label(self.compare, text="对比形式")
        self.compare_heading.pack(anchor="w", pady=layout_units((8, 2)))
        self.mode_buttons = self.buttons(self.compare, (("上下", "上下"), ("左右", "左右"),
                                         ("分割", "分割"), ("GIF", output.GIF)), self.mode.set)
        self.border_options = ttk.Frame(self.compare)
        slider, line = self.scale(self.border_options, "边框宽度", self.border, 0, 20)
        self.border_label = ttk.Label(line)
        self.border_label.pack(side="right")
        bind_numeric_scrub((line.winfo_children()[0], self.border_label), slider.get, slider.set,
                           minimum=0, maximum=20, step=0.1)
        ttk.Label(self.border_options, text="边框颜色").pack(anchor="w", pady=layout_units((6, 2)))
        color_row = ttk.Frame(self.border_options)
        color_row.pack(fill="x")
        self.swatch = tk.Canvas(color_row, width=layout_units(20), height=layout_units(20),
                                highlightthickness=1, highlightbackground="#45494e",
                                cursor="hand2", takefocus=True)
        self.swatch.pack(side="left", padx=layout_units((5, 3)))
        self.swatch.bind("<Button-1>", self.choose_color)
        self.swatch.bind("<space>", self.choose_color)
        self.border_hex = tk.StringVar(color_row)
        entry = RoundedEntry(color_row, textvariable=self.border_hex, width=10)
        entry.pack(side="left")
        entry.bind_commit(self.apply_border_hex)
        entry.bind("<Escape>", lambda _: self.update_swatch(), add=True)
        self.update_swatch()

        self.split_options = ttk.Frame(self.compare)
        slider, line = self.scale(self.split_options, "分割位置", self.fraction, 0, 1)
        self.position_label = ttk.Label(line)
        self.position_label.pack(side="right")
        bind_numeric_scrub((line.winfo_children()[0], self.position_label), slider.get, slider.set,
                           minimum=0, maximum=1, step=0.01)
        slider, line = self.scale(self.split_options, "分割角度", self.angle, 0, 360)
        self.angle_label = ttk.Label(line)
        self.angle_label.pack(side="right")
        bind_numeric_scrub((line.winfo_children()[0], self.angle_label), slider.get, slider.set,
                           minimum=0, maximum=360, step=1)
        self.angle_buttons = self.buttons(self.split_options, (("│", "vertical"), ("─", "horizontal"),
                                           ("╲", "up"), ("╱", "down")), self.set_angle, columns=4)
        for key, label in (("vertical", "垂直"), ("horizontal", "水平"), ("up", "对角左上"), ("down", "对角左下")):
            button = self.angle_buttons[key]
            tip = Tooltip(button)
            button.bind("<Enter>", lambda _, t=tip, message=label: t.set(message), add=True)

        self.gif_options = ttk.Frame(self.compare)
        slider, line = self.scale(self.gif_options, "切换间隔", self.interval, .5, 6)
        self.interval_label = ttk.Label(line)
        self.interval_label.pack(side="right")
        bind_numeric_scrub((line.winfo_children()[0], self.interval_label), slider.get, slider.set,
                           minimum=0.5, maximum=6, step=0.05)
        ttk.Checkbutton(self.gif_options, text="循环播放", variable=self.loop).pack(anchor="w")

        self.border_section = ttk.Separator(tools, style="Design.TSeparator")
        self.border_section.pack(fill="x", pady=layout_units(9))
        ttk.Label(tools, text="输出设置", style="Section.TLabel").pack(anchor="w")
        self.crop_label = ttk.Label(tools)
        self.crop_label.pack(anchor="w", pady=layout_units(4))
        self.reference_crop_row = ttk.Frame(tools)
        self.reference_size_label = ttk.Label(self.reference_crop_row)
        self.reference_size_label.pack(side="left")
        ttk.Label(self.reference_crop_row, text="已裁切铺满", foreground=ERROR).pack(
            side="left", padx=(layout_units(6), 0))
        slider, line = self.scale(tools, "输出尺寸", self.percent, 0, 100, command=self.set_percent)
        percent_unit = ttk.Label(line, text="%")
        percent_unit.pack(side="right")
        bind_numeric_scrub((line.winfo_children()[0], percent_unit), slider.get, slider.set,
                           minimum=0, maximum=100)
        self.percent_field = self.number(line, lambda n: self.set_percent(n, sync_slider=True))
        self.percent_field[0].pack(side="right")
        endpoints = ttk.Frame(tools)
        endpoints.pack(fill="x")
        ttk.Label(endpoints, text="1080p", style="Muted.TLabel").pack(side="left")
        ttk.Label(endpoints, text="原片尺寸", style="Muted.TLabel").pack(side="right")
        self.size_buttons = self.buttons(tools, (("1080p", "hd"), ("实际裁切", "actual"),
                                         ("原片尺寸", "original")), self.set_preset, columns=3)
        self.panel_size_label = ttk.Label(tools)
        self.panel_size_label.pack(anchor="w")
        ttk.Label(tools, text="最终分辨率").pack(anchor="w", pady=layout_units((6, 2)))
        resolution = ttk.Frame(tools)
        resolution.pack(fill="x")
        for axis, name in enumerate(("W", "H")):
            column = ttk.Frame(resolution)
            column.pack(side="left", fill="x", expand=True, padx=layout_units(2))
            caption = ttk.Label(column, text=name)
            caption.pack(side="left")
            unit = ttk.Label(column, text="px")
            unit.pack(side="right")
            apply = lambda value, index=axis: self.set_dimension(index, value)
            control = self.number(column, apply)
            field = control[0]
            field.pack(fill="x", expand=True)

            def read(entry=field):
                text = entry.get()
                return float(text) if text.isdecimal() else None

            bind_numeric_scrub((caption, unit), read, apply, minimum=1, step=10)
            if axis == 0:
                self.width_field = control
            else:
                self.height_field = control

        self.canvas = tk.Canvas(self.dock.preview, name="comparison_canvas", highlightthickness=0)
        self.canvas.pack(fill="both", expand=True)
        preview_controls = ttk.Frame(self.dock.preview)
        preview_controls.pack(side="bottom", fill="x", before=self.canvas)
        self.zoom = tk.DoubleVar(master=self.canvas, value=state.get("preview_zoom", 100))
        ttk.Label(preview_controls, text="预览缩放").pack(side="left", padx=layout_units(6))
        CanvasScale(preview_controls, from_=25, to=100, variable=self.zoom,
                    length=layout_pixels(preview_controls)(100)).pack(side="left")
        for variable in (self.kind, self.mode, self.photo_framing, self.border, self.fraction, self.angle, self.interval, self.loop, self.zoom):
            variable.trace_add("write", self.changed)
        self.canvas.bind("<Configure>", self.queue_draw)
        self.canvas.bind("<Map>", self.queue_draw)
        self.canvas.bind("<Unmap>", self.stop_timer)
        self.canvas.bind("<Destroy>", self.destroy_preview)
        self.canvas.bind("<<ThemeChanged>>", self.queue_draw)
        self.canvas.bind("<Button-1>", self.drag_split)
        self.canvas.bind("<B1-Motion>", self.drag_split)
        self.dock.set_mode("导出", "right")
        self.changed()

    @staticmethod
    def buttons(parent, choices, command, *, columns=2):
        row = ttk.Frame(parent)
        row.pack(fill="x", pady=layout_units(3))
        for i in range(columns):
            row.columnconfigure(i, weight=1, uniform="buttons")
        result = {}
        for i, (label, value) in enumerate(choices):
            button = RoundedAction(row, text=label, width=1, command=lambda v=value: command(v))
            button.grid(row=i // columns, column=i % columns, sticky="ew", padx=layout_units(2), pady=layout_units(2))
            result[value] = button
        return result

    @staticmethod
    def scale(parent, label, variable, minimum, maximum, *, command=None):
        line = ttk.Frame(parent)
        line.pack(fill="x", pady=layout_units((5, 0)))
        ttk.Label(line, text=label).pack(side="left")
        slider = CanvasScale(parent, from_=minimum, to=maximum, variable=variable, command=command)
        slider.pack(fill="x")
        return slider, line

    @staticmethod
    def number(parent, apply, suffix=""):
        field = RoundedEntry(parent, width=7, justify="center")
        def submit(_=None):
            try:
                value = float(field.get().strip().removesuffix(suffix))
            except ValueError:
                value = float("nan")
            if isfinite(value):
                apply(value)
            return "break"
        field.bind_commit(submit)
        return field, suffix

    @property
    def template_active(self):
        return self.kind.get() != output.SINGLE and self.appearance == "自定义模板"

    def set_appearance(self, value):
        self.appearance = value
        self.changed()

    def refresh_templates(self):
        for child in self.template_cards.winfo_children():
            child.destroy()
        self.template_thumbs = []
        self.template_name_buttons = {}
        for column in range(2):
            self.template_cards.columnconfigure(column, weight=1, uniform="templates")
        for index, item in enumerate(self.template_items):
            frame = ttk.Frame(self.template_cards)
            frame.grid(row=index//2, column=index%2, sticky="nsew",
                       padx=layout_units(3), pady=layout_units(3))
            card = tk.Canvas(frame, width=1, height=layout_units(94), highlightthickness=0, takefocus=False)
            card.pack(fill="x")
            preview = templates.library()/item["id"]/"thumbnail.png"
            thumb = None
            try:
                with Image.open(preview) as image:
                    px = layout_pixels(card)
                    image.thumbnail((px(140), px(94)), Image.Resampling.LANCZOS)
                    thumb = ImageTk.PhotoImage(image, master=card)
                self.template_thumbs.append(thumb)
            except OSError:
                pass
            card.bind("<Configure>", lambda _, c=card, value=item, image=thumb: self.draw_template_card(c, value, image))
            card.bind("<<ThemeChanged>>", lambda _, c=card, value=item, image=thumb: self.draw_template_card(c, value, image))
            button = RoundedAction(frame, text=item["name"], width=1,
                                   command=lambda value=item: self.select_template(value))
            button.pack(fill="x")
            button.bind("<Double-Button-1>", lambda _, value=item, control=button: self.rename_template(value, control))
            self.template_name_buttons[item["id"]] = button
        self.update_template_selection()

    def draw_template_card(self, card, item, thumb):
        card.delete("all")
        background, _ = canvas_colors(card)
        card.configure(background=background)
        width, height = card.winfo_width(), card.winfo_height()
        card.create_rectangle(0, 0, width, height, fill=background, outline="", tags="preview")
        if thumb:
            card.create_image(width/2, height/2, image=thumb, tags="preview")
        card.tag_bind("preview", "<Button-1>", lambda _: self.select_template(item))
        px = layout_pixels(card)
        radius, gap = px(10), px(4)
        actions = (("delete", "×"), ("edit", "✎"))
        for index, (key, icon) in enumerate(actions):
            x = width-gap-radius-index*(2*radius+gap)
            y = gap+radius
            shape = card.create_oval(x-radius, y-radius, x+radius, y+radius, fill="#292d32",
                                     outline="#68717a", tags=key)
            card.create_text(x, y, text=icon, fill="#ffffff", tags=key)
            card.tag_bind(key, "<Button-1>", lambda _, action=key: self.template_action(action, item))
            card.tag_bind(key, "<Enter>", lambda _, oval=shape: card.itemconfigure(oval, fill="#505963"))
            card.tag_bind(key, "<Leave>", lambda _, oval=shape: card.itemconfigure(oval, fill="#292d32"))

    def update_template_selection(self):
        selected = self.template["id"] if self.template else None
        for key, button in self.template_name_buttons.items():
            button.state(["selected" if key == selected else "!selected"])

    def select_template(self, item):
        self.template = item
        self.update_template_selection()
        self.changed()

    def template_action(self, action, item=None):
        parent = self.studio.page.winfo_toplevel()
        if action in ("import", "new", "edit"):
            if action != "edit" or item:
                importing = action == "import" or (action == "edit" and item.get("imported", False))
                self.open_template_editor(importing, item if action == "edit" else None)
            return
        if not item:
            return
        try:
            if action == "delete":
                if messagebox.askyesno("删除模板", f"删除「{item['name']}」？", parent=parent):
                    (templates.library()/item["id"]/"template.json").unlink()
                    if self.template and self.template["id"] == item["id"]:
                        self.template = None
                    self.template_items = templates.templates()
                    self.refresh_templates()
                    self.changed()
        except (OSError, ValueError) as error:
            messagebox.showerror("无法更新模板", str(error), parent=parent)

    def open_template_editor(self, importing, item):
        if self.app.busy or self.editor_host is not None:
            return
        if self.color_picker is not None:
            self.color_picker.cancel()
        self.stop_timer()
        self.app.busy = True
        self.dock.pack_forget()
        host = self.editor_host = ttk.Frame(self.workspace)
        host.pack(fill="both", expand=True)

        next_action = None

        def restore(event):
            if event.widget is editor.window and self.workspace.winfo_exists():
                self.workspace.after_idle(finish)

        def finish():
            self.restore_template_workspace()
            if next_action:
                next_action()

        def clear_action():
            nonlocal next_action
            next_action = None

        def request_leave(action=None, *, closing=False):
            nonlocal next_action
            if getattr(editor, "leave_prompt", None) is None:
                next_action = action
                editor.confirm_leave(closing=closing, on_stay=clear_action)

        def outside_click(event):
            if event.widget is not editor.window:
                return
            target = editor.window.winfo_containing(event.x_root, event.y_root)
            widget = target
            while widget is not None:
                if widget is editor.window:
                    return
                widget = widget.master
            if target is not None:
                navigation = getattr(self.app, "template_navigation", ())
                action = target.invoke if target in navigation else None
                request_leave(action)
            return "break"

        try:
            editor = edit_template(host, self.data[2] if self.data else (None, None), self.template_saved,
                                   importing=importing, template=item,
                                   optimizations={key: getattr(self.app, key, True)
                                                  for key, _ in templates.PREVIEW_OPTIMIZATIONS})
        except Exception:
            self.restore_template_workspace()
            raise
        self.app.template_leave_handler = request_leave
        editor.window.bind("<Destroy>", restore, add=True)
        editor.window.bind("<ButtonRelease-1>", outside_click, add=True)

    def restore_template_workspace(self):
        for child in self.workspace.winfo_children():
            if child is not self.dock:
                child.destroy()
        self.editor_host = None
        self.app.template_leave_handler = None
        self.app.busy = False
        self.dock.pack(fill="both", expand=True)
        self.changed()

    def rename_template(self, item, button):
        button.pack_forget()
        entry = RoundedEntry(button.master, width=1)
        entry.insert(0, item["name"])
        entry.pack(fill="x")
        entry.focus_set()
        entry.selection_range(0, "end")

        def cancel(_=None):
            entry.destroy()
            button.pack(fill="x")
            return "break"

        def submit(_):
            name = entry.get().strip()
            if not name or name == item["name"]:
                return cancel()
            try:
                saved = templates.save(dict(item, name=name))
            except (OSError, ValueError) as error:
                cancel()
                messagebox.showerror("无法重命名模板", str(error), parent=self.studio.page)
            else:
                self.template_saved(saved)
            return "break"

        entry.bind("<Return>", submit)
        entry.bind("<Escape>", cancel)
        entry.bind("<FocusOut>", cancel)
        return "break"

    def template_saved(self, item):
        self.template_items = templates.templates()
        self.template = item
        self.refresh_templates()
        self.changed()

    def template_scale(self):
        if self.preset == "template-custom":
            return self.custom_template_scale
        crop, original, _, _ = self.data
        window = templates.photo_layer(self.template)["windows"][1]
        hd = 1440 if window[-1] < 1.5 else 1920
        width = crop[0] if self.preset == "actual" else hd + (original-hd)*self.percent.get()/100
        return width / window[2]

    def template_message(self):
        if not self.template:
            return "请选择或创建模板。"
        if not self.data:
            return ""
        scale = self.template_scale()
        w, h = (max(1, round(v*scale)) for v in self.template["size"])
        if max(w,h)>32768 or w*h>templates.MAX_PIXELS:
            return "输出尺寸过大，请降低分辨率。"
        ratio = templates.photo_layer(self.template)["windows"][1][-1]
        crop = self.data[0]
        if abs(crop[0]/crop[1]/ratio-1)>templates.RATIO_TOLERANCE:
            return ("实拍与窗口比例不同时等比留边，截图会填满 16:9 窗口。" if ratio > 1.5
                    else "照片与窗口比例不同，将等比适应并留边。")
        if scale > 1 and any(layer["kind"]=="image" for layer in self.template["layers"]):
            return "部分素材放大后可能降低清晰度。"
        return ""

    @property
    def current_mode(self):
        return output.SINGLE if self.kind.get() == output.SINGLE else self.mode.get()

    def set_percent(self, value, sync_slider=False):
        value = max(0, min(100, float(value)))
        self.preset = "hd" if value == 0 else "original" if value == 100 else None
        if sync_slider:
            self.percent.set(value)
        self.changed()

    def set_preset(self, preset):
        if preset == "actual" and self.data is None:
            return
        self.preset = preset
        if preset == "actual":
            crop, original_width, _, _ = self.data
            self.percent.set(output.size_percent(crop, original_width, output.SINGLE, 0, 0, crop[0],
                                                 reference_size=self.reference_frame_size()))
        else:
            self.percent.set(0 if preset == "hd" else 100)
        self.changed()

    def set_dimension(self, axis, value):
        if self.template_active and self.template and self.data:
            if value > 0:
                self.custom_template_scale = value / self.template["size"][axis]
                self.preset = "template-custom"
                self.changed()
            return
        if self.data:
            crop, original_width, _, _ = self.data
            frame = output.output_size(crop, original_width, 100, "actual",
                                       reference_size=self.reference_frame_size())
            target = output.final_size(frame, self.current_mode, self.border.get())
            if round(value) == target[axis]:
                self.set_preset("actual")
            else:
                self.set_percent(output.size_percent(crop, original_width, self.current_mode,
                                                     self.border.get(), axis, value,
                                                     reference_size=self.reference_frame_size()), sync_slider=True)

    def angles(self):
        w, h = self.dimensions() if self.data else output.FULL_HD
        diagonal = degrees(atan2(w, h))
        return {"vertical": 0, "horizontal": 90, "up": diagonal, "down": 360 - diagonal}

    def set_angle(self, key):
        self.angle.set(self.angles()[key])

    def reference_frame_size(self):
        return self.data[3] if self.data and self.current_mode != output.SINGLE else None

    def export_framing(self):
        return output.CROP if self.preset == "hd" else self.photo_framing.get()

    def cropped_reference_size(self):
        size = self.reference_frame_size()
        if self.preset == "hd" and not self.template_active and size:
            width, height = output.FULL_HD
            if size[0] * height != size[1] * width:
                return size
        return None

    def dimensions(self):
        crop, original_width, _, _ = self.data
        preset = None if self.preset == "template-custom" else self.preset
        return output.output_size(crop, original_width, self.percent.get(), preset,
                                  reference_size=self.reference_frame_size())

    def show_number(self, control, value):
        field, suffix = control
        text = str(value) + (suffix if value != "—" else "")
        if field.get() != text:
            field.delete(0, "end")
            field.insert(0, text)

    def changed(self, *_):
        mode = self.current_mode
        compare = mode != output.SINGLE
        if compare:
            self.appearance_bar.pack(fill="x", before=self.border_section)
        else:
            self.appearance_bar.pack_forget()
        self.kind_switch.select(self.kind.get() == output.SINGLE)
        self.framing_switch.select(self.export_framing() == output.CONTAIN)
        screenshot = self.reference_frame_size()
        mismatch = bool(screenshot and self.data[0][0] * screenshot[1] != self.data[0][1] * screenshot[0])
        if compare and not self.template_active and self.preset != "hd" and mismatch:
            if not self.framing_row.winfo_manager():
                self.framing_row.pack(fill="x", before=self.compare_heading)
        elif self.framing_row.winfo_manager():
            self.framing_row.pack_forget()
        self.appearance_switch.select(self.template_active)
        if self.template_active:
            self.template_panel.pack(fill="x", before=self.border_section)
        else:
            self.template_panel.pack_forget()
        if compare and not self.template_active:
            self.compare.pack(fill="x", before=self.border_section)
        else:
            self.compare.pack_forget()
        active = self.border_options if mode in output.BORDER_MODES else self.split_options if mode == "分割" else (
            self.gif_options if mode == output.GIF else None)
        for options in (self.border_options, self.split_options, self.gif_options):
            if options is active:
                options.pack(fill="x")
            else:
                options.pack_forget()
        if active is not self.border_options and self.color_picker is not None:
            self.color_picker.cancel()
        if mode != output.GIF or not self.loop.get():
            self.stop_timer()
        for buttons, selected in ((self.mode_buttons, mode), (self.size_buttons, self.preset)):
            for key, button in buttons.items():
                button.state(["selected" if key == selected else "!selected"])
        for key, value in self.angles().items():
            self.angle_buttons[key].state(["selected" if abs(self.angle.get() - value) < .05 else "!selected"])
        self.border_label.configure(text=f"{self.border.get():.1f}%")
        self.position_label.configure(text=f"{self.fraction.get():.0%}")
        self.angle_label.configure(text=f"{self.angle.get():.0f}°")
        self.interval_label.configure(text=f"{self.interval.get():.1f}s")
        self.state.update(kind=self.kind.get(), mode=self.mode.get(), size_percent=self.percent.get(), size_preset=self.preset,
                          full_hd=False, photo_framing=self.photo_framing.get(),
                          border_percent=self.border.get(), fraction=self.fraction.get(),
                          angle=self.angle.get(), interval=self.interval.get(), loop=self.loop.get(),
                          preview_zoom=self.zoom.get(), color=self.color, appearance=self.appearance,
                          template=self.template["id"] if self.template else None,
                          custom_template_scale=self.custom_template_scale)
        self.export_button.configure(text="导出实拍照片" if mode == output.SINGLE else
                                     "导出 GIF" if mode == output.GIF else "导出对比图")
        ready = self.data is not None and (mode == output.SINGLE or self.data[2][0] is not None)
        if self.template_active:
            message = self.template_message()
            self.template_notice.configure(text=message)
            ready = ready and self.template and not message.startswith("输出尺寸过大")
            self.export_button.configure(text="导出图片")
        self.export_button.state(["!disabled" if ready and not self.pending_export else "disabled"])
        self.show_number(self.percent_field, f"{self.percent.get():.1f}")
        cropped_reference = self.cropped_reference_size()
        if cropped_reference:
            width, height = cropped_reference
            self.reference_size_label.configure(text=f"截图：{width}×{height}")
            self.reference_crop_row.pack(anchor="w", after=self.crop_label)
        else:
            self.reference_crop_row.pack_forget()
        if mode in output.BORDER_MODES and not self.template_active:
            self.panel_size_label.pack(anchor="w", after=self.size_buttons["hd"].master)
        else:
            self.panel_size_label.pack_forget()
        if self.data:
            crop = self.data[0]
            self.crop_label.configure(text=f"实际裁切：{crop[0]} × {crop[1]}")
            width, height = self.dimensions()
            self.panel_size_label.configure(text=f"单张画面：{width} × {height}")
            width, height = output.final_size((width, height), mode, self.border.get())
            if self.template_active and self.template:
                width, height = (max(1, round(v*self.template_scale())) for v in self.template["size"])
            self.show_number(self.width_field, width)
            self.show_number(self.height_field, height)
        else:
            self.crop_label.configure(text="实际裁切：—")
            self.panel_size_label.configure(text="单张画面：—")
            self.show_number(self.width_field, "—")
            self.show_number(self.height_field, "—")
        self.queue_draw()

    def load(self, item):
        from .studio import watch_preview
        self.item, self.data, self.bounds = item, None, None
        self.frame = 0
        self.stop_timer()
        self.error = ""
        if not item.get("reference"):
            self.kind.set(output.SINGLE)
            self.kind_switch.set_enabled(0, False)
        else:
            self.kind_switch.set_enabled(0, True)
        path = Path(item["path"])
        original = path if item.get("original") else self.app.catalog.root / item["source"]
        paths = [path, original]
        if item.get("reference"):
            paths.append(Path(item["reference"]))
        if not item.get("original") and path.suffix != ".json":
            paths.append(path.with_name("transform.json"))
        future = self.app.previews.request("comparison", paths, lambda: output.read_export_preview(item, original),
                                           variant="export")
        self.future = future
        def ready(result):
            try:
                self.data = result.result()
            except (OSError, ValueError, RuntimeError, KeyError, ImportError) as exc:
                self.error = str(exc)
            if self.data and self.preset == "actual":
                self.set_preset("actual")
            else:
                self.changed()
        self.changed()
        watch_preview(self.canvas, future, ready, lambda: self.future is future)

    def queue_draw(self, _event=None):
        if self.preview_task is None:
            self.preview_task = self.canvas.after_idle(self.draw)

    def stop_timer(self, _event=None):
        if self.timer is not None:
            self.canvas.after_cancel(self.timer)
            self.timer = None

    def destroy_preview(self, _event):
        self.stop_timer()
        if self.preview_task is not None:
            self.canvas.after_cancel(self.preview_task)
            self.preview_task = None

    def tick(self):
        self.timer = None
        self.frame = (self.frame + 1) % self.rendered_frames
        self.queue_draw()

    def draw(self):
        self.preview_task = None
        if not self.canvas.winfo_ismapped():
            return
        w, h = self.canvas.winfo_width(), self.canvas.winfo_height()
        background, foreground = canvas_colors(self.canvas)
        self.canvas.configure(background=background)
        self.canvas.delete("all")
        if not self.data or (self.current_mode != output.SINGLE and self.data[2][0] is None):
            self.canvas.create_text(w / 2, h / 2, text=getattr(self, "error", "") or "正在准备导出预览…",
                                    fill=foreground)
            return
        if self.template_active:
            if not self.template:
                self.canvas.create_text(w/2, h/2, text="请选择或创建模板", fill=foreground)
                return
            tw, th = self.template["size"]
            scale = min(max(1,w-8)/tw, max(1,h-8)/th)*self.zoom.get()/100
            try:
                image = templates.render(self.template, self.data[2], scale)
            except (OSError, ValueError) as error:
                self.canvas.create_text(w/2, h/2, text=str(error), fill=foreground)
                return
            self.photo = ImageTk.PhotoImage(image, master=self.canvas)
            self.canvas.create_image(w/2, h/2, image=self.photo)
            return
        from .studio import border_pixels
        mode = self.current_mode
        size = self.dimensions()
        whole = output.final_size(size, mode, self.border.get())
        ratio = min(max(1, w - 8) / whole[0], max(1, h - 8) / whole[1]) * self.zoom.get() / 100
        small = tuple(max(1, round(value * ratio)) for value in size)
        framing = self.export_framing()
        key = self.future, small, mode == output.SINGLE, framing
        if key != getattr(self, "fit_key", None):
            self.fit_key = key
            self.pictures = output.frame_pair(*self.data[2], small, mode, framing)
        blend = 1 - abs(2 * self.frame / self.rendered_frames - 1)
        image = output.compose(*self.pictures, mode, fraction=self.fraction.get(), angle=self.angle.get(),
                               border=round(border_pixels(size, self.border.get()) * ratio),
                               color=self.seen_color or self.color, blend=blend)
        self.photo = ImageTk.PhotoImage(image, master=self.canvas)
        x, y = (w - image.width) / 2, (h - image.height) / 2
        self.canvas.create_image(x, y, image=self.photo, anchor="nw")
        self.bounds = x, y, image.size
        if mode == "分割":
            _, line = output.split_geometry(image.size, self.fraction.get(), self.angle.get())
            if len(line) == 2:
                self.canvas.create_line(*(value for px, py in line for value in (x + px, y + py)),
                                        fill=foreground, width=2)
        if mode == output.GIF and self.loop.get() and self.timer is None:
            self.timer = self.canvas.after(max(10, round(self.interval.get() * 2000 / self.rendered_frames)), self.tick)

    def drag_split(self, event):
        if self.current_mode == "分割" and self.bounds:
            from math import cos, radians, sin
            x, y, (w, h) = self.bounds
            theta = radians(self.angle.get())
            a, b = cos(theta), -sin(theta)
            lower = min(0, a * w) + min(0, b * h)
            span = abs(a * w) + abs(b * h)
            self.fraction.set(max(0, min(1, (a * (event.x - x) + b * (event.y - y) - lower) / span)))

    def update_swatch(self):
        value = self.seen_color or self.color
        self.swatch.configure(background=value)
        self.border_hex.set(value.upper())

    def apply_border_hex(self, _=None):
        if self.color_picker is not None:
            return
        value = "#" + self.border_hex.get().strip().removeprefix("#").lower()
        if HEX_COLOR.fullmatch(value) and value != self.color.lower():
            self.color = value
            self.changed()
        self.update_swatch()

    def choose_color(self, _=None):
        if self.color_picker is not None:
            self.color_picker.cancel()
            return
        self.apply_border_hex()

        def preview(value):
            self.seen_color = value
            self.update_swatch()
            self.queue_draw()
        def finish(value):
            self.color_picker = self.seen_color = None
            if value:
                self.color = value
            self.update_swatch()
            self.changed()
        self.color_picker = ColorPicker(self.studio.page, self.swatch, self.color, preview, finish,
                                       floating=True, title="边框颜色")

    def open_folder(self):
        folder = self.studio.state.get("last_export_folder")
        if folder:
            try:
                os.startfile(folder)
            except OSError as error:
                messagebox.showerror("无法打开结果文件夹", str(error), parent=self.studio.page)

    def save(self):
        if self.pending_export or self.app.busy or not self.data:
            return
        folder = filedialog.askdirectory(parent=self.studio.page, initialdir=self.studio.state.get("last_export_folder"),
                                         title="选择输出文件夹")
        if not folder:
            return
        item, mode, dimensions = self.item, self.current_mode, self.dimensions()
        cropped_reference = (Path(item.get("reference_source") or item["reference"])
                             if self.cropped_reference_size() else None)
        options = {"fraction": self.fraction.get(), "angle": self.angle.get(), "border_percent": self.border.get(),
                   "color": self.color, "interval": self.interval.get(), "loop": self.loop.get(),
                   "framing": self.export_framing()}
        self.app.busy = True
        self.last_export_path = ""
        self.export_feedback.configure(text="正在导出…")
        self.export_feedback.pack(fill="x", before=self.export_button)
        if self.template_active:
            future = self.app.pool.submit(output.export_template, item, Path(folder), self.template, self.template_scale())
        else:
            future = self.app.pool.submit(output.export, item, Path(folder), mode, dimensions, **options)
        self.pending_export = future
        self.changed()
        def ready():
            if not future.done():
                self.app.root.after(100, ready)
                return
            self.app.busy = False
            self.pending_export = None
            try:
                path = future.result()
            except Exception as error:
                if self.export_feedback.winfo_exists():
                    self.export_feedback.configure(text="导出失败")
                messagebox.showerror("导出失败", str(error), parent=self.studio.page)
            else:
                if cropped_reference is not None:
                    self.app.cropped_export_references.add(cropped_reference)
                    pilgrimage = self.app.pilgrimage_page
                    if pilgrimage is not None:
                        pilgrimage.update_reference_heading()
                self.app.save_linked_business()
                self.studio.state["last_export_folder"] = str(path.parent)
                if self.folder_button.winfo_exists():
                    self.folder_button.state(["!disabled"])
                    self.last_export_path = str(path)
                    self.export_feedback.configure(text="导出完成")
            if self.canvas.winfo_exists():
                self.changed()
        self.app.root.after(100, ready)
