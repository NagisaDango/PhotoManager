"""Photo selection, pairing and version controls for one reference screenshot."""
from copy import deepcopy
from pathlib import Path
import tkinter as tk
from tkinter import simpledialog, ttk

from .controls import Choice
from .dpi import layout_units
from .pilgrimage import action
from .gallery import Tile
from .studio import PhotoStrip
from .viewer import PhotoViewer


class MatchingWorkspace:
    def __init__(self, owner, name):
        self.owner, self.app, self.store = owner, owner.app, owner.store
        self.frame = ttk.Frame(owner.page)
        self.frame.pack(fill="both", expand=True)
        self.main_footer = owner.footer
        self.key = owner.selected
        self.current = None
        self.marked = set()
        top = ttk.Frame(self.frame)
        top.pack(fill="x")
        action(top, "‹ 返回巡礼", owner.close_workspace)
        action(top, "上一张截图", lambda: self.step_screenshot(-1))
        action(top, "下一张截图", lambda: self.step_screenshot(1))
        ttk.Label(top, text=owner.current["name"], style="Section.TLabel").pack(side="left", padx=layout_units(8))
        action(top, "查看实拍原图", self.view_photo, side="right")
        self.metadata = tk.StringVar(master=self.frame)
        self.pair_state = tk.StringVar(master=self.frame)
        bottom = ttk.Frame(self.frame)
        bottom.pack(side="bottom", fill="x")
        ttk.Label(bottom, textvariable=self.metadata).pack(side="left")
        for score in range(6):
            action(bottom, f"{score}★", lambda n=score: self.rate(n))
        action(bottom, "保存并配对", self.save_and_pair, side="right")
        self.pair_button = action(bottom, "确认配对", self.pair, side="right", style="Primary.TButton")
        ttk.Label(bottom, textvariable=self.pair_state).pack(side="right")
        bar = ttk.Frame(self.frame)
        bar.pack(side="bottom", fill="x")
        self.strip_area = ttk.Frame(self.frame)
        self.strip_area.pack(side="bottom", fill="x", before=bar)
        self.sort = tk.StringVar(master=self.frame, value=owner.view.get("workspace_sort", "相似度 ↓"))
        self.hide_other = tk.BooleanVar(master=self.frame, value=owner.view.get("hide_other", False))
        Choice(bar, self.sort, ("相似度 ↓", "分组", "拍摄时间 ↓", "拍摄时间 ↑"), self.sort_strip,
               width=13).pack(side="left")
        ttk.Checkbutton(bar, text="隐藏其他截图已配对", variable=self.hide_other,
                        command=self.sort_strip).pack(side="left")
        action(bar, "追加候选", self.candidate_menu)
        action(bar, "分组操作", lambda: owner.group_menu(self.selected_photos()))
        action(bar, "胶片栏", self.toggle_strip, side="right")
        if owner.current.get("strip_collapsed", False):
            self.strip_area.pack_forget()
        action(bar, "›", lambda: self.step_photo(1), side="right")
        action(bar, "‹", lambda: self.step_photo(-1), side="right")
        self.editor_holder = ttk.Frame(self.frame)
        self.editor_holder.pack(fill="both", expand=True)
        self.strip = None
        self.registration = None
        self.build_strip(name or owner.current.get("last_photo"))

    def candidate_menu(self):
        menu = tk.Menu(self.frame, tearoff=False)
        menu.add_command(label="追加 AI 推荐", command=lambda: self.owner.selector(True, self.sort_strip))
        menu.add_command(label="手动浏览追加", command=lambda: self.owner.selector(False, self.sort_strip))
        menu.add_command(label="移出候选", command=self.remove_current)
        menu.tk_popup(self.frame.winfo_pointerx(), self.frame.winfo_pointery())

    def photos(self):
        item = self.owner.current
        other = {name for key, shot in self.store.screenshots.items() if key != self.key
                 for name in shot["pairs"]}
        names = list(dict.fromkeys([*item["candidates"], *item["pairs"]]))
        if self.hide_other.get():
            names = [name for name in names if name not in other or name in item["pairs"]]
        names = [name for name in names if (self.owner.catalog.root / name).is_file()]
        choice = self.sort.get()
        if choice == "相似度 ↓":
            scores = dict(self.owner.ranking(show_low=True))
            names.sort(key=lambda name: -scores.get(name, -2))
        elif choice == "分组":
            names.sort(key=lambda name: (self.owner.groups[name].name if name in self.owner.groups else "~", name))
        else:
            names = self.app.sort_items(names, lambda name: (Path(name).name, self.owner.catalog.root / name, "photo"),
                                        selection=choice)
        return names, other

    def build_strip(self, preferred=None):
        names, other = self.photos()
        self.names = names
        for child in self.strip_area.winfo_children():
            child.destroy()
        if not names:
            self.open_photo(None)
            return
        item = self.owner.current
        def card(name):
            group = self.owner.groups.get(name)
            marks = ("•" if name in self.marked else "") + ("✓" if name in item["pairs"] else "") + ("↗" if name in other else "")
            if self.owner.versions(self.key, name):
                marks += "◆"
            return (f"{marks} {Path(name).name}", self.owner.catalog.root / name,
                    bool(group and group.cover == name), self.owner.catalog.ratings.get(name, 0))
        index = names.index(preferred) if preferred in names else 0
        self.strip = PhotoStrip(self.app, self.strip_area, [lambda n=name: card(n) for name in names], index,
                                lambda i: self.open_photo(names[i]), item, "workspace_scroll")
        self.strip.strip.bind("<Control-ButtonRelease-1>", self.mark_photo)
        self.strip.strip.bind("<Shift-ButtonRelease-1>", lambda event: self.mark_photo(event, span=True))
        self.strip.strip.bind("<Button-3>", lambda event: self.owner.group_menu(self.selected_photos(), event))
        self.open_photo(names[index])

    def selected_photos(self):
        return [name for name in self.names if name in self.marked] or ([self.current] if self.current else [])

    def mark_photo(self, event, span=False):
        index = int(self.strip.strip.canvasx(event.x) // self.strip.ITEM_WIDTH)
        if 0 <= index < len(self.names):
            anchor = self.names.index(self.current) if self.current in self.names else index
            if span:
                first, last = sorted((anchor, index))
                self.marked.update(self.names[first:last + 1])
            else:
                self.marked.symmetric_difference_update((self.names[index],))
            self.strip.draw_strip()
        return "break"

    def toggle_strip(self):
        if self.strip_area.winfo_manager():
            self.strip_area.pack_forget()
        else:
            self.strip_area.pack(side="bottom", fill="x", before=self.editor_holder)
        self.owner.current["strip_collapsed"] = not bool(self.strip_area.winfo_manager())
        self.store.save()

    def sort_strip(self):
        self.owner.view["workspace_sort"] = self.sort.get()
        self.owner.view["hide_other"] = self.hide_other.get()
        self.store.save()
        self.build_strip(self.current)

    def step_photo(self, delta):
        if self.current in self.names and not self.app.busy:
            index = max(0, min(len(self.names) - 1, self.names.index(self.current) + delta))
            self.strip.index = index
            self.strip.reveal(index)
            self.open_photo(self.names[index])

    def step_screenshot(self, delta):
        if self.app.busy:
            return
        owner = self.owner
        owner.close_workspace()
        owner.step(delta)
        owner.open_workspace()

    def open_photo(self, name, version=None):
        if self.app.busy:
            return
        from photomanager.registration.gui import RegistrationWindow
        self.current = name
        for child in self.editor_holder.winfo_children():
            child.destroy()
        self.registration = None
        if name is None:
            ttk.Label(self.editor_holder, text="请追加一张候选实拍。").pack(anchor="w")
            return
        item = self.owner.current
        item["last_photo"] = name
        self.store.save()
        draft = item["drafts"].setdefault(name, {})
        photo = self.owner.catalog.root / name
        reference = self.store.picture(self.key)
        versions = self.owner.versions(self.key, name)
        historic = ttk.Frame(self.editor_holder)
        historic.pack(fill="x")
        names = item.setdefault("version_names", {})
        choices = {"当前草稿": None, "原图参数": None}
        choices.update({f"方案 {index} · {names[path] or '未命名'}" if path in names else f"方案 {index}": path
                        for index, saved in enumerate(versions, 1) for path in [saved["path"]]})
        choice = tk.StringVar(master=historic, value=version if version in choices else "当前草稿")
        def load_version():
            selected = choice.get()
            if selected == "原图参数":
                draft.pop("geometry", None)
                draft.get("view", {}).pop("draft", None)
            elif selected != "当前草稿":
                path = choices[selected]
                saved = item.get("version_parameters", {}).get(path)
                if saved is not None:
                    draft["geometry"] = deepcopy(saved)
                    draft.get("view", {}).pop("draft", None)
            self.store.save()
            self.open_photo(name, selected)
        Choice(historic, choice, tuple(choices), load_version, width=17).pack(side="left")
        ttk.Label(historic, text=f"{len(versions)} 个已保存方案").pack(side="left", padx=layout_units(6))

        def rename():
            path = choices.get(choice.get())
            if path is None:
                return
            title = simpledialog.askstring("方案名称", "输入新名称", initialvalue=names.get(path, ""),
                                           parent=self.frame)
            if title is not None:
                names[path] = title.strip()
                self.store.save()
                self.open_photo(name)
        action(historic, "重命名方案", rename, side="right")

        def result(source, ref, path):
            pair = dict(source=name, reference=str(path.with_name("reference.png")),
                        path=str(path), reference_source=str(ref))
            self.app.adjustment_store.save(self.owner.catalog.root, pair)
            self.owner.catalog.adjustments.append(pair)
            item.setdefault("version_parameters", {})[str(path)] = deepcopy(draft.get("geometry", {}))
            if self.save_pair:
                self.confirm_pair(name)
            self.save_pair = False
            self.store.save()

        self.save_pair = False
        host = ttk.Frame(self.editor_holder)
        host.pack(fill="both", expand=True)
        self.registration = RegistrationWindow(
            host, str(reference), str(photo), str(self.store.directory / "Versions" / self.key),
            lambda _: None, lambda busy: setattr(self.app, "busy", busy), result,
            point_dir=self.store.directory / "Points", inline=True, points_inline=True,
            editor_parent=host, state=draft, saved_output=Path(versions[-1]["path"]) if versions else None,
            preview_cache=self.app.previews, dock_preferences=item.setdefault("docks", {}),
            fixed_reference=True, on_draft=self.store.save,
        )
        self.update_status()

    def view_photo(self):
        if not self.current or self.app.busy:
            return
        root = self.owner.catalog.root
        photos = self.app.viewer_metadata(self.app.photo_tile(root / name) for name in self.names)
        PhotoViewer(self.app, photos, self.names.index(self.current), on_rating=self.update_status)

    def remove_current(self):
        if self.current and not self.app.busy:
            self.owner.remove_candidates(self.selected_photos())
            self.marked.clear()
            self.build_strip(self.current)

    def rate(self, score):
        if self.current and not self.app.busy:
            self.app.save_ratings([self.current], score)
            self.update_status()

    def update_status(self):
        item = self.owner.current
        if not self.current:
            self.pair_state.set("")
            self.metadata.set("")
            return
        group = self.owner.groups.get(self.current)
        self.metadata.set(f"{Path(self.current).name} · {group.name if group else '未分组'}"
                          f" · {self.owner.catalog.ratings.get(self.current, 0)}★")
        self.pair_state.set(f"已配对 {len(item['pairs'])} 张")
        self.pair_button.configure(text="取消配对" if self.current in item["pairs"] else "确认配对")
        if self.strip:
            self.strip.draw_strip()

    def confirm_pair(self, name):
        item = self.owner.current
        if name not in item["pairs"]:
            item["pairs"].append(name)
            item["missing"] = False
            self.store.save()
        self.update_status()

    def pair(self):
        if self.current is None or self.app.busy:
            return
        if self.current in self.owner.current["pairs"]:
            self.owner.current["pairs"].remove(self.current)
            self.store.save()
            self.update_status()
        else:
            self.confirm_pair(self.current)

    def save_and_pair(self):
        if self.registration is not None and not self.app.busy:
            self.save_pair = True
            self.registration._preview()
            if not self.app.busy:
                self.save_pair = False
