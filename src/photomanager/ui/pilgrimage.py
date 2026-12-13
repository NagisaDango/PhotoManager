"""Screenshot-driven matching and adjustment workspace."""
from copy import deepcopy
from pathlib import Path
from queue import Empty, Queue
from threading import Event
import sqlite3
import tkinter as tk
from tkinter import filedialog, messagebox, ttk

from PIL import Image, ImageOps, ImageTk

from photomanager.storage.pilgrimage import MODES, SCREENSHOT_FORMATS
from photomanager.vision.pilgrimage import index_snapshot, rank, search_library
from .component_styles import canvas_colors
from .controls import Choice, RoundedAction, round_box
from .deletion_mode import DeletionMode, delete_button
from .dpi import layout_pixels, layout_units
from .drawn_controls import CanvasScale, CanvasScrollbar
from .gallery import Gallery, Tile
from .pilgrimage_cards import PairedGallery, PairedTile, ScreenshotGallery, ScreenshotTile, Tooltip
from .recommendation_gallery import RecommendationGallery, RecommendationTile
from .recommendation_sort import RecommendationSort, sort_known
from .studio import watch_preview

STATUSES = ("全部状态", "待匹配", "未找到匹配", "有推荐", "已配对", "无对应实拍")
FILE_TYPES = [("动漫截图", " ".join("*" + ext for ext in sorted(SCREENSHOT_FORMATS)))]
MANUAL_SCOPES = ("全部照片", "分组照片", "未分组照片")


def action(parent, text, command, *, side="left", **kwargs):
    button = RoundedAction(parent, text=text, command=command, **kwargs)
    button.pack(side=side, padx=layout_units(3))
    return button


def gallery_panel(parent, app, open_tile, selection=lambda count: None, menu=None, gallery_type=Gallery):
    panel = ttk.Frame(parent)
    panel.pack(fill="both", expand=True)
    gallery = gallery_type(panel, open_tile, menu or (lambda *_: None), lambda *_: None,
                      selection, app.thumbnails)
    scroll = CanvasScrollbar(panel, command=gallery.scroll)
    # Keep the viewport width stable when showing the bar in the gallery margin.
    gallery.configure(yscrollcommand=lambda first, last: scroll.set_auto(
        first, last, overlay=True, relx=1, relheight=1, anchor="ne"))
    gallery.pack(side="left", fill="both", expand=True)
    return gallery


def threshold_control(parent, value, apply):
    def commit(_=None):
        try:
            number = min(1, max(0, float(text.get())))
        except ValueError:
            number = scale.get()
        change(number)

    def change(number):
        number = round(float(number), 2)
        text.set(f"{number:.2f}")
        if abs(scale.get() - number) > .0001:
            scale.set(number)
        apply(number)

    text = tk.StringVar(master=parent, value=f"{value:.2f}")
    entry = ttk.Entry(parent, width=6, textvariable=text)
    entry.pack(side="right")
    scale = ttk.Scale(parent, from_=0, to=1)
    scale.set(value)
    scale.configure(command=change)
    scale.pack(side="left", fill="x", expand=True, padx=layout_units((0, 8)))
    entry.bind("<Return>", commit)
    entry.bind("<FocusOut>", commit)


class ReferencePreview(tk.Canvas):
    def __init__(self, parent, app):
        super().__init__(parent, height=1, width=1, highlightthickness=0)
        self.app = app
        self.path = self.picture = self.display = None
        self.task = None
        self.bind("<Configure>", self.schedule)
        self.bind("<<ThemeChanged>>", self.schedule)
        self.bind("<Destroy>", self.close)

    def close(self, _):
        if self.task is not None:
            self.after_cancel(self.task)

    def load(self, path):
        if path == self.path:
            return
        self.path, self.picture = path, None
        self.schedule()
        if path is not None:
            def decode():
                from photomanager.vision.photo_decode import open_photo
                with open_photo(path, preview=True) as source:
                    picture = ImageOps.exif_transpose(source).convert("RGB")
                    picture.thumbnail((1600, 1000))
                    return picture

            def ready(result):
                try:
                    self.picture = result.result()
                except (OSError, ValueError):
                    self.picture = None
                self.schedule()

            future = self.app.previews.request("pilgrimage-reference", (path,), decode)
            watch_preview(self, future, ready, lambda: self.path == path)

    def schedule(self, _=None):
        if self.task is None:
            self.task = self.after_idle(self.paint)

    def paint(self):
        self.task = None
        background, _ = canvas_colors(self)
        self.configure(background=background)
        self.delete("all")
        if self.picture is not None:
            image = ImageOps.contain(self.picture, (max(1, self.winfo_width()), max(1, self.winfo_height())))
            self.display = ImageTk.PhotoImage(image, master=self)
            x, y = self.winfo_width() / 2, self.winfo_height() / 2
            self.create_image(x, y, image=self.display)


