from photomanager.ui.controls import RoundedAction
from pathlib import Path
import tkinter as tk
from photomanager.ui.popup import PopupWindow
from tkinter import ttk

import cv2
import numpy as np
from PIL import Image, ImageTk

from .adjustments import resize_matrix, translation
from .frame_guide import GUIDE_BLUE, GUIDE_RED
from photomanager.ui.theme import MINT_ACCENT, RATING
from photomanager.ui.component_styles import canvas_colors
from photomanager.ui.dpi import layout_font, layout_pixels, layout_units, window_size

from .interaction import SpringBack, bounded_pan
from .visuals import PREVIEW_LONG_EDGE, make_thumbnail


class PointPane(tk.Canvas):
    def __init__(self, parent, original, on_pick, *, fit_height):
        background, _ = canvas_colors(parent)
        super().__init__(parent, background=background, highlightthickness=0, cursor="crosshair")
        self.preview_background = tuple(channel // 257 for channel in self.winfo_rgb(background))
        self.bind("<<ThemeChanged>>", self.update_canvas_theme, add=True)
        self.original_size = original.size
        self.thumbnail = np.asarray(make_thumbnail(original))
        self.fit_height = fit_height
        self.on_pick = on_pick
        self.zoom = 1.0
        self.center = None
        self.preview = None
        self.preview_size = (0, 0)
        self.viewport_size = (0, 0)
        self.raster_key = None
        self.image_item = self.create_image(0, 0, anchor="nw")
        self.frame_item = self.create_rectangle(0, 0, 0, 0, outline=GUIDE_BLUE, width=2)
        self.origin = (0, 0)
        self.markers = []
        self.drag = None
        self.pending = None
        self.settle_pending = None
        self.draft = False
        self.spring = SpringBack(self)
        self.bind("<Configure>", lambda _: self._schedule())
        self.bind("<<LayoutDpiChanged>>", lambda _: self._schedule())
        self.bind("<Button-1>", self._pick)
        self.bind("<MouseWheel>", self._zoom)
        self.bind("<Button-3>", self._start_drag)
        self.bind("<B3-Motion>", self._pan)
        self.bind("<ButtonRelease-3>", self._end_drag)
        self.bind("<Destroy>", self._destroy)

    def update_canvas_theme(self, _event):
        background, _ = canvas_colors(self)
        if self.cget("background") != background:
            self.configure(background=background)
            self.preview_background = tuple(channel // 257 for channel in self.winfo_rgb(background))
            self.raster_key = None
            self._schedule()

    def _schedule(self):
        if self.pending is None:
            self.pending = self.after(16, self._render)

    def _interact(self):
        self.draft = True
        self._schedule()
        if self.settle_pending is not None:
            self.after_cancel(self.settle_pending)
        self.settle_pending = self.after(130, self._settle)

    def _settle(self):
        self.settle_pending = None
        self.draft = False
        self._schedule()

    def _render(self):
        self.pending = None
        width, height = self.winfo_width(), self.winfo_height()
        if width < 2 or height < 2:
            return
        viewport = (width, height)
        frame_width = PREVIEW_LONG_EDGE
        frame_height = frame_width * 9 / 16
        factor = min(max(1, width - 8) / frame_width,
                     max(1, height - 8) / self.fit_height) * self.zoom
        size = tuple(max(1, round(length * factor)) for length in self.thumbnail.shape[1::-1])
        if self.center is None or (self.zoom == 1 and viewport != self.viewport_size):
            self.center = (width / 2, height / 2)
        left = round(self.center[0] - size[0] / 2)
        top = round(self.center[1] - size[1] / 2)
        self.origin = (left, top)
        self.preview_size = size
        key = viewport, size, self.origin, self.draft
        if self.raster_key != key:
            matrix = translation(left, top) @ resize_matrix(self.thumbnail.shape[1::-1], size)
            pixels = cv2.warpAffine(
                self.thumbnail, matrix[:2], viewport,
                flags=cv2.INTER_NEAREST if self.draft else cv2.INTER_LINEAR, borderValue=self.preview_background,
            )
            frame = Image.fromarray(pixels)
            if self.preview is None or self.viewport_size != viewport:
                self.preview = ImageTk.PhotoImage(frame, master=self)
                self.itemconfigure(self.image_item, image=self.preview)
            else:
                self.preview.paste(frame)
            self.viewport_size = viewport
            self.raster_key = key
            half_w, half_h = frame_width * factor / 2, frame_height * factor / 2
            cx, cy = self.center
            self.coords(self.frame_item, cx - half_w, cy - half_h, cx + half_w, cy + half_h)
            image_width, image_height = self.thumbnail.shape[1::-1]
            covered = image_width >= frame_width and image_height >= frame_height
            self.itemconfigure(self.frame_item, outline=GUIDE_BLUE if covered else GUIDE_RED)
        self.draw_markers()

    def draw_markers(self):
        self.delete("point_marker")
        left, top = self.origin
        width, height = self.preview_size
        if not width or not height:
            return
        radius = layout_pixels(self)(6)
        labels = []
        for (x, y), number in self.markers:
            px = left + (x + 0.5) * width / self.original_size[0] - 0.5
            py = top + (y + 0.5) * height / self.original_size[1] - 0.5
            if not (-20 <= px <= self.viewport_size[0] + 20 and -20 <= py <= self.viewport_size[1] + 20):
                continue
            color = RATING if number is None else MINT_ACCENT
            bounds = (px - radius, py - radius, px + radius, py + radius)
            self.create_oval(*bounds, outline=self.cget("background"), width=4, tags="point_marker")
            self.create_oval(*bounds, outline=color, width=2, dash=(3, 2) if number is None else (),
                             tags="point_marker")
            if number is not None:
                labels.append((px + radius + 3, py - radius - 2, number, color))
        occupied = set()
        for x, y, number, color in reversed(labels):
            cell = (round(x / (radius * 4)), round(y / (radius * 3)))
            if cell in occupied:
                continue
            occupied.add(cell)
            label = self.create_text(x, y, text=str(number), anchor="sw", fill=color,
                                     font=layout_font(self, "Segoe UI", 10, "bold"), tags="point_marker")
            left, top, right, bottom = self.bbox(label)
            plate = self.create_rectangle(left - 2, top, right + 2, bottom, fill=self.cget("background"),
                                          outline="", tags="point_marker")
            self.tag_lower(plate, label)

    def _pick(self, event):
        self.focus_set()
        left, top = self.origin
        width, height = self.preview_size
        if not (left <= event.x < left + width and top <= event.y < top + height):
            return
        xy = tuple(
            min(length - 1, max(0, (position - start + 0.5) * length / display - 0.5))
            for position, start, display, length in zip(
                (event.x, event.y), self.origin, self.preview_size, self.original_size, strict=True,
            )
        )
        self.on_pick(xy)

    def _zoom(self, event):
        if self.center is None or not event.delta:
            return
        self.spring.cancel()
        zoom = min(8, max(1, self.zoom * (1.25 if event.delta > 0 else 0.8)))
        ratio = zoom / self.zoom
        self.center = (event.x + (self.center[0] - event.x) * ratio,
                       event.y + (self.center[1] - event.y) * ratio)
        self.zoom = zoom
        if zoom == 1:
            self.reset()
        else:
            self.center = self._bound_center(self.center, tuple(n * ratio for n in self.preview_size))
            self._interact()

    def _start_drag(self, event):
        if self.center is not None:
            self.spring.cancel()
            self.drag = (event.x, event.y, self.center)

    def _pan(self, event):
        if self.drag is None:
            return
        x, y, start = self.drag
        center = (start[0] + event.x - x, start[1] + event.y - y)
        self.center = self._bound_center(center, self.preview_size, elastic=True)
        self._interact()

    def _end_drag(self, _):
        if self.drag is not None:
            self.drag = None
            target = self._bound_center(self.center, self.preview_size)
            self.spring.start(self.center, target, self._spring_step)

    def _bound_center(self, center, content, *, elastic=False):
        middle = tuple(n / 2 for n in self.viewport_size)
        delta = tuple(a - b for a, b in zip(center, middle, strict=True))
        offset = bounded_pan(delta, self.viewport_size, content, elastic=elastic)
        return tuple(a + b for a, b in zip(middle, offset, strict=True))

    def _spring_step(self, center):
        self.center = center
        self._interact()

    def _destroy(self, _):
        self.spring.cancel()
        for timer in (self.pending, self.settle_pending):
            if timer is not None:
                self.after_cancel(timer)

    def reset(self):
        self.spring.cancel()
        self.zoom = 1.0
        self.center = None
        self.drag = None
        if self.settle_pending is not None:
            self.after_cancel(self.settle_pending)
        self._settle()


class PointEditor:
    def __init__(self, parent, reference, photo, pairs, minimum, *, inline=False, validate=None):
        self.result = None
        self.pairs = list(pairs)
        self.pending = None
        self.minimum = minimum
        self.validate = validate
        window = self.window = ttk.Frame(parent) if inline else PopupWindow(parent)
        if not inline:
            window.configure(background=ttk.Style(window).lookup("TFrame", "background"))
            window.title("手动选择对应点")
            width, height = window_size(window, 1160, 660)
            window.geometry(f"{width}x{height}")
            window.minsize(*window_size(window, 760, 420))
            window.resizable(True, True)
            window.grab_set()

        top = ttk.Frame(window, padding=layout_units((12, 8, 12, 0)))
        top.pack(fill="x")
        self.count = tk.StringVar(master=window)
        ttk.Label(top, text="手动对应点", style="Section.TLabel").pack(side="left")
        ttk.Label(top, textvariable=self.count, style="Muted.TLabel").pack(side="left", padx=layout_units(12))
        box = ttk.Frame(window, padding=layout_units(12))
        box.pack(fill="both", expand=True)
        box.columnconfigure((0, 1), weight=1, uniform="views")
        box.rowconfigure(1, weight=1)
        ttk.Label(box, text="左侧 · 动漫截图").grid(row=0, column=0, sticky="w", pady=layout_units((0, 6)))
        ttk.Label(box, text="右侧 · 实拍照片").grid(row=0, column=1, sticky="w", pady=layout_units((0, 6)))
        fit_height = max(PREVIEW_LONG_EDGE * 9 / 16,
                         *(round(PREVIEW_LONG_EDGE * image.height / max(image.size))
                           for image in (reference, photo)))
        self.reference = PointPane(box, reference, self._pick_reference, fit_height=fit_height)
        self.photo = PointPane(box, photo, self._pick_photo, fit_height=fit_height)
        self.reference.grid(row=1, column=0, sticky="nsew", padx=layout_units((0, 4)))
        self.photo.grid(row=1, column=1, sticky="nsew", padx=layout_units((4, 0)))
        self.status = tk.StringVar(master=window)
        ttk.Label(box, textvariable=self.status).grid(row=2, column=0, columnspan=2, sticky="w", pady=layout_units(8))
        controls = ttk.Frame(box)
        controls.grid(row=4, column=0, columnspan=2, sticky="ew")
        RoundedAction(controls, text="撤销上一点", command=self._undo).pack(side="left")
        RoundedAction(controls, text="清空点对", command=self._clear).pack(side="left", padx=layout_units(6))
        RoundedAction(controls, text="适应画面", command=self._reset).pack(side="left")
        ttk.Label(controls, text="滚轮缩放 · 右键拖动").pack(side="left", padx=layout_units(12))
        self.save = RoundedAction(controls, text="保存并使用这些点", command=self._save, style="Primary.TButton")
        self.save.pack(side="right")
        RoundedAction(controls, text="取消", command=window.destroy).pack(side="right", padx=layout_units(6))
        window.bind("<Control-z>", lambda _: self._undo())
        for pane in (self.reference, self.photo):
            pane.bind("<Control-z>", lambda _: self._undo())
        self._update()

    def _pick_reference(self, xy):
        self.pending = xy
        self._update()

    def _pick_photo(self, xy):
        if self.pending is not None:
            self.pairs.append(dict(reference_xy=self.pending, candidate_xy=xy, source="manual"))
            self.pending = None
        self._update()

    def _undo(self):
        if self.pending is not None:
            self.pending = None
        elif self.pairs:
            self.pairs.pop()
        self._update()

    def _clear(self):
        self.pairs.clear()
        self.pending = None
        self._update()

    def _reset(self):
        self.reference.reset()
        self.photo.reset()

    def _update(self):
        self.reference.markers = [(p["reference_xy"], i) for i, p in enumerate(self.pairs, 1)]
        self.photo.markers = [(p["candidate_xy"], i) for i, p in enumerate(self.pairs, 1)]
        if self.pending is not None:
            self.reference.markers.append((self.pending, None))
        self.reference.draw_markers()
        self.photo.draw_markers()
        next_action = "再点右图中的同一位置。" if self.pending is not None else "先点左图，再点右图中的同一位置。"
        self.count.set(f"已选 {len(self.pairs)} 对 · 至少需要 {self.minimum} 对")
        ready = self.pending is None and len(self.pairs) >= self.minimum
        if ready and self.validate is not None and not self.validate(self.pairs):
            next_action = "这些点无法确定当前变换。请撤销重选，或补充分布更广的点。"
            ready = False
        self.status.set(next_action)
        self.save.state(["!disabled"] if ready else ["disabled"])

    def _save(self):
        if self.save.instate(["disabled"]):
            return
        self.result = self.pairs
        self.window.destroy()
