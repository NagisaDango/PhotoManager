"""Group selection, registration and comparison publishing."""
import json
from photomanager.ui.drawn_controls import CanvasScale, CanvasScrollbar
from collections import OrderedDict, defaultdict, deque
from math import exp
from time import perf_counter
from datetime import datetime
from pathlib import Path
import tkinter as tk
from photomanager.ui.popup import PopupWindow
from tkinter import filedialog, ttk

from PIL import Image, ImageOps, ImageTk
from photomanager.ui.controls import Choice, RoundedAction
from .badges import cover_photo
from .component_styles import CardSurfaces, canvas_colors
from .theme import RATING
from .deletion_mode import delete_key_at, draw_delete_cross
from .dpi import layout_font, layout_pixels, layout_units
from photomanager.domain.catalog import FORMATS
from photomanager.vision.photo_decode import RAW_FORMATS, open_photo

RATINGS = ("未评分", "考虑删除", "勉强保留", "正常保留", "有设计感", "精选")
class PreviewCache:
    """Share decoded previews and in-flight jobs across pages."""

    def __init__(self, pool):
        self.pool = pool
        self.entries = OrderedDict()

    def request(self, kind, paths, load, *, variant=None):
        versions = []
        for path in paths:
            try:
                stat = path.stat()
                versions.append((path, stat.st_mtime_ns, stat.st_size))
            except OSError:
                versions.append((path, None, None))
        key = kind, tuple(versions), variant
        if key not in self.entries:
            self.entries[key] = self.pool.submit(load)
        self.entries.move_to_end(key)
        limit = {"strip": 180, "candidate": 24, "comparison": 12, "pilgrimage-reference": 16}[kind]
        keys = [item for item in self.entries if item[0] == kind]
        for oldest in keys[:-limit]:
            if self.entries[oldest].done():
                del self.entries[oldest]
        return self.entries[key]


def watch_preview(widget, future, ready, still_selected):
    def cancel(_=None):
        task = getattr(widget, "preview_task", None)
        if task is not None:
            widget.after_cancel(task)
            widget.preview_task = None

    def check():
        widget.preview_task = None
        if not widget.winfo_exists() or not still_selected():
            return
        if future.done():
            ready(future)
        else:
            widget.preview_task = widget.after(25, check)
    if not hasattr(widget, "preview_task"):
        widget.bind("<Destroy>", cancel, add=True)
    cancel()
    check()


def original_pair(photo, reference, source):
    return {"path": str(photo), "reference": str(reference), "source": source, "original": True}


def comparison_items(catalog):
    """Collect usable saved pairs by photo without requiring a previous export."""
    by_photo = defaultdict(list)
    saved_references = defaultdict(list)
    for item in reversed(catalog.adjustments):
        path = Path(item["path"])
        if path.is_file() and (path.suffix == ".json" or path.with_name("transform.json").is_file()) and Path(item["reference"]).is_file():
            by_photo[item["source"]].append({**item, "original_photo": str(catalog.root / item["source"])})
        if item.get("reference_source"):
            saved_references[item["source"]].append(item["reference_source"])

    cover_references = {group.cover: group.screenshot for group in catalog.groups if group.screenshot}
    for name in dict.fromkeys([*catalog.references, *cover_references, *saved_references]):
        path = catalog.root / name
        if not path.is_file():
            continue
        # An explicit empty link means the user cleared the screenshot.
        candidates = ([catalog.references[name]] if name in catalog.references
                      else [cover_references.get(name), *saved_references[name]])
        reference = next((ref for ref in candidates if ref and Path(ref).is_file()), None)
        if reference is not None:
            by_photo[name].append(original_pair(path, reference, name))
    return by_photo


def read_original_pair(item, *, preview=False):
    with open_photo(Path(item["path"])) as source:
        photo = ImageOps.exif_transpose(source).convert("RGB")
    with open_photo(Path(item["reference"])) as source:
        reference = ImageOps.exif_transpose(source).convert("RGB")
    native_size = photo.size
    if preview:
        for image in (reference, photo):
            image.thumbnail((800, 800), Image.Resampling.LANCZOS)
    return native_size, (reference, photo)


def fit_pair(pair, size):
    return tuple(ImageOps.pad(image, size, Image.Resampling.LANCZOS, color="#17191c") for image in pair)


def comparison_preview(item):
    if item.get("original"):
        return read_original_pair(item, preview=True)
    return adjusted_pair(item, width=800)


def pair_images(item, width=None):
    return adjusted_pair(item, width)[1]


