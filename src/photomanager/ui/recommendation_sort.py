"""Sorting controls for grouped pilgrimage recommendations."""
from tkinter import StringVar, ttk

from .controls import RoundedAction
from .dpi import layout_pixels, layout_units


SORT_FIELDS = {
    "groups": ("相似度", "组名", "拍摄时间"),
    "members": ("相似度", "拍摄时间", "文件名", "星级"),
}
DEFAULT_SORT = ("相似度", "降序")
MANUAL_DEFAULT_SORT = ("拍摄时间", "降序")


def sort_known(entries, key, descending):
    """Leave entries with no sort value at the end in their original order."""
    known, missing = [], []
    for entry in entries:
        value = key(entry)
        if value is None:
            missing.append(entry)
        else:
            known.append((value, entry))
    known.sort(key=lambda pair: pair[0], reverse=descending)
    return [entry for _, entry in known] + missing


class RecommendationSort:
    def __init__(self, parent, saved, changed, *, photos_only=False, default=DEFAULT_SORT):
        self.host = parent.winfo_toplevel()
        self.changed = changed
        self.button = RoundedAction(parent, text="排序  ▼", command=self.toggle)
        self.button.bind("<Unmap>", self.close, add=True)
        self.button.bind("<Destroy>", self.cleanup, add=True)
        self.panel = ttk.Frame(self.host, style="Notice.TFrame", padding=layout_units(12))
        self.outside = self.escape = None
        self.fields, self.directions = {}, {}
        self.direction_buttons = {}
        self.field_buttons = {}
        self.default = default
        scopes = (("members", "照片排序"),) if photos_only else (("groups", "组间排序"), ("members", "组内排序"))
        for scope, title in scopes:
            fields = ("拍摄时间", "文件名") if photos_only else SORT_FIELDS[scope]
            field, direction = saved.get(scope, default)
            self.fields[scope] = StringVar(master=self.panel, value=field if field in fields else default[0])
            self.directions[scope] = direction if direction in ("升序", "降序") else default[1]
            ttk.Label(self.panel, text=title, style="Notice.TLabel").pack(anchor="w")
            self.field_buttons[scope] = buttons = []
            for option in fields:
                label = "名称" if option in ("组名", "文件名") else option
                radio = ttk.Radiobutton(self.panel, text=label, variable=self.fields[scope], value=option,
                                        command=self.apply, style="Notice.TRadiobutton")
                radio.pack(anchor="w", pady=layout_units(3))
                buttons.append(radio)
            row = ttk.Frame(self.panel, style="Notice.TFrame")
            row.pack(fill="x", pady=layout_units((4, 0)))
            self.direction_buttons[scope] = {}
            for order, label in (("升序", "↑ 升序"), ("降序", "↓ 降序")):
                button = RoundedAction(row, text=label, command=lambda s=scope, o=order: self.set_direction(s, o))
                button.pack(side="left", padx=layout_units((0, 4)))
                self.direction_buttons[scope][order] = button
            ttk.Separator(self.panel, style="Design.TSeparator").pack(fill="x", pady=layout_units(10))
        RoundedAction(self.panel, text="恢复默认排序", command=self.reset).pack(fill="x")
        self.update_directions()

    def set_source(self, manual, saved, *, default=None):
        self.close()
        self.default = default or (MANUAL_DEFAULT_SORT if manual else DEFAULT_SORT)
        for scope, (similarity, first_other, *_) in self.field_buttons.items():
            if manual:
                similarity.pack_forget()
            else:
                similarity.pack(before=first_other, anchor="w", pady=layout_units(3))
            field, direction = saved.get(scope, self.default)
            fields = SORT_FIELDS[scope][1:] if manual else SORT_FIELDS[scope]
            self.fields[scope].set(field if field in fields else self.default[0])
            self.directions[scope] = direction if direction in ("升序", "降序") else self.default[1]
        self.update_directions()

    def setting(self, scope):
        return self.fields[scope].get(), self.directions[scope]

    def set_direction(self, scope, direction):
        self.directions[scope] = direction
        self.apply()

    def reset(self):
        for scope in self.fields:
            self.fields[scope].set(self.default[0])
            self.directions[scope] = self.default[1]
        self.apply()

    def update_directions(self):
        for scope, buttons in self.direction_buttons.items():
            for direction, button in buttons.items():
                button.state(["selected" if direction == self.directions[scope] else "!selected"])

    def apply(self):
        self.update_directions()
        self.changed({scope: self.setting(scope) for scope in self.fields})

    def toggle(self):
        if self.outside is not None:
            self.close()
            return
        self.panel.update_idletasks()
        if not self.button.winfo_ismapped():
            return
        width = max(self.panel.winfo_reqwidth(), layout_pixels(self.panel)(210))
        height = self.panel.winfo_reqheight()
        right = self.button.winfo_rootx() + self.button.winfo_width() - self.host.winfo_rootx()
        top = self.button.winfo_rooty() - self.host.winfo_rooty()
        bottom = top + self.button.winfo_height()
        y = top - height if bottom + height > self.host.winfo_height() and top >= height else bottom
        self.panel.place(x=max(0, right - width), y=max(0, min(y, self.host.winfo_height() - height)),
                         width=width)
        self.panel.lift()
        self.panel.focus_set()
        self.button.configure(text="排序  ▲")
        self.button.state(["selected"])
        self.outside = self.host.bind("<ButtonPress-1>", self.close_if_outside, add=True)
        self.escape = self.host.bind("<Escape>", self.close, add=True)

    def close_if_outside(self, event):
        widget = event.widget
        while widget is not None:
            if widget in (self.panel, self.button):
                return
            widget = widget.master
        self.close()

    def close(self, _=None):
        if self.outside is None:
            return
        self.host.unbind("<ButtonPress-1>", self.outside)
        self.host.unbind("<Escape>", self.escape)
        self.outside = self.escape = None
        if self.panel.winfo_exists():
            self.panel.place_forget()
        if self.button.winfo_exists():
            self.button.configure(text="排序  ▼")
            self.button.state(["!selected"])

    def cleanup(self, _):
        self.close()
        if self.panel.winfo_exists():
            self.panel.destroy()
