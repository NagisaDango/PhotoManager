"""Local photo browser and composition-group workspace."""
from .export_templates import PREVIEW_OPTIMIZATIONS
from photomanager.ui.drawn_controls import RoundedEntry, CanvasScale, CanvasScrollbar, bind_numeric_scrub, slider_input
from concurrent.futures import ThreadPoolExecutor
from collections import OrderedDict
from contextlib import ExitStack, suppress
from dataclasses import replace
from datetime import datetime
import json
import math
import os
import sqlite3
from time import time_ns
from pathlib import Path
from queue import Empty, Queue
import tkinter as tk
from photomanager.ui.popup import PopupWindow
from tempfile import NamedTemporaryFile
from tkinter import filedialog, messagebox, simpledialog, ttk

from PIL import Image, ImageOps, ImageTk

from photomanager.domain.catalog import Catalog, FORMATS
from photomanager.domain.photo_source import AUTO_FORMAT, PhotoSource, SOURCE_MODES, asset_name, detect_format, scan_source
from photomanager.ui.photo_source import choose_dual_source, require_photos
from photomanager.ui.directory_sync import show_write_preview
from photomanager.ui.popup import Tooltip
from photomanager.storage.directory_write import DirectoryWrite
from photomanager.storage.folder_watch import FolderWatch
from photomanager.vision.photo_decode import JPEG_FORMATS, RAW_FORMATS
from photomanager.vision.composition import CompositionEngine
from photomanager.ui.icons import draw_icon
from photomanager.ui.controls import Choice, RoundedAction, SegmentedSwitch
from photomanager.ui.folder_tree import FolderTree
from photomanager.ui.native_folder_tree import NativeFolderTree
from photomanager.ui.dpi import (
    create_root, layout_font, layout_pixels, layout_units, refresh_layout_units, window_dpi, window_size,
)
from photomanager.ui.badges import COVER_STYLES
from photomanager.ui.gallery import Gallery, Tile, BG, CARD, LINE, TEXT, MUTED, ACCENT
from photomanager.ui.recommendation_gallery import RecommendationGallery, RecommendationTile
from photomanager.ui.recommendation_sort import RecommendationSort, sort_known
from photomanager.ui import gallery as gallery_styles
from photomanager.ui.studio import PreviewCache, Studio, RATINGS
from photomanager.ui.component_styles import apply_component_theme
from photomanager.ui.theme import THEMES
from photomanager.storage.paths import data_dir
from photomanager.storage.cache import clear_abandoned_temporary_files, clear_database, copy_caches
from photomanager.storage.ratings import RatingStore
from photomanager.storage.session import WorkspaceSession
from photomanager.storage.adjustments import AdjustmentStore
from photomanager.storage.pilgrimage import (
    PilgrimagePreferences, PilgrimageStore, catalog_key, clear_recommendations,
    latest_clear_batch, manage_all_catalogs,
)
from photomanager.storage.thumbnails import ThumbnailCache
from photomanager.ui.viewer import PhotoViewer
from photomanager.vision.dino import FORMATS as MODEL_FORMATS


SORT_OPTIONS = ("名称 ↑", "名称 ↓", "拍摄时间 ↑", "拍摄时间 ↓", "类型")
SETTINGS = data_dir() / "settings.json"


PREFERENCES = (
    ("default_maximized", "default_maximized", "默认最大化窗口", False, None),
    ("theme", "theme", "界面风格", next(iter(THEMES)), tuple(THEMES)),
    ("folder_tree_style", "folder_tree_style", "浏览页文件夹树", "程序内置", ("程序内置", "Windows 原生")),
    ("click", "click_mode", "查看原图的手势", "双击", ("单击", "双击")),
    ("preview", "preview_mode", "原图打开位置", "新窗口", ("新窗口", "程序内")),
    ("float_photo_strip", "float_photo_strip", "原图缩略图条悬浮", False, None),
    ("show_info", "show_photo_info", "显示拍摄信息", True, None),
    ("show_focus", "show_focus_point", "显示对焦点", False, None),
    ("adjustment_location", "adjustment_location", "实时对比与调整", "程序内", ("程序内", "弹窗")),
    ("points_location", "points_location", "手动选点", "程序内", ("程序内", "弹窗")),
    ("cover_style", "cover_style", "封面标记", "皇冠", COVER_STYLES),
    ("show_photo_names", "show_photo_names", "显示照片文件名", True, None),
    ("show_ratings", "show_ratings", "显示照片评分信息", True, None),
    ("inline_ratings", "inline_ratings", "在缩略图下显示评分星星", True, None),
    ("confirm_group_ratings", "confirm_group_ratings", "整组评分前确认", True, None),
) + tuple((key, key, label, True, None) for key, label in PREVIEW_OPTIMIZATIONS)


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


