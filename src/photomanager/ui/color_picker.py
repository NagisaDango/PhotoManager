"""An in-page HSV color picker for opaque comparison borders."""
from colorsys import hsv_to_rgb, rgb_to_hsv
from functools import lru_cache
from math import atan2, cos, hypot, sin, tau
import re
import tkinter as tk
from tkinter import ttk

from PIL import Image, ImageTk


PRESETS = ("#b9dcf6", "#f4f5f6", "#222731", "#f05b60", "#ffd154", "#55b888", "#765bdb")


def rgb(hue, saturation, value):
    return tuple(round(channel * 255) for channel in hsv_to_rgb(hue, saturation, value))


@lru_cache(maxsize=1)
def color_wheel(size):
    radius = (size - 3) / 2
    center = (size - 1) / 2
    image = Image.new("RGBA", (size, size))
    pixels = image.load()
    for y in range(size):
        for x in range(size):
            dx, dy = x - center, center - y
            distance = hypot(dx, dy)
            if distance <= radius + .5:
                alpha = round(255 * min(1, max(0, radius + .5 - distance)))
                pixels[x, y] = (*rgb((atan2(dy, dx) / tau) % 1, min(1, distance / radius), 1), alpha)
    return image


class ColorPicker:
    """A normal child frame placed over the current page."""

    SIZE = 184
    BRIGHTNESS_WIDTH = 24

    def __init__(self, host, anchor, initial, on_preview, on_close):
        self.host, self.anchor = host, anchor
        self.on_preview, self.on_close = on_preview, on_close
        self.frame = ttk.Frame(host, name="color_picker", padding=11, relief="solid", borderwidth=1)
        self.code = tk.StringVar(master=self.frame)
        self.error = tk.StringVar(master=self.frame)
        self.hue = self.saturation = self.value = 0.0

        heading = ttk.Frame(self.frame)
        heading.pack(fill="x", pady=(0, 6))
        ttk.Label(heading, text="边框颜色", font=("Segoe UI", 11, "bold")).pack(side="left")
        ttk.Button(heading, text="×", width=3, command=self.cancel).pack(side="right")

        body = ttk.Frame(self.frame)
        body.pack()
        background = ttk.Style(self.frame).lookup("TFrame", "background") or "#202124"
        self.wheel = tk.Canvas(body, name="wheel", width=self.SIZE, height=self.SIZE,
                               background=background, highlightthickness=0)
        self.wheel.pack(side="left")
        self.wheel_image = ImageTk.PhotoImage(color_wheel(self.SIZE), master=self.frame)
        self.wheel.create_image(0, 0, image=self.wheel_image, anchor="nw")
        self.wheel_border = self.wheel.create_oval(0, 0, 0, 0, outline="#101217", width=4)
        self.wheel_marker = self.wheel.create_oval(0, 0, 0, 0, outline="white", width=2)
        self.brightness = tk.Canvas(body, name="brightness", width=self.BRIGHTNESS_WIDTH,
                                    height=self.SIZE, background=background, highlightthickness=0)
        self.brightness.pack(side="left", padx=(12, 0))
        self.brightness_image = self.brightness.create_image(0, 0, anchor="nw")
        self.brightness_border = self.brightness.create_line(0, 0, 0, 0, width=5, fill="#101217")
        self.brightness_marker = self.brightness.create_line(0, 0, 0, 0, width=2, fill="white")
        for widget, callback in ((self.wheel, self.pick_wheel), (self.brightness, self.pick_brightness)):
            widget.bind("<ButtonPress-1>", callback)
            widget.bind("<B1-Motion>", callback)

        entry_row = ttk.Frame(self.frame)
        entry_row.pack(fill="x", pady=(8, 3))
        self.sample = tk.Canvas(entry_row, width=24, height=24, highlightthickness=0)
        self.sample.pack(side="left", padx=(0, 8))
        ttk.Label(entry_row, text="HEX").pack(side="left", padx=(0, 5))
        self.entry = ttk.Entry(entry_row, name="hex", textvariable=self.code, width=10)
        self.entry.pack(side="left", fill="x", expand=True)
        self.entry.bind("<Return>", self.preview_hex)
        ttk.Label(self.frame, textvariable=self.error, style="Muted.TLabel").pack(anchor="w")

        presets = ttk.Frame(self.frame)
        presets.pack(fill="x", pady=(4, 0))
        self.preset_images = []
        for color in PRESETS:
            image = ImageTk.PhotoImage(Image.new("RGB", (16, 16), color), master=self.frame)
            self.preset_images.append(image)
            ttk.Button(presets, image=image, style="Icon.TButton",
                       command=lambda selected=color: self.set_color(selected)).pack(side="left", padx=2)

        actions = ttk.Frame(self.frame)
        actions.pack(fill="x", pady=(9, 0))
        ttk.Button(actions, text="应用", command=self.apply, style="Accent.TButton").pack(side="right")
        ttk.Button(actions, text="取消", command=self.cancel).pack(side="right", padx=(0, 6))

        self.set_color(initial, notify=False)
        self.frame.update_idletasks()
        self.place()
        self.resize_binding = host.bind("<Configure>", self.place, add=True)
        self.frame.bind("<Destroy>", self.cleanup, add=True)
        self.bind_escape(self.frame)
        self.entry.focus_set()
        self.entry.selection_range(0, "end")

    def bind_escape(self, widget):
        widget.bind("<Escape>", self.cancel)
        for child in widget.winfo_children():
            self.bind_escape(child)

    def place(self, event=None):
        if event is not None and event.widget is not self.host:
            return
        width, height = self.frame.winfo_reqwidth(), self.frame.winfo_reqheight()
        x = self.anchor.winfo_rootx() - self.host.winfo_rootx()
        y = self.anchor.winfo_rooty() - self.host.winfo_rooty() + self.anchor.winfo_height() + 6
        x = max(0, min(x, self.host.winfo_width() - width))
        y = max(0, min(y, self.host.winfo_height() - height))
        self.frame.place(x=x, y=y)
        self.frame.lift()

    def cleanup(self, event):
        if event.widget is self.frame and self.host.winfo_exists():
            self.host.unbind("<Configure>", self.resize_binding)

    def set_color(self, code, *, notify=True):
        channels = [int(code[index:index + 2], 16) / 255 for index in (1, 3, 5)]
        self.hue, self.saturation, self.value = rgb_to_hsv(*channels)
        self.render(notify=notify)

    def pick_wheel(self, event):
        center = (self.SIZE - 1) / 2
        x, y = event.x - center, center - event.y
        self.hue = (atan2(y, x) / tau) % 1
        self.saturation = min(1.0, hypot(x, y) / ((self.SIZE - 3) / 2))
        self.render()

    def pick_brightness(self, event):
        self.value = max(0, min(1, 1 - event.y / (self.SIZE - 1)))
        self.render()

    def render(self, *, notify=True):
        center = (self.SIZE - 1) / 2
        distance = self.saturation * (self.SIZE - 3) / 2
        x = center + cos(self.hue * tau) * distance
        y = center - sin(self.hue * tau) * distance
        for marker in (self.wheel_border, self.wheel_marker):
            self.wheel.coords(marker, x - 5, y - 5, x + 5, y + 5)
        hue_sat = self.hue, self.saturation
        if getattr(self, "last_gradient", None) != hue_sat:
            gradient = Image.new("RGB", (1, self.SIZE))
            gradient.putdata([rgb(*hue_sat, 1 - i / (self.SIZE - 1)) for i in range(self.SIZE)])
            self.gradient = ImageTk.PhotoImage(gradient.resize((self.BRIGHTNESS_WIDTH, self.SIZE)), master=self.frame)
            self.brightness.itemconfigure(self.brightness_image, image=self.gradient)
            self.last_gradient = hue_sat
        y = min(self.SIZE - 2, max(1, (1 - self.value) * (self.SIZE - 1)))
        for marker in (self.brightness_border, self.brightness_marker):
            self.brightness.coords(marker, 0, y, self.BRIGHTNESS_WIDTH, y)
        color = "#%02x%02x%02x" % rgb(self.hue, self.saturation, self.value)
        self.code.set(color)
        self.sample.configure(background=color)
        self.error.set("")
        if notify:
            self.on_preview(color)

    def entered_color(self):
        raw = self.code.get().strip().removeprefix("#")
        if not re.fullmatch(r"[0-9a-fA-F]{6}", raw):
            self.error.set("请输入 6 位 HEX 颜色值")
            self.entry.focus_set()
            return None
        return "#" + raw.lower()

    def preview_hex(self, _):
        color = self.entered_color()
        if color is not None:
            self.set_color(color)
        return "break"

    def apply(self):
        color = self.entered_color()
        if color is not None:
            self.close(color)

    def cancel(self, _=None):
        self.close(None)
        return "break"

    def close(self, color):
        self.frame.destroy()
        self.on_close(color)
