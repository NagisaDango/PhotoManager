"""Virtualized AI and manual candidate selection for pilgrimage."""
from pathlib import Path
import tkinter as tk
from tkinter import ttk

from photomanager.storage.pilgrimage import MODES
from .controls import Choice
from .dpi import layout_units
from .gallery import Tile
from .folder_tree import FolderTree
from .pilgrimage import ReferencePreview, action, gallery_panel, threshold_control


class PhotoSelector:
    def __init__(self, owner, ai, on_add, *, group_id=None):
        self.owner = owner
        self.on_add = on_add
        self.key, self.item = owner.selected, owner.current
        self.marked = {}
        self.selected = set()
        owner.selector_open = True
        self.expanded = None
        self.dialog = dialog = tk.Toplevel(owner.page)
        dialog.transient(owner.app.root)
        dialog.grab_set()
        dialog.bind("<Destroy>", self.closed, add=True)
        dialog.title("添加配对照片")
        dialog.geometry(f"{max(680, int(owner.app.root.winfo_width() * .8))}x"
                        f"{max(480, int(owner.app.root.winfo_height() * .8))}")
        dialog.minsize(620, 420)
        self.tab = tk.StringVar(master=dialog, value="AI 推荐" if ai else "手动浏览")
        self.sort = tk.StringVar(master=dialog, value="相似度 ↓" if ai else "拍摄时间 ↓")
        self.layout = tk.StringVar(master=dialog, value="网格")
        self.scope = tk.StringVar(master=dialog, value="全部照片")
        self.query = tk.StringVar(master=dialog)
        self.low = tk.BooleanVar(master=dialog)
        self.summary = tk.StringVar(master=dialog)
        self.qualified = tk.StringVar(master=dialog)
        top = ttk.Frame(dialog, padding=layout_units(8))
        top.pack(fill="x")
        for title in ("AI 推荐", "手动浏览"):
            action(top, title, lambda key=title: self.switch_tab(key))
        action(top, "最大化", lambda: dialog.state("normal" if dialog.state() == "zoomed" else "zoomed"),
               side="right")
        action(top, "返回全部结果", self.back_to_results)
        Choice(top, self.layout, ("网格", "列表"), self.draw, width=8).pack(side="right")
        footer = ttk.Frame(dialog, padding=layout_units(8))
        footer.pack(side="bottom", fill="x")
        ttk.Label(footer, textvariable=self.summary).pack(side="left")
        action(footer, "添加配对", self.commit, side="right", style="Primary.TButton")
        action(footer, "取消", dialog.destroy, side="right")
        action(footer, "分组操作", lambda: owner.group_menu(self.chosen()), side="right")
        sidebar = ttk.Frame(dialog, padding=layout_units(8), width=layout_units(210))
        sidebar.pack(side="left", fill="y")
        ttk.Label(sidebar, text=self.item["name"]).pack(anchor="w")
        reference = ReferencePreview(sidebar, owner.app)
        reference.configure(height=layout_units(120), width=layout_units(185))
        reference.pack(fill="x", pady=layout_units(8))
        reference.load(owner.store.picture(owner.selected))
        self.options = ttk.Frame(sidebar)
        self.options.pack(fill="both", expand=True)
        content = ttk.Frame(dialog, padding=layout_units(8))
        content.pack(fill="both", expand=True)
        toolbar = ttk.Frame(content)
        toolbar.pack(fill="x")
        entry = ttk.Entry(toolbar, textvariable=self.query)
        entry.pack(side="left", fill="x", expand=True)
        choices = ("相似度 ↓", "拍摄时间 ↓", "拍摄时间 ↑", "分组", "名称 ↑")
        if group_id is not None and owner.mode.get() == MODES[0]:
            choices = ("跟随组内排序", *choices)
        Choice(toolbar, self.sort, choices, self.draw, width=14).pack(side="right")
        self.gallery = gallery_panel(content, owner.app, self.open, self.update_selection, self.menu)
        self.query.trace_add("write", lambda *_: self.draw())
        self.switch_tab(self.tab.get())
        if group_id is not None:
            self.expanded = group_id
            if "跟随组内排序" in choices:
                self.sort.set("跟随组内排序")
            self.draw()

    def switch_tab(self, tab):
        self.tab.set(tab)
        self.expanded = None
        self.sort.set("相似度 ↓" if tab == "AI 推荐" else "拍摄时间 ↓")
        for child in self.options.winfo_children():
            child.destroy()
        if tab == "AI 推荐":
            Choice(self.options, self.owner.mode, MODES, self.change_mode, width=12).pack(anchor="w")
            row = ttk.Frame(self.options)
            row.pack(fill="x", pady=layout_units(8))
            mode = self.owner.mode.get()
            def threshold(value):
                self.item["thresholds"][mode] = value
                self.owner.store.save()
                self.draw()
            threshold_control(row, self.owner.store.threshold(self.item, mode), threshold)
            action(self.options, "使用全局阈值", self.clear_threshold).pack_configure(side="top", anchor="w")
            ttk.Checkbutton(self.options, text="显示低于阈值结果", variable=self.low, command=self.draw).pack(anchor="w")
            ttk.Label(self.options, textvariable=self.qualified, style="Muted.TLabel").pack(anchor="w")
        else:
            folders = sorted({str(Path(name).parent) for name in self.owner.catalog.assets
                              if Path(name).parent != Path(".")})
            Choice(self.options, self.scope, ("全部照片", "分组照片", "未分组照片", *folders),
                   self.draw, width=17).pack(anchor="w")
            root = self.owner.catalog.root
            def current():
                scope = self.scope.get()
                return root if scope in ("全部照片", "分组照片", "未分组照片") else root / scope
            def select(path):
                self.scope.set("全部照片" if path == root else str(path.relative_to(root)))
                self.draw()
            tree = FolderTree(self.options, select, current, root=root)
            tree.configure(width=layout_units(190), height=layout_units(170))
            tree.pack(fill="both", expand=True, pady=layout_units((8, 0)))
        self.draw()

    def change_mode(self):
        self.owner.change_mode()
        self.switch_tab("AI 推荐")

    def clear_threshold(self):
        self.item["thresholds"].pop(self.owner.mode.get(), None)
        self.owner.store.save()
        self.switch_tab("AI 推荐")

    def draw(self):
        owner = self.owner
        rows = []
        ai = self.tab.get() == "AI 推荐"
        ranks = owner.ranking(self.item, show_low=True)
        scores = {name: (index, score) for index, (name, score) in enumerate(ranks, 1)}
        threshold = owner.store.threshold(self.item, owner.mode.get())
        self.qualified.set(f"{sum(score >= threshold for _, score in ranks)} / {len(ranks)} 项达标")
        choice = self.sort.get()
        if self.expanded:
            group = next((g for g in owner.catalog.groups if g.id == self.expanded), None)
            if group:
                members = (owner.ordered_recommendation_members(group, owner.recommendation_member_scores(self.item))
                           if choice == "跟随组内排序" else group.members)
                rows.extend((name, name, None, [name]) for name in members)
        elif ai:
            for name, score in ranks:
                if score < threshold and not self.low.get():
                    continue
                group = owner.groups.get(name) if owner.mode.get() == MODES[0] else None
                rows.append(("g:" + group.id if group else name, name, group, group.members if group else [name]))
        else:
            scope = self.scope.get()
            if scope in ("全部照片", "分组照片"):
                rows.extend(("g:" + g.id, g.cover, g, g.members) for g in owner.catalog.groups)
            if scope != "分组照片":
                rows.extend((name, name, None, [name]) for name in owner.catalog.assets
                            if (name not in owner.groups if scope in ("全部照片", "未分组照片")
                                else str(Path(name).parent) == scope))
        query = self.query.get().strip().casefold()
        rows = [row for row in rows if not query or query in (row[2].name if row[2] else "").casefold()
                or any(query in Path(name).name.casefold() for name in row[3])]
        if choice not in ("相似度 ↓", "跟随组内排序"):
            if choice == "分组":
                rows.sort(key=lambda row: (owner.groups[row[1]].name if row[1] in owner.groups else "~", row[1]))
            else:
                rows = owner.app.sort_items(rows, lambda row: (row[2].name if row[2] else Path(row[1]).name,
                                             owner.catalog.root / row[1], "group" if row[2] else "photo"), selection=choice)
        self.rows = {key: (group, members) for key, _, group, members in rows}
        self.selected = self.marked.keys() & self.rows.keys()
        self.gallery.selected = self.selected.copy()
        tiles = []
        for key, name, group, members in rows:
            rank_score = scores.get(name)
            photo_group = owner.groups.get(name)
            detail = f"{len(members)} 张" if group else photo_group.name if photo_group else "未分组"
            score = None
            if rank_score and ai:
                index, score = rank_score
                detail = f"#{index} · {score:.3f} · {detail}" + (" · 低于阈值" if score < threshold else "")
            if all(member in self.item["pairs"] for member in members):
                detail += " · 已配对"
            tiles.append(Tile(key, group.name if group else Path(name).name, detail, owner.catalog.root / name,
                              similarity=score if self.layout.get() == "列表" else None,
                              below_threshold=score is not None and score < threshold))
        sections = [(None, tiles)] if self.layout.get() == "网格" else [(tile.caption, [tile]) for tile in tiles]
        self.gallery.set_sections(sections)

    def update_selection(self, _):
        self.selected = self.gallery.selected.copy()
        for key, (_, members) in self.rows.items():
            if key in self.selected:
                self.marked[key] = members
            else:
                self.marked.pop(key, None)
        names = self.chosen()
        groups = sum(key.startswith("g:") for key in self.marked)
        count = sum(name not in self.item["pairs"] for name in names)
        self.summary.set(f"已选 {groups} 组 · {len(names)} 张 · 新增 {count} 张")

    def chosen(self):
        return list(dict.fromkeys(name for members in self.marked.values() for name in members))

    def back_to_results(self):
        self.expanded = None
        if self.sort.get() == "跟随组内排序":
            self.sort.set("相似度 ↓")
        self.draw()

    def closed(self, event):
        if event.widget is self.dialog:
            self.owner.selector_open = False
            if self.owner.page.winfo_exists():
                self.owner.page.after_idle(self.owner.refresh)

    def open(self, tile):
        group = self.rows.get(tile.key, (None, ()))[0] or self.owner.groups.get(tile.key)
        if group:
            self.expanded = group.id
            self.draw()

    def menu(self, event, tile):
        popup = tk.Menu(self.dialog, tearoff=False)
        if tile:
            popup.add_command(label="查看所在组", command=lambda: self.open(tile))
        if self.expanded:
            popup.add_command(label="返回全部结果", command=self.back_to_results)
        popup.add_command(label="分组操作", command=lambda: self.owner.group_menu(self.chosen(), event))
        popup.tk_popup(event.x_root, event.y_root)

    def commit(self):
        names = self.chosen()
        if names:
            self.owner.add_pairs(names, self.key)
        self.dialog.destroy()
        if self.on_add:
            self.on_add()