class PhotoManager:
    def __init__(self, root):
        self.root = root
        self.layout_dpi = window_dpi(root)
        icon = Path(__file__).resolve().parents[1] / "assets" / "dango.png"
        if icon.is_file():
            with Image.open(icon) as original:
                preview = ImageOps.contain(original, (128, 128), Image.Resampling.LANCZOS)
                self.window_icon = ImageTk.PhotoImage(preview, master=root)
            root.iconphoto(True, self.window_icon)
        self.root.title("照片管理")
        width, height = window_size(root, 1240, 810)
        self.root.geometry(f"{width}x{height}")
        self.root.minsize(*window_size(root, 880, 570))
        self.read_settings()
        self.root.state("zoomed" if self.default_maximized else "normal")
        self.style()
        self.directory = Path.home()
        self.photo_sources = {}
        self.single_source_view = None
        self.browse_pairs = {}
        self.source_summary = ""
        self.photos, self.folders = [], []
        self.scanned_folder = None
        self.scan_cache = OrderedDict()
        self.catalog = self.record = None
        self.group_id = None
        self.mode = "browse"
        self.dirty = self.busy = False
        self.template_leave_handler = None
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
        self.scan_future = None
        self.folder_watch = FolderWatch()
        self.loaded_catalog = None
        self.pending_studio = None
        self.sort_by = tk.StringVar(value="拍摄时间 ↑")
        self.inline_viewer = None
        self.inline_base_path = None
        self.inline_group_panel = False
        self.settings_page = None
        self.preferences_open = False
        self.suspended_page = None
        self.rating_filter = None
        self.studio_state = {}
        self.studio_pages = {}
        self.pilgrimage_stores = {}
        self.pilgrimage_preferences = None
        self.pilgrimage_page = None
        self.cropped_export_references = set()
        self.studio_catalog = None
        self.studio_preload = None
        self.workspace_docks = {}
        self.page_positions = {}
        self.restore_position = None
        self.grouping_view = tk.StringVar(value="场景分组")
        self.layout = tk.StringVar(value="列表")
        self.organizer_expansions = {}
        self.path = tk.StringVar(value=str(self.directory))
        self.status = tk.StringVar()
        self.selection = tk.StringVar(value="")

        header = ttk.Frame(root, padding=layout_units((16, 0)))
        header.pack(fill="x")
        ttk.Separator(root, style="Design.TSeparator").pack(fill="x")
        ttk.Label(header, text="照片管理", style="Title.TLabel").pack(side="left", padx=layout_units((0, 18)))
        self.browse_button = RoundedAction(header, text="浏览", command=self.browse, style="Design.Tab.TButton")
        self.browse_button.pack(side="left")
        self.organize_button = RoundedAction(header, text="整理", command=self.organize, style="Design.Tab.TButton")
        self.organize_button.pack(side="left", padx=layout_units(4))
        self.studio_tabs = {}
        for title in ("巡礼", "导出"):
            button = RoundedAction(header, text=title, command=lambda name=title: self.show_studio(name),
                                style="Design.Tab.TButton")
            button.pack(side="left", padx=layout_units(3))
            self.studio_tabs[title] = button
        settings = self.icon_button(header, "\ue713", "设置", self.show_settings)
        settings.pack(side="right")
        self.template_navigation = (self.browse_button, self.organize_button, self.studio_tabs["巡礼"],
                                    settings.winfo_children()[0])

        self.gallery_page = ttk.Frame(root)
        self.gallery_page.pack(fill="both", expand=True)
        toolbar_inset = 16
        self.nav = ttk.Frame(self.gallery_page, padding=layout_units((toolbar_inset, 5)))
        self.nav.pack(fill="x")
        nav = ttk.Frame(self.nav)
        nav.pack(fill="x")
        self.path_toolbar = nav
        self.source_mode = tk.StringVar(master=root, value="格式")
        format_slot = ttk.Frame(nav)
        format_slot.pack(side="left", padx=layout_units((0, 8)))
        ttk.Label(format_slot, width=16).grid(row=0, column=0, sticky="ew")
        self.source_choice = Choice(format_slot, self.source_mode, SOURCE_MODES, self.change_source, width=12,
                                    option_enabled=self.source_option_enabled)
        self.source_choice.grid(row=0, column=0, sticky="ew")
        paths = ttk.Frame(nav)
        paths.pack(side="left", fill="x", expand=True)
        self.single_address = nav = ttk.Frame(paths)
        nav.pack(fill="x")
        self.up_button = self.icon_button(nav, "\ue74a", "上一级", self.up)
        self.up_button.pack(side="left", padx=layout_units((0, 8)))
        location = self.address_entry = RoundedEntry(nav, textvariable=self.path)
        location.pack(side="left", fill="x", expand=True)
        location.bind("<Return>", lambda _: self.open_folder(Path(self.path.get().strip('" '))))
        self.icon_button(nav, "\ue72c", "刷新", self.refresh_browser).pack(side="left", padx=layout_units((6, 4)))
        self.folder_button = self.icon_button(nav, "\ue838", "选择文件夹", self.choose_folder)
        self.folder_button.pack(side="left")

        self.dual_address = ttk.Frame(paths)
        self.source_paths = {}
        for kind in ("JPEG", "RAW"):
            row = ttk.Frame(self.dual_address)
            row.pack(fill="x", pady=layout_units(1))
            value = self.source_paths[kind] = tk.StringVar(master=root)
            self.icon_button(row, "", "上一级", lambda v=value: self.open_folder(Path(v.get()).parent)).pack(side="left")
            ttk.Label(row, text=kind, width=5).pack(side="left")
            entry = RoundedEntry(row, textvariable=value)
            entry.pack(side="left", expand=True, fill="x")
            entry.bind("<Return>", lambda _, k=kind, v=value: self.replace_source_directory(k, v.get()))
            self.icon_button(row, "", "刷新关联目录", self.refresh_browser).pack(side="left", padx=layout_units((6, 4)))
            self.icon_button(row, "", "选择文件夹", lambda k=kind: self.replace_source_directory(k)).pack(side="left")
        self.source_warning = ttk.Frame(self.nav)
        self.warning_label = ttk.Label(self.source_warning)
        self.warning_label.pack(side="left")
        RoundedAction(self.source_warning, text="重新指定目录", command=lambda: self.replace_source_directory(
            self.missing_source)).pack(side="right")
        nav = self.path_toolbar

        self.directory_stats = tk.StringVar(master=root, value="0 个文件夹 · 0 张照片")
        self.browser_toolbar = ttk.Frame(self.nav)
        self.browser_toolbar.pack(fill="x", after=nav, pady=layout_units((7, 1)))
        tree_slot = self.tree_slot = ttk.Frame(self.browser_toolbar)
        tree_slot.pack(side="left", padx=layout_units((0, 6)))
        tree_slot.pack_propagate(False)
        def size_tree_slot(_=None):
            size = max(26, tree_slot.winfo_pixels("24p"))
            tree_slot.configure(width=size, height=size)
        size_tree_slot()
        tree_slot.bind("<<LayoutDpiChanged>>", size_tree_slot)
        ttk.Label(self.browser_toolbar, textvariable=self.directory_stats, style="Muted.TLabel").pack(
            side="left", padx=layout_units((0, 8)))
        self.thumbnail_size = tk.DoubleVar(master=root, value=1)
        self.thumbnail_slider = self.add_gallery_display_controls(self.browser_toolbar)
        browser_feedback = ttk.Label(self.browser_toolbar, style="Muted.TLabel")

        self.gallery_panes = {mode: ttk.Frame(self.gallery_page) for mode in ("browse", "organize")}
        self.review_tools = ttk.Frame(self.gallery_panes["organize"], padding=layout_units((toolbar_inset, 2, toolbar_inset, 6)))
        toolbar = ttk.Frame(self.review_tools)
        toolbar.pack(fill="x")
        self.group_breadcrumb = ttk.Frame(self.review_tools)
        RoundedAction(self.group_breadcrumb, text="← 全部分组", command=self.up, width=-1).pack(side="left")
        self.group_breadcrumb_label = ttk.Label(self.group_breadcrumb)
        self.group_breadcrumb_label.pack(side="left", padx=layout_units((8, 0)))
        toolbar.columnconfigure(2, weight=1)
        operations = ttk.Frame(toolbar)
        operations.grid(row=0, column=0, sticky="w")
        metrics = ttk.Frame(toolbar)
        metrics.grid(row=0, column=1, sticky="w", padx=layout_units((10, 0)))
        stats = ttk.Label(metrics, textvariable=self.directory_stats, style="Muted.TLabel")
        stats.pack(side="left")
        organizer_feedback = ttk.Label(metrics, style="Muted.TLabel")

        def feedback_text():
            return " · ".join(filter(None, (self.status.get(), self.selection.get())))

        def show_gallery_feedback(*_):
            message = feedback_text()
            organizing = self.mode == "organize"
            active, inactive = ((organizer_feedback, browser_feedback) if organizing
                                else (browser_feedback, organizer_feedback))
            inactive.pack_forget()
            if not message:
                active.pack_forget()
                return
            if organizing and len(message) > 30:
                message = message[:29] + "…"
            active.configure(text=" · " + message)
            if not active.winfo_manager():
                placement = {"after": stats} if organizing else {}
                active.pack(side="left", **placement)

        for label in (browser_feedback, organizer_feedback):
            tip = Tooltip(label)
            label.bind("<Enter>", lambda _, tooltip=tip: tooltip.set(feedback_text()), add=True)
        self.show_gallery_feedback = show_gallery_feedback
        self.status.trace_add("write", show_gallery_feedback)
        self.selection.trace_add("write", show_gallery_feedback)
        display = ttk.Frame(toolbar)
        display.grid(row=0, column=3, sticky="e")
        self.organizer_thumbnail_slider = self.add_gallery_display_controls(display, organizer=True)
        mode_picker = self.organizer_group_switch = SegmentedSwitch(
            operations, ("场景分组", "星级分组"), self.select_grouping_view)
        mode_picker.pack(side="left")
        self.group_separator = ttk.Separator(operations, orient="vertical", style="Design.TSeparator")
        self.group_progress = ttk.Frame(metrics)
        self.group_progress.columnconfigure(1, weight=1)
        self.group_progress_label = ttk.Label(self.group_progress, style="Muted.TLabel")
        self.group_progress_label.grid(row=0, column=0, sticky="w")
        self.group_progress_count = ttk.Label(self.group_progress, style="Muted.TLabel")
        self.group_progress_count.grid(row=0, column=1, sticky="e")
        self.group_progress_bar = ttk.Progressbar(self.group_progress, maximum=1,
                                                  length=layout_units(132), orient="horizontal")
        self.group_progress_bar.grid(row=1, column=0, columnspan=2, sticky="ew")
        self.tools = ttk.Frame(operations)
        actions = (("自动分组", self.auto_group),
                   ("合并", self.merge_selection), ("移出分组", self.ungroup),
                   ("组内选片", lambda: self.show_studio("组内选片")),
                   ("分组存档  ▼", self.group_archive_menu))
        self.group_actions = {}
        for column, (title, action) in enumerate(actions, 1):
            style = "Scene.Primary.TButton" if column == 1 else "Scene.Ghost.TButton"
            button = RoundedAction(self.tools, text=title, command=action, style=style, width=-1)
            button.grid(row=0, column=column, sticky="nsew", padx=layout_units(2))
            self.group_actions[title] = button
        separator = ttk.Separator(self.tools, orient="vertical", style="Design.TSeparator")
        separator.grid(row=0, column=len(actions) + 1, sticky="ns",
                       padx=layout_units(6), pady=layout_units(5))
        self.directory_sync_button = RoundedAction(
            self.tools, text="目录同步  ▼", command=self.directory_sync_menu,
            style="Scene.Primary.TButton", width=-1)
        self.directory_sync_button.grid(row=0, column=len(actions) + 2, sticky="nsew", padx=layout_units(2))
        def fit_review_toolbar(_=None):
            px = layout_pixels(toolbar)
            actions_width = mode_picker.winfo_reqwidth()
            if self.tools.winfo_manager():
                actions_width += self.tools.winfo_reqwidth() + px(14)
            rating_width = self.rating_tools.winfo_reqwidth() + px(8) if self.organizer_rating_visible else 0
            available = toolbar.winfo_width()
            required = actions_width + stats.winfo_reqwidth() + display.winfo_reqwidth() + px(280)
            if self.browser_toolbar.winfo_manager():
                review_width = self.browser_toolbar.winfo_width()
                extra = display.winfo_reqheight() + px(3) if review_width < required else 0
                if getattr(self.browser_toolbar, "reserved_height", None) != extra:
                    self.browser_toolbar.reserved_height = extra
                    self.browser_toolbar.pack_configure(pady=(layout_units(7), px(1) + extra))
            wrap = available < required
            inline_rating = self.organizer_rating_visible and rating_width <= available - (
                actions_width if wrap else required)
            rating_layout = "inline" if inline_rating else "below" if self.organizer_rating_visible else None
            if getattr(toolbar, "rating_layout", None) != rating_layout:
                toolbar.rating_layout = rating_layout
                if self.rating_tools.winfo_manager() == "pack":
                    self.rating_tools.pack_forget()
                elif self.rating_tools.winfo_manager() == "grid":
                    self.rating_tools.grid_remove()
                if inline_rating:
                    self.rating_tools.pack(in_=operations, side="left", padx=layout_units((8, 0)))
                elif rating_layout == "below":
                    self.rating_tools.grid(row=2, column=0, columnspan=4, sticky="w", pady=layout_units((4, 0)))
            if getattr(toolbar, "wrapped", None) != wrap:
                toolbar.wrapped = wrap
                operations.grid_configure(columnspan=4 if wrap else 1)
                metrics.grid_configure(row=1 if wrap else 0, column=0 if wrap else 1, padx=layout_units(0 if wrap else 10))
                display.grid_configure(row=1 if wrap else 0, pady=layout_units((3, 0) if wrap else 0))

        for widget in (toolbar, operations, metrics, display, self.browser_toolbar):
            widget.bind("<Configure>", fit_review_toolbar, add=True)
        self.cover_column = len(actions) + 1
        self.organizer_rating_visible = False
        self.rating_tools = ttk.Frame(toolbar)
        self.fit_review_toolbar = fit_review_toolbar
        ttk.Label(self.rating_tools, text="照片评分").pack(side="left", padx=layout_units((12, 4)))
        for score in range(6):
            RoundedAction(self.rating_tools, text=str(score) + "★", width=3,
                       command=lambda n=score: self.rate(n)).pack(side="left", padx=layout_units(1))
        self.cover_button = RoundedAction(self.tools, text="设为封面", command=self.set_selected_cover,
                                       style="Scene.TButton", width=-1)
        self.group_separator.pack(side="left", fill="y", padx=layout_units(6), pady=layout_units(5))
        self.tools.pack(side="left")
        self.group_panel = self.build_group_panel()

        self.gallery_bodies = {}
        for mode, pane in self.gallery_panes.items():
            body = ttk.Frame(pane, padding=layout_units((16, 0)), style="Design.Bg.TFrame")
            body.pack(fill="both", expand=True)
            self.gallery_bodies[mode] = body
        body = self.gallery_bodies["browse"]
        self.gallery_panes["browse"].pack(fill="both", expand=True)
        self.tree_width = 240
        self.tree_visible = True
        self.tree_panel = ttk.Frame(body, width=layout_units(self.tree_width))
        self.tree_panel.pack_propagate(False)
        self.tree_divider = ttk.Frame(body, width=layout_units(6), cursor="sb_h_double_arrow")
        self.tree_divider.bind("<B1-Motion>", self.resize_tree)
        self.tree_toggle = self.icon_button(tree_slot, "\ue8a0", "显示或隐藏文件夹树", self.toggle_tree)
        self.tree_toggle.winfo_children()[0].state(["selected"])
        self.folder_tree = FolderTree(self.tree_panel, self.open_folder, lambda: self.directory)
        self.browser_tree = self.folder_tree
        self.native_tree = None
        self.native_tree_unavailable = False
        self.galleries = {}
        self.gallery_views = {}
        self.gallery = self.gallery_for("browse")
        self.tree_location = None

        self.root.protocol("WM_DELETE_WINDOW", self.close)
        self.root.bind("<Escape>", lambda _: self.close_settings() if self.settings_page else self.close_inline())
        self.root.bind("<Control-s>", lambda _: self.save_record() if self.catalog else None)
        self.root.bind("<KeyPress>", self.inline_rating_key, add=True)
        self.poll_task = self.root.after(60, self.poll)
        self.restore_session()

    def restore_session(self):
        session = WorkspaceSession.load(SETTINGS.with_name("session.json"))
        if session is not None:
            self.workspace_docks = {key: value for key, value in session.docks.items()
                                    if key in ("调整", "对比图") and isinstance(value, dict)}
        if session is not None:
            self.photo_sources = session.sources
            self.directory = next((Path(key) for key in self.photo_sources
                                   if self.photo_source(Path(key)).raw_folder == session.folder), session.folder)
            source = self.photo_source(self.directory)
            snapshot = self.workspace_snapshot(self.directory, source)
            for path in dict.fromkeys((snapshot, session.record)):
                if path is None:
                    continue
                try:
                    catalog = Catalog.load(path)
                except (OSError, KeyError, TypeError, ValueError):
                    continue
                if catalog.root != self.directory or (source.mode != AUTO_FORMAT and catalog.source != source):
                    continue
                self.catalog, self.record = catalog, session.record
                self.photo_sources.setdefault(str(catalog.root), catalog.source.serialize())
                if any(group.id == session.group_id for group in catalog.groups):
                    self.page_positions["organize", self.directory] = (0, set(), session.group_id, None)
                if session.organized:
                    self.enter_organizer()
                    return
                break
        self.browse(remember=False)

    def save_session(self, *, required=False):
        record, group_id = None, None
        if self.catalog is not None and self.catalog.root == self.directory:
            record = self.record
            if self.mode == "organize":
                group_id = self.group_id
            else:
                previous = self.page_positions.get(("organize", self.directory))
                if previous is not None:
                    group_id = previous[2]
        if self.photo_sources.get(str(self.directory), {}).get("state") == "temporary":
            record = None
        session = WorkspaceSession(self.directory, record, self.mode == "organize", group_id,
                                   {k: v for k, v in self.photo_sources.items()
                                    if v.get("state") != "temporary"}, self.workspace_docks)
        try:
            session.save(SETTINGS.with_name("session.json"))
        except OSError:
            # Workspace history is optional when the local profile cannot be written.
            if required:
                raise

    @staticmethod
    def icon_button(parent, glyph, label, command):
        frame = ttk.Frame(parent)

        def resize(_=None):
            side = max(26, parent.winfo_pixels("24p"))
            frame.configure(width=side, height=side)

        resize()
        frame.bind("<<LayoutDpiChanged>>", resize)
        frame.pack_propagate(False)
        button = RoundedAction(frame, text=glyph, style="Nav.Icon.TButton", command=command)
        button.pack(fill="both", expand=True)
        tooltip = Tooltip(button)
        button.bind("<Enter>", lambda _: tooltip.set(label), add=True)
        return frame

    def style(self):
        global BG, CARD, LINE, TEXT, MUTED, ACCENT
        palette = THEMES[self.theme]
        BG, CARD, LINE = palette.background, palette.surface, palette.border
        TEXT, MUTED, ACCENT, emphasis = palette.text, palette.muted, palette.accent, palette.selected
        gallery_styles.BG, gallery_styles.CARD, gallery_styles.LINE = BG, CARD, LINE
        gallery_styles.TEXT, gallery_styles.MUTED, gallery_styles.ACCENT = TEXT, MUTED, ACCENT
        self.root.configure(background=BG)
        components = apply_component_theme(self.root, palette)
        native_tree = getattr(self, "native_tree", None)
        if native_tree is not None:
            native_tree.set_theme(dark=not palette.light)
        self.root.option_add("*TCombobox*Listbox.background", CARD)
        self.root.option_add("*TCombobox*Listbox.foreground", TEXT)
        self.root.option_add("*TCombobox*Listbox.selectBackground", emphasis)
        for option, color in (("background", components.palette["Menu"]), ("foreground", TEXT),
                              ("activeBackground", palette.hover), ("activeForeground", TEXT),
                              ("disabledForeground", palette.disabled)):
            self.root.option_add(f"*Menu.{option}", color)

    def update_display_scale(self):
        dpi = window_dpi(self.root)
        if not dpi or dpi == self.layout_dpi:
            return
        self.layout_dpi = dpi
        self.root.tk.call("tk", "scaling", dpi / 72)
        self.root.minsize(*window_size(self.root, 880, 570))
        self.style()
        refresh_layout_units(self.root)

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
        if "default_maximized" not in saved and "default_fullscreen" in saved:
            saved["default_maximized"] = saved["default_fullscreen"]
        folder = saved.get("cache_folder")
        self.cache_folder = folder if isinstance(folder, str) and Path(folder).is_absolute() else ""
        for key, attr, _, default, choices in PREFERENCES:
            value = saved.get(key, default)
            valid = value in choices if choices else isinstance(value, bool)
            setattr(self, attr, value if valid else default)

    def gallery_for(self, mode):
        gallery = self.galleries.get(mode)
        if gallery is None:
            body = self.gallery_bodies[mode]
            gallery_type = RecommendationGallery if mode == "organize" else Gallery
            gallery = gallery_type(body, self.open_tile, self.context_menu, self.drop,
                                   self.update_selection, self.thumbnails, fit_columns=True)
            if mode == "organize":
                gallery.on_toggle_folder = self.toggle_organizer_folder
                gallery.select_folder_on_menu = True
            gallery.on_rating = self.rate_tile
            gallery.set_cover_style(self.cover_style)
            gallery.pack(side="left", fill="both", expand=True)
            scrollbar = CanvasScrollbar(body, orient="vertical", always_large=True,
                                      command=gallery.scroll)

            gallery.configure(yscrollcommand=scrollbar.set_auto)
            self.galleries[mode] = gallery
        return gallery

    def activate_gallery(self, mode, *, mount=True):
        target = self.gallery_for(mode)
        if target is not self.gallery:
            self.gallery.master.master.pack_forget()
            self.gallery = target
        if mount:
            self.mount_gallery_pane()

    def mount_gallery_pane(self):
        pane = self.gallery_panes[self.mode]
        if not pane.winfo_manager():
            pane.pack(fill="both", expand=True)

    def gallery_key(self):
        folder = self.directory if self.mode == "browse" else self.catalog.root
        catalog = self.catalog if self.mode == "organize" else None
        content = None if catalog is None else (
            tuple((group.id, group.name, group.cover, tuple(group.members)) for group in catalog.groups),
            tuple(catalog.assets), tuple(catalog.ratings.items()), tuple(catalog.pairs.items()),
            tuple((item["source"], item["path"]) for item in catalog.adjustments),
        )
        return (folder, self.scan_cache.get(folder), self.sort_by.get(), self.grouping_view.get(),
                self.layout.get(), self.group_id, self.rating_filter, self.show_photo_names,
                self.show_ratings, self.inline_ratings, self.dirty, content)

    def use_cache_location(self):
        self.thumbnails.enabled = False
        self.thumbnails = ThumbnailCache(self.cache_location / "thumbnails.sqlite3")
        self.engine.cache = self.cache_location / "features.sqlite3"
        for gallery in self.galleries.values():
            gallery.thumbnails = self.thumbnails
            for future in gallery.pending.values():
                future.cancel()
            gallery.pending.clear()
            gallery.cache.clear()
            gallery.display_cache.clear()
            gallery.schedule()
        self.previews.entries.clear()

    def clear_runtime_caches(self):
        self.previews.entries.clear()
        for gallery in self.galleries.values():
            gallery.cache.clear()
            gallery.display_cache.clear()
        if self.pilgrimage_page is not None:
            for gallery in (self.pilgrimage_page.recommendations, self.pilgrimage_page.shots,
                            self.pilgrimage_page.right_gallery):
                gallery.cache.clear()
                gallery.display_cache.clear()
        for folder in tuple(self.scan_cache):
            if folder != self.directory:
                self.scan_cache.pop(folder)
        self.dates = {path: stamp for _, entries in self.scan_cache.values() for path, (_, stamp) in entries.items()}
        if self.inline_viewer is not None:
            self.inline_viewer.detail_pan.cache.clear()

    def show_settings(self):
        if self.template_leave_handler is not None:
            self.template_leave_handler(self.show_settings)
            return
        if self.busy or self.preferences_open:
            return
        if not self.leave_pilgrimage_workspace(self.settings_page):
            return
        self.pending_studio = None
        tabs = [self.browse_button, self.organize_button, *self.studio_tabs.values()]
        self.saved_tab_states = [(button, button.instate(["selected"])) for button in tabs]
        for button in tabs:
            button.state(["!selected"])

        if self.settings_page is not None:
            self.suspended_page = self.settings_page
            self.suspended_page.pack_forget()
        else:
            self.close_inline()
            self.hide_gallery_page()
        self.preferences_open = True
        page = self.settings_page = ttk.Frame(self.root, padding=layout_units((24, 16)))
        page.pack(fill="both", expand=True)
        actions = ttk.Frame(page)
        actions.pack(side="bottom", fill="x", pady=layout_units((12, 0)))
        RoundedAction(actions, text="← 返回", command=self.close_settings).pack(side="left")
        ttk.Label(page, text="设置", style="SettingsTitle.TLabel").pack(anchor="w", pady=layout_units((10, 8)))
        content = ttk.Frame(page)
        content.pack(fill="both", expand=True)
        navigation = ttk.Frame(content, padding=layout_units((0, 0, 16, 0)))
        navigation.pack(side="left", fill="y")
        ttk.Frame(content, width=layout_units(1), style="Viewport.TFrame").pack(side="left", fill="y")
        panels = ttk.Frame(content, style="Design.Bg.TFrame")
        panels.pack(side="left", fill="both", expand=True)
        categories = {
            "外观与界面": ("theme", "default_maximized", "folder_tree_style", "cover_style"),
            "照片浏览": ("click", "preview", "float_photo_strip", "show_info", "show_focus", "show_photo_names"),
            "分组与评分": ("show_ratings", "inline_ratings", "confirm_group_ratings"),
            "调整与对比": ("adjustment_location", "points_location"),
            "模板性能": tuple(key for key, _ in PREVIEW_OPTIMIZATIONS),
            "缓存与存储": (),
        }
        preferences = {item[0]: item for item in PREFERENCES}
        frames, buttons = {}, {}
        values = {"cache_folder": tk.StringVar(master=page, value=self.cache_folder)}

        def show_category(name):
            for key, panel in frames.items():
                panel.grid_remove()
                buttons[key].configure(style="Accent.TButton" if key == name else "Ghost.TButton")
            frames[name].grid(row=0, column=0, sticky="nw")

        for category, keys in categories.items():
            options = frames[category] = ttk.Frame(panels, padding=layout_units(12))
            options.columnconfigure(0, weight=1, minsize=layout_pixels(page)(210))
            button = buttons[category] = RoundedAction(navigation, text=category,
                                                     command=lambda key=category: show_category(key))
            button.pack(fill="x", pady=layout_units((0, 4)))
            ttk.Label(options, text=category, style="Section.TLabel").grid(
                row=0, column=0, columnspan=2, sticky="w", pady=layout_units((0, 8)),
            )
            ttk.Separator(options, style="Design.TSeparator").grid(
                row=1, column=0, columnspan=2, sticky="ew", pady=layout_units((0, 6)),
            )
            for row, key in enumerate(keys, 2):
                _, attr, label, _, choices = preferences[key]
                variable_type = tk.StringVar if choices else tk.BooleanVar
                value = values[key] = variable_type(master=page, value=getattr(self, attr))
                ttk.Label(options, text=label).grid(row=row, column=0, sticky="w",
                                                   padx=layout_units((0, 18)), pady=layout_units(4))
                control = (Choice(options, value, choices, width=14) if choices else
                           ttk.Checkbutton(options, variable=value))
                control.grid(row=row, column=1, sticky="e", pady=layout_units(4))

        options = frames["缓存与存储"]
        ttk.Label(options, text="缓存位置").grid(row=2, column=0, sticky="w", pady=layout_units(4))
        cache_controls = ttk.Frame(options)
        cache_controls.grid(row=3, column=0, columnspan=2, sticky="ew")
        show_category(next(iter(categories)))
        cache_label = tk.StringVar(master=page, value=str(self.cache_location))
        message = tk.StringVar(master=page)
        resetting = False

        def save(*_):
            nonlocal resetting
            if resetting or self.busy:
                return
            settings = {key: variable.get() for key, variable in values.items()}
            old_cache = self.thumbnails
            moving = settings["cache_folder"] != self.cache_folder
            copied = ()
            try:
                if moving:
                    destination = Path(settings["cache_folder"]) if settings["cache_folder"] else SETTINGS.parent / "Cache"
                    old_cache.enabled = False
                    with ExitStack() as locks:
                        for lock in old_cache.locks:
                            locks.enter_context(lock)
                        copied = copy_caches(self.cache_location, destination)
                SETTINGS.parent.mkdir(parents=True, exist_ok=True)
                pending = SETTINGS.with_suffix(".tmp")
                pending.write_text(json.dumps(settings, ensure_ascii=False), encoding="utf-8")
                pending.replace(SETTINGS)
            except (OSError, sqlite3.Error, ValueError) as error:
                if moving:
                    old_cache.enabled = True
                    resetting = True
                    values["cache_folder"].set(self.cache_folder)
                    resetting = False
                message.set(f"设置保存失败 · {error}")
                return
            old_maximized = self.default_maximized
            old_theme = self.theme
            old_cover_style = self.cover_style
            if settings["cache_folder"] != self.cache_folder:
                self.cache_folder = settings["cache_folder"]
                self.use_cache_location()
                cache_label.set(str(self.cache_location))
            for key, attr, *_ in PREFERENCES:
                setattr(self, attr, settings[key])
            if self.default_maximized != old_maximized:
                self.root.state("zoomed" if self.default_maximized else "normal")
            if self.theme != old_theme:
                self.style()
                for gallery in self.galleries.values():
                    gallery.configure(background=BG)
                    gallery.schedule()
            if self.cover_style != old_cover_style:
                for gallery in self.galleries.values():
                    gallery.set_cover_style(self.cover_style)
            self.gallery.single_photo = self.click_mode == "单击"
            errors = []
            for old in copied:
                try:
                    old.unlink(missing_ok=True)
                except OSError as error:
                    errors.append(str(error))
            message.set("缓存已迁移，旧副本删除失败 · " + errors[0] if errors
                        else "缓存已迁移至新目录。" if moving else "")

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

        def clear_cache(thumbnail):
            label = "缩略图" if thumbnail else "DINOv3 运算结果"
            if self.busy or not messagebox.askyesno(
                "清理缓存", f"清理{label}缓存？下次使用时会自动重建。", parent=page,
            ):
                return
            self.busy = True
            message.set(f"正在清理{label}缓存…")
            thumbnails, features = self.thumbnails, self.engine.cache

            def clean():
                error = None
                try:
                    if thumbnail:
                        thumbnails.clear()
                    else:
                        clear_database(features)
                except (OSError, sqlite3.Error, ValueError) as exc:
                    error = str(exc)
                return message, thumbnail, label, error

            self.job("cache_cleared", clean)

        def choose_other_caches():
            if self.busy:
                return
            dialog = PopupWindow(page)
            dialog.title("清理其他缓存")
            dialog.transient(self.root)
            panel = ttk.Frame(dialog, padding=layout_units(16))
            panel.pack(fill="both", expand=True)
            recommendations = tk.BooleanVar(master=dialog)
            memory = tk.BooleanVar(master=dialog, value=True)
            temporary = tk.BooleanVar(master=dialog, value=True)
            clear_projects = tk.BooleanVar(master=dialog)
            for title, variable in (("巡礼 AI 推荐记录（清理后需重新检索）", recommendations),
                                    ("运行时缓存（预览图、图块和目录扫描）", memory),
                                    ("残留临时文件", temporary),
                                    ("清空所有目录的巡礼数据（截图、配对和调整方案）", clear_projects)):
                ttk.Checkbutton(panel, text=title, variable=variable).pack(anchor="w", pady=layout_units(3))

            def apply():
                clear_ranks, clear_memory, clear_temp = recommendations.get(), memory.get(), temporary.get()
                clear_all = clear_projects.get()
                if not any((clear_ranks, clear_memory, clear_temp, clear_all)) or self.busy:
                    return
                pilgrimage = self.pilgrimage_page
                if (clear_ranks or clear_all) and pilgrimage is not None and pilgrimage.job is not None:
                    messagebox.showinfo("清理其他缓存", "请等待巡礼 AI 检索完成后再清理巡礼数据。", parent=dialog)
                    return
                if clear_all and not messagebox.askyesno(
                        "清空所有目录的巡礼数据",
                        "将移除所有目录的截图、配对、调整方案和 AI 推荐记录。可撤销。确定继续？",
                        parent=dialog, default="no"):
                    return
                dialog.destroy()
                self.busy = True
                message.set("正在清理其他缓存…")
                if (clear_ranks or clear_all) and pilgrimage is not None and pilgrimage.validation is not None:
                    pilgrimage.validation.cancel()
                    pilgrimage.validation = None
                stage_dirs = {self.directory, *self.scan_cache, *self.pilgrimage_stores}
                if clear_memory:
                    self.clear_runtime_caches()
                cache_folder = self.cache_location
                export_dirs = tuple(Path(state["last_export_folder"]) for state in self.studio_state.values()
                                    if state.get("last_export_folder"))
                stores = {store.file: store.data for store in self.pilgrimage_stores.values()}
                context = self.pilgrimage_cleanup_context() if clear_all else None

                def clean():
                    errors = []
                    affected = {}
                    if context:
                        affected, errors = self.change_all_pilgrimages(context, undo=False)
                    if clear_ranks and not clear_all:
                        for path in (SETTINGS.parent / "Pilgrimage").glob("*/pilgrimage.json"):
                            if path.is_symlink() or path.parent.is_symlink() or path.parent.is_junction():
                                continue
                            try:
                                clear_recommendations(path, stores.get(path))
                            except (OSError, ValueError, TypeError, AttributeError) as error:
                                errors.append(str(error))
                    if clear_temp:
                        try:
                            clear_abandoned_temporary_files(cache_folder, export_dirs, stage_dirs)
                        except OSError as error:
                            errors.append(str(error))
                    return message, clear_ranks, errors, affected, False
                self.job("other_caches_cleared", clean)

            def undo_clear():
                if self.busy:
                    return
                pilgrimage = self.pilgrimage_page
                if pilgrimage is not None and pilgrimage.job is not None:
                    messagebox.showinfo("撤销清空", "请等待巡礼 AI 检索结束。", parent=dialog)
                    return
                if pilgrimage is not None and pilgrimage.validation is not None:
                    pilgrimage.validation.cancel()
                    pilgrimage.validation = None
                context = self.pilgrimage_cleanup_context()
                dialog.destroy()
                self.busy = True
                message.set("正在撤销清空…")

                def undo():
                    affected, errors = self.change_all_pilgrimages(context, undo=True)
                    return message, False, errors, affected, True
                self.job("other_caches_cleared", undo)

            buttons = ttk.Frame(panel)
            buttons.pack(fill="x", pady=layout_units((12, 0)))
            clean_button = RoundedAction(buttons, text="清理", command=apply, style="Primary.TButton")
            clean_button.pack(side="right")
            RoundedAction(buttons, text="取消", command=dialog.destroy).pack(side="right", padx=layout_units(6))
            RoundedAction(buttons, text="撤销上次清空", command=undo_clear).pack(side="left")
            for variable in (recommendations, memory, temporary, clear_projects):
                variable.trace_add("write", lambda *_: clean_button.state([
                    "!disabled" if any(v.get() for v in (recommendations, memory, temporary, clear_projects))
                    else "disabled"
                ]))
            dialog.bind("<Escape>", lambda _: dialog.destroy())
            dialog.grab_set()
            dialog.focus_set()

        RoundedAction(cache_controls, text="选择目录", command=choose_cache_folder).pack(side="right", padx=layout_units((6, 0)))
        RoundedAction(cache_controls, text="清理其他缓存…", command=choose_other_caches).pack(
            side="right", padx=layout_units((6, 0)))
        RoundedAction(cache_controls, text="清理运算结果", command=lambda: clear_cache(False)).pack(side="right")
        RoundedAction(cache_controls, text="清理缩略图", command=lambda: clear_cache(True)).pack(side="right", padx=layout_units((6, 4)))
        RoundedEntry(cache_controls, textvariable=cache_label, state="readonly", width=28).pack(
            side="left", fill="x", expand=True)
        for value in values.values():
            value.trace_add("write", save)
        RoundedAction(actions, text="重置为默认值", command=reset).pack(side="left", padx=layout_units(8))
        ttk.Label(page, textvariable=message, style="Muted.TLabel").pack(anchor="w", pady=layout_units((6, 0)))

    def hide_gallery_page(self):
        self.cancel_studio_preload()
        self.gallery.pause()
        self.gallery_page.pack_forget()

    def show_gallery_page(self):
        self.mount_gallery_pane()
        if not self.gallery_page.winfo_manager():
            self.gallery_page.pack(fill="both", expand=True)

    def leave_pilgrimage_workspace(self, page):
        pilgrimage = self.pilgrimage_page
        if pilgrimage is None or page is not pilgrimage.page or pilgrimage.workspace is None:
            return True
        return not pilgrimage.workspace.has_unsaved() or pilgrimage.close_workspace()

    def close_settings(self, *, restore=True, show_gallery=True):
        if self.busy:
            return False
        if self.settings_page is None:
            return True
        leaving = self.suspended_page if self.preferences_open and not restore else self.settings_page
        if not self.leave_pilgrimage_workspace(leaving):
            return False
        self.release_workspace(self.settings_page)
        self.settings_page = None
        if self.preferences_open:
            self.preferences_open = False
            for button, selected in self.saved_tab_states:
                button.state(["selected"] if selected else ["!selected"])
            resumed, self.suspended_page = self.suspended_page, None
            if resumed is not None:
                if restore:
                    self.settings_page = resumed
                    resumed.pack(fill="both", expand=True)
                    return True
                self.release_workspace(resumed)
        for button in self.studio_tabs.values():
            button.state(["!selected"])
        if show_gallery:
            self.show_gallery_page()
        if self.mode == "organize":
            self.organize_button.state(["selected"])
            self.sync_organizer_tools()
            if restore:
                cached = self.gallery_views.get(self.mode)
                if cached and cached[0] == self.gallery_key():
                    self.status.set(cached[1])
                    self.set_gallery_address(cached[2])
                else:
                    self.render()
        elif restore:
            self.show_browser_tree()
        return True

    def redraw_studio_strips(self, widget):
        widget.event_generate("<<RefreshPhotoStrip>>")
        for child in widget.winfo_children():
            self.redraw_studio_strips(child)

    def workspace_signature(self):
        catalog = self.catalog
        return (tuple((g.id, g.name, tuple(g.members), g.cover, g.screenshot) for g in catalog.groups),
                tuple(catalog.assets), tuple(catalog.references.items()),
                tuple(tuple(item.items()) for item in catalog.adjustments))

    def pilgrimage_store(self, root):
        root = self.business_root(root)
        if root not in self.pilgrimage_stores:
            directory = SETTINGS.parent / "Pilgrimage"
            if self.pilgrimage_preferences is None:
                self.pilgrimage_preferences = PilgrimagePreferences(directory)
            self.pilgrimage_stores[root] = PilgrimageStore(directory, root, self.pilgrimage_preferences)
        return self.pilgrimage_stores[root]

    def pilgrimage_cleanup_context(self):
        loaded = {store.directory.name: store for store in self.pilgrimage_stores.values()}
        current = {}
        if self.catalog is not None:
            store = self.pilgrimage_store(self.catalog.root)
            loaded[store.directory.name] = store
            current[store.directory.name] = self.catalog.adjustments.copy()
        return loaded, current

    def change_all_pilgrimages(self, context, *, undo):
        directory = SETTINGS.parent / "Pilgrimage"
        loaded, current = context
        try:
            batch = latest_clear_batch(directory) if undo else time_ns()
            if batch is None:
                return {}, []
            adjustments = {}
            if not undo:
                for folder, pairs in self.adjustment_store.active_by_folder().items():
                    adjustments[catalog_key(Path(folder))] = pairs
                for key, pairs in current.items():
                    merged = {pair["path"]: pair for pair in [*adjustments.get(key, ()), *pairs]}
                    adjustments[key] = list(merged.values())
            return manage_all_catalogs(directory, loaded, adjustments, batch=batch, undo=undo)
        except (OSError, ValueError, sqlite3.Error) as error:
            return {}, [str(error)]

    def refresh_pilgrimage_cleanup(self, affected, undo):
        if self.catalog is not None:
            changes = affected.get(catalog_key(self.business_root(self.catalog.root)))
            if changes is not None:
                previous = self.catalog.adjustments
                paths = {item["path"] for item in (previous if undo else changes)}
                if undo:
                    previous.extend(pair for pair in changes if pair["path"] not in paths)
                else:
                    previous[:] = [pair for pair in previous if pair["path"] not in paths]
        pilgrimage = self.pilgrimage_page
        if pilgrimage is not None and pilgrimage.store.directory.name in affected:
            if pilgrimage.workspace is not None and not undo:
                pilgrimage.close_workspace(confirm=False)
            pilgrimage.selected = None
            pilgrimage.refresh()
        if affected:
            cached = self.studio_pages.pop("导出", None)
            if cached is not None:
                studio = cached[0]
                if self.suspended_page is studio.page:
                    self.suspended_page = self.acquire_workspace("导出")
                studio.page.destroy()

    def release_workspace(self, page):
        if self.pilgrimage_page is not None and page is self.pilgrimage_page.page:
            page.pack_forget()
            return
        kind = next((kind for kind, (studio, _) in self.studio_pages.items() if studio.page is page), None)
        if kind is not None:
            if kind != "调整" or not any(child.winfo_manager() == "place" for child in page.winfo_children()):
                page.pack_forget()
                return
            # An inline point/alignment editor is waiting on its window, so close it when leaving.
            self.studio_pages.pop(kind)
        page.destroy()

    def clear_studio_pages(self):
        for studio, _ in self.studio_pages.values():
            studio.page.destroy()
        self.studio_pages.clear()
        self.studio_catalog = None

    def acquire_workspace(self, kind):
        if kind == "巡礼":
            from .pilgrimage import Pilgrimage
            cached = self.pilgrimage_page
            if cached is not None and cached.catalog is self.catalog:
                cached.restore_selection()
                return cached.page
            if cached is not None:
                cached.cancel()
                cached.page.destroy()
                self.pilgrimage_page = None
            page = ttk.Frame(self.root, padding=layout_units((12, 8)))
            try:
                store = self.pilgrimage_store(self.catalog.root)
                store.migrate_references(self.catalog)
                self.pilgrimage_page = Pilgrimage(self, page, store)
            except Exception:
                page.destroy()
                raise
            return page
        if self.studio_catalog is not self.catalog:
            self.clear_studio_pages()
            self.studio_catalog = self.catalog
        signature = self.studio_signature(kind) if kind in self.studio_tabs else None
        cached = self.studio_pages.get(kind)
        if cached is not None:
            studio, previous = cached
            if previous == signature:
                studio.restore_selection()
                return studio.page
            self.studio_pages.pop(kind)
            studio.page.destroy()
        page = ttk.Frame(self.root, padding=layout_units((20, 12)))
        try:
            studio = Studio(self, page, "对比图" if kind == "导出" else kind, SETTINGS.parent / "Adjustments")
        except (ImportError, OSError, ValueError):
            page.destroy()
            raise
        if kind in self.studio_tabs:
            self.studio_pages[kind] = (studio, signature)
        return page

    def studio_signature(self, kind):
        signature = self.workspace_signature()
        if kind in ("导出", "对比图"):
            store = self.pilgrimage_store(self.catalog.root)
            return signature, tuple((key, tuple(item["pairs"]), tuple(item.get("version_names", {}).items()))
                                    for key, item in store.screenshots.items())
        return signature

    def cancel_studio_preload(self):
        if self.studio_preload is not None:
            self.root.after_cancel(self.studio_preload)
            self.studio_preload = None

    def can_preload_studio(self, catalog):
        return (not self.busy and self.mode == "organize" and self.settings_page is None
                and self.inline_viewer is None and catalog is not None
                and self.catalog is catalog and catalog.root == self.directory)

    def schedule_studio_preload(self):
        if self.studio_preload is None and self.can_preload_studio(self.catalog):
            self.studio_preload = self.root.after(120, self.preload_workspace, self.catalog,
                                                  iter(("导出",)))

    def preload_workspace(self, catalog, pending):
        self.studio_preload = None
        if not self.can_preload_studio(catalog):
            return
        kind = next(pending, None)
        if kind is None:
            return
        cached = self.studio_pages.get(kind) if self.studio_catalog is catalog else None
        if cached is None or (cached[0].page is not self.settings_page
                              and cached[0].page is not self.suspended_page
                              and cached[1] != self.studio_signature(kind)):
            try:
                self.acquire_workspace(kind)
            except (ImportError, OSError, ValueError):
                pass  # Opening the tab will report the error if it persists.
        self.studio_preload = self.root.after(120, self.preload_workspace, catalog, pending)

    def show_studio(self, kind):
        if self.template_leave_handler is not None:
            self.template_leave_handler(lambda: self.show_studio(kind))
            return
        if self.busy:
            return
        if (kind == "巡礼" and self.pilgrimage_page is not None
                and self.settings_page is self.pilgrimage_page.page):
            return
        self.pending_studio = None
        from_gallery = self.settings_page is None
        if not self.close_settings(restore=False, show_gallery=self.mode != "organize"):
            return
        if self.mode != "organize":
            self.organize(mount=False)
            if self.mode != "organize":
                return
            if self.directory not in self.scan_cache:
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
        self.hide_gallery_page()
        try:
            page = self.acquire_workspace(kind)
        except (ImportError, OSError, ValueError) as exc:
            self.show_gallery_page()
            self.sync_organizer_tools()
            messagebox.showerror(kind, str(exc), parent=self.root)
            return
        self.settings_page = page
        page.pack(fill="both", expand=True)
        if kind in self.studio_tabs:
            self.organize_button.state(["!selected"])
            self.studio_tabs[kind].state(["selected"])

    def update_selection(self, count):
        self.selection.set(f"已选 {count} 项" if count else "")
        if self.mode == "organize" and self.catalog is not None:
            groups = self.selected_groups()
            photos = self.selected_photos()
            members = set(photos).union(*(group.members for group in groups))
            can_merge = bool(members) and not (len(groups) == 1 and members == set(groups[0].members))
            grouped = any(set(photos).intersection(group.members) for group in self.catalog.groups)
            for title, enabled in (("合并", can_merge), ("移出分组", grouped)):
                self.group_actions[title].state(["!disabled" if enabled else "disabled"])
        if self.mode == "organize":
            visible = bool(count and any(key.startswith(("p:", "g:")) for key in self.gallery.selected))
            if visible != self.organizer_rating_visible:
                self.organizer_rating_visible = visible
                self.fit_review_toolbar()

    def rate_tile(self, tile, score):
        if self.mode != "organize" or self.busy:
            return
        self.save_ratings([tile.key[2:]], score)

    def write_photo_ratings(self, root, names, score):
        source = self.photo_source(root)
        selected = {root / name for name in names}
        paths = selected.copy()
        if source.mode not in ("JPEG", "RAW"):
            if self.mode == "organize" and self.catalog and self.catalog.root == root:
                pairs = ((root / jpg, root / raw) for jpg, raw in self.catalog.pairs.items())
            else:
                pairs = self.browse_pairs.items()
            for jpg, raw in pairs:
                if jpg in selected or raw in selected:
                    paths.update((jpg, raw))
        files = []
        for path in paths:
            raw = source.raw_folder
            base = raw if raw and path.is_relative_to(raw) else root
            files.append((base, asset_name(base, path)))
        self.rating_store.save_files(files, score)
        return [asset_name(root, path) for path in paths]

    def read_photo_ratings(self, root, legacy):
        scores = self.rating_store.load(root, legacy)
        raw = self.photo_source(root).raw_folder
        if raw:
            old = {asset_name(raw, root / n): v for n, v in scores.items() if (root / n).is_relative_to(raw)}
            scores.update({asset_name(root, raw / n): v for n, v in self.rating_store.load(raw, old).items()})
        return scores

    def save_ratings(self, names, score):
        try:
            affected = self.write_photo_ratings(self.catalog.root, names, score)
        except (OSError, sqlite3.Error) as error:
            messagebox.showerror("无法保存评分", str(error), parent=self.root)
            return False
        changed = any(self.catalog.ratings.get(n, 0) != score for n in affected)
        self.catalog.ratings.update(dict.fromkeys(affected, score))
        if changed:
            self.save_linked_business()
        self.render()
        self.status.set(f"已保存 {len(names)} 张照片的评分 · {score} 星 · {RATINGS[score]}")
        return True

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
            self.address_entry.configure(state="normal")
            if self.inline_base_path is not None:
                self.path.set(self.inline_base_path)
                self.inline_base_path = None
            self.gallery.master.pack(fill="both", expand=True)
            if self.mode == "organize":
                self.sync_organizer_tools()
                if self.inline_group_panel:
                    self.group_panel.pack(after=self.review_tools, fill="x")
            self.inline_group_panel = False
            self.gallery.focus_set()

    def inline_rating_key(self, event):
        if self.inline_viewer is not None:
            return self.inline_viewer.rate_key(event)

    def job(self, kind, work):
        def perform():
            try:
                self.events.put((kind, work()))
            except Exception as error:
                self.events.put(("error", (kind, str(error))))
        return self.pool.submit(perform)

    def poll(self):
        self.poll_task = None
        try:
            while True:
                kind, value = self.events.get_nowait()
                if kind in ("scan", "auto_scan"):
                    token, folder, result, dated = value
                    photos, folders = result.photos, result.folders
                    if token == self.scan_id:
                        previous = self.scan_cache.get(folder)
                        unchanged = previous == (result, dated)
                        if not unchanged:
                            if previous:
                                for gallery in self.galleries.values():
                                    gallery.invalidate_thumbnails(previous[1], dated)
                            if kind == "auto_scan":
                                self.clear_studio_pages()
                                if self.mode == "browse" and previous and previous[0].folders != folders:
                                    with suppress(OSError):
                                        self.browser_tree.refresh(folder)
                            self.scan_cache[folder] = result, dated
                        self.scan_cache.move_to_end(folder)
                        while len(self.scan_cache) > 8:
                            self.scan_cache.popitem(last=False)
                        if not unchanged:
                            self.use_source_scan(folder, result)
                            self.dates = {path: stamp for _, entries in self.scan_cache.values()
                                          for path, (_, stamp) in entries.items()}
                            self.render()
                        if self.restore_position is not None:
                            ratio, selected, _, _ = self.restore_position
                            self.restore_position = None
                            self.restore_gallery_state(ratio, selected)
                        if self.pending_studio and self.pending_studio[0] == token:
                            _, page = self.pending_studio
                            self.pending_studio = None
                            self.show_studio(page)
                        if kind == "scan" or not unchanged:
                            self.schedule_studio_preload()
                elif kind == "cache_cleared":
                    self.busy = False
                    message, thumbnail, label, error = value
                    if thumbnail:
                        self.use_cache_location()
                    message.set(f"清理缓存时遇到问题 · {error}" if error else f"{label}缓存已清理。")
                elif kind == "other_caches_cleared":
                    self.busy = False
                    message, rankings, errors, affected, undo = value
                    self.refresh_pilgrimage_cleanup(affected, undo)
                    if rankings and self.pilgrimage_page is not None:
                        self.pilgrimage_page.refresh()
                    if errors:
                        message.set(f"操作部分完成 · {errors[0]}" if affected else f"操作未完成 · {errors[0]}")
                    elif undo:
                        message.set(f"已恢复 {len(affected)} 个目录的巡礼数据。" if affected else "没有可撤销的清空记录。")
                    elif affected:
                        message.set(f"已清空 {len(affected)} 个目录的巡礼数据，可撤销。")
                    else:
                        message.set("所选项目已清理。")
                elif kind == "progress":
                    self.status.set(value)
                elif kind == "group_progress":
                    self.update_group_progress(*value)
                elif kind == "group":
                    self.group_progress.pack_forget()
                    self.busy = False
                    self.group_result(*value)
                elif kind == "merge":
                    self.busy = False
                    changed = self.catalog.groups != value.groups
                    self.catalog.groups = value.groups
                    self.catalog.assets = list(dict.fromkeys([*self.catalog.assets, *value.assets]))
                    self.status.set("已更新分组和封面")
                    self.dirty = True
                    if changed:
                        self.save_linked_business()
                    self.render(reset=True)
                    if self.pilgrimage_page is not None and self.pilgrimage_page.catalog is self.catalog:
                        self.pilgrimage_page.restore_selection()
                elif kind == "moved":
                    self.busy = False
                    summary, update_error, saved_record, root, replacements = value
                    self.save_linked_business()
                    try:
                        self.pilgrimage_store(root).move(replacements)
                    except (OSError, ValueError) as error:
                        update_error = "\n".join(filter(None, (update_error, f"巡礼记录未迁移：{error}")))
                    if saved_record is not None:
                        self.record, self.dirty = saved_record, False
                        self.save_session()
                    self.status.set(summary)
                    self.scan_cache.pop(self.directory, None)
                    self.refresh()
                    if update_error:
                        messagebox.showerror("目录已更新，部分附加操作失败", update_error, parent=self.root)
                elif kind == "error":
                    action, error = value
                    if action not in ("scan", "auto_scan"):
                        self.busy = False
                    self.status.set(error)
                    if action == "group":
                        self.group_progress.pack_forget()
                        self.show_group_panel()
                        self.group_hint.set(f"分组未完成 · {error}")
                    elif action != "auto_scan":
                        messagebox.showerror("操作未完成", error, parent=self.root)
        except Empty:
            if self.root.winfo_exists():
                self.poll_task = self.root.after(60, self.poll)
                self.update_display_scale()
                if self.folder_watch.poll(ready=not (self.busy or self.settings_page or self.inline_viewer
                                                     or self.pending_studio)
                                          and (self.scan_future is None or self.scan_future.done())):
                    self.refresh(automatic=True)

    def photo_source(self, folder):
        if self.single_source_view and self.single_source_view[0] == folder:
            return self.single_source_view[1]
        for key, entry in self.photo_sources.items():
            if entry.get("state") == "paused":
                if Path(key) == folder:
                    return PhotoSource("JPEG")
                if Path(entry["raw_folder"]) == folder:
                    return PhotoSource("RAW")
        return self.remembered_source(folder)

    def remembered_source(self, folder):
        try:
            saved = PhotoSource.load(self.photo_sources.get(str(folder), {}))
            return saved if saved.raw_folder else PhotoSource()
        except (OSError, TypeError, ValueError, AttributeError):
            return PhotoSource()

    def business_root(self, root):
        entry = self.photo_sources.get(str(root), {})
        if (entry.get("raw_folder") and entry.get("state") and not entry.get("legacy_storage")
                and self.photo_source(root).raw_folder):
            return SETTINGS.parent / "LinkedSources" / catalog_key(root) / catalog_key(Path(entry["raw_folder"]))
        if entry.get("legacy_storage") and entry.get("state") == "paused":
            return SETTINGS.parent / "SingleSources" / catalog_key(root)
        return root

    def association_snapshot(self, root):
        raw = self.photo_source(root).raw_folder
        return SETTINGS.parent / "LinkedSources" / catalog_key(root) / catalog_key(raw) / "catalog.json"

    def save_linked_business(self):
        root = self.directory
        if not self.photo_source(root).raw_folder:
            return True
        entry = self.photo_sources[str(root)]
        old_state = entry.get("state")
        try:
            if self.catalog and self.catalog.root == root and self.catalog.source == self.photo_source(root):
                snapshot = self.association_snapshot(root)
                snapshot.parent.mkdir(parents=True, exist_ok=True)
                self.catalog.save(snapshot)
            if old_state == "temporary":
                entry["state"] = "active"
            self.save_session(required=True)
        except (OSError, ValueError) as error:
            if old_state == "temporary":
                entry["state"] = old_state
            messagebox.showerror("无法保存目录关联", str(error), parent=self.root)
            return False
        return True

    def current_format(self):
        source = self.photo_source(self.directory)
        if source.mode != AUTO_FORMAT:
            return source.mode
        if self.mode == "organize" and self.catalog is not None:
            catalog = self.catalog
            if catalog.source.mode != AUTO_FORMAT:
                return catalog.source.mode
            return detect_format(Path(name) for name in (*catalog.assets, *catalog.pairs.values()))
        cached = self.scan_cache.get(self.directory)
        return cached[0].format_mode if cached and cached[0].photos else ""

    def update_source_paths(self):
        raw = self.photo_source(self.directory).raw_folder
        self.source_warning.pack_forget()
        if raw is None:
            self.dual_address.pack_forget()
            self.single_address.pack(fill="x")
            return
        self.single_address.pack_forget()
        self.dual_address.pack(fill="x")
        for kind, path in (("JPEG", self.directory), ("RAW", raw)):
            self.source_paths[kind].set(str(path))
            if not path.is_dir():
                self.missing_source = kind
                self.warning_label.configure(text=f"⚠ 原 {kind} 来源目录不可用")
                self.source_warning.pack(fill="x")

    def replace_source_directory(self, kind, entered=None):
        old = self.directory
        raw = self.photo_source(old).raw_folder
        if self.busy or not raw:
            return
        chosen = entered if entered is not None else filedialog.askdirectory(
            parent=self.root, title=f"重新指定 {kind} 目录", mustexist=True)
        if not chosen:
            self.update_source_paths()
            return
        try:
            path = Path(chosen).expanduser().resolve()
            jpeg, raw = (path, raw) if kind == "JPEG" else (old, path)
            if jpeg.is_relative_to(raw) or raw.is_relative_to(jpeg):
                raise ValueError("请选择两个独立的目录。")
            require_photos(path, JPEG_FORMATS if kind == "JPEG" else RAW_FORMATS, kind)
            self.apply_source(jpeg, PhotoSource("RAW + JPEG", raw))
        except (OSError, ValueError) as error:
            messagebox.showerror("无法关联目录", str(error), parent=self.root)
        self.update_source_paths()

    def update_format_label(self):
        self.update_source_paths()
        label = self.current_format() or "格式"
        self.source_mode.set(label)
        if self.source_choice.popup is not None:
            self.source_choice.prepare_menu()

    def source_option_enabled(self, option):
        current = self.current_format()
        if current == "RAW + JPEG" and self.photo_source(self.directory).raw_folder:
            return option in SOURCE_MODES
        return not current or option == current or (current in ("JPEG", "RAW") and option == "RAW + JPEG")

    def change_source(self):
        target = self.source_mode.get()
        current = self.current_format()
        self.update_format_label()
        if self.busy or target not in SOURCE_MODES:
            return
        if not current:
            if target == "RAW + JPEG":
                choose_dual_source(self.root, self.directory, self.apply_source)
                return
            picked = filedialog.askdirectory(parent=self.root, title=f"打开 {target} 照片目录",
                                             initialdir=self.directory, mustexist=True)
            if picked:
                folder = Path(picked)
                try:
                    require_photos(folder, JPEG_FORMATS if target == "JPEG" else RAW_FORMATS, target)
                except (OSError, ValueError) as error:
                    messagebox.showerror("无法打开照片", str(error), parent=self.root)
                    return
                self.open_folder(folder)
            return
        if current == "RAW + JPEG" and target in ("JPEG", "RAW"):
            raw = self.photo_source(self.directory).raw_folder
            if raw:
                folder = raw if target == "RAW" else self.directory
                if folder.is_dir():
                    self.apply_source(folder, PhotoSource(target), single_view=True)
                else:
                    messagebox.showwarning("来源目录不可用", str(folder), parent=self.root)
            return
        if target == "RAW + JPEG":
            for key in self.photo_sources:
                jpeg = Path(key)
                saved = self.remembered_source(jpeg)
                if saved.raw_folder and self.directory in (jpeg, saved.raw_folder):
                    self.apply_source(jpeg, saved)
                    return
        if target != "RAW + JPEG" or current not in ("JPEG", "RAW"):
            return
        missing = "RAW" if current == "JPEG" else "JPEG"
        picked = filedialog.askdirectory(parent=self.root, title=f"选择 {missing} 目录",
                                         initialdir=self.directory.parent, mustexist=True)
        if not picked:
            return
        other = Path(picked).resolve()
        jpeg, raw = (self.directory, other) if current == "JPEG" else (other, self.directory)
        try:
            if jpeg.is_relative_to(raw) or raw.is_relative_to(jpeg):
                raise ValueError("请选择两个独立的照片目录。")
            formats = RAW_FORMATS if missing == "RAW" else JPEG_FORMATS
            require_photos(other, formats, missing)
        except (OSError, ValueError) as error:
            messagebox.showerror("无法关联目录", str(error), parent=self.root)
            return
        self.apply_source(jpeg, PhotoSource("RAW + JPEG", raw))

    def apply_source(self, folder, selection, *, single_view=False):
        if self.busy:
            return False
        changing = folder != self.directory or selection != self.photo_source(folder)
        if selection.raw_folder and self.remembered_source(folder) != selection:
            for key, entry in self.photo_sources.items():
                previous = self.remembered_source(Path(key)).raw_folder
                if (previous and entry.get("state") != "temporary" and
                        {folder, selection.raw_folder}.intersection((Path(key), previous))):
                    messagebox.showerror("已有目录关联", "所选目录已有正式关联。", parent=self.root)
                    return False
        if changing and not self.keep_record():
            return False
        old_sources = self.photo_sources
        self.photo_sources = {key: dict(entry) for key, entry in old_sources.items()}
        if single_view:
            key = str(self.directory)
            entry = self.photo_sources.get(key, {})
            if entry.get("state") == "temporary":
                del self.photo_sources[key]
            elif entry.get("raw_folder"):
                entry.setdefault("legacy_storage", "state" not in entry)
                entry["state"] = "paused"
        elif selection.raw_folder:
            key = str(folder)
            entry = self.photo_sources.get(key, {})
            if self.remembered_source(folder) == selection:
                if entry.get("state") == "paused":
                    entry["state"] = "active"
            else:
                endpoints = {folder, selection.raw_folder}
                for other in list(self.photo_sources):
                    previous = self.remembered_source(Path(other)).raw_folder
                    if previous and endpoints.intersection((Path(other), previous)):
                        del self.photo_sources[other]
                        self.scan_cache.pop(Path(other), None)
                self.photo_sources[key] = dict(selection.serialize(), state="temporary")
        try:
            self.save_session(required=True)
        except OSError as error:
            self.photo_sources = old_sources
            messagebox.showerror("无法保存目录状态", str(error), parent=self.root)
            return False
        if changing:
            self.catalog, self.record, self.dirty = None, None, False
            self.browse_pairs = {}
            self.gallery.set_sections([], reset=True)
        if self.single_source_view:
            self.scan_cache.pop(self.single_source_view[0], None)
        self.single_source_view = (folder, selection) if single_view else None
        self.scan_cache.pop(folder, None)
        self.directory = folder
        self.browse(remember=False)
        self.save_session()
        return True

    def add_gallery_display_controls(self, toolbar, *, organizer=False):
        if organizer:
            self.organizer_sort = RecommendationSort(toolbar, {}, lambda _: self.render())
            self.organizer_sort.set_source(True, {}, default=("拍摄时间", "升序"))
            self.organizer_rating_sort = RecommendationSort(
                toolbar, {}, lambda _: self.render(), photos_only=True, default=("拍摄时间", "升序"))
            self.organizer_sort.button.pack(side="right")
            self.organizer_layout = SegmentedSwitch.for_variable(
                toolbar, self.layout, ("文件夹", "列表"), self.change_view, width=120)
            self.organizer_layout.pack(side="right", padx=layout_units(6))
        else:
            Choice(toolbar, self.sort_by, SORT_OPTIONS, self.refresh, width=14).pack(side="right")
        slot = ttk.Frame(toolbar)
        slot.pack(side="right", padx=layout_units((0, 10)))
        ttk.Label(slot, text="缩略图大小", style="Muted.TLabel").pack(side="left", padx=layout_units((0, 5)))
        slider = CanvasScale(slot, from_=.82, to=2.0, variable=self.thumbnail_size,
                             length=layout_units(108), command=self.resize_thumbnails)
        slider.pack(side="left")
        return slider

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
        if self.single_source_view:
            self.scan_cache.pop(self.single_source_view[0], None)
            self.single_source_view = None
        # A split source uses its JPEG directory as the catalog root.
        if not self.photo_source(folder).raw_folder:
            for root in self.photo_sources:
                jpeg = Path(root)
                if self.photo_source(jpeg).raw_folder == folder:
                    folder = jpeg
                    break
        self.remember_position()
        self.directory = folder
        self.browse(remember=False)
        self.save_session()

    def resize_tree(self, event):
        scale = layout_pixels(self.tree_panel)(100) / 100
        width = (event.x_root - self.tree_panel.winfo_rootx()) / scale
        available = self.gallery.master.winfo_width() / scale
        self.tree_width = round(min(max(156, available - 330), max(156, width)))
        self.tree_panel.configure(width=layout_units(self.tree_width))

    def toggle_tree(self):
        self.tree_visible = not self.tree_visible
        self.tree_toggle.winfo_children()[0].state(["selected" if self.tree_visible else "!selected"])
        if self.tree_visible:
            self.show_browser_tree()
        else:
            self.tree_panel.pack_forget()
            self.tree_divider.pack_forget()

    def resize_thumbnails(self, value=None):
        scale = self.thumbnail_size.get()
        changed = self.gallery.card_scale != scale
        if value is not None or changed:
            width = self.gallery.winfo_width()
            self.gallery.density_anchor_width = width if width > 1 else None
        if changed or value is not None:
            self.gallery.card_scale = scale
            self.gallery.schedule()

    def show_browser_tree(self):
        if not self.tree_visible:
            return
        use_native = self.folder_tree_style == "Windows 原生" and not self.native_tree_unavailable
        if use_native and self.native_tree is None:
            try:
                self.native_tree = NativeFolderTree(self.tree_panel, self.open_folder, lambda: self.directory)
            except OSError as error:
                self.native_tree_unavailable = True
                messagebox.showwarning("无法打开 Windows 原生目录树", str(error), parent=self.root)
        tree = self.native_tree if use_native and self.native_tree is not None else self.folder_tree
        if self.browser_tree is not tree:
            self.browser_tree.pack_forget()
            self.browser_tree = tree
        if tree is self.folder_tree and self.native_tree is not None:
            self.native_tree.destroy()
            self.native_tree = None
        if not self.tree_panel.winfo_manager():
            self.tree_panel.pack(side="left", fill="y", before=self.gallery)
            self.tree_divider.pack(side="left", fill="y", before=self.gallery)
        if not tree.winfo_manager():
            tree.pack(fill="both", expand=True, padx=(0, layout_units(6)))
            if tree is self.native_tree:
                tree.set_theme(dark=self.theme != "浅色工作室")
        if self.directory.is_dir() and self.tree_location != (tree, self.directory):
            tree.reveal(self.directory)
            self.tree_location = (tree, self.directory)

    def refresh_browser(self):
        self.clear_studio_pages()
        if self.mode == "browse":
            try:
                self.browser_tree.refresh(self.directory)
            except OSError as error:
                messagebox.showwarning("无法刷新文件夹树", str(error), parent=self.root)
        self.refresh()

    def use_source_scan(self, folder, result):
        self.photos, self.folders = result.photos, result.folders
        self.browse_pairs = result.pairs
        self.source_summary = result.summary()
        if self.mode == "organize":
            pairs = {asset_name(folder, jpg): asset_name(folder, raw) for jpg, raw in result.pairs.items()}
            independent = {name for group in self.catalog.groups for name in group.members}
            independent.update(item["source"] for item in self.catalog.adjustments)
            reserved_raw = {raw: jpg for jpg, raw in self.catalog.pairs.items() if jpg in independent}
            for jpg, raw in pairs.items():
                if (raw not in independent and reserved_raw.get(raw, jpg) == jpg
                        and (jpg not in independent or self.catalog.pairs.get(jpg, raw) == raw)):
                    self.catalog.pairs[jpg] = raw
                    if raw in self.catalog.ratings:
                        self.catalog.ratings.setdefault(jpg, self.catalog.ratings[raw])
            paired = set(self.catalog.pairs.values())
            names = (asset_name(folder, path) for path in result.photos)
            self.catalog.assets = [name for name in dict.fromkeys([*self.catalog.assets, *names])
                                   if name not in paired or name in independent]
        self.update_format_label()

    def refresh(self, *, reuse=False, automatic=False):
        self.pending_studio = None
        self.scan_id += 1
        token = self.scan_id
        if self.scan_future is not None:
            self.scan_future.cancel()
        folder = self.directory if self.mode == "browse" else self.catalog.root
        organized = self.mode == "organize"
        source = self.catalog.source if organized else self.photo_source(folder)
        self.folder_watch.watch((folder, source.raw_folder), recursive=organized)
        cached = self.scan_cache.get(folder)
        cached_dates = cached[1] if cached else {}
        saved_view = self.gallery_views.get(self.mode)
        if reuse and cached and saved_view and saved_view[0] == self.gallery_key():
            self.photos, self.folders = cached[0].photos, cached[0].folders
            self.browse_pairs = cached[0].pairs
            self.source_summary = cached[0].summary()
            self.scanned_folder = folder
            self.update_format_label()
            self.update_directory_stats()
            self.status.set(saved_view[1])
            self.set_gallery_address(saved_view[2])
            self.restore_position = None
            self.update_selection(len(self.gallery.selected))
            return
        if folder != self.scanned_folder:
            self.photos, self.folders = [], []
            self.browse_pairs = {}
            self.source_summary = ""
            self.scanned_folder = folder
            self.gallery.set_sections([], reset=True)
        date_sort = self.sort_by.get().startswith("拍摄时间")
        extra = [folder / member for member in self.catalog.assets] if organized else []
        paired_raw = {folder / name for name in self.catalog.pairs.values()} if organized else set()
        if cached and not automatic:
            self.use_source_scan(folder, cached[0])
            self.render()
            if self.restore_position is not None:
                ratio, selected, _, _ = self.restore_position
                self.restore_position = None
                self.restore_gallery_state(ratio, selected)
        elif not cached:
            self.update_directory_stats()
            self.status.set("正在读取目录")
        def scan():
            result = scan_source(folder, source, FORMATS)
            photos, folders = result.photos, result.folders
            date_paths = set(photos + extra + (folders if date_sort else []))
            dated = {}
            for path in date_paths | paired_raw:
                if token != self.scan_id:
                    return token, folder, result, dated
                try:
                    stat = path.stat()
                except OSError:
                    continue
                version = (stat.st_mtime_ns, stat.st_size, stat.st_ctime_ns)
                previous_version, stamp = cached_dates.get(path, (None, None))
                if previous_version != version:
                    stamp = None
                if stamp is None and path in date_paths and (organized or date_sort):
                    stamp = capture_key(path)
                dated[path] = version, stamp
            return token, folder, result, dated
        self.scan_future = self.job("auto_scan" if automatic else "scan", scan)

    def restore_gallery_state(self, ratio, selected):
        self.gallery.selected = selected.intersection(self.gallery.order)
        self.gallery.changed()
        self.gallery.after_idle(lambda: self.gallery.scroll("moveto", ratio))

    def browse(self, *, remember=True):
        if self.template_leave_handler is not None:
            self.template_leave_handler(lambda: self.browse(remember=remember))
            return
        if self.busy:
            return
        self.cancel_studio_preload()
        if not self.close_settings(restore=False, show_gallery=False):
            return
        self.close_inline()
        if remember:
            self.remember_position()
        self.mode = "browse"
        self.show_gallery_feedback()
        self.activate_gallery("browse")
        if self.studio_catalog is not None and self.studio_catalog.root != self.directory:
            self.clear_studio_pages()
        self.update_format_label()
        self.source_choice.grid()
        self.show_browser_tree()
        if not self.tree_toggle.winfo_manager():
            self.tree_toggle.pack(fill="both", expand=True)
        if not self.browser_toolbar.winfo_manager():
            self.browser_toolbar.pack(fill="x", after=self.path_toolbar, pady=layout_units((7, 1)))
            self.browser_toolbar.reserved_height = None
        if not self.folder_button.winfo_manager():
            self.folder_button.pack(side="left")
        self.resize_thumbnails()
        self.fit_review_toolbar()
        self.group_id = None
        self.rating_filter = None
        self.load_position(self.directory)
        self.path.set(str(self.directory))
        self.organize_button.state(["!selected"])
        self.browse_button.state(["selected"])
        self.refresh(reuse=remember)
        self.show_gallery_page()
        if remember:
            self.save_session()

    def organize(self, *, mount=True):
        if self.template_leave_handler is not None:
            self.template_leave_handler(lambda: self.organize(mount=mount))
            return
        if self.busy:
            return
        if self.mode == "organize" and self.catalog.root == self.directory and not self.preferences_open:
            if mount and self.settings_page is None:
                self.show_gallery_page()
            if self.settings_page is not None:
                self.close_settings()
            elif self.inline_viewer is not None:
                self.close_inline()
            return
        if not self.close_settings(restore=False):
            return
        if self.catalog is None or self.catalog.root != self.directory:
            if not self.keep_record():
                return
            workspace = Catalog(self.directory, source=self.photo_source(self.directory))
            if self.photo_sources.get(str(self.directory), {}).get("state") != "temporary":
                snapshot = self.workspace_snapshot(workspace.root, workspace.source)
                if snapshot.is_file():
                    try:
                        workspace = Catalog.load(snapshot)
                    except (ValueError, KeyError, TypeError, OSError) as error:
                        messagebox.showerror("无法恢复分组", str(error), parent=self.root)
                        return
            self.catalog, self.record, self.dirty = workspace, None, False
        self.remember_position()
        self.enter_organizer(reuse=True, mount=mount)
        self.save_session()

    def enter_organizer(self, *, reuse=False, mount=True):
        self.close_inline()
        if self.loaded_catalog is not self.catalog:
            self.group_panel.pack_forget()
            self.load_catalog_metadata()
            self.loaded_catalog = self.catalog
        self.show_organizer_gallery(reuse=reuse, mount=mount)
        if mount and self.catalog.root in self.scan_cache:
            self.schedule_studio_preload()

    def load_catalog_metadata(self):
        try:
            self.catalog.ratings = self.read_photo_ratings(self.catalog.root, self.catalog.ratings)
        except (OSError, sqlite3.Error) as error:
            messagebox.showerror("无法读取本地评分", str(error), parent=self.root)
        try:
            saved = self.adjustment_store.load(self.business_root(self.catalog.root))
            superseded = self.adjustment_store.superseded(self.business_root(self.catalog.root))
            superseded.update(self.pilgrimage_store(self.catalog.root).archived_adjustment_paths())
            if saved or superseded:
                pairs = {item["path"]: item for item in [*self.catalog.adjustments, *saved]
                         if item["path"] not in superseded and self.catalog.source.accepts_split_path(
                             self.catalog.root, self.catalog.root / item["source"])}
                self.catalog.adjustments = list(pairs.values())
                self.catalog.assets = list(dict.fromkeys([
                    *self.catalog.assets, *(item["source"] for item in saved),
                ]))
        except (OSError, sqlite3.Error) as error:
            messagebox.showerror("无法读取本地调整配对", str(error), parent=self.root)
    def show_organizer_gallery(self, *, reuse, mount=True):
        self.browser_toolbar.pack_forget()
        self.mode, self.group_id = "organize", None
        self.show_gallery_feedback()
        self.activate_gallery("organize", mount=False)
        self.resize_thumbnails()
        self.update_format_label()
        self.rating_filter = None
        self.load_position(self.catalog.root)
        self.sync_organizer_tools()
        self.path.set(str(self.catalog.root))
        self.browse_button.state(["!selected"])
        self.organize_button.state(["selected"])
        if self.catalog.root not in self.scan_cache:
            self.gallery.set_sections([], reset=True)
        self.refresh(reuse=reuse)
        if mount:
            self.show_gallery_page()

    def workspace_snapshot(self, root, source):
        if source.raw_folder:
            return SETTINGS.parent / "LinkedSources" / catalog_key(root) / catalog_key(source.raw_folder) / "catalog.json"
        return SETTINGS.parent / "GroupWorkspaces" / catalog_key(root) / f"{source.mode}.json"

    def save_group_workspace(self):
        catalog = self.catalog
        if catalog is None:
            return True
        if self.photo_sources.get(str(catalog.root), {}).get("state") == "temporary" and catalog.source.raw_folder:
            return True
        path = self.workspace_snapshot(catalog.root, catalog.source)
        try:
            path.parent.mkdir(parents=True, exist_ok=True)
            catalog.save(path)
        except OSError as error:
            messagebox.showerror("无法自动保存分组", str(error), parent=self.root)
            return False
        return True

    def keep_record(self):
        return not (self.dirty or self.record) or self.save_group_workspace()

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

    def paired_raw(self, path):
        if self.mode != "organize":
            return self.browse_pairs.get(path)
        raw = self.catalog.pairs.get(self.catalog.name(path))
        if raw:
            candidate = self.catalog.root / raw
            if candidate.is_file():
                return candidate
        return None

    def photo_caption(self, path, *, paired=None):
        if not self.show_photo_names:
            return ""
        if paired is None:
            paired = self.paired_raw(path) is not None
        return path.stem if paired else path.name

    def set_gallery_address(self, address):
        if self.inline_base_path is None:
            self.path.set(address)
        else:
            self.inline_base_path = address

    def photo_tile(self, path, *, cover=False, missing=""):
        detail = ""
        if path in self.dates and self.dates[path]:
            detail = datetime.fromtimestamp(self.dates[path]).strftime("%Y-%m-%d %H:%M")
        relative = self.catalog.name(path) if self.mode == "organize" else str(path)
        rating = None
        if self.mode == "organize" and self.show_ratings:
            score = self.catalog.ratings.get(relative, 0)
            if self.inline_ratings:
                rating = score
            else:
                detail = ("★" * score + "☆" * (5 - score)) + (" · " + detail if detail else "")
        raw_path = self.paired_raw(path)
        caption = self.photo_caption(path, paired=raw_path is not None)
        return Tile("p:" + relative, caption, missing or detail, path, cover=cover, rating=rating, raw_path=raw_path)

    def render(self, *, reset=False):
        self.render_gallery(reset=reset)
        self.gallery_views[self.mode] = (self.gallery_key(), self.status.get(),
                                        self.inline_base_path or self.path.get())

    def update_directory_stats(self, ungrouped=None):
        if self.mode == "browse":
            self.directory_stats.set(f"{len(self.folders)} 个文件夹 · {len(self.photos)} 张照片")
            return
        catalog = self.catalog
        if ungrouped is None:
            owned = {name for group in catalog.groups for name in group.members}
            ungrouped = sum(name not in owned and (catalog.root / name).is_file() for name in catalog.assets)
        self.directory_stats.set(f"{len(catalog.groups)} 组 · {ungrouped} 张未分组")

    def toggle_organizer_folder(self, tile):
        if self.busy:
            return
        expanded = self.organizer_expansions.setdefault(self.catalog.root, set())
        expanded.symmetric_difference_update((tile.key,))
        self.render()

    def ordered_organizer_tiles(self, tiles, scope):
        sorter = self.organizer_rating_sort if self.grouping_view.get() == "星级分组" else self.organizer_sort
        field, direction = sorter.setting(scope)
        keys = {
            "组名": lambda tile: (tile.caption if tile.kind == "group" else tile.path.name).casefold(),
            "文件名": lambda tile: tile.path.name.casefold(),
            "拍摄时间": lambda tile: self.dates.get(tile.path) or None,
            "星级": lambda tile: self.catalog.ratings.get(self.catalog.name(tile.path), 0),
        }
        return sort_known(tiles, keys[field], direction == "降序")

    def render_gallery(self, *, reset=False):
        self.gallery.single_photo = self.click_mode == "单击"
        if self.mode == "browse":
            tiles = [self.photo_tile(p) for p in self.order(self.photos)]
            self.gallery.set_sections([(None, tiles)], reset=reset)
            self.update_directory_stats()
            self.status.set(self.source_summary if self.browse_pairs or self.photo_source(self.directory).raw_folder else "")
            return
        self.cover_button.grid_remove()
        self.tools.columnconfigure(self.cover_column, weight=0, uniform="")
        catalog = self.catalog
        groups = catalog.groups
        owned = {p for g in groups for p in g.members}
        ungrouped = [catalog.root / name for name in catalog.assets
                     if name not in owned and (catalog.root / name).is_file()]
        self.update_directory_stats(len(ungrouped))
        group = next((g for g in groups if g.id == self.group_id), None)
        headers = {}
        missing_by_group = catalog.missing_group_files()

        def members_of(g):
            absent = set(missing_by_group.get(g.id, ()))
            tiles = []
            for name in g.members:
                path = catalog.root / name
                if name in absent:
                    missing = "原片缺失"
                elif catalog.pairs.get(name) in absent:
                    missing = "配对 RAW 缺失"
                else:
                    missing = ""
                tiles.append(self.photo_tile(path, cover=name == g.cover, missing=missing))
            return self.ordered_organizer_tiles(
                tiles, "members")

        def versions_of(g):
            return [Tile("a:"+i["path"], "调整版 · "+Path(i["source"]).name, "原片 · "+i["source"],
                         Path(i["path"]), "adjusted") for i in catalog.adjustments if i["source"] in g.members]

        def group_capture_time(g):
            stamp = self.dates.get(catalog.root / g.cover)
            return datetime.fromtimestamp(stamp).strftime("%Y-%m-%d %H:%M") if stamp else ""

        def group_detail(g, *, show_time=True):
            count = len(missing_by_group.get(g.id, ()))
            return " · ".join(filter(None, (f"{len(g.members)} 张照片", f"{count} 个文件缺失" if count else "",
                                             group_capture_time(g) if show_time else "")))

        self.group_breadcrumb.pack_forget()
        if self.grouping_view.get() == "星级分组":
            buckets = [[] for _ in RATINGS]
            tiles = [self.photo_tile(catalog.root / name) for name in catalog.assets
                     if (catalog.root / name).is_file()]
            for tile in self.ordered_organizer_tiles(tiles, "members"):
                buckets[catalog.ratings.get(catalog.name(tile.path), 0)].append(tile)
            sections = []
            for score in (5, 4, 3, 2, 1, 0):
                if self.rating_filter is None or self.rating_filter == score:
                    photos = buckets[score]
                    sections.append((f"{score}★ · {RATINGS[score]} · {len(photos)} 张", photos))
            self.gallery.set_sections(sections, reset=reset)
            self.set_gallery_address(str(catalog.root) + "  ›  星级分组")
            self.status.set("选择照片后点击星级评分 · 0 星为未评分")
            return
        if group:
            self.tools.columnconfigure(self.cover_column, weight=1, uniform="scene")
            self.cover_button.grid(row=0, column=self.cover_column, sticky="nsew", padx=layout_units(3))
            self.set_gallery_address(f"{catalog.root}  ›  {group.name}")
            title = f"{group.name} · {group_detail(group)}"
            self.group_breadcrumb_label.configure(text=f"›  {title}")
            self.group_breadcrumb.pack(fill="x", pady=layout_units((6, 0)))
            headers[title] = Tile("g:" + group.id, group.name, path=catalog.root / group.cover, kind="group")
            sections = [(title, members_of(group))]
            versions = versions_of(group)
            if versions:
                sections.append(("调整结果", versions))
        else:
            self.group_id = None
            self.set_gallery_address(str(catalog.root))
            group_tiles = [
                Tile("g:" + g.id, g.name, group_detail(g), catalog.root / g.cover, "group")
                for g in groups
            ]
            tiles = self.ordered_organizer_tiles(group_tiles + [self.photo_tile(p) for p in ungrouped], "groups")
            by_id = {g.id: g for g in groups}
            if self.layout.get() == "列表":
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
                expanded = self.organizer_expansions.get(catalog.root, set())
                folders = []
                for tile in tiles:
                    if tile.kind != "group":
                        folders.append(RecommendationTile(**vars(tile)))
                        continue
                    listed = by_id[tile.key[2:]]
                    is_expanded = tile.key in expanded
                    tile = replace(tile, detail=group_detail(listed, show_time=False))
                    folders.append(RecommendationTile(**vars(tile), band=tile.key if is_expanded else None,
                                                      expanded=is_expanded,
                                                      date_line=group_capture_time(listed) or "拍摄时间未知"))
                    if is_expanded:
                        folders.extend(RecommendationTile(**vars(photo), band=tile.key)
                                       for photo in members_of(listed))
                sections = [(None, folders)]
            solo = {catalog.name(path) for path in ungrouped}
            standalone_versions = [Tile("a:"+i["path"], "调整版 · "+Path(i["source"]).name,
                                        "原片 · "+i["source"], Path(i["path"]), "adjusted")
                                   for i in catalog.adjustments if i["source"] in solo]
            if standalone_versions:
                sections.append(("单张照片的调整结果", standalone_versions))
        self.gallery.set_sections(sections, reset=reset, headers=headers)
        self.status.set("有未保存修改" if self.dirty else "")

    def sync_organizer_tools(self):
        if not self.review_tools.winfo_manager():
            self.review_tools.pack(before=self.gallery.master, fill="x")
        if self.grouping_view.get() == "场景分组":
            self.organizer_rating_sort.button.pack_forget()
            if not self.organizer_layout.winfo_manager():
                self.organizer_sort.button.pack(side="right", before=self.organizer_layout.master.pack_slaves()[0])
                self.organizer_layout.pack(side="right", after=self.organizer_sort.button, padx=layout_units(6))
            if not self.tools.winfo_manager():
                placement = {"before": self.rating_tools} if self.rating_tools in self.tools.master.pack_slaves() else {}
                self.group_separator.pack(side="left", fill="y", padx=layout_units(6), pady=layout_units(5), **placement)
                self.tools.pack(side="left", **placement)
        else:
            self.organizer_layout.pack_forget()
            self.organizer_sort.button.pack_forget()
            if not self.organizer_rating_sort.button.winfo_manager():
                button = self.organizer_rating_sort.button
                button.pack(side="right", before=button.master.pack_slaves()[0])
            self.group_separator.pack_forget()
            self.tools.pack_forget()
            self.group_panel.pack_forget()

    def select_grouping_view(self, by_rating):
        self.grouping_view.set("星级分组" if by_rating else "场景分组")
        self.change_grouping_view()

    def change_grouping_view(self):
        self.organizer_group_switch.select(int(self.grouping_view.get() == "星级分组"))
        self.close_inline()
        self.sync_organizer_tools()
        self.change_view()

    def change_view(self, _=None):
        self.rating_filter = None
        self.group_id = None
        self.render(reset=True)

    def rate_viewer_photo(self, tile, score):
        if self.busy or tile.kind != "photo" or tile.path is None:
            return False
        catalog = self.catalog
        root = self.directory
        source = self.photo_source(root)
        external = source.raw_folder is not None and tile.path.is_relative_to(source.raw_folder)
        if not tile.path.is_relative_to(root) and not external:
            return False
        name = asset_name(root, tile.path)
        if catalog and catalog.root == root:
            return self.save_ratings([name], score)
        try:
            previous = self.read_photo_ratings(root, {})
            affected = self.write_photo_ratings(root, [name], score)
            if any(previous.get(item, 0) != score for item in affected):
                self.save_linked_business()
        except (OSError, sqlite3.Error) as error:
            messagebox.showerror("无法保存评分", str(error), parent=self.root)
            return False
        self.status.set(f"已保存评分 · {score} 星")
        return True

    def viewer_metadata(self, photos):
        catalog = self.catalog
        covers = {catalog.root / group.cover for group in catalog.groups} if catalog else set()
        ratings = {}
        if self.show_ratings:
            if self.mode == "browse":
                try:
                    ratings.update({self.directory / name: score for name, score
                                    in self.read_photo_ratings(self.directory, {}).items()})
                except (OSError, sqlite3.Error) as error:
                    self.status.set(f"无法读取照片评分 · {error}")
            if catalog:
                ratings.update({catalog.root / name: score for name, score in catalog.ratings.items()})
        return tuple(
            replace(tile, cover=tile.cover or tile.path in covers,
                    rating=ratings.get(tile.path, 0) if self.show_ratings else None)
            if tile.kind == "photo" else tile
            for tile in photos
        )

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
            photos = tuple(photo for _, section in self.gallery.sections for photo in section
                           if photo.kind in ("photo", "adjusted") and photo.path is not None)
            index = next((i for i, photo in enumerate(photos) if photo.key == tile.key), None)
            if index is None:
                photos, index = (tile,), 0
            photos = self.viewer_metadata(photos)
            if self.preview_mode == "新窗口":
                PhotoViewer(self, photos, index)
            else:
                self.close_inline()
                if self.mode == "organize":
                    self.inline_group_panel = bool(self.group_panel.winfo_manager())
                    self.group_panel.pack_forget()
                    self.review_tools.pack_forget()
                self.gallery.master.pack_forget()
                self.inline_base_path = self.path.get()
                self.address_entry.configure(state="readonly")
                self.inline_viewer = PhotoViewer(self, photos, index, parent=self.gallery_panes[self.mode],
                                                close=self.close_inline, on_address=self.path.set)
                self.inline_viewer.window.pack(fill="both", expand=True)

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
        if not members or (len(groups) == 1 and set(members) == set(groups[0].members)):
            messagebox.showinfo("合并", "请选择要合并的照片或分组。", parent=self.root)
            return
        if len(members) == 1 and not groups:
            self.change_members(members, new=True)
        else:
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
        menu = tk.Menu(self.root, tearoff=False)
        photos = self.selected_photos()
        groups = self.selected_groups()
        if photos or groups:
            stars = tk.Menu(menu, tearoff=False)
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
            submenu = tk.Menu(menu, tearoff=False)
            members = photos + [n for g in groups for n in g.members]
            action = self.merge_members if groups else self.change_members
            for group in destinations:
                submenu.add_command(label=group.name, command=lambda g=group: action(members, g.id))
            menu.add_cascade(label="移动到分组" if photos else "合并到分组", menu=submenu)
        if menu.index("end") is not None:
            menu.tk_popup(event.x_root, event.y_root)

    def set_cover(self, group, member):
        if group.cover == member and group.manual_cover:
            return
        group.cover, group.manual_cover, self.dirty = member, True, True
        self.save_linked_business()
        self.render()

    def rename_group(self, group):
        name = simpledialog.askstring("重命名组", "组名", initialvalue=group.name, parent=self.root)
        if name and name.strip():
            if any(other is not group and other.name.casefold() == name.strip().casefold() for other in self.catalog.groups):
                messagebox.showerror("名称已使用", "请选择不同的组名。", parent=self.root)
                return
            group.name, self.dirty = name.strip(), True
            self.save_linked_business()
            self.render()

    def build_group_panel(self):
        panel = ttk.Frame(self.gallery_panes["organize"], padding=layout_units((20, 0, 20, 10)))
        parameters = ttk.Frame(panel)
        parameters.pack(fill="x")
        self.group_threshold = self.group_slider(
            parameters, 0, "相似度阈值", 0.78, "阈值越高，照片越难合并到同组。")
        self.group_weight = self.group_slider(
            parameters, 1, "空间特征权重", 0.40, "权重越高，越重视画面各区域的位置。")
        row = ttk.Frame(panel)
        row.pack(fill="x", pady=layout_units((5, 0)))
        self.group_devices = {"自动": "auto", "CPU": "cpu", "GPU (CUDA)": "cuda"}
        self.group_device = tk.StringVar(value="自动")
        ttk.Label(row, text="运行设备").pack(side="left", padx=layout_units((0, 5)))
        Choice(row, self.group_device, tuple(self.group_devices), width=12).pack(side="left")
        RoundedAction(row, text="收起", command=panel.pack_forget).pack(side="right")
        RoundedAction(row, text="开始分组", command=self.start_grouping, style="Accent.TButton").pack(side="right", padx=layout_units(6))
        self.group_hint = tk.StringVar()
        ttk.Label(panel, textvariable=self.group_hint, style="Muted.TLabel", wraplength=layout_units(800)).pack(anchor="w", pady=layout_units((4, 0)))
        return panel

    @staticmethod
    def group_slider(parent, row, label, default, hint):
        display = tk.StringVar(master=parent, value=f"{default:.2f}")
        value = tk.DoubleVar(master=parent, value=default)
        caption = ttk.Label(parent, text=label)
        caption.grid(row=row, column=0, sticky="w", padx=layout_units((0, 12)), pady=layout_units(3))
        scale, entry = slider_input(parent, display, from_=0, to=1, length=layout_units(170),
                                    takefocus=False, variable=value)
        scale.grid(row=row, column=1, sticky="ew")
        entry.grid(row=row, column=2, padx=layout_units((8, 12)), pady=layout_units(3))
        ttk.Label(parent, text=hint, style="Muted.TLabel").grid(row=row, column=3, sticky="w")

        def commit_entry():
            try:
                number = float(display.get())
            except ValueError:
                number = value.get()
            if 0 <= number <= 1:
                value.set(number)
            display.set(f"{value.get():.2f}")

        def adjust(number):
            value.set(round(number, 2))
            display.set(f"{value.get():.2f}")

        def set_from_pointer(event):
            adjust(scale.get(event.x, event.y))
            return "break"

        bind_numeric_scrub((caption,), value.get, adjust, step=.01, minimum=0, maximum=1)
        scale.bind("<ButtonPress-1>", set_from_pointer)
        scale.bind("<B1-Motion>", set_from_pointer)
        entry.bind_commit(commit_entry)
        return display

    def group_paths(self):
        root = self.catalog.root
        result = scan_source(root, self.catalog.source, FORMATS)
        self.use_source_scan(root, result)
        paths = dict.fromkeys([*result.photos, *(root / n for n in self.catalog.assets)])
        return self.order([p for p in paths if p.suffix.lower() in MODEL_FORMATS and p.is_file()
                           and self.catalog.source.accepts_split_path(root, p)])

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
        self.status.set("")
        self.group_progress_label.configure(text="GPU 预处理" if selected_device == "cuda" else "预处理")
        self.update_group_progress(0, len(paths), "")
        self.group_progress.pack(side="left", padx=layout_units((10, 0)))
        def calculate():
            groups, skipped = self.engine.group(root, paths, t, w,
                lambda count, total, detail: self.events.put(("group_progress", (count, total, detail))),
                device=selected_device)
            dates = {p: capture_key(p) for p in paths if p not in self.dates}
            return groups, skipped, paths, dates
        self.job("group", calculate)

    def update_group_progress(self, count, total, detail):
        if detail == "正在计算分组":
            self.group_progress_label.configure(text=detail)
        elif "GPU 预处理" in detail or "(cuda)" in detail or "（cuda）" in detail:
            self.group_progress_label.configure(text="GPU 预处理")
        self.group_progress_bar.configure(value=min(1, max(0, count / max(1, total))))
        self.group_progress_count.configure(text=f"{count}/{total}")

    def group_result(self, groups, skipped, paths, dates):
        previous_groups = self.catalog.groups
        self.catalog.groups = groups
        self.catalog.renumber_groups()
        self.catalog.assets = list(dict.fromkeys([*self.catalog.assets,
                                                 *(self.catalog.name(p) for p in paths)]))
        self.dates.update(dates)
        if groups or previous_groups:
            self.save_linked_business()
        self.dirty = True
        self.group_id = None
        self.render(reset=True)
        self.status.set(f"重新分组完成 · {len(groups)} 组 · 无法读取 {skipped} 张 · 有未保存修改")

    def default_record_path(self):
        root = self.catalog.root
        folder_name = root.name or root.drive[:1] or "根目录"
        return root / f"照片分组-{folder_name}.json"

    def save_record(self):
        if not self.catalog or self.busy:
            return False
        selected = filedialog.asksaveasfilename(parent=self.root, defaultextension=".json",
                   initialdir=self.record.parent if self.record else self.catalog.root,
                   initialfile=self.default_record_path().name,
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
        self.save_group_workspace()
        self.save_session()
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
        self.photo_sources.setdefault(str(catalog.root), catalog.source.serialize())
        self.scan_cache.pop(catalog.root, None)
        self.save_group_workspace()
        self.enter_organizer()
        self.save_session()

    def group_archive_menu(self):
        self.show_toolbar_menu(self.group_actions["分组存档  ▼"], (
            ("", "保存分组", "将当前分组保存为存档文件", self.save_record),
            ("", "加载分组", "从已有存档恢复分组", self.load_record),
        ), icon_font="Segoe MDL2 Assets")

    def directory_sync_menu(self):
        self.show_toolbar_menu(self.directory_sync_button, (
            ("⇥", "写入磁盘", "按当前分组整理实际文件夹", self.apply),
            ("undo", "恢复目录结构", "撤销上一次目录写入", self.undo_apply),
        ))

    def show_toolbar_menu(self, button, actions, *, icon_font=None):
        if self.busy:
            return
        panel = PopupWindow(self.root, background=LINE, padx=1, pady=1)
        panel.withdraw()
        panel.overrideredirect(True)
        panel.transient(self.root)

        def choose(action):
            panel.destroy()
            action()

        for index, (icon, title, hint, action) in enumerate(actions):
            if index:
                ttk.Separator(panel).pack(fill="x")
            vector = icon == "undo"
            separate_icon = vector or icon_font is not None
            row = ttk.Frame(panel) if separate_icon else panel
            if separate_icon:
                row.pack(fill="x")
            item = tk.Button(row, text=f"{icon}   {title}\n      {hint}" if not separate_icon else f"{title}\n{hint}",
                             anchor="w", justify="left",
                             background=CARD, foreground=TEXT, activebackground=LINE, activeforeground=TEXT,
                             relief="flat", borderwidth=0, padx=layout_units(12), pady=layout_units(8),
                             command=lambda callback=action: choose(callback))
            if separate_icon:
                item.pack(side="right", fill="x", expand=True)
                if vector:
                    glyph = tk.Canvas(row, width=layout_units(18), height=layout_units(18),
                                      highlightthickness=0, background=CARD)
                    def paint_icon(event, glyph=glyph, icon=icon):
                        glyph.delete("all")
                        draw_icon(glyph, icon, event.width/2, event.height/2, TEXT)
                    glyph.bind("<Configure>", paint_icon)
                else:
                    glyph = tk.Label(row, text=icon, font=(icon_font, 11), background=CARD, foreground=TEXT)
                glyph.pack(side="left", padx=layout_units((12, 0)))
                glyph.bind("<Button-1>", lambda _, control=item: control.invoke())
            else:
                item.pack(fill="x")
            item.bind("<Return>", lambda event: event.widget.invoke())
        panel.update_idletasks()
        panel.place_at(button, panel.winfo_reqwidth(), panel.winfo_reqheight())
        panel.deiconify()
        panel.focus_set()
        panel.grab_set()
        panel.bind("<Escape>", lambda _: panel.destroy())
        panel.bind("<ButtonPress-1>", lambda e: panel.destroy() if e.widget is panel and
                   not (0 <= e.x < panel.winfo_width() and 0 <= e.y < panel.winfo_height()) else None)

    def apply(self):
        if self.busy or not self.catalog:
            return
        catalog = self.catalog
        operation = DirectoryWrite(catalog.root, catalog.source.raw_folder)
        record = self.record
        if record is None:
            default = self.default_record_path()
            record = default
            number = 2
            while record.exists() or record.is_symlink():
                record = default.with_stem(f"{default.stem}-{number}")
                number += 1
        def write(plan, mode, sidecars, use_cover, destination):
            if self.record is None and (record.exists() or record.is_symlink()):
                messagebox.showerror("无法写入目录", "分组记录文件已存在，请重新预览。", parent=self.root)
                return
            self.run_directory_write(
                plan, f"已移动 {len(plan)} 个文件" if plan else "已检查分组文件夹图标",
                lambda: operation.apply(catalog, plan, record, use_cover, mode=mode, sidecars=sidecars,
                                        destination=destination),
                saved_record=record,
            )

        show_write_preview(self.root, catalog, operation, record, write, self.current_format())

    def undo_apply(self):
        if self.busy or not self.directory:
            return
        catalog = self.catalog
        if catalog is None or catalog.root != self.directory:
            catalog = Catalog(self.directory, source=self.photo_source(self.directory))
        record = self.record if catalog is self.catalog else None
        operation = DirectoryWrite(catalog.root, catalog.source.raw_folder)
        if not operation.pending:
            messagebox.showinfo("撤销写入", "此目录没有可撤销的写入。", parent=self.root)
            return
        try:
            plan = operation.undo_plan()
        except (OSError, ValueError, TypeError, KeyError) as error:
            messagebox.showerror("无法撤销写入", str(error), parent=self.root)
            return
        if messagebox.askyesno("撤销写入", f"将 {len(plan)} 张照片移回写入前的位置。继续吗？",
                               parent=self.root):
            self.run_directory_write(
                plan, f"已撤销写入，恢复 {len(plan)} 张照片",
                lambda: operation.undo(catalog, plan, record),
            )

    def run_directory_write(self, plan, summary, action, *, saved_record=None):
        if not self.save_linked_business():
            return
        self.busy = True
        self.status.set("正在更新文件夹")
        root = self.directory

        def move():
            errors = action()
            try:
                self.thumbnails.relocate(plan)
            except (OSError, sqlite3.Error) as error:
                errors.append(f"缩略图缓存未迁移：{error}")
            replacements = {asset_name(root, a): asset_name(root, b) for a, b in plan}
            for store in (self.rating_store, self.adjustment_store):
                try:
                    store.move(root if store is self.rating_store else self.business_root(root), replacements)
                except (OSError, sqlite3.Error) as error:
                    errors.append(str(error))
            return summary, "\n".join(errors), saved_record, root, replacements

        self.job("moved", move)

    def close(self):
        if self.template_leave_handler is not None:
            self.template_leave_handler(self.close, closing=True)
            return
        if self.busy:
            messagebox.showinfo("操作仍在运行", "完成后可以关闭程序。", parent=self.root)
            return
        if self.keep_record() and self.leave_pilgrimage_workspace(self.suspended_page or self.settings_page):
            self.save_session()
            if self.poll_task is not None:
                self.root.after_cancel(self.poll_task)
                self.poll_task = None
            self.cancel_studio_preload()
            self.folder_watch.close()
            if self.pilgrimage_page is not None:
                self.pilgrimage_page.cancel()
                self.pilgrimage_page.save_view()
            for gallery in self.galleries.values():
                gallery.close()
            self.pool.shutdown(wait=False, cancel_futures=True)
            self.preview_pool.shutdown(wait=False, cancel_futures=True)
            self.root.destroy()


def main():
    window = create_root()
    PhotoManager(window)
    window.mainloop()