def adjusted_pair(item, width=None):
    import cv2
    import numpy as np
    from photomanager.registration.color_match import enabled as color_enabled, working_rgb
    from photomanager.registration.frame_guide import screenshot_outline
    from photomanager.registration.geometry import guide_crop
    from photomanager.registration.grid_warp import warp_grid

    path = Path(item["path"])
    if path.suffix == ".json":
        from photomanager.registration.engine import render_saved_pair
        return render_saved_pair(item, width)
    transform = json.loads(path.with_name("transform.json").read_text(encoding="utf-8"))
    reference_map = np.asarray(transform["reference_to_export"])
    color = transform.get("color_match")
    with Image.open(item["reference"]) as source:
        oriented = ImageOps.exif_transpose(source)
        reference = working_rgb(oriented) if color else oriented.convert("RGB")
    native_size, _ = guide_crop(reference.size, reference_map)
    size, crop_map = guide_crop(reference.size, reference_map, width)
    if transform.get("output_frame") == "reference_16_9":
        native_size = tuple(transform["output_size"])
    background = (23, 25, 28)
    warped_reference = Image.fromarray(cv2.warpPerspective(
        np.asarray(reference), crop_map @ reference_map, size, borderValue=background,
    ))
    with Image.open(path) as original:
        left, top, right, bottom = screenshot_outline(reference.size, reference_map)
        # Recover portions of legacy guide frames clipped by the old camera-sized PNG.
        source_path = item.get("original_photo")
        clipped = (left < -1 or top < -1 or right > original.width or bottom > original.height)
        if color_enabled(color) or transform.get("characters"):
            pixels = cv2.warpPerspective(np.asarray(original.convert("RGBA")), crop_map, size)
        elif (clipped and source_path and Path(source_path).is_file()
                and transform.get("candidate_to_export") is not None):
            with open_photo(Path(source_path)) as source:
                pixels = np.asarray(ImageOps.exif_transpose(source).convert("RGB"))
            photo_map = crop_map @ np.asarray(transform["candidate_to_export"])
            grid = transform.get("manual_grid", {})
            if grid.get("enabled"):
                rect = screenshot_outline(reference.size, crop_map @ reference_map)
                pixels = warp_grid(pixels, photo_map, size, rect, np.asarray(grid["bezier_controls"]),
                                   flags=cv2.INTER_LINEAR, border=background)
            else:
                pixels = cv2.warpPerspective(pixels, photo_map, size, borderValue=background)
        else:
            photo = original.convert("RGBA")
            ground = Image.new("RGB", photo.size, "#17191c")
            ground.paste(photo, mask=photo.getchannel("A"))
            pixels = cv2.warpPerspective(np.asarray(ground), crop_map, size, borderValue=background)
    warped_photo = Image.fromarray(pixels)
    return native_size, (warped_reference, warped_photo)


MAX_BORDER_PERCENT = 20
DEFAULT_BORDER_PERCENT = 2
FULL_HD = (1920, 1080)
GIF_MAX_WIDTH = 960
BORDER_MODES = ("上下", "左右")


def limit_width(size, width):
    w, h = size
    target_width = min(w, width)
    return target_width, max(1, round(h * target_width / w))


def scaled_size(size, percent):
    if percent <= 0:
        return 0, 0
    return tuple(max(1, round(dimension * percent / 100)) for dimension in size)


def border_pixels(size, percent):
    return round(min(size) * percent / 100)


def gif_size(native_size, *, original=False):
    if original:
        factor = min(1, GIF_MAX_WIDTH / max(native_size))
        return scaled_size(native_size, factor * 100)
    return limit_width(native_size, GIF_MAX_WIDTH)


def comparison_size(native_size, mode, border_percent, scale_percent, *, full_hd=False, original=False):
    if mode == "循环 GIF":
        base = gif_size(native_size, original=original)
    elif mode in BORDER_MODES:
        panel_size = FULL_HD if full_hd else native_size
        base = bordered_size(panel_size, mode, border_pixels(panel_size, border_percent))
        if full_hd:
            return base
    else:
        base = native_size
    return scaled_size(base, scale_percent)


def bordered_size(size, mode, border):
    w, h = size
    if mode == "上下":
        return w + 2 * border, 2 * h + 3 * border
    return 2 * w + 3 * border, h + 2 * border


def composition(reference, photo, mode, fraction=.5, border=12, color="#b9dcf6"):
    w, h = photo.size
    if mode in BORDER_MODES:
        vertical = mode == "上下"
        out = Image.new("RGB", bordered_size(photo.size, mode, border), color)
        out.paste(reference, (border, border))
        out.paste(photo, (border, h + 2*border) if vertical else (w + 2*border, border))
    elif mode == "分割":
        out = photo.copy()
        edge = round(w*fraction)
        out.paste(reference.crop((0, 0, edge, h)))
    else:
        out = Image.blend(photo, reference, fraction)
    return out

GIF_HALF_CYCLE_FRAMES = 36
GIF_FRAME_COUNT = 2 * GIF_HALF_CYCLE_FRAMES


def gif_frame_delays(seconds):
    # GIF timing resolution is 10 ms. Distribute rounding across the loop.
    total = round(seconds * 100)
    return [10 * (round((i + 1) * total / GIF_FRAME_COUNT) - round(i * total / GIF_FRAME_COUNT))
            for i in range(GIF_FRAME_COUNT)]


def export_comparison(item, directory, mode, fraction, border_percent=DEFAULT_BORDER_PERCENT,
                      color="#b9dcf6", gif_seconds=3, scale_percent=100, *, full_hd=False):
    full_hd = full_hd and mode in BORDER_MODES
    if full_hd:
        scale_percent = 100
    if not 0 < scale_percent <= 100:
        raise ValueError("导出比例必须大于 0% 且不超过 100%。")
    directory.mkdir(parents=True, exist_ok=True)
    gif_width = GIF_MAX_WIDTH if mode == "循环 GIF" else None
    if item.get("original"):
        native_size, pair = read_original_pair(item)
        size = FULL_HD if full_hd else gif_size(native_size, original=True) if gif_width else native_size
        ref, photo = fit_pair(pair, size)
    else:
        ref, photo = pair_images(item, gif_width)
        if full_hd:
            ref, photo = fit_pair((ref, photo), FULL_HD)
    suffix = ".gif" if mode == "循环 GIF" else ".png"
    path = directory / (Path(item["source"]).stem + "-" + mode + "-" + datetime.now().strftime("%Y%m%d-%H%M%S-%f") + suffix)
    if mode == "循环 GIF":
        size = scaled_size(photo.size, scale_percent)
        if size != photo.size:
            ref, photo = (panel.resize(size, Image.Resampling.LANCZOS) for panel in (ref, photo))
        frames = [Image.blend(photo, ref, i / GIF_HALF_CYCLE_FRAMES).convert("P", palette=Image.Palette.ADAPTIVE)
                  for i in [*range(GIF_HALF_CYCLE_FRAMES + 1), *range(GIF_HALF_CYCLE_FRAMES - 1, 0, -1)]]
        frames[0].save(path, save_all=True, append_images=frames[1:], loop=0, duration=gif_frame_delays(gif_seconds))
    else:
        border = border_pixels(photo.size, border_percent)
        image = composition(ref, photo, mode, fraction, border, color)
        size = scaled_size(image.size, scale_percent)
        if size != image.size:
            image = image.resize(size, Image.Resampling.LANCZOS)
        image.save(path)
    return path

