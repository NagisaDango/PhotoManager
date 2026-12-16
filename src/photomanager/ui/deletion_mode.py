"""Shared, opt-in deletion controls for photo lists."""
from .controls import RoundedAction
from .icons import draw_icon


def delete_button(parent, text, command):
    return RoundedAction(parent, text=text, command=command, style="Danger.TButton")


class DeletionMode:
    def __init__(self, parent, label, changed, *, allowed=lambda: True):
        self.active = False
        self.label, self.changed, self.allowed = label, changed, allowed
        self.button = delete_button(parent, label, self.toggle)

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
    palette = canvas._root().component_styles.palette
    canvas.create_oval(x - size, y, x, y + size, outline="", fill=palette["Surface"], tags=tags)
    center_x, center_y = x - size / 2, y + size / 2
    draw_icon(canvas, "delete", center_x, center_y, palette["Error"], tags=tags)


def delete_key_at(canvas, event):
    x, y = canvas.canvasx(event.x), canvas.canvasy(event.y)
    for item in reversed(canvas.find_overlapping(x, y, x, y)):
        for tag in canvas.gettags(item):
            if tag.startswith("delete:"):
                return tag.removeprefix("delete:")
