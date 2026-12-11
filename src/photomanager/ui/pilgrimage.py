"""Screenshot-driven matching and adjustment workspace."""
from copy import deepcopy
from pathlib import Path
from queue import Empty, Queue
from threading import Event
import sqlite3
import tkinter as tk
from tkinter import filedialog, font, messagebox, ttk

from PIL import Image, ImageOps, ImageTk

from photomanager.storage.pilgrimage import DEFAULT_THRESHOLDS, MODES, SCREENSHOT_FORMATS
from photomanager.vision.pilgrimage import index_snapshot, rank, search_library
from .component_styles import canvas_colors
from .controls import Choice, RoundedAction
from .dpi import layout_pixels, layout_units
from .gallery import Gallery, Tile
from .pilgrimage_cards import ScreenshotGallery, ScreenshotTile, Tooltip, elide
from .studio import watch_preview

STATUSES = ("全部状态", "待匹配", "未找到匹配", "待选片", "已配对", "无对应实拍")
FILE_TYPES = [("动漫截图", " ".join("*" + ext for ext in sorted(SCREENSHOT_FORMATS)))]


def action(parent, text, command, *, side="left", **kwargs):
    button = RoundedAction(parent, text=text, command=command, **kwargs)
    button.pack(side=side, padx=layout_units(3))
    return button


def gallery_panel(parent, app, open_tile, selection=lambda count: None, menu=None, gallery_type=Gallery):
    panel = ttk.Frame(parent)
    panel.pack(fill="both", expand=True)
    gallery = gallery_type(panel, open_tile, menu or (lambda *_: None), lambda *_: None,
                      selection, app.thumbnails)
    scroll = ttk.Scrollbar(panel, command=gallery.scroll, style="Design.Vertical.TScrollbar")
    scroll.pack(side="right", fill="y")
    gallery.configure(yscrollcommand=scroll.set)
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
        self.rank = None
        self.selected = False
        self.on_picture = None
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
                if self.on_picture is not None:
                    self.on_picture()

            future = self.app.previews.request("pilgrimage-reference", (path,), decode)
            watch_preview(self, future, ready, lambda: self.path == path)

    def schedule(self, _=None):
        if self.task is None:
            self.task = self.after_idle(self.paint)

    def paint(self):
        self.task = None
        background, foreground = canvas_colors(self)
        self.configure(background=background)
        self.delete("all")
        if self.picture is not None:
            image = ImageOps.contain(self.picture, (max(1, self.winfo_width()), max(1, self.winfo_height())))
            self.display = ImageTk.PhotoImage(image, master=self)
            x, y = self.winfo_width() / 2, self.winfo_height() / 2
            self.create_image(x, y, image=self.display)
            left, top = x - image.width / 2, y - image.height / 2
            if self.selected:
                accent = self._root().component_styles.palette["Accent"]
                self.create_rectangle(left + 1, top + 1, x + image.width / 2 - 1, y + image.height / 2 - 1,
                                      outline=accent, width=max(1, layout_pixels(self)(2)))
            if self.rank is not None:
                px = layout_pixels(self)
                badge = self.create_text(left + px(6), top + px(4), text=f"#{self.rank}",
                                         fill=foreground, anchor="nw")
                shield = self.create_rectangle(*self.bbox(badge), outline="", fill=background)
                self.tag_lower(shield, badge)


