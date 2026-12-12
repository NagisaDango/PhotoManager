"""Compact screenshot cards rendered by the shared virtualized gallery."""
from dataclasses import dataclass
import tkinter as tk
from tkinter import font, ttk

from PIL import ImageTk

from .component_styles import canvas_colors
from .deletion_mode import delete_key_at, draw_delete_cross
from .dpi import layout_font, layout_units
from .gallery import Gallery, Tile


def elide(face, text, width):
    if face.measure(text) <= width:
        return text
    low, high = 0, len(text)
    while low < high:
        middle = (low + high + 1) // 2
        if face.measure(text[:middle] + "…") <= width:
            low = middle
        else:
            high = middle - 1
    return text[:low] + "…" if width >= face.measure("…") else ""


class Tooltip:
    def __init__(self, widget):
        self.widget = widget
        self.window = self.pending = None
        self.text = ""
        for event in ("<Leave>", "<Unmap>", "<Destroy>", "<ButtonPress-1>"):
            widget.bind(event, lambda _: self.set(""), add=True)

    def set(self, text):
        if text == self.text:
            return
        self.text = text
        if self.pending is not None:
            self.widget.after_cancel(self.pending)
            self.pending = None
        if self.window is not None:
            self.window.destroy()
            self.window = None
        if text:
            self.pending = self.widget.after(550, self.show)

    def show(self):
        self.pending = None
        self.window = tk.Toplevel(self.widget)
        self.window.overrideredirect(True)
        x, y = self.widget.winfo_pointerxy()
        self.window.geometry(f"+{x + 8}+{y + 18}")
        ttk.Label(self.window, text=self.text, padding=layout_units((7, 4))).pack()


@dataclass(frozen=True)
class ScreenshotTile(Tile):
    aspect: float = 16 / 9
    number: int = 1
    pairs: int = 0


class ScreenshotGallery(Gallery):
    GAP = 7

    def __init__(self, *args):
        super().__init__(*args)
        self.tooltip = Tooltip(self)
        self.bind("<Motion>", self.describe_filename, add=True)

    on_delete = None

    def pick(self, event):
        if self.on_delete is None:
            return super().pick(event)
        self.focus_set()
        if (key := delete_key_at(self, event)) is not None:
            self.on_delete([key])
            return "break"
        tile = self.hit(event)
        if tile is None or event.state & 1:
            return super().pick(event)
        self.selected.symmetric_difference_update((tile.key,))
        self.anchor = tile.key
        self.changed()
        return "break"

    def drop(self, event):
        if self.on_delete is None:
            return super().drop(event)
        self.press = None
        self.configure(cursor="")
        return "break"

    def open_tile(self, event):
        if self.on_delete is None:
            return super().open_tile(event)
        return "break"

    def open_selected(self):
        if self.on_delete is None:
            return super().open_selected()

    def menu(self, event):
        if self.on_delete is None:
            return super().menu(event)
        return "break"

    def paint_delete_controls(self, tile, left, top, right):
        if self.on_delete is None:
            return
        px = self.px
        _, _, palette = self.colors()
        self.create_rectangle(left + px(1), top, left + px(19), top + px(18),
                              fill=palette["Control"], outline=palette["Border"], tags="content")
        if tile.key in self.selected:
            self.create_text(left + px(10), top + px(9), text="✓", fill=palette["Accent"], tags="content")
        draw_delete_cross(self, right, top, px(20), "delete:" + tile.key, "content")

    def thumbnail_height(self, tile):
        return max(1, round((self.WIDTH - self.px(12)) / max(.5, tile.aspect)))

    def tile_height(self, tile):
        return self.thumbnail_height(tile) + self.px(47)

    def card_image(self, key):
        # Screenshot tiles use real aspect-dependent heights and a canvas outline.
        tile = self.visible[key][0]
        _, _, palette = self.colors()
        state = "selected" if key in self.selected else "hover" if key == self.hover_key else "normal"
        fill = palette[{"selected": "SelectedBackground", "hover": "Hover", "normal": "Surface"}[state]]
        return fill, palette["Accent"] if state == "selected" else palette["Border"]

    def colors(self):
        background, foreground = canvas_colors(self)
        return background, foreground, self._root().component_styles.palette

    def hover(self, event):
        tile = self.hit(event) if event.type == tk.EventType.Motion else None
        previous, self.hover_key = self.hover_key, tile.key if tile else None
        if previous != self.hover_key:
            for key in (previous, self.hover_key):
                if key in self.cards:
                    fill, outline = self.card_image(key)
                    self.itemconfigure(self.cards[key], fill=fill, outline=outline)

    def paint_tile(self, tile, x, y):
        px = self.px
        tag = "content"
        thumbnail_height = self.thumbnail_height(tile)
        left, right = x + px(6), x + self.WIDTH - px(6)
        top = y + px(6)
        bottom = top + thumbnail_height
        background, foreground, palette = self.colors()
        fill, outline = self.card_image(tile.key)
        self.cards[tile.key] = self.create_rectangle(
            x, y, x + self.WIDTH, y + self.tile_height(tile), fill=fill, outline=outline, tags=tag)
        self.create_rectangle(left, top, right, bottom, fill=background, outline="", tags=tag)
        cached = self.cache.get(tile.path)
        if cached is not None:
            self.cache.move_to_end(tile.path)
            if tile.path not in self.display_cache:
                image = cached.copy()
                image.thumbnail((max(1, right - left), thumbnail_height))
                self.display_cache[tile.path] = ImageTk.PhotoImage(image, master=self)
            image = self.display_cache[tile.path]
            self.images[tile.key] = image
            self.create_image((left + right) / 2, (top + bottom) / 2, image=image, tags=tag)
        if self.on_delete is None:
            badge = self.create_text(left + px(4), top + px(3), text=f"#{tile.number}", anchor="nw",
                                     fill=foreground, font=layout_font(self, "Segoe UI", 10, "bold"), tags=tag)
            shield = self.create_rectangle(*self.bbox(badge), fill=background, outline="", tags=tag)
            self.tag_lower(shield, badge)
        else:
            self.paint_delete_controls(tile, left, top, right)
        face = layout_font(self, "Segoe UI", 11)
        if face != getattr(self, "name_face", None):
            self.name_face = face
            self.name_font = font.Font(root=self, font=face)
        self.create_text(left, bottom + px(3), anchor="nw", text=elide(self.name_font, tile.caption, right - left),
                         font=self.name_font, fill=foreground, tags=tag)
        meta = layout_font(self, "Segoe UI", 10)
        if meta != getattr(self, "meta_face", None):
            self.meta_face = meta
            self.meta_font = font.Font(root=self, font=meta)
        count = f"{tile.pairs} 张配对"
        if self.meta_font.measure(count) > right - left:
            count = str(tile.pairs)
        space = right - left - self.meta_font.measure(count) - px(5)
        self.create_text(left, bottom + px(21), anchor="nw", text=elide(self.meta_font, tile.detail, space),
                         font=self.meta_font, fill=palette["TextSecondary"], tags=tag)
        self.create_text(right, bottom + px(21), anchor="ne", text=count,
                         font=self.meta_font, fill=palette["TextSecondary"], tags=tag)

    def describe_filename(self, event):
        tile = self.hit(event)
        self.tooltip.set(tile.caption if tile is not None else "")


