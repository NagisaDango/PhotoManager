"""Fixed image-space tiles for the original-photo viewer."""
from collections import OrderedDict
from math import ceil, floor

from PIL import Image, ImageTk

TILE_SIZE = 256
CACHE_SIZE = 96
PENDING_LIMIT = 6


def sample_tile(image, scale, column, row, source=None):
    x, y = column * TILE_SIZE, row * TILE_SIZE
    right = min(x + TILE_SIZE, round(image.width * scale))
    bottom = min(y + TILE_SIZE, round(image.height * scale))
    if source is None and scale == 1:
        return image.crop((x, y, right, bottom))
    sample = image if source is None else source
    factor_x = sample.width / (image.width * scale)
    factor_y = sample.height / (image.height * scale)
    box = (x * factor_x, y * factor_y, min(sample.width, right * factor_x),
           min(sample.height, bottom * factor_y))
    method = Image.Resampling.BILINEAR if source is None else Image.Resampling.NEAREST
    return sample.resize((right - x, bottom - y), method, box=box, reducing_gap=2)


class DetailPan:
    def __init__(self, viewer):
        self.viewer = viewer
        self.canvas = viewer.canvas
        self.cache = OrderedDict()
        self.pending = {}
        self.items = {}
        self.fallbacks = {}
        self.image = self.scale = self.origin = self.base_origin = self.task = None
        self.active = False

    def clear(self):
        if self.task is not None:
            self.canvas.after_cancel(self.task)
            self.task = None
        for task in self.pending.values():
            task.cancel()
        self.pending.clear()
        self.reset_view()
        self.cache.clear()
        self.image = self.scale = None

    def reset_view(self, *, keep_items=False):
        self.active = False
        if keep_items:
            self.canvas.itemconfigure("detail_pan", state="hidden")
            return
        if self.canvas.winfo_exists():
            self.canvas.delete("detail_pan")
        self.items.clear()
        self.fallbacks.clear()
        self.origin = self.base_origin = None

    def draw(self, *, active=True):
        viewer = self.viewer
        image, scale = viewer.image, viewer.scale()
        if image is not self.image or scale != self.scale:
            self.clear()
            self.image, self.scale = image, scale
        was_active = self.active
        self.active = active

        width, height = viewer.viewport()
        size = round(image.width * scale), round(image.height * scale)
        left = round((width - image.width * scale) / 2 + viewer.offset[0])
        top = round((height - image.height * scale) / 2 + viewer.offset[1])
        visible = self.keys(left, top, width, height, size, margin=0)
        nearby = self.keys(left, top, width, height, size, margin=TILE_SIZE)
        preload = viewer.app.preload_pan_tiles
        if preload or active:
            retained = nearby if preload else visible
            self.layout_items(left, top, retained, was_active)
        if active:
            self.paint_missing(visible, (width, height), size)
        self.visible, self.nearby = visible, nearby

        for key in self.pending.keys() - nearby:
            if self.pending[key].cancel():
                self.pending.pop(key)

        available = self.cache.keys() | self.pending.keys()
        exposed = self.fallbacks.keys() - available
        inside = visible - self.fallbacks.keys() - available
        outside = nearby - visible - available
        waiting = (exposed, inside, outside) if active else (outside, inside)
        center = ((width / 2 - left) / TILE_SIZE, (height / 2 - top) / TILE_SIZE)
        for keys in waiting:
            for key in sorted(keys, key=lambda key: abs(key[0] + .5 - center[0]) + abs(key[1] + .5 - center[1])):
                if len(self.pending) >= PENDING_LIMIT:
                    break
                self.pending[key] = viewer.app.preview_pool.submit(sample_tile, image, scale, *key)

        if self.pending and self.task is None:
            self.task = self.canvas.after(8, self.receive)

    def layout_items(self, left, top, retained, was_active):
        if self.origin is not None:
            shift = left - self.origin[0], top - self.origin[1]
            if shift != (0, 0):
                self.canvas.move("detail_pan", *shift)
                if self.active and was_active:
                    self.canvas.move("pannable", *shift)
        if not self.active or not was_active:
            self.base_origin = left, top
        self.origin = left, top
        if self.active != was_active:
            self.canvas.itemconfigure("detail_pan", state="normal" if self.active else "hidden")
        for key in self.items.keys() - retained:
            self.canvas.delete(self.items.pop(key))
            self.fallbacks.pop(key, None)
        for key in retained & self.cache.keys():
            self.cache.move_to_end(key)
            self.show(key, self.cache[key])
        self.raise_tiles()

    def paint_missing(self, visible, viewport, size):
        preview = self.viewer.pan_preview
        if self.origin != self.base_origin:
            source = self.image
            if preview is not None and preview.done() and not preview.cancelled() and preview.exception() is None:
                source = preview.result()
            base = self.canvas.bbox("photo_bitmap")
            for key in visible - self.items.keys():
                if not self.covered_by_base(key, base, viewport, size):
                    bitmap = sample_tile(self.image, self.scale, *key, source=source)
                    photo = ImageTk.PhotoImage(bitmap, master=self.canvas)
                    self.fallbacks[key] = photo
                    self.show(key, photo)
        self.raise_tiles()

    def covered_by_base(self, key, base, viewport, size):
        if base is None:
            return False
        x, y = key[0] * TILE_SIZE, key[1] * TILE_SIZE
        left, top = self.origin
        width, height = viewport
        x0, y0 = max(0, left + x), max(0, top + y)
        x1 = min(width, left + min(size[0], x + TILE_SIZE))
        y1 = min(height, top + min(size[1], y + TILE_SIZE))
        return base[0] <= x0 and base[1] <= y0 and base[2] >= x1 and base[3] >= y1

    @staticmethod
    def keys(left, top, width, height, size, *, margin):
        columns = range(max(0, floor((-left - margin) / TILE_SIZE)),
                        min(ceil(size[0] / TILE_SIZE), ceil((width - left + margin) / TILE_SIZE)))
        rows = range(max(0, floor((-top - margin) / TILE_SIZE)),
                     min(ceil(size[1] / TILE_SIZE), ceil((height - top + margin) / TILE_SIZE)))
        return {(x, y) for y in rows for x in columns}

    def show(self, key, photo):
        if key in self.fallbacks and key in self.cache:
            self.canvas.itemconfigure(self.items[key], image=photo)
            self.fallbacks.pop(key)
        elif key not in self.items:
            left, top = self.origin
            x, y = key
            self.items[key] = self.canvas.create_image(left + x * TILE_SIZE, top + y * TILE_SIZE,
                                                       image=photo, anchor="nw", tags="detail_pan",
                                                       state="normal" if self.active else "hidden")

    def raise_tiles(self):
        if self.items:
            self.canvas.tag_raise("detail_pan", "photo_bitmap")

    def receive(self):
        self.task = None
        done = [key for key, task in self.pending.items() if task.done()]
        done.sort(key=lambda key: (key not in self.fallbacks, (key in self.visible) != self.active))
        for key in done[:2]:
            task = self.pending.pop(key)
            if not task.cancelled() and task.exception() is None:
                photo = ImageTk.PhotoImage(task.result(), master=self.canvas)
                self.cache[key] = photo
                staged = self.nearby if self.viewer.app.preload_pan_tiles else self.visible if self.active else ()
                if key in staged:
                    self.show(key, photo)
        retained = self.nearby if self.viewer.app.preload_pan_tiles else self.visible
        limit = max(CACHE_SIZE, len(self.nearby) + 16) if self.viewer.app.preload_pan_tiles else CACHE_SIZE
        if len(self.cache) > limit:
            for key in tuple(self.cache):
                if key not in retained:
                    self.cache.pop(key)
                    if len(self.cache) <= limit:
                        break
        self.draw(active=self.active)
