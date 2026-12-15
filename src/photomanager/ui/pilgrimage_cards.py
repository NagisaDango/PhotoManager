"""Compact screenshot cards rendered by the shared virtualized gallery."""
from dataclasses import dataclass
import tkinter as tk
from tkinter import font, ttk

from PIL import ImageTk

from .component_styles import canvas_colors
from .controls import round_box
from .deletion_mode import delete_key_at, draw_delete_cross
from .dpi import layout_font, layout_units
from .gallery import Gallery, Tile
from .popup import PopupWindow, work_area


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
        popup = self.window = PopupWindow(self.widget)
        popup.withdraw()
        popup.overrideredirect(True)
        popup.transient(self.widget.winfo_toplevel())
        point = self.widget.winfo_pointerxy()
        left, _, right, _ = work_area(self.widget, *point)
        wrap = min(self.widget.winfo_pixels(layout_units(360)), max(1, right-left-24))
        ttk.Label(popup, text=self.text, padding=layout_units((7, 4)), wraplength=wrap).pack()
        popup.update_idletasks()
        popup.place_at(self.widget, popup.winfo_reqwidth(), popup.winfo_reqheight(), point=point)
        popup.deiconify()



@dataclass(frozen=True)
class ScreenshotTile(Tile):
    pairs: int = 0


