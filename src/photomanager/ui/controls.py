"""Compact themed dropdowns with mouse and keyboard access."""
import tkinter as tk
from tkinter import ttk


class Choice(ttk.Button):
    def __init__(self, parent, value, options, action=None, width=12, style=None, *,
                 menu_style="TButton", selected_menu_style="Accent.TButton",
                 menu_border=None, indicator="▼"):
        self.menu_style, self.selected_menu_style = menu_style, selected_menu_style
        self.menu_border, self.indicator = menu_border, indicator
        self.caption = tk.StringVar(master=parent)
        super().__init__(parent, textvariable=self.caption, width=width, command=self.open_menu, **({"style": style} if style else {}))
        self.value, self.options, self.action = value, options, action
        self.popup = self.hover = self.dismiss = None
        self.outside_binding = None
        self.host = self.winfo_toplevel()
        self.trace = value.trace_add("write", self.update_caption)
        self.update_caption()
        self.bind("<Enter>", self.queue_open)
        self.bind("<Leave>", self.queue_close)
        self.bind("<ButtonPress-1>", lambda _: self.cancel("hover"))
        self.bind("<Down>", lambda _: self.open_menu(keyboard=True))
        self.bind("<Escape>", lambda _: self.close_menu())
        self.bind("<Unmap>", lambda _: self.close_menu())
        self.bind("<Destroy>", self.cleanup)

    def update_caption(self, *_):
        self.caption.set(f"{self.value.get()}  {self.indicator}")

    def cancel(self, name):
        task = getattr(self, name)
        if task is not None:
            self.after_cancel(task)
            setattr(self, name, None)

    def queue_open(self, _):
        self.cancel("dismiss")
        if self.popup is None:
            self.hover = self.after(350, self.open_menu)

    def queue_close(self, _):
        self.cancel("hover")
        self.cancel("dismiss")
        self.dismiss = self.after(180, self.close_if_outside)

    def close_if_outside(self):
        self.dismiss = None
        target = self.winfo_containing(*self.winfo_pointerxy())
        self.close_if_other_widget(target)

    def close_if_other_widget(self, widget):
        while widget is not None:
            if widget is self or widget is self.popup:
                return
            widget = widget.master
        self.close_menu()

    def open_menu(self, keyboard=False):
        self.cancel("hover")
        if self.popup is not None or not self.winfo_ismapped() or self.instate(["disabled"]):
            return
        border = self.menu_border or ttk.Style(self).lookup("TFrame", "bordercolor") or "#313d50"
        popup = self.popup = tk.Frame(self.host, background=border, padx=1, pady=1)
        buttons = []
        for option in self.options:
            style = self.selected_menu_style if option == self.value.get() else self.menu_style
            button = ttk.Button(popup, text=option, style=style, command=lambda v=option: self.choose(v))
            button.pack(fill="x")
            buttons.append(button)
        popup.update_idletasks()
        width = max(self.winfo_width(), popup.winfo_reqwidth())
        height = popup.winfo_reqheight()
        x = self.winfo_rootx() - self.host.winfo_rootx()
        top = self.winfo_rooty() - self.host.winfo_rooty()
        y = top + self.winfo_height()
        if y + height > self.host.winfo_height() and top >= height:
            y = top - height
        x = max(0, min(x, self.host.winfo_width() - width))
        y = max(0, min(y, self.host.winfo_height() - height))
        popup.place(x=x, y=y, width=width, height=height)
        popup.lift()
        self.outside_binding = self.host.bind(
            "<ButtonPress-1>", lambda event: self.close_if_other_widget(event.widget), add=True,
        )
        popup.bind("<Enter>", lambda _: self.cancel("dismiss"))
        popup.bind("<Leave>", self.queue_close)
        popup.bind("<Escape>", lambda _: self.close_menu())
        for i, button in enumerate(buttons):
            button.bind("<Down>", lambda _, j=i: buttons[(j + 1) % len(buttons)].focus_set())
            button.bind("<Up>", lambda _, j=i: buttons[(j - 1) % len(buttons)].focus_set())
            button.bind("<Return>", lambda _, b=button: b.invoke())
        if keyboard:
            current = self.value.get()
            buttons[self.options.index(current) if current in self.options else 0].focus_set()

    def close_menu(self):
        self.cancel("dismiss")
        if self.outside_binding is not None:
            self.host.unbind("<ButtonPress-1>", self.outside_binding)
            self.outside_binding = None
        if self.popup is not None:
            popup, self.popup = self.popup, None
            if popup.winfo_exists():
                popup.destroy()

    def choose(self, option):
        self.close_menu()
        self.value.set(option)
        if self.action:
            self.action()

    def cleanup(self, event):
        if event.widget is self:
            self.cancel("hover")
            self.close_menu()
            self.value.trace_remove("write", self.trace)
