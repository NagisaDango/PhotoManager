import math
import time

OVERSCROLL_FRACTION = 0.34

def bounded_pan(offset, viewport, content, *, elastic=False):
    result = []
    for change, frame, image in zip(offset, viewport, content, strict=True):
        limit = max(0, (image - frame) / 2)
        clamped = min(limit, max(-limit, change))
        excess = change - clamped
        if elastic and excess:
            allowance = min(frame, image) * OVERSCROLL_FRACTION
            if allowance > 0:
                clamped += math.copysign(allowance * abs(excess) / (allowance + abs(excess)), excess)
        result.append(clamped)
    return tuple(result)


def jump_slider(scale, *, focus=False):
    def set_from_pointer(event):
        if not scale.instate(["disabled"]):
            if focus:
                scale.focus_set()
            scale.set(scale.get(event.x, event.y))
        return "break"

    scale.bind("<ButtonPress-1>", set_from_pointer)
    scale.bind("<B1-Motion>", set_from_pointer)


class SpringBack:
    def __init__(self, widget):
        self.widget = widget
        self.pending = None

    def cancel(self):
        if self.pending is not None:
            self.widget.after_cancel(self.pending)
            self.pending = None

    def start(self, start, target, update):
        self.cancel()
        if start == target:
            return
        started = time.perf_counter()

        def frame():
            self.pending = None
            t = min(1.0, (time.perf_counter() - started) / 0.26)
            part = 1 - (1 - t) ** 3
            update(target if t == 1 else tuple(
                a + (b - a) * part for a, b in zip(start, target, strict=True)
            ))
            if t < 1:
                self.pending = self.widget.after(16, frame)

        frame()
