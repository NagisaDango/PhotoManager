import argparse
import hashlib
import json
import os
from photomanager.ui.drawn_controls import RoundedEntry
from shutil import copyfileobj
from datetime import datetime
from pathlib import Path
from queue import Empty, Queue
import sqlite3
import threading
import tkinter as tk
from tkinter import filedialog, messagebox, ttk

import cv2
from PIL import Image, ImageOps, ImageTk
from photomanager.ui.controls import Choice, RoundedAction
from photomanager.ui.dpi import layout_units
from photomanager.ui.component_styles import canvas_colors
from photomanager.vision.photo_decode import open_photo

from .alignment_editor import AlignmentEditor
from .adjustments import centered_base
from .engine import (
    editable_alignment, fit_registration, load_image, read_config,
    run, validate_points,
)
from .geometry import MINIMUMS, fit_selected_points
from .point_editor import PointEditor


MODES = {
    "相似＋透视": "similarity_perspective",
    "相似": "similarity",
    "透视": "homography",
}
CONFIG = Path(__file__).with_name("default.json")


class RegistrationWindow:
    def __init__(self, root, reference, photo, destination, on_reference, on_busy, on_result, *, point_dir=None, inline=False, points_inline=False, editor_parent=None, state=None, saved_output=None, preview_cache=None, dock_preferences=None, fixed_reference=False, on_draft=None, embedded=False, toolbar=None):
        self.root = root
        self.dock_preferences = dock_preferences
        self.on_draft = on_draft
        self.fixed_reference = fixed_reference
        self.embedded = embedded
        self.toolbar = toolbar
        self.editor = None
        self.inline = inline
        self.points_inline = points_inline
        self.editor_parent = editor_parent if editor_parent is not None else root
        self.state = {} if state is None else state
        self.point_dir = Path(point_dir) if point_dir is not None else Path(destination) / "point_sets"
        self.on_busy, self.on_result = on_busy, on_result
        self.reference = tk.StringVar(value=reference)
        self.photo = tk.StringVar(value=photo)
        self.destination = Path(destination)
        self.mode = tk.StringVar(value=self.state.get("mode", next(iter(MODES))))
        self.resolution = tk.StringVar(value=self.state.get("resolution", "实际裁切分辨率"))
        for key, variable in (("mode", self.mode), ("resolution", self.resolution)):
            def preference(*_, key=key, variable=variable):
                self.state[key] = variable.get()
                if self.on_draft:
                    self.on_draft()
            variable.trace_add("write", preference)
        self.status = tk.StringVar(value="" if embedded else "选好两张图片后，可标记对应点或直接调整。")
        self.events = Queue()
        self.latest_output = saved_output if saved_output and saved_output.is_file() else None
        self.point_paths = None
        
        self.pairs = []
        self.adjustment_key, self.adjustments = self.state.get("applied", (None, None))

        self.form = form = ttk.Frame(root, padding=layout_units(12))
        if preview_cache is None:
            form.pack(fill="both", expand=True)
        else:
            form.pack(side="right", fill="y")
        form.columnconfigure(1, weight=1)
        if self.fixed_reference:
            ttk.Label(form, text="动漫截图 · 固定参考").grid(row=0, column=0, columnspan=2, sticky="w")
        else:
            self._path_row(form, 0, "动漫截图", self.reference)
        ttk.Label(form, text="实拍照片").grid(row=1, column=0, sticky="w", pady=layout_units(5))
        ttk.Label(form, text=Path(photo).name).grid(row=1, column=1, sticky="w", padx=layout_units(10), pady=layout_units(5))

        ttk.Label(form, text="变换方式").grid(row=3, column=0, sticky="w", pady=layout_units((10, 5)))
        Choice(form, self.mode, tuple(MODES), width=18).grid(
            row=3, column=1, sticky="w", padx=layout_units(10), pady=layout_units((10, 5)))

        ttk.Label(form, text="输出分辨率").grid(row=4, column=0, sticky="w", pady=layout_units((6, 5)))
        Choice(form, self.resolution, ("原片分辨率", "实际裁切分辨率"), width=18).grid(
            row=4, column=1, sticky="w", padx=layout_units(10), pady=layout_units((6, 5)))
        controls = ttk.Frame(form)
        controls.grid(row=5, column=0, columnspan=3, sticky="w", pady=layout_units((20, 0)))
        self.edit = RoundedAction(controls, text="手动选点", command=self._edit_points)
        self.edit.pack(side="left")
        self.preview = RoundedAction(controls, text="几何调整" if self.fixed_reference else "预览与调整",
                                     command=self._preview, style="Primary.TButton")
        self.preview.pack(side="left", padx=layout_units((8, 0)))
        result_state = "normal" if self.latest_output else "disabled"
        self.save_copy = RoundedAction(controls, text="另存为…", command=self._save_copy, state=result_state)
        self.save_copy.pack(side="left", padx=layout_units((8, 0)))
        self.open_result = RoundedAction(
            controls, text="打开结果文件夹", command=self._open_result, state=result_state,
        )
        self.open_result.pack(side="left", padx=layout_units((8, 0)))

        ttk.Label(form, textvariable=self.status, wraplength=layout_units(560), justify="left").grid(
            row=6, column=0, columnspan=3, sticky="w", pady=layout_units((16, 0)),
        )
        def load_reference(*_):
            paths = tuple(Path(field.get()).resolve() for field in (self.reference, self.photo))
            if self.reference.get() and all(path.is_file() for path in paths):
                pairs = self._current_pairs(paths)
                self.status.set(f"已自动加载 {len(pairs)} 对点" if pairs else "可以手动选点或直接调整。")
            else:
                self.status.set("请选择动漫截图。")

        if embedded:
            form.pack_forget()
        elif preview_cache is not None:
            self.build_previews(root, preview_cache)
        self.reference.trace_add("write", lambda *_: on_reference(self.reference.get()))
        if not embedded:
            self.reference.trace_add("write", load_reference)
            load_reference()

    def build_previews(self, root, cache):
        from photomanager.ui.studio import watch_preview

        holder = ttk.Frame(root)
        holder.pack(side="left", fill="both", expand=True, padx=layout_units((0, 8)))
        panes = []
        for title, variable in (("动漫截图", self.reference), ("实拍照片", self.photo)):
            row = len(panes)
            holder.rowconfigure(row, weight=1, uniform="previews")
            box = ttk.Frame(holder, padding=layout_units((0, 0, 0, 4)))
            box.grid(row=row, column=0, sticky="nsew")
            ttk.Label(box, text=title, style="Section.TLabel").pack(anchor="w")
            preview = tk.Canvas(box, borderwidth=0, highlightthickness=0)
            preview.image_item = preview.create_image(0, 0)
            preview.status_item = preview.create_text(0, 0)

            def update_theme(event=None, preview=preview):
                background, foreground = canvas_colors(preview)
                preview.configure(background=background)
                preview.itemconfigure(preview.status_item, fill=foreground)

            update_theme()
            preview.bind("<<ThemeChanged>>", update_theme, add=True)
            preview.place(x=0, rely=.13, relwidth=1, relheight=.86)
            panes.append((box, preview))

            def load(*_, variable=variable, preview=preview):
                value = variable.get()
                preview.itemconfigure(preview.image_item, image="")
                preview.itemconfigure(preview.status_item, text="正在加载预览…" if value else "请选择动漫截图")
                preview.source = preview.image = preview.paint_size = None
                if not value:
                    return
                path = Path(value)

                def decode():
                    with open_photo(path, preview=True) as source:
                        image = ImageOps.exif_transpose(source)
                        image.thumbnail((1000, 720), Image.Resampling.LANCZOS)
                        return image.convert("RGB")

                def ready(result):
                    try:
                        preview.source = result.result()
                    except (OSError, ValueError, RuntimeError, ImportError):
                        preview.itemconfigure(preview.status_item, text="无法显示这张照片的预览")
                        return
                    paint(preview)

                future = cache.request("candidate", (path,), decode, variant="registration-preview")
                watch_preview(preview, future, ready, lambda: variable.get() == value)

            def paint(preview):
                size = max(1, preview.winfo_width()), max(1, preview.winfo_height())
                for item in (preview.image_item, preview.status_item):
                    preview.coords(item, size[0] / 2, size[1] / 2)
                if getattr(preview, "source", None) is None:
                    return
                if size == preview.paint_size:
                    return
                image = preview.source.copy()
                image.thumbnail(size, Image.Resampling.LANCZOS)
                photo = ImageTk.PhotoImage(image, master=preview)
                preview.itemconfigure(preview.image_item, image=photo)
                preview.itemconfigure(preview.status_item, text="")
                preview.image = photo
                preview.paint_size = size

            preview.bind("<Configure>", lambda _, preview=preview: paint(preview))
            variable.trace_add("write", load)
            load()
        holder.columnconfigure(0, weight=1)

    def _path_row(self, parent, row, title, value):
        def browse():
            path = filedialog.askopenfilename(
                parent=self.root, title=f"选择{title}",
                filetypes=[("图片", "*.jpg *.jpeg *.png *.webp *.tif *.tiff *.bmp *.mpo"), ("所有文件", "*.*")],
            )
            if path:
                value.set(path)

        ttk.Label(parent, text=title).grid(row=row, column=0, sticky="w", pady=layout_units(5))
        RoundedEntry(parent, textvariable=value, state="readonly").grid(row=row, column=1, sticky="ew", padx=layout_units(10), pady=layout_units(5))
        if value is not self.photo:
            RoundedAction(parent, text="浏览…", command=browse).grid(row=row, column=2)
        if value is self.reference:
            RoundedAction(parent, text="清除", command=lambda: value.set("")).grid(row=row, column=3, padx=layout_units((6, 0)))

    def _image_paths(self):
        paths = [self.reference.get().strip(), self.photo.get().strip()]
        if not all(text and Path(text).is_file() for text in paths):
            messagebox.showerror("缺少图片", "请选择有效的动漫截图和实拍照片。", parent=self.root)
            return None
        return tuple(Path(text).resolve() for text in paths)

    def _edit_points(self):
        paths = self._image_paths()
        if paths is None:
            return
        try:
            (reference, reference_info), (photo, photo_info) = (load_image(path) for path in paths)
        except (OSError, ValueError) as error:
            messagebox.showerror("无法读取图片", str(error), parent=self.root)
            return
        mode = MODES[self.mode.get()]
        minimum = MINIMUMS.get(mode, 4)

        def valid(draft_pairs):
            points = validate_points(draft_pairs, reference.size, photo.size)
            accepted = [p for p in points if p["status"] == "accepted" and p["role"] == "fit"]
            try:
                return fit_selected_points(mode, accepted, photo.size, reference.size) is not None
            except (ValueError, cv2.error):
                return False

        pairs = self._current_pairs(paths)
        editor = PointEditor(self.editor_parent, reference, photo, pairs, minimum,
                             inline=self.points_inline, validate=valid)
        if self.points_inline:
            editor.window.place(x=0, y=0, relwidth=1, relheight=1)
            editor.window.lift()
        self.root.wait_window(editor.window)
        if editor.result is None or not self.root.winfo_exists():
            return
        try:
            self.pairs = validate_points(editor.result, reference.size, photo.size)
            self.point_dir.mkdir(parents=True, exist_ok=True)
            target = self._point_file(paths)
            pending = target.with_suffix(".tmp")
            pending.write_text(json.dumps(dict(reference=reference_info, candidate=photo_info,
                                               points=self.pairs), ensure_ascii=False), encoding="utf-8")
            pending.replace(target)
        except (OSError, ValueError) as error:
            messagebox.showerror("点文件保存失败", str(error), parent=self.root)
            return
        self.point_paths = paths
        self.status.set(f"已自动保存 {len(self.pairs)} 对点")
        self.root.after_idle(self._preview)

    def _point_directory(self):
        return self.point_dir

    def _point_file(self, paths):
        identity = []
        for path in paths:
            stat = path.stat()
            identity.append((stat.st_dev, stat.st_ino or str(path), stat.st_size, stat.st_mtime_ns))
        digest = hashlib.sha256(repr(identity).encode()).hexdigest()
        return self.point_dir / (digest + ".json")

    def _current_pairs(self, paths):
        if paths == self.point_paths:
            return self.pairs
        self.point_paths, self.pairs = paths, []
        try:
            data = json.loads(self._point_file(paths).read_text(encoding="utf-8"))
            self.pairs = data["points"]
        except (OSError, KeyError, ValueError):
            # The previous release saved versioned point files inside each group's output directory.
            legacy = self.destination / "point_sets"
            for path in sorted(legacy.glob("*__manual-*.json"), key=lambda item: item.name, reverse=True):
                try:
                    data = json.loads(path.read_text(encoding="utf-8"))
                    old = tuple(Path(data[key]["path"]).resolve() for key in ("reference", "candidate"))
                    if old == paths:
                        self.pairs = data["points"]
                        break
                except (OSError, KeyError, TypeError, ValueError):
                    continue
        return self.pairs

    def _adjustment_context(self, paths, mode):
        pairs = tuple(
            (tuple(p["reference_xy"]), tuple(p["candidate_xy"]))
            for p in self._current_pairs(paths)
        )
        return paths, mode, pairs

    def _preview(self):
        paths = self._image_paths()
        if paths is None:
            return
        label = self.mode.get()
        mode = MODES[label]
        context = self._adjustment_context(paths, mode)
        try:
            reference, photo = (load_image(path)[0] for path in paths)
            points = validate_points(self._current_pairs(paths), reference.size, photo.size)
            config = read_config(CONFIG)
            original = centered_base(photo.size, reference.size)
            fit = fit_registration(mode, points, photo.size, reference.size, config)
            accepted = [p for p in points if p["status"] == "accepted" and p["role"] == "fit"]
            inner_ids = set(fit["inliers"])
            inner = [p for p in accepted if p["id"] in inner_ids]
            note = f"{len(accepted)} 组对应点 · {len(inner)} 组拟合内点"
            variants = {}
            if fit["status"] != "failed":
                variants["使用拟合内点"] = fit_selected_points(mode, inner, photo.size, reference.size) or fit
            full = fit_selected_points(mode, accepted, photo.size, reference.size)
            if full is not None:
                variants["使用全部对应点"] = full
            else:
                note += " · 全点拟合不可用"
            if not variants:
                variants["居中起点"] = fit

            initial = (self.state.get("geometry", {}) if self.fixed_reference else
                       self.adjustments if self.adjustment_key == context else {})
            temporary = self.state.get("temporary_geometry", {}).get(mode) if self.embedded else None
            saved = temporary if temporary is not None else initial.get(mode)
            preferred = saved.get("fit_source") if saved else None
            if preferred in variants:
                variants = {preferred: variants[preferred], **variants}

            bases = {source: (original, note) for source in variants}
            fitted_values = {}
            for source, fit_result in variants.items():
                values, shape = editable_alignment(fit_result, photo.size, reference.size)
                fitted_values[source] = {"values": values, "shape": shape.tolist()}
            initial_by_label = {next(iter(variants)): saved} if saved else {}
            view = (self.state.setdefault("view", {}) if self.fixed_reference else
                    self.state.setdefault("views", {}).setdefault(context, {}))
            if temporary is not None:
                view.pop("draft", None)
                view["base"] = next(iter(variants))
            elif self.embedded and view.get("draft") and not any(key in bases for key in view["draft"]):
                # A fit option can disappear after the correspondence points change.
                previous = next(iter(view["draft"].values()))
                view["draft"] = {next(iter(variants)): previous}
            editor = AlignmentEditor(self.editor_parent, reference, photo, bases, fitted_values, initial_by_label,
                                     inline=self.inline, view=view, dock_preferences=self.dock_preferences,
                                     fixed_dock=self.fixed_reference, embedded=self.embedded, toolbar=self.toolbar)
            if self.embedded:
                from photomanager.vision.metadata import shooting_details
                editor.photo_caption = paths[1].name
                try:
                    details, _ = shooting_details(photo)
                except (OSError, ValueError, TypeError, ZeroDivisionError):
                    details = []
                editor.exposure = next((line for line in details if "ISO" in line or "f/" in line), "")
            if self.inline:
                editor.window.place(x=0, y=0, relwidth=1, relheight=1)
                editor.window.lift()
        except (OSError, KeyError, TypeError, ValueError, RuntimeError, cv2.error) as error:
            messagebox.showerror("无法打开调整预览", str(error), parent=self.root)
            return
        if self.embedded:
            old, self.editor = self.editor, editor
            if old is not None:
                old.window.destroy()
            self.editor_context = context
            return
        self.root.wait_window(editor.window)
        if not self.root.winfo_exists():
            if self.on_draft:
                self.on_draft()
            return
        if editor.result is not None:
            self.adjustment_key = context
            selected = editor.active_mode
            self.adjustments = {mode: {**editor.result[selected], "fit_source": selected}}
            if self.fixed_reference:
                self.state["geometry"] = self.adjustments
                self.on_draft()
            else:
                self.state["applied"] = (self.adjustment_key, self.adjustments)
            self._start()
        elif self.on_draft:
            stored = view.get("draft", {}).get(editor.active_mode)
            if stored:
                self.state["geometry"] = {mode: {**stored, "fit_source": editor.active_mode}}
            self.on_draft()

    def _start(self):
        paths = self._image_paths()
        if paths is None:
            return
        mode = MODES[self.mode.get()]
        points = self._current_pairs(paths)
        adjustments = (
            self.adjustments if self.adjustment_key == self._adjustment_context(paths, mode) else None
        )
        if adjustments is None and len(points) < MINIMUMS.get(mode, 4):
            self._edit_points()
            return
        output = self.destination / datetime.now().strftime("%Y%m%d_%H%M%S_%f")
        args = argparse.Namespace(
            reference=paths[0], photo=paths[1],
            mode=mode, config=CONFIG,
            output=output, export_scale=1, points=None, holdout=None,
            manual_points=points.copy(), absolute_adjustments=adjustments,
            crop_to_guide=self.embedded,
            native_crop=self.embedded or self.resolution.get() == "实际裁切分辨率", save_reference=True,
        )
        self.on_busy(True)
        self.export_context = (args.photo, args.reference, args.output / mode / "warped.png")
        self.edit.configure(state="disabled")
        self.preview.configure(state="disabled")
        self.open_result.configure(state="disabled")
        self.save_copy.configure(state="disabled")
        resolution = "实际裁切分辨率" if self.embedded else self.resolution.get()
        self.status.set(f"正在保存 · {resolution}")
        threading.Thread(target=self._worker, args=(args,), daemon=True).start()
        self.root.after(100, self._poll)

    def _worker(self, args):
        try:
            status = run(args)
        except Exception as error:
            self.events.put((args.output, f"配准失败。{error}", False))
        else:
            text = "已保存调整配对，可在对比图中使用。" if status == 0 else "未得到可用的变换，可在报告中查看原因。"
            self.events.put((args.output, text, status == 0))

    def _poll(self):
        try:
            output, text, success = self.events.get_nowait()
        except Empty:
            self.root.after(100, self._poll)
            return
        self.on_busy(False)
        if success:
            self.latest_output = self.export_context[2]
            try:
                self.on_result(*self.export_context)
            except (OSError, sqlite3.Error) as error:
                text = f"调整图片已保存，但无法登记配对。{error}"
        self.edit.configure(state="normal")
        self.preview.configure(state="normal")
        if self.latest_output:
            self.save_copy.configure(state="normal")
            self.open_result.configure(state="normal")
        if output.is_dir():
            text += f"\n{output.resolve()}"
        self.status.set(text)

    def _save_copy(self):
        if not self.latest_output:
            return
        name = filedialog.asksaveasfilename(
            parent=self.root, title="另存调整后的实拍", defaultextension=".png",
            initialfile=f"{Path(self.photo.get()).stem}-调整版.png", filetypes=[("PNG", "*.png")],
        )
        if not name:
            return
        target = Path(name)
        if target.suffix.lower() != ".png":
            messagebox.showerror("无法另存", "请选择 .png 文件。", parent=self.root)
            return
        created = False
        try:
            with self.latest_output.open("rb") as source, target.open("xb") as copy:
                created = True
                copyfileobj(source, copy)
        except FileExistsError:
            messagebox.showerror("无法另存", "这个文件已存在，请换一个文件名。", parent=self.root)
        except OSError as error:
            if created:
                target.unlink(missing_ok=True)
            messagebox.showerror("无法另存", str(error), parent=self.root)
        else:
            self.status.set(f"已另存调整版 · {target}")

    def _open_result(self):
        if self.latest_output is not None:
            try:
                os.startfile(self.latest_output.resolve().parent)
            except OSError as error:
                messagebox.showerror("无法打开结果", str(error), parent=self.root)