class ScreenshotGallery(Gallery):
    GAP = 9
    on_delete = None
    matching_checkboxes = True
    preview_key = None

    def __init__(self, *args):
        super().__init__(*args)
        self.pointer_event = None
        self.card_press = None
        self.tooltip = Tooltip(self)
        self.bind("<Motion>", self.describe_filename, add=True)

    def pick(self, event):
        self.focus_set()
        self.pointer_event = event
        self.tooltip.set("")
        if self.layout_key is None and self.render_pending is not None:
            self.after_cancel(self.render_pending)
            self.render()
        tile = self.hit(event)
        self.card_press = (tile, self.card_action(event, tile))
        return "break"

    def card_action(self, event, tile):
        if self.on_delete is not None:
            return "delete" if delete_key_at(self, event) is not None else "check"
        if self.matching_checkboxes and tile is not None:
            _, left, top = self.visible[tile.key]
            x, y, radius = self.selection_circle(left + self.px(6), top + self.px(6))
            if event.state & 5 or (self.canvasx(event.x) - x) ** 2 + (self.canvasy(event.y) - y) ** 2 <= radius ** 2:
                return "check"
            return "preview"
        return "select"

    def drop(self, event):
        pressed, self.card_press = self.card_press, None
        tile = self.hit(event)
        action = self.card_action(event, tile)
        if pressed != (tile, action):
            return "break"
        key = tile.key if tile else None
        anchor = self.anchor
        if anchor not in self.order and self.on_delete is None:
            anchor = self.preview_key
        if action == "delete":
            self.on_delete([key])
        elif action == "preview":
            self.anchor = key
            self.on_open(tile)
        elif action == "select":
            if not self.matching_checkboxes:
                self.selected = {key} if key else set()
                self.changed()
        elif key is None:
            self.selected.clear()
            self.changed()
        elif event.state & 1 and anchor in self.order:
            start, end = sorted((self.order.index(anchor), self.order.index(key)))
            self.anchor = anchor
            self.selected = set(self.order[start:end + 1])
            self.changed()
        else:
            self.selected.symmetric_difference_update((key,))
            self.anchor = key
            self.changed()
        return "break"

    def open_tile(self, event):
        if self.on_delete is None and not self.matching_checkboxes:
            return super().open_tile(event)
        # Tk dispatches the second rapid press to the double-click binding.
        return self.pick(event)

    def open_selected(self):
        if self.on_delete is None:
            return super().open_selected()

    def menu(self, event):
        if self.on_delete is None and not self.matching_checkboxes:
            return super().menu(event)
        return "break"

    @property
    def all_selected(self):
        return bool(self.order) and len(self.selected) == len(self.order)

    def toggle_all(self):
        if self.all_selected:
            self.selected.clear()
            self.anchor = None
            self.changed()
        else:
            self.select_all(None)

    def select_all(self, event):
        if self.on_delete is not None or self.matching_checkboxes:
            return super().select_all(event)
        return "break"

    def thumbnail_height(self):
        width = self.WIDTH - 2 * self.px(6)
        return max(1, round(width * 9 / 16))

    def tile_height(self, tile):
        return self.thumbnail_height() + self.px(47)

    def card_colors(self, key, palette):
        if key in self.selected:
            if self.on_delete is not None:
                return palette["Surface"], palette["Error"], self.px(2)
            return palette["SelectedBackground"], palette["Accent"], self.px(2)
        previewing = self.on_delete is None and key == self.preview_key
        fill = palette["Hover" if key == self.hover_key else "Surface"]
        return fill, palette["Accent" if previewing else "Border"], self.px(1)

    def colors(self):
        background, foreground = canvas_colors(self)
        return background, foreground, self._root().component_styles.palette

    def render(self):
        super().render()
        self.update_hover()

    def hover(self, event):
        self.pointer_event = event if event.type == tk.EventType.Motion else None
        self.update_hover()

    def update_hover(self):
        tile = self.hit(self.pointer_event) if self.pointer_event is not None else None
        previous, self.hover_key = self.hover_key, tile.key if tile else None
        if previous == self.hover_key:
            return
        _, _, palette = self.colors()
        for key in (previous, self.hover_key):
            if key in self.cards:
                fill, outline, width = self.card_colors(key, palette)
                self.itemconfigure(self.cards[key], fill=fill, outline=outline, width=width)
                self.itemconfigure("selection:" + key, state=self.selection_state(key))

    def selection_state(self, key):
        visible = self.on_delete is not None or (
            self.matching_checkboxes and (key in self.selected or key == self.hover_key))
        return "normal" if visible else "hidden"

    def selection_circle(self, left, top):
        return left + self.px(13), top + self.px(13), self.px(9)

    def paint_selection(self, key, left, top, palette):
        px = self.px
        x, y, radius = self.selection_circle(left, top)
        selected = key in self.selected
        deleting = self.on_delete is not None
        ink = palette["Error" if deleting else "Accent"] if selected else palette["TextPrimary"]
        tags = ("content", "selection:" + key)
        state = self.selection_state(key)
        self.create_oval(x - radius, y - radius, x + radius, y + radius,
                         fill=ink if selected else palette["Surface"], outline=ink,
                         width=px(1), tags=tags, state=state)
        if selected:
            self.create_line(x - px(4), y, x - px(1), y + px(3), x + px(5), y - px(4),
                             fill="#ffffff" if deleting else palette["Surface"],
                             width=px(2), capstyle="round", joinstyle="round", tags=tags, state=state)

    def paint_tile(self, tile, x, y):
        px = self.px
        tag = "content"
        thumbnail_height = self.thumbnail_height()
        left, right = x + px(6), x + self.WIDTH - px(6)
        top = y + px(6)
        bottom = top + thumbnail_height
        background, foreground, palette = self.colors()
        fill, outline, width = self.card_colors(tile.key, palette)
        card = self.cards[tile.key] = self.create_polygon(
            0, 0, 0, 0, smooth=True, splinesteps=10, fill=fill, outline=outline, width=width, tags=tag)
        round_box(self, card, x, y, x + self.WIDTH, y + self.tile_height(tile), px(6))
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
        if self.matching_checkboxes or self.on_delete is not None:
            self.paint_selection(tile.key, left, top, palette)
        if self.on_delete is None:
            self.paint_card_menu(tile, top, right, background, foreground)
        else:
            draw_delete_cross(self, right - px(3), top + px(3), px(20), "delete:" + tile.key, tag)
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
        count, compact, emphasized = self.card_summary(tile)
        if self.meta_font.measure(count) > right - left:
            count = compact
        space = right - left - self.meta_font.measure(count) - px(5)
        self.create_text(left, bottom + px(21), anchor="nw", text=elide(self.meta_font, tile.detail, space),
                         font=self.meta_font, fill=palette["TextSecondary"], tags=tag)
        self.create_text(right, bottom + px(21), anchor="ne", text=count,
                         font=self.meta_font, fill=palette["Accent" if emphasized else "TextSecondary"], tags=tag)

    def paint_card_menu(self, tile, top, right, background, foreground):
        pass

    def card_summary(self, tile):
        return f"{tile.pairs} 张配对", str(tile.pairs), False

    def describe_filename(self, event):
        tile = self.hit(event)
        self.tooltip.set(tile.caption if tile is not None else "")


@dataclass(frozen=True)
class PairedTile(Tile):
    versions: int = 0


class PairedGallery(ScreenshotGallery):
    matching_checkboxes = False

    def paint_card_menu(self, tile, top, right, background, foreground):
        px = self.px
        menu_tag = "pair-menu:" + tile.key
        self.create_rectangle(right - px(19), top, right, top + px(20),
                              fill=background, outline="", tags=("content", menu_tag))
        self.create_text(right - px(9), top + px(10), text="⋮", fill=foreground,
                         tags=("content", menu_tag))
        self.tag_bind(menu_tag, "<ButtonRelease-1>", self.menu)

    def card_summary(self, tile):
        if tile.versions:
            return f"{tile.versions} 个方案", str(tile.versions), True
        return "仅原图", "原图", False
