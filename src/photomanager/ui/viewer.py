"""Full-resolution photo viewing and navigation through a gallery selection."""
import os
import tkinter as tk
from tkinter import ttk
from tkinter.font import Font
from time import perf_counter

from PIL import Image, ImageDraw, ImageOps, ImageTk

from photomanager.vision.metadata import shooting_details
from .badges import cover_photo
from .dpi import layout_font, layout_pixels, layout_units, window_size
from .studio import PhotoStrip
from .viewer_keys import ViewerNumberKeys

PAN_PREVIEW = "流畅预览"
PAN_DETAIL = "高清图块"


def drag_preview(image):
    if max(image.size) <= 1920:
        return image
    ratio = 1920 / max(image.size)
    size = tuple(max(1, round(side * ratio)) for side in image.size)
    return image.resize(size, Image.Resampling.BILINEAR, reducing_gap=2)


def render_tile(image, scale, viewport, offset, margin, source=None):
    width, height = viewport
    image_width, image_height = image.size
    left = (width - image_width * scale) / 2 + offset[0]
    top = (height - image_height * scale) / 2 + offset[1]
    if scale == 1:
        left, top = round(left), round(top)
    bounds = (round(left), round(top), round(left + image_width * scale),
              round(top + image_height * scale))
    x0, y0 = max(-margin, bounds[0]), max(-margin, bounds[1])
    x1, y1 = min(width + margin, bounds[2]), min(height + margin, bounds[3])
    bitmap = None
    if x1 > x0 and y1 > y0:
        source = image if source is None else source
        if scale == 1 and source is image:
            bitmap = image.crop((x0 - left, y0 - top, x1 - left, y1 - top))
        else:
            factor_x = source.width / (image_width * scale)
            factor_y = source.height / (image_height * scale)
            box = (max(0, (x0 - left) * factor_x), max(0, (y0 - top) * factor_y),
                   min(source.width, (x1 - left) * factor_x), min(source.height, (y1 - top) * factor_y))
            bitmap = source.resize((x1 - x0, y1 - y0), Image.Resampling.BILINEAR,
                                   box=box, reducing_gap=2)
    return bitmap, (*offset, x0, y0, x1, y1, *bounds), (left, top)


def covered_shift(frame, offset, viewport):
    offset_x, offset_y, x0, y0, x1, y1, left, top, right, bottom = frame
    dx, dy = round(offset[0] - offset_x), round(offset[1] - offset_y)
    width, height = viewport
    if ((x0 <= left or x0 + dx <= 0) and (y0 <= top or y0 + dy <= 0)
            and (x1 >= right or x1 + dx >= width) and (y1 >= bottom or y1 + dy >= height)):
        return dx, dy
    return None


def full_photo(path):
    with Image.open(path) as photo:
        try:
            details, focus = shooting_details(photo)
        except (OSError, ValueError, TypeError, OverflowError, ZeroDivisionError):
            details, focus = [], None
        return ImageOps.exif_transpose(photo).convert("RGB"), details, focus


