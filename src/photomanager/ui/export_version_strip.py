"""Grouped filmstrip for choosing the exact photo version to export."""
from bisect import bisect_left, bisect_right
from pathlib import Path
from tkinter import font, ttk

from .dpi import layout_font, layout_pixels
from .pilgrimage_cards import elide
from .studio import PhotoStrip


class VersionPhotoStrip(PhotoStrip):
    HEIGHT = 108
    ITEM_WIDTH = 108

    def __init__(self, app, parent, entries, groups, index, choose, state, scroll_key):
        self.groups = groups
        self.geometry_key = None
        self.positions = []
        self.group_bounds = []
        self.measure(layout_pixels(parent))
        had_position = scroll_key in state
        super().__init__(app, parent, entries, index, choose, state, scroll_key)
        if not had_position and index:
            self.strip.xview_moveto(self.item_start(index) / max(1, self.content_width()))

    def measure(self, px):
        key = tuple(px(value) for value in (type(self).ITEM_WIDTH,
                                            2, 6, 12, type(self).HEIGHT))
        if key == self.geometry_key:
            return False
        self.geometry_key = key
        width, gap, padding, space, _ = key
        self.positions.clear()
        self.group_bounds.clear()
        left = 0
        for _, first, stop in self.groups:
            self.positions.extend(left + padding + i * (width + gap) for i in range(stop - first))
            right = self.positions[-1] + width + padding
            self.group_bounds.append((left, right))
            left = right + space
        return True

    def content_width(self):
        return self.group_bounds[-1][1] if self.group_bounds else 0

    def item_start(self, index):
        return self.positions[index]

    def index_at(self, x):
        index = bisect_right(self.positions, x) - 1
        return index if index >= 0 and x < self.positions[index] + self.ITEM_WIDTH else -1

    def draw_strip(self):
        px = layout_pixels(self.page)
        if self.measure(px):
            scroll = self.strip.xview()[0]
            self.px = px
            self.HEIGHT, self.ITEM_WIDTH = px(type(self).HEIGHT), px(type(self).ITEM_WIDTH)
            self.thumbs.clear()
            self.strip.configure(height=self.HEIGHT, scrollregion=(0, 0, self.content_width(), self.HEIGHT))
            self.strip.xview_moveto(scroll)
        self.reset_fitting_strip()
        canvas = self.strip
        palette = canvas._root().component_styles.palette
        canvas.configure(background=ttk.Style(canvas).lookup("TFrame", "background"))
        canvas.delete("all")
        left = canvas.canvasx(0)
        right = canvas.canvasx(canvas.winfo_width())
        start = bisect_right(self.positions, left - self.ITEM_WIDTH)
        stop = bisect_left(self.positions, right)
        for index in tuple(self.thumbs):
            if not start <= index < stop:
                del self.thumbs[index]

        face = layout_font(canvas, "Segoe UI", 11)
        if face != getattr(self, "caption_face", None):
            self.caption_face = face
            self.caption_font = font.Font(root=canvas, font=face)
        for (name, first, end), (x1, x2) in zip(self.groups, self.group_bounds, strict=True):
            if x2 <= left or x1 >= right:
                continue
            canvas.create_rectangle(x1 + 1, px(2), x2 - 1, self.HEIGHT - px(2),
                                    fill=palette["Surface"], outline=palette["Border"])
            count = f"{end - first} 个版本" if end - first > 1 else ""
            space = x2 - x1 - px(12) - (self.caption_font.measure(count) + px(8) if count else 0)
            canvas.create_text(x1 + px(6), px(13), text=elide(self.caption_font, name, space),
                               font=self.caption_font, anchor="w", fill=palette["TextPrimary"])
            if count:
                canvas.create_text(x2 - px(6), px(13), text=count, font=self.caption_font,
                                   anchor="e", fill=palette["TextSecondary"])

        image_size = px(100), px(59)
        for index in range(start, stop):
            label, item = self.entries[index]
            x = self.positions[index]
            selected = index == self.index
            canvas.create_rectangle(x, px(24), x + self.ITEM_WIDTH - 1, self.HEIGHT - px(6),
                                    fill=palette["SelectedBackground"] if selected else palette["Surface"],
                                    outline=palette["Accent"] if selected else "")
            path = Path(item["path"])
            if path.suffix == ".json":
                path = Path(item["original_photo"])
            image = self.thumbnail(index, path, image_size)
            center = x + self.ITEM_WIDTH / 2
            if image is not None:
                canvas.create_image(center, px(55), image=image)
            canvas.create_text(center, px(92), text=elide(self.caption_font, label, self.ITEM_WIDTH - px(8)),
                               font=self.caption_font,
                               fill=palette["TextSecondary"] if item.get("original") else palette["Accent"])
        if self.strip_job is None and any(item[1] is not None for item in self.thumbs.values()):
            self.strip_job = canvas.after(30, self.poll_strip)
