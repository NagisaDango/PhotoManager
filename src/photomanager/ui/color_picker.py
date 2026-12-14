"""In-page HSV color controls for comparison borders."""
from photomanager.ui.controls import RoundedAction
from concurrent.futures import Future
from threading import Thread
from colorsys import hsv_to_rgb, rgb_to_hsv
from functools import lru_cache
import json
from pathlib import Path
import re
from tempfile import NamedTemporaryFile
import tkinter as tk
from photomanager.ui.popup import PopupWindow, work_area
from tkinter import ttk

from PIL import Image, ImageChops, ImageDraw, ImageFilter, ImageOps, ImageTk

from photomanager.storage.paths import data_dir
from .dpi import layout_pixels, layout_units
from .screen_color_picker import capture_screen, pick_screen_color
from .pilgrimage_cards import Tooltip


PRESETS = ("#b9dcf6", "#f4f5f6", "#222731", "#f05b60", "#ffd154", "#55b888", "#765bdb")
HEX_COLOR = re.compile(r"#[0-9a-f]{6}")
PANEL, SURFACE, OUTLINE = "#202327", "#292d33", "#3a4048"
TEXT, MUTED = "#eef0f3", "#b2bac4"


def rgb(hue, saturation, value):
    return tuple(round(channel * 255) for channel in hsv_to_rgb(hue, saturation, value))


def recent_colors(path):
    try:
        colors = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return []
    if not isinstance(colors, list):
        return []
    return list(dict.fromkeys(color for color in colors
                              if isinstance(color, str) and HEX_COLOR.fullmatch(color)))[:7]


def remember_color(path, color):
    history = [color, *(item for item in recent_colors(path) if item != color)][:7]
    pending = None
    try:
        path.parent.mkdir(parents=True, exist_ok=True)
        with NamedTemporaryFile(dir=path.parent, delete=False, mode="w", encoding="utf-8") as stream:
            pending = Path(stream.name)
            json.dump(history, stream)
        pending.replace(path)
    except OSError:
        # A read-only profile should still allow applying a border color.
        pass
    finally:
        if pending is not None:
            try:
                pending.unlink(missing_ok=True)
            except OSError:
                pass


def rounded(image, radius):
    shape = Image.new("L", image.size)
    ImageDraw.Draw(shape).rounded_rectangle((0, 0, image.width - 1, image.height - 1), radius, fill=255)
    image.putalpha(shape)
    return image


