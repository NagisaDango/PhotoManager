"""Local photo browser and composition-group workspace."""
from concurrent.futures import ThreadPoolExecutor
from collections import OrderedDict
from datetime import datetime
import json
import math
import os
import sqlite3
from pathlib import Path
from queue import Empty, Queue
import tkinter as tk
from time import perf_counter
from tempfile import NamedTemporaryFile
from tkinter import filedialog, messagebox, simpledialog, ttk
from tkinter.font import nametofont

from PIL import Image, ImageDraw, ImageOps, ImageTk

from photomanager.domain.catalog import Catalog, FORMATS
from photomanager.vision.composition import CompositionEngine
from photomanager.ui.controls import Choice
from photomanager.ui.badges import COVER_STYLES
from photomanager.ui.gallery import Gallery, Tile, BG, CARD, LINE, TEXT, MUTED, ACCENT
from photomanager.ui import gallery as gallery_styles
from photomanager.ui.studio import PreviewCache, Studio, RATINGS, THEMES
from photomanager.storage.paths import data_dir
from photomanager.storage.cache import clear_database
from photomanager.storage.ratings import RatingStore
from photomanager.storage.adjustments import AdjustmentStore
from photomanager.storage.thumbnails import ThumbnailCache
from photomanager.vision.metadata import shooting_details
from photomanager.vision.dino import FORMATS as MODEL_FORMATS


SORT_OPTIONS = ("名称 ↑", "名称 ↓", "拍摄时间 ↑", "拍摄时间 ↓", "类型")
SETTINGS = data_dir() / "settings.json"


PREFERENCES = (
    ("theme", "theme", "界面风格", next(iter(THEMES)), tuple(THEMES)),
    ("click", "click_mode", "查看原图的手势", "双击", ("单击", "双击")),
    ("preview", "preview_mode", "原图打开位置", "新窗口", ("新窗口", "程序内")),
    ("show_info", "show_photo_info", "显示拍摄信息", True, None),
    ("show_focus", "show_focus_point", "显示对焦点", False, None),
    ("adjustment_location", "adjustment_location", "实时对比与调整", "程序内", ("程序内", "弹窗")),
    ("points_location", "points_location", "手动选点", "程序内", ("程序内", "弹窗")),
    ("cover_style", "cover_style", "封面标记", "皇冠", COVER_STYLES),
    ("show_ratings", "show_ratings", "显示照片评分信息", True, None),
    ("inline_ratings", "inline_ratings", "在缩略图下显示评分星星", True, None),
    ("confirm_group_ratings", "confirm_group_ratings", "整组评分前确认", True, None),
)


def scan_folder(folder):
    photos, folders = [], []
    for path in folder.iterdir():
        if path.is_dir():
            folders.append(path)
        elif path.suffix.lower() in FORMATS and path.is_file():
            photos.append(path)
    return photos, folders


def capture_key(path):
    try:
        modified = path.stat().st_mtime
        with Image.open(path) as photo:
            exif = photo.getexif()
            captured = exif.get_ifd(34665).get(36867) or exif.get(306)
        if captured:
            return datetime.strptime(captured, "%Y:%m:%d %H:%M:%S").timestamp()
        return modified
    except (OSError, TypeError, ValueError, OverflowError):
        try:
            return path.stat().st_mtime
        except OSError:
            return 0


def full_photo(path):
    with Image.open(path) as photo:
        try:
            details, focus = shooting_details(photo)
        except (OSError, ValueError, TypeError, OverflowError, ZeroDivisionError):
            details, focus = [], None
        return ImageOps.exif_transpose(photo).convert("RGB"), details, focus


class PhotoViewer:
    def __init__(self, root, path, pool, *, parent=None, close=None, show_info=True, show_focus=False):
        if parent is None:
            self.window = tk.Toplevel(root)
            self.window.title(path.name)
            self.window.geometry("1100x740")
        else:
            self.window = ttk.Frame(parent)
        self.close_view = close or self.window.destroy
        self.image = self.display = None
        self.details, self.focus = [], None
        self.show_info = tk.BooleanVar(master=self.window, value=show_info)
        self.show_focus = tk.BooleanVar(master=self.window, value=show_focus)
        self.actual = False
        self.zoom = None
        self.offset = (0, 0)
        self.drag = self.spring_task = None
        bar = ttk.Frame(self.window, padding=8)
        bar.pack(fill="x")
        if parent is not None:
            ttk.Button(bar, text="← 返回照片", command=self.close_view).pack(side="left", padx=(0, 10))
            ttk.Label(bar, text=path.name).pack(side="left", padx=(0, 10))
        for title, mode in (("适应窗口", False), ("100% 像素", True)):
            ttk.Button(bar, text=title, command=lambda value=mode: self.mode(value)).pack(side="left", padx=4)
        ttk.Checkbutton(bar, text="拍摄信息", variable=self.show_info, command=self.draw).pack(side="right", padx=4)
        self.focus_check = ttk.Checkbutton(bar, text="显示对焦点", variable=self.show_focus, command=self.draw)
        self.focus_check.pack(side="right", padx=4)
        self.focus_check.state(["disabled"])
        self.label = ttk.Label(bar, text="正在打开原图", style="Muted.TLabel")
        self.label.pack(side="left", padx=12)
        self.canvas = tk.Canvas(self.window, background="#090c12", highlightthickness=0)
        self.canvas.pack(fill="both", expand=True)
        self.canvas.bind("<Configure>", self.resize_view)
        self.canvas.bind("<MouseWheel>", self.zoom_at_pointer)
        for button in (1, 3):
            self.canvas.bind(f"<ButtonPress-{button}>", self.begin_pan)
            self.canvas.bind(f"<B{button}-Motion>", self.pan)
            self.canvas.bind(f"<ButtonRelease-{button}>", self.end_pan)
        self.window.bind("<Escape>", lambda _: self.close_view())
        self.canvas.bind("<Escape>", lambda _: self.close_view())
        self.canvas.focus_set()
        self.window.bind("<Destroy>", self.cancel_load, add=True)
        self.future = pool.submit(full_photo, path)
        self.ready_task = self.window.after(50, self.ready)

    def cancel_load(self, event):
        if event.widget is not self.window:
            return
        if self.ready_task is not None:
            self.window.after_cancel(self.ready_task)
        self.cancel_spring()
        self.future.cancel()

    def ready(self):
        self.ready_task = None
        if not self.future.done():
            self.ready_task = self.window.after(50, self.ready)
            return
        try:
            self.image, self.details, self.focus = self.future.result()
        except (OSError, ValueError) as error:
            self.label.configure(text=f"无法读取原图  {error}")
            return
        if self.focus is not None:
            self.focus_check.state(["!disabled"])
        else:
            self.focus_check.configure(text="无可显示的对焦点")
        self.draw()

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
        return min(1, width / self.image.width, height / self.image.height)

    def scale(self):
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

    def resize_view(self, _):
        if self.image is not None:
            self.cancel_spring()
            self.drag = None
            if self.zoom is not None:
                self.zoom = max(self.zoom, self.fit_scale())
            self.offset = self.bound_offset(self.offset)
            self.draw()

    def zoom_at_pointer(self, event):
        if self.image is None or not event.delta:
            return
        old = self.scale()
        scale = min(4, max(self.fit_scale(), old * 1.2 ** (event.delta / 120)))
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
        if self.image is None:
            return
        self.cancel_spring()
        self.drag = event.x, event.y, *self.offset

    def pan(self, event):
        if self.drag is not None:
            x, y, left, top = self.drag
            self.offset = self.bound_offset((left + event.x - x, top + event.y - y), elastic=True)
            self.draw()

    def cancel_spring(self):
        if self.spring_task is not None:
            self.window.after_cancel(self.spring_task)
            self.spring_task = None

    def end_pan(self, _):
        if self.drag is None:
            return
        self.drag = None
        start = self.offset
        target = self.bound_offset(start)
        if target == start:
            return
        started = perf_counter()

        def frame():
            self.spring_task = None
            t = min(1, (perf_counter() - started) / 0.26)
            self.offset = tuple(b + (a - b) * (1 - t) ** 3 for a, b in zip(start, target, strict=True))
            self.draw()
            if t < 1:
                self.spring_task = self.window.after(16, frame)

        frame()

    def draw(self):
        if self.image is None:
            return
        width, height = self.viewport()
        if min(width, height) < 2:
            return
        scale = self.scale()
        image_width, image_height = self.image.size
        left = (width - image_width * scale) / 2 + self.offset[0]
        top = (height - image_height * scale) / 2 + self.offset[1]
        if scale == 1:
            left, top = round(left), round(top)
        x0, y0 = max(0, round(left)), max(0, round(top))
        x1 = min(width, round(left + image_width * scale))
        y1 = min(height, round(top + image_height * scale))
        self.canvas.delete("all")
        preview = None
        if x1 > x0 and y1 > y0:
            box = (max(0, (x0 - left) / scale), max(0, (y0 - top) / scale),
                   min(image_width, (x1 - left) / scale), min(image_height, (y1 - top) / scale))
            preview = self.image.resize((x1 - x0, y1 - y0), Image.Resampling.BILINEAR, box=box, reducing_gap=2)
            self.display = ImageTk.PhotoImage(preview, master=self.canvas)
            self.canvas.create_image(x0, y0, image=self.display, anchor="nw")
        if self.focus is not None and self.show_focus.get():
            x = left + self.focus[0] * image_width * scale
            y = top + self.focus[1] * image_height * scale
            self.canvas.create_rectangle(x-9, y-9, x+9, y+9, outline="#ff3b40", width=2)
        if self.show_info.get():
            self.draw_info(width, height, preview, x0, y0)
        self.label.configure(text=f"{image_width} × {image_height} 像素 · {scale:.0%}")

    def draw_info(self, width, height, preview, image_x, image_y):
        lines = [*self.details, f"{self.image.width} × {self.image.height} 像素"]
        if self.show_focus.get() and self.focus is None:
            lines.append("无可显示的对焦点")
        card_width, card_height = min(285, width - 24), 22 + 22 * len(lines)
        if card_width < 100 or height < card_height + 12:
            return
        x, y = width - card_width - 12, height - card_height - 12
        behind = Image.new("RGB", (card_width, card_height), "#090c12")
        if preview is not None:
            behind.paste(preview, (image_x - x, image_y - y))
        tinted = Image.blend(behind, Image.new("RGB", behind.size, "#101722"), .82)
        self.info_display = ImageTk.PhotoImage(tinted, master=self.canvas)
        self.canvas.create_image(x, y, image=self.info_display, anchor="nw")
        self.canvas.create_text(x+12, y+10, text="\n".join(lines), anchor="nw", fill="#f3f6fb",
                                font=("Segoe UI", 10))

