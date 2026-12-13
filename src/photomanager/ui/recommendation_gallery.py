"""Folder cards and inline group bands for pilgrimage recommendations."""
from dataclasses import dataclass
from itertools import groupby
import sys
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


class RecommendationGallery(Gallery):
    def __init__(self, *args):
        super().__init__(*args)
        self.folders = set()
        self.expanded_colors = {}
        self.folder_context = None
        self.folder_press = None
        self.folder_clicks = {}
        self.on_toggle_folder = None
        if sys.platform == "win32":
            from ctypes import windll
            self.double_click_delay = windll.user32.GetDoubleClickTime()
        else:
            self.double_click_delay = 500

    def set_sections(self, sections, **kwargs):
        folders = [tile for _, tiles in sections for tile in tiles
                   if isinstance(tile, RecommendationTile) and tile.kind == "group"]
        self.folders = {tile.key for tile in folders}
        expanded = (tile.key for tile in folders if tile.expanded)
        self.expanded_colors = {key: GROUP_COLORS[index % len(GROUP_COLORS)]
                                for index, key in enumerate(expanded)}
        self.selected.difference_update(self.folders)
        super().set_sections(sections, **kwargs)

    def changed(self):
        self.selected.difference_update(self.folders)
        super().changed()

    def pick(self, event):
        tile = self.hit(event)
        if tile is not None and tile.key in self.folders:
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
        if tile is not None and key == tile.key:
            self.cancel_folder_click(key)
            context = self.folder_context

            def toggle():
                self.folder_clicks.pop(key, None)
                if context == self.folder_context and key in self.folders and self.winfo_ismapped():
                    self.on_toggle_folder(tile)

            self.folder_clicks[key] = self.after(self.double_click_delay, toggle)
        return "break"

    def open_tile(self, event):
        tile = self.hit(event)
        if tile is not None and tile.key in self.folders:
            self.folder_press = None
            self.cancel_folder_click(tile.key)
            self.on_open(tile)
            return "break"
        return super().open_tile(event)

    def menu(self, event):
        tile = self.hit(event)
        if tile is not None and tile.key in self.folders:
            self.on_menu(event, tile)
            return "break"
        return super().menu(event)

    def cancel_folder_click(self, key):
        task = self.folder_clicks.pop(key, None)
        if task is not None:
            self.after_cancel(task)

    def pause(self):
        for key in tuple(self.folder_clicks):
            self.cancel_folder_click(key)
        self.folder_press = None
        super().pause()

    def paint_card_information(self, tile, x, y, photo_bottom):
        if tile.key not in self.folders:
            super().paint_card_information(tile, x, y, photo_bottom)
            return

        px = self.px
        palette = self._root().component_styles.palette
        top = photo_bottom + px(3)
        colors = self.expanded_colors.get(tile.key)
        inset = px(2)
        self.create_rectangle(x + inset, top, x + self.WIDTH - inset, y + self.HEIGHT - inset,
                              fill=colors[0] if colors else palette["Hover"],
                              outline="", tags=("content", "group-information", tile.key))
        if colors:
            super().paint_card_information(tile, x, y, photo_bottom)
            return

        tags = ("content", "collapsed-folder-information", tile.key)
        left, right = x + px(8), x + self.WIDTH - px(9)
        middle = top + px(11)
        ink = palette["TextSecondary"]
        self.create_polygon(left, middle - px(5), left + px(6), middle - px(5),
                            left + px(9), middle - px(3), left + px(16), middle - px(3),
                            left + px(16), middle + px(5), left, middle + px(5),
                            fill=ink, outline="", tags=tags)
        self.create_line(right - px(5), middle - px(4), right - px(1), middle,
                         right - px(5), middle + px(4), fill=ink, width=px(2),
                         capstyle="round", joinstyle="round", tags=tags)
        face = ("Segoe UI", -px(12), "bold")
        if face != getattr(self, "folder_title_face", None):
            self.folder_title_face = face
            self.folder_title_font = font.Font(root=self, font=face)
        title_x = left + px(21)
        caption = elide(self.folder_title_font, tile.caption, right - px(11) - title_x)
        self.create_text(title_x, middle, text=caption, anchor="w", fill=palette["TextPrimary"],
                         font=self.folder_title_font, tags=tags)
        self.create_text(left, top + px(22), text=tile.detail, anchor="nw", fill=ink,
                         font=("Segoe UI", -px(11)), tags=tags)

    def paint_background(self, rows):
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
        if key not in self.expanded_colors:
            return super().card_image(key)
        scale = self.px(100) / 100
        state = "folder_hover" if key == self.hover_key else "folder"
        return self.card_surfaces.image(self.WIDTH / scale, self.HEIGHT / scale, state)

    def paint_tile(self, tile, x, y):
        super().paint_tile(tile, x, y)
        if not isinstance(tile, RecommendationTile):
            return
        palette = self._root().component_styles.palette
        px = self.px
        left, top = x + px(10), y + px(10)
        if tile.key in self.folders:
            if not tile.expanded:
                return
            self.create_rectangle(left, top, left + px(25), top + px(23), fill=palette["Background"],
                                  outline="", tags="content")
            self.create_polygon(left + px(4), top + px(6), left + px(11), top + px(6),
                                left + px(14), top + px(9), left + px(21), top + px(9),
                                left + px(21), top + px(18), left + px(4), top + px(18),
                                fill=self.expanded_colors[tile.key][2],
                                outline="", tags="content")
            right = x + self.WIDTH - px(11)
            self.create_rectangle(right - px(22), top, right, top + px(22), fill=palette["Background"],
                                  outline="", tags="content")
            arrow = ((-17, 8), (-11, 14), (-5, 8))
            self.create_line([coordinate for dx, dy in arrow for coordinate in (right + px(dx), top + px(dy))],
                             fill=palette["TextPrimary"], width=px(2), capstyle="round", joinstyle="round",
                             tags="content")
        elif tile.key in self.selected:
            self.create_oval(left, top, left + px(20), top + px(20), fill=palette["Accent"],
                             outline="", tags=("content", "photo-check"))
            self.create_line(left + px(5), top + px(10), left + px(9), top + px(14),
                             left + px(15), top + px(6), fill=palette["Surface"], width=px(2),
                             capstyle="round", joinstyle="round", tags=("content", "photo-check"))