class PhotoViewer:
    def __init__(self, app, photos, index, *, parent=None, close=None, on_select=None, on_rating=None):
        self.app, self.photos = app, photos
        self.index = None
        self.on_select = on_select
        self.on_rating = on_rating
        if parent is None:
            self.window = tk.Toplevel(app.root)
            width, height = window_size(self.window, 1100, 740)
            self.window.geometry(f"{width}x{height}")
        else:
            self.window = ttk.Frame(parent)
        self.px = layout_pixels(self.window)
        self.close_view = close or self.window.destroy
        self.image = self.display = None
        self.details, self.focus = [], None
        self.show_info = tk.BooleanVar(master=self.window, value=app.show_photo_info)
        self.info_font = Font(root=self.window, family="Segoe UI",
                              size=layout_font(self.window, "Segoe UI", 10)[1])
        self.show_focus = tk.BooleanVar(master=self.window, value=app.show_focus_point)
        self.actual = False
        self.zoom = None
        self.offset = (0, 0)
        self.drag = self.spring_task = None
        self.pan_task = self.pan_frame = None
        self.pan_future = self.pan_preview = None
        self.pan_upload = self.pan_upload_task = self.pan_ready = None
        self.click_start = None
        self.preview_future = self.full_future = None
        self.preview_task = self.load_task = self.ready_task = None
        self.full_requested = self.full_loaded = self.scrubbing = False
        self.fade_task = None
        self.opacity = 0
        self.floating_strip = app.float_photo_strip
        self.show_filmstrip = tk.BooleanVar(master=self.window, value=True)
        self.arrow_images = {}
        self.hover_side = 0

        bar = ttk.Frame(self.window, padding=layout_units(8))
        bar.pack(fill="x")
        if parent is not None and on_select is None:
            ttk.Button(bar, text="← 返回照片", command=self.close_view).pack(side="left", padx=layout_units((0, 10)))
        self.name = ttk.Label(bar, width=24 if on_select is None else 14)
        if parent is not None:
            self.name.pack(side="left", padx=layout_units((0, 10)))
        for title, mode in (("适应窗口", False), ("100% 像素", True)):
            ttk.Button(bar, text=title, command=lambda value=mode: self.mode(value)).pack(side="left", padx=layout_units(4))
        self.annotations = ttk.Frame(bar, padding=layout_units((8, 0)))
        self.cover_label = ttk.Label(self.annotations, text="封面", compound="left")
        self.cover_badge = None
        self.rating_stars = ttk.Frame(self.annotations)
        self.stars = []
        for score in range(1, 6):
            star = ttk.Label(self.rating_stars, cursor="hand2")
            star.pack(side="left")
            star.bind("<Button-1>", lambda _, score=score: self.rate_photo(score))
            star.bind("<Button-3>", lambda _: self.rate_photo(0))
            self.stars.append(star)
        options = bar
        if on_select is not None:
            options = ttk.Frame(self.window, padding=layout_units((8, 0, 8, 5)))
            options.pack(fill="x")
        ttk.Checkbutton(options, text="拍摄信息", variable=self.show_info, command=self.draw).pack(side="right", padx=layout_units(4))
        self.focus_check = ttk.Checkbutton(options, text="显示对焦点", variable=self.show_focus, command=self.draw)
        self.focus_check.pack(side="right", padx=layout_units(4))
        self.strip_toggle = ttk.Checkbutton(options, text="显示横条", variable=self.show_filmstrip,
                                            command=self.toggle_filmstrip)
        self.strip_toggle.pack(side="right", padx=layout_units(4))
        self.label = ttk.Label(options, style="Muted.TLabel")
        self.label.pack(side="left", padx=layout_units(12))
        self.canvas = tk.Canvas(self.window, background="#090c12", highlightthickness=0)
        self.canvas.pack(fill="both", expand=True)
        self.canvas.bind("<Configure>", self.resize_view)
        self.canvas.bind("<Map>", lambda _: self.canvas.after_idle(self.focus_canvas))
        self.canvas.bind("<MouseWheel>", self.zoom_at_pointer)
        for event in ("<Enter>", "<Motion>"):
            self.canvas.bind(event, self.update_arrow_hover)
        self.canvas.bind("<Leave>", lambda _: self.set_arrow_hover(0))
        for button in (1, 3):
            self.canvas.bind(f"<ButtonPress-{button}>", self.begin_pan)
            self.canvas.bind(f"<B{button}-Motion>", self.pan)
            self.canvas.bind(f"<ButtonRelease-{button}>", self.end_pan)

        self.overlay = ttk.Frame(self.canvas if self.floating_strip else self.window, padding=layout_units((0, 5)))
        if not self.floating_strip:
            self.overlay.pack(before=self.canvas, side="bottom", fill="x")
        self.filmstrip = PhotoStrip(app, self.overlay, self.filmstrip_entries(), index, self.select_photo, {},
                                    "viewer_scroll", show_scrollbar=False)
        self.filmstrip.strip.bind("<Configure>", lambda _: self.filmstrip.reveal(self.index), add=True)
        footer = ttk.Frame(self.overlay)
        footer.pack(fill="x", padx=layout_units(8), pady=layout_units((4, 0)))
        self.position_text = tk.StringVar(master=footer)
        self.position = ttk.Entry(footer, width=12, textvariable=self.position_text, justify="center")
        self.position.pack(side="right", padx=layout_units((10, 0)))
        self.position.bind("<FocusIn>", lambda _: self.position.selection_range(0, "end"))
        self.position.bind("<Return>", self.submit_position)
        self.position.bind("<FocusOut>", self.submit_position)
        self.slider_index = tk.DoubleVar(master=footer)
        self.slider = ttk.Scale(footer, from_=0, to=max(1, len(photos) - 1),
                                variable=self.slider_index, takefocus=False)
        self.slider.pack(side="left", fill="x", expand=True)
        self.slider.bind("<ButtonPress-1>", self.slider_press)
        self.slider.bind("<B1-Motion>", self.slider_drag)
        self.slider.bind("<ButtonRelease-1>", self.slider_release)
        self.slider.state(["!disabled" if len(photos) > 1 else "disabled"])

        self.attach_window_bindings(self.window)
        self.window.bind("<Left>", lambda event: self.navigate_key(event, -1))
        self.window.bind("<Right>", lambda event: self.navigate_key(event, 1))
        self.window.bind("<KeyPress>", self.rate_key, add=True)
        if on_select is None:
            self.window.bind("<Escape>", lambda _: self.close_view() or "break")
        self.window.bind("<Motion>", lambda _: self.reveal_navigation())
        self.window.bind("<Enter>", lambda _: self.reveal_navigation())
        self.window.bind("<<LayoutDpiChanged>>", self.update_display_scale, add=True)
        self.window.bind("<Destroy>", self.cancel_load, add=True)
        self.select_photo(index)
        self.number_keys = ViewerNumberKeys(self.window, self.position)
        self.window.bind("<FocusIn>", self.number_key_focus, add=True)
        self.window.bind("<FocusOut>", lambda _: setattr(self.number_keys, "focused", False), add=True)
        self.number_task = self.window.after(25, self.collect_number_keys) if self.number_keys.handle else None

    def update_annotations(self):
        tile = self.photos[self.index]
        if tile.cover:
            self.cover_badge = cover_photo(self.window, self.px(22), self.app.cover_style)
            self.cover_label.configure(image=self.cover_badge)
            self.cover_label.pack(side="left", padx=layout_units((0, 8)))
        else:
            self.cover_label.pack_forget()
        if tile.rating is not None:
            for score, star in enumerate(self.stars, 1):
                filled = score <= tile.rating
                star.configure(text="★" if filled else "☆", foreground="#dca12a" if filled else "")
            self.rating_stars.pack(side="left")
        else:
            self.rating_stars.pack_forget()
        if tile.cover or tile.rating is not None:
            self.annotations.pack(side="left")
        else:
            self.annotations.pack_forget()

    def focus_canvas(self):
        if self.canvas.winfo_exists() and self.canvas.winfo_ismapped():
            self.canvas.focus_set()

    def rate_key(self, event):
        # Windows Tk uses Mod1 (0x0008) for Num Lock, not Alt.
        modifiers = 0x20004 if os.name == "nt" else 0x000C
        if isinstance(event.widget, (tk.Entry, ttk.Entry)) or event.state & modifiers:
            return
        digit = event.keysym.removeprefix("KP_")
        if digit not in ("0", "1", "2", "3", "4", "5"):
            digit = event.char
        if digit in ("0", "1", "2", "3", "4", "5"):
            return self.rate_photo(int(digit))

    def number_key_focus(self, event):
        self.number_keys.focused = not isinstance(event.widget, (tk.Entry, ttk.Entry))

    def collect_number_keys(self):
        pending = self.number_keys.pending
        while pending:
            self.rate_photo(pending.popleft())
        self.number_task = self.window.after(25, self.collect_number_keys)

    def rate_photo(self, score):
        tile = self.photos[self.index]
        if self.app.rate_viewer_photo(tile, score):
            if self.on_rating is not None:
                self.on_rating()
            else:
                self.photos = self.app.viewer_metadata(self.photos)
                self.update_annotations()
                self.filmstrip.strip.event_generate("<<RefreshPhotoStrip>>")
            self.canvas.focus_set()
        return "break"

    def filmstrip_entries(self):
        def entry(index):
            tile = self.photos[index]
            return tile.caption, tile.path, tile.cover, tile.rating
        return [lambda index=index: entry(index) for index in range(len(self.photos))]

    def attach_window_bindings(self, widget):
        # An inline viewer needs its own binding tag, scoped to its children.
        tag = str(self.window)
        if widget is not self.window:
            tags = tuple(item for item in widget.bindtags() if item != tag)
            widget.bindtags((tags[0], tag, *tags[1:]))
        for child in widget.winfo_children():
            self.attach_window_bindings(child)

    def cancel_timer(self, field):
        job = getattr(self, field)
        if job is not None:
            self.window.after_cancel(job)
            setattr(self, field, None)

    def cancel_load(self, event):
        if event.widget is not self.window:
            return
        self.cancel_timer("number_task")
        self.number_keys.close()
        self.clear_pan_jobs()
        for field in ("preview_task", "load_task", "ready_task", "fade_task", "spring_task", "pan_task"):
            self.cancel_timer(field)
        for job in (self.preview_future, self.full_future):
            if job is not None:
                job[1].cancel()

    def select_photo(self, index):
        if not 0 <= index < len(self.photos):
            return
        self.reveal_navigation()
        if index == self.index:
            return
        self.index = index
        if self.on_select is not None:
            self.on_select(index)
        tile = self.photos[index]
        self.cancel_spring()
        self.drag = self.click_start = None
        self.zoom, self.offset = None, (0, 0)
        self.image = self.display = self.info_display = None
        self.details, self.focus = [], None
        self.cancel_timer("pan_task")
        self.pan_frame = None
        self.clear_pan_jobs()
        self.canvas.delete("picture")
        self.full_requested = self.full_loaded = False
        self.cancel_timer("preview_task")
        self.cancel_timer("load_task")
        if self.preview_future is not None:
            self.preview_future[1].cancel()
            self.preview_future = None
        if self.full_future is not None and self.full_future[0] != index:
            if self.full_future[1].cancel():
                self.full_future = None
        self.focus_check.configure(text="显示对焦点")
        self.focus_check.state(["disabled"])
        self.name.configure(text=tile.caption)
        self.update_annotations()
        if isinstance(self.window, tk.Toplevel):
            self.window.title(tile.caption)
        self.label.configure(text="正在切换照片" if self.scrubbing else "正在打开原图")
        self.update_position()
        self.slider_index.set(index)
        if self.show_filmstrip.get():
            self.filmstrip.reveal(index)
        else:
            self.filmstrip.index = index
        self.paint_arrows()
        self.canvas.focus_set()
        cached = self.app.gallery.cache.get(tile.path)
        if cached is not None:
            self.image = cached
            self.draw()
        else:
            self.preview_task = self.window.after(40, self.load_preview)
        if not self.scrubbing:
            self.load_task = self.window.after(140, self.request_full)

    def load_preview(self):
        self.preview_task = None
        if self.full_loaded:
            return
        path = self.photos[self.index].path
        task = self.app.preview_pool.submit(self.app.thumbnails.peek, path)
        self.preview_future = self.index, task
        self.schedule_ready()

    def request_full(self):
        self.load_task = None
        self.full_requested = not self.full_loaded and not self.scrubbing
        self.schedule_ready()

    def schedule_ready(self):
        if self.ready_task is None:
            self.ready_task = self.window.after(30, self.ready)

    def ready(self):
        self.ready_task = None
        if self.preview_future is not None:
            index, task = self.preview_future
            if task.done():
                self.preview_future = None
                if index == self.index and not self.full_loaded and not task.cancelled():
                    self.image = task.result()
                    self.draw()
        if self.full_future is not None:
            index, task = self.full_future
            if task.done():
                self.full_future = None
                if index == self.index and not self.scrubbing and not task.cancelled():
                    self.full_requested = False
                    try:
                        self.image, self.details, self.focus = task.result()
                    except (OSError, ValueError) as error:
                        self.label.configure(text=f"无法读取原图  {error}")
                    else:
                        self.full_loaded = True
                        self.prepare_pan_preview()
                        self.focus_check.state(["!disabled"] if self.focus is not None else ["disabled"])
                        if self.focus is None:
                            self.focus_check.configure(text="无可显示的对焦点")
                        self.draw()
        if self.full_future is None and self.full_requested and not self.scrubbing:
            self.full_requested = False
            self.full_future = self.index, self.app.pool.submit(full_photo, self.photos[self.index].path)
        if self.preview_future is not None or self.full_future is not None:
            self.schedule_ready()

    def slider_press(self, event):
        if len(self.photos) > 1:
            self.scrubbing = True
            self.full_requested = False
            self.cancel_timer("load_task")
            self.filmstrip.load_thumbnails = False
            self.slider_drag(event)
        return "break"

    def slider_drag(self, event):
        if self.scrubbing:
            self.select_photo(round(self.slider.get(event.x, event.y)))
        return "break"

    def slider_release(self, event):
        if self.scrubbing:
            self.slider_drag(event)
            self.scrubbing = False
            self.filmstrip.load_thumbnails = self.show_filmstrip.get()
            if self.filmstrip.load_thumbnails:
                self.filmstrip.draw_strip()
            self.reveal_navigation()
            self.request_full()
        return "break"

    def toggle_filmstrip(self):
        visible = self.show_filmstrip.get()
        self.filmstrip.load_thumbnails = visible and not self.scrubbing
        if visible:
            if not self.floating_strip:
                self.overlay.pack(before=self.canvas, side="bottom", fill="x")
            self.filmstrip.reveal(self.index)
        elif self.floating_strip:
            self.overlay.place_forget()
        else:
            self.overlay.pack_forget()
        self.reveal_navigation()
        if self.floating_strip:
            self.draw()

    def update_position(self):
        self.position_text.set(f"{self.index + 1} / {len(self.photos)}")

    def submit_position(self, event):
        try:
            number = int(self.position_text.get().split("/", 1)[0])
        except ValueError:
            pass
        else:
            self.select_photo(min(len(self.photos), max(1, number)) - 1)
        self.update_position()
        if event.type == tk.EventType.KeyPress:
            self.canvas.focus_set()
            return "break"

    def navigate_key(self, event, step):
        if event.widget is not self.position:
            return self.navigate(step)

    def navigate(self, step):
        if not self.scrubbing:
            self.select_photo(self.index + step)
        self.reveal_navigation()
        return "break"

    def reveal_navigation(self):
        self.cancel_timer("fade_task")
        refresh = self.opacity != 5
        self.opacity = 5
        if self.floating_strip and self.show_filmstrip.get():
            if not self.overlay.winfo_manager():
                self.overlay.place(rely=1, relwidth=1, anchor="sw")
                self.draw()
            elif refresh:
                self.overlay.place_configure(y=0)
        if refresh:
            self.paint_arrows()
        self.fade_task = self.window.after(1800, self.fade_navigation)

    def fade_navigation(self):
        self.fade_task = None
        if (self.scrubbing or self.drag or self.click_start or self.position.focus_get() is self.position
                or getattr(self.filmstrip, "dragging", False)):
            self.fade_task = self.window.after(300, self.fade_navigation)
            return
        self.opacity -= 1
        self.paint_arrows()
        if self.opacity:
            if self.floating_strip and self.show_filmstrip.get():
                self.overlay.place_configure(y=round((5 - self.opacity) * self.overlay.winfo_height() / 5))
            self.fade_task = self.window.after(38, self.fade_navigation)
        elif self.floating_strip and self.show_filmstrip.get():
            self.overlay.place_forget()
            self.draw()

    def navigation_side(self, x):
        width, _ = self.viewport()
        if x < width * .15:
            return -1
        if x >= width * .85:
            return 1
        return 0

    def update_arrow_hover(self, event):
        self.set_arrow_hover(self.navigation_side(event.x))

    def set_arrow_hover(self, side):
        if self.hover_side != side:
            self.hover_side = side
            self.paint_arrows()

    def paint_arrows(self):
        self.canvas.delete("viewer_nav")
        side = self.hover_side
        if not side or not self.opacity or self.index is None:
            return
        width, height = self.viewport()
        enabled = 0 <= self.index + side < len(self.photos)
        key = side, enabled, self.opacity
        if key not in self.arrow_images:
            art = Image.new("RGBA", (46, 62))
            brush = ImageDraw.Draw(art)
            brush.rounded_rectangle((0, 0, 45, 61), radius=10,
                                    fill=(9, 13, 20, (155 if enabled else 90) * self.opacity // 5))
            brush.line(((23 - 7 * side, 21), (23 + 4 * side, 31), (23 - 7 * side, 41)),
                       fill=(255, 255, 255, (255 if enabled else 100) * self.opacity // 5), width=3)
            size = self.px(46), self.px(62)
            self.arrow_images[key] = ImageTk.PhotoImage(art.resize(size, Image.Resampling.LANCZOS),
                                                      master=self.canvas)
        fraction = .075 if side < 0 else .925
        self.canvas.create_image(width * fraction, height / 2, image=self.arrow_images[key], tags="viewer_nav")

    def mode(self, actual):
        self.cancel_spring()
        self.drag = None
        self.actual = actual
        self.zoom = None
        self.offset = (0, 0)
        self.draw()

    def viewport(self):
        return self.canvas.winfo_width(), self.canvas.winfo_height()

    def fit_scale(self):
        width, height = self.viewport()
        limit = min(width / self.image.width, height / self.image.height)
        return min(1, limit) if self.full_loaded else limit

    def scale(self):
        if not self.full_loaded:
            return self.fit_scale()
        if self.zoom is not None:
            return self.zoom
        return 1 if self.actual else self.fit_scale()

    def bound_offset(self, offset, *, elastic=False):
        scale = self.scale()
        bounded = []
        for shift, viewport, pixels in zip(offset, self.viewport(), self.image.size, strict=True):
            content = pixels * scale
            limit = max(0, (content - viewport) / 2)
            edge = min(limit, max(-limit, shift))
            excess = shift - edge
            if elastic and excess:
                allowance = min(viewport, content) * 0.34
                edge += allowance * excess / (allowance + abs(excess))
            bounded.append(edge)
        return tuple(bounded)

    def update_display_scale(self, event):
        if event.widget is self.window:
            self.px = layout_pixels(self.window)
            self.arrow_images.clear()
            self.update_annotations()
            self.info_font.configure(size=layout_font(self.window, "Segoe UI", 10)[1])
            self.resize_view(None)

    def resize_view(self, _):
        self.paint_arrows()
        if self.image is not None:
            self.cancel_spring()
            self.drag = None
            self.offset = self.bound_offset(self.offset)
            self.draw()

    def zoom_at_pointer(self, event):
        if not self.full_loaded or not event.delta:
            return
        old = self.scale()
        minimum = min(self.fit_scale() * 0.1, old)
        scale = min(4, max(minimum, old * 1.2 ** (event.delta / 120)))
        if scale == old:
            return
        self.cancel_spring()
        self.drag = None
        self.zoom = scale
        width, height = self.viewport()
        x, y = event.x - width / 2, event.y - height / 2
        left, top = self.offset
        ratio = scale / old
        self.offset = self.bound_offset((x + (left - x) * ratio, y + (top - y) * ratio))
        self.draw()
        return "break"

    def begin_pan(self, event):
        self.reveal_navigation()
        self.canvas.focus_set()
        self.click_start = (event.x, event.y) if event.num == 1 else None
        self.cancel_spring()
        if self.full_loaded:
            self.drag = event.x, event.y, *self.offset
            self.prepare_pan_preview()
            if self.app.pan_quality == PAN_DETAIL:
                self.prefetch_pan(self.offset)

    def pan(self, event):
        if self.click_start is not None:
            x, y = self.click_start
            if abs(event.x - x) + abs(event.y - y) < 6:
                return
            self.click_start = None
        if self.drag is not None:
            x, y, left, top = self.drag
            self.offset = self.bound_offset((left + event.x - x, top + event.y - y), elastic=True)
            if self.pan_task is None:
                self.pan_task = self.window.after(12, self.draw_pan)

    def discard_pan_upload(self):
        self.cancel_timer("pan_upload_task")
        self.pan_upload = self.pan_ready = None

    def clear_pan_jobs(self):
        self.discard_pan_upload()
        if self.pan_future is not None:
            self.pan_future[1].cancel()
            self.pan_future = None
        if self.pan_preview is not None:
            self.pan_preview.cancel()
            self.pan_preview = None

    def prepare_pan_preview(self):
        if self.app.pan_quality == PAN_PREVIEW and self.pan_preview is None:
            self.pan_preview = self.app.preview_pool.submit(drag_preview, self.image)

    def pan_signature(self):
        return self.image, self.scale(), self.viewport()

    def pan_margin(self):
        return min(self.px(256), max(self.viewport()) // 4)

    def prefetch_pan(self, offset):
        if self.pan_upload is not None or self.pan_ready is not None:
            return
        signature = self.pan_signature()
        if self.pan_future is not None:
            previous, task = self.pan_future
            if previous == signature:
                return
            task.cancel()
        self.pan_future = signature, self.app.preview_pool.submit(
            render_tile, *signature, offset, self.pan_margin()
        )

    def prepare_pan_upload(self):
        if self.pan_future is None:
            return
        signature, task = self.pan_future
        if not task.done():
            return
        self.pan_future = None
        if signature == self.pan_signature() and not task.cancelled() and task.exception() is None:
            tile = task.result()
            if tile[0] is not None:
                self.pan_upload = tile, []
                self.pan_upload_task = self.window.after(1, self.upload_pan_strip, 0)

    def upload_pan_strip(self, top):
        self.pan_upload_task = None
        tile, strips = self.pan_upload
        bitmap = tile[0]
        rows = min(128, max(1, 200_000 // bitmap.width))
        bottom = min(bitmap.height, top + rows)
        strip = bitmap.crop((0, top, bitmap.width, bottom))
        strips.append((top, ImageTk.PhotoImage(strip, master=self.canvas)))
        if bottom < bitmap.height:
            self.pan_upload_task = self.window.after(1, self.upload_pan_strip, bottom)
            return
        self.pan_ready, self.pan_upload = self.pan_upload, None
        if self.drag is not None and self.pan_task is None:
            self.pan_task = self.window.after(1, self.draw_pan)

    def move_pan_tile(self, shift):
        _, _, x0, y0, *_ = self.pan_frame
        item = self.canvas.find_withtag("photo_bitmap")[0]
        current_x, current_y = self.canvas.coords(item)
        self.canvas.move("pannable", x0 + shift[0] - current_x, y0 + shift[1] - current_y)

    def draw_pan(self):
        self.cancel_timer("pan_task")
        viewport = self.viewport()
        self.prepare_pan_upload()
        shift = covered_shift(self.pan_frame, self.offset, viewport) if self.pan_frame is not None else None
        if shift is not None:
            self.move_pan_tile(shift)
            if self.app.pan_quality == PAN_DETAIL and max(map(abs, shift)) >= self.pan_margin() // 3:
                lead = self.pan_margin() // 2
                span = max(1, max(map(abs, shift)))
                self.prefetch_pan(tuple(value + axis * lead / span for value, axis in zip(self.offset, shift)))
            return

        if self.app.pan_quality == PAN_PREVIEW and self.pan_preview is not None and self.pan_preview.done():
            if not self.pan_preview.cancelled() and self.pan_preview.exception() is None:
                self.draw(source=self.pan_preview.result(), buffered=True)
                return

        if self.pan_ready is not None:
            tile, strips = self.pan_ready
            self.pan_ready = None
            shift = covered_shift(tile[1], self.offset, viewport)
            if shift is not None:
                self.paint_tile(tile, buffered=True, strips=strips)
                self.move_pan_tile(shift)
                return
        self.prefetch_pan(self.offset)
        if self.drag is not None:
            self.pan_task = self.window.after(12, self.draw_pan)

    def cancel_spring(self):
        if self.spring_task is not None:
            self.window.after_cancel(self.spring_task)
            self.spring_task = None

    def end_pan(self, event):
        click, self.click_start = self.click_start, None
        if event.num == 1 and click is not None:
            x, y = click
            if abs(event.x - x) + abs(event.y - y) < 6:
                self.drag = None
                side = self.navigation_side(x)
                if side:
                    return self.navigate(side)
                return
        if self.drag is None:
            return
        self.drag = None
        self.cancel_timer("pan_task")
        start = self.offset
        target = self.bound_offset(start)
        if target == start:
            if self.pan_future is not None:
                self.pan_future[1].cancel()
                self.pan_future = None
            self.draw()
            return
        started = perf_counter()

        def frame():
            self.spring_task = None
            t = min(1, (perf_counter() - started) / 0.26)
            self.offset = tuple(b + (a - b) * (1 - t) ** 3 for a, b in zip(start, target, strict=True))
            if t < 1:
                self.draw_pan()
                self.spring_task = self.window.after(16, frame)
            else:
                self.draw()

        frame()

    def draw(self, *, buffered=False, source=None):
        self.cancel_timer("pan_task")
        self.discard_pan_upload()
        self.pan_frame = None
        if self.image is None or min(self.viewport()) < 2:
            return
        margin = self.pan_margin() if buffered else 0
        tile = render_tile(self.image, self.scale(), self.viewport(), self.offset, margin, source)
        self.paint_tile(tile, buffered=buffered)

    def paint_tile(self, tile, *, buffered, strips=None):
        preview, frame, (left, top) = tile
        _, _, x0, y0, *_ = frame
        width, height = self.viewport()
        scale = self.scale()
        image_width, image_height = self.image.size
        self.canvas.delete("picture")
        self.pan_frame = None
        if preview is not None:
            if strips is None:
                self.display = ImageTk.PhotoImage(preview, master=self.canvas)
                strips = [(0, self.display)]
            else:
                self.display = strips
            for top_offset, image in strips:
                self.canvas.create_image(x0, y0 + top_offset, image=image, anchor="nw",
                                         tags=("picture", "pannable", "photo_bitmap"))
            if buffered:
                self.pan_frame = frame
        if self.focus is not None and self.show_focus.get():
            x = left + self.focus[0] * image_width * scale
            y = top + self.focus[1] * image_height * scale
            radius = self.px(9)
            self.canvas.create_rectangle(x-radius, y-radius, x+radius, y+radius, outline="#ff3b40",
                                         width=self.px(2), tags=("picture", "pannable"))
        if self.full_loaded and self.show_info.get():
            self.draw_info(width, height, preview, x0, y0)
        self.canvas.tag_raise("viewer_nav")
        self.label.configure(text=f"{image_width} × {image_height} 像素 · {scale:.0%}"
                             if self.full_loaded else "缓存预览")

    def draw_info(self, width, height, preview, image_x, image_y):
        lines = [*self.details, f"{self.image.width} × {self.image.height} 像素"]
        if self.show_focus.get() and self.focus is None:
            lines.append("无可显示的对焦点")
        px = self.px
        max_width = min(px(285), width - px(24))
        if max_width < px(100):
            return
        padding_x, padding_y = px(12), px(10)
        text_width = min(max_width - 2 * padding_x, max(map(self.info_font.measure, lines)))
        label = self.canvas.create_text(0, 0, text="\n".join(lines), anchor="nw", fill="#f3f6fb",
                                        width=text_width, font=self.info_font, tags="picture")
        _, top, _, lower = self.canvas.bbox(label)
        card_width = text_width + 2 * padding_x
        card_height = lower - top + 2 * padding_y
        bottom = px(12)
        if self.floating_strip and self.overlay.winfo_manager() == "place":
            bottom += self.overlay.winfo_reqheight()
        if height < card_height + bottom:
            self.canvas.delete(label)
            return
        x, y = width - card_width - px(12), height - card_height - bottom
        behind = Image.new("RGB", (card_width, card_height), "#090c12")
        if preview is not None:
            behind.paste(preview, (image_x - x, image_y - y))
        tinted = Image.blend(behind, Image.new("RGB", behind.size, "#101722"), .82)
        self.info_display = ImageTk.PhotoImage(tinted, master=self.canvas)
        backdrop = self.canvas.create_image(x, y, image=self.info_display, anchor="nw", tags="picture")
        self.canvas.coords(label, x + padding_x, y + padding_y)
        self.canvas.tag_lower(backdrop, label)
