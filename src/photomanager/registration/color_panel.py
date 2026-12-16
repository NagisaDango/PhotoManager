"""Controls and background analysis for one alignment editor."""

import hashlib
import json
import tkinter as tk
from concurrent.futures import ThreadPoolExecutor
from tkinter import messagebox, ttk

import cv2
import numpy as np

from photomanager.ui.controls import RoundedAction
from photomanager.ui.dpi import layout_units
from photomanager.ui.drawn_controls import CanvasScale, RoundedEntry

from .color_match import analyze
from .grid_warp import preview_grid

_WORKER = ThreadPoolExecutor(max_workers=1, thread_name_prefix="color-match")


def _aligned_samples(reference, photo, ref_alpha, photo_alpha, size, reference_map, photo_map, grid):
    reference_rgb = cv2.warpPerspective(reference, reference_map, size)
    reference_mask = cv2.warpPerspective(ref_alpha, reference_map, size)
    if grid is None:
        rgb = cv2.warpPerspective(photo, photo_map, size)
        mask = cv2.warpPerspective(photo_alpha, photo_map, size)
    else:
        rect = (-.5, -.5, size[0] - .5, size[1] - .5)
        rgb = preview_grid(photo, photo_map, size, rect, grid, draft=False, border=(0, 0, 0))
        mask = preview_grid(photo_alpha, photo_map, size, rect, grid, draft=False, border=0)
    return analyze(reference_rgb, rgb, reference_mask == 255, mask == 255)