class PhotoStrip:
    """Thumbnail selector with a scrollbar indicating the visible range."""

    HEIGHT = 106
    ITEM_WIDTH = 114

    def __init__(self, app, parent, entries, index, choose, state, scroll_key, *, show_scrollbar=True, on_rating=None):
        self.app, self.page, self.entries = app, parent, entries
        self.thumbnail_scale = 1.0
        self.on_rating = on_rating
        self.on_remove = None
        self.px = px = layout_pixels(parent)
        self.HEIGHT, self.ITEM_WIDTH = (px(value) for value in (self.HEIGHT, self.ITEM_WIDTH))
        self.index, self.choose, self.state, self.scroll_key = index, choose, state, scroll_key
        self.thumbs = {}
        self.show_scrollbar = show_scrollbar
        self.load_thumbnails = True
        self.strip_job = None
        self.motion = deque(maxlen=12)
        self.inertia_task = None
        self.strip = tk.Canvas(parent, height=self.HEIGHT, highlightthickness=0,
                               background=ttk.Style(parent).lookup("TFrame", "background"),
                               xscrollincrement=1)
        self.strip.pack(fill="x")
        self.cover_style = self.app.cover_style
        self.cover_badge = cover_photo(self.strip, px(23), self.cover_style)
        self.slider = CanvasScrollbar(parent, orient="horizontal", command=self.scroll_strip)
        self.strip.configure(scrollregion=(0, 0, self.content_width(), self.HEIGHT),
                             xscrollcommand=self.update_scrollbar)
        self.strip.bind("<Configure>", lambda _: self.draw_strip())
        self.strip.bind("<Map>", lambda _: self.draw_strip())
        self.strip.bind("<<RefreshPhotoStrip>>", lambda _: self.draw_strip())
        self.strip.bind("<<LayoutDpiChanged>>", lambda _: self.draw_strip())
        self.strip.bind("<Destroy>", self.cancel_strip)
        self.strip.bind("<Unmap>", self.cancel_strip)
        self.strip.bind("<ButtonPress-1>", self.strip_press)
        self.strip.bind("<B1-Motion>", self.strip_drag)
        self.strip.bind("<ButtonRelease-1>", self.strip_release)
        self.strip.bind("<MouseWheel>", lambda event: self.scroll_strip("scroll", -int(event.delta/120)*self.px(95), "units"))
        self.strip.xview_moveto(state.get(scroll_key, index / max(1, len(entries))))

    def update_scrollbar(self, first, last):
        if self.show_scrollbar:
            self.slider.set_auto(first, last, after=self.strip, fill="x")

    def can_scroll(self):
        return self.content_width() > self.strip.winfo_width()

    def reset_fitting_strip(self):
        if not self.can_scroll():
            self.cancel_inertia()
            if self.strip.canvasx(0) != 0:
                self.strip.xview_moveto(0)

    def scroll_strip(self, *args):
        if not self.can_scroll():
            return
        self.cancel_inertia()
        self.strip.xview(*args)
        self.state[self.scroll_key] = self.strip.xview()[0]
        self.draw_strip()

    def content_width(self):
        return len(self.entries) * self.ITEM_WIDTH

    def item_start(self, index):
        return index * self.ITEM_WIDTH

    def index_at(self, x):
        return int(x // self.ITEM_WIDTH)

    def reveal(self, index):
        self.cancel_inertia()
        self.index = index
        start = self.item_start(index)
        viewport = self.strip.winfo_width()
        current = self.strip.canvasx(0)
        if self.can_scroll() and (start < current or start + self.ITEM_WIDTH > current + viewport):
            left = start - (viewport - self.ITEM_WIDTH) / 2
            self.strip.xview_moveto(left / max(1, self.content_width()))
        self.draw_strip()

    def strip_press(self, event):
        self.cancel_inertia()
        self.motion.clear()
        self.record_motion()
        self.start_x = event.x
        self.dragging = False
        self.strip.scan_mark(event.x, 0)

    def strip_drag(self, event):
        if self.dragging or abs(event.x - self.start_x) >= self.px(5):
            self.dragging = True
            if not self.can_scroll():
                return
            self.strip.scan_dragto(event.x, 0, gain=1)
            self.record_motion()
            self.state[self.scroll_key] = self.strip.xview()[0]
            self.draw_strip()

    def strip_release(self, event):
        if self.dragging:
            now = perf_counter()
            if self.can_scroll() and self.motion and now - self.motion[-1][0] < .09:
                self.record_motion(now)
                first_time, first_position = self.motion[0]
                elapsed = now - first_time
                if elapsed > .01:
                    velocity = (self.motion[-1][1] - first_position) / elapsed
                    if abs(velocity) >= 65:
                        self.start_inertia(max(-2200, min(2200, velocity)))
            self.dragging = False
            return
        if self.on_remove is not None and (key := delete_key_at(self.strip, event)) is not None:
            if not self.app.busy:
                self.on_remove(int(key))
            return "break"
        if self.rate_at(event):
            return "break"
        index = self.index_at(self.strip.canvasx(event.x))
        if not self.dragging and not self.app.busy and 0 <= index < len(self.entries):
            self.index = index
            self.choose(index)
            self.draw_strip()

    def rate_at(self, event, *, clear=False):
        if self.on_rating is None:
            return False
        x, y = self.strip.canvasx(event.x), self.strip.canvasy(event.y)
        for item in self.strip.find_overlapping(x, y, x, y):
            for tag in self.strip.gettags(item):
                if tag.startswith("strip-rating:"):
                    _, index, score = tag.split(":")
                    if not self.app.busy:
                        self.on_rating(int(index), 0 if clear else int(score))
                    return True
        return False

    def record_motion(self, now=None):
        now = perf_counter() if now is None else now
        self.motion.append((now, self.strip.canvasx(0)))
        while len(self.motion) > 1 and self.motion[0][0] < now - .12:
            self.motion.popleft()

    def cancel_inertia(self):
        if self.inertia_task is not None:
            self.strip.after_cancel(self.inertia_task)
            self.inertia_task = None

    def start_inertia(self, velocity):
        position = self.strip.canvasx(0)
        limit = max(0, self.content_width() - self.strip.winfo_width())
        last_frame = perf_counter()

        def step():
            nonlocal position, last_frame, velocity
            self.inertia_task = None
            now = perf_counter()
            elapsed = min(.05, now - last_frame)
            last_frame = now
            damping = exp(-6 * elapsed)
            position += velocity * (1 - damping) / 6
            velocity *= damping
            clamped = min(limit, max(0, position))
            self.strip.xview_moveto(clamped / max(1, self.content_width()))
            self.state[self.scroll_key] = self.strip.xview()[0]
            self.draw_strip()
            if position == clamped and abs(velocity) > 20:
                self.inertia_task = self.strip.after(16, step)

        self.inertia_task = self.strip.after(16, step)

    def draw_strip(self):
        if not hasattr(self, "card_surfaces"):
            self.card_surfaces = CardSurfaces(self.strip)
        pixels = layout_pixels(self.page)
        scale = self.thumbnail_scale
        def px(value):
            return pixels(value * scale)
        height, width = px(type(self).HEIGHT), px(type(self).ITEM_WIDTH)
        resized = (height, width) != (self.HEIGHT, self.ITEM_WIDTH)
        if resized:
            scroll = self.strip.xview()[0]
            self.px, self.HEIGHT, self.ITEM_WIDTH = px, height, width
            self.thumbs.clear()
            self.strip.configure(height=height, scrollregion=(0, 0, len(self.entries) * width, height))
            self.strip.xview_moveto(scroll)
        self.reset_fitting_strip()
        preview_size = px(100), px(59)
        if resized or self.cover_style != self.app.cover_style:
            self.cover_style = self.app.cover_style
            self.cover_badge = cover_photo(self.strip, px(23), self.cover_style)
        style = ttk.Style(self.page)
        self.strip.configure(background=style.lookup("TFrame", "background"))
        foreground = style.lookup("TLabel", "foreground")
        self.strip.delete("all")
        left = max(0, int(self.strip.canvasx(0)//self.ITEM_WIDTH))
        right = min(len(self.entries), int(self.strip.canvasx(self.strip.winfo_width())//self.ITEM_WIDTH)+1)
        for index in list(self.thumbs):
            if not left <= index < right:
                del self.thumbs[index]
        for index in range(left, right):
            label, path, cover, rating, *details = self.entries[index]()
            x = index*self.ITEM_WIDTH
            skin = self.card_surfaces.image(108 * scale, (type(self).HEIGHT - 5) * scale,
                                            "selected" if index == self.index else "normal")
            self.strip.create_image(x + px(2), px(2), anchor="nw", image=skin)
            self.strip.create_rectangle(x + px(6), px(4), x + px(106), px(63),
                                        fill=style.lookup("Design.Bg.TFrame", "background"), outline="")
            image = self.thumbnail(index, path, preview_size)
            if image is not None:
                self.strip.create_image(x + px(56), px(33), image=image)
            self.strip.create_text(x + px(6 if details else 56), px(73), text=label[:15], anchor="w" if details else "center", fill=foreground, font=("Segoe UI", -px(12)))
            if cover:
                self.strip.create_image(x + px(28 if self.on_remove else 106), px(6), anchor="ne", image=self.cover_badge, tags="cover_badge")
            if details:
                group, version = details
                self.strip.create_text(x + px(105), px(91), text=group, anchor="e",
                                       fill=foreground, font=("Segoe UI", -px(9)))
                if version:
                    self.strip.create_text(x + px(104), px(61), text=version, anchor="se",
                                           fill=foreground, font=("Segoe UI", -px(9)))
            if rating is not None and self.app.show_ratings:
                for star in range(5):
                    filled = star < rating
                    self.strip.create_text(x + px((9 + 13 * star) if details else (22 + 17 * star)), px(91), text="★" if filled else "☆",
                                           fill=RATING if filled else style.lookup("Muted.TLabel", "foreground"),
                                           font=layout_font(self.strip, "Segoe UI Symbol", 10),
                                           tags=(f"strip-rating:{index}:{star + 1}",))
            if self.on_remove is not None:
                draw_delete_cross(self.strip, x + px(105), px(6), px(20), f"delete:{index}")
        if self.strip_job is None and any(item[1] is not None for item in self.thumbs.values()):
            self.strip_job = self.strip.after(30, self.poll_strip)

    def thumbnail(self, index, path, preview_size):
        thumb = self.thumbs.get(index)
        if thumb is None or thumb[0] != path:
            future = None
            if self.load_thumbnails:
                cache = self.app.thumbnails
                future = self.app.previews.request(
                    "strip", (path,),
                    lambda p=path, store=cache, size=preview_size: PhotoStrip.cover_preview(store, p, size),
                    variant=preview_size,
                )
            thumb = (path, future, None)
            if future is not None:
                self.thumbs[index] = thumb
        path, future, image = thumb
        if future is not None and future.done():
            try:
                image = ImageTk.PhotoImage(future.result(), master=self.strip)
            except (OSError, ValueError):
                image = None
            self.thumbs[index] = (path, None, image)
        return image

    def poll_strip(self):
        self.strip_job = None
        self.draw_strip()

    @staticmethod
    def cover_preview(cache, path, size):
        image = cache.get(path)
        image.thumbnail(size, Image.Resampling.LANCZOS)
        return image

    def cancel_strip(self, _):
        self.cancel_inertia()
        if self.strip_job is not None:
            self.strip.after_cancel(self.strip_job)
            self.strip_job = None

class CompactPhotoStrip(PhotoStrip):
    HEIGHT = 86


class Studio:
    def __init__(self, app, page, kind, default_dir):
        self.app, self.page, self.kind = app, page, kind
        self.default_dir = default_dir
        self.state = app.studio_state.setdefault((app.catalog.root, kind), {})
        if kind == "对比图":
            self.setup_comparisons()
            return
        groups = app.catalog.groups
        self.entries = [(g.id, g, None) for g in groups]
        if kind != "组内选片":
            owned = {name for g in groups for name in g.members}
            self.entries.extend(("photo:" + n, None, n) for n in app.catalog.assets
                                if n not in owned and (app.catalog.root / n).is_file())
        if not self.entries:
            ttk.Label(page, text="暂无可选照片。").pack(anchor="w")
            return
        if kind == "组内选片":
            ttk.Label(page, text=kind, style="Title.TLabel").pack(anchor="w", pady=layout_units((0, 6)))
        self.sort = None
        if kind == "调整":
            toolbar = ttk.Frame(page)
            toolbar.pack(fill="x", pady=layout_units((0, 6)))
            self.sort = tk.StringVar(master=page, value=self.state.get("sort", "拍摄时间 ↑"))
            ttk.Label(toolbar, text="排序").pack(side="left", padx=layout_units((0, 8)))
            Choice(toolbar, self.sort, ("拍摄时间 ↑", "拍摄时间 ↓", "名称 ↑", "名称 ↓"),
                   self.resort, width=14).pack(side="left")
            self.order_entries()
        preferred = self.state.get("selection", app.group_id)
        self.index = next((i for i, entry in enumerate(self.entries) if entry[0] == preferred), 0)
        self.group_strip = PhotoStrip(app, page, self.group_entries(), self.index,
                                      self.select_group, self.state, "scroll")
        self.content = ttk.Frame(page)
        self.content.pack(fill="both", expand=True, pady=layout_units((8, 0)))
        self.populate()

    def setup_comparisons(self):
        toolbar = ttk.Frame(self.page)
        toolbar.pack(fill="x", pady=layout_units((0, 6)))
        ttk.Label(toolbar, text="照片来源", style="Muted.TLabel").pack(side="left", padx=layout_units((0, 8)))
        self.pilgrimage_source = RoundedAction(toolbar, text="巡礼配对", command=self.show_pilgrimage_source)
        self.pilgrimage_source.pack(side="left")
        self.manual_source = RoundedAction(toolbar, text="手动选择照片", command=self.show_manual_source)
        self.manual_source.pack(side="left", padx=layout_units(6))
        self.show_original_only = tk.BooleanVar(master=toolbar, value=self.state.get("show_original_only", True))
        self.original_only_filter = ttk.Checkbutton(toolbar, text="显示仅原图", variable=self.show_original_only,
                                                    command=self.filter_export_photos)
        self.original_only_filter.pack(side="left", padx=layout_units(8))
        self.comparison_strip = ttk.Frame(self.page)
        self.comparison_strip.pack(fill="x")
        self.content = ttk.Frame(self.page)
        self.content.pack(fill="both", expand=True, pady=layout_units((8, 0)))
        self.refresh_comparisons()

    def filter_export_photos(self):
        if self.app.busy:
            self.show_original_only.set(self.state.get("show_original_only", True))
            return
        self.state["show_original_only"] = self.show_original_only.get()
        if self.entries:
            self.populate()

    def show_pilgrimage_source(self):
        if self.state.get("export_source") != "manual":
            return
        self.state["export_source"] = "pilgrimage"
        self.state["selection"] = self.state.get("pilgrimage_selection")
        self.refresh_comparisons()

    def show_manual_source(self):
        previous = self.state.get("manual_selection")
        if self.state.get("export_source") != "manual" and previous:
            self.state["pilgrimage_selection"] = self.state.get("selection")
            self.state.update(export_source="manual", selection=previous)
            self.refresh_comparisons()
            if self.entries:
                return
        self.choose_export_photos()

    def choose_export_photos(self):
        suffixes = " ".join("*" + suffix for suffix in sorted(FORMATS | RAW_FORMATS))
        types = [("图像文件", suffixes), ("全部文件", "*.*")]
        photo = filedialog.askopenfilename(parent=self.page, title="选择实拍照片",
                                           initialdir=self.app.catalog.root, filetypes=types)
        if not photo:
            return
        reference = filedialog.askopenfilename(parent=self.page, title="选择动漫截图（取消则仅使用实拍）",
                                               initialdir=Path(photo).parent, filetypes=types)
        if self.state.get("export_source") != "manual":
            self.state["pilgrimage_selection"] = self.state.get("selection")
        if reference:
            self.state["direct_pair"] = original_pair(Path(photo), Path(reference), Path(photo).name)
            selection = "direct"
        else:
            self.state["direct_single"] = {"path": photo, "source": Path(photo).name,
                                           "reference": None, "original": True}
            selection = "direct-single"
        self.state.update(export_source="manual", selection=selection, manual_selection=selection)
        self.refresh_comparisons()

    @staticmethod
    def export_row(parent, caption):
        row = ttk.Frame(parent)
        row.pack(fill="x")
        ttk.Label(row, text=caption, width=16, style="Section.TLabel").pack(side="left", padx=layout_units((0, 6)))
        strip = ttk.Frame(row)
        strip.pack(side="left", fill="x", expand=True)
        return strip

    def collect_comparisons(self):
        self.comparisons = comparison_items(self.app.catalog)
        store = self.app.pilgrimage_store(self.app.catalog.root)
        self.screenshots = {}
        for key, screenshot in store.screenshots.items():
            reference = store.picture(key)
            if not reference.is_file():
                continue
            items = []
            for name in screenshot["pairs"]:
                photo = self.app.catalog.root / name
                if photo.is_file():
                    items.append(original_pair(photo, reference, name))
                labels = screenshot.get("version_names", {})
                items.extend({**item, "version_label": labels.get(item["path"])}
                             for item in self.comparisons.get(name, ())
                             if not item.get("original") and Path(item.get("reference_source") or item["reference"]) == reference)
            if items:
                self.screenshots["screenshot:" + key] = (screenshot["name"], reference, items)
        # Legacy comparison records remain available by their stored reference.
        # A new unconfirmed adjustment never becomes an exportable pair here.
        legacy_items = () if any(record.get("batch") for record in store.deletions) else self.comparisons.values()
        for items in legacy_items:
            for item in items:
                reference = Path(item.get("reference_source") or item["reference"])
                if reference.is_relative_to(store.images):
                    continue
                if not reference.is_file():
                    reference = Path(item["reference"])
                if reference.is_file():
                    entry = self.screenshots.setdefault("legacy:" + str(reference), (reference.name, reference, []))
                    entry[2].append(item)

    def refresh_comparisons(self):
        manual = self.state.get("export_source", "manual" if self.state.get("selection") in
                                ("direct", "direct-single") else "pilgrimage") == "manual"
        if manual:
            self.screenshots = {}
        else:
            self.collect_comparisons()
        self.state["export_source"] = "manual" if manual else "pilgrimage"
        self.pilgrimage_source.state(["!selected" if manual else "selected"])
        self.manual_source.state(["selected" if manual else "!selected"])
        self.original_only_filter.state(["disabled" if manual else "!disabled"])
        if manual:
            key = self.state.get("manual_selection") or self.state.get("selection")
            item = self.state.get("direct_pair" if key == "direct" else "direct_single")
            reference = item.get("reference") if item else None
            self.entries = [(key, None, reference or item["path"])] if (
                item and Path(item["path"]).is_file() and (not reference or Path(reference).is_file())
            ) else []
        else:
            self.entries = [(key, None, str(reference)) for key, (_, reference, _) in self.screenshots.items()]
        for child in self.comparison_strip.winfo_children():
            child.destroy()
        visible_screenshots = self.entries and self.entries[0][0] != "direct-single"
        row = self.export_row(self.comparison_strip, f"动漫截图（{len(self.entries) if visible_screenshots else 0}）")
        self.group_strip = None
        if not self.entries:
            for child in self.content.winfo_children():
                child.destroy()
            self.export_row(self.content, "配对照片（0）" if not manual else "实拍照片（0）")
            ttk.Label(self.content, text="暂无可导出的照片。", style="Muted.TLabel").pack(anchor="w")
            return
        preferred = self.state.get("selection", self.app.group_id)
        self.index = next((i for i, entry in enumerate(self.entries) if entry[0] == preferred), 0)
        if visible_screenshots:
            self.group_strip = CompactPhotoStrip(self.app, row, self.group_entries(), self.index,
                                                  self.select_group, self.state, "scroll")
        self.populate()

    def restore_selection(self):
        if not self.entries:
            return
        preferred = self.state.get("selection", self.app.group_id)
        index = next((i for i, entry in enumerate(self.entries) if entry[0] == preferred), self.index)
        if index != self.index and self.group_strip is not None:
            self.group_strip.index = index
            self.group_strip.reveal(index)
            self.select_group(index)

    def order_entries(self):
        root = self.app.catalog.root
        def describe(entry):
            _, group, name = entry
            return (group.name, root / group.cover, "group") if group else (Path(name).name, root / name, "photo")
        self.entries = self.app.sort_items(self.entries, describe, selection=self.sort.get())

    def group_entries(self):
        root = self.app.catalog.root
        def item(key, group, name):
            if key in getattr(self, "screenshots", {}):
                title, reference, _ = self.screenshots[key]
                return title, reference, False, None
            if key == "direct-single":
                return Path(name).name, Path(name), False, None
            if key == "direct":
                return Path(name).name, Path(name), False, None
            if group:
                return group.name, root / group.cover, False, None
            return self.app.photo_caption(root / name), root / name, False, self.app.catalog.ratings.get(name, 0)
        return [lambda key=key, g=g, n=n: item(key, g, n) for key, g, n in self.entries]

    def resort(self):
        selected = self.entries[self.index][0]
        self.state["sort"] = self.sort.get()
        self.order_entries()
        self.index = next(i for i, entry in enumerate(self.entries) if entry[0] == selected)
        self.group_strip.index = self.index
        self.group_strip.entries = self.group_entries()
        self.group_strip.scroll_strip("moveto", self.index / len(self.entries))
        self.populate()

    def select_group(self, index):
        self.index = index
        self.populate()

    def photo_strip(self, parent, members, selected, choose, state, key, group=None):
        root = self.app.catalog.root
        entries = [lambda name=name: (self.app.photo_caption(root / name), root / name, bool(group and name == group.cover),
                                      self.app.catalog.ratings.get(name, 0)) for name in members]
        index = members.index(selected)
        return PhotoStrip(self.app, parent, entries, index, lambda i: choose(members[i]), state, key)

    def populate(self):
        for widget in self.content.winfo_children():
            widget.destroy()
        key, group, single = self.entries[self.index]
        self.state["selection"] = key
        members = group.members if group else [single]
        if self.kind == "组内选片":
            self.selection(group)
        elif self.kind == "调整":
            from photomanager.registration.gui import RegistrationWindow
            entry_state = self.state.setdefault(key, {})
            if group:
                members = self.app.sort_items(members, lambda n: (Path(n).name, self.app.catalog.root/n, "photo"),
                                              selection=self.sort.get())
            candidate = entry_state.get("candidate") or (group.cover if group else single)
            if candidate not in members:
                candidate = group.cover if group else single
            holder = ttk.Frame(self.content)
            holder.pack(fill="both", expand=True)
            def open_photo(name):
                entry_state["candidate"] = name
                for widget in holder.winfo_children():
                    widget.destroy()

                def bind_reference(path):
                    self.app.catalog.references[name] = path
                    if group and name == group.cover:
                        group.screenshot = path
                    self.app.dirty = True

                def busy(value):
                    self.app.busy = value

                def result(photo, reference, path):
                    root = self.app.catalog.root
                    source = self.app.catalog.name(photo)
                    pair = dict(source=source, reference=str(path.with_name("reference.png")), path=str(path),
                                reference_source=str(reference))
                    self.app.adjustment_store.save(self.app.business_root(root), pair)
                    self.app.catalog.adjustments.append(pair)
                    self.app.save_linked_business()

                latest = next((item for item in reversed(self.app.catalog.adjustments)
                               if item["source"] == name and Path(item["path"]).is_file()), None)
                default_reference = group.screenshot if group and name == group.cover else ""
                reference = self.app.catalog.references.get(name, default_reference)
                if latest is not None and (name not in self.app.catalog.references
                                           or (reference and not Path(reference).is_file())):
                    for candidate_path in (reference, latest.get("reference_source"), latest["reference"]):
                        if candidate_path and Path(candidate_path).is_file():
                            reference = candidate_path
                            break
                RegistrationWindow(holder, reference, str(self.app.catalog.root/name),
                                   str(self.default_dir / (group.id if group else "单张照片")), bind_reference,
                                   busy, result, point_dir=self.default_dir.parent / "Points",
                                   inline=self.app.adjustment_location == "程序内",
                                   points_inline=self.app.points_location == "程序内", editor_parent=self.page,
                                   state=entry_state.setdefault(name, {}),
                                   saved_output=Path(latest["path"]) if latest else None,
                                   preview_cache=self.app.previews,
                                   dock_preferences=self.app.workspace_docks.setdefault("调整", {}))
            if len(members) > 1:
                strip_holder = ttk.Frame(self.content)
                strip_holder.pack(side="bottom", fill="x")
                ttk.Label(strip_holder, text="用于调整的实拍").pack(anchor="w", padx=layout_units(12))
                self.photo_strip(strip_holder, members, candidate, open_photo, entry_state, "photo_scroll", group)
            open_photo(candidate)
        else:
            if key == "direct":
                items = [self.state["direct_pair"]]
            elif key == "direct-single":
                items = [self.state["direct_single"]]
            else:
                items = self.screenshots[key][2]
            self.publish(items, self.state.setdefault(key, {}))

    def selection(self, group):
        from .viewer import PhotoViewer

        parent = self.content
        for row in (0, 2):
            parent.rowconfigure(row, weight=0)
        parent.rowconfigure(1, weight=1)
        controls = ttk.Frame(parent)
        controls.grid(row=0, column=0, columnspan=2, sticky="ew", pady=layout_units((0, 6)))
        state = self.state.setdefault(group.id, {})
        members = tuple(group.members)
        root = self.app.catalog.root
        viewers, frames, cover_buttons = [], [], []
        active = tk.StringVar(master=controls)
        ttk.Label(controls, textvariable=active, style="Muted.TLabel").pack(side="right")

        def focus_viewer(index):
            active.set(("左侧照片", "右侧照片")[index])
            for column, frame in enumerate(frames):
                frame.configure(style="Active.Viewport.TFrame" if column == index else "Viewport.TFrame")

        def photo_tiles():
            return self.app.viewer_metadata(self.app.photo_tile(root / name) for name in members)

        def refresh_viewers():
            photos = photo_tiles()
            for column, viewer in enumerate(viewers):
                viewer.photos = photos
                viewer.update_annotations()
                update_cover_button(column, viewer.index)
            self.app.redraw_studio_strips(self.page)

        def update_cover_button(column, index):
            if column < len(cover_buttons):
                is_cover = members[index] == group.cover
                button = cover_buttons[column]
                button.configure(text="当前组封面" if is_cover else "设为本组封面")
                button.state(["disabled" if is_cover else "!disabled"])

        def choose_photo(column, index):
            state[column] = members[index]
            update_cover_button(column, index)

        def choose_cover(index):
            self.app.set_cover(group, members[viewers[index].index])
            refresh_viewers()
            active.set(f"{group.name} 的封面已更新 · {group.cover}")

        photos = photo_tiles()
        for column in range(2):
            parent.columnconfigure(column, weight=1, uniform="candidate")
            default = group.cover if column == 0 else next(
                (name for name in members if name != group.cover), group.cover
            )
            selected = state.get(column)
            index = members.index(selected if selected in members else default)
            pane = ttk.Frame(parent, padding=layout_units(2))
            pane.grid(row=1, column=column, sticky="nsew", padx=layout_units(4))
            frames.append(pane)
            viewer = PhotoViewer(
                self.app, photos, index, parent=pane,
                on_select=lambda i, column=column: choose_photo(column, i),
                on_rating=refresh_viewers, shared_controls=True,
            )
            viewer.window.pack(fill="both", expand=True)
            viewers.append(viewer)
            viewer.window.bind("<FocusIn>", lambda _, column=column: focus_viewer(column), add=True)
            button = RoundedAction(parent, command=lambda column=column: choose_cover(column))
            button.grid(row=2, column=column, pady=layout_units(4))
            cover_buttons.append(button)
            update_cover_button(column, index)

        def set_view_mode(actual):
            for viewer in viewers:
                viewer.mode(actual)

        for title, actual in (("适应窗口", False), ("100% 像素", True)):
            RoundedAction(controls, text=title, command=lambda value=actual: set_view_mode(value)).pack(
                side="left", padx=layout_units((0, 6)),
            )

        def set_display_option(widget_var, method, enabled):
            for viewer in viewers:
                getattr(viewer, widget_var).set(enabled)
                getattr(viewer, method)()

        for title, attr, method in (("拍摄信息", "show_info", "draw"),
                                    ("显示对焦点", "show_focus", "draw"),
                                    ("显示横条", "show_filmstrip", "toggle_filmstrip")):
            option = tk.BooleanVar(master=controls, value=getattr(viewers[0], attr).get())
            ttk.Checkbutton(controls, text=title, variable=option,
                            command=lambda attr=attr, method=method, option=option:
                            set_display_option(attr, method, option.get())).pack(side="left", padx=layout_units(4))
        def overlap():
            from .pilgrimage import ReferencePreview

            paths = tuple(viewer.photos[viewer.index].path for viewer in viewers)
            dialog = PopupWindow(parent)
            dialog.transient(self.app.root)
            dialog.title("组内选片 · 重叠比较")
            dialog.geometry(f"{int(self.app.root.winfo_width() * .7)}x{int(self.app.root.winfo_height() * .7)}")
            preview = ReferencePreview(dialog, self.app)
            opacity = tk.DoubleVar(master=dialog, value=.5)
            controls = ttk.Frame(dialog)
            controls.pack(side="bottom", fill="x")
            ttk.Label(controls, text="右侧实拍透明度").pack(side="left")
            preview.pack(fill="both", expand=True)
            images = None

            def draw(_=None):
                if images is not None:
                    preview.picture = Image.blend(*images, opacity.get())
                    preview.schedule()

            CanvasScale(controls, from_=0, to=1, variable=opacity, command=draw).pack(side="left", fill="x", expand=True)

            def ready(result):
                nonlocal images
                try:
                    _, pictures = result.result()
                    images = fit_pair(pictures, (960, 640))
                except (OSError, ValueError, RuntimeError) as error:
                    ttk.Label(controls, text=str(error)).pack(side="right")
                draw()

            future = self.app.previews.request("comparison", paths, lambda: read_original_pair(
                original_pair(paths[1], paths[0], paths[1].name), preview=True), variant="selection-overlap")
            watch_preview(preview, future, ready, preview.winfo_exists)

        RoundedAction(controls, text="重叠比较", command=overlap).pack(side="right")
        focus_viewer(0)
        viewers[0].window.after_idle(viewers[0].focus_canvas)

    def publish(self, items, state):
        from .export_panel import ExportPanel
        from .export_version_strip import VersionPhotoStrip

        groups = {}
        for item in items:
            groups.setdefault(item["source"], {})[item["path"]] = item
        if self.state.get("export_source") != "manual" and not self.show_original_only.get():
            groups = {source: candidates for source, candidates in groups.items()
                      if any(not item.get("original") for item in candidates.values())}
        versions = []
        spans = []
        for source, candidates in groups.items():
            start = len(versions)
            ordered = [item for item in candidates.values() if item.get("original")]
            ordered.extend(item for item in reversed(candidates.values()) if not item.get("original"))
            number = 0
            for item in ordered:
                if item.get("original"):
                    label = "原图"
                else:
                    number += 1
                    label = item.get("version_label") or f"调整 {number}"
                versions.append((label, item))
            spans.append((Path(source).name, start, len(versions)))

        index = next((i for i, (_, item) in enumerate(versions) if item["path"] == state.get("version")), 0)
        title = "实拍照片" if self.state.get("selection") == "direct-single" else "配对照片"
        row = self.export_row(self.content, f"{title}（{len(groups)}）")
        if not versions:
            ttk.Label(row, text="当前截图下没有带调整方案的配对照片。", style="Muted.TLabel").pack(anchor="w")
            return
        ttk.Separator(self.content, style="Design.TSeparator").pack(fill="x", pady=layout_units(6))
        panel = ExportPanel(self, self.content, state)

        def select_version(selected):
            _, item = versions[selected]
            if panel.item is item:
                return
            state["version"] = item["path"]
            panel.load(item)

        VersionPhotoStrip(self.app, row, versions, spans, index, select_version, state, "version_scroll")
        select_version(index)