@lru_cache(maxsize=1)
def hue_strip(width, height):
    row = Image.new("RGB", (width, 1))
    row.putdata([rgb(x / (width - 1), 1, 1) for x in range(width)])
    return rounded(row.resize((width, height)), height // 2)


def saturation_value(width, height, hue):
    horizontal = Image.new("L", (width, 1))
    horizontal.putdata([round(x * 255 / (width - 1)) for x in range(width)])
    saturated = ImageOps.colorize(horizontal, "white", rgb(hue, 1, 1)).resize((width, height))
    vertical = Image.new("L", (1, height))
    vertical.putdata([round(255 - y * 255 / (height - 1)) for y in range(height)])
    return rounded(ImageChops.multiply(saturated, vertical.resize((width, height)).convert("RGB")), 7)


class ColorPicker:
    """A normal child panel anchored to the comparison toolbar."""

    WIDTH, HEIGHT = 294, 154
    HUE_HEIGHT = 14
    INSET, PAD, RADIUS = 6, 14, 11

    def __init__(self, host, anchor, initial, on_preview, on_close, *, floating=False, title="边框颜色"):
        self.popup = None
        self.screen_capture = None
        self.screen_poll = None
        self.previous_grab = None
        if floating:
            owner = host.winfo_toplevel()
            self.previous_grab = owner.grab_current()
            self.popup = PopupWindow(host)
            self.popup.withdraw()
            self.popup.overrideredirect(True)
            self.popup.transient(owner)
            self.popup.attributes("-topmost", True)
            host = self.popup
        self.host, self.anchor = host, anchor
        self.px = px = layout_pixels(host)
        self.WIDTH, self.HEIGHT, self.HUE_HEIGHT = (px(value) for value in (self.WIDTH, self.HEIGHT, self.HUE_HEIGHT))
        if floating:
            area = work_area(anchor, anchor.winfo_rootx(), anchor.winfo_rooty())
            self.HEIGHT = min(self.HEIGHT, max(px(48), area[3] - area[1] - px(350)))
        self.INSET, self.PAD, self.RADIUS = (px(value) for value in (self.INSET, self.PAD, self.RADIUS))
        self.on_preview, self.on_close = on_preview, on_close
        self.history_path = data_dir() / "recent-border-colors.json"
        style = ttk.Style(host)
        self.panel, self.field, self.outline = PANEL, SURFACE, OUTLINE
        self.text, self.muted, self.error_color = TEXT, MUTED, "#ffb2ae"
        theme = getattr(host._root(), "component_styles", None)
        if theme is not None and theme.light:
            colors = theme.palette
            self.panel, self.field, self.outline = (colors[key] for key in ("Surface", "Control", "Border"))
            self.text, self.muted = colors["TextPrimary"], colors["TextSecondary"]
            self.error_color = "#a12d3b"
        background = style.lookup("TFrame", "background") or self.panel
        self.frame = tk.Canvas(host, name="color_picker", bg=background, highlightthickness=0)
        self.content = tk.Frame(self.frame, bg=self.panel)
        self.code = tk.StringVar(master=self.frame)
        self.error = tk.StringVar(master=self.frame)
        self.hue = self.saturation = self.value = 0.0
        self.last_hue = None
        self.selected = None

        heading = tk.Frame(self.content, bg=self.panel)
        heading.pack(fill="x", pady=layout_units((0, 12)))
        caption = self.label(heading, text=title, font=("Segoe UI", 11, "bold"))
        caption.pack(side="left")
        if self.popup is not None:
            self.popup.drag_from(heading, caption)
        self.flat_button(heading, "×", self.cancel, width=2, font_size=18).pack(side="right")

        self.sv = self.gradient_control("sv", self.HEIGHT + px(6), self.pick_sv)
        self.hue_bar = self.gradient_control("hue", self.HUE_HEIGHT + px(8), self.pick_hue)
        self.hue_image = ImageTk.PhotoImage(hue_strip(self.WIDTH, self.HUE_HEIGHT), master=self.frame)
        self.hue_bar[0].itemconfigure(self.hue_bar[1], image=self.hue_image)

        entry_row = tk.Frame(self.content, bg=self.panel)
        entry_row.pack(fill="x", pady=layout_units((2, 0)))
        self.sample = tk.Canvas(entry_row, width=px(32), height=px(32), bg=self.panel, highlightthickness=0)
        self.sample.pack(side="left", padx=layout_units((0, 10)))
        pipette = tk.Canvas(entry_row, width=px(32), height=px(30), bg=self.field,
                            highlightthickness=1, highlightbackground=self.outline, takefocus=True,
                            cursor="hand2")
        pipette.pack(side="right", padx=layout_units((6, 0)))
        pipette.create_line(*(px(v) for v in (9,22,10,17,18,9,23,14,15,22,9,22)),
                            fill=self.text, width=px(2), joinstyle="round")
        pipette.create_line(*(px(v) for v in (16,8,24,16)), fill=self.text, width=px(2), capstyle="round")
        for event in ("<ButtonRelease-1>", "<Return>", "<space>"):
            pipette.bind(event, self.pick_from_screen)
        tip = Tooltip(pipette)
        pipette.bind("<Enter>", lambda _: tip.set("从屏幕拾色"), add=True)
        hex_field = tk.Frame(entry_row, bg=self.field, highlightbackground=self.outline, highlightthickness=1)
        hex_field.pack(side="left", fill="both", expand=True)
        self.label(hex_field, text="HEX", bg=self.field, fg=self.muted).pack(side="left", padx=layout_units((9, 6)))
        self.entry = tk.Entry(hex_field, name="hex", textvariable=self.code, width=9,
                              relief="flat", bd=0, highlightthickness=0, bg=self.field,
                              fg=self.text, insertbackground=self.text, font=("Segoe UI", 10))
        self.entry.pack(side="left", fill="x", expand=True, pady=layout_units(5))
        self.entry.bind("<Return>", self.preview_hex)
        self.entry.bind("<FocusOut>", self.commit_hex)
        self.flat_button(hex_field, "复制", self.copy_hex, background=self.field, width=5).pack(side="right")
        self.feedback = self.label(self.content, textvariable=self.error, fg=self.error_color)

        self.swatches = []
        self.color_row("预设颜色", PRESETS)
        self.color_row("最近使用", recent_colors(self.history_path))

        style.configure("Picker.TButton", padding=layout_units((12, 6)), background=self.field, foreground=self.text,
                        bordercolor=self.outline, lightcolor=self.field, darkcolor=self.field)
        style.map("Picker.TButton", background=[("active", self.outline)])
        style.configure("Picker.Accent.TButton", padding=layout_units((12, 6)))
        actions = tk.Frame(self.content, bg=self.panel)
        actions.pack(fill="x", pady=layout_units((14, 0)))
        RoundedAction(actions, text="取消", width=10, command=self.cancel,
                   style="Picker.TButton").pack(side="left", expand=True, fill="x", padx=layout_units((0, 5)))
        RoundedAction(actions, text="应用", width=10, command=self.apply,
                   style="Picker.Accent.TButton").pack(side="left", expand=True, fill="x", padx=layout_units((5, 0)))

        self.set_color(initial, notify=False)
        self.frame.bind("<Destroy>", self.cleanup, add=True)
        self.resize_binding = None if floating else host.bind("<Configure>", self.place, add=True)
        self.bind_escape(self.frame)
        self.frame.update_idletasks()
        self.place()
        if self.popup is not None:
            self.popup.deiconify()
            self.popup.update_idletasks()
            self.popup.lift(owner)
            self.popup.grab_set()
            self.entry.focus_force()
        else:
            self.entry.focus_set()
        self.entry.selection_range(0, "end")

    def label(self, parent, **options):
        return tk.Label(parent, **({"bg": self.panel, "fg": self.text, "font": ("Segoe UI", 10), "padx": 0, "pady": 0} | options))

    def flat_button(self, parent, text, command, *, background=None, width, font_size=10):
        return tk.Button(parent, text=text, command=command, width=width, bg=background or self.panel,
                         activebackground=self.outline, fg=self.muted, activeforeground=self.text,
                         relief="flat", bd=0, highlightthickness=0, cursor="hand2", font=("Segoe UI", font_size))

    def gradient_control(self, name, height, callback):
        px = self.px
        canvas = tk.Canvas(self.content, name=name, width=self.WIDTH + px(8), height=height,
                           bg=self.panel, highlightthickness=0, cursor="crosshair")
        canvas.pack(pady=layout_units((0, 8)))
        bitmap = canvas.create_image(px(4), px(3), anchor="nw")
        outline = canvas.create_oval(0, 0, 0, 0, outline="#121418", width=4)
        marker = canvas.create_oval(0, 0, 0, 0, outline="white", width=2)
        canvas.bind("<ButtonPress-1>", callback)
        canvas.bind("<B1-Motion>", callback)
        return canvas, bitmap, outline, marker

    def color_row(self, title, colors):
        self.label(self.content, text=title, fg=self.muted).pack(anchor="w", pady=layout_units((12, 6)))
        row = tk.Frame(self.content, bg=self.panel)
        row.pack(fill="x")
        if not colors:
            self.label(row, text="暂无", fg=self.muted).pack(anchor="w")
        for color in colors:
            button = tk.Button(row, bg=self.panel, activebackground=self.panel, bd=0, highlightthickness=0,
                               cursor="hand2", command=lambda value=color: self.set_color(value))
            button.pack(side="left", padx=layout_units((0, 8)))
            self.swatches.append((color, button))

    def bind_escape(self, widget):
        widget.bind("<Escape>", self.cancel)
        for child in widget.winfo_children():
            self.bind_escape(child)

    def place(self, event=None):
        if event is not None and event.widget is not self.host:
            return
        pad, inset = self.PAD, self.INSET
        width = self.content.winfo_reqwidth() + 2 * (pad + inset)
        height = self.content.winfo_reqheight() + 2 * (pad + inset)
        shadow = Image.new("RGBA", (width, height))
        ImageDraw.Draw(shadow).rounded_rectangle((inset, inset + 3, width - inset, height - inset + 3),
                                                self.RADIUS, fill=(0, 0, 0, 135))
        card = shadow.filter(ImageFilter.GaussianBlur(4))
        ImageDraw.Draw(card).rounded_rectangle((inset, inset, width - inset - 1, height - inset - 1),
                                              self.RADIUS, fill=self.panel, outline=self.outline)
        self.card_image = ImageTk.PhotoImage(card, master=self.frame)
        self.frame.delete("card")
        self.frame.create_image(0, 0, anchor="nw", image=self.card_image, tags="card")
        self.content.place(x=pad + inset, y=pad + inset)
        if self.popup is not None:
            self.popup.place_at(self.anchor, width, height, prefer_left=True)
            self.frame.place(x=0, y=0, width=width, height=height)
            return
        x = self.anchor.winfo_rootx() - self.host.winfo_rootx()
        y = self.anchor.winfo_rooty() - self.host.winfo_rooty() + self.anchor.winfo_height() + 6
        x = max(0, min(x, self.host.winfo_width() - width))
        y = max(0, min(y, self.host.winfo_height() - height))
        self.frame.place(x=x, y=y, width=width, height=height)
        tk.Misc.tkraise(self.frame)

    def cleanup(self, event):
        if event.widget is not self.frame:
            return
        if self.screen_poll is not None:
            self.frame.after_cancel(self.screen_poll)
            self.screen_poll = None
        if self.resize_binding and self.host.winfo_exists():
            self.host.unbind("<Configure>", self.resize_binding)

    def set_color(self, code, *, notify=True):
        channels = [int(code[index:index + 2], 16) / 255 for index in (1, 3, 5)]
        hue, self.saturation, self.value = rgb_to_hsv(*channels)
        if self.saturation:
            self.hue = hue
        self.render(notify=notify)

    @staticmethod
    def ratio(position, offset, extent):
        return min(1, max(0, (position - offset) / (extent - 1)))

    def pick_sv(self, event):
        self.saturation = self.ratio(event.x, self.px(4), self.WIDTH)
        self.value = 1 - self.ratio(event.y, self.px(3), self.HEIGHT)
        self.render()

    def pick_hue(self, event):
        self.hue = self.ratio(event.x, self.px(4), self.WIDTH)
        self.render()

    @staticmethod
    def move_marker(control, x, y):
        canvas, _, outline, marker = control
        for item in (outline, marker):
            canvas.coords(item, x - 5, y - 5, x + 5, y + 5)

    def render(self, *, notify=True):
        if self.last_hue != self.hue:
            self.sv_image = ImageTk.PhotoImage(saturation_value(self.WIDTH, self.HEIGHT, self.hue), master=self.frame)
            self.sv[0].itemconfigure(self.sv[1], image=self.sv_image)
            self.last_hue = self.hue
        px = self.px
        self.move_marker(self.sv, px(4) + self.saturation * (self.WIDTH - 1),
                         px(3) + (1 - self.value) * (self.HEIGHT - 1))
        self.move_marker(self.hue_bar, px(4) + self.hue * (self.WIDTH - 1), px(3) + self.HUE_HEIGHT / 2)
        color = "#%02x%02x%02x" % rgb(self.hue, self.saturation, self.value)
        self.code.set(color)
        if self.selected != color:
            swatch = rounded(Image.new("RGB", (px(32), px(32)), color), px(6))
            self.sample_image = ImageTk.PhotoImage(swatch, master=self.frame)
            self.sample.delete("all")
            self.sample.create_image(0, 0, anchor="nw", image=self.sample_image)
            for preset, button in self.swatches:
                icon = Image.new("RGBA", (px(32), px(28)))
                ImageDraw.Draw(icon).rounded_rectangle(tuple(map(px, (1, 1, 30, 26))), px(6), fill=preset,
                                                       outline="white" if color == preset else self.outline,
                                                       width=2 if color == preset else 1)
                button.swatch = ImageTk.PhotoImage(icon, master=self.frame)
                button.configure(image=button.swatch)
            self.selected = color
        self.show_error("")
        if notify:
            self.on_preview(color)

    def show_error(self, message):
        self.error.set(message)
        if message and not self.feedback.winfo_manager():
            self.feedback.pack(anchor="w", after=self.entry.master.master, pady=layout_units((4, 0)))
        elif not message and self.feedback.winfo_manager():
            self.feedback.pack_forget()
        else:
            return
        self.content.update_idletasks()
        self.place()

    def entered_color(self, *, report_error=True):
        color = "#" + self.code.get().strip().removeprefix("#").lower()
        if HEX_COLOR.fullmatch(color):
            return color
        if report_error:
            self.show_error("请输入 6 位 HEX 颜色值")
            self.entry.focus_set()
        return None

    def commit_hex(self, _):
        if (color := self.entered_color(report_error=False)) is not None:
            if color != self.selected:
                self.set_color(color)
        else:
            self.render(notify=False)

    def preview_hex(self, _):
        if (color := self.entered_color()) is not None:
            self.set_color(color)
        return "break"

    def pick_from_screen(self, _=None):
        if self.screen_capture is not None:
            return "break"
        capture = self.screen_capture = Future()
        current_color = "#%02x%02x%02x" % rgb(self.hue, self.saturation, self.value)

        def worker():
            try:
                capture.set_result(capture_screen())
            except Exception as error:
                capture.set_exception(error)

        def ready():
            self.screen_poll = None
            if not capture.done():
                self.screen_poll = self.frame.after(20, ready)
                return
            self.screen_capture = None
            try:
                screen = capture.result()
                pick_screen_color(self.frame, self.set_color, current_color, screen)
            except (OSError, RuntimeError, ValueError, tk.TclError) as error:
                self.show_error(f"无法拾取屏幕颜色：{error}")

        Thread(target=worker, daemon=True).start()
        self.screen_poll = self.frame.after(20, ready)
        return "break"

    def copy_hex(self):
        if (color := self.entered_color()) is not None:
            self.frame.clipboard_clear()
            self.frame.clipboard_append(color)

    def apply(self):
        if (color := self.entered_color()) is not None:
            remember_color(self.history_path, color)
            self.close(color)

    def cancel(self, _=None):
        self.close(None)
        return "break"

    def close(self, color):
        if self.popup is None:
            self.frame.destroy()
        else:
            self.popup.destroy()
            if self.previous_grab is not None and self.previous_grab.winfo_exists():
                self.previous_grab.grab_set()
        self.on_close(color)