class Pilgrimage:
    def __init__(self, app, page, store):
        self.app, self.page, self.store = app, page, store
        self.catalog = app.catalog
        self.view = store.data["view"]
        self.selected = self.view.get("selected")
        self.mode = tk.StringVar(master=page, value=self.view.get("mode", MODES[0]))
        self.filter = tk.StringVar(master=page, value=self.view.get("filter", STATUSES[0]))
        self.progress = tk.StringVar(master=page)
        self.title = tk.StringVar(master=page)
        saved_layout = self.view.get("recommendation_layout")
        self.recommendation_view = tk.StringVar(master=page, value="列表" if saved_layout == "列表" else "文件夹")
        self.manual_recommendations = False
        self.recommendation_selections = {}
        self.recommendation_expansions = {}
        self.inline_recommendation_expansions = {}
        self.recommendation_folder = None
        self.recommendation_context = None
        self.refreshing_recommendations = False
        self.job = None
        self.validation = None
        self.selector_open = False
        self.workspace = None
        self.group_history = []
        self.header = ttk.Frame(page)
        self.header.pack(fill="x")
        left_toggle = app.icon_button(self.header, "\ue8a0", "显示或隐藏截图栏", lambda: self.sidebar("left"))
        left_toggle.pack(side="left")
        action(self.header, "+ 导入截图", self.import_menu)
        right_toggle = app.icon_button(self.header, "\ue8a0", "显示或隐藏配对栏", lambda: self.sidebar("right"))
        right_toggle.pack(side="right")
        self.search_progress = ttk.Label(self.header, textvariable=self.progress)

        self.delete_notice = tk.Canvas(page, borderwidth=0, highlightthickness=0)
        self.delete_notice_timer = None
        self.delete_notice_record = None
        self.delete_notice_card = self.delete_notice.create_polygon(0, 0, 0, 0, smooth=True, splinesteps=12)
        self.delete_notice_ring = self.delete_notice.create_oval(0, 0, 0, 0)
        self.delete_notice_check = self.delete_notice.create_line(0, 0, 0, 0, 0, 0, capstyle="round", joinstyle="round")
        self.delete_notice_body = ttk.Frame(self.delete_notice, style="Notice.TFrame")
        ttk.Button(self.delete_notice_body, text="×", style="Notice.TButton", width=3,
                   command=self.dismiss_delete_notice).pack(side="right")
        ttk.Button(self.delete_notice_body, text="撤销", style="Undo.Notice.TButton", width=5,
                   command=self.undo_delete).pack(side="right")
        self.delete_notice_text = ttk.Label(self.delete_notice_body, style="Notice.TLabel")
        self.delete_notice_text.pack(side="left", fill="x", expand=True)
        self.delete_notice.bind("<Configure>", self.draw_delete_notice)
        self.delete_notice.bind("<<ThemeChanged>>", self.draw_delete_notice)
        self.delete_notice.bind("<Destroy>", self.cancel_delete_notice_timer)
        page.bind("<Configure>", self.position_delete_notice, add=True)
        page.bind("<<LayoutDpiChanged>>", self.position_delete_notice, add=True)

        self.columns = ttk.Panedwindow(page, orient="horizontal")
        self.columns.pack(fill="both", expand=True, pady=layout_units(6))
        self.left = ttk.Frame(self.columns)
        self.center = ttk.Frame(self.columns, width=layout_units(440))
        self.right = ttk.Frame(self.columns)
        for pane in (self.left, self.right):
            pane.pack_propagate(False)
            pane.configure(width=layout_units(140))
        for pane, weight in ((self.left, 0), (self.center, 1), (self.right, 0)):
            self.columns.add(pane, weight=weight)
        left_header = self.left_header = ttk.Frame(self.left)
        left_header.pack(fill="x")
        self.screenshot_title = ttk.Label(left_header, style="Section.TLabel")
        self.screenshot_title.pack(side="left", padx=layout_units(6))
        Choice(left_header, self.filter, STATUSES, self.change_filter, width=12).pack(side="left")
        self.shots = gallery_panel(self.left, app, self.choose_screenshot, self.update_screenshot_selection,
                                   gallery_type=ScreenshotGallery)
        self.screenshot_delete = delete_button(left_header, "删除截图",
                                               lambda: self.delete_screenshots(self.shots.selected))
        self.screenshot_delete.pack(side="right", padx=layout_units(2))
        self.screenshot_select_all = action(left_header, "全选", self.shots.toggle_all, side="right",
                                            style="Ghost.TButton", min_width=68)
        self.shots.bind("<Configure>", lambda event: self.fit_gallery_cards(self.shots, event.width), add=True)
        self.vertical = ttk.Panedwindow(self.center, orient="vertical")
        self.vertical.pack(fill="both", expand=True)
        reference_area = self.reference_area = ttk.Frame(self.vertical)
        recommendation_area = ttk.Frame(self.vertical)
        if not self.view.get("recommendations_maximized"):
            self.vertical.add(reference_area, weight=65)
        self.vertical.add(recommendation_area, weight=35)
        self.center_drag = False
        self.vertical.bind("<Configure>", self.position_center_sash, add=True)
        self.vertical.bind("<ButtonPress-1>", self.start_center_drag, add=True)
        self.vertical.bind("<B1-Motion>", self.drag_center_sash, add=True)
        self.vertical.bind("<ButtonRelease-1>", self.save_center_sash, add=True)
        head = ttk.Frame(reference_area)
        head.pack(fill="x")
        ttk.Label(head, textvariable=self.title, style="Section.TLabel").pack(side="left")
        self.reference = ReferencePreview(reference_area, app)
        self.reference.pack(fill="both", expand=True)
        self.build_recommendation_toolbar(recommendation_area)
        self.build_recommendation_footer(recommendation_area)
        self.recommendation_folder_bar = ttk.Frame(recommendation_area)
        action(self.recommendation_folder_bar, "‹ 返回文件夹", self.leave_recommendation_folder, style="Ghost.TButton")
        self.recommendation_folder_title = ttk.Label(self.recommendation_folder_bar, style="Section.TLabel")
        self.recommendation_folder_title.pack(side="left", padx=layout_units(6))
        self.recommendations = gallery_panel(recommendation_area, app, self.open_recommendation,
                                             self.select_recommendations, self.recommendation_menu,
                                             gallery_type=RecommendationGallery)
        self.recommendations.on_toggle_folder = self.toggle_recommendation_folder
        self.recommendations.card_scale = .82
        self.recommendations.bind("<Configure>", lambda event: self.fit_recommendation_grid(event.width), add=True)
        self.recommendation_empty = ttk.Label(self.recommendations.master, style="Muted.TLabel",
                                               justify="center", wraplength=layout_units(215))
        right_header = self.right_header = ttk.Frame(self.right)
        right_header.pack(fill="x")
        self.paired_title = ttk.Label(right_header, text="配对照片", style="Section.TLabel")
        self.paired_title.pack(side="left", padx=layout_units(6), pady=layout_units(4))
        self.right_gallery = gallery_panel(self.right, app, self.open_right, self.update_pair_selection,
                                           menu=self.right_menu, gallery_type=PairedGallery)
        self.right_gallery.bind("<Configure>", lambda event: self.fit_gallery_cards(self.right_gallery, event.width),
                                add=True)
        self.pair_highlight = None
        self.pair_deletion = DeletionMode(right_header, "删除配对", self.change_pair_deletion)
        self.pair_deletion.button.configure(command=self.toggle_pair_deletion)
        self.pair_deletion.button.pack(side="right", padx=layout_units(2))
        self.pair_select_all = RoundedAction(right_header, text="全选", command=self.right_gallery.toggle_all,
                                             style="Ghost.TButton", min_width=68)
        self.right_empty = ttk.Frame(self.right_gallery.master, style="Design.Bg.TFrame")
        self.right_empty_icon = ttk.Label(self.right_empty, anchor="center", style="Muted.TLabel")
        self.right_empty_icon.pack()
        self.right_empty_title = ttk.Label(self.right_empty, anchor="center", style="Section.TLabel")
        self.right_empty_title.pack(pady=layout_units((4, 2)))
        self.right_empty_hint = ttk.Label(self.right_empty, anchor="center", justify="center", style="Muted.TLabel")
        self.right_empty_hint.pack()
        self.right_gallery.master.bind("<Configure>", lambda event: self.right_empty_hint.configure(
            wraplength=max(1, event.width - layout_pixels(self.right)(24))), add=True)
        self.sidebar_buttons = {"left": left_toggle.winfo_children()[0], "right": right_toggle.winfo_children()[0]}
        for side in self.sidebar_buttons:
            self.view.pop(side + "_collapsed", None)
            self.update_sidebar_button(side, collapsed=False)
        self.page.bind("<Map>", self.restore_columns, add=True)
        self.page.bind("<Unmap>", lambda _: self.save_view(), add=True)
        saved_sidebar_widths = self.view.get("sidebar_width_dip", {})
        remembered = [saved_sidebar_widths[side] for side in ("left", "right") if side in saved_sidebar_widths]
        common_width = round(sum(remembered) / len(remembered)) if remembered else None
        self.sidebar_widths = dict.fromkeys(("left", "right"), common_width)
        self.sidebar_sash_width = 0
        self.sidebar_drag = None
        self.columns.bind("<Configure>", lambda _: self.position_sidebars(), add=True)
        self.columns.bind("<ButtonPress-1>", self.start_sidebar_drag, add=True)
        self.columns.bind("<B1-Motion>", self.drag_sidebar, add=True)
        self.columns.bind("<ButtonRelease-1>", self.save_columns, add=True)
        for pane in (self.left, self.center, self.right):
            pane.bind("<Map>", lambda _: self.columns.after_idle(self.position_sidebars), add=True)
            pane.bind("<Configure>", self.measure_sidebar_sash, add=True)
        self.restore_selection()

    @staticmethod
    def update_select_all(button, gallery):
        button.configure(text="取消全选" if gallery.all_selected else "全选")
        button.state(["!disabled" if gallery.order else "disabled"])

    def update_screenshot_selection(self, total):
        self.update_select_all(self.screenshot_select_all, self.shots)
        self.screenshot_delete.state(["!disabled" if total else "disabled"])
        self.update_search_button()

    def update_pair_selection(self, _):
        self.update_select_all(self.pair_select_all, self.right_gallery)

    def change_pair_deletion(self):
        gallery = self.right_gallery
        gallery.card_press = gallery.anchor = None
        if self.pair_deletion.active:
            self.pair_highlight = next(iter(gallery.selected), None)
            gallery.selected.clear()
            gallery.on_delete = self.remove_pairs
            self.pair_select_all.pack(side="right", padx=layout_units(3))
        else:
            gallery.selected = {self.pair_highlight} if self.pair_highlight in gallery.order else set()
            gallery.on_delete = None
            self.pair_select_all.pack_forget()
            self.pair_highlight = None
        gallery.changed()

    def toggle_pair_deletion(self):
        if self.app.busy:
            return
        if not self.pair_deletion.active:
            self.pair_deletion.set(True)
        elif not self.right_gallery.selected or self.remove_pairs(self.right_gallery.selected):
            self.pair_deletion.set(False)

    @property
    def current(self):
        return self.store.screenshots.get(self.selected)

    def restore_columns(self, _=None):
        def position():
            self.shots.scroll("moveto", self.view.get("screenshot_scroll", 0))
            self.right_gallery.scroll("moveto", self.view.get("paired_scroll", self.view.get("candidate_scroll", 0)))
            self.position_sidebars()
            self.position_center_sash()
        self.page.after_idle(position)

    @staticmethod
    def fit_gallery_cards(gallery, width, *, preferred_width=128):
        px = layout_pixels(gallery)
        gap = px(type(gallery).GAP)
        usable = max(1, width - 2 * gap)
        columns = max(1, (usable + gap) // (px(preferred_width) + gap))
        card_width = max(1, (usable - (columns - 1) * gap) // columns)
        gallery.responsive_columns = columns
        gallery.card_scale = card_width / px(type(gallery).WIDTH)
        gallery.refresh_viewport()

    def center_sash_position(self, position):
        height = self.vertical.winfo_height()
        px = layout_pixels(self.vertical)
        available = max(0, height - px(6))
        reference_min = min(px(120), round(available * .46))
        recommendation_min = min(px(140), available - reference_min)
        return max(reference_min, min(position, available - recommendation_min))

    def position_center_sash(self, _event=None):
        height = self.vertical.winfo_height()
        if height > 1 and not self.center_drag and len(self.vertical.panes()) == 2:
            position = round(height * self.view.get("center_ratio", .65))
            self.vertical.sashpos(0, self.center_sash_position(position))

    def start_center_drag(self, event):
        self.center_drag = str(self.vertical.identify(event.x, event.y)).isdigit()

    def drag_center_sash(self, event):
        if self.center_drag and len(self.vertical.panes()) == 2:
            self.vertical.sashpos(0, self.center_sash_position(event.y))
            return "break"

    def save_center_sash(self, _event):
        if not self.center_drag:
            return
        self.center_drag = False
        height = self.vertical.winfo_height()
        if height > 1 and len(self.vertical.panes()) == 2:
            size = self.center_sash_position(self.vertical.sashpos(0))
            self.vertical.sashpos(0, size)
            self.view["center_ratio"] = size / height
            self.store.save()

    def toggle_recommendation_size(self):
        self.set_recommendation_size(len(self.vertical.panes()) == 2)

    def set_recommendation_size(self, maximized):
        if maximized:
            self.vertical.forget(self.reference_area)
        else:
            self.vertical.insert(0, self.reference_area, weight=65)
            self.vertical.after_idle(self.position_center_sash)
        self.view["recommendations_maximized"] = maximized
        self.recommendation_size.state(["selected" if maximized else "!selected"])
        self.draw_recommendation_size_icon()
        self.store.save()

    def measure_sidebar_sash(self, _=None):
        panes = self.columns.panes()
        left_pane, right_pane = ((self.left, self.center) if str(self.left) in panes
                                 else (self.center, self.right))
        if not (left_pane.winfo_ismapped() and right_pane.winfo_ismapped()):
            return
        width = right_pane.winfo_x() - left_pane.winfo_x() - left_pane.winfo_width()
        if width > 0 and width != self.sidebar_sash_width:
            self.sidebar_sash_width = width
            self.columns.after_idle(self.position_sidebars)

    def sidebar_bounds(self):
        panes = self.columns.panes()
        visible = [side for side in ("left", "right") if str(getattr(self, side)) in panes]
        width = self.columns.winfo_width()
        px = layout_pixels(self.columns)
        available = max(0, width - px(250) - self.sidebar_sash_width * len(visible))
        minimum_width = max(px(140), self.left_header.winfo_reqwidth(), self.right_header.winfo_reqwidth())
        minimum_width = min(minimum_width, available // max(1, len(visible)))
        minimum = dict.fromkeys(visible, minimum_width)
        return panes, visible, width, available, minimum

    def preferred_sidebar_width(self, side, width):
        px = layout_pixels(self.columns)
        saved = self.sidebar_widths[side]
        return max(px(140), px(saved) if saved is not None else round(width * .15))

    def position_sidebars(self):
        panes, visible, width, available, minimum = self.sidebar_bounds()
        if not visible or width <= 1 or self.sidebar_drag is not None:
            return
        sizes = {side: max(minimum[side], self.preferred_sidebar_width(side, width)) for side in visible}
        excess = sum(sizes.values()) - available
        if excess > 0:
            adjustable = sum(size - minimum[side] for side, size in sizes.items())
            sizes = {side: minimum[side] + round((size - minimum[side]) * (adjustable - excess) / max(1, adjustable))
                     for side, size in sizes.items()}
        if "left" in sizes:
            self.columns.sashpos(0, sizes["left"])
        if "right" in sizes:
            self.columns.sashpos(len(panes) - 2, width - self.sidebar_sash_width - sizes["right"])

    def start_sidebar_drag(self, event):
        panes, visible, *_ = self.sidebar_bounds()
        sash = self.columns.identify(event.x, event.y)
        if str(sash).isdigit() and visible:
            index = int(sash)
            if index < len(visible):
                self.sidebar_drag = visible[index]

    def drag_sidebar(self, event):
        side = self.sidebar_drag
        if side is None:
            return
        panes, visible, width, available, minimum = self.sidebar_bounds()
        if side not in visible:
            return
        index = visible.index(side)
        opposite = 0
        if len(visible) == 2:
            opposite = width - self.sidebar_sash_width - self.columns.sashpos(1) if side == "left" else self.columns.sashpos(0)
        desired = event.x if side == "left" else width - self.sidebar_sash_width - event.x
        size = max(minimum[side], min(max(minimum[side], available - opposite), desired))
        self.columns.sashpos(index, size if side == "left" else width - self.sidebar_sash_width - size)
        return "break"

    def save_view(self):
        self.view["screenshot_scroll"] = self.shots.yview()[0]
        self.view["paired_scroll"] = self.right_gallery.yview()[0]
        self.store.save()

    def save_columns(self, event):
        side, self.sidebar_drag = self.sidebar_drag, None
        if side is None:
            return
        panes, visible, width, _, minimum = self.sidebar_bounds()
        index = visible.index(side)
        position = self.columns.sashpos(index)
        size = position if side == "left" else width - self.sidebar_sash_width - position
        scale = layout_pixels(self.columns)(100) / 100
        self.sidebar_widths[side] = round(max(minimum[side], size) / scale)
        self.view["sidebar_width_dip"] = {key: value for key, value in self.sidebar_widths.items() if value is not None}
        self.position_sidebars()
        self.store.save()

    def update_sidebar_button(self, side, collapsed):
        self.sidebar_buttons[side].state(["!selected" if collapsed else "selected"])

    def sidebar(self, side):
        self.sidebar_drag = None
        pane = getattr(self, side)
        collapsed = str(pane) in self.columns.panes()
        if collapsed:
            self.columns.forget(pane)
        else:
            pane.configure(width=self.preferred_sidebar_width(side, self.columns.winfo_width()))
            if side == "left":
                self.columns.insert(0, pane, weight=0)
            else:
                self.columns.add(pane, weight=0)
        self.update_sidebar_button(side, collapsed)
        self.page.after_idle(self.position_sidebars)
        if not collapsed:
            # On Windows a newly inserted pane can still have a zero allocation
            # during the first idle pass. Restore again after Tk has laid it out.
            self.columns.after(20, self.position_sidebars)

    def restore_selection(self):
        self.catalog = self.app.catalog
        self.groups = {name: group for group in self.catalog.groups for name in group.members}
        signature = (tuple(self.catalog.assets), tuple((group.cover, tuple(group.members))
                                                        for group in self.catalog.groups))
        if signature != getattr(self, "library_signature", None):
            self.library = {mode: search_library(self.catalog, mode) for mode in MODES}
            self.library_signature = signature
        if self.workspace is not None:
            self.workspace.update_status()
        self.refresh()
        self.validate_rankings()

    def validate_rankings(self):
        saved = self.store.data["index"]
        if not saved or self.job is not None or self.validation is not None:
            return
        libraries = {mode: self.library[mode] for mode in saved}
        future = self.validation = self.app.pool.submit(
            lambda: {mode: index_snapshot(self.app.engine, library) for mode, library in libraries.items()})
        def ready(result):
            self.validation = None
            if self.job is not None:
                return
            try:
                updated = result.result()
            except OSError:
                return
            changes = [self.store.update_index(mode, current) for mode, current in updated.items()]
            if any(changes):
                self.store.save()
                if self.page.winfo_ismapped():
                    self.refresh()
        watch_preview(self.page, future, ready, lambda: self.validation is future)

    def ranking(self, item=None, *, show_low=False):
        item = self.current if item is None else item
        if not item:
            return []
        mode = self.mode.get()
        library = self.library[mode]
        threshold = self.store.threshold(item, mode)
        return [(photo, score) for photo, score in item["results"].get(mode, [])
                if photo in library and (show_low or score >= threshold)]

    def status(self, item):
        return self.store.status(item, self.mode.get(), self.ranking(item))

    def refresh(self, *, keep_preview=False):
        items = self.store.screenshots
        self.shown = [key for key, item in items.items()
                      if self.filter.get() == STATUSES[0] or self.status(item) == self.filter.get()]
        keep_preview = keep_preview and self.selected in items
        if self.selected not in self.shown and not (keep_preview or self.workspace or self.selector_open):
            self.selected = self.shown[0] if self.shown else None
        self.shots.preview_key = self.selected
        tiles = []
        for key in self.shown:
            shot = items[key]
            tiles.append(ScreenshotTile(key, shot["name"], self.status(shot), self.store.picture(key),
                                        pairs=len(set(shot["pairs"]))))
        self.shots.set_sections([(None, tiles)])
        self.screenshot_title.configure(text=f"截图（{len(items)}）")
        item = self.current
        self.title.set(f"{item['name']} · {self.status(item)} · {item['size'][0]}×{item['size'][1]}" if item else "导入动漫截图开始巡礼")
        self.missing.configure(text="取消无对应标记" if item and item["missing"] else "无对应实拍")
        pairs = set(item["pairs"]) if item else set()
        self.workspace_button.configure(text=f"选片与调整 ({len(pairs)})  ›")
        self.missing.state(["!disabled" if item else "disabled"])
        available = set(self.catalog.assets) | self.groups.keys()
        ready = bool(pairs & available)
        self.workspace_button.state(["!disabled" if ready else "disabled"])
        self.reference.load(self.store.picture(self.selected) if item else None)
        self.refresh_recommendations()
        self.refresh_right()

    def change_mode(self):
        self.update_recommendation_view_controls()
        self.view["mode"] = self.mode.get()
        self.store.save()
        self.refresh()

    def change_filter(self):
        self.view["filter"] = self.filter.get()
        self.store.save()
        self.refresh()

    def choose_screenshot(self, tile):
        self.select(tile.key)

    def select(self, key):
        if key != self.selected and key in self.store.screenshots:
            self.selected = self.view["selected"] = key
            self.store.save()
            self.refresh()

    def step(self, direction):
        if self.selected in self.shown:
            index = self.shown.index(self.selected)
            target = min(len(self.shown) - 1, max(0, index + direction))
            self.select(self.shown[target])

    def import_menu(self):
        menu = tk.Menu(self.page, tearoff=False)
        menu.add_command(label="选择一张或多张截图", command=self.import_images)
        menu.add_command(label="导入截图文件夹", command=lambda: self.import_images(folder=True))
        menu.tk_popup(self.header.winfo_pointerx(), self.header.winfo_pointery())

    def import_images(self, folder=False):
        if folder:
            selected = filedialog.askdirectory(parent=self.page, title="导入截图文件夹")
            paths = sorted(Path(selected).iterdir()) if selected else []
        else:
            paths = map(Path, filedialog.askopenfilenames(parent=self.page, filetypes=FILE_TYPES))
        self.import_paths(paths)

    def import_paths(self, paths):
        added, errors = [], []
        for path in paths:
            if path.is_file() and path.suffix.lower() in SCREENSHOT_FORMATS:
                try:
                    added.append(self.store.import_image(path))
                except (OSError, ValueError) as error:
                    errors.append(f"{path.name}：{error}")
        if added:
            self.filter.set(STATUSES[0])
            self.view["filter"] = STATUSES[0]
            self.selected = self.view["selected"] = added[0]
            self.store.save()
            self.refresh()
        if errors:
            messagebox.showwarning("部分截图导入失败", "\n".join(errors[:8]), parent=self.page)

    def mark_missing(self):
        if not self.current:
            return
        item = self.current
        if not item["missing"] and item["pairs"]:
            if not messagebox.askyesno("标记无对应实拍", "解除当前截图的全部配对并标记为无对应实拍？已保存的方案会保留。",
                                       parent=self.page):
                return
            item["pairs"].clear()
        item["missing"] = not item["missing"]
        self.store.save()
        self.refresh()

    def build_recommendation_footer(self, parent):
        footer = self.recommendation_footer = ttk.Frame(parent)
        footer.pack(side="bottom", fill="x", pady=layout_units((6, 0)))
        footer.columnconfigure(0, weight=1)
        self.recommendation_count = ttk.Label(footer, style="Muted.TLabel")
        self.recommendation_count.grid(row=0, column=0, sticky="w", padx=layout_units(6))
        pair_actions, workspace_action = ttk.Frame(footer), ttk.Frame(footer)
        self.missing = action(pair_actions, "无对应实拍", self.mark_missing, height=35)
        self.add_recommended = action(pair_actions, "添加配对", self.add_selected_recommendations,
                                      style="Outline.TButton", height=35)
        divider = ttk.Separator(workspace_action, orient="vertical", style="Design.TSeparator")
        divider.pack(side="left", fill="y", padx=layout_units(5), pady=layout_units(8))
        self.workspace_button = action(workspace_action, "选片与调整 (0)  ›", self.open_workspace,
                                       style="Primary.TButton", min_width=132, height=35)
        tooltip = Tooltip(self.workspace_button)
        self.workspace_button.bind("<Enter>", lambda _: tooltip.set(
            "请先添加配对照片。" if self.workspace_button.disabled else ""), add=True)

        wrapped = None

        def fit(_=None):
            nonlocal wrapped
            px = layout_pixels(footer)
            required = (self.recommendation_count.winfo_reqwidth() + px(12) + pair_actions.winfo_reqwidth()
                        + divider.winfo_reqwidth() + px(16) + self.workspace_button.winfo_reqwidth())
            narrow = 1 < footer.winfo_width() < required
            if wrapped == narrow:
                return
            wrapped = narrow
            pair_actions.grid(row=0, column=1, sticky="e")
            if narrow:
                workspace_action.grid(row=1, column=1, sticky="e", pady=layout_units((4, 0)))
                divider.pack_forget()
            else:
                workspace_action.grid(row=0, column=2, sticky="e", pady=0)
                divider.pack(side="left", fill="y", padx=layout_units(5), pady=layout_units(8),
                             before=self.workspace_button)

        fit()
        for widget in (footer, pair_actions, workspace_action, self.recommendation_count):
            widget.bind("<Configure>", fit, add=True)

    def build_recommendation_toolbar(self, parent):
        toolbar = ttk.Frame(parent)
        toolbar.pack(fill="x", pady=layout_units((6, 0)))
        # The groups pack into sibling rows and must stack above those rows.
        rows = [ttk.Frame(toolbar) for _ in range(5)]
        source, threshold, search, summary, manual_query, manual_filter, display = (
            ttk.Frame(toolbar) for _ in range(7))
        self.ai_source_button = action(source, "AI 推荐", lambda: self.change_recommendation_source(False),
                                       style="Ghost.TButton")
        self.manual_source_button = action(source, "手动选择", lambda: self.change_recommendation_source(True),
                                           style="Ghost.TButton")
        self.ai_source_button.state(["selected"])
        ttk.Label(threshold, text="相似度阈值", style="Muted.TLabel").pack(side="left", padx=layout_units(4))
        self.threshold_value = tk.DoubleVar(master=threshold)
        self.threshold_text = tk.StringVar(master=threshold)
        self.threshold_slider = CanvasScale(threshold, variable=self.threshold_value,
                                           length=layout_pixels(threshold)(100), command=self.change_threshold)
        self.threshold_slider.pack(side="left", padx=layout_units(4))
        self.threshold_drag_targets = None
        self.threshold_slider.bind("<ButtonPress-1>", self.begin_threshold_drag)
        self.threshold_slider.bind("<ButtonRelease-1>", self.end_threshold_drag)
        self.page.bind("<Unmap>", self.end_threshold_drag, add=True)
        threshold_tip = Tooltip(self.threshold_slider)
        self.threshold_slider.bind("<Enter>", lambda _: threshold_tip.set("应用于当前预览和已勾选的截图"), add=True)
        ttk.Label(threshold, textvariable=self.threshold_text, width=4).pack(side="left")
        self.qualified_only = tk.BooleanVar(master=search, value=self.view.get("recommendations_qualified_only", True))
        ttk.Checkbutton(search, text="仅显示达标", style="Quiet.TCheckbutton",
                        variable=self.qualified_only, command=self.change_qualified_filter).pack(
            side="left", padx=layout_units(6))
        self.search_again = action(search, "AI 检索", self.search_preview_and_checked, style="Primary.TButton")
        self.recommendation_label = ttk.Label(summary, style="Muted.TLabel", width=16)
        self.recommendation_label.pack(side="left", padx=layout_units(6))

        self.manual_query = tk.StringVar(master=manual_query)
        ttk.Label(manual_query, text="搜索照片", style="Muted.TLabel").pack(side="left", padx=layout_units(4))
        ttk.Entry(manual_query, textvariable=self.manual_query, width=16).pack(side="left", padx=layout_units(4))
        self.manual_query.trace_add("write", lambda *_: self.refresh_manual_recommendations())
        self.manual_scope = tk.StringVar(master=manual_filter, value=MANUAL_SCOPES[0])
        self.manual_scope_choice = Choice(manual_filter, self.manual_scope, MANUAL_SCOPES,
                                          self.refresh_manual_recommendations, width=-9)
        self.manual_scope_choice.pack(side="left")
        self.manual_sort = tk.StringVar(master=manual_filter, value="拍摄时间 ↓")
        Choice(manual_filter, self.manual_sort, ("拍摄时间 ↓", "拍摄时间 ↑", "名称 ↑", "名称 ↓"),
               self.refresh_manual_recommendations, width=9).pack(side="left", padx=layout_units(4))

        self.recommendation_mode_choice = Choice(display, self.mode, MODES, self.change_mode, width=8)
        self.recommendation_layout = Choice(
            display, self.recommendation_view, ("文件夹", "列表"), self.change_recommendation_layout, width=4)
        self.recommendation_sort = RecommendationSort(
            display, self.view.get("recommendation_sort", {}), self.change_recommendation_sort)
        button = self.recommendation_size = RoundedAction(
            display, min_width=34, command=self.toggle_recommendation_size)
        button.pack(side="left", padx=layout_units((6, 0)))
        self.recommendation_arrows = [button.create_line(0, 0, 0, 0, capstyle="round", joinstyle="round")
                                      for _ in range(4)]
        button.state(["selected"] if self.view.get("recommendations_maximized") else ["!selected"])
        for event in ("<Configure>", "<<ThemeChanged>>", "<<LayoutDpiChanged>>"):
            button.bind(event, self.draw_recommendation_size_icon, add=True)
        tip = Tooltip(button)
        button.bind("<Enter>", lambda _: tip.set("恢复原有布局" if button.selected else "展开推荐区域"), add=True)

        all_groups = (source, threshold, search, summary, manual_query, manual_filter, display)
        current_layout = None

        def fit(_=None):
            nonlocal current_layout
            groups = ((source, manual_query, manual_filter, display) if self.manual_recommendations
                      else (source, threshold, search, summary, display))
            width = toolbar.winfo_width()
            px = layout_pixels(toolbar)
            self.threshold_slider.configure(length=px(62 if width < px(430) else 100))
            positions = []
            row, used = 0, 0
            for group in groups:
                requested = group.winfo_reqwidth()
                if width > 1 and used and used + requested > width:
                    row, used = row + 1, 0
                positions.append(row)
                used += requested
            layout = groups, positions
            if current_layout == layout:
                return
            current_layout = layout
            for group in all_groups:
                group.pack_forget()
            for container in rows:
                container.pack_forget()
            for container in rows[:row + 1]:
                container.pack(fill="x")
            for group, index in zip(groups, positions):
                group.pack(in_=rows[index], side="right" if group is display else "left")

        self.fit_recommendation_toolbar = fit
        self.update_recommendation_view_controls()
        fit()
        toolbar.bind("<Map>", fit, add=True)
        toolbar.bind("<Configure>", fit, add=True)
        display.bind("<Configure>", fit, add=True)
        search.bind("<Configure>", fit, add=True)
        manual_filter.bind("<Configure>", fit, add=True)

    def change_recommendation_source(self, manual):
        if manual == self.manual_recommendations:
            return
        self.manual_recommendations = manual
        self.ai_source_button.state(["!selected" if manual else "selected"])
        self.manual_source_button.state(["selected" if manual else "!selected"])
        self.update_recommendation_view_controls()
        self.refresh_recommendations()
        self.recommendations.scroll("moveto", 0)

    def refresh_manual_recommendations(self):
        if self.manual_recommendations:
            self.refresh_recommendations()
            self.recommendations.scroll("moveto", 0)

    def update_recommendation_view_controls(self):
        layout, sort = self.recommendation_layout, self.recommendation_sort.button
        mode = self.recommendation_mode_choice
        if self.manual_recommendations:
            mode.pack_forget()
        else:
            mode.pack(side="left", before=self.recommendation_size, padx=layout_units((0, 6)))
        if not self.manual_recommendations and self.mode.get() == MODES[0]:
            layout.pack(side="left", before=self.recommendation_size)
            sort.pack(side="left", before=self.recommendation_size, padx=layout_units((6, 0)))
        else:
            layout.pack_forget()
            sort.pack_forget()
        layout.master.after_idle(self.fit_recommendation_toolbar)

    def draw_recommendation_size_icon(self, _=None):
        button = self.recommendation_size
        px = layout_pixels(button)
        palette = button._root().component_styles.palette
        color = palette["Accent" if button.selected else "TextPrimary"]
        x, y = button.winfo_width() / 2, button.winfo_height() / 2
        tip, tail, head = (2, 7, 5) if button.selected else (7, 2, 4)
        for direction, (shaft, corner) in zip((-1, 1), zip(self.recommendation_arrows[::2],
                                                         self.recommendation_arrows[1::2])):
            t, a, h = (direction * px(distance) for distance in (tip, tail, head))
            button.coords(shaft, x + a, y - a, x + t, y - t)
            button.coords(corner, x + h, y - t, x + t, y - t, x + t, y - h)
            for line in (shaft, corner):
                button.itemconfigure(line, fill=color, width=px(1.5))

    def change_qualified_filter(self):
        self.view["recommendations_qualified_only"] = self.qualified_only.get()
        self.store.save()
        self.refresh_recommendations()

    def fit_recommendation_grid(self, width):
        gallery = self.recommendations
        if gallery.compact_cards:
            self.fit_gallery_cards(gallery, width, preferred_width=Gallery.WIDTH * .9)
        else:
            px = layout_pixels(gallery)
            gallery.responsive_columns = None
            gallery.card_scale = min(.9, max(.4, (width - 2 * px(Gallery.GAP)) / px(Gallery.WIDTH)))
            gallery.refresh_viewport()

    def change_recommendation_layout(self):
        self.view["recommendation_layout"] = self.recommendation_view.get()
        self.store.save()
        self.refresh_recommendations()

    def change_recommendation_sort(self, settings):
        self.view["recommendation_sort"] = settings
        self.store.save()
        self.refresh_recommendations()

    def recommendation_photo_time(self, name):
        from .app import capture_key

        path = self.catalog.root / name
        if path not in self.app.dates:
            self.app.dates[path] = capture_key(path)
        return self.app.dates[path] or None

    def ordered_recommendation_groups(self, ranking):
        field, direction = self.recommendation_sort.setting("groups")

        def group_name(entry):
            group = self.groups.get(entry[0])
            return (group.name if group else Path(entry[0]).name).casefold()

        keys = {
            "相似度": lambda entry: entry[1],
            "组名": group_name,
            "拍摄时间": lambda entry: self.recommendation_photo_time(entry[0]),
        }
        return sort_known(ranking, keys[field], direction == "降序")

    def recommendation_member_scores(self, item):
        if not item:
            return {}
        results = item["results"]
        return {**dict(results.get(MODES[0], ())), **dict(results.get(MODES[1], ()))}

    def ordered_recommendation_members(self, group, scores):
        field, direction = self.recommendation_sort.setting("members")
        keys = {
            "相似度": scores.get,
            "拍摄时间": self.recommendation_photo_time,
            "文件名": lambda name: (Path(name).name.casefold(), name.casefold()),
            "星级": lambda name: self.catalog.ratings.get(name) or 0,
        }
        return sort_known(group.members, keys[field], direction == "降序")

    def manual_recommendation_rows(self):
        library = self.library[MODES[1]]
        directories = sorted({str(Path(name).parent) for name in library if Path(name).parent != Path(".")},
                             key=str.casefold)
        scopes = (*MANUAL_SCOPES, *(f"目录 · {directory}" for directory in directories))
        self.manual_scope_choice.options = scopes
        scope = self.manual_scope.get()
        if scope not in scopes:
            scope = MANUAL_SCOPES[0]
            self.manual_scope.set(scope)
        if self.current is None:
            return [], {}, {}

        query = self.manual_query.get().strip().casefold()
        source_groups, members, names = {}, {}, []
        if scope in MANUAL_SCOPES[:2]:
            for group in self.catalog.groups:
                group_match = query in group.name.casefold()
                matches = [name for name in group.members if name in library and (group_match or query in name.casefold())]
                if matches:
                    cover = group.cover if group.cover in library else matches[0]
                    source_groups[cover] = group
                    members[group.id] = matches
                    names.append(cover)
        if scope in (MANUAL_SCOPES[0], MANUAL_SCOPES[2]):
            names.extend(name for name in library if name not in self.groups and query in name.casefold())
        elif scope not in MANUAL_SCOPES:
            directory = scope.removeprefix("目录 · ")
            names.extend(name for name in library if str(Path(name).parent) == directory and query in name.casefold())
        order = self.manual_sort.get()
        names = self.app.sort_items(
            names, lambda name: (source_groups[name].name if name in source_groups else Path(name).name,
                                 library[name], "group" if name in source_groups else "photo"),
            selection=order)
        return [(name, None) for name in names], source_groups, members

    def refresh_recommendations(self):
        item = self.current
        manual = self.manual_recommendations
        context = self.recommendation_context = (self.selected, "手动选择" if manual else self.mode.get())
        selection = self.recommendation_selections.setdefault(context, set())
        collapsed = self.recommendation_expansions.setdefault(context, set())
        results = []
        manual_groups, manual_members = {}, {}
        if manual:
            ranking, manual_groups, manual_members = self.manual_recommendation_rows()
        else:
            mode = self.mode.get()
            results = self.ranking(show_low=True)
            threshold = self.store.threshold(item, mode) if item else self.store.preferences.thresholds[mode]
            qualified = [(name, score) for name, score in results if score >= threshold]
            ranking = qualified if self.qualified_only.get() else results
            self.threshold_value.set(threshold)
            self.threshold_text.set(f"{threshold:.2f}")
            self.threshold_slider.state(["!disabled" if self.search_targets() else "disabled"])
            self.recommendation_label.configure(text=f"{len(qualified)} / {len(results)} 项达标")
        self.recommendation_members = {}
        self.recommendation_groups = {}
        headers, sections = {}, []
        by_group = self.mode.get() == MODES[0]
        folder_view = manual or (by_group and self.recommendation_view.get() == "文件夹")
        folder_state = self.recommendation_folder
        folder = None
        if folder_view and folder_state and folder_state[0] == context:
            folder = next((group for group in self.catalog.groups if group.id == folder_state[1]), None)
            if manual and folder_state[1] not in manual_members:
                folder = None
        if folder is None:
            self.recommendation_folder = None
            self.recommendation_folder_bar.pack_forget()
        else:
            count = len(manual_members[folder.id]) if manual else len(folder.members)
            self.recommendation_folder_title.configure(text=f"{folder.name} · {count} 张")
            self.recommendation_folder_bar.pack(fill="x", before=self.recommendations.master)
        self.recommendations.compact_cards = folder_view
        self.fit_recommendation_grid(self.recommendations.winfo_width())
        expanded = self.inline_recommendation_expansions.setdefault(context, set())
        if folder_view:
            selection.difference_update(key for key in tuple(selection) if key.startswith("g:"))
        positions = {name: index for index, (name, _) in enumerate(results, 1)}
        member_scores = self.recommendation_member_scores(item) if by_group and not manual else {}
        if by_group and not manual:
            ranking = self.ordered_recommendation_groups(ranking)

        def photo_tile(name, score, band=None):
            group = self.groups.get(name)
            key = "r:" + name
            self.recommendation_members[key] = (name,)
            if group:
                self.recommendation_groups[key] = group
            if folder_view:
                if manual:
                    detail = group.name if group else "未分组"
                else:
                    detail = f"{score:.3f}" if score is not None else "暂无相似度"
                return RecommendationTile(key, Path(name).name, detail, self.catalog.root / name, band=band)
            detail = group.name if group else "未分组"
            if score is not None:
                rank = f"#{positions[name]} · " if name in positions else ""
                detail = f"{rank}{score:.3f} · {detail}"
            return Tile(key, Path(name).name, detail, self.catalog.root / name, similarity=score,
                        below_threshold=score is not None and score < threshold)

        def group_photos(group, band=None):
            if manual:
                ordered = self.app.sort_items(
                    manual_members[group.id], lambda name: (Path(name).name, self.catalog.root / name, "photo"),
                    selection=self.manual_sort.get())
                return [photo_tile(member, None, band) for member in ordered]
            return [photo_tile(member, member_scores.get(member), band)
                    for member in self.ordered_recommendation_members(group, member_scores)]

        if folder is not None:
            sections = [(None, group_photos(folder))]
        elif not folder_view and not by_group:
            sections = [(None, [photo_tile(name, score) for name, score in ranking])]
        else:
            tiles = []
            for name, score in ranking:
                group = (manual_groups if manual else self.groups).get(name)
                if group is None:
                    tile = photo_tile(name, score)
                    if folder_view:
                        tiles.append(tile)
                    elif sections and sections[-1][0] is None:
                        sections[-1][1].append(tile)
                    else:
                        sections.append((None, [tile]))
                    continue

                key = "g:" + group.id
                members = manual_members[group.id] if manual else group.members
                self.recommendation_members[key] = tuple(members)
                self.recommendation_groups[key] = group
                if folder_view:
                    is_expanded = key in expanded
                    detail = f"{len(members)} 张"
                    if not is_expanded and score is not None:
                        detail += f" · {score:.3f}"
                    band = key if is_expanded else None
                    tiles.append(RecommendationTile(key, group.name, detail, self.catalog.root / group.cover,
                                                    kind="group", band=band, expanded=is_expanded))
                    if is_expanded:
                        tiles.extend(group_photos(group, band))
                    else:
                        # Retain selections when their folder is collapsed.
                        self.recommendation_members.update(
                            ("r:" + member, (member,)) for member in members if "r:" + member in selection)
                else:
                    arrow = "▸" if key in collapsed else "▾"
                    title = f"{arrow} {group.name} · {len(group.members)} 张 · {score:.3f}"
                    headers[title] = Tile(key, group.name, kind="group")
                    children = [] if key in collapsed else group_photos(group)
                    sections.append((title, children))
            if folder_view:
                sections = [(None, tiles)]

        self.refreshing_recommendations = True
        self.recommendations.selected = selection.copy()
        self.recommendations.set_sections(sections, headers=headers)
        self.refreshing_recommendations = False
        self.select_recommendations()
        if ranking or folder is not None:
            self.recommendation_empty.place_forget()
        else:
            empty_text = "导入动漫截图后开始检索。"
            if item and manual:
                empty_text = "当前范围内没有符合条件的照片。"
            elif item:
                empty_text = ("暂无达标推荐。可调整阈值或取消「仅显示达标」。"
                              if results else "暂无推荐。点击「AI 检索」查找配对照片。")
            self.recommendation_empty.configure(text=empty_text)
            self.recommendation_empty.place(relx=.5, rely=.5, anchor="center")
            self.recommendation_empty.lift()

    def select_recommendations(self, _count=None):
        if self.refreshing_recommendations:
            return
        gallery = self.recommendations
        selection = self.recommendation_selections[self.recommendation_context]
        selection.difference_update(gallery.order)
        selection.update(gallery.selected)
        names = self.selected_recommendations()
        self.recommendation_count.configure(text=f"已选 {len(names)} 张")
        self.add_recommended.state(["!disabled" if names else "disabled"])

    def selected_recommendations(self):
        return list(dict.fromkeys(name for key in self.recommendation_selections[self.recommendation_context]
                                  for name in self.recommendation_members.get(key, ())))

    def add_selected_recommendations(self):
        names = self.selected_recommendations()
        if names and self.current:
            self.add_pairs(names)

    def toggle_recommendation_folder(self, tile):
        self.inline_recommendation_expansions[self.recommendation_context].symmetric_difference_update((tile.key,))
        self.refresh_recommendations()

    def enter_recommendation_folder(self, group):
        first = self.recommendations.yview()[0]
        self.recommendation_folder = (self.recommendation_context, group.id, first)
        self.refresh_recommendations()
        self.recommendations.scroll("moveto", 0)

    def leave_recommendation_folder(self):
        if self.recommendation_folder is None:
            return
        _, _, first = self.recommendation_folder
        self.recommendation_folder = None
        self.refresh_recommendations()
        self.recommendations.after_idle(lambda: self.recommendations.scroll("moveto", first))

    def open_recommendation(self, tile):
        group = self.recommendation_groups.get(tile.key)
        if group and tile.key.startswith("g:"):
            if isinstance(tile, RecommendationTile):
                self.enter_recommendation_folder(group)
            else:
                self.recommendation_expansions[self.recommendation_context].symmetric_difference_update((tile.key,))
                self.refresh_recommendations()
        elif tile.key in self.recommendation_members:
            self.add_pairs(self.recommendation_members[tile.key])

    def recommendation_menu(self, event, tile):
        if not tile:
            return
        menu = tk.Menu(self.page, tearoff=False)
        menu.add_command(label="添加所选配对", command=self.add_selected_recommendations)
        group = self.recommendation_groups.get(tile.key)
        if group:
            if isinstance(tile, RecommendationTile) and tile.kind == "group":
                menu.add_command(label="进入文件夹", command=lambda: self.enter_recommendation_folder(group))
            else:
                if self.manual_recommendations:
                    menu.add_command(label="查看所在组", command=lambda: self.show_manual_group(group))
                else:
                    menu.add_command(label="查看所在组", command=lambda: self.selector(True, group_id=group.id))
                if tile.key.startswith("g:"):
                    menu.add_command(label="展开或折叠", command=lambda: self.open_recommendation(tile))
            menu.add_command(label="添加整组", command=lambda: self.add_pairs(group.members))
        menu.tk_popup(event.x_root, event.y_root)

    def show_manual_group(self, group):
        self.manual_scope.set(MANUAL_SCOPES[0])
        self.manual_query.set("")
        self.enter_recommendation_folder(group)

    def add_pairs(self, names, key=None):
        item = self.store.screenshots[key or self.selected]
        item["pairs"] = list(dict.fromkeys([*item["pairs"], *names]))
        if names:
            item["missing"] = False
        self.store.save()
        self.refresh()

    def versions(self, key, name):
        reference = self.store.picture(key)
        return [item for item in self.catalog.adjustments
                if item["source"] == name and Path(item.get("reference_source") or item["reference"]) == reference
                and Path(item["path"]).is_file()]

    def refresh_right(self):
        item = self.current
        pairs = item["pairs"] if item else []
        self.paired_title.configure(text=f"配对照片（{len(pairs)}）")
        tiles = []
        for name in pairs:
            group = self.groups.get(name)
            versions = len(self.versions(self.selected, name))
            tiles.append(PairedTile(name, Path(name).name, group.name if group else "未分组",
                                    self.catalog.root / name, versions=versions))
        if getattr(self, "_paired_key", None) != self.selected:
            self.pair_highlight = None
            self.pair_deletion.set(False)
            self.right_gallery.selected.clear()
            self.right_gallery.anchor = None
        self._paired_key = self.selected
        self.right_gallery.set_sections([(None, tiles)])
        if not tiles:
            self.pair_deletion.set(False)
        self.pair_deletion.button.state(["!disabled" if tiles else "disabled"])
        if tiles:
            self.right_empty.place_forget()
        else:
            self.right_empty_icon.configure(text="◇")
            self.right_empty_title.configure(text="暂无配对" if item else "请先选择截图")
            self.right_empty_hint.configure(text="从 AI 推荐或手动浏览中添加。" if item else "导入截图后开始匹配。")
            background = self.page._root().component_styles.palette["Background"]
            for widget in (self.right_empty_icon, self.right_empty_title, self.right_empty_hint):
                widget.configure(background=background)
            self.right_empty.place(relx=.5, rely=.5, anchor="center")
            self.right_empty.lift()

    def open_right(self, tile):
        self.open_workspace(tile.key)

    def right_menu(self, event, tile):
        if not tile:
            return
        names = list(self.right_gallery.selected) or [tile.key]
        menu = tk.Menu(self.page, tearoff=False)
        menu.add_command(label="选片与调整", command=lambda: self.open_right(tile))
        menu.add_command(label="移除配对", command=lambda: self.remove_pairs(names))
        menu.add_command(label="分组操作", command=lambda: self.group_menu(names))
        menu.tk_popup(event.x_root, event.y_root)

    def show_delete_notice(self, text):
        self.cancel_delete_notice_timer()
        self.delete_notice_record = self.store.deletions[-1]
        self.delete_notice_text.configure(text=text)
        self.position_delete_notice()
        tk.Misc.tkraise(self.delete_notice)
        self.delete_notice_timer = self.page.after(6000, self.dismiss_delete_notice)

    def position_delete_notice(self, _=None):
        if self.delete_notice_record is None:
            return
        px = layout_pixels(self.page)
        width = min(px(440), max(1, self.page.winfo_width() - px(48)))
        footer = self.workspace.bottom if self.workspace is not None else self.recommendation_footer
        self.delete_notice.place(relx=.5, rely=1, y=-footer.winfo_reqheight() - px(10),
                                 width=width, height=px(52), anchor="s")

    def draw_delete_notice(self, _=None):
        notice = self.delete_notice
        width, height = notice.winfo_width(), notice.winfo_height()
        if width < 2 or height < 2:
            return
        px = layout_pixels(notice)
        style = ttk.Style(notice)
        fill = style.lookup("Notice.TFrame", "background")
        ink = style.lookup("Muted.TLabel", "foreground")
        notice.configure(background=style.lookup("TFrame", "background"))
        round_box(notice, self.delete_notice_card, 0, 0, width, height, px(12))
        notice.itemconfigure(self.delete_notice_card, fill=fill)
        x, y = px(22), height / 2
        radius = px(8)
        notice.coords(self.delete_notice_ring, x - radius, y - radius, x + radius, y + radius)
        notice.itemconfigure(self.delete_notice_ring, outline=ink, width=px(1.5))
        notice.coords(self.delete_notice_check, x - px(3), y, x - px(1), y + px(2), x + px(3), y - px(3))
        notice.itemconfigure(self.delete_notice_check, fill=ink, width=px(1.5))
        self.delete_notice_body.place(x=px(38), rely=.5, relwidth=1, width=-px(50), anchor="w")

    def cancel_delete_notice_timer(self, _=None):
        if self.delete_notice_timer is not None:
            self.page.after_cancel(self.delete_notice_timer)
            self.delete_notice_timer = None

    def dismiss_delete_notice(self):
        self.cancel_delete_notice_timer()
        self.delete_notice.place_forget()
        self.delete_notice_record = None

    def delete_screenshots(self, keys):
        if self.app.busy or self.job is not None:
            return
        keys = set(keys) & self.store.screenshots.keys()
        if not keys or not messagebox.askyesno(
                "删除截图", f"删除 {len(keys)} 张截图及其配对和调整方案？删除后可在底部提示中撤销。",
                parent=self.page):
            return
        references = {self.store.picture(key).resolve() for key in keys}
        adjustments = [pair for pair in self.catalog.adjustments
                       if Path(pair.get("reference_source") or pair["reference"]).resolve() in references]
        try:
            if not self.store.delete_screenshots(keys, adjustments):
                return
        except OSError as error:
            messagebox.showerror("删除截图失败", str(error), parent=self.page)
            return
        archived = {pair["path"] for pair in adjustments}
        self.catalog.adjustments[:] = [pair for pair in self.catalog.adjustments if pair["path"] not in archived]
        if self.selected in keys:
            self.selected = None
        self.refresh()
        self.show_delete_notice(f"已删除 {len(keys)} 张截图")

    def remove_pairs(self, names):
        if self.app.busy:
            return False
        try:
            changed = self.store.delete_pairs(self.selected, set(names))
        except OSError as error:
            messagebox.showerror("删除配对失败", str(error), parent=self.page)
            return False
        if changed:
            self.refresh()
            count = len({name for _, name in self.store.deletions[-1]["pairs"]})
            self.show_delete_notice(f"已移除 {count} 张配对照片")
        return changed

    def undo_delete(self):
        if self.app.busy or self.job is not None:
            return
        if not self.store.deletions or self.store.deletions[-1] is not self.delete_notice_record:
            self.dismiss_delete_notice()
            return
        try:
            record = self.store.undo_deletion()
        except OSError as error:
            messagebox.showerror("撤销删除失败", str(error), parent=self.page)
            return
        if record is None:
            return
        existing = {item["path"] for item in self.catalog.adjustments}
        self.catalog.adjustments.extend(pair for pair in record.get("adjustments", ())
                                        if pair["path"] not in existing)
        self.dismiss_delete_notice()
        restored = record["key"] if "key" in record else next(iter(record["screenshots"]))
        if self.workspace is not None and self.workspace.key != restored:
            self.close_workspace()
        self.selected = restored
        self.filter.set(STATUSES[0])
        self.refresh()
        if self.workspace is not None:
            self.workspace.build_strip(self.workspace.current)

    def begin_threshold_drag(self, event):
        # A threshold change can hide checked screenshots under the current status filter.
        self.threshold_drag_targets = self.search_targets()
        return self.threshold_slider.drag(event)

    def end_threshold_drag(self, event):
        self.threshold_drag_targets = None
        self.threshold_slider.release(event)

    def change_threshold(self, value):
        mode = self.mode.get()
        value = round(float(value), 2)
        keys = self.threshold_drag_targets if self.threshold_drag_targets is not None else self.search_targets()
        changed = False
        for key in keys:
            item = self.store.screenshots.get(key)
            if item is not None and value != self.store.threshold(item, mode):
                item["thresholds"][mode] = value
                changed = True
        if changed:
            self.store.save()
            self.refresh(keep_preview=True)

    def search_targets(self):
        keys = [self.selected] if self.current is not None else []
        keys.extend(key for key in self.shots.order if key in self.shots.selected and key != self.selected)
        return keys

    def update_search_button(self):
        count = len(self.search_targets())
        label = f"AI 检索 ({count})" if count > 1 else "AI 检索"
        self.search_again.configure(text="检索中…" if self.job is not None else label)
        enabled = self.job is None and count > 0
        self.search_again.state(["!disabled" if enabled else "disabled"])

    def search_preview_and_checked(self):
        self.start_search(self.search_targets())

    def start_search(self, keys):
        if self.job or not keys or self.app.busy:
            return
        mode = self.mode.get()
        library = search_library(self.catalog, mode)
        paths = [(key, self.store.picture(key)) for key in keys]
        queue, cancelled = Queue(), Event()
        self.job = cancelled
        self.update_search_button()
        self.progress.set("正在准备 AI 检索")
        self.search_progress.pack(side="right", padx=layout_units(8))
        def work():
            try:
                queue.put(("index", index_snapshot(self.app.engine, library)))
                rank(self.app.engine, library, paths, cancelled, lambda text: queue.put(("progress", text)),
                     lambda key, result: queue.put(("result", (key, result))))
            except (OSError, ValueError, RuntimeError, ImportError, sqlite3.Error) as error:
                queue.put(("error", str(error)))
            finally:
                queue.put(("done", None))
        self.app.pool.submit(work)

        def poll():
            dirty = finished = False
            while True:
                try:
                    kind, value = queue.get_nowait()
                except Empty:
                    break
                if kind == "progress":
                    if not cancelled.is_set():
                        self.progress.set(value)
                elif kind == "index":
                    dirty = self.store.update_index(mode, value) or dirty
                elif kind == "result":
                    key, result = value
                    if result is not None:
                        self.store.screenshots[key]["results"][mode] = result
                        dirty = True
                elif kind == "error":
                    messagebox.showerror("检索失败", value, parent=self.page)
                elif kind == "done":
                    finished = True
            if dirty:
                self.store.save()
            if finished:
                self.job = None
                if self.page.winfo_exists():
                    self.search_progress.pack_forget()
            if (dirty or finished) and self.page.winfo_exists() and self.page.winfo_ismapped():
                self.refresh()
            if not finished:
                self.app.root.after(90, poll)
        self.app.root.after(90, poll)

    def cancel(self):
        if self.job:
            self.job.set()
            self.progress.set("正在取消，已完成结果会保留")

    def selector(self, ai, on_add=None, *, group_id=None):
        if self.current and not self.selector_open:
            from .pilgrimage_selector import PhotoSelector
            PhotoSelector(self, ai, on_add, group_id=group_id)

    def group_menu(self, names, event=None, *, on_change=None):
        if not names and not self.group_history:
            return
        menu = tk.Menu(self.page, tearoff=False)
        def edit(callback):
            if self.app.busy:
                return
            self.group_history.append(deepcopy(self.catalog.groups))
            callback()
            if on_change is not None:
                on_change()
        if names:
            menu.add_command(label="设为新组 / 拆分", command=lambda: edit(lambda: self.app.change_members(names, new=True)))
            menu.add_command(label="合并所选", command=lambda: edit(lambda: self.app.merge_members(names)))
            menu.add_command(label="移出原组", command=lambda: edit(lambda: self.app.change_members(names)))
            move = tk.Menu(menu, tearoff=False)
            for group in self.catalog.groups:
                if any(name not in group.members for name in names):
                    move.add_command(label=group.name, command=lambda g=group: edit(
                        lambda: self.app.change_members(names, g.id)))
            menu.add_cascade(label="移动到分组", menu=move)
            if len(names) == 1 and (group := self.groups.get(names[0])):
                def cover():
                    self.app.set_cover(group, names[0])
                    self.restore_selection()
                menu.add_command(label="设为封面", command=lambda: edit(cover))
        if self.group_history:
            def undo():
                if not self.app.busy:
                    self.catalog.groups = self.group_history.pop()
                    self.app.dirty = True
                    self.app.render()
                    self.restore_selection()
                    if on_change is not None:
                        on_change()
            menu.add_command(label="撤销分组修改", command=undo)
        menu.tk_popup(event.x_root if event else self.page.winfo_pointerx(),
                      event.y_root if event else self.page.winfo_pointery())

    def open_workspace(self, name=None):
        if not self.current or self.app.busy:
            return
        names = self.current["pairs"]
        if not names:
            self.change_recommendation_source(True)
            return
        if self.workspace is None:
            if name is None:
                highlighted = (self.pair_highlight if self.pair_deletion.active
                               else next(iter(self.right_gallery.selected), None))
                if highlighted in names:
                    name = highlighted
            for child in (self.header, self.columns):
                child.pack_forget()
            from .pilgrimage_workspace import MatchingWorkspace
            self.workspace = MatchingWorkspace(self, name)

    def close_workspace(self):
        if self.app.busy or self.workspace is None:
            return
        workspace, self.workspace = self.workspace, None
        workspace.frame.destroy()
        self.store.save()
        self.header.pack(fill="x")
        self.columns.pack(fill="both", expand=True, pady=layout_units(6))
        self.refresh()