class PhotoManager:
    def __init__(self, root):
        self.root = root
        icon = Path(__file__).resolve().parents[1] / "assets" / "dango.png"
        if icon.is_file():
            with Image.open(icon) as original:
                preview = ImageOps.contain(original, (128, 128), Image.Resampling.LANCZOS)
                self.window_icon = ImageTk.PhotoImage(preview, master=root)
            root.iconphoto(True, self.window_icon)
        self.root.title("照片管理")
        self.root.geometry("1240x810")
        self.root.minsize(880, 570)
        self.read_settings()
        self.style()
        self.directory = Path.home()
        self.photos, self.folders = [], []
        self.scanned_folder = None
        self.scan_cache = OrderedDict()
        self.catalog = self.record = None
        self.group_id = None
        self.mode = "browse"
        self.dirty = self.busy = False
        self.dates = {}
        self.events = Queue()
        self.pool = ThreadPoolExecutor(max_workers=3)
        self.preview_pool = ThreadPoolExecutor(max_workers=3, thread_name_prefix="preview")
        self.previews = PreviewCache(self.preview_pool)
        self.thumbnails = ThumbnailCache(self.cache_location / "thumbnails.sqlite3")
        self.rating_store = RatingStore(SETTINGS.with_name("ratings.sqlite3"))
        self.adjustment_store = AdjustmentStore(SETTINGS.parent / "Adjustments" / "pairs.sqlite3")
        self.engine = CompositionEngine()
        self.engine.cache = self.cache_location / "features.sqlite3"
        self.scan_id = 0
        self.pending_studio = None
        self.sort_by = tk.StringVar(value="拍摄时间 ↑")
        self.inline_viewer = None
        self.settings_page = None
        self.preferences_open = False
        self.suspended_page = None
        self.rating_filter = None
        self.studio_state = {}
        self.page_positions = {}
        self.restore_position = None
        self.grouping_view = tk.StringVar(value="场景分组")
        self.layout = tk.StringVar(value="列表")
        self.path = tk.StringVar(value=str(self.directory))
        self.status = tk.StringVar()
        self.selection = tk.StringVar(value="")

        header = ttk.Frame(root, padding=(20, 12))
        header.pack(fill="x")
        ttk.Label(header, text="照片管理", style="Title.TLabel").pack(side="left", padx=(0, 18))
        self.browse_button = ttk.Button(header, text="浏览", command=self.browse)
        self.browse_button.pack(side="left")
        self.organize_button = ttk.Button(header, text="整理", command=self.organize)
        self.organize_button.pack(side="left", padx=6)
        self.studio_tabs = {}
        for title in ("调整", "对比图"):
            button = ttk.Button(header, text=title, command=lambda name=title: self.show_studio(name))
            button.pack(side="left", padx=3)
            self.studio_tabs[title] = button
        self.icon_button(header, "⚙", self.show_settings).pack(side="right")

        nav = self.nav = ttk.Frame(root, padding=(20, 4, 20, 8))
        nav.pack(fill="x")
        ttk.Button(nav, text="↑ 上一级", command=self.up).pack(side="left", padx=(0, 8))
        location = ttk.Entry(nav, textvariable=self.path)
        location.pack(side="left", fill="x", expand=True)
        location.bind("<Return>", lambda _: self.open_folder(Path(self.path.get().strip('" '))))
        self.icon_button(nav, "⟳", self.refresh).pack(side="left", padx=(6, 4))
        ttk.Button(nav, text="打开文件夹", command=self.choose_folder).pack(side="left", padx=(0, 8))
        ttk.Label(nav, text="排序", style="Muted.TLabel").pack(side="left", padx=(5, 4))
        Choice(nav, self.sort_by, SORT_OPTIONS, self.refresh, width=14).pack(side="left")

        self.review_tools = ttk.Frame(root, padding=(20, 2, 20, 6))
        toolbar = ttk.Frame(self.review_tools)
        toolbar.pack(fill="x")
        Choice(toolbar, self.grouping_view, ("场景分组", "星级分组"),
               self.change_grouping_view, width=10).pack(side="left")
        self.tools = ttk.Frame(toolbar)
        Choice(self.tools, self.layout, ("文件夹式", "列表"), self.change_view,
               width=-1, style="Scene.TButton").grid(row=0, column=0, sticky="nsew", padx=3)
        self.tools.columnconfigure(0, weight=1, uniform="scene")
        actions = (("自动分组", self.auto_group), ("设为新组", self.make_group),
                   ("合并", self.merge_selection), ("移出分组", self.ungroup),
                   ("保存分组", self.save_record), ("加载分组", self.load_record),
                   ("写入目录", self.apply), ("组内选片", lambda: self.show_studio("组内选片")))
        for column, (title, action) in enumerate(actions, 1):
            self.tools.columnconfigure(column, weight=1, uniform="scene")
            ttk.Button(self.tools, text=title, command=action, style="Scene.TButton",
                       width=-1).grid(row=0, column=column, sticky="nsew", padx=3)
        self.cover_column = len(actions) + 1
        self.rating_tools = ttk.Frame(self.review_tools)
        ttk.Label(self.rating_tools, text="照片评分").pack(side="left", padx=(12, 4))
        for score in range(6):
            ttk.Button(self.rating_tools, text=str(score) + "★", width=3,
                       command=lambda n=score: self.rate(n)).pack(side="left", padx=1)
        self.cover_button = ttk.Button(self.tools, text="设为封面", command=self.set_selected_cover,
                                       style="Scene.TButton", width=-1)
        self.group_panel = self.build_group_panel()

        body = ttk.Frame(root, padding=(20, 0, 20, 0))
        body.pack(fill="both", expand=True)
        self.gallery = Gallery(body, self.open_tile, self.context_menu, self.drop,
                               self.update_selection, self.thumbnails)
        self.gallery.on_rating = self.rate_tile
        self.gallery.set_cover_style(self.cover_style)
        self.gallery.pack(side="left", fill="both", expand=True)
        scrollbar = ttk.Scrollbar(body, orient="vertical", style="Strip.Vertical.TScrollbar",
                                  command=self.gallery.scroll)
        def set_gallery_scroll(first, last):
            scrollbar.set(first, last)
            overflow = float(first) > 0 or float(last) < 1
            if overflow and not scrollbar.winfo_manager():
                scrollbar.pack(side="right", fill="y")
            elif not overflow and scrollbar.winfo_manager():
                scrollbar.pack_forget()
        self.gallery.configure(yscrollcommand=set_gallery_scroll)

        footer = self.footer = ttk.Frame(root, padding=(20, 7))
        footer.pack(fill="x")
        ttk.Label(footer, textvariable=self.status, style="Muted.TLabel").pack(side="left")
        ttk.Label(footer, textvariable=self.selection, style="Muted.TLabel").pack(side="right")
        self.root.protocol("WM_DELETE_WINDOW", self.close)
        self.root.bind("<Escape>", lambda _: self.close_settings() if self.settings_page else self.close_inline())
        self.root.bind("<Control-s>", lambda _: self.save_record() if self.catalog else None)
        self.root.after(60, self.poll)
        self.open_folder(self.directory)

    @staticmethod
    def icon_button(parent, glyph, command):
        side = max(26, parent.winfo_pixels("24p"))
        frame = ttk.Frame(parent, width=side, height=side)
        frame.pack_propagate(False)
        ttk.Button(frame, text=glyph, style="Icon.TButton", command=command).pack(fill="both", expand=True)
        return frame

    def style(self):
        global BG, CARD, LINE, TEXT, MUTED, ACCENT
        BG, CARD, LINE, TEXT, MUTED, ACCENT, emphasis = THEMES[self.theme]
        gallery_styles.BG, gallery_styles.CARD, gallery_styles.LINE = BG, CARD, LINE
        gallery_styles.TEXT, gallery_styles.MUTED, gallery_styles.ACCENT = TEXT, MUTED, ACCENT
        self.root.configure(background=BG)
        nametofont("TkDefaultFont").configure(family="Segoe UI", size=10)
        style = ttk.Style()
        style.theme_use("clam")
        style.configure(".", background=BG, foreground=TEXT, bordercolor=LINE, fieldbackground=CARD,
                        lightcolor=CARD, darkcolor=CARD, troughcolor=BG)
        light = self.theme == "浅色工作室"
        padding = (13, 7) if light else ((12, 5) if self.theme == "影院暗室" else (10, 5))
        style.configure("SettingsTitle.TLabel", font=("Segoe UI", 24, "bold"))
        style.configure("Title.TLabel", font=("Segoe UI", 17 if light else 15, "bold"))
        style.configure("TScale", troughcolor=LINE, background=ACCENT)
        self.style_slider(style, ACCENT, emphasis if light else "#edf5ff")
        style.configure("TCheckbutton", background=BG, foreground=TEXT, indicatorcolor=CARD)
        style.map("TCheckbutton", background=[("active", CARD)], indicatorcolor=[("selected", ACCENT)])
        style.configure("Muted.TLabel", foreground=MUTED)
        style.configure("TButton", background=CARD, foreground=TEXT, padding=padding, relief="flat", borderwidth=1)
        style.map("TButton", background=[("active", emphasis)])
        style.configure("Accent.TButton", background=emphasis, foreground=TEXT)
        style.configure("Scene.TButton", font=("Segoe UI", 9), padding=(2, 6))
        style.configure("Icon.TButton", font=("Segoe UI Symbol", 13), padding=0)
        for orientation, sticky in (("Horizontal", "ew"), ("Vertical", "ns")):
            name = f"Strip.{orientation}.TScrollbar"
            style.layout(name, [
                (f"{orientation}.Scrollbar.trough", {"sticky": sticky, "children": [
                    (f"{orientation}.Scrollbar.thumb", {"expand": 1, "sticky": "nswe"}),
                ]}),
            ])
            style.configure(name, background=ACCENT, troughcolor=LINE, bordercolor=LINE,
                            lightcolor=ACCENT, darkcolor=ACCENT, relief="flat", width=9)
            style.map(name, background=[("active", emphasis)])
        style.configure("TLabelframe", background=BG, bordercolor=LINE, lightcolor=LINE, darkcolor=LINE)
        style.configure("TLabelframe.Label", background=BG, foreground=TEXT)
        style.configure("TRadiobutton", background=BG, foreground=TEXT, indicatorcolor=CARD)
        style.map("TRadiobutton", background=[("active", CARD)], indicatorcolor=[("selected", ACCENT)])
        style.configure("TSpinbox", fieldbackground=CARD, foreground=TEXT, insertcolor=TEXT)
        style.configure("TCombobox", fieldbackground=CARD, foreground=TEXT)
        style.map("TCombobox", fieldbackground=[("readonly", CARD)], foreground=[("readonly", TEXT)])
        self.root.option_add("*TCombobox*Listbox.background", CARD)
        self.root.option_add("*TCombobox*Listbox.foreground", TEXT)
        self.root.option_add("*TCombobox*Listbox.selectBackground", emphasis)
        style.configure("TEntry", foreground=TEXT, insertcolor=TEXT, padding=6)
        style.map("TEntry", fieldbackground=[("readonly", CARD), ("disabled", BG)])
        style.configure("Choice.TMenubutton", background=CARD, foreground=TEXT,
                        padding=(10, 6), arrowcolor=TEXT)
        style.map("Choice.TMenubutton", background=[("active", emphasis)])

    def style_slider(self, style, color, highlight):
        if not hasattr(self, "slider_images"):
            self.slider_images = [ImageTk.PhotoImage(Image.new("RGBA", (16, 16)), master=self.root)
                                  for _ in range(2)]
            normal, active = self.slider_images
            style.element_create("Photos.slider", "image", normal, ("active", active))
            style.layout("Horizontal.TScale", [
                ("Horizontal.Scale.trough", {"sticky": "ew", "children": [
                    ("Photos.slider", {"side": "left", "sticky": ""}),
                ]}),
            ])
        for image, fill in zip(self.slider_images, (color, highlight), strict=True):
            thumb = Image.new("RGBA", (16, 16))
            ImageDraw.Draw(thumb).rounded_rectangle((1, 1, 14, 14), radius=4, fill=fill, outline=color)
            image.paste(thumb)

    @property
    def cache_location(self):
        return Path(self.cache_folder) if self.cache_folder else SETTINGS.parent / "Cache"

    def read_settings(self):
        try:
            saved = json.loads(SETTINGS.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            saved = {}
        if not isinstance(saved, dict):
            saved = {}
        folder = saved.get("cache_folder")
        self.cache_folder = folder if isinstance(folder, str) and Path(folder).is_absolute() else ""
        for key, attr, _, default, choices in PREFERENCES:
            value = saved.get(key, default)
            valid = value in choices if choices else isinstance(value, bool)
            setattr(self, attr, value if valid else default)

    def use_cache_location(self):
        self.thumbnails.enabled = False
        self.thumbnails = ThumbnailCache(self.cache_location / "thumbnails.sqlite3")
        self.gallery.thumbnails = self.thumbnails
        self.engine.cache = self.cache_location / "features.sqlite3"
        for future in self.gallery.pending.values():
            future.cancel()
        self.gallery.pending.clear()
        self.gallery.cache.clear()
        self.gallery.display_cache.clear()
        self.previews.entries.clear()

    def show_settings(self):
        if self.busy or self.preferences_open:
            return
        self.pending_studio = None
        tabs = [self.browse_button, self.organize_button, *self.studio_tabs.values()]
        self.saved_tab_styles = [(button, button.cget("style")) for button in tabs]
        for button in tabs:
            button.configure(style="TButton")

        if self.settings_page is not None:
            self.suspended_page = self.settings_page
            self.suspended_page.pack_forget()
        else:
            self.close_inline()
            self.restore_group_panel = bool(self.group_panel.winfo_manager())
            for widget in (self.nav, self.review_tools, self.group_panel, self.gallery.master):
                widget.pack_forget()
        self.preferences_open = True
        page = self.settings_page = ttk.Frame(self.root, padding=(24, 16))
        page.pack(before=self.footer, fill="both", expand=True)
        actions = ttk.Frame(page)
        actions.pack(side="bottom", fill="x", pady=(12, 0))
        ttk.Button(actions, text="← 返回", command=self.close_settings).pack(side="left")
        ttk.Label(page, text="设置", style="SettingsTitle.TLabel").pack(anchor="w", pady=(10, 8))
        options = ttk.Frame(page)
        options.pack(anchor="w")
        options.columnconfigure(0, weight=1)
        values = {"cache_folder": tk.StringVar(master=page, value=self.cache_folder)}
        for row, (key, attr, label, default, choices) in enumerate(PREFERENCES):
            variable_type = tk.StringVar if choices else tk.BooleanVar
            value = values[key] = variable_type(master=page, value=getattr(self, attr))
            ttk.Label(options, text=label).grid(row=row, column=0, sticky="w", padx=(0, 18), pady=3)
            control = (Choice(options, value, choices, width=12) if choices else
                       ttk.Checkbutton(options, variable=value))
            control.grid(row=row, column=1, sticky="e", pady=3)

        cache_row = len(PREFERENCES)
        ttk.Label(options, text="缓存位置").grid(row=cache_row, column=0, sticky="w", padx=(0, 18), pady=(8, 0))
        cache_controls = ttk.Frame(options)
        cache_controls.grid(row=cache_row, column=1, sticky="e", pady=(8, 0))
        cache_label = tk.StringVar(master=page, value=str(self.cache_location))
        message = tk.StringVar(master=page)
        resetting = False

        def save(*_):
            if resetting or self.busy:
                return
            settings = {key: variable.get() for key, variable in values.items()}
            try:
                SETTINGS.parent.mkdir(parents=True, exist_ok=True)
                pending = SETTINGS.with_suffix(".tmp")
                pending.write_text(json.dumps(settings, ensure_ascii=False), encoding="utf-8")
                pending.replace(SETTINGS)
            except OSError as error:
                message.set(f"设置保存失败 · {error}")
                return
            old_theme = self.theme
            old_cover_style = self.cover_style
            if settings["cache_folder"] != self.cache_folder:
                self.cache_folder = settings["cache_folder"]
                self.use_cache_location()
                cache_label.set(str(self.cache_location))
            for key, attr, *_ in PREFERENCES:
                setattr(self, attr, settings[key])
            if self.theme != old_theme:
                self.style()
                self.gallery.configure(background=BG)
                self.gallery.schedule()
            if self.cover_style != old_cover_style:
                self.gallery.set_cover_style(self.cover_style)
            self.gallery.single_photo = self.click_mode == "单击"
            message.set("")

        def reset():
            nonlocal resetting
            if self.busy:
                return
            resetting = True
            values["cache_folder"].set("")
            for key, _, _, default, _ in PREFERENCES:
                values[key].set(default)
            resetting = False
            save()

        def choose_cache_folder():
            if self.busy:
                return
            chosen = filedialog.askdirectory(parent=page, initialdir=self.cache_location.parent,
                                            title="选择缓存保存目录", mustexist=True)
            if not chosen:
                return
            try:
                folder = Path(chosen).resolve()
                with NamedTemporaryFile(dir=folder):
                    pass
            except OSError as error:
                message.set(f"无法写入所选目录 · {error}")
                return
            values["cache_folder"].set(str(folder))
            if self.cache_folder == str(folder):
                message.set("后续缓存将自动写入新位置。")

        def clear_cache():
            if self.busy or not messagebox.askyesno(
                "清理缓存", "清理当前目录里的缩略图和 DINOv3 特征？下次使用时会自动重建。",
                parent=page,
            ):
                return
            self.busy = True
            self.thumbnails.enabled = False
            message.set("正在清理缓存…")
            thumbnails, features = self.thumbnails, self.engine.cache
            def clean():
                try:
                    thumbnails.clear()
                    clear_database(features)
                    return message, None
                except (OSError, sqlite3.Error, ValueError) as error:
                    return message, str(error)
            self.job("cache_cleared", clean)

        ttk.Button(cache_controls, text="选择目录", command=choose_cache_folder).pack(side="right", padx=(6, 0))
        ttk.Button(cache_controls, text="清理缓存", command=clear_cache).pack(side="right")
        ttk.Entry(cache_controls, textvariable=cache_label, state="readonly", width=28).pack(
            side="left", fill="x", expand=True)
        for value in values.values():
            value.trace_add("write", save)
        ttk.Button(actions, text="重置为默认值", command=reset).pack(side="left", padx=8)
        ttk.Label(page, textvariable=message, style="Muted.TLabel").pack(anchor="w", pady=(6, 0))

    def close_settings(self, *, restore=True):
        if self.busy or self.settings_page is None:
            return
        self.settings_page.destroy()
        self.settings_page = None
        if self.preferences_open:
            self.preferences_open = False
            for button, style in self.saved_tab_styles:
                button.configure(style=style)
            resumed, self.suspended_page = self.suspended_page, None
            if resumed is not None:
                if restore:
                    self.settings_page = resumed
                    resumed.pack(before=self.footer, fill="both", expand=True)
                    self.redraw_studio_strips(resumed)
                    return
                resumed.destroy()
        for button in self.studio_tabs.values():
            button.configure(style="TButton")
        self.nav.pack(before=self.footer, fill="x")
        self.gallery.master.pack(before=self.footer, fill="both", expand=True)
        if self.mode == "organize":
            self.organize_button.configure(style="Accent.TButton")
            self.sync_organizer_tools()
            if self.restore_group_panel and self.grouping_view.get() == "场景分组":
                self.group_panel.pack(after=self.review_tools, fill="x")
            self.render()

    def redraw_studio_strips(self, widget):
        widget.event_generate("<<RefreshPhotoStrip>>")
        for child in widget.winfo_children():
            self.redraw_studio_strips(child)

    def show_studio(self, kind):
        if self.busy:
            return
        self.pending_studio = None
        from_gallery = self.settings_page is None
        self.close_settings(restore=False)
        if self.mode != "organize":
            self.organize()
            if self.mode != "organize":
                return
            self.pending_studio = (self.scan_id, kind)
            return
        selected = self.selected_groups()
        if from_gallery and len(selected) == 1:
            self.group_id = selected[0].id
            self.studio_state.setdefault((self.catalog.root, kind), {})["selection"] = self.group_id
        elif from_gallery and kind != "组内选片" and len(self.selected_photos()) == 1:
            name = self.selected_photos()[0]
            if not any(name in group.members for group in self.catalog.groups):
                self.studio_state.setdefault((self.catalog.root, kind), {})["selection"] = "photo:" + name
        self.close_inline()
        self.restore_group_panel = bool(self.group_panel.winfo_manager())
        for widget in (self.nav, self.review_tools, self.group_panel, self.gallery.master):
            widget.pack_forget()
        page = self.settings_page = ttk.Frame(self.root, padding=(20, 12))
        page.pack(before=self.footer, fill="both", expand=True)
        if kind in self.studio_tabs:
            self.organize_button.configure(style="TButton")
            self.studio_tabs[kind].configure(style="Accent.TButton")
        try:
            Studio(self, page, kind, SETTINGS.parent / "Adjustments")
        except (ImportError, OSError, ValueError) as exc:
            self.close_settings()
            messagebox.showerror(kind, str(exc), parent=self.root)

    def update_selection(self, count):
        self.selection.set(f"已选 {count} 项" if count else "")
        if self.mode == "organize" and count and any(
            key.startswith(("p:", "g:")) for key in self.gallery.selected
        ):
            self.rating_tools.pack(anchor="w", pady=(4, 0))
        else:
            self.rating_tools.pack_forget()

    def rate_tile(self, tile, score):
        if self.mode != "organize" or self.busy:
            return
        self.save_ratings([tile.key[2:]], score)

    def save_ratings(self, names, score):
        try:
            self.rating_store.save(self.catalog.root, names, score)
        except (OSError, sqlite3.Error) as error:
            messagebox.showerror("无法保存评分", str(error), parent=self.root)
            return
        self.catalog.ratings.update(dict.fromkeys(names, score))
        self.render()
        self.status.set(f"已保存 {len(names)} 张照片的评分 · {score} 星 · {RATINGS[score]}")

    def remember_position(self):
        folder = self.catalog.root if self.mode == "organize" else self.directory
        self.page_positions[self.mode, folder] = (
            self.gallery.yview()[0], set(self.gallery.selected), self.group_id, self.rating_filter)

    def load_position(self, folder):
        self.restore_position = self.page_positions.get((self.mode, folder))
        if self.mode == "organize" and self.restore_position is not None:
            _, _, self.group_id, self.rating_filter = self.restore_position

    def rate(self, score):
        if self.busy or self.mode != "organize":
            return
        photos = self.selected_photos()
        groups = self.selected_groups()
        names = list(dict.fromkeys([*photos, *(name for group in groups for name in group.members)]))
        if not names:
            self.status.set("请先选择要评分的照片")
            return
        if groups and self.confirm_group_ratings and not messagebox.askyesno(
            "确认整组评分",
            f"将选中的 {len(groups)} 个组及单独选中的照片共 {len(names)} 张设为 {score} 星？这会替换它们原有的评分。",
            parent=self.root,
        ):
            return
        self.save_ratings(names, score)

    def close_inline(self):
        if self.inline_viewer is not None:
            viewer, self.inline_viewer = self.inline_viewer, None
            viewer.window.destroy()
            self.gallery.master.pack(before=self.footer, fill="both", expand=True)
            self.gallery.focus_set()

    def job(self, kind, work):
        def perform():
            try:
                self.events.put((kind, work()))
            except Exception as error:
                self.events.put(("error", (kind, str(error))))
        self.pool.submit(perform)

    def poll(self):
        try:
            while True:
                kind, value = self.events.get_nowait()
                if kind == "scan":
                    token, folder, photos, folders, dated = value
                    if token == self.scan_id:
                        self.scan_cache[folder] = photos, folders, dated
                        self.scan_cache.move_to_end(folder)
                        while len(self.scan_cache) > 8:
                            self.scan_cache.popitem(last=False)
                        self.photos, self.folders = photos, folders
                        if self.mode == "organize":
                            names = (str(p.relative_to(self.catalog.root)) for p in photos)
                            self.catalog.assets = list(dict.fromkeys([*self.catalog.assets, *names]))
                        self.dates.update({path: stamp for path, (_, stamp) in dated.items()})
                        self.render()
                        if self.restore_position is not None:
                            ratio, selected, _, _ = self.restore_position
                            self.restore_position = None
                            self.restore_gallery_state(ratio, selected)
                        if self.pending_studio and self.pending_studio[0] == token:
                            _, page = self.pending_studio
                            self.pending_studio = None
                            self.show_studio(page)
                elif kind == "cache_cleared":
                    self.busy = False
                    message, error = value
                    self.use_cache_location()
                    message.set(f"清理缓存时遇到问题 · {error}" if error else "缓存已清理。")
                elif kind == "progress":
                    self.status.set(value)
                elif kind == "group":
                    self.busy = False
                    self.group_result(*value)
                elif kind == "merge":
                    self.busy = False
                    self.catalog.groups = value.groups
                    self.catalog.assets = list(dict.fromkeys([*self.catalog.assets, *value.assets]))
                    self.status.set("已更新分组和封面")
                    self.dirty = True
                    self.render(reset=True)
                elif kind == "moved":
                    self.busy = False
                    count, update_error = value
                    self.status.set(f"已移动 {count} 张照片")
                    self.refresh()
                    if update_error:
                        messagebox.showerror("原片已移动，本地记录更新失败", update_error, parent=self.root)
                elif kind == "error":
                    action, error = value
                    if action != "scan":
                        self.busy = False
                    self.status.set(error)
                    if action == "group":
                        self.show_group_panel()
                        self.group_hint.set(f"分组未完成 · {error}")
                    else:
                        messagebox.showerror("操作未完成", error, parent=self.root)
        except Empty:
            self.root.after(60, self.poll)

    def choose_folder(self):
        folder = filedialog.askdirectory(parent=self.root, initialdir=self.directory)
        if folder:
            self.open_folder(Path(folder))

    def open_folder(self, folder):
        if self.busy:
            return
        try:
            folder = folder.expanduser().resolve()
            if not folder.is_dir():
                raise ValueError("这个文件夹不存在。")
        except (OSError, ValueError) as error:
            messagebox.showerror("无法打开文件夹", str(error), parent=self.root)
            return
        self.remember_position()
        self.directory = folder
        self.browse(remember=False)

    def refresh(self):
        self.pending_studio = None
        self.scan_id += 1
        token = self.scan_id
        folder = self.directory if self.mode == "browse" else self.catalog.root
        cached = self.scan_cache.get(folder)
        cached_dates = cached[2] if cached else {}
        if folder != self.scanned_folder:
            self.photos, self.folders = [], []
            self.scanned_folder = folder
            self.gallery.set_sections([], reset=True)
        organized = self.mode == "organize"
        date_sort = self.sort_by.get().startswith("拍摄时间")
        extra = [folder / member for member in self.catalog.assets] if organized else []
        if cached:
            self.photos, self.folders, _ = cached
            if organized:
                names = (str(path.relative_to(folder)) for path in self.photos)
                self.catalog.assets = list(dict.fromkeys([*self.catalog.assets, *names]))
            self.render()
            if self.restore_position is not None:
                ratio, selected, _, _ = self.restore_position
                self.restore_position = None
                self.restore_gallery_state(ratio, selected)
        else:
            self.status.set("正在读取目录")
        def scan():
            photos, folders = scan_folder(folder)
            date_paths = (photos + extra if organized else []) + (folders + photos if date_sort else [])
            dated = cached_dates.copy()
            for path in set(date_paths):
                try:
                    stat = path.stat()
                except OSError:
                    dated.pop(path, None)
                    continue
                version = (stat.st_mtime_ns, stat.st_size)
                if path not in dated or dated[path][0] != version:
                    dated[path] = version, capture_key(path)
            return token, folder, photos, folders, dated
        self.job("scan", scan)

    def restore_gallery_state(self, ratio, selected):
        self.gallery.selected = selected.intersection(self.gallery.order)
        self.gallery.changed()
        self.gallery.after_idle(lambda: self.gallery.scroll("moveto", ratio))

    def browse(self, *, remember=True):
        if self.busy:
            return
        self.close_settings(restore=False)
        self.close_inline()
        if remember:
            self.remember_position()
        self.mode = "browse"
        self.group_id = None
        self.rating_filter = None
        self.load_position(self.directory)
        self.group_panel.pack_forget()
        self.tools.pack_forget()
        self.review_tools.pack_forget()
        self.path.set(str(self.directory))
        self.organize_button.configure(style="TButton")
        self.browse_button.configure(style="Accent.TButton")
        self.refresh()

    def organize(self):
        if self.busy:
            return
        self.close_settings(restore=False)
        if self.catalog is None or self.catalog.root != self.directory:
            if not self.keep_record():
                return
            self.catalog, self.record = Catalog(self.directory), None
            self.dirty = False
        self.remember_position()
        self.enter_organizer()

    def enter_organizer(self):
        self.close_inline()
        try:
            self.catalog.ratings = self.rating_store.load(self.catalog.root, self.catalog.ratings)
        except (OSError, sqlite3.Error) as error:
            messagebox.showerror("无法读取本地评分", str(error), parent=self.root)
        try:
            saved = self.adjustment_store.load(self.catalog.root)
            if saved:
                pairs = {item["path"]: item for item in [*self.catalog.adjustments, *saved]}
                self.catalog.adjustments = list(pairs.values())
                self.catalog.assets = list(dict.fromkeys([
                    *self.catalog.assets, *(item["source"] for item in saved),
                ]))
        except (OSError, sqlite3.Error) as error:
            messagebox.showerror("无法读取本地调整配对", str(error), parent=self.root)
        self.group_panel.pack_forget()
        self.mode, self.group_id = "organize", None
        self.rating_filter = None
        self.load_position(self.catalog.root)
        self.sync_organizer_tools()
        self.path.set(str(self.catalog.root))
        self.browse_button.configure(style="TButton")
        self.organize_button.configure(style="Accent.TButton")
        self.gallery.set_sections([], reset=True)
        self.refresh()

    def keep_record(self):
        if not self.dirty:
            return True
        choice = messagebox.askyesnocancel("分组有修改", "要先保存未保存的分组修改吗？", parent=self.root)
        return choice is False or (choice is True and self.save_record())

    def up(self):
        if self.inline_viewer is not None:
            self.close_inline()
            return
        if self.mode == "organize":
            self.rating_filter = None
            self.group_id = None
            self.render(reset=True)
        elif self.directory.parent != self.directory:
            self.open_folder(self.directory.parent)

    def sort_items(self, items, describe, *, selection=None):
        selection = selection or self.sort_by.get()
        def key(item):
            name, path, kind = describe(item)
            name_key = (name.casefold(), str(path).casefold())
            if selection.startswith("拍摄时间"):
                stamp = self.dates.get(path)
                stamp = stamp if stamp else float("inf")
                if selection.endswith("↓") and stamp != float("inf"):
                    stamp = -stamp
                return (stamp, *name_key)
            if selection == "类型":
                ranks = {"folder": 0, "group": 0, "photo": 1}
                return (ranks[kind], path.suffix.casefold(), *name_key)
            return name_key
        return sorted(items, key=key, reverse=selection == "名称 ↓")

    def order(self, paths):
        return self.sort_items(paths, lambda p: (p.name, p, "photo"))

    def photo_tile(self, path, *, cover=False):
        detail = ""
        if path in self.dates and self.dates[path]:
            detail = datetime.fromtimestamp(self.dates[path]).strftime("%Y-%m-%d %H:%M")
        relative = str(path.relative_to(self.catalog.root)) if self.mode == "organize" else str(path)
        rating = None
        if self.mode == "organize" and self.show_ratings:
            score = self.catalog.ratings.get(relative, 0)
            if self.inline_ratings:
                rating = score
            else:
                detail = ("★" * score + "☆" * (5 - score)) + (" · " + detail if detail else "")
        return Tile("p:" + relative, path.name, detail, path, cover=cover, rating=rating)

    def render(self, *, reset=False):
        self.gallery.single_photo = self.click_mode == "单击"
        self.cover_button.grid_remove()
        self.tools.columnconfigure(self.cover_column, weight=0, uniform="")
        if self.mode == "browse":
            folders = [Tile("f:" + str(p), p.name, "文件夹", kind="folder") for p in self.order(self.folders)]
            tiles = folders + [self.photo_tile(p) for p in self.order(self.photos)]
            self.gallery.set_sections([(None, tiles)], reset=reset)
            self.status.set(f"{len(self.folders)} 个文件夹 · {len(self.photos)} 张照片")
            return
        catalog = self.catalog
        groups = catalog.groups
        owned = {p for g in groups for p in g.members}
        ungrouped = [catalog.root / name for name in catalog.assets
                     if name not in owned and (catalog.root / name).is_file()]
        group = next((g for g in groups if g.id == self.group_id), None)
        headers = {}

        def members_of(g):
            return [self.photo_tile(path, cover=path == catalog.root / g.cover)
                    for path in self.order([catalog.root / name for name in g.members])]

        def versions_of(g):
            return [Tile("a:"+i["path"], "调整版 · "+Path(i["source"]).name, "来源 · "+i["source"],
                         Path(i["path"]), "adjusted") for i in catalog.adjustments if i["source"] in g.members]

        def group_detail(g):
            stamp = self.dates.get(catalog.root / g.cover)
            time = datetime.fromtimestamp(stamp).strftime("%Y-%m-%d %H:%M") if stamp else ""
            return " · ".join(filter(None, (f"{len(g.members)} 张照片", time)))

        if self.grouping_view.get() == "星级分组":
            buckets = [[] for _ in RATINGS]
            for path in self.order([catalog.root / n for n in catalog.assets if (catalog.root / n).is_file()]):
                buckets[catalog.ratings.get(str(path.relative_to(catalog.root)), 0)].append(self.photo_tile(path))
            sections = []
            for score in (5, 4, 3, 2, 1, 0):
                if self.rating_filter is None or self.rating_filter == score:
                    photos = buckets[score]
                    sections.append((f"{score}★ · {RATINGS[score]} · {len(photos)} 张", photos))
            self.gallery.set_sections(sections, reset=reset)
            self.path.set(str(catalog.root) + "  ›  星级分组")
            self.status.set("选择照片后点击星级评分 · 0 星为未评分")
            return
        if group:
            self.tools.columnconfigure(self.cover_column, weight=1, uniform="scene")
            self.cover_button.grid(row=0, column=self.cover_column, sticky="nsew", padx=3)
            self.path.set(f"{catalog.root}  ›  {group.name}")
            title = f"{group.name} · {group_detail(group)}"
            headers[title] = Tile("g:" + group.id, group.name, path=catalog.root / group.cover, kind="group")
            sections = [(title, members_of(group))]
            versions = versions_of(group)
            if versions:
                sections.append(("调整结果", versions))
        else:
            self.group_id = None
            self.path.set(str(catalog.root))
            group_tiles = [
                Tile("g:" + g.id, g.name, group_detail(g), catalog.root / g.cover, "group")
                for g in groups
            ]
            tiles = self.sort_items(group_tiles + [self.photo_tile(p) for p in ungrouped],
                                    lambda tile: (tile.caption, tile.path, tile.kind))
            if self.layout.get() == "列表":
                by_id = {g.id: g for g in groups}
                sections, loose = [], []
                for tile in tiles:
                    if tile.kind == "photo":
                        loose.append(tile)
                        continue
                    if loose:
                        sections.append(("未分组", loose))
                        loose = []
                    listed = by_id[tile.key[2:]]
                    title = f"{listed.name} · {tile.detail}"
                    headers[title] = tile
                    sections.append((title, members_of(listed) + versions_of(listed)))
                if loose:
                    sections.append(("未分组", loose))
            else:
                sections = [(None, tiles)]
            solo = {str(path.relative_to(catalog.root)) for path in ungrouped}
            standalone_versions = [Tile("a:"+i["path"], "调整版 · "+Path(i["source"]).name,
                                        "来源 · "+i["source"], Path(i["path"]), "adjusted")
                                   for i in catalog.adjustments if i["source"] in solo]
            if standalone_versions:
                sections.append(("单张照片的调整结果", standalone_versions))
        self.gallery.set_sections(sections, reset=reset, headers=headers)
        marker = " · 有未保存修改" if self.dirty else ""
        self.status.set(f"{len(groups)} 组 · {len(ungrouped)} 张未分组{marker}")

    def sync_organizer_tools(self):
        self.review_tools.pack(before=self.gallery.master, fill="x")
        if self.grouping_view.get() == "场景分组":
            self.tools.pack(side="left", padx=(22, 0))
        else:
            self.tools.pack_forget()
            self.group_panel.pack_forget()

    def change_grouping_view(self):
        self.close_inline()
        self.sync_organizer_tools()
        self.change_view()

    def change_view(self, _=None):
        self.rating_filter = None
        self.group_id = None
        self.render(reset=True)

    def open_tile(self, tile):
        if self.busy:
            return
        if tile.kind == "rating":
            self.rating_filter = int(tile.key[2:])
            self.render(reset=True)
        elif tile.kind == "folder":
            self.open_folder(Path(tile.key[2:]))
        elif tile.kind == "group":
            self.group_id = tile.key[2:]
            self.render(reset=True)
        else:
            options = {"show_info": self.show_photo_info, "show_focus": self.show_focus_point}
            if self.preview_mode == "新窗口":
                PhotoViewer(self.root, tile.path, self.pool, **options)
            else:
                self.close_inline()
                self.gallery.master.pack_forget()
                self.inline_viewer = PhotoViewer(self.root, tile.path, self.pool, parent=self.root,
                                                 close=self.close_inline, **options)
                self.inline_viewer.window.pack(before=self.footer, fill="both", expand=True)

    def selected_photos(self):
        return [key[2:] for key in self.gallery.order if key in self.gallery.selected and key.startswith("p:")]

    def selected_groups(self):
        return [g for g in self.catalog.groups if "g:" + g.id in self.gallery.selected]

    def change_members(self, members, group_id=None, *, new=False, merging=False):
        if self.busy or self.mode != "organize" or not members:
            return
        from copy import deepcopy
        updated = deepcopy(self.catalog)
        before = {g.id: g.members for g in updated.groups}
        updated.assign(members, group_id, new=new)
        if merging or before.keys() - {g.id for g in updated.groups}:
            updated.renumber_groups()
        self.busy = True
        self.status.set("正在更新分组封面")
        def calculate():
            for group in updated.groups:
                if before.get(group.id) != group.members and not group.manual_cover:
                    group.cover = group.members[0] if len(group.members) == 1 else self.engine.cover(
                        updated.root, group.members,
                        lambda n, total, detail: self.events.put(("progress", detail)))
            return updated
        self.job("merge", calculate)

    def make_group(self):
        self.change_members(self.selected_photos(), new=True)

    def merge_selection(self):
        groups = self.selected_groups()
        photos = self.selected_photos()
        members = photos + [name for group in groups for name in group.members]
        if len(set(members)) < 2 or (len(groups) == 1 and set(members) == set(groups[0].members)):
            messagebox.showinfo("合并", "请选择要合并的照片或分组。", parent=self.root)
            return
        self.merge_members(members, groups[0].id if groups else None)

    def merge_members(self, members, target=None):
        if self.busy or self.mode != "organize":
            return
        if target is not None:
            group = next(g for g in self.catalog.groups if g.id == target)
            members = list(dict.fromkeys([*group.members, *members]))
            if set(members) == set(group.members):
                return
        else:
            members = list(dict.fromkeys(members))
        self.change_members(members, target, new=target is None, merging=True)

    def set_selected_cover(self):
        if self.busy or self.group_id is None:
            return
        group = next((g for g in self.catalog.groups if g.id == self.group_id), None)
        photos = self.selected_photos()
        if group and len(photos) == 1 and photos[0] in group.members:
            self.set_cover(group, photos[0])
        else:
            messagebox.showinfo("设为封面", "请先选中组内的一张照片。", parent=self.root)

    def ungroup(self):
        self.change_members(self.selected_photos())

    def drop(self, tile):
        if self.mode != "organize" or self.grouping_view.get() != "场景分组" or not tile:
            return
        if tile.kind == "group":
            group_id = tile.key[2:]
        else:
            target = next((g for g in self.catalog.groups if tile.key[2:] in g.members), None)
            group_id = target.id if target else None
        if group_id:
            members = self.selected_photos() + [n for g in self.selected_groups() if g.id != group_id for n in g.members]
            if self.selected_groups():
                self.merge_members(members, group_id)
            else:
                self.change_members(members, group_id)

    def context_menu(self, event, tile):
        if self.mode != "organize" or self.busy or tile is None:
            return
        menu = tk.Menu(self.root, tearoff=False, background=CARD, foreground=TEXT)
        photos = self.selected_photos()
        groups = self.selected_groups()
        if photos or groups:
            stars = tk.Menu(menu, tearoff=False, background=CARD, foreground=TEXT)
            for score, title in enumerate(RATINGS):
                stars.add_command(label=f"{score}★ · {title}", command=lambda n=score: self.rate(n))
            menu.add_cascade(label="照片评分", menu=stars)
        if self.grouping_view.get() == "星级分组":
            if menu.index("end") is not None:
                menu.tk_popup(event.x_root, event.y_root)
            return
        if photos:
            menu.add_command(label="从组中取出", command=self.ungroup)
            menu.add_command(label="拆出为新组", command=self.make_group)
            owner = next((g for g in self.catalog.groups if len(photos) == 1 and photos[0] in g.members), None)
            if owner:
                menu.add_command(label="设为封面", command=lambda: self.set_cover(owner, photos[0]))
        if tile.kind == "group":
            active = next(g for g in self.catalog.groups if g.id == tile.key[2:])
            def compare_group():
                self.gallery.selected = {"g:" + active.id}
                self.show_studio("组内选片")
            menu.add_command(label="组内选片", command=compare_group)
            menu.add_command(label="重命名组", command=lambda: self.rename_group(active))
            menu.add_command(label="解散分组", command=lambda: self.change_members(active.members))
            if len(groups) > 1:
                menu.add_command(label="合并所选组到此组", command=lambda: self.merge_members(
                    photos + [n for g in groups if g is not active for n in g.members], active.id))
        source_ids = {g.id for g in groups}
        source_ids.update(g.id for g in self.catalog.groups if set(photos).intersection(g.members))
        destinations = [g for g in self.catalog.groups if g.id not in source_ids]
        if destinations and (photos or groups):
            submenu = tk.Menu(menu, tearoff=False, background=CARD, foreground=TEXT)
            members = photos + [n for g in groups for n in g.members]
            action = self.merge_members if groups else self.change_members
            for group in destinations:
                submenu.add_command(label=group.name, command=lambda g=group: action(members, g.id))
            menu.add_cascade(label="移动到分组" if photos else "合并到分组", menu=submenu)
        if menu.index("end") is not None:
            menu.tk_popup(event.x_root, event.y_root)

    def set_cover(self, group, member):
        group.cover, group.manual_cover, self.dirty = member, True, True
        self.render()

    def rename_group(self, group):
        name = simpledialog.askstring("重命名组", "组名", initialvalue=group.name, parent=self.root)
        if name and name.strip():
            if any(other is not group and other.name.casefold() == name.strip().casefold() for other in self.catalog.groups):
                messagebox.showerror("名称已使用", "请选择不同的组名。", parent=self.root)
                return
            group.name, self.dirty = name.strip(), True
            self.render()

    def build_group_panel(self):
        panel = ttk.Frame(self.root, padding=(20, 0, 20, 10))
        parameters = ttk.Frame(panel)
        parameters.pack(fill="x")
        self.group_threshold = self.group_slider(
            parameters, 0, "相似度阈值", 0.78, "阈值越高，照片越难合并到同组。")
        self.group_weight = self.group_slider(
            parameters, 1, "空间特征权重", 0.40, "权重越高，越重视画面各区域的位置。")
        row = ttk.Frame(panel)
        row.pack(fill="x", pady=(5, 0))
        self.group_devices = {"自动": "auto", "CPU": "cpu", "GPU (CUDA)": "cuda"}
        self.group_device = tk.StringVar(value="自动")
        ttk.Label(row, text="运行设备").pack(side="left", padx=(0, 5))
        Choice(row, self.group_device, tuple(self.group_devices), width=12).pack(side="left")
        ttk.Button(row, text="收起", command=panel.pack_forget).pack(side="right")
        ttk.Button(row, text="开始分组", command=self.start_grouping, style="Accent.TButton").pack(side="right", padx=6)
        self.group_hint = tk.StringVar()
        ttk.Label(panel, textvariable=self.group_hint, style="Muted.TLabel", wraplength=800).pack(anchor="w", pady=(4, 0))
        return panel

    @staticmethod
    def group_slider(parent, row, label, default, hint):
        display = tk.StringVar(master=parent, value=f"{default:.2f}")
        value = tk.DoubleVar(master=parent, value=default)
        ttk.Label(parent, text=label).grid(row=row, column=0, sticky="w", padx=(0, 12), pady=3)
        scale = ttk.Scale(parent, from_=0, to=1, length=170, takefocus=False, variable=value)
        scale.grid(row=row, column=1, sticky="ew")
        entry = ttk.Entry(parent, textvariable=display, width=6, justify="right")
        entry.grid(row=row, column=2, padx=(8, 12), pady=3)
        ttk.Label(parent, text=hint, style="Muted.TLabel").grid(row=row, column=3, sticky="w")

        def sync_slider(*_):
            try:
                number = float(display.get())
            except ValueError:
                return
            if 0 <= number <= 1:
                value.set(number)

        def commit_entry(_):
            try:
                number = float(display.get())
            except ValueError:
                return
            if 0 <= number <= 1:
                display.set(f"{number:.2f}")

        def set_from_pointer(event):
            display.set(f"{scale.get(event.x, event.y):.2f}")
            return "break"

        display.trace_add("write", sync_slider)
        scale.bind("<ButtonPress-1>", set_from_pointer)
        scale.bind("<B1-Motion>", set_from_pointer)
        entry.bind("<Return>", commit_entry)
        entry.bind("<FocusOut>", commit_entry)
        return display

    def group_paths(self):
        root = self.catalog.root
        photos, _ = scan_folder(root)
        paths = dict.fromkeys([*photos, *(root / n for n in self.catalog.assets)])
        return self.order([p for p in paths if p.suffix.lower() in MODEL_FORMATS and p.is_file()])

    def show_group_panel(self):
        self.close_inline()
        self.group_panel.pack(after=self.review_tools, fill="x")

    def auto_group(self):
        if self.busy or self.mode != "organize":
            return
        if self.group_panel.winfo_manager():
            self.group_panel.pack_forget()
            return
        self.show_group_panel()
        self.group_hint.set("重新分组会替换当前的分组及封面 · 自动模式优先使用 GPU")

    def start_grouping(self):
        if self.busy or self.mode != "organize":
            return
        try:
            t, w = float(self.group_threshold.get()), float(self.group_weight.get())
            if not 0 <= t <= 1 or not 0 <= w <= 1:
                raise ValueError
        except ValueError:
            self.group_hint.set("请输入 0 到 1 之间的相似度阈值和空间特征权重。")
            return
        t, w = round(t, 2), round(w, 2)
        self.group_threshold.set(f"{t:.2f}")
        self.group_weight.set(f"{w:.2f}")
        try:
            paths = self.group_paths()
        except OSError as error:
            self.group_hint.set(f"无法读取照片目录 · {error}")
            return
        if len(paths) < 2:
            self.group_hint.set("至少需要两张 JPEG、PNG 或 WebP 照片。")
            return
        if not messagebox.askyesno(
            "确认重新分组",
            f"重新分析全部 {len(paths)} 张支持的照片？成功后将替换当前分组及封面。原始照片会留在原处。",
            parent=self.root,
        ):
            return
        selected_device = self.group_devices[self.group_device.get()]
        root = self.catalog.root
        self.group_panel.pack_forget()
        self.busy = True
        self.status.set(f"正在分析 {len(paths)} 张照片")
        def calculate():
            groups, skipped = self.engine.group(root, paths, t, w,
                lambda count, total, detail: self.events.put(("progress", detail)), device=selected_device)
            dates = {p: capture_key(p) for p in paths if p not in self.dates}
            return groups, skipped, paths, dates
        self.job("group", calculate)

    def group_result(self, groups, skipped, paths, dates):
        self.catalog.groups = groups
        self.catalog.renumber_groups()
        self.catalog.assets = list(dict.fromkeys([*self.catalog.assets,
                                                 *(str(p.relative_to(self.catalog.root)) for p in paths)]))
        self.dates.update(dates)
        self.dirty = True
        self.group_id = None
        self.render(reset=True)
        self.status.set(f"重新分组完成 · {len(groups)} 组 · 无法读取 {skipped} 张 · 有未保存修改")

    def save_record(self):
        if not self.catalog or self.busy:
            return False
        folder_name = self.catalog.root.name or self.catalog.root.drive[:1] or "根目录"
        selected = filedialog.asksaveasfilename(parent=self.root, defaultextension=".json",
                   initialdir=self.record.parent if self.record else self.catalog.root,
                   initialfile=f"照片分组-{folder_name}.json",
                   filetypes=[("照片分组记录", "*.json")])
        if not selected:
            return False
        if Path(selected).suffix.lower() != ".json":
            messagebox.showerror("文件类型无效", "分组记录请保存为 .json 文件。", parent=self.root)
            return False
        try:
            self.catalog.save(Path(selected))
        except OSError as error:
            messagebox.showerror("保存失败", str(error), parent=self.root)
            return False
        self.record, self.dirty = Path(selected), False
        self.status.set(f"已保存分组记录  {self.record.name}")
        return True

    def load_record(self):
        if self.busy or not self.keep_record():
            return
        selected = filedialog.askopenfilename(parent=self.root, initialdir=self.directory,
                                              filetypes=[("照片分组记录", "*.json")])
        if not selected:
            return
        try:
            catalog = Catalog.load(Path(selected))
        except (OSError, KeyError, TypeError, ValueError) as error:
            messagebox.showerror("无法加载分组", str(error), parent=self.root)
            return
        self.catalog, self.record, self.dirty = catalog, Path(selected), False
        self.directory = catalog.root
        self.enter_organizer()

    def apply(self):
        if self.busy or not self.catalog:
            return
        try:
            plan = self.catalog.move_plan()
        except (OSError, ValueError) as error:
            messagebox.showerror("无法整理文件", str(error), parent=self.root)
            return
        if not plan:
            messagebox.showinfo("应用到文件夹", "没有需要移动的照片。", parent=self.root)
            return
        preview = tk.Toplevel(self.root)
        preview.title("预览实际文件移动")
        preview.geometry("860x480")
        preview.transient(self.root)
        preview.grab_set()
        label = f"将移动 {len(plan)} 张原片。"
        if self.record:
            label += f" 同时更新记录 {self.record.name}。"
        ttk.Label(preview, text=label, padding=12).pack(anchor="w")
        frame = ttk.Frame(preview, padding=(12, 0))
        frame.pack(fill="both", expand=True)
        view = tk.Text(frame, background=CARD, foreground=TEXT, wrap="none", height=15)
        scroll = ttk.Scrollbar(frame, command=view.yview)
        view.configure(yscrollcommand=scroll.set)
        scroll.pack(side="right", fill="y")
        view.pack(side="left", fill="both", expand=True)
        root = self.catalog.root
        view.insert("1.0", "\n".join(f"{a.relative_to(root)}   →   {b.relative_to(root)}" for a, b in plan))
        view.configure(state="disabled")
        footer = ttk.Frame(preview, padding=12)
        footer.pack(fill="x")
        ttk.Button(footer, text="取消", command=preview.destroy).pack(side="right")
        def confirm():
            preview.destroy()
            self.busy = True
            self.status.set("正在移动原片")
            catalog, record = self.catalog, self.record
            def move():
                catalog.apply_moves(plan, record)
                replacements = {str(a.relative_to(catalog.root)): str(b.relative_to(catalog.root))
                                for a, b in plan}
                errors = []
                for store in (self.rating_store, self.adjustment_store):
                    try:
                        store.move(catalog.root, replacements)
                    except (OSError, sqlite3.Error) as error:
                        errors.append(str(error))
                return len(plan), "\n".join(errors)
            self.job("moved", move)
        ttk.Button(footer, text="确认移动原片", command=confirm, style="Accent.TButton").pack(side="right", padx=8)

    def close(self):
        if self.busy:
            self.status.set("操作仍在运行，完成后可以关闭。")
            return
        if self.keep_record():
            self.gallery.close()
            self.pool.shutdown(wait=False, cancel_futures=True)
            self.preview_pool.shutdown(wait=False, cancel_futures=True)
            self.root.destroy()


def main():
    window = tk.Tk()
    PhotoManager(window)
    window.mainloop()
