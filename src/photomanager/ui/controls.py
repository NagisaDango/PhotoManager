"""Compact themed dropdowns with mouse and keyboard access."""
import tkinter as tk
from tkinter import font, ttk

from .dpi import layout_pixels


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
        self.menu_frame = None
        self.menu_buttons = ()
        self.menu_options = ()
        self.menu_theme = None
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
        if self.popup is None and self.hover is None:
            self.hover = self.after(150, self.open_menu)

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

    def prepare_menu(self):
        options = tuple(self.options)
        style = ttk.Style(self)
        theme = style.theme_use()
        if self.menu_frame is None:
            self.menu_frame = tk.Frame(self.host, padx=1, pady=1)
            self.menu_frame.bind("<Enter>", lambda _: self.cancel("dismiss"))
            self.menu_frame.bind("<Leave>", self.queue_close)
            self.menu_frame.bind("<Escape>", lambda _: self.close_menu())
        rebuild = options != self.menu_options
        if rebuild:
            for button in self.menu_buttons:
                button.destroy()
            self.menu_options = options
            self.menu_buttons = tuple(ttk.Button(
                self.menu_frame, text=option, command=lambda value=option: self.choose(value),
            ) for option in options)
            count = len(self.menu_buttons)
            for i, button in enumerate(self.menu_buttons):
                button.pack(fill="x")
                button.bind("<Down>", lambda _, j=i: self.menu_buttons[(j + 1) % count].focus_set())
                button.bind("<Up>", lambda _, j=i: self.menu_buttons[(j - 1) % count].focus_set())
                button.bind("<Return>", lambda _, control=button: control.invoke())
        current = self.value.get()
        for option, button in zip(options, self.menu_buttons, strict=True):
            role = self.selected_menu_style if option == current else self.menu_style
            if button.cget("style") != role:
                button.configure(style=role)
        if rebuild or theme != self.menu_theme:
            border = self.menu_border or style.lookup("TFrame", "bordercolor") or "#313d50"
            self.menu_frame.configure(background=border)
            self.menu_theme = theme
            self.menu_frame.update_idletasks()

    def open_menu(self, keyboard=False):
        self.cancel("hover")
        if self.popup is not None or not self.options or not self.winfo_ismapped() or self.instate(["disabled"]):
            return
        self.prepare_menu()
        if not self.winfo_exists() or not self.winfo_ismapped():
            return
        popup = self.popup = self.menu_frame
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
        if keyboard:
            current = self.value.get()
            position = self.menu_options.index(current) if current in self.menu_options else 0
            self.menu_buttons[position].focus_set()

    def close_menu(self):
        self.cancel("hover")
        self.cancel("dismiss")
        if self.outside_binding is not None:
            self.host.unbind("<ButtonPress-1>", self.outside_binding)
            self.outside_binding = None
        if self.popup is not None:
            popup, self.popup = self.popup, None
            if popup.winfo_exists():
                popup.place_forget()

    def choose(self, option):
        self.close_menu()
        self.value.set(option)
        if self.action:
            self.action()

    def cleanup(self, event):
        if event.widget is self:
            self.close_menu()
            if self.menu_frame is not None and self.menu_frame.winfo_exists():
                self.menu_frame.destroy()
            self.value.trace_remove("write", self.trace)


class RoundedAction(tk.Canvas):
    """An action button drawn with Canvas primitives."""

    def __init__(self, parent, *, text, command, style, width=-1):
        super().__init__(parent, highlightthickness=0, borderwidth=0, takefocus=True)
        self.command = command
        self.style = ttk.Style(self)
        self.role = style
        self.disabled = self.hovered = self.pressed = self.focused = False
        self.shape = self.create_polygon(0, 0, 0, 0, smooth=True, splinesteps=8)
        self.label = self.create_text(0, 0, text=text)
        self.bind("<Configure>", self.position)
        self.bind("<<ThemeChanged>>", self.apply_theme)
        self.bind("<<LayoutDpiChanged>>", self.apply_theme)
        self.bind("<Enter>", lambda _: self.set_flag("hovered", True))
        self.bind("<Leave>", lambda _: self.set_flag("hovered", False))
        self.bind("<FocusIn>", lambda _: self.set_flag("focused", True))
        self.bind("<FocusOut>", self.blur)
        self.bind("<ButtonPress-1>", self.press)
        self.bind("<ButtonRelease-1>", self.release)
        self.bind("<KeyPress-space>", self.press)
        self.bind("<KeyRelease-space>", self.release)
        self.bind("<Return>", lambda _: self.invoke())
        self.apply_theme()

    def apply_theme(self, _=None):
        px = layout_pixels(self)
        self.radius = px(4)
        face = self.style.lookup(self.role, "font")
        metrics = font.Font(root=self, font=face)
        self.itemconfigure(self.label, font=face)
        self.configure(width=metrics.measure(self.itemcget(self.label, "text")) + px(10),
                       height=px(32) + 2, background=self.style.lookup("TFrame", "background"))
        self.position()
        self.paint()

    def position(self, _=None):
        right, bottom = self.winfo_width() - 1, self.winfo_height() - 1
        if right < 2 or bottom < 2:
            return
        r = min(self.radius, right // 2, bottom // 2)
        self.coords(self.shape, r, 1, r, 1, right-r, 1, right-r, 1, right, 1,
                    right, r, right, r, right, bottom-r, right, bottom-r, right, bottom,
                    right-r, bottom, right-r, bottom, r, bottom, r, bottom, 1, bottom,
                    1, bottom-r, 1, bottom-r, 1, r, 1, r, 1, 1)
        self.coords(self.label, (right + 1) / 2, (bottom + 1) / 2)

    def paint(self):
        states = tuple(name for name, enabled in (
            ("disabled", self.disabled), ("pressed", self.pressed and self.hovered),
            ("active", self.hovered), ("focus", self.focused),
        ) if enabled)
        fill = self.style.lookup(self.role, "background", states)
        ink = self.style.lookup(self.role, "foreground", states)
        edge = self.style.lookup(self.role, "bordercolor", states)
        self.itemconfigure(self.shape, fill=fill, outline=edge)
        self.itemconfigure(self.label, fill=ink)

    def set_flag(self, name, value):
        if getattr(self, name) != value:
            setattr(self, name, value)
            self.paint()

    def state(self, states):
        disabled = "disabled" in states
        if self.disabled != disabled:
            self.disabled = disabled
            self.pressed = False
            self.configure(takefocus=not disabled)
            self.paint()

    def blur(self, _):
        self.pressed = False
        self.set_flag("focused", False)

    def press(self, event):
        if not self.disabled:
            self.focus_set()
            self.set_flag("pressed", True)
        return "break"

    def release(self, event):
        pressed = self.pressed
        self.set_flag("pressed", False)
        if pressed and (event.keysym == "space" or 0 <= event.x < self.winfo_width()
                        and 0 <= event.y < self.winfo_height()):
            self.invoke()
        return "break"

    def invoke(self):
        if not self.disabled:
            return self.command()
