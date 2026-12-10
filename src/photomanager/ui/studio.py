"""Group selection, registration and comparison publishing."""
import json
from collections import OrderedDict, deque
from math import exp, isfinite
from time import perf_counter
from datetime import datetime
from pathlib import Path
import tkinter as tk
from tkinter import filedialog, messagebox, ttk

from PIL import Image, ImageDraw, ImageOps, ImageTk
from photomanager.ui.controls import Choice
from .badges import cover_photo
from .color_picker import ColorPicker
from .dpi import layout_font, layout_pixels, layout_units
from photomanager.registration.interaction import jump_slider

RATINGS = ("未评分", "考虑删除", "勉强保留", "正常保留", "有设计感", "精选")
THEMES = {
    "石墨编辑": ("#202124", "#2e3034", "#54565c", "#f4f4f5", "#bdc0c6", "#81b6ff", "#32557b"),
    "影院暗室": ("#101315", "#202728", "#435151", "#edf6f1", "#a8bcb3", "#7ad7ab", "#275744"),
    "浅色工作室": ("#f2f3f6", "#ffffff", "#c6ccd5", "#1c2531", "#526171", "#146ac3", "#d6e8fe"),
}

def small_image(path, size):
    with Image.open(path) as image:
        image.draft("RGB", size)
        image = ImageOps.exif_transpose(image).convert("RGB")
        image.thumbnail(size, Image.Resampling.LANCZOS)
        return image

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
        limit = {"strip": 180, "candidate": 24, "comparison": 12}[kind]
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


def comparison_preview(item):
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


