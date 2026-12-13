"""Folder cards and inline group bands for pilgrimage recommendations."""
from dataclasses import dataclass
from itertools import groupby
import tkinter as tk
from tkinter import font

from .gallery import Gallery, Tile
from .pilgrimage_cards import elide


GROUP_COLORS = (
    ("#3B5065", "#283541", "#809CB9"),
    ("#594B30", "#373125", "#C8AC72"),
)


@dataclass(frozen=True)
class RecommendationTile(Tile):
    band: str | None = None
    expanded: bool = False
    date_line: str | None = None


class RecommendationGallery(Gallery):
    select_folder_on_menu = False

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        self.folders = set()
        self.expanded_colors = {}
        self.compact_cards = False
        self.folder_press = None
        self.folder_buttons = {}
        self.folder_hover = None
        self.pointer_event = None
        self.on_toggle_folder = None

    def set_sections(self, sections, **kwargs):
        folders = [tile for _, tiles in sections for tile in tiles
                   if isinstance(tile, RecommendationTile) and tile.kind == "group"]
        self.folders = {tile.key for tile in folders}
        expanded = (tile.key for tile in folders if tile.expanded)
        self.expanded_colors = {key: GROUP_COLORS[index % len(GROUP_COLORS)]
                                for index, key in enumerate(expanded)}
        super().set_sections(sections, **kwargs)

    def pick(self, event):
        tile = self.hit(event)
        if tile is not None and tile.key in self.folders and self.over_folder_button(event, tile.key):
            self.focus_set()
            self.press = None
            self.folder_press = tile.key
            return "break"
        self.folder_press = None
        return super().pick(event)

    def drop(self, event):
        key, self.folder_press = self.folder_press, None
        if key is None:
            return super().drop(event)
        tile = self.hit(event)
        if tile is not None and key == tile.key and self.over_folder_button(event, key):
            self.on_toggle_folder(tile)
        return "break"

    def open_tile(self, event):
        tile = self.hit(event)
        if tile is not None and tile.key in self.folders:
            if self.over_folder_button(event, tile.key):
                return self.pick(event)
            self.folder_press = None
            self.press = None
            self.on_open(tile)
            return "break"
        return super().open_tile(event)

    def menu(self, event):
        tile = self.hit(event)
        if not self.select_folder_on_menu and tile is not None and tile.key in self.folders:
            self.on_menu(event, tile)
            return "break"
        return super().menu(event)

    def card_height(self, px, thumbnail_height):
        if self.compact_cards:
            return thumbnail_height + px(54)
        return super().card_height(px, thumbnail_height)

    def over_folder_button(self, event, key):
        item = self.folder_buttons.get(key)
        if item is None:
            return False
        left, top, right, bottom = self.coords(item)
        return left <= self.canvasx(event.x) < right and top <= self.canvasy(event.y) < bottom

    def render(self):
        super().render()
        self.update_folder_hover()

    def hover(self, event):
        super().hover(event)
        self.pointer_event = event if event.type == tk.EventType.Motion else None
        self.update_folder_hover()

    def pause(self):
        self.folder_press = self.pointer_event = None
        super().pause()

    def update_folder_hover(self):
        event = self.pointer_event
        tile = self.hit(event) if event is not None else None
        hovered = tile.key if tile is not None and self.over_folder_button(event, tile.key) else None
        if hovered == self.folder_hover:
            return
        if self.folder_hover in self.folder_buttons:
            self.itemconfigure(self.folder_buttons[self.folder_hover], fill="")
        if hovered is not None:
            styles = self._root().component_styles
            palette = styles.palette
            group = self.expanded_colors.get(hovered)
            fill = palette["TextPrimary"] if styles.light and group else palette["Background"]
            self.itemconfigure(self.folder_buttons[hovered], fill=fill)
        self.folder_hover = hovered

    def paint_card_information(self, tile, x, y, photo_bottom):
        if tile.key not in self.folders:
            super().paint_card_information(tile, x, y, photo_bottom)
            return

        px = self.px
        palette = self._root().component_styles.palette
        top = photo_bottom + px(3)
        colors = self.expanded_colors.get(tile.key)
        inset = px(2)
        bottom = y + self.HEIGHT - inset
        self.create_rectangle(x + inset, top, x + self.WIDTH - inset, bottom,
                              fill=colors[0] if colors else palette["Hover"],
                              outline="", tags=("content", "group-information", tile.key))
        tags = ("content", "folder-information", tile.key)
        left = x + px(8)
        button_half = px(13)
        button_x = x + self.WIDTH - px(5) - button_half
        middle = top + button_half
        button_y = (top + bottom) / 2
        ink = colors[2] if colors else palette["TextSecondary"]
        self.create_polygon(left, middle - px(5), left + px(6), middle - px(5),
                            left + px(9), middle - px(3), left + px(16), middle - px(3),
                            left + px(16), middle + px(5), left, middle + px(5),
                            fill=ink, outline="", tags=tags)
        self.folder_buttons[tile.key] = self.create_rectangle(
            button_x - button_half, button_y - button_half, button_x + button_half, button_y + button_half,
            fill="", outline="", tags=("content", "folder-arrow-button", tile.key))
        direction = -1 if tile.expanded else 1
        offset = direction * px(4)
        self.create_line(button_x - offset, button_y - px(6), button_x + offset, button_y,
                         button_x - offset, button_y + px(6), fill=ink, width=px(3),
                         capstyle="round", joinstyle="round", tags=tags)
        face = ("Segoe UI", -px(12), "bold")
        if face != getattr(self, "folder_title_face", None):
            self.folder_title_face = face
            self.folder_title_font = font.Font(root=self, font=face)
        title_x = left + px(21)
        caption = elide(self.folder_title_font, tile.caption, button_x - button_half - px(3) - title_x)
        self.create_text(title_x, middle, text=caption, anchor="w", fill=palette["TextPrimary"],
                         font=self.folder_title_font, tags=tags)
        lines = (tile.detail,) if tile.date_line is None else (tile.date_line, tile.detail)
        for index, line in enumerate(lines):
            self.create_text(left, top + px(22 + index * 16), text=line, anchor="nw",
                             fill=palette["TextSecondary"], font=("Segoe UI", -px(11)), tags=tags)

    def paint_background(self, rows):
        self.folder_buttons.clear()
        self.folder_hover = None
        if not self.expanded_colors:
            return
        half_gap = self.GAP / 2
        stride = self.WIDTH + self.GAP
        inset, line_height = self.px(3), self.px(2)
        for y, _, tiles in rows:
            top = y - half_gap + inset
            bottom = y + self.HEIGHT + half_gap - inset
            for band, members in groupby(enumerate(tiles), key=lambda entry: getattr(entry[1], "band", None)):
                if band is None:
                    continue
                indices = [index for index, _ in members]
                left = self.GAP + indices[0] * stride - half_gap + inset
                right = self.GAP + indices[-1] * stride + self.WIDTH + half_gap - inset
                tags = ("content", "group-band", band)
                _, container_fill, line_fill = self.expanded_colors[band]
                self.create_rectangle(left, top, right, bottom, fill=container_fill,
                                      outline="", tags=(*tags, "group-fill"))
                self.create_rectangle(left, top, right, top + line_height, fill=line_fill,
                                      outline="", tags=(*tags, "group-top-line"))

    def card_image(self, key):
        if key in self.selected or key not in self.expanded_colors:
            return super().card_image(key)
        scale = self.px(100) / 100
        state = "folder_hover" if key == self.hover_key else "folder"
        return self.card_surfaces.image(self.WIDTH / scale, self.HEIGHT / scale, state)

    def paint_tile(self, tile, x, y):
        super().paint_tile(tile, x, y)
        if not isinstance(tile, RecommendationTile) or tile.key not in self.selected:
            return
        palette = self._root().component_styles.palette
        px = self.px
        left, top = x + px(10), y + px(10)
        self.create_oval(left, top, left + px(20), top + px(20), fill=palette["Accent"],
                         outline="", tags=("content", "photo-check"))
        self.create_line(left + px(5), top + px(10), left + px(9), top + px(14),
                         left + px(15), top + px(6), fill=palette["Surface"], width=px(2),
                         capstyle="round", joinstyle="round", tags=("content", "photo-check"))