@dataclass(frozen=True)
class PairedTile(Tile):
    versions: int = 0


class PairedGallery(ScreenshotGallery):
    def __init__(self, *args):
        super().__init__(*args)
        self.responsive_columns = 1
        self.bind("<Configure>", self.fit_width, add=True)

    def fit_width(self, event):
        self.card_scale = max(.25, (event.width - 2 * self.px(self.GAP)) / self.px(type(self).WIDTH))
        self.refresh_viewport()

    def tile_height(self, tile):
        return self.px(77)

    def paint_tile(self, tile, x, y):
        px = self.px
        _, foreground, palette = self.colors()
        fill, outline = self.card_image(tile.key)
        width = self.WIDTH
        height = self.tile_height(tile)
        tags = "content"
        self.cards[tile.key] = self.create_rectangle(x, y, x + width, y + height,
                                                      fill=fill, outline=outline, tags=tags)
        thumb = min(px(94), width // 3)
        cached = self.cache.get(tile.path)
        if cached is not None:
            self.cache.move_to_end(tile.path)
            if tile.path not in self.display_cache:
                image = cached.copy()
                image.thumbnail((max(1, thumb), px(62)))
                self.display_cache[tile.path] = ImageTk.PhotoImage(image, master=self)
            image = self.display_cache[tile.path]
            self.images[tile.key] = image
            self.create_image(x + px(7) + thumb / 2, y + height / 2, image=image, tags=tags)
        left = x + px(15) + thumb
        face = layout_font(self, "Segoe UI", 10)
        if face != getattr(self, "name_face", None):
            self.name_face = face
            self.name_font = font.Font(root=self, font=face)
        if self.on_delete is None:
            menu_tag = "pair-menu:" + tile.key
            self.create_text(x + width - px(6), y + height / 2, text="⋮", fill=foreground,
                             anchor="e", tags=(tags, menu_tag))
            self.tag_bind(menu_tag, "<ButtonRelease-1>", self.menu)
        else:
            self.paint_delete_controls(tile, x + px(6), y + px(5), x + width - px(5))
        for line, text, color in (
            (10, tile.caption, foreground),
            (30, tile.detail, palette["TextSecondary"]),
            (50, f"{tile.versions} 个调整方案" if tile.versions else "仅原图",
             palette["Accent"] if tile.versions else palette["TextSecondary"]),
        ):
            text = elide(self.name_font, text, max(0, x + width - px(20) - left))
            self.create_text(left, y + px(line), text=text, fill=color, anchor="nw", font=self.name_font, tags=tags)
