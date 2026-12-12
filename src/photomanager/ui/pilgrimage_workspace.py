"""Photo selection, pairing and version controls for one reference screenshot."""
from copy import deepcopy
from pathlib import Path
import tkinter as tk
from tkinter import simpledialog, ttk

from .controls import Choice, RoundedAction
from .dpi import layout_pixels, layout_units
from .drawn_controls import CanvasScale
from .pilgrimage import action
from .studio import PhotoStrip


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
        action(top, "‹ 返回巡礼", owner.close_workspace, style="Ghost.TButton")
        action(top, "‹", lambda: self.step_screenshot(-1), style="Ghost.TButton")
        action(top, "›", lambda: self.step_screenshot(1), style="Ghost.TButton")
        ttk.Label(top, text="选片与调整", style="Section.TLabel").pack(side="left", padx=layout_units(8))
        ttk.Label(top, text=owner.current["name"], style="Muted.TLabel").pack(side="left", padx=layout_units(16))
        action(top, "调整选项", self.adjustment_menu, side="right", style="Ghost.TButton")
        action(top, "评分", self.rating_menu, side="right", style="Ghost.TButton")
        ttk.Separator(self.frame, style="Design.TSeparator").pack(fill="x")
        self.metadata = tk.StringVar(master=self.frame)
        bottom = self.bottom = ttk.Frame(self.frame)
        bottom.pack(side="bottom", fill="x")
        remove_style = "PilgrimageRemove.Ghost.TButton"
        ttk.Style(bottom).configure(remove_style, foreground=self.frame._root().component_styles.palette["Error"])
        action(bottom, "移除配对", self.remove_current, style=remove_style)
        ttk.Label(bottom, textvariable=self.metadata).pack(side="left")
        self.new_version = action(bottom, "另存为新方案", lambda: self.save_version(False),
                                  side="right", style="Primary.TButton")
        self.replace_version = action(bottom, "覆盖当前方案", lambda: self.save_version(True), side="right")
        self.version_slot = ttk.Frame(bottom)
        self.version_slot.pack(side="right")
        bar = self.strip_tools = ttk.Frame(self.frame)
        bar.pack(side="bottom", fill="x")
        self.strip_area = ttk.Frame(self.frame)
        self.strip_area.pack(side="bottom", fill="x", before=bar)
        self.sort = tk.StringVar(master=self.frame, value=owner.view.get("workspace_sort", "相似度 ↓"))
        self.strip_count = ttk.Label(bar, style="Section.TLabel")
        self.strip_count.pack(side="left", padx=layout_units(6))
        Choice(bar, self.sort, ("相似度 ↓", "分组", "拍摄时间 ↓", "拍摄时间 ↑"), self.sort_strip,
               width=11).pack(side="left")
        action(bar, "胶片栏", self.toggle_strip, side="right", style="Ghost.TButton")
        self.thumbnail_scale = tk.DoubleVar(master=bar, value=owner.view.get("workspace_thumbnail_scale", 1.0))
        CanvasScale(bar, from_=.75, to=1.5, variable=self.thumbnail_scale,
                    length=layout_pixels(bar)(46), command=self.resize_thumbnails).pack(side="right")
        ttk.Label(bar, text="缩略图大小", style="Muted.TLabel").pack(side="right", padx=layout_units(4))
        action(bar, "分组操作", lambda: owner.group_menu(self.selected_photos()), side="right", style="Ghost.TButton")
        action(bar, "+ 添加配对", self.candidate_menu, side="right", style="Ghost.TButton")
        if owner.current.get("strip_collapsed", False):
            self.strip_area.pack_forget()
        self.editor_holder = ttk.Frame(self.frame)
        self.editor_holder.pack(fill="both", expand=True)
        self.strip = None
        self.slider_task = None
        self.frame.bind("<Destroy>", self.cancel_slider, add=True)
        self.registration = None
        self.build_strip(name or owner.current.get("last_photo"))

    def candidate_menu(self):
        menu = tk.Menu(self.frame, tearoff=False)
        menu.add_command(label="从 AI 推荐添加配对", command=lambda: self.owner.selector(True, self.sort_strip))
        menu.add_command(label="手动添加配对", command=lambda: self.owner.selector(False, self.sort_strip))
        menu.add_command(label="移除配对", command=self.remove_current)
        menu.tk_popup(self.frame.winfo_pointerx(), self.frame.winfo_pointery())

    def photos(self):
        item = self.owner.current
        other = {name for key, shot in self.store.screenshots.items() if key != self.key
                 for name in shot["pairs"]}
        names = list(dict.fromkeys(item["pairs"]))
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
        self.strip_count.configure(text=f"配对照片（{len(names)}）")
        self.cancel_slider()
        self.strip = None
        for child in self.strip_area.winfo_children():
            child.destroy()
        if not names:
            self.open_photo(None)
            return
        item = self.owner.current
        def card(name):
            group = self.owner.groups.get(name)
            marks = "• " if name in self.marked else ""
            versions = len(self.owner.versions(self.key, name))
            return (marks + Path(name).name, self.owner.catalog.root / name,
                    bool(group and group.cover == name), self.owner.catalog.ratings.get(name, 0),
                    group.name if group else "未分组", f"{versions} 个方案" if versions else "")
        index = names.index(preferred) if preferred in names else 0
        self.strip = PhotoStrip(self.app, self.strip_area, [lambda n=name: card(n) for name in names], index,
                                lambda i: self.open_photo(names[i]), item, "workspace_scroll")
        self.strip.thumbnail_scale = self.thumbnail_scale.get()
        self.strip.strip.bind("<Control-ButtonRelease-1>", self.mark_photo)
        self.strip.strip.bind("<Shift-ButtonRelease-1>", lambda event: self.mark_photo(event, span=True))
        self.strip.strip.bind("<Button-3>", lambda event: self.owner.group_menu(self.selected_photos(), event))
        if len(names) > 1:
            self.photo_position = tk.DoubleVar(master=self.strip_area, value=index)
            slider = CanvasScale(self.strip_area, from_=0, to=len(names) - 1,
                                 variable=self.photo_position, length=layout_pixels(self.strip_area)(180),
                                 command=self.slider_change)
            slider.pack(fill="x", padx=layout_units(8))
        else:
            self.photo_position = None
        self.open_photo(names[index])

    def cancel_slider(self, _event=None):
        if self.slider_task is not None:
            self.frame.after_cancel(self.slider_task)
            self.slider_task = None

    def slider_change(self, value):
        self.cancel_slider()
        def choose():
            self.slider_task = None
            index = max(0, min(len(self.names) - 1, round(float(value))))
            self.strip.index = index
            self.strip.reveal(index)
            self.open_photo(self.names[index])
        if self.names and not self.app.busy:
            self.slider_task = self.frame.after(100, choose)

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

    def resize_thumbnails(self, value):
        scale = round(float(value), 2)
        self.owner.view["workspace_thumbnail_scale"] = scale
        if self.strip is not None:
            self.strip.thumbnail_scale = scale
            self.strip.draw_strip()
            self.strip.reveal(self.strip.index)

    def toggle_strip(self):
        if self.strip_area.winfo_manager():
            self.strip_area.pack_forget()
        else:
            self.strip_area.pack(side="bottom", fill="x", before=self.strip_tools)
        self.owner.current["strip_collapsed"] = not bool(self.strip_area.winfo_manager())
        self.store.save()

    def sort_strip(self):
        self.owner.view["workspace_sort"] = self.sort.get()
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

    def open_photo(self, name, version=None, *, force=False):
        if self.app.busy or (name == self.current and self.registration is not None and not force):
            return
        from photomanager.registration.gui import RegistrationWindow
        if self.registration is not None:
            editor = self.registration.editor
            if editor is not None:
                editor.window.destroy()
        self.current = name
        if name is not None and self.photo_position is not None:
            self.photo_position.set(self.names.index(name))
        for child in self.editor_holder.winfo_children():
            child.destroy()
        self.registration = None
        if name is None:
            ttk.Label(self.editor_holder, text="请先添加配对照片。").pack(anchor="w")
            self.update_status()
            return
        item = self.owner.current
        item["last_photo"] = name
        draft = item["drafts"].setdefault(name, {})
        reference = self.store.picture(self.key)
        photo = self.owner.catalog.root / name
        self.overwrite_path = None
        self.version_path = version or item.get("active_versions", {}).get(name)

        def result(source, ref, path):
            old = self.overwrite_path
            pair = dict(source=name, reference=str(path.with_name("reference.png")),
                        path=str(path), reference_source=str(ref))
            self.app.adjustment_store.save(self.owner.catalog.root, pair, replace_path=old)
            adjustments = self.owner.catalog.adjustments
            target = next((i for i, row in enumerate(adjustments) if row["path"] == old), None)
            if target is None:
                adjustments.append(pair)
            else:
                adjustments[target] = pair
                labels = item.setdefault("version_names", {})
                if old in labels:
                    labels[str(path)] = labels.pop(old)
                item.setdefault("version_parameters", {}).pop(old, None)
            item.setdefault("version_parameters", {})[str(path)] = deepcopy(draft.get("geometry", {}))
            self.version_path = item.setdefault("active_versions", {})[name] = str(path)
            self.overwrite_path = None
            self.store.save()
            self.update_status()

        host = ttk.Frame(self.editor_holder)
        host.pack(fill="both", expand=True)
        self.registration = RegistrationWindow(
            host, str(reference), str(photo), str(self.store.directory / "Versions" / self.key),
            lambda _: None, self.saving, result,
            point_dir=self.store.directory / "Points", inline=True, points_inline=True,
            editor_parent=host, state=draft, dock_preferences=item.setdefault("docks", {}),
            fixed_reference=True, on_draft=self.store.save, embedded=True,
        )
        self.registration._preview()
        editor = self.registration.editor
        if editor is not None:
            for glyph, delta, x, anchor in (("‹", -1, .5, "w"), ("›", 1, 1.0, "e")):
                arrow = RoundedAction(editor.dock.preview, text=glyph, min_width=24,
                                      command=lambda step=delta: self.step_photo(step))
                def place_arrow(*_, arrow=arrow, x=x, anchor=anchor):
                    left = .5 if editor.view_mode.get() == "左右对比" else 0
                    arrow.place(relx=left if x == .5 else x, rely=.5, anchor=anchor)
                editor.view_mode.trace_add("write", place_arrow)
                place_arrow()
        def show_error(*_):
            status = self.registration.status.get()
            if "失败" in status or "未得到" in status:
                self.app.status.set(status.splitlines()[0])
        self.registration.status.trace_add("write", show_error)
        self.store.save()
        self.update_status()

    def rating_menu(self):
        menu = tk.Menu(self.frame, tearoff=False)
        for score in range(6):
            menu.add_command(label=f"{score}★", command=lambda n=score: self.rate(n))
        menu.tk_popup(self.frame.winfo_pointerx(), self.frame.winfo_pointery())

    def adjustment_menu(self):
        from photomanager.registration.gui import MODES
        registration = self.registration
        if registration is None:
            return
        menu = tk.Menu(self.frame, tearoff=False)
        def change():
            if not self.app.busy:
                registration._preview()
        for mode in MODES:
            menu.add_radiobutton(label=mode, variable=registration.mode, value=mode, command=change)
        menu.add_separator()
        for size in ("原片分辨率", "实际裁切分辨率"):
            menu.add_radiobutton(label=size, variable=registration.resolution, value=size)
        menu.add_separator()
        menu.add_command(label="另存调整图副本", command=registration._save_copy)
        menu.add_command(label="打开结果文件夹", command=registration._open_result)
        menu.add_command(label="重命名当前方案", command=self.rename_current_version,
                         state="normal" if self.version_path else "disabled")
        menu.tk_popup(self.frame.winfo_pointerx(), self.frame.winfo_pointery())

    def rename_current_version(self):
        if not self.version_path or self.app.busy:
            return
        names = self.owner.current.setdefault("version_names", {})
        value = simpledialog.askstring("方案名称", "输入新名称", initialvalue=names.get(self.version_path, ""),
                                       parent=self.frame)
        if value is not None:
            names[self.version_path] = value.strip()
            self.store.save()
            self.update_versions()

    def saving(self, active):
        self.app.busy = active
        self.new_version.state(["disabled" if active else "!disabled"])
        self.replace_version.state(["disabled" if active or not self.version_path else "!disabled"])

    def save_version(self, overwrite):
        if self.app.busy or self.registration is None or (overwrite and not self.version_path):
            return
        self.overwrite_path = self.version_path if overwrite else None
        if not self.registration.save_embedded():
            self.overwrite_path = None

    def update_versions(self):
        for child in self.version_slot.winfo_children():
            child.destroy()
        if not self.current:
            self.new_version.state(["disabled"])
            self.replace_version.state(["disabled"])
            return
        item = self.owner.current
        versions = self.owner.versions(self.key, self.current)
        self.version_path = self.version_path if any(row["path"] == self.version_path for row in versions) else None
        choices = {"当前草稿": None}
        labels = item.get("version_names", {})
        for index, row in enumerate(versions, 1):
            path = row["path"]
            title = labels.get(path)
            choices[f"调整方案 {index}" + (f" · {title}" if title else "")] = path
        self.version_choice = tk.StringVar(master=self.version_slot, value=next(
            (name for name, path in choices.items() if path == self.version_path), "当前草稿"))
        def load():
            if self.app.busy:
                return
            path = choices[self.version_choice.get()]
            item.setdefault("active_versions", {})[self.current] = path
            parameters = item.get("version_parameters", {}).get(path)
            draft = item["drafts"][self.current]
            if self.registration.editor is not None:
                self.registration.editor.window.destroy()
                self.registration.editor = None
            draft.get("view", {}).pop("draft", None)
            if parameters is not None:
                draft["geometry"] = deepcopy(parameters)
            else:
                draft.pop("geometry", None)
            self.open_photo(self.current, path, force=True)
        ttk.Label(self.version_slot, text="当前方案").pack(side="left")
        Choice(self.version_slot, self.version_choice, tuple(choices), load, width=13).pack(side="left")
        self.registration.latest_output = Path(self.version_path) if self.version_path else None
        self.saving(False)

    def remove_current(self):
        if self.current and not self.app.busy:
            self.owner.remove_pairs(self.selected_photos())
            self.marked.clear()
            self.build_strip(self.current)

    def rate(self, score):
        if self.current and not self.app.busy:
            self.app.save_ratings([self.current], score)
            self.update_status()

    def update_status(self):
        self.update_versions()
        if not self.current:
            self.metadata.set("")
            return
        group = self.owner.groups.get(self.current)
        index = self.names.index(self.current) + 1
        editor = self.registration.editor if self.registration else None
        exposure = getattr(editor, "exposure", "")
        self.metadata.set(f"{index}/{len(self.names)}   {Path(self.current).name[:22]}" + (f"   {exposure}" if exposure else ""))
        if self.strip:
            self.strip.draw_strip()
