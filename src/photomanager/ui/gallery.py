"""Scroll-aware thumbnail grid. Image decoding runs outside the Tk thread."""
from bisect import bisect_right
from collections import OrderedDict
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass
from pathlib import Path
import tkinter as tk

from PIL import ImageOps, ImageTk

from .badges import cover_photo
from .component_styles import CardSurfaces
from .theme import RATING
from .dpi import layout_font, layout_pixels

BG, CARD, LINE = "#11151d", "#1b2230", "#313d50"
TEXT, MUTED, ACCENT = "#f3f6fb", "#a7b3c6", "#75b8ff"


@dataclass(frozen=True)
class Tile:
    key: str
    caption: str
    detail: str = ""
    path: Path | None = None
    kind: str = "photo"
    cover: bool = False
    rating: int | None = None
    raw_path: Path | None = None
    similarity: float | None = None
    below_threshold: bool = False


class Gallery(tk.Canvas):
    WIDTH, HEIGHT, GAP = 184, 176, 14

    def __init__(self, parent, on_open, on_menu, on_move, on_select, thumbnails, *, fit_columns=False):
        self.card_scale = self.tile_scale = 1
        self.fit_columns = fit_columns
        self.density_anchor_width = None
        self.responsive_columns = None
        self.hover_key = None
        self.cards = {}
        self.px = px = layout_pixels(parent)
        self.WIDTH, self.HEIGHT, self.GAP = (px(value) for value in (self.WIDTH, self.HEIGHT, self.GAP))
        super().__init__(parent, background=BG, highlightthickness=0, yscrollincrement=1)
        self.card_surfaces = CardSurfaces(self)
        self.on_open, self.on_menu, self.on_move, self.on_select = on_open, on_menu, on_move, on_select
        self.pool = ThreadPoolExecutor(max_workers=3, thread_name_prefix="thumb")
        self.thumbnails = thumbnails
        self.pending, self.cache, self.images = {}, OrderedDict(), {}
        self.display_cache = OrderedDict()
        self.cover_style = "皇冠"
        self.cover_badge = cover_photo(self, px(30), self.cover_style)
        self.sections, self.rows, self.visible, self.order = [], [], {}, []
        self.headers, self.visible_headers = {}, {}
        self.selected, self.anchor, self.press = set(), None, None
        self.single_photo = False
        self.on_rating = None
        self.on_drop = None
        self.render_pending = None
        self.painted_view = None
        self.needs_paint = True
        self.closed = False
        self.bind("<Destroy>", self.close, add=True)
        self.bind("<Configure>", lambda _: self.refresh_viewport())
        self.bind("<Map>", lambda _: self.resume())
        self.bind("<Unmap>", lambda _: self.pause())
        self.bind("<<LayoutDpiChanged>>", lambda _: self.schedule())
        self.bind("<MouseWheel>", self.wheel)
        self.bind("<ButtonPress-2>", self.start_pan)
        self.bind("<B2-Motion>", self.pan)
        self.bind("<Motion>", self.hover)
        self.bind("<Leave>", self.hover)
        self.bind("<ButtonPress-1>", self.pick)
        self.bind("<B1-Motion>", self.drag)
        self.bind("<ButtonRelease-1>", self.drop)
        self.bind("<Double-Button-1>", self.open_tile)
        self.bind("<Button-3>", self.menu)
        self.bind("<Return>", lambda _: self.open_selected())
        self.bind("<Control-a>", self.select_all)
        self.collect_task = None
        self.layout_key = None

    def viewport_key(self):
        return (self.winfo_width(), self.winfo_height(), self.canvasy(0), self.card_scale,
                getattr(self._root(), "component_styles", None))

    def refresh_viewport(self):
        if self.needs_paint or self.viewport_key() != self.painted_view:
            self.schedule()

    def resume(self):
        self.refresh_viewport()
        if self.pending and self.collect_task is None:
            self.collect_task = self.after(0, self.collect)

    def pause(self):
        if self.collect_task is not None:
            self.after_cancel(self.collect_task)
            self.collect_task = None
        for path, future in list(self.pending.items()):
            if future.cancel():
                del self.pending[path]

    def set_cover_style(self, style):
        self.cover_style = style
        self.cover_badge = cover_photo(self, self.px(30), style)
        self.schedule()

    def set_sections(self, sections, *, reset=False, headers=None):
        if reset:
            self.selected.clear()
            self.anchor = None
            self.yview_moveto(0)
        self.sections = sections
        self.layout_key = None
        self.headers = headers or {}
        self.order = []
        for title, tiles in sections:
            if title in self.headers:
                self.order.append(self.headers[title].key)
            self.order.extend(tile.key for tile in tiles)
        self.selected.intersection_update(self.order)
        self.on_select(len(self.selected))
        self.schedule()

    def schedule(self):
        self.needs_paint = True
        if not self.closed and self.render_pending is None:
            self.render_pending = self.after_idle(self.render)

    def invalidate_thumbnails(self, previous, current):
        for path in self.cache.keys() | self.pending.keys():
            old = previous.get(path)
            new = current.get(path)
            if (old and old[0]) != (new and new[0]):
                self.cache.pop(path, None)
                self.display_cache.pop(path, None)
                pending = self.pending.pop(path, None)
                if pending is not None:
                    pending.cancel()

    def scroll(self, *args):
        self.yview(*args)
        self.schedule()

    def start_pan(self, event):
        self.scan_mark(0, event.y)
        return "break"

    def pan(self, event):
        self.scan_dragto(0, event.y, gain=1)
        self.schedule()
        return "break"

    def wheel(self, event):
        self.scroll("scroll", -int(event.delta / 120) * self.px(60), "units")
        return "break"

    def tile_height(self, tile):
        return self.HEIGHT

    def card_height(self, px, thumbnail_height):
        height = type(self).HEIGHT
        return px(height + (self.tile_scale - 1) * (height - 70))

    def render(self):
        self.render_pending = None
        if not self.winfo_ismapped():
            return
        px = layout_pixels(self)
        base = type(self)
        width, height = self.winfo_width(), self.winfo_height()
        gap = px(base.GAP)
        card_width = px(base.WIDTH * self.card_scale)
        self.tile_scale = self.card_scale
        if self.fit_columns:
            if width <= 2 * gap:
                return
            # Fit complete columns at the user's preferred card width.
            preferred = card_width
            columns = max(1, (width - gap) // (preferred + gap))
            card_width = (width - gap) // columns - gap
            preview_width = card_width
            if self.density_anchor_width is None and self.card_scale != 1:
                self.density_anchor_width = width
            anchor = self.density_anchor_width
            if anchor is not None and columns == max(1, (anchor - gap) // (preferred + gap)):
                # The grid cell stays full width. Only the thumbnail inside it scales.
                preview_width = min(card_width, max(1, preferred + (width - anchor) // columns))
            self.tile_scale = preview_width / max(1, px(base.WIDTH))
        else:
            columns = self.responsive_columns or max(1, (width - 2 * gap) // (card_width + gap))
        thumbnail_limit = (max(1, min(card_width, px(base.WIDTH * self.tile_scale)) - px(14)),
                           max(1, px(101 * self.tile_scale)))
        if getattr(self, "thumbnail_limit", None) != thumbnail_limit:
            self.thumbnail_limit = thumbnail_limit
            self.display_cache.clear()
        size = card_width, self.card_height(px, thumbnail_limit[1]), gap
        if (self.WIDTH, self.HEIGHT, self.GAP) != size:
            self.px = px
            self.WIDTH, self.HEIGHT, self.GAP = size
            self.cover_badge = cover_photo(self, px(30), self.cover_style)
            self.display_cache.clear()
        key = columns, size
        if self.layout_key != key:
            self.layout_key = key
            y, self.rows = self.GAP, []
            for title, tiles in self.sections:
                if title:
                    self.rows.append((y, title, []))
                    y += self.px(34)
                for i in range(0, len(tiles), columns):
                    self.rows.append((y, None, tiles[i:i + columns]))
                    y += max(map(self.tile_height, tiles[i:i + columns])) + self.GAP
            self.row_offsets = [row[0] for row in self.rows]
            self.content_height = y
        self.configure(scrollregion=(0, 0, width, max(height, self.content_height)))
        self.painted_view = self.viewport_key()
        self.needs_paint = False
        top, bottom = self.canvasy(0), self.canvasy(height)
        self.delete("content")
        self.images.clear()
        self.visible.clear()
        self.visible_headers.clear()
        self.cards.clear()
        wanted = set()
        start = max(0, bisect_right(self.row_offsets, top) - 2)
        stop = bisect_right(self.row_offsets, bottom + self.HEIGHT)
        rows = self.rows[start:stop]
        self.paint_background(rows)
        for y, title, tiles in rows:
            if title:
                header = self.headers.get(title)
                if header is not None:
                    self.visible_headers[y] = header
                    if header.key in self.selected:
                        self.create_rectangle(self.GAP, y, width - self.GAP, y + self.px(29), fill=CARD,
                                              outline=ACCENT, tags="content")
                self.create_text(self.GAP, y + self.px(8), text=title, anchor="nw", fill=TEXT,
                                 font=layout_font(self, "Segoe UI", 11, "bold"), tags="content")
            for index, tile in enumerate(tiles):
                x = self.GAP + index * (self.WIDTH + self.GAP)
                self.visible[tile.key] = (tile, x, y)
                if tile.path:
                    wanted.add(tile.path)
                self.paint_tile(tile, x, y)
        for path, future in list(self.pending.items()):
            if path not in wanted and future.cancel():
                self.pending.pop(path)
        for path in wanted:
            if path not in self.cache and path not in self.pending:
                self.pending[path] = self.pool.submit(self.thumbnails.get, path)
        if self.pending and self.collect_task is None:
            self.collect_task = self.after(55, self.collect)

    def paint_background(self, rows):
        pass

    def paint_card_information(self, tile, x, y, photo_bottom):
        px = self.px
        caption = tile.caption if len(tile.caption) <= 22 else tile.caption[:20] + "…"
        self.create_text(x + px(8), photo_bottom + px(9), text=caption, anchor="nw", fill=TEXT,
                         font=("Segoe UI", -px(12)), tags="content")
        self.create_text(x + px(8), photo_bottom + px(28), text=tile.detail, anchor="nw", fill=MUTED,
                         font=("Segoe UI", -px(11)), tags="content")

    def paint_tile(self, tile, x, y):
        px = self.px
        tag = "content"
        self.cards[tile.key] = self.create_image(
            x, y, image=self.card_image(tile.key), anchor="nw", tags=tag,
        )
        thumbnail_height = self.thumbnail_limit[1]
        photo_bottom = y + px(6) + thumbnail_height
        photo_center = y + px(6) + thumbnail_height / 2
        self.create_rectangle(x + px(6), y + px(6), x + self.WIDTH - px(6), photo_bottom,
                              fill=BG, outline="", tags=tag)
        if tile.path in self.cache and self.cache[tile.path] is not None:
            self.cache.move_to_end(tile.path)
            if tile.path not in self.display_cache:
                image = self.cache[tile.path]
                if self.fit_columns:
                    preview = ImageOps.contain(image, self.thumbnail_limit)
                else:
                    preview = image.copy()
                    preview.thumbnail(self.thumbnail_limit)
                self.display_cache[tile.path] = ImageTk.PhotoImage(preview, master=self)
            display = self.display_cache[tile.path]
            self.images[tile.key] = display
            self.create_image(x + self.WIDTH // 2, photo_center, image=display, tags=tag)
        else:
            label = {"group": "分组", "folder": "文件夹", "rating": "星级"}.get(tile.kind, "预览不可用" if tile.path in self.cache else "载入缩略图…")
            self.create_text(x + self.WIDTH // 2, photo_center, text=label, fill=MUTED, tags=tag)
        if tile.cover:
            self.create_image(x + self.WIDTH - px(10), y + px(10), anchor="ne", image=self.cover_badge,
                              tags=(tag, "cover_badge"))
        self.paint_card_information(tile, x, y, photo_bottom)

        if tile.similarity is not None:
            start = x + px(8)
            width = self.WIDTH - px(16)
            level = photo_bottom + px(48)
            self.create_rectangle(start, level, start + width, level + px(3),
                                  fill=LINE, outline="", tags=tag)
            end = start + width * max(0, min(1, tile.similarity))
            self.create_rectangle(start, level, end, level + px(3),
                                  fill=MUTED if tile.below_threshold else ACCENT, outline="", tags=tag)
        if tile.rating is not None:
            for index in range(5):
                filled = index < tile.rating
                self.create_text(x + px(19 + 25 * index), photo_bottom + px(53), text="★" if filled else "☆",
                                 font=layout_font(self, "Segoe UI Symbol", 13), fill=RATING if filled else MUTED, tags=tag)

    def card_image(self, key):
        state = "selected" if key in self.selected else ("hover" if key == self.hover_key else "normal")
        scale = self.px(100) / 100
        return self.card_surfaces.image(self.WIDTH / scale, self.HEIGHT / scale, state)

    def hover(self, event):
        tile = self.hit(event) if event.type == tk.EventType.Motion else None
        previous, self.hover_key = self.hover_key, tile.key if tile else None
        if previous != self.hover_key:
            for key in (previous, self.hover_key):
                if key in self.cards:
                    self.itemconfigure(self.cards[key], image=self.card_image(key))

    def star_at(self, event):
        tile = self.hit(event)
        if tile is None or tile.rating is None or self.on_rating is None:
            return None
        _, x, y = self.visible[tile.key]
        # Use the same logical positions for the painted stars and their hit targets.
        unit = self.px(100) / 100
        local_x = (event.x - x) / unit - 7
        local_y = (self.canvasy(event.y) - y - self.px(101 * self.tile_scale)) / unit
        if 0 <= local_x < 125 and 47 <= local_y < 74:
            return tile, int(local_x // 25) + 1
        return None

    def collect(self):
        self.collect_task = None
        changed = False
        for path, future in list(self.pending.items()):
            if not future.done():
                continue
            self.pending.pop(path)
            try:
                self.cache[path] = future.result()
            except (OSError, ValueError):
                self.cache[path] = None
            changed = True
        while len(self.cache) > 240:
            path, _ = self.cache.popitem(last=False)
            self.display_cache.pop(path, None)
        if changed:
            self.schedule()
        if self.pending and self.winfo_ismapped():
            self.collect_task = self.after(55, self.collect)

    def close(self, event=None):
        if self.closed or (event is not None and event.widget is not self):
            return
        self.closed = True
        self.pause()
        if self.render_pending is not None:
            self.after_cancel(self.render_pending)
            self.render_pending = None
        self.pool.shutdown(wait=False, cancel_futures=True)

    def hit(self, event):
        x, y = event.x, self.canvasy(event.y)
        if self.GAP <= x <= self.winfo_width() - self.GAP:
            header = next((tile for top, tile in self.visible_headers.items() if top <= y < top + self.px(29)), None)
            if header is not None:
                return header
        return next((tile for tile, left, top in self.visible.values()
                     if left <= x <= left + self.WIDTH and top <= y <= top + self.tile_height(tile)), None)

    def pick(self, event):
        star = self.star_at(event)
        if star:
            tile, score = star
            self.press = None
            self.on_rating(tile, int(score))
            return "break"
        self.focus_set()
        tile = self.hit(event)
        if tile is None:
            self.selected.clear()
        elif event.state & 1 and self.anchor in self.order:
            a, b = sorted((self.order.index(self.anchor), self.order.index(tile.key)))
            self.selected = set(self.order[a:b + 1])
        elif event.state & 4:
            self.selected.symmetric_difference_update((tile.key,))
            self.anchor = tile.key
        elif tile.key not in self.selected:
            self.selected = {tile.key}
            self.anchor = tile.key
        self.press = (event.x, event.y, tile, False)
        self.changed()

    def drag(self, event):
        if self.press and self.press[2] and abs(event.x - self.press[0]) + abs(event.y - self.press[1]) > self.px(8):
            self.press = (*self.press[:3], True)
            self.configure(cursor="fleur")

    def drop(self, event):
        press, self.press = self.press, None
        self.configure(cursor="")
        if press and press[2] and press[3]:
            if self.on_drop is None or not self.on_drop(event, press[2]):
                self.on_move(self.hit(event))
        elif press and press[2] and not event.state & 5:
            self.selected = {press[2].key}
            self.changed()
            if self.single_photo and press[2].kind in ("photo", "adjusted"):
                self.on_open(press[2])

    def changed(self):
        self.on_select(len(self.selected))
        self.schedule()

    def open_tile(self, event):
        if self.star_at(event):
            return "break"
        tile = self.hit(event)
        if tile and not (self.single_photo and tile.kind in ("photo", "adjusted")):
            self.on_open(tile)

    def open_selected(self):
        if len(self.selected) == 1:
            key = next(iter(self.selected))
            tile = next((t for _, tiles in self.sections for t in tiles if t.key == key), None)
            if tile is None:
                tile = next((t for t in self.headers.values() if t.key == key), None)
            if tile:
                self.on_open(tile)

    def menu(self, event):
        star = self.star_at(event)
        if star:
            self.on_rating(star[0], 0)
            return "break"
        tile = self.hit(event)
        if tile and tile.key not in self.selected:
            self.selected = {tile.key}
            self.changed()
        self.on_menu(event, tile)

    def select_all(self, _):
        self.selected = set(self.order) - {tile.key for tile in self.headers.values()}
        self.changed()
        return "break"
