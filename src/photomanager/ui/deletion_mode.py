"""Shared, opt-in deletion controls for photo lists."""
from tkinter import ttk

from .controls import RoundedAction
from .dpi import layout_font


class DeletionMode:
    def __init__(self, parent, label, changed, *, allowed=lambda: True):
        self.active = False
        self.label, self.changed, self.allowed = label, changed, allowed
        style = "PilgrimageRemove.Ghost.TButton"
        ttk.Style(parent).configure(style, foreground=parent._root().component_styles.palette["Error"])
        self.button = RoundedAction(parent, text=label, command=self.toggle, style=style)

    def toggle(self):
        if self.allowed():
            self.set(not self.active)

    def set(self, active):
        if active != self.active:
            self.active = active
            self.button.configure(text="完成删除" if active else self.label)
            self.button.state(["selected" if active else "!selected"])
            self.changed()


def draw_delete_cross(canvas, x, y, size, tag, *tags):
    tags = (tag, *tags)
    canvas.create_rectangle(x - size, y, x, y + size, outline="",
                            fill=ttk.Style(canvas).lookup("TFrame", "background"), tags=tags)
    canvas.create_text(x - size / 2, y + size / 2, text="×", tags=tags,
                       fill=canvas._root().component_styles.palette["Error"],
                       font=layout_font(canvas, "Segoe UI", 13, "bold"))


def delete_key_at(canvas, event):
    x, y = canvas.canvasx(event.x), canvas.canvasy(event.y)
    for item in reversed(canvas.find_overlapping(x, y, x, y)):
        for tag in canvas.gettags(item):
            if tag.startswith("delete:"):
                return tag.removeprefix("delete:")