def comparison_size(native_size, mode, border_percent, scale_percent, *, full_hd=False):
    if mode == "循环 GIF":
        base = limit_width(native_size, GIF_MAX_WIDTH)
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
    ref, photo = pair_images(item, GIF_MAX_WIDTH if mode == "循环 GIF" else None)
    if full_hd:
        ref, photo = (ImageOps.pad(panel, FULL_HD, Image.Resampling.LANCZOS, color="#17191c")
                      for panel in (ref, photo))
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

    def __init__(self, app, parent, entries, index, choose, state, scroll_key, *, show_scrollbar=True):
        self.app, self.page, self.entries = app, parent, entries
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
        self.slider = ttk.Scrollbar(parent, orient="horizontal", style="Strip.Horizontal.TScrollbar",
                                    command=self.scroll_strip, takefocus=False)
        self.slider.bind("<ButtonPress-1>", self.jump_to_track)
        self.slider.bind("<B1-Motion>", self.drag_from_track)
        self.slider.bind("<ButtonRelease-1>", self.release_track)
        self.strip.configure(scrollregion=(0, 0, len(entries)*self.ITEM_WIDTH, self.HEIGHT),
                             xscrollcommand=self.update_scrollbar)
        self.strip.bind("<Configure>", lambda _: self.draw_strip())
        self.strip.bind("<Map>", lambda _: self.draw_strip())
        self.strip.bind("<<RefreshPhotoStrip>>", lambda _: self.draw_strip())
        self.strip.bind("<<LayoutDpiChanged>>", lambda _: self.draw_strip())
        self.strip.bind("<Destroy>", self.cancel_strip)
        self.strip.bind("<Unmap>", lambda _: self.cancel_inertia())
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
        index = int(self.strip.canvasx(event.x) // self.ITEM_WIDTH)
        if not self.dragging and not self.app.busy and 0 <= index < len(self.entries):
            self.index = index
            self.choose(index)
            self.draw_strip()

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
        px = layout_pixels(self.page)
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
            label, path, cover, rating = self.entries[index]()
            x = index*self.ITEM_WIDTH
            self.strip.create_rectangle(x + px(2), px(2), x + px(110), self.HEIGHT - px(3),
                                        fill=style.lookup("TButton", "background"),
                                        outline=style.lookup("Accent.TButton", "background"),
                                        width=px(3 if index == self.index else 1))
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
            self.strip.create_text(x + px(56), px(73), text=label[:15], fill=foreground)
            if cover:
                self.strip.create_image(x + px(106), px(6), anchor="ne", image=self.cover_badge, tags="cover_badge")
            if rating is not None and self.app.show_ratings:
                for star in range(5):
                    filled = star < rating
                    self.strip.create_text(x + px(22 + 17 * star), px(91), text="★" if filled else "☆",
                                           fill="#d99225" if filled else foreground,
                                           font=layout_font(self.strip, "Segoe UI Symbol", 10))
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

    def order_entries(self):
        root = self.app.catalog.root
        def describe(entry):
            _, group, name = entry
            return (group.name, root / group.cover, "group") if group else (Path(name).name, root / name, "photo")
        self.entries = self.app.sort_items(self.entries, describe, selection=self.sort.get())

    def group_entries(self):
        root = self.app.catalog.root
        def item(group, name):
            if group:
                return group.name, root / group.cover, False, None
            return Path(name).name, root / name, False, self.app.catalog.ratings.get(name, 0)
        return [lambda g=g, n=n: item(g, n) for _, g, n in self.entries]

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
        entries = [lambda name=name: (Path(name).name, root / name, bool(group and name == group.cover),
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
                    source = str(photo.relative_to(root))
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
                                   saved_output=Path(latest["path"]) if latest else None)
            if len(members) > 1:
                strip_holder = ttk.Frame(self.content)
                strip_holder.pack(fill="x", before=holder)
                ttk.Label(strip_holder, text="用于调整的实拍").pack(anchor="w", padx=layout_units(12))
                self.photo_strip(strip_holder, members, candidate, open_photo, entry_state, "photo_scroll", group)
            open_photo(candidate)
        else:
            self.publish(members, self.state.setdefault(key, {}))

    def selection(self, g):
        parent = self.content
        for column in range(2):
            parent.columnconfigure(column, weight=1, uniform="candidate")
        parent.rowconfigure(1, weight=1)
        state = self.state.setdefault(g.id, {})

        def view_original(index):
            root = self.app.catalog.root
            photos = tuple(self.app.photo_tile(root / name, cover=name == g.cover) for name in g.members)
            self.app.show_photo_viewer(photos, g.members.index(state[index]), page=self.page)

        gesture = "<Button-1>" if self.app.click_mode == "单击" else "<Double-Button-1>"
        for col in range(2):
            default = g.cover if not col else next((n for n in g.members if n != g.cover), g.cover)
            stored = state.get(col)
            selected = stored if stored in g.members else default
            state[col] = selected
            picker = ttk.Frame(parent)
            picker.grid(row=0, column=col, sticky="ew", padx=layout_units(6))
            canvas = tk.Canvas(parent, background="#17191c", highlightthickness=0, width=100, height=120)
            canvas.grid(row=1, column=col, sticky="nsew", padx=layout_units(6),pady=layout_units(8))
            def redraw(_, canvas=canvas, index=col):
                name = state[index]
                def paint(future):
                    width, height = max(1, canvas.winfo_width()), max(1, canvas.winfo_height())
                    canvas.delete("all")
                    try:
                        image = future.result().copy()
                        image.thumbnail((width, height), Image.Resampling.LANCZOS)
                        canvas.photo = ImageTk.PhotoImage(image, master=canvas)
                        canvas.create_image(width/2, height/2, image=canvas.photo)
                    except (ValueError, OSError) as exc:
                        canvas.create_text(8, 8, text=str(exc), anchor="nw", fill="white")
                if getattr(canvas, "preview_name", None) == name:
                    if canvas.preview_future.done():
                        paint(canvas.preview_future)
                    return
                path = self.app.catalog.root / name
                future = self.app.previews.request("candidate", (path,), lambda: small_image(path, (1280, 960)))
                canvas.preview_name, canvas.preview_future = name, future
                canvas.delete("all")
                canvas.create_text(8, 8, text="正在加载预览…", anchor="nw", fill="white")
                watch_preview(canvas, future, paint, lambda: canvas.preview_future is future)
            def select(name, index=col, update=redraw):
                state[index] = name
                update(None)
            self.photo_strip(picker, g.members, selected, select, state, f"photo_scroll_{col}", g)
            canvas.bind("<Configure>", redraw)
            canvas.bind(gesture, lambda _, index=col: view_original(index))
            def choose(index=col):
                self.app.set_cover(g, state[index])
                self.app.redraw_studio_strips(self.page)
                self.app.status.set(f"{g.name} 的封面已更新 · {g.cover}")
            actions = ttk.Frame(parent)
            actions.grid(row=2, column=col, pady=layout_units(4))
            ttk.Button(actions, text="查看原图",
                       command=lambda index=col: view_original(index)).pack(side="left", padx=layout_units((0, 8)))
            ttk.Button(actions, text="选为本组封面", command=choose).pack(side="left")

    def publish(self, members, state):
        items=[item for item in reversed(self.app.catalog.adjustments) if item["source"] in members]
        if not items:
            ttk.Label(self.content,text="请先在调整页保存一张调整版。").pack(anchor="w")
            return
        bar=ttk.Frame(self.content)
        bar.pack(fill="x")
        picker = ttk.Frame(self.content)
        picker.pack(fill="x", before=bar, pady=layout_units((0, 12)))
        index = next((i for i, item in enumerate(items) if item["path"] == state.get("version")), 0)
        entries = [lambda item=item, number=number: (
                   f"{number} · {Path(item['source']).name}", Path(item["path"]), False,
                   self.app.catalog.ratings.get(item["source"], 0))
                   for number, item in enumerate(items, start=1)]
        mode = tk.StringVar(master=bar, value=state.get("mode", "上下"))
        canvas=tk.Canvas(self.content,background="#17191c",highlightthickness=0)
        canvas.pack(fill="both",expand=True,pady=layout_units(8))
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
            base = comparison_size(native_size, mode.get(), round(border.get(), 1), 100)
            value = min(base[axis], max(0, round(pixels)))
            export_scale.set(value / base[axis] * 100)

        finish_edits = []

        def number_field(parent, name, width, save, suffix="", *, live=False):
            value = tk.StringVar(master=parent)
            entry = ttk.Entry(parent, name=name, textvariable=value, width=width, justify="center")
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
        border_slider = ttk.Scale(border_options, name="border_width", from_=0, to=MAX_BORDER_PERCENT, variable=border,
                                  length=layout_units(56), takefocus=False)
        border_slider.pack(side="left", padx=layout_units(4))
        jump_slider(border_slider)
        border_entry, show_border = number_field(
            border_options, "border_percent", 6, lambda n: border.set(min(MAX_BORDER_PERCENT, max(0, n))), "%",
        )
        border_entry.pack(side="left", padx=layout_units((0, 5)))
        gif_options = ttk.Frame(bar, name="gif_options")
        ttk.Label(gif_options, text="单次循环").pack(side="left")
        gif_slider = ttk.Scale(gif_options, name="gif_duration", from_=1.5, to=12, variable=gif_seconds,
                               length=layout_units(56), takefocus=False)
        gif_slider.pack(side="left", padx=layout_units(6))
        jump_slider(gif_slider)
        gif_label = ttk.Label(gif_options, width=6)
        gif_label.pack(side="left")
        export_options = ttk.Frame(bar, name="export_options")
        export_options.pack(side="left", padx=layout_units((2, 0)))
        ttk.Label(export_options, text="缩放").pack(side="left")
        export_slider = ttk.Scale(export_options, name="output_scale", from_=0, to=100,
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

        hd_button = ttk.Button(export_options, text="1080p", width=6, command=toggle_full_hd)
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

        swatch = ttk.Button(border_options, name="border_color", command=choose_color,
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
            if active_picker is not None and current_mode not in BORDER_MODES:
                active_picker.cancel()
                return
            animated = current_mode == "循环 GIF"
            visible_options = (border_options if current_mode in BORDER_MODES
                               else gif_options if animated else None)
            for options in (border_options, gif_options):
                if options is visible_options and not options.winfo_manager():
                    options.pack(side="left", before=export_options, padx=layout_units((4, 8)))
                elif options is not visible_options and options.winfo_manager():
                    options.pack_forget()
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
            if pair is None:
                show_width("—", enabled=False)
                show_height("—", enabled=False)
                return
            width, height = comparison_size(native_size, current_mode, percent, scale_percent, full_hd=fixed_size)
            show_width(str(width), enabled=not fixed_size)
            show_height(str(height), enabled=not fixed_size)
            w, h = canvas.winfo_width(), canvas.winfo_height()
            if current_mode in BORDER_MODES:
                panel_size = FULL_HD if fixed_size else native_size
                # Reserve space for the largest border so panel sizes stay fixed.
                largest = border_pixels(panel_size, MAX_BORDER_PERCENT)
                max_width, max_height = bordered_size(panel_size, current_mode, largest)
                scale = min(1, max(1, w - 3) / max_width, max(1, h - 3) / max_height)
                size = tuple(max(1, round(dimension * scale)) for dimension in panel_size)
                if resized_pair is None or resized_pair[:2] != (fixed_size, size):
                    panels = tuple(
                        ImageOps.pad(panel, size, Image.Resampling.LANCZOS, color="#17191c") if fixed_size
                        else panel.resize(size, Image.Resampling.LANCZOS)
                        for panel in pair
                    )
                    resized_pair = fixed_size, size, panels
                pixels = border_pixels(panel_size, percent)
                image = composition(*resized_pair[2], current_mode, border=round(pixels * scale),
                                    color=preview_color or color)
            else:
                strength = 1 - abs(frame - GIF_HALF_CYCLE_FRAMES) / GIF_HALF_CYCLE_FRAMES
                image = composition(*pair, current_mode, strength if animated else fraction)
                image.thumbnail((max(1, w), max(1, h)))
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
            if animated and timer is None:
                timer=canvas.after(gif_frame_delays(seconds)[frame], tick)
        def load(_=None):
            nonlocal pair, resized_pair
            item = items[index]
            state["version"] = item["path"]
            pair = resized_pair = None
            draw()
            stop_timer()
            canvas.delete("all")
            canvas.create_text(8, 8, text="正在准备对比预览…", anchor="nw", fill="white")
            path = Path(item["path"])
            future = self.app.previews.request("comparison", (path, Path(item["reference"]), path.with_name("transform.json")),
                                               lambda: comparison_preview(item))
            canvas.preview_future = future
            def ready(result):
                nonlocal pair, native_size
                try:
                    native_size, pair = result.result()
                except (ValueError, OSError, KeyError, RuntimeError, ImportError) as exc:
                    canvas.delete("all")
                    canvas.create_text(8, 8, text=str(exc), anchor="nw", fill="white")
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
                except (ValueError,OSError,KeyError) as exc:
                    messagebox.showerror("导出失败",str(exc),parent=self.page)
                else:self.app.status.set(f"已导出 · {path}")
        export_button = ttk.Button(bar, text="导出作品", command=export, style="Accent.TButton")
        export_button.pack(side="right", before=export_options, padx=layout_units((18, 0)))

        def resize_sliders(_):
            # Keep the controls compact at the minimum window width.
            px = layout_pixels(bar)
            length = min(px(116), px(56) + max(0, bar.winfo_width() - px(840)) // 3)
            for slider in (border_slider, gif_slider, export_slider):
                slider.configure(length=length)

        bar.bind("<Configure>", resize_sliders)
        bar.bind("<<LayoutDpiChanged>>", resize_sliders)
        canvas.bind("<Configure>",draw)
        canvas.bind("<Destroy>",lambda _:stop_timer())
        canvas.bind("<Button-1>",drag)
        canvas.bind("<B1-Motion>",drag)
        def select_version(selected):
            nonlocal index
            index = selected
            load()
        PhotoStrip(self.app, picker, entries, index, select_version, state, "version_scroll")
        Choice(bar, mode, ("上下", "左右", "分割", "循环 GIF"), draw, width=7).pack(
            side="left", before=export_options, padx=layout_units((0, 6)),
        )
        border.trace_add("write", lambda *_: draw())
        export_scale.trace_add("write", lambda *_: draw())
        gif_seconds.trace_add("write", lambda *_: draw())
        draw()
        load()
