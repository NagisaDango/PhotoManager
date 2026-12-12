"""Folder cards and inline group bands for pilgrimage recommendations."""
from dataclasses import dataclass
from itertools import groupby
import sys

from .gallery import Gallery, Tile


@dataclass(frozen=True)
class RecommendationTile(Tile):
    band: str | None = None
    expanded: bool = False


def band_outline(rectangles):
    """Trace the two sides of consecutive, overlapping grid rows."""
    def edge(rows, *, right):
        points = []
        for left, top, far_right, bottom in rows:
            x = far_right if right else left
            start, end = (top, bottom) if right else (bottom, top)
            if points and points[-1][0] == x:
                points[-1] = (x, end)
            else:
                points.extend(((x, start), (x, end)))
        return points

    return edge(rectangles, right=True) + edge(reversed(rectangles), right=False)


def inset_outline(points, amount):
    """Offset the horizontal and vertical edges of a clockwise outline inward."""
    inset = []
    for index, (x, y) in enumerate(points):
        before_x, before_y = points[index - 1]
        after_x, after_y = points[(index + 1) % len(points)]
        dx = (before_y > y) - (before_y < y) + (after_y < y) - (after_y > y)
        dy = (before_x < x) - (before_x > x) + (after_x > x) - (after_x < x)
        inset.extend((x + dx * amount, y + dy * amount))
    return inset


class RecommendationGallery(Gallery):
    def __init__(self, *args):
        super().__init__(*args)
        self.folders = {}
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
        folders = (tile.key for _, tiles in sections for tile in tiles
                   if isinstance(tile, RecommendationTile) and tile.kind == "group")
        self.folders = {key: index % 2 for index, key in enumerate(folders)}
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

    def folder_color(self, key):
        styles = self._root().component_styles
        colors = ("#486a88", "#855e36") if styles.light else ("#86a5bf", "#c7a77d")
        return colors[self.folders[key]]

    def caption_color(self, tile):
        if tile.key in self.folders:
            return self.folder_color(tile.key)
        return super().caption_color(tile)

    def paint_background(self, rows):
        if not self.folders:
            return
        half_gap = self.GAP / 2
        stride = self.WIDTH + self.GAP
        bands = {}
        for y, _, tiles in rows:
            for band, members in groupby(enumerate(tiles), key=lambda entry: getattr(entry[1], "band", None)):
                if band is None:
                    continue
                indices = [index for index, _ in members]
                first, last = indices[0], indices[-1]
                left = self.GAP + first * stride - half_gap
                right = self.GAP + last * stride + self.WIDTH + half_gap
                rect = (left, y - half_gap, right, y + self.HEIGHT + half_gap)
                parts = bands.setdefault(band, [])
                if parts:
                    previous = parts[-1][-1]
                    if previous[3] == rect[1] and max(previous[0], left) < min(previous[2], right):
                        parts[-1].append(rect)
                        continue
                parts.append([rect])

        fill = self._root().component_styles.palette["Control"]
        inset, border = self.px(3), self.px(2)
        for band, parts in bands.items():
            for rects in parts:
                outline = band_outline(rects)
                tags = ("content", "group-band", band)
                self.create_polygon(inset_outline(outline, inset), fill=self.folder_color(band),
                                    outline="", tags=(*tags, "group-outline"))
                self.create_polygon(inset_outline(outline, inset + border), fill=fill,
                                    outline="", tags=(*tags, "group-fill"))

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
                                fill=self.folder_color(tile.key), outline="", tags="content")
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
