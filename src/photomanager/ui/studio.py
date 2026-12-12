"""Group selection, registration and comparison publishing."""
import json
from photomanager.ui.drawn_controls import RoundedEntry, CanvasScale, CanvasScrollbar
from collections import OrderedDict, defaultdict, deque
from math import exp, isfinite
from time import perf_counter
from datetime import datetime
from pathlib import Path
import tkinter as tk
from tkinter import filedialog, messagebox, ttk

from PIL import Image, ImageDraw, ImageOps, ImageTk
from photomanager.ui.controls import Choice, RoundedAction
from .badges import cover_photo
from .component_styles import CardSurfaces, canvas_colors
from .color_picker import ColorPicker
from .theme import RATING
from .dock import DockedWorkspace
from .dpi import layout_font, layout_pixels, layout_units
from photomanager.registration.interaction import jump_slider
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
        if path.is_file() and path.with_name("transform.json").is_file() and Path(item["reference"]).is_file():
            by_photo[item["source"]].append(item)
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
    with Image.open(item["path"]) as source:
        native_size = source.size
    return native_size, pair_images(item, 800)

def pair_images(item, width=None):
    import cv2
    import numpy as np
    path = Path(item["path"])
    transform = json.loads(path.with_name("transform.json").read_text(encoding="utf-8"))
    with Image.open(path) as original:
        w, h = original.size
        size = original.size if width is None else limit_width(original.size, width)
        photo = original.convert("RGBA")
        if photo.size != size:
            photo = photo.resize(size, Image.Resampling.LANCZOS)
    with Image.open(item["reference"]) as source:
        ref = np.asarray(ImageOps.exif_transpose(source).convert("RGB"))
    matrix = np.diag([size[0]/w, size[1]/h, 1]) @ np.asarray(transform["reference_to_export"])
    reference = Image.fromarray(cv2.warpPerspective(ref, matrix, size))
    ground = Image.new("RGB", size, "#17191c")
    ground.paste(photo, mask=photo.getchannel("A"))
    return reference, ground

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
        self.px = px = layout_pixels(parent)
        self.HEIGHT, self.ITEM_WIDTH = (px(value) for value in (self.HEIGHT, self.ITEM_WIDTH))
        self.index, self.choose, self.state, self.scroll_key = index, choose, state, scroll_key
        self.thumbs = {}
        self.show_scrollbar = show_scrollbar
        self.load_thumbnails = True
        self.strip_job = None
        self.track_drag = None
        self.motion = deque(maxlen=12)
        self.inertia_task = None
        self.strip = tk.Canvas(parent, height=self.HEIGHT, highlightthickness=0,
                               background=ttk.Style(parent).lookup("TFrame", "background"),
                               xscrollincrement=1)
        self.strip.pack(fill="x")
        self.cover_style = self.app.cover_style
        self.cover_badge = cover_photo(self.strip, px(23), self.cover_style)
        self.slider = CanvasScrollbar(parent, orient="horizontal", style="Strip.Horizontal.TScrollbar",
                                    command=self.scroll_strip, track_press=self.jump_to_track,
                                    track_drag=self.drag_from_track, track_release=self.release_track)
        self.strip.configure(scrollregion=(0, 0, len(entries)*self.ITEM_WIDTH, self.HEIGHT),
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

    def jump_to_track(self, event):
        self.cancel_inertia()
        if self.slider.identify(event.x, event.y).endswith("thumb"):
            return
        first, last = self.strip.xview()
        fraction = event.x / max(1, self.slider.winfo_width())
        self.scroll_strip("moveto", fraction - (last - first) / 2)
        self.track_drag = event.x, self.strip.xview()[0]
        return "break"

    def drag_from_track(self, event):
        if self.track_drag is None:
            return
        x, start = self.track_drag
        self.scroll_strip("moveto", start + (event.x - x) / max(1, self.slider.winfo_width()))
        return "break"

    def release_track(self, _):
        if self.track_drag is not None:
            self.track_drag = None
            return "break"

    def update_scrollbar(self, first, last):
        self.slider.set(first, last)
        overflow = float(first) > 0 or float(last) < 1
        if self.show_scrollbar and overflow and not self.slider.winfo_manager():
            self.slider.pack(after=self.strip, fill="x")
        elif not overflow and self.slider.winfo_manager():
            self.track_drag = None
            self.slider.pack_forget()

    def scroll_strip(self, *args):
        self.cancel_inertia()
        self.strip.xview(*args)
        self.state[self.scroll_key] = self.strip.xview()[0]
        self.draw_strip()

    def reveal(self, index):
        self.cancel_inertia()
        self.index = index
        start = index * self.ITEM_WIDTH
        viewport = self.strip.winfo_width()
        current = self.strip.canvasx(0)
        if start < current or start + self.ITEM_WIDTH > current + viewport:
            left = start - (viewport - self.ITEM_WIDTH) / 2
            self.strip.xview_moveto(left / (len(self.entries) * self.ITEM_WIDTH))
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
            self.strip.scan_dragto(event.x, 0, gain=1)
            self.record_motion()
            self.state[self.scroll_key] = self.strip.xview()[0]
            self.draw_strip()

    def strip_release(self, event):
        if self.dragging:
            now = perf_counter()
            if self.motion and now - self.motion[-1][0] < .09:
                self.record_motion(now)
                first_time, first_position = self.motion[0]
                elapsed = now - first_time
                if elapsed > .01:
                    velocity = (self.motion[-1][1] - first_position) / elapsed
                    if abs(velocity) >= 65:
                        self.start_inertia(max(-2200, min(2200, velocity)))
            self.dragging = False
            return
        if self.rate_at(event):
            return "break"
        index = int(self.strip.canvasx(event.x) // self.ITEM_WIDTH)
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
        limit = max(0, len(self.entries) * self.ITEM_WIDTH - self.strip.winfo_width())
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
            self.strip.xview_moveto(clamped / (len(self.entries) * self.ITEM_WIDTH))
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
            if image is not None:
                self.strip.create_image(x + px(56), px(33), image=image)
            self.strip.create_text(x + px(6 if details else 56), px(73), text=label[:15], anchor="w" if details else "center", fill=foreground, font=("Segoe UI", -px(12)))
            if cover:
                self.strip.create_image(x + px(106), px(6), anchor="ne", image=self.cover_badge, tags="cover_badge")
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
        if self.strip_job is None and any(item[1] is not None for item in self.thumbs.values()):
            self.strip_job = self.strip.after(30, self.poll_strip)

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
        groups = app.catalog.groups
        self.entries = [(g.id, g, None) for g in groups]
        if kind != "组内选片":
            owned = {name for g in groups for name in g.members}
            self.entries.extend(("photo:" + n, None, n) for n in app.catalog.assets
                                if n not in owned and (app.catalog.root / n).is_file())
        if kind == "对比图":
            self.setup_comparisons()
            return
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
        RoundedAction(toolbar, text="选择照片", command=self.choose_comparison_pair).pack(side="left")
        self.comparison_strip = ttk.Frame(self.page)
        self.comparison_strip.pack(fill="x")
        self.content = ttk.Frame(self.page)
        self.content.pack(fill="both", expand=True, pady=layout_units((8, 0)))
        self.refresh_comparisons()

    def choose_comparison_pair(self):
        suffixes = " ".join("*" + suffix for suffix in sorted(FORMATS | RAW_FORMATS))
        types = [("图像文件", suffixes), ("全部文件", "*.*")]
        photo = filedialog.askopenfilename(parent=self.page, title="选择原图",
                                           initialdir=self.app.catalog.root, filetypes=types)
        if not photo:
            return
        reference = filedialog.askopenfilename(parent=self.page, title="选择动漫截图",
                                               initialdir=Path(photo).parent, filetypes=types)
        if not reference:
            return
        self.state["direct_pair"] = original_pair(Path(photo), Path(reference), Path(photo).name)
        self.state["selection"] = "direct"
        self.refresh_comparisons()

    def refresh_comparisons(self):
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
        for items in self.comparisons.values():
            for item in items:
                reference = Path(item.get("reference_source") or item["reference"])
                if reference.is_relative_to(store.images):
                    continue
                if not reference.is_file():
                    reference = Path(item["reference"])
                if reference.is_file():
                    entry = self.screenshots.setdefault("legacy:" + str(reference), (reference.name, reference, []))
                    entry[2].append(item)
        self.entries = [(key, None, str(reference)) for key, (_, reference, _) in self.screenshots.items()]
        direct = self.state.get("direct_pair")
        if direct and Path(direct["path"]).is_file() and Path(direct["reference"]).is_file():
            self.entries.append(("direct", None, direct["path"]))
        for child in self.comparison_strip.winfo_children():
            child.destroy()
        if not self.entries:
            for child in self.content.winfo_children():
                child.destroy()
            ttk.Label(self.content, text="暂无已配对的照片。选择原图和动漫截图即可制作对比图。").pack(anchor="w")
            return
        preferred = self.state.get("selection", self.app.group_id)
        self.index = next((i for i, entry in enumerate(self.entries) if entry[0] == preferred), 0)
        self.group_strip = CompactPhotoStrip(self.app, self.comparison_strip, self.group_entries(), self.index,
                                      self.select_group, self.state, "scroll")
        self.populate()

    def restore_selection(self):
        if not self.entries:
            return
        preferred = self.state.get("selection", self.app.group_id)
        index = next((i for i, entry in enumerate(self.entries) if entry[0] == preferred), self.index)
        if index != self.index:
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
            if key == "direct":
                return f"临时配对 · {Path(name).name}", Path(name), False, None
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
                    self.app.adjustment_store.save(root, pair)
                    self.app.catalog.adjustments.append(pair)
                    self.app.status.set(f"调整配对已保存 · {source}")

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
            items = [self.state["direct_pair"]] if key == "direct" else self.screenshots[key][2]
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
            self.app.status.set(f"{group.name} 的封面已更新 · {group.cover}")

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
            dialog = tk.Toplevel(parent)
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

            ttk.Scale(controls, from_=0, to=1, variable=opacity, command=draw).pack(side="left", fill="x", expand=True)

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
        picker = ttk.Frame(self.content)
        picker.pack(fill="x", pady=layout_units((0, 8)))
        footer = ttk.Frame(self.content)
        footer.pack(side="bottom", fill="x")
        dock = DockedWorkspace(self.content, self.app.workspace_docks.setdefault("对比图", {}), name="作品参数")
        dock.pack(fill="both", expand=True)
        bar = dock.controls
        index = next((i for i, item in enumerate(items) if item["path"] == state.get("version")), 0)
        def source_label(item):
            return "用原图" if item.get("original") else "用调整版"

        def version_name(item, number):
            if item.get("original"):
                return "原图"
            return item.get("version_label") or f"调整 {number}"

        entries = [lambda item=item, number=number: (
                   f"{version_name(item, number)} · {Path(item['source']).name}",
                   Path(item["path"]), False, None)
                   for number, item in enumerate(items, start=1)]
        source_mode = tk.StringVar(master=picker, value=source_label(items[index]))
        source_bar = ttk.Frame(picker)
        source_bar.pack(fill="x")
        def switch_source():
            current = items[index]["source"]
            choice = next(i for i, item in enumerate(items)
                          if item["source"] == current and source_label(item) == source_mode.get())
            version_strip.index = choice
            version_strip.reveal(choice)
            select_version(choice)
        source_choice = Choice(source_bar, source_mode, ("用调整版", "用原图"), switch_source, width=12)
        source_choice.pack(side="left", pady=layout_units((0, 4)))
        screenshot_name = ttk.Label(source_bar, style="Muted.TLabel")
        screenshot_name.pack(side="left", padx=layout_units(8))
        mode = tk.StringVar(master=bar, value=state.get("mode", "上下"))
        canvas = tk.Canvas(dock.preview, name="comparison_canvas", highlightthickness=0)

        def update_theme(_event=None):
            background, foreground = canvas_colors(canvas)
            canvas.configure(background=background)
            canvas.itemconfigure("status", fill=foreground)

        update_theme()
        canvas.bind("<<ThemeChanged>>", update_theme, add=True)
        canvas.pack(fill="both", expand=True)
        preview_zoom = tk.DoubleVar(master=footer, value=state.get("preview_zoom", 100))
        preview_info = tk.StringVar(master=footer)
        ttk.Label(footer, text="预览缩放").pack(side="left")
        zoom_slider = CanvasScale(footer, name="preview_zoom", from_=25, to=100, variable=preview_zoom, length=layout_units(110))
        zoom_slider.pack(side="left", padx=layout_units(8))
        jump_slider(zoom_slider)
        ttk.Label(footer, textvariable=preview_info, style="Muted.TLabel").pack(side="left")
        border = tk.DoubleVar(master=bar, value=state.get("border_percent", DEFAULT_BORDER_PERCENT))
        export_scale = tk.DoubleVar(master=bar, value=state.get("export_scale", 100))
        full_hd = tk.BooleanVar(master=bar, value=state.get("full_hd", False))
        gif_seconds = tk.DoubleVar(master=bar, value=state.get("gif_seconds", 3))
        color = state.get("color", "#b9dcf6")
        def current_full_hd():
            return full_hd.get() and mode.get() in BORDER_MODES

        def set_dimension(axis, pixels):
            if native_size is None or current_full_hd():
                return
            base = comparison_size(native_size, mode.get(), round(border.get(), 1), 100,
                                   original=bool(items[index].get("original")))
            value = min(base[axis], max(0, round(pixels)))
            export_scale.set(value / base[axis] * 100)

        finish_edits = []

        def number_field(parent, name, width, save, suffix="", *, live=False):
            value = tk.StringVar(master=parent)
            entry = RoundedEntry(parent, name=name, textvariable=value, width=width, justify="center")
            shown = ""
            applying = False

            def apply_input(*_):
                nonlocal applying
                if applying or entry.instate(["disabled"]) or value.get() == shown:
                    return
                try:
                    number = float(value.get().strip().removesuffix(suffix))
                except ValueError:
                    return
                if isfinite(number):
                    applying = True
                    try:
                        save(number)
                    finally:
                        applying = False

            def submit(event=None):
                apply_input()
                value.set(shown)
                if event is not None and event.type == tk.EventType.KeyPress:
                    return "break"

            def display(text, enabled=True):
                nonlocal shown
                editing = applying or (entry.focus_get() is entry and value.get() != shown)
                shown = text
                if (not enabled or not editing) and value.get() != text:
                    value.set(text)
                entry.state(["!disabled" if enabled else "disabled"])

            if live:
                value.trace_add("write", apply_input)
            finish_edits.append(submit)
            entry.bind("<Return>", submit)
            entry.bind("<FocusOut>", submit)
            entry.bind("<FocusIn>", lambda _: entry.selection_range(0, "end"))
            return entry, display

        border_options = ttk.Frame(bar, name="border_options")
        ttk.Label(border_options, text="边框").pack(side="left")
        border_slider = CanvasScale(border_options, name="border_width", from_=0, to=MAX_BORDER_PERCENT, variable=border,
                                  length=layout_units(56), takefocus=False)
        border_slider.pack(side="left", padx=layout_units(4))
        jump_slider(border_slider)
        border_entry, show_border = number_field(
            border_options, "border_percent", 6, lambda n: border.set(min(MAX_BORDER_PERCENT, max(0, n))), "%",
        )
        border_entry.pack(side="left", padx=layout_units((0, 5)))
        gif_options = ttk.Frame(bar, name="gif_options")
        ttk.Label(gif_options, text="单次循环").pack(side="left")
        gif_slider = CanvasScale(gif_options, name="gif_duration", from_=1.5, to=12, variable=gif_seconds,
                               length=layout_units(56), takefocus=False)
        gif_slider.pack(side="left", padx=layout_units(6))
        jump_slider(gif_slider)
        gif_label = ttk.Label(gif_options, width=6)
        gif_label.pack(side="left")
        export_options = ttk.Frame(bar, name="export_options")
        ttk.Label(export_options, text="缩放").pack(side="left")
        export_slider = CanvasScale(export_options, name="output_scale", from_=0, to=100,
                                  variable=export_scale, length=layout_units(56), takefocus=False)
        export_slider.pack(side="left", padx=layout_units(4))
        jump_slider(export_slider)
        scale_entry, show_scale = number_field(
            export_options, "scale_percent", 7, lambda n: export_scale.set(min(100, max(0, n))), "%",
        )
        scale_entry.pack(side="left", padx=layout_units((0, 6)))
        def toggle_full_hd():
            full_hd.set(not full_hd.get())
            draw()

        hd_button = RoundedAction(export_options, text="1080p", width=6, command=toggle_full_hd)
        hd_button.pack(side="left")
        resolution = ttk.Frame(export_options, name="output_resolution")
        resolution.pack(side="left", padx=layout_units((6, 0)))
        ttk.Label(resolution, text="分辨率").pack(side="left", padx=layout_units((0, 4)))
        output_width, show_width = number_field(resolution, "width", 6, lambda n: set_dimension(0, n), live=True)
        output_width.pack(side="left")
        ttk.Label(resolution, text="×").pack(side="left", padx=layout_units(3))
        output_height, show_height = number_field(resolution, "height", 6, lambda n: set_dimension(1, n), live=True)
        output_height.pack(side="left")

        active_picker = None
        preview_color = None

        def preview_border(selected):
            nonlocal preview_color
            preview_color = selected
            update_swatch()
            draw()

        def close_picker(selected):
            nonlocal active_picker, preview_color, color
            active_picker = preview_color = None
            if selected is not None:
                color = selected
            update_swatch()
            draw()

        def choose_color():
            nonlocal active_picker
            if active_picker is not None:
                active_picker.cancel()
                return
            active_picker = ColorPicker(self.page, swatch, color, preview_border, close_picker)

        swatch = RoundedAction(border_options, name="border_color", command=choose_color,
                            style="Icon.TButton")
        swatch.pack(side="left")
        def update_swatch():
            square = Image.new("RGBA", (22, 22), preview_color or color)
            ImageDraw.Draw(square).rectangle((0, 0, 21, 21), outline="#8893a3")
            swatch.preview = ImageTk.PhotoImage(square, master=swatch)
            swatch.configure(image=swatch.preview)
        update_swatch()
        fraction=state.get("fraction", .5)
        bounds=(0,1)
        pair=None
        fitted_pair = None
        native_size = None
        resized_pair = None
        timer=None
        frame=0
        def stop_timer():
            nonlocal timer
            if timer is not None:
                canvas.after_cancel(timer)
                timer=None
        def tick():
            nonlocal frame,timer
            timer=None
            frame=(frame+1)%GIF_FRAME_COUNT
            draw()
        def draw(_=None):
            nonlocal bounds, timer, resized_pair
            current_mode = mode.get()
            dock.set_mode(current_mode, "bottom" if current_mode == "左右" else "right")
            if active_picker is not None and current_mode not in BORDER_MODES:
                active_picker.cancel()
                return
            animated = current_mode == "循环 GIF"
            visible_options = (border_options if current_mode in BORDER_MODES
                               else gif_options if animated else None)
            for options in (border_options, gif_options):
                if options is visible_options:
                    options.grid(row=1 if dock.side == "right" else 0,
                                 column=0 if dock.side == "right" else 1, sticky="w",
                                 padx=layout_units(4), pady=layout_units(2))
                elif options.winfo_manager():
                    options.grid_remove()
            if not animated:
                stop_timer()
            percent = round(border.get(), 1)
            scale_percent = export_scale.get()
            fixed_size = current_full_hd()
            seconds = round(gif_seconds.get(), 1)
            show_border(f"{percent:g}%")
            gif_label.configure(text=f"{seconds:.1f} 秒")
            show_scale("100%" if fixed_size else f"{scale_percent:.2f}".rstrip("0").rstrip(".") + "%",
                       enabled=not fixed_size)
            export_slider.state(["disabled" if fixed_size else "!disabled"])
            hd_button.state(["!disabled" if current_mode in BORDER_MODES else "disabled",
                             "selected" if fixed_size else "!selected"])
            hd_button.configure(style="Accent.TButton" if fixed_size else "TButton")
            state.update(mode=current_mode, fraction=fraction, border_percent=percent, color=color,
                         gif_seconds=seconds, export_scale=scale_percent, full_hd=full_hd.get())
            export_button.state(["!disabled" if pair is not None and (fixed_size or scale_percent > 0) else "disabled"])
            state["preview_zoom"] = preview_zoom.get()
            preview_info.set(f"{preview_zoom.get():.0f}%")
            if pair is None:
                show_width("—", enabled=False)
                show_height("—", enabled=False)
                return
            width, height = comparison_size(native_size, current_mode, percent, scale_percent, full_hd=fixed_size,
                                            original=bool(items[index].get("original")))
            show_width(str(width), enabled=not fixed_size)
            show_height(str(height), enabled=not fixed_size)
            preview_info.set(f"{preview_zoom.get():.0f}% · 导出 {width} × {height}")
            w, h = canvas.winfo_width(), canvas.winfo_height()
            if current_mode in BORDER_MODES:
                panel_size = FULL_HD if fixed_size else native_size
                # Reserve space for the largest border so panel sizes stay fixed.
                largest = border_pixels(panel_size, MAX_BORDER_PERCENT)
                max_width, max_height = bordered_size(panel_size, current_mode, largest)
                scale = min(1, max(1, w - 3) / max_width, max(1, h - 3) / max_height)
                scale *= preview_zoom.get() / 100
                size = tuple(max(1, round(dimension * scale)) for dimension in panel_size)
                if resized_pair is None or resized_pair[:2] != (fixed_size, size):
                    panels = (fit_pair(pair, size) if fixed_size or items[index].get("original")
                              else tuple(panel.resize(size, Image.Resampling.LANCZOS) for panel in pair))
                    resized_pair = fixed_size, size, panels
                pixels = border_pixels(panel_size, percent)
                image = composition(*resized_pair[2], current_mode, border=round(pixels * scale),
                                    color=preview_color or color)
            else:
                strength = 1 - abs(frame - GIF_HALF_CYCLE_FRAMES) / GIF_HALF_CYCLE_FRAMES
                image = composition(*(fitted_pair or pair), current_mode, strength if animated else fraction)
                zoom = preview_zoom.get() / 100
                image.thumbnail((max(1, round(w * zoom)), max(1, round(h * zoom))))
            canvas.photo=ImageTk.PhotoImage(image)
            bounds=((w-image.width)/2,image.width)
            canvas.delete("all")
            canvas.create_image(w/2,h/2,image=canvas.photo)
            if mode.get() == "分割":
                edge = bounds[0] + fraction * bounds[1]
                top = (h - image.height) / 2
                canvas.create_line(edge, top, edge, top + image.height, fill="#f2f4f7", width=2)
                canvas.create_rectangle(edge-11,h/2-11,edge+11,h/2+11,fill="#263241",outline="#f2f4f7")
                canvas.create_text(edge,h/2,text="↔",fill="white")
            if animated and timer is None and canvas.winfo_ismapped():
                timer=canvas.after(gif_frame_delays(seconds)[frame], tick)
        def load(_=None):
            nonlocal pair, fitted_pair, native_size, resized_pair
            item = items[index]
            state["version"] = item["path"]
            variant = source_label(item)
            source_mode.set(variant)
            source_choice.options = tuple(dict.fromkeys(source_label(candidate) for candidate in items
                                                        if candidate["source"] == item["source"]))
            source_choice.state(["!disabled" if len(source_choice.options) > 1 else "disabled"])
            screenshot_name.configure(text=Path(item.get("reference_source") or item["reference"]).name)
            pair = fitted_pair = native_size = resized_pair = None
            draw()
            stop_timer()
            canvas.delete("all")
            canvas.create_text(8, 8, text="正在准备对比预览…", anchor="nw",
                               fill=canvas_colors(canvas)[1], tags="status")
            path = Path(item["path"])
            paths = (path, Path(item["reference"]))
            if not item.get("original"):
                paths += (path.with_name("transform.json"),)
            future = self.app.previews.request("comparison", paths, lambda: comparison_preview(item),
                                               variant=variant)
            canvas.preview_future = future
            def ready(result):
                nonlocal pair, native_size, fitted_pair
                try:
                    native_size, pair = result.result()
                    if item.get("original"):
                        factor = min(1, 800 / max(native_size))
                        size = tuple(max(1, round(length * factor)) for length in native_size)
                        fitted_pair = fit_pair(pair, size)
                except (ValueError, OSError, KeyError, RuntimeError, ImportError) as exc:
                    canvas.delete("all")
                    canvas.create_text(8, 8, text=str(exc), anchor="nw", fill=canvas_colors(canvas)[1], tags="status")
                draw()
            watch_preview(canvas, future, ready, lambda: canvas.preview_future is future)
        def drag(event):
            nonlocal fraction
            if mode.get()=="分割":
                fraction=max(0,min(1,(event.x-bounds[0])/bounds[1]))
                draw()
        def export():
            for submit in finish_edits:
                submit()
            if export_button.instate(["disabled"]):
                return
            if active_picker is not None:
                active_picker.cancel()
            dest=filedialog.askdirectory(title="选择对比作品输出目录",parent=self.page)
            if dest:
                try:
                    path = export_comparison(items[index], Path(dest), mode.get(), fraction,
                                             border_percent=state["border_percent"], color=color,
                                             gif_seconds=state["gif_seconds"], scale_percent=state["export_scale"],
                                             full_hd=current_full_hd())
                except (ValueError, OSError, KeyError, RuntimeError, ImportError) as exc:
                    messagebox.showerror("导出失败",str(exc),parent=self.page)
                else:self.app.status.set(f"已导出 · {path}")
        export_button = RoundedAction(footer, text="导出作品", command=export, style="Primary.TButton")
        export_button.pack(side="right", padx=layout_units((14, 0)))

        def resize_sliders(_):
            # Keep the controls compact at the minimum window width.
            px = layout_pixels(bar)
            length = px(62) if dock.side == "right" else min(
                px(116), px(56) + max(0, bar.winfo_width() - px(780)) // 3,
            )
            for slider in (border_slider, gif_slider, export_slider):
                slider.configure(length=length)

        bar.bind("<Configure>", resize_sliders)
        bar.bind("<<LayoutDpiChanged>>", resize_sliders)
        canvas.bind("<Configure>",draw)
        canvas.bind("<Map>", draw, add=True)

        def pause(_event):
            stop_timer()
            if active_picker is not None:
                active_picker.cancel()

        canvas.bind("<Unmap>", pause, add=True)
        canvas.bind("<Destroy>", lambda _: stop_timer())
        canvas.bind("<Button-1>",drag)
        canvas.bind("<B1-Motion>",drag)
        def select_version(selected):
            nonlocal index
            index = selected
            load()
        version_strip = CompactPhotoStrip(self.app, picker, entries, index, select_version, state, "version_scroll")
        layout_choice = Choice(bar, mode, ("上下", "左右", "分割", "循环 GIF"), draw, width=7)
        layout_choice.grid(row=0, column=0, sticky="w", pady=layout_units(4))

        def reflow(side):
            vertical = side == "right"
            export_options.grid(row=2 if vertical else 0, column=0 if vertical else 2, sticky="w",
                                padx=layout_units(4), pady=layout_units(4))
            resolution.pack_forget()
            if vertical:
                resolution.pack(side="bottom", anchor="w", padx=layout_units(6), pady=layout_units((4, 0)),
                                before=export_options.pack_slaves()[0])
            else:
                resolution.pack(side="left", padx=layout_units(6))
            resize_sliders(None)

        dock.reflow = reflow
        preview_zoom.trace_add("write", lambda *_: draw())
        border.trace_add("write", lambda *_: draw())
        export_scale.trace_add("write", lambda *_: draw())
        gif_seconds.trace_add("write", lambda *_: draw())
        draw()
        load()
