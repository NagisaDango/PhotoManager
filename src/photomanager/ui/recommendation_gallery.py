"""Folder cards and inline group bands for pilgrimage recommendations."""
from dataclasses import dataclass
from itertools import groupby
import sys

from .gallery import Gallery, Tile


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
        if not isinstance(tile, RecommendationTile) or tile.band not in self.expanded_colors:
            return
        folder_fill, photo_fill, _ = self.expanded_colors[tile.band]
        inset = self.px(2)
        self.create_rectangle(x + inset, photo_bottom + self.px(3),
                              x + self.WIDTH - inset, y + self.HEIGHT - inset,
                              fill=folder_fill if tile.key in self.folders else photo_fill,
                              outline="", tags=("content", "group-information", tile.key))

    def paint_background(self, rows):
        if not self.expanded_colors:
            return
        half_gap = self.GAP / 2
        stride = self.WIDTH + self.GAP
        fill = self._root().component_styles.palette["Control"]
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
                self.create_rectangle(left, top, right, bottom, fill=fill, outline="", tags=(*tags, "group-fill"))
                self.create_rectangle(left, top, right, top + line_height, fill=self.expanded_colors[band][2],
                                      outline="", tags=(*tags, "group-top-line"))

    def card_image(self, key):
        if key not in self.folders:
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
            self.create_rectangle(left, top, left + px(25), top + px(23), fill=palette["Background"],
                                  outline="", tags="content")
            self.create_polygon(left + px(4), top + px(6), left + px(11), top + px(6),
                                left + px(14), top + px(9), left + px(21), top + px(9),
                                left + px(21), top + px(18), left + px(4), top + px(18),
                                fill=self.expanded_colors[tile.key][2] if tile.expanded else palette["TextSecondary"],
                                outline="", tags="content")
            right = x + self.WIDTH - px(11)
            self.create_rectangle(right - px(22), top, right, top + px(22), fill=palette["Background"],
                                  outline="", tags="content")
            arrow = ((-17, 8), (-11, 14), (-5, 8)) if tile.expanded else ((-13, 5), (-7, 11), (-13, 17))
            self.create_line([coordinate for dx, dy in arrow for coordinate in (right + px(dx), top + px(dy))],
                             fill=palette["TextPrimary"], width=px(2), capstyle="round", joinstyle="round",
                             tags="content")
        elif tile.key in self.selected:
            self.create_oval(left, top, left + px(20), top + px(20), fill=palette["Accent"],
                             outline="", tags=("content", "photo-check"))
            self.create_line(left + px(5), top + px(10), left + px(9), top + px(14),
                             left + px(15), top + px(6), fill=palette["Surface"], width=px(2),
                             capstyle="round", joinstyle="round", tags=("content", "photo-check"))