class ColorPanel(ttk.Frame):
    def __init__(self, parent, editor, settings):
        super().__init__(parent, padding=layout_units(6))
        self.editor = editor
        self.settings = dict(settings) if settings else None
        self.job = self.poll = None
        self.protect = tk.BooleanVar(self, value=True if not settings else settings["protect"])
        self.actions = ttk.Frame(self)
        self.actions.pack(fill="x")
        self.match = RoundedAction(self.actions, text="自动匹配色彩", style="Primary.TButton", command=self.compute)
        self.match.pack(side="left")
        self.match_caption = "自动匹配色彩"
        ttk.Checkbutton(self.actions, text="自然度保护", variable=self.protect,
                        command=self.changed).pack(side="left", padx=layout_units(8))
        self.reset = RoundedAction(self.actions, text="恢复原色", command=self.reset_color)
        self.reset.pack(side="right")
        fields = ttk.Frame(self)
        fields.pack(fill="x")
        self.fields = fields
        self.rows = []
        self.controls = {}
        for key, title in (("color_strength", "色彩强度"), ("light_strength", "明暗强度")):
            row = ttk.Frame(fields, padding=layout_units((0, 6, 8, 0)))
            self.rows.append(row)
            ttk.Label(row, text=title).pack(side="left", padx=layout_units((0, 6)))
            value = tk.StringVar(self)
            slider = tk.DoubleVar(self)
            scale = CanvasScale(row, variable=slider, from_=0, to=100,
                                command=lambda n, key=key: self.slide(key, n))
            scale.pack(side="left", fill="x", expand=True)
            def begin(event, scale=scale):
                if not scale.instate(["disabled"]):
                    editor._start_history()
                return scale.drag(event)

            def end(event, scale=scale):
                editor._finish_history()
                return scale.release(event)

            scale.bind("<ButtonPress-1>", begin)
            scale.bind("<ButtonRelease-1>", end)
            entry = RoundedEntry(row, textvariable=value, width=5)
            entry.pack(side="right", padx=layout_units((6, 0)))
            for event in ("<FocusOut>", "<Return>"):
                entry.bind(event, lambda _, key=key: self.commit(key))
            self.controls[key] = value, slider, scale, entry
        self.sync()
        self.bind("<Destroy>", self.destroyed, add=True)

    def reflow(self, narrow):
        for index, row in enumerate(self.rows):
            row.grid(row=index if narrow else 0, column=0 if narrow else index, sticky="ew")
        self.fields.columnconfigure(0, weight=1)
        self.fields.columnconfigure(1, weight=0 if narrow else 1)

    def sync(self):
        self.protect.set(self.settings["protect"] if self.settings else self.protect.get())
        for key, (value, slider, scale, entry) in self.controls.items():
            number = self.settings[key] if self.settings else 0
            value.set(f"{number}%")
            slider.set(number)
            scale.state(["!disabled" if self.settings else "disabled"])
            entry.state(["!disabled" if self.settings else "disabled"])
        self.reset.state(["!disabled" if self.settings else "disabled"])

    def changed(self):
        if self.settings:
            self.editor._record_history(self.editor._snapshot(), tab=1)
            self.settings["protect"] = self.protect.get()
            self.editor._schedule()

    def slide(self, key, number):
        if self.settings:
            number = min(100, max(0, round(float(number))))
            if self.settings[key] != number:
                self.editor.show_final_for_edit()
            self.settings[key] = number
            self.controls[key][0].set(f"{number}%")
            self.editor._schedule()

    def commit(self, key):
        if not self.settings:
            return
        try:
            number = int(self.controls[key][0].get().strip().removesuffix("%"))
        except ValueError:
            self.sync()
            return
        if min(100, max(0, number)) != self.settings[key]:
            self.editor._record_history(self.editor._snapshot(), tab=1)
        self.slide(key, number)
        self.sync()

    def reset_color(self):
        if self.settings:
            self.editor._record_history(self.editor._snapshot(), tab=1)
            self.settings.update(color_strength=0, light_strength=0)
            self.sync()
            self.editor._schedule()

    def geometry_key(self):
        # Mode labels can change while the underlying transform stays the same.
        _, values, shape, grid, enabled, *_ = self.editor._snapshot()
        payload = json.dumps((values, shape, grid if enabled else None), sort_keys=True)
        return hashlib.sha256(payload.encode()).hexdigest()

    def refresh_geometry_status(self):
        if self.job is not None:
            return
        previous = self.settings.get("geometry_id") if self.settings else None
        caption = "重新匹配色彩" if previous and previous != self.geometry_key() else "自动匹配色彩"
        if self.match_caption != caption:
            self.match_caption = caption
            self.match.configure(text=caption)

    def compute(self):
        if self.job is not None:
            return
        editor = self.editor
        self.geometry = self.geometry_key()
        size, reference, photo, grid = editor._color_geometry()
        self.job = _WORKER.submit(_aligned_samples, editor.reference, editor.photo,
                                  editor.reference_mask, editor.photo_mask, size, reference, photo, grid)
        self.match.configure(text="正在匹配…")
        self.match.state(["disabled"])
        self.poll = self.after(25, self.check_result)

    def check_result(self):
        self.poll = None
        if not self.job.done():
            self.poll = self.after(25, self.check_result)
            return
        task, self.job = self.job, None
        self.match.configure(text=self.match_caption)
        self.match.state(["!disabled"])
        if self.geometry != self.geometry_key():
            self.refresh_geometry_status()
            return
        try:
            mapping = task.result()
        except (ValueError, cv2.error, np.linalg.LinAlgError) as error:
            messagebox.showwarning("色彩匹配失败", str(error), parent=self)
            return
        self.editor._record_history(self.editor._snapshot(), tab=1)
        previous = self.settings or {"color_strength": 65, "light_strength": 40}
        self.settings = dict(mapping, geometry_id=self.geometry, color_strength=previous["color_strength"],
                             light_strength=previous["light_strength"], protect=self.protect.get())
        self.sync()
        self.editor._set_before(False)
        self.editor._schedule()

    def destroyed(self, event):
        if event.widget is self:
            if self.poll is not None:
                self.after_cancel(self.poll)
            if self.job is not None:
                self.job.cancel()
