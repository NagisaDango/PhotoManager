"""Photo selection, pairing and version controls for one reference screenshot."""
from copy import deepcopy
from pathlib import Path
from sqlite3 import Error as DatabaseError
from uuid import uuid4
import json
import tkinter as tk
from tkinter import messagebox, simpledialog, ttk

from .controls import Choice, RoundedAction
from .deletion_mode import DeletionMode
from .dpi import layout_pixels, layout_units
from .drawn_controls import CanvasScale
from .pilgrimage import action
from .studio import PhotoStrip


class MatchingWorkspace:
    def __init__(self, owner, name):
        self.owner, self.app, self.store = owner, owner.app, owner.store
        self.frame = ttk.Frame(owner.page)
        self.frame.pack(fill="both", expand=True)
        self.key = owner.selected
        self.current = None
        self.marked = set()
        top = ttk.Frame(self.frame)
        top.pack(fill="x")
        action(top, "‹  返回巡礼", owner.close_workspace, style="Ghost.TButton")
        ttk.Separator(top, orient="vertical", style="Design.TSeparator").pack(
            side="left", fill="y", padx=layout_units(5), pady=layout_units(8)
        )
        shown = owner.shown
        position = shown.index(self.key) if self.key in shown else -1
        self.screenshot_arrow(top, -1, position > 0)
        caption = f"{position + 1} / {len(shown)}" if position >= 0 else ""
        ttk.Label(top, text=caption, style="Muted.TLabel").pack(side="left", padx=layout_units(4))
        self.screenshot_arrow(top, 1, 0 <= position < len(shown) - 1)
        ttk.Separator(top, orient="vertical", style="Design.TSeparator").pack(
            side="left", fill="y", padx=layout_units(5), pady=layout_units(8)
        )
        self.editor_toolbar = ttk.Frame(top)
        self.editor_toolbar.pack(side="left", fill="x", expand=True)
        ttk.Separator(self.frame, style="Design.TSeparator").pack(fill="x")
        self.metadata = tk.StringVar(master=self.frame)
        self.feedback = tk.StringVar(master=self.frame)
        bottom = self.bottom = ttk.Frame(self.frame)
        bottom.pack(side="bottom", fill="x")
        ttk.Label(bottom, textvariable=self.metadata).pack(side="left")
        self.new_version = action(bottom, "另存为", lambda: self.save_version(False),
                                  side="right", style="Primary.TButton")
        self.replace_version = action(bottom, "保存", lambda: self.save_version(True), side="right")
        self.version_slot = ttk.Frame(bottom)
        self.version_slot.pack(side="right")
        ttk.Label(bottom, textvariable=self.feedback, style="Muted.TLabel").pack(side="left", padx=layout_units(6))
        bar = self.strip_tools = ttk.Frame(self.frame)
        bar.pack(side="bottom", fill="x")
        self.strip_area = ttk.Frame(self.frame)
        self.strip_area.pack(side="bottom", fill="x", before=bar)
        self.sort = tk.StringVar(master=self.frame, value=owner.view.get("workspace_sort", "相似度 ↓"))
        self.strip_count = ttk.Label(bar, style="Section.TLabel")
        self.strip_count.pack(side="left", padx=layout_units(6))
        Choice(bar, self.sort, ("相似度 ↓", "分组", "拍摄时间 ↓", "拍摄时间 ↑"), self.sort_strip,
               width=11).pack(side="left")
        self.deletion = DeletionMode(bar, "删除配对", self.update_removal_controls,
                                     allowed=lambda: not self.app.busy)
        self.deletion.button.pack(side="left", padx=layout_units(3))
        self.thumbnail_scale = tk.DoubleVar(master=bar, value=owner.view.get("workspace_thumbnail_scale", 1.0))
        ttk.Label(bar, text="缩略图大小", style="Muted.TLabel").pack(side="left", padx=layout_units(4))
        CanvasScale(bar, from_=.75, to=1.5, variable=self.thumbnail_scale,
                    length=layout_pixels(bar)(116), command=self.resize_thumbnails).pack(side="left")
        self.editor_holder = ttk.Frame(self.frame)
        self.editor_holder.pack(fill="both", expand=True)
        self.strip = None
        self.registration = None
        root = self.frame.winfo_toplevel()
        self.windows_keys = root.tk.call("tk", "windowingsystem") == "win32"
        binding = root.bind("<KeyPress>", self.step_photo_key, add=True)

        def unbind_keys(event):
            if event.widget is self.frame:
                root.unbind("<KeyPress>", binding)

        self.frame.bind("<Destroy>", unbind_keys, add=True)
        self.build_strip(name or owner.current.get("last_photo"))
        self.frame.focus_set()

    def screenshot_arrow(self, parent, direction, enabled):
        from .pilgrimage_cards import Tooltip
        button = RoundedAction(parent, text="", width=1, min_width=26, height=30,
                               style="Ghost.TButton", command=lambda: self.step_screenshot(direction))
        button.pack(side="left")
        button.state(["!disabled" if enabled else "disabled"])
        shape = button.create_line(0, 0, 0, 0, 0, 0, joinstyle="round", capstyle="round")

        def draw(_=None):
            pixels = layout_pixels(button)
            x, y = button.winfo_width() / 2, button.winfo_height() / 2
            dx, dy = pixels(2), pixels(4)
            button.coords(shape, x - direction * dx, y - dy,
                          x + direction * dx, y, x - direction * dx, y + dy)
            palette = button._root().component_styles.palette
            button.itemconfigure(shape, width=pixels(1), fill=palette["TextPrimary" if enabled else "TextDisabled"])

        for event in ("<Configure>", "<<ThemeChanged>>", "<<LayoutDpiChanged>>"):
            button.bind(event, draw, add=True)
        tip = Tooltip(button)
        button.bind("<Enter>", lambda _: tip.set("上一张截图" if direction < 0 else "下一张截图"), add=True)
        return button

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
        if not names and self.deletion.active:
            self.deletion.set(False)
        self.deletion.button.state(["!disabled" if names else "disabled"])
        self.strip_count.configure(text=f"配对照片（{len(names)}）")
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
                                lambda i: self.open_photo(names[i]), item, "workspace_scroll",
                                on_rating=lambda i, score: self.rate(names[i], score))
        self.strip.thumbnail_scale = self.thumbnail_scale.get()
        self.strip.on_remove = self.remove_photo if self.deletion.active else None
        self.strip.strip.bind("<Control-ButtonRelease-1>", self.mark_photo)
        self.strip.strip.bind("<Shift-ButtonRelease-1>", lambda event: self.mark_photo(event, span=True))
        self.strip.strip.bind("<Button-3>", self.strip_menu)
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

    def resize_thumbnails(self, value):
        scale = round(float(value), 2)
        self.owner.view["workspace_thumbnail_scale"] = scale
        if self.strip is not None:
            self.strip.thumbnail_scale = scale
            self.strip.draw_strip()
            self.strip.reveal(self.strip.index)

    def strip_menu(self, event):
        if self.strip.rate_at(event, clear=True):
            return "break"
        index = int(self.strip.strip.canvasx(event.x) // self.strip.ITEM_WIDTH)
        if 0 <= index < len(self.names):
            name = self.names[index]
            names = self.selected_photos() if name in self.marked else [name]
            self.owner.group_menu(names, event, on_change=self.strip.draw_strip)
        return "break"

    def sort_strip(self):
        self.owner.view["workspace_sort"] = self.sort.get()
        self.store.save()
        self.build_strip(self.current)

    def step_photo_key(self, event):
        # Tk on Windows sets bit 0x0008 for NumLock and bit 0x20000 for Alt.
        modifiers = 0x20005 if self.windows_keys else 0x000D
        if (event.state & modifiers
                or isinstance(event.widget, (tk.Entry, ttk.Entry, tk.Text, ttk.Combobox))):
            return
        delta = {"Left": -1, "KP_Left": -1, "KP_4": -1,
                 "Right": 1, "KP_Right": 1, "KP_6": 1}.get(event.keysym)
        if delta is None and self.windows_keys:
            # Windows virtual keys for arrows and physical numpad digits.
            delta = {0x25: -1, 0x27: 1, 0x64: -1, 0x66: 1}.get(event.keycode)
        if delta is None or not self.frame.winfo_ismapped():
            return
        widget = event.widget
        root = self.frame.winfo_toplevel()
        while widget is not None and widget is not self.frame and widget is not root:
            if isinstance(widget, tk.Toplevel):
                return
            widget = widget.master
        if widget is self.frame or event.widget is root:
            self.step_photo(delta)
            return "break"

    def has_unsaved(self):
        editor = self.registration.editor if self.registration else None
        if editor is None or editor.closed_by_editor or self.current is None:
            return False
        draft = self.owner.current["drafts"][self.current]
        saved = draft.get("saved_signature")
        return saved is not None and self.signature(editor) != saved

    def confirm_save(self, title):
        if not self.has_unsaved():
            return True
        choice = messagebox.askyesnocancel(
            title, "是否保存当前调整？\n\n不保存将丢失未保存的修改。", parent=self.frame,
        )
        if choice is None:
            return False
        if choice:
            return self.save_version(overwrite=bool(self.version_path))
        self.registration.editor.closed_by_editor = True
        draft = self.owner.current["drafts"][self.current]
        draft.pop("temporary_geometry", None)
        draft.get("view", {}).pop("draft", None)
        return True

    def step_photo(self, delta):
        if self.current in self.names and not self.app.busy:
            index = max(0, min(len(self.names) - 1, self.names.index(self.current) + delta))
            if self.names[index] != self.current and self.open_photo(self.names[index]):
                self.strip.index = index
                self.strip.reveal(index)
                self.frame.focus_set()

    def step_screenshot(self, delta):
        if self.app.busy:
            return
        owner = self.owner
        if self.key not in owner.shown:
            return
        index = owner.shown.index(self.key) + delta
        if not 0 <= index < len(owner.shown):
            return
        if owner.close_workspace():
            owner.step(delta)
            owner.open_workspace()

    def open_photo(self, name, version=None, *, force=False):
        if self.app.busy or (name == self.current and self.registration is not None and not force):
            return False
        if name != self.current and not self.confirm_save("切换配对照片"):
            if self.strip is not None and self.current in self.names:
                self.strip.index = self.names.index(self.current)
                self.strip.draw_strip()
            return False
        from photomanager.registration.gui import RegistrationWindow
        if self.registration is not None:
            editor = self.registration.editor
            if editor is not None:
                outgoing = self.registration.state
                outgoing.pop("temporary_geometry", None)
                outgoing.get("view", {}).pop("draft", None)
                editor.closed_by_editor = True
                editor.window.destroy()
                self.store.save()
        self.current = name
        self.feedback.set("")
        for child in self.editor_holder.winfo_children() + self.editor_toolbar.winfo_children():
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
        self.save_result = None
        self.overwrite_path = None
        active = item.setdefault("active_versions", {})
        versions = self.owner.versions(self.key, name)
        paths = {row["path"] for row in versions}
        if name not in active or (active[name] is not None and active[name] not in paths):
            active[name] = versions[-1]["path"] if versions else None
        self.version_path = version or active[name]
        draft.pop("temporary_geometry", None)
        draft.get("view", {}).pop("draft", None)
        parameters = item.get("version_parameters", {}).get(self.version_path)
        if parameters is not None:
            draft["geometry"] = deepcopy(parameters)
        elif not self.version_path:
            draft.pop("geometry", None)

        def result(source, ref, path):
            old = self.overwrite_path
            pair = dict(source=name, reference=str(ref),
                        path=str(path), reference_source=str(ref))
            self.app.adjustment_store.save(self.app.business_root(self.owner.catalog.root), pair, replace_path=old)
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
            if self.registration.editor:
                draft["saved_signature"] = self.signature(self.registration.editor)
            draft.pop("temporary_geometry", None)
            draft.get("view", {}).pop("draft", None)
            self.feedback.set("已保存方案")
            self.dirty = False
            self.store.save()
            self.app.save_linked_business()
            self.update_status()

        self.save_result = result
        host = ttk.Frame(self.editor_holder)
        host.pack(fill="both", expand=True)
        self.registration = RegistrationWindow(
            host, str(reference), str(photo), str(self.store.directory / "Versions" / self.key),
            lambda _: None, self.saving, result,
            point_dir=self.store.directory / "Points", inline=True, points_inline=True,
            editor_parent=host, state=draft, dock_preferences=item.setdefault("docks", {}),
            fixed_reference=True, on_draft=self.store.save, embedded=True, toolbar=self.editor_toolbar,
        )
        self.registration._preview()
        self.dirty = False
        editor = self.registration.editor
        if editor is not None:
            draft["saved_signature"] = self.signature(editor)

            def parameters_changed():
                dirty = self.signature(editor) != draft["saved_signature"]
                if dirty != self.dirty:
                    self.dirty = dirty
                    self.sync_version_caption()
            editor.on_parameters_changed = parameters_changed

        def show_feedback(*_):
            status = self.registration.status.get()
            self.feedback.set(status.splitlines()[0] if status else "")
        self.registration.status.trace_add("write", show_feedback)
        show_feedback()
        self.store.save()
        self.update_status()
        return True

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
            return False
        editor = self.registration.editor
        if editor is None or not editor._save(close=False):
            return False
        from photomanager.registration.characters import atomic, share_masks
        mode = editor.active_mode
        settings = {**deepcopy(editor.result[mode]), "fit_source": mode}
        path = self.store.directory / "Versions" / self.key / (uuid4().hex + ".json")
        self.overwrite_path = self.version_path if overwrite else None
        prior_geometry = self.registration.state.get("geometry")
        try:
            atomic(path, lambda target: target.write_text(
                json.dumps({"settings": settings}, ensure_ascii=False, allow_nan=False), encoding="utf-8"
            ))
            if settings.get("characters"):
                share_masks(settings["characters"])
            self.registration.state["geometry"] = {self.registration.editor_context[1]: settings}
            self.save_result(self.current, self.store.picture(self.key), path)
        except (OSError, ValueError, DatabaseError) as error:
            if prior_geometry is None:
                self.registration.state.pop("geometry", None)
            else:
                self.registration.state["geometry"] = prior_geometry
            messagebox.showerror("保存方案失败", str(error), parent=self.frame)
            return False
        finally:
            self.overwrite_path = None
        return True

    @staticmethod
    def signature(editor):
        snapshot = list(editor._snapshot())
        if snapshot[-1] and not snapshot[-1]["layers"]:
            snapshot[-1] = None
        return json.dumps(snapshot, sort_keys=True, separators=(",", ":"))

    def sync_version_caption(self):
        self.version_labels = {
            title + (" *" if self.dirty and path == self.version_path else ""): path
            for title, path in self.saved_version_labels.items()
        }
        caption = next((text for text, path in self.version_labels.items() if path == self.version_path),
                       "未保存" if self.dirty else "")
        if self.version_menu is not None:
            self.version_menu.options = (*self.version_labels, *self.version_actions)
        self.version_choice.set(caption)

    def switch_version(self, path):
        item = self.owner.current
        draft = item["drafts"][self.current]
        if self.registration.editor is not None:
            self.registration.editor.window.destroy()
            self.registration.editor = None
        draft.pop("temporary_geometry", None)
        draft.get("view", {}).pop("draft", None)
        draft.pop("saved_signature", None)
        parameters = item.get("version_parameters", {}).get(path)
        if parameters is None:
            draft.pop("geometry", None)
        else:
            draft["geometry"] = deepcopy(parameters)
        item.setdefault("active_versions", {})[self.current] = path
        self.open_photo(self.current, path, force=True)

    def delete_current_version(self):
        path = self.version_path
        if not path or not messagebox.askyesno("删除当前方案", "删除此方案和它的未保存修改？", parent=self.frame):
            return
        self.app.adjustment_store.remove(self.app.business_root(self.owner.catalog.root), path)
        adjustments = self.owner.catalog.adjustments
        adjustments[:] = [row for row in adjustments if row["path"] != path]
        item = self.owner.current
        for field in ("version_parameters", "version_names"):
            item.get(field, {}).pop(path, None)
        remaining = self.owner.versions(self.key, self.current)
        self.switch_version(remaining[-1]["path"] if remaining else None)
        self.app.save_linked_business()

    def update_versions(self):
        for child in self.version_slot.winfo_children():
            child.destroy()
        if not self.current:
            self.new_version.state(["disabled"])
            self.replace_version.state(["disabled"])
            return
        item = self.owner.current
        versions = self.owner.versions(self.key, self.current)
        labels = item.get("version_names", {})
        self.saved_version_labels = {
            f"调整方案 {index}" + (f" · {labels[row['path']]}" if labels.get(row["path"]) else ""): row["path"]
            for index, row in enumerate(versions, 1)
        }
        self.version_actions = {
            "✎ 重命名当前方案": self.rename_current_version,
            "× 删除当前方案": self.delete_current_version,
        }
        self.version_choice = tk.StringVar(master=self.version_slot)

        def enabled(option):
            if self.app.busy:
                return False
            return option in self.version_labels or bool(self.version_path)

        def load():
            option = self.version_choice.get()
            self.sync_version_caption()
            if self.app.busy:
                return
            if option in ("✎ 重命名当前方案", "× 删除当前方案"):
                self.version_actions[option]()
                return
            path = self.version_labels[option]
            if self.confirm_save("切换方案"):
                self.switch_version(path)

        ttk.Label(self.version_slot, text="当前方案").pack(side="left")
        self.version_menu = Choice(self.version_slot, self.version_choice, (), load, width=13,
                                   option_enabled=enabled)
        self.version_menu.pack(side="left")
        self.version_menu.state(["!disabled" if self.saved_version_labels else "disabled"])
        self.version_menu.bind("<Button-3>", lambda _: self.rename_current_version(), add=True)
        self.sync_version_caption()
        self.registration.latest_output = Path(self.version_path) if self.version_path else None
        self.saving(False)

    def update_removal_controls(self):
        if self.strip:
            self.strip.on_remove = self.remove_photo if self.deletion.active else None
            self.strip.draw_strip()

    def remove_photo(self, index):
        if self.deletion.active and not self.app.busy and 0 <= index < len(self.names):
            name = self.names[index]
            remaining = [photo for photo in self.names if photo != name]
            preferred = self.current if name != self.current else (
                remaining[min(index, len(remaining) - 1)] if remaining else None)
            if name == self.current and not self.confirm_save("删除配对"):
                return
            if self.owner.remove_pairs([name]):
                self.marked.discard(name)
                self.build_strip(preferred)

    def rate(self, name, score):
        if not self.app.busy and self.app.save_ratings([name], score):
            self.strip.draw_strip()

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