class Pilgrimage:
    def __init__(self, app, page, store):
        self.app, self.page, self.store = app, page, store
        self.catalog = app.catalog
        self.view = store.data["view"]
        self.selected = self.view.get("selected")
        self.mode = tk.StringVar(master=page, value=self.view.get("mode", MODES[0]))
        self.filter = tk.StringVar(master=page, value=self.view.get("filter", STATUSES[0]))
        self.progress = tk.StringVar(master=page)
        self.position = tk.StringVar(master=page)
        self.title = tk.StringVar(master=page)
        self.right_mode = tk.StringVar(master=page, value=self.view.get("right_mode", "候选"))
        self.focused = 0
        self.job = None
        self.validation = None
        self.selector_open = False
        self.workspace = None
        self.group_history = []
        self.expanded_candidates = set()
        self.header = ttk.Frame(page)
        self.header.pack(fill="x")
        app.icon_button(self.header, "\ue8a7", "折叠或展开截图栏", lambda: self.sidebar("left")).pack(side="left")
        action(self.header, "+ 导入截图", self.import_menu)
        action(self.header, "更多", self.more_menu)
        action(self.header, "批量 AI 匹配", self.batch_menu, style="Primary.TButton")
        self.cancel_button = action(self.header, "取消检索", self.cancel)
        self.cancel_button.state(["disabled"])
        app.icon_button(self.header, "\ue8a8", "折叠或展开候选栏", lambda: self.sidebar("right")).pack(side="right")
        self.settings = action(self.header, "⚙", self.ai_settings, side="right")
        Choice(self.header, self.mode, MODES, self.change_mode, width=10).pack(side="right")
        ttk.Label(self.header, textvariable=self.progress).pack(side="right", padx=layout_units(8))

        footer = self.footer = ttk.Frame(page)
        footer.pack(side="bottom", fill="x", pady=layout_units((6, 0)))
        self.missing = action(footer, "无对应实拍", self.mark_missing)
        self.workspace_button = action(footer, "匹配与调整 →", self.open_workspace, side="right",
                                       style="Primary.TButton", min_width=140, height=35)
        tooltip = Tooltip(self.workspace_button)
        self.workspace_button.bind("<Enter>", lambda _: tooltip.set(
            "请先添加候选照片，或选择已有配对的截图。" if self.workspace_button.disabled else ""), add=True)
        self.photo_counts = ttk.Label(footer, style="Muted.TLabel")
        self.photo_counts.pack(side="left", padx=layout_units(8))
        action(footer, "下一张", lambda: self.step(1), side="right")
        ttk.Label(footer, textvariable=self.position).pack(side="right")
        action(footer, "上一张", lambda: self.step(-1), side="right")

        self.columns = ttk.Panedwindow(page, orient="horizontal")
        self.columns.pack(fill="both", expand=True, pady=layout_units(6))
        self.left = ttk.Frame(self.columns, width=layout_units(225))
        self.center = ttk.Frame(self.columns, width=layout_units(440))
        self.right = ttk.Frame(self.columns, width=layout_units(245))
        for pane, weight in ((self.left, 0), (self.center, 1), (self.right, 0)):
            self.columns.add(pane, weight=weight)
        Choice(self.left, self.filter, STATUSES, self.change_filter, width=12).pack(anchor="w")
        self.shots = gallery_panel(self.left, app, self.choose_screenshot, self.select_screenshot,
                                   gallery_type=ScreenshotGallery)
        self.shots.single_photo = True
        self.shots.bind("<Configure>", self.fit_screenshot_cards, add=True)
        self.vertical = ttk.Panedwindow(self.center, orient="vertical")
        self.vertical.pack(fill="both", expand=True)
        reference_area = ttk.Frame(self.vertical)
        recommendation_area = ttk.Frame(self.vertical)
        self.vertical.add(reference_area, weight=65)
        self.vertical.add(recommendation_area, weight=35)
        self.vertical.bind("<Configure>", self.position_center_sash, add=True)
        self.vertical.bind("<ButtonRelease-1>", self.save_center_sash, add=True)
        head = ttk.Frame(reference_area)
        head.pack(fill="x")
        ttk.Label(head, textvariable=self.title, style="Section.TLabel").pack(side="left")
        action(head, "原图", self.open_reference, side="right")
        self.reference = ReferencePreview(reference_area, app)
        self.reference.pack(fill="both", expand=True)
        recommendations = ttk.Frame(recommendation_area)
        recommendations.pack(fill="x", pady=layout_units((6, 0)))
        action(recommendations, "全部推荐", lambda: self.selector(True), side="right")
        action(recommendations, "重新检索", self.search_current, side="right")
        self.recommendation_label = ttk.Label(recommendations, style="Muted.TLabel")
        self.recommendation_label.pack(side="left", fill="x", expand=True, padx=layout_units(6))
        self.rank_position = ttk.Label(recommendation_area, anchor="center", style="Muted.TLabel")
        self.rank_position.pack(side="bottom", fill="x")
        self.recommendations = ttk.Frame(recommendation_area)
        self.recommendations.pack(fill="both", expand=True)
        self.recommendations.bind("<Configure>", self.position_recommendations)
        self.recommendation_cards = []
        self.tabs = ttk.Frame(self.right)
        self.tabs.pack(fill="x")
        self.right_buttons = {}
        for index, name in enumerate(("候选", "配对")):
            self.tabs.columnconfigure(index, weight=1, uniform="tabs")
            button = RoundedAction(self.tabs, text=name, command=lambda key=name: self.show_right(key))
            button.grid(row=0, column=index, sticky="ew", padx=layout_units(2))
            self.right_buttons[name] = button
        right_footer = ttk.Frame(self.right)
        right_footer.pack(side="bottom", fill="x")
        self.manual_button = RoundedAction(right_footer, text="+ 手动添加", command=lambda: self.selector(False))
        self.manual_button.pack(fill="x", pady=layout_units(2))
        self.group_button = RoundedAction(right_footer, text="分组操作",
                                          command=lambda: self.group_menu(self.right_selection()))
        self.group_button.pack(fill="x", pady=layout_units(2))
        self.right_gallery = gallery_panel(self.right, app, self.open_right, self.update_right_actions,
                                           menu=self.right_menu)
        self.right_empty = ttk.Frame(self.right_gallery.master, style="Design.Bg.TFrame")
        self.right_empty_icon = ttk.Label(self.right_empty, anchor="center", style="Muted.TLabel")
        self.right_empty_icon.pack()
        self.right_empty_title = ttk.Label(self.right_empty, anchor="center", style="Section.TLabel")
        self.right_empty_title.pack(pady=layout_units((4, 2)))
        self.right_empty_hint = ttk.Label(self.right_empty, anchor="center", justify="center", style="Muted.TLabel")
        self.right_empty_hint.pack()
        self.right_gallery.master.bind("<Configure>", lambda event: self.right_empty_hint.configure(
            wraplength=max(1, event.width - layout_pixels(self.right)(24))), add=True)
        for side in ("left", "right"):
            if self.view.get(side + "_collapsed"):
                self.columns.forget(getattr(self, side))
        self.page.bind("<Map>", self.restore_columns, add=True)
        self.page.bind("<Unmap>", lambda _: self.save_view(), add=True)
        self.columns.bind("<ButtonRelease-1>", self.save_columns, add=True)
        self.updating_screenshots = False
        self.restore_selection()

    @property
    def current(self):
        return self.store.screenshots.get(self.selected)

    def restore_columns(self, _=None):
        def position():
            self.shots.scroll("moveto", self.view.get("screenshot_scroll", 0))
            self.right_gallery.scroll("moveto", self.view.get("candidate_scroll", 0))
            self.position_sidebars()
            self.position_center_sash()
        self.page.after_idle(position)

    def fit_screenshot_cards(self, event):
        px = layout_pixels(self.shots)
        self.shots.card_scale = max(.45, (event.width - 2 * px(Gallery.GAP)) / px(Gallery.WIDTH))
        self.shots.refresh_viewport()

    def position_center_sash(self, _event=None):
        height = self.vertical.winfo_height()
        if height > 1:
            self.vertical.sashpos(0, round(height * self.view.get("center_ratio", .65)))

    def save_center_sash(self, _event):
        height = self.vertical.winfo_height()
        if height > 1:
            self.view["center_ratio"] = self.vertical.sashpos(0) / height
            self.store.save()

    def position_sidebars(self):
        panes = self.columns.panes()
        width = self.columns.winfo_width()
        sizes = self.view.get("sidebar_widths")
        if sizes is None:
            if len(panes) == 3:
                for index, value in enumerate(self.view.get("sashes", [])):
                    self.columns.sashpos(index, value)
            return
        if str(self.left) in panes:
            self.columns.sashpos(0, sizes["left"])
        if str(self.right) in panes:
            self.columns.sashpos(len(panes) - 2, width - sizes["right"])

    def save_view(self):
        self.view["screenshot_scroll"] = self.shots.yview()[0]
        self.view["candidate_scroll"] = self.right_gallery.yview()[0]
        self.view["right_mode"] = self.right_mode.get()
        self.store.save()

    def save_columns(self, _):
        panes = self.columns.panes()
        px = layout_pixels(self.columns)
        sizes = self.view.setdefault("sidebar_widths", {"left": px(225), "right": px(245)})
        if str(self.left) in panes:
            sizes["left"] = self.columns.sashpos(0)
        if str(self.right) in panes:
            sizes["right"] = self.columns.winfo_width() - self.columns.sashpos(len(panes) - 2)
        self.store.save()

    def sidebar(self, side):
        self.save_columns(None)
        pane = getattr(self, side)
        collapsed = str(pane) in self.columns.panes()
        if collapsed:
            self.columns.forget(pane)
        elif side == "left":
            self.columns.insert(0, pane, weight=0)
        else:
            self.columns.add(pane, weight=0)
        self.view[side + "_collapsed"] = collapsed
        self.store.save()
        self.page.after_idle(self.position_sidebars)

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

    def refresh(self):
        items = self.store.screenshots
        self.shown = [key for key, item in items.items()
                      if self.filter.get() == STATUSES[0] or self.status(item) == self.filter.get()]
        if self.selected not in self.shown and not self.workspace and not self.selector_open:
            self.selected = self.shown[0] if self.shown else None
            self.focused = 0
        self.updating_screenshots = True
        self.shots.selected = {self.selected} if self.selected else set()
        numbers = {key: index for index, key in enumerate(items, 1)}
        tiles = []
        for key in self.shown:
            shot = items[key]
            width, height = shot["size"]
            tiles.append(ScreenshotTile(key, shot["name"], self.status(shot), self.store.picture(key),
                                        aspect=width / max(1, height), number=numbers[key],
                                        pairs=len(set(shot["pairs"]))))
        self.shots.set_sections([(None, tiles)])
        self.updating_screenshots = False
        self.position.set(f"{self.shown.index(self.selected) + 1 if self.selected in self.shown else 0} / {len(self.shown)}")
        if self.job is None:
            self.progress.set(f"已配对 {sum(bool(item['pairs']) for item in items.values())} / {len(items)}")
        item = self.current
        self.settings.configure(text=f"⚙ {self.store.preferences.thresholds[self.mode.get()]:.2f}")
        self.title.set(f"{item['name']} · {self.status(item)} · {item['size'][0]}×{item['size'][1]}" if item else "导入动漫截图开始巡礼")
        self.missing.configure(text="取消无对应标记" if item and item["missing"] else "无对应实拍")
        candidates = set(item["candidates"]) if item else set()
        pairs = set(item["pairs"]) if item else set()
        self.photo_counts.configure(text=f"候选 {len(candidates)} 张 · 配对 {len(pairs)} 张")
        available = set(self.catalog.assets) | self.groups.keys()
        ready = bool((candidates | pairs) & available)
        self.workspace_button.state(["!disabled" if ready else "disabled"])
        self.manual_button.state(["!disabled" if item else "disabled"])
        self.reference.load(self.store.picture(self.selected) if item else None)
        self.refresh_recommendations()
        self.refresh_right()

    def change_mode(self):
        self.view["mode"] = self.mode.get()
        self.focused = 0
        self.store.save()
        self.refresh()

    def change_filter(self):
        self.view["filter"] = self.filter.get()
        self.store.save()
        self.refresh()

    def select_screenshot(self, _):
        if not self.updating_screenshots and len(self.shots.selected) == 1:
            self.select(next(iter(self.shots.selected)))

    def choose_screenshot(self, tile):
        self.select(tile.key)

    def select(self, key):
        if key != self.selected and key in self.store.screenshots:
            self.selected = self.view["selected"] = key
            self.focused = 0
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

    def more_menu(self):
        menu = tk.Menu(self.page, tearoff=False)
        menu.add_command(label="打开旧版调整", command=lambda: self.app.show_studio("调整"))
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
            self.focused = 0
            self.store.save()
            self.refresh()
        if errors:
            messagebox.showwarning("部分截图导入失败", "\n".join(errors[:8]), parent=self.page)

    def open_reference(self):
        if not self.current:
            return
        from .viewer import PhotoViewer
        path = self.store.picture(self.selected)
        PhotoViewer(self.app, (Tile(self.selected, self.current["name"], path=path, kind="reference"),), 0)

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

    def refresh_recommendations(self):
        for widget in self.recommendations.winfo_children():
            widget.destroy()
        self.recommendation_cards.clear()
        item = self.current
        if not item:
            self.recommendation_label.configure(text="AI 推荐")
            self.rank_position.configure(text="")
            return
        ranking = self.ranking()
        total = len(self.ranking(show_low=True))
        self.focused = min(self.focused, max(0, len(ranking) - 1))
        threshold = self.store.threshold(item, self.mode.get())
        self.recommendation_label.configure(text=f"AI 推荐  {len(ranking)}/{total} 项达标 · 阈值 {threshold:.2f}")
        self.rank_position.configure(text=f"{self.focused + 1}/{len(ranking)}" if ranking else "")
        if not ranking:
            ttk.Label(self.recommendations, text="暂无达标推荐。可降低阈值、深度检索或手动添加。",
                      wraplength=layout_units(220)).place(relx=.5, rely=.5, anchor="center")
            return

        start = min(max(self.focused - 1, 0), max(0, len(ranking) - 3))
        indices = list(range(start, min(start + 3, len(ranking))))
        sides = [index for index in indices if index != self.focused]
        if len(sides) == 2:
            indices = [sides[0], self.focused, sides[1]]
        quick = self.mode.get() == MODES[0]
        self.rank_arrows = tuple(RoundedAction(self.recommendations, text=glyph,
                                              command=lambda d=delta: self.browse_rank(d), min_width=22)
                                 for glyph, delta in (("‹", -1), ("›", 1)))
        self.rank_arrows[0].state(["disabled"] if not self.focused else ["!disabled"])
        self.rank_arrows[1].state(["disabled"] if self.focused + 1 == len(ranking) else ["!disabled"])
        for index in indices:
            name, score = ranking[index]
            group = self.groups.get(name)
            members = tuple(group.members) if quick and group else (name,)
            title = group.name if quick and group else Path(name).name
            context = f"{len(group.members)} 张 · 封面" if quick and group else group.name if group else "未分组"
            column = ttk.Frame(self.recommendations)
            info = ttk.Frame(column)
            info.columnconfigure(0, weight=1)
            heading = ttk.Label(info, anchor="w")
            heading.grid(row=0, column=0, sticky="ew")
            accent = self.page._root().component_styles.palette["Accent"]
            ttk.Label(info, text=f"{score:.3f}", foreground=accent).grid(row=0, column=1, sticky="e")
            group_label = ttk.Label(info, text=context, style="Muted.TLabel")
            group_label.grid(row=1, column=0, sticky="w")
            controls = ttk.Frame(info)
            controls.grid(row=1, column=1, sticky="e")
            added = all(member in item["candidates"] for member in members)
            label = ("移出整组" if added else "添加整组") if quick and group else ("移出候选" if added else "加入候选")
            button = action(controls, label, lambda names=members: self.toggle_recommended(names), height=26)
            button.pack_configure(padx=0)
            if not quick and group:
                more = action(controls, "组 ▾", lambda g=group: self.recommended_group_menu(g), height=26)
                more.pack_configure(padx=layout_units((3, 0)))
            preview = ReferencePreview(column, self.app)
            preview.rank = index + 1
            preview.selected = index == self.focused
            preview.on_picture = self.position_recommendations
            preview.load(self.catalog.root / name)
            def card_menu(event=None, group=group, names=members, label=label):
                popup = tk.Menu(self.page, tearoff=False)
                popup.add_command(label=label, command=lambda: self.toggle_recommended(names))
                if group and not quick:
                    popup.add_command(label="查看所在组", command=lambda: self.selector(True, group_id=group.id))
                    popup.add_command(label="添加整组", command=lambda: self.add_candidates(group.members))
                x, y = (event.x_root, event.y_root) if event else self.recommendations.winfo_pointerxy()
                popup.tk_popup(x, y)
            compact_menu = RoundedAction(info, text="…", command=card_menu, min_width=24,
                                         height=26, style="Nav.Icon.TButton")
            compact_menu.grid(row=1, column=1, sticky="e")
            compact_menu.grid_remove()
            for widget in (preview, heading):
                widget.bind("<Button-1>", lambda _, i=index: self.focus_rank(i))
                widget.bind("<Button-3>", card_menu)
            self.recommendation_cards.append((column, preview, info, heading, title, group_label, controls, compact_menu))
        self.recommendations.after_idle(self.position_recommendations)

    def position_recommendations(self, _event=None):
        area = self.recommendations
        width, height = area.winfo_width(), area.winfo_height()
        if not self.recommendation_cards or min(width, height) <= 1:
            return
        px = layout_pixels(area)
        gap, arrow_width = px(14), px(24)
        cards = self.recommendation_cards
        scales = [1.3 if preview.selected else 1 for _, preview, *_ in cards]
        ratios = [preview.picture.width / preview.picture.height if preview.picture else 16 / 9
                  for _, preview, *_ in cards]
        info_height = max(info.winfo_reqheight() for _, _, info, *_ in cards)
        footer_gap = px(3)
        image_area = max(1, height - info_height - footer_gap)
        space = max(1, width - 2 * (arrow_width + px(4)) - gap * (len(cards) - 1))
        base = min(space / sum(scales), *(image_area * ratio / scale for ratio, scale in zip(ratios, scales)))
        widths = [max(1, round(base * scale)) for scale in scales]
        cluster = sum(widths) + gap * (len(cards) - 1)
        start = (width - cluster) // 2
        arrow_y = max(0, (image_area - px(30)) // 2)
        for arrow, x in zip(self.rank_arrows, (start - arrow_width - px(4), start + cluster + px(4))):
            arrow.place(x=x, y=arrow_y, width=arrow_width)
        face = ttk.Style(area).lookup("TLabel", "font") or "TkDefaultFont"
        if face != getattr(self, "recommendation_face", None):
            self.recommendation_face = face
            self.recommendation_font = font.Font(root=area, font=face)
        for card, card_width, ratio in zip(cards, widths, ratios):
            column, preview, info, heading, title, group, controls, compact_menu = card
            picture_height = min(image_area, max(1, round(card_width / ratio)))
            column.place(x=start, y=0, width=card_width, height=height)
            preview.place(x=0, y=image_area - picture_height, width=card_width, height=picture_height)
            info.place(x=0, y=image_area + footer_gap, width=card_width, height=info_height)
            score = next(widget for widget in info.grid_slaves(row=0, column=1))
            heading.configure(text=elide(self.recommendation_font, title,
                                        max(0, card_width - score.winfo_reqwidth() - px(4))))
            compact = card_width < controls.winfo_reqwidth()
            if compact:
                controls.grid_remove()
                if card_width >= compact_menu.winfo_reqwidth():
                    compact_menu.grid()
                else:
                    compact_menu.grid_remove()
            else:
                compact_menu.grid_remove()
                controls.grid()
            if compact or card_width < controls.winfo_reqwidth() + group.winfo_reqwidth() + px(4):
                group.grid_remove()
            else:
                group.grid()
            start += card_width + gap

    def toggle_recommended(self, names):
        if all(name in self.current["candidates"] for name in names):
            self.remove_candidates(names)
        else:
            self.add_candidates(names)

    def recommended_group_menu(self, group):
        menu = tk.Menu(self.page, tearoff=False)
        menu.add_command(label="查看所在组", command=lambda: self.selector(True, group_id=group.id))
        menu.add_command(label="添加整组", command=lambda: self.add_candidates(group.members))
        menu.tk_popup(self.page.winfo_pointerx(), self.page.winfo_pointery())

    def focus_rank(self, index):
        self.focused = index
        self.refresh_recommendations()

    def browse_rank(self, delta):
        count = len(self.ranking())
        if count:
            self.focus_rank(max(0, min(count - 1, self.focused + delta)))

    def add_candidates(self, names, key=None):
        item = self.store.screenshots[key or self.selected]
        item["candidates"] = list(dict.fromkeys([*item["candidates"], *names]))
        if names:
            item["missing"] = False
        self.store.save()
        self.refresh()

    def show_right(self, mode):
        self.right_mode.set(mode)
        self.refresh_right()

    def versions(self, key, name):
        reference = self.store.picture(key)
        return [item for item in self.catalog.adjustments
                if item["source"] == name and Path(item.get("reference_source") or item["reference"]) == reference
                and Path(item["path"]).is_file()]

    def refresh_right(self):
        item = self.current
        pairs, candidates = (list(dict.fromkeys(item["pairs"])), list(dict.fromkeys(item["candidates"]))) if item else ([], [])
        self.right_buttons["候选"].configure(text=f"候选 {len(candidates)}")
        self.right_buttons["配对"].configure(text=f"配对 {len(pairs)}")
        for mode, button in self.right_buttons.items():
            button.state(["selected" if mode == self.right_mode.get() else "!selected"])
        self.right_members = {}
        tiles = []
        for name in pairs if self.right_mode.get() == "配对" else candidates:
            group = self.groups.get(name)
            aggregate = group and self.right_mode.get() == "候选"
            key = "group:" + group.id if aggregate else name
            if key in self.right_members:
                self.right_members[key].append(name)
                continue
            self.right_members[key] = [name]
            if aggregate:
                count, total = sum(member in candidates for member in group.members), len(group.members)
                info = f"{count}/{total} 张候选照片" if count < total else f"{count} 张候选照片"
                expanded = group.id in self.expanded_candidates
                tiles.append(Tile(key, f"{'▾' if expanded else '▸'} {group.name}", info,
                                  self.catalog.root / group.cover))
            else:
                info = f"{len(self.versions(self.selected, name))} 个调整方案" if name in pairs else "未分组"
                tiles.append(Tile(key, Path(name).name, info, self.catalog.root / name))
        displayed = []
        for tile in tiles:
            displayed.append(tile)
            group_id = tile.key.removeprefix("group:")
            if tile.key.startswith("group:") and group_id in self.expanded_candidates:
                for name in self.right_members[tile.key]:
                    child_key = "member:" + name
                    self.right_members[child_key] = [name]
                    displayed.append(Tile(child_key, "↳ " + Path(name).name, "组内候选", self.catalog.root / name))
        self.right_gallery.set_sections([(None, displayed)])
        if displayed:
            self.right_empty.place_forget()
        else:
            paired = self.right_mode.get() == "配对"
            self.right_empty_icon.configure(text="◇" if paired else "▧")
            self.right_empty_title.configure(text="请先选择截图" if not item else "暂无配对" if paired else "暂无候选")
            self.right_empty_hint.configure(text="导入截图后开始匹配。" if not item else
                                            "在「匹配与调整」中确认实拍。" if paired else
                                            "从 AI 推荐或手动浏览中添加。")
            background = self.page._root().component_styles.palette["Background"]
            for widget in (self.right_empty_icon, self.right_empty_title, self.right_empty_hint):
                widget.configure(background=background)
            self.right_empty.place(relx=.5, rely=.5, anchor="center")
            self.right_empty.lift()

    def right_selection(self):
        return list(dict.fromkeys(name for key in self.right_gallery.selected
                                  for name in self.right_members.get(key, [])))

    def update_right_actions(self, _count):
        enabled = bool(self.right_selection()) and not self.app.busy
        self.group_button.state(["!disabled" if enabled else "disabled"])

    def toggle_candidate_group(self, tile):
        group_id = tile.key.removeprefix("group:")
        self.expanded_candidates.symmetric_difference_update((group_id,))
        self.refresh_right()

    def open_right(self, tile):
        if tile.key.startswith("group:"):
            self.toggle_candidate_group(tile)
        else:
            self.enter_right_workspace(tile)

    def enter_right_workspace(self, tile):
        members = self.right_members.get(tile.key, [])
        if members:
            self.open_workspace(members[0])

    def right_menu(self, event, tile):
        if not tile:
            return
        names = self.right_members.get(tile.key, [])
        menu = tk.Menu(self.page, tearoff=False)
        if tile.key.startswith("group:"):
            expanded = tile.key.removeprefix("group:") in self.expanded_candidates
            menu.add_command(label="收起组内候选" if expanded else "展开组内候选",
                             command=lambda: self.toggle_candidate_group(tile))
        menu.add_command(label="进入工作区", command=lambda: self.enter_right_workspace(tile))
        if self.right_mode.get() == "候选":
            menu.add_command(label="移出候选", command=lambda: self.remove_candidates(names))
        menu.add_command(label="分组操作", command=lambda: self.group_menu(self.right_selection() or names))
        menu.tk_popup(event.x_root, event.y_root)

    def remove_candidates(self, names):
        self.current["candidates"] = [name for name in self.current["candidates"] if name not in names]
        self.store.save()
        self.refresh()

    def ai_settings(self):
        dialog = tk.Toplevel(self.page)
        dialog.title("AI 匹配设置")
        dialog.transient(self.app.root)
        dialog.resizable(False, False)
        body = ttk.Frame(dialog, padding=layout_units(16), width=layout_units(330))
        body.pack(fill="both", expand=True)
        mode = tk.StringVar(master=dialog, value=self.mode.get())
        slot = ttk.Frame(body)
        def set_value(value):
            self.store.preferences.set_threshold(mode.get(), value)
            self.refresh()
        def controls():
            for child in slot.winfo_children():
                child.destroy()
            threshold_control(slot, self.store.preferences.thresholds[mode.get()], set_value)
        Choice(body, mode, MODES, controls, width=12).pack(anchor="w")
        ttk.Label(body, text="全局最低相似度阈值").pack(anchor="w", pady=layout_units(8))
        slot.pack(fill="x")
        buttons = ttk.Frame(body)
        buttons.pack(fill="x", pady=layout_units((10, 0)))
        def preset(value):
            set_value(value)
            controls()
        for label, delta in (("宽松", -.10), ("标准", 0), ("严格", .10)):
            action(buttons, label, lambda d=delta: preset(DEFAULT_THRESHOLDS[mode.get()] + d))
        controls()
        action(body, "恢复默认", lambda: preset(DEFAULT_THRESHOLDS[mode.get()]))
        action(body, "完成", dialog.destroy, side="right")

    def batch_menu(self):
        menu = tk.Menu(self.page, tearoff=False)
        menu.add_command(label="检索待匹配截图", command=lambda: self.start_search(
            [key for key, item in self.store.screenshots.items() if self.status(item) == STATUSES[1]]))
        menu.add_command(label="重新检索当前筛选范围", command=lambda: self.start_search(self.shown))
        menu.add_command(label="重新检索全部截图", command=lambda: self.start_search(list(self.store.screenshots)))
        menu.tk_popup(self.header.winfo_pointerx(), self.header.winfo_pointery())

    def search_current(self):
        if self.selected:
            self.start_search([self.selected])

    def start_search(self, keys):
        if self.job or not keys or self.app.busy:
            return
        mode = self.mode.get()
        library = search_library(self.catalog, mode)
        paths = [(key, self.store.picture(key)) for key in keys]
        queue, cancelled = Queue(), Event()
        self.job = cancelled
        self.cancel_button.state(["!disabled"])
        self.progress.set("正在准备 AI 检索")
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
                    self.cancel_button.state(["disabled"])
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

    def group_menu(self, names, event=None):
        if not names and not self.group_history:
            return
        menu = tk.Menu(self.page, tearoff=False)
        def edit(callback):
            if self.app.busy:
                return
            self.group_history.append(deepcopy(self.catalog.groups))
            callback()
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
            menu.add_command(label="撤销分组修改", command=undo)
        menu.tk_popup(event.x_root if event else self.page.winfo_pointerx(),
                      event.y_root if event else self.page.winfo_pointery())

    def open_workspace(self, name=None):
        if not self.current or self.app.busy:
            return
        names = self.current["candidates"] + self.current["pairs"]
        if not names:
            self.selector(False)
            return
        if self.workspace is None:
            for child in (self.header, self.footer, self.columns):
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
        workspace.main_footer.pack(side="bottom", fill="x", pady=layout_units((6, 0)))
        self.columns.pack(fill="both", expand=True, pady=layout_units(6))
        self.refresh()
