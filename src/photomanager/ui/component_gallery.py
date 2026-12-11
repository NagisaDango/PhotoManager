"""Run with python -m photomanager.ui.component_gallery from a source checkout."""
import argparse
from photomanager.ui.drawn_controls import RoundedEntry, CanvasScale, CanvasScrollbar
from functools import partial
import json
from pathlib import Path
import tkinter as tk
from tkinter import ttk

from PIL import Image, ImageGrab, ImageOps, ImageTk

from photomanager.registration.interaction import jump_slider

from .badges import cover_photo
from .component_styles import ComponentStyles
from .controls import Choice, RoundedAction
from .dpi import create_root


class PhotoSample(tk.Canvas):
    def __init__(self, parent, styles, path, width, caption, select, *, compact=False, cover=False):
        self.styles = styles
        self.px = px = styles.px
        self.card_width = None
        self.compact = compact
        self.caption = caption
        self.selected = False
        self.hovered = False
        self.score = 2
        self.skins = {}
        super().__init__(parent, highlightthickness=0, background=styles.palette["Surface"], takefocus=True)
        with Image.open(path) as source:
            self.source = source.convert("RGB")
        self.badge = cover_photo(self, px(21), "皇冠") if cover else None
        self.resize(width)

        def score_at(event):
            left, top = px(8), px(self.image_height + 42)
            if not self.compact and left <= event.x < left + px(60) and top <= event.y < top + px(16):
                return 1 + int((event.x - left) * 5 // px(60))
            return None

        def activate(event):
            self.focus_set()
            select(self)
            if event.type == tk.EventType.ButtonPress and (score := score_at(event)) is not None:
                self.score = score
                self.paint()
            return "break"

        def clear_score(event):
            if score_at(event) is not None:
                self.score = 0
                self.paint()

        def hover(event):
            self.hovered = event.type == tk.EventType.Enter
            self.paint()

        self.bind("<Enter>", hover)
        self.bind("<Leave>", hover)
        self.bind("<FocusIn>", lambda _: self.paint())
        self.bind("<FocusOut>", lambda _: self.paint())
        self.bind("<Button-1>", activate)
        self.bind("<Button-3>", clear_score)
        self.bind("<space>", activate)
        self.bind("<Return>", activate)

    def resize(self, width):
        if width == self.card_width:
            return
        px = self.px
        self.card_width = width
        self.image_height = 60 if self.compact else round((width - 10) / 1.65)
        self.card_height = self.image_height + (30 if self.compact else 62)
        self.skins.clear()
        self.configure(width=px(width), height=px(self.card_height))
        preview = ImageOps.pad(self.source, (px(width - 10), px(self.image_height)),
                               Image.Resampling.LANCZOS, color=self.styles.palette["Background"])
        self.preview = ImageTk.PhotoImage(preview, master=self)
        self.paint()

    def paint(self):
        px, c = self.px, self.styles.palette
        focused = self.focus_get() is self
        key = self.selected, self.hovered, focused
        if key not in self.skins:
            fill = c["SelectedBackground"] if self.selected else c["Hover"] if self.hovered else c["Surface"]
            edge = c["Accent"] if self.selected or focused else None
            skin = self.styles.rounded(self.card_width, self.card_height, 4, fill, edge)
            self.skins[key] = ImageTk.PhotoImage(skin, master=self)
        self.delete("all")
        self.create_image(0, 0, image=self.skins[key], anchor="nw")
        self.create_image(px(5), px(5), image=self.preview, anchor="nw")
        if self.badge is not None:
            self.create_image(px(self.card_width - 8), px(8), image=self.badge, anchor="ne")
        caption_y = self.image_height + 9
        self.create_text(px(8), px(caption_y), text=self.caption, anchor="nw",
                         fill=c["TextPrimary"], font=self.styles.font("filename"))
        if not self.compact:
            self.create_text(px(8), px(caption_y + 17), text="2026-11-02 15:47", anchor="nw",
                             fill=c["TextSecondary"], font=self.styles.font("metadata"))
            for star in range(5):
                filled = star < self.score
                self.create_text(px(8 + star * 12), px(caption_y + 33), text="★" if filled else "☆", anchor="nw",
                                 fill=c["Rating" if filled else "TextSecondary"], font=("Segoe UI Symbol", -px(13)))


def slider_field(parent, styles, title, start, stop, initial, suffix="", *, length=160, decimals=0):
    px = styles.px
    row = ttk.Frame(parent, style="Design.Surface.TFrame")
    label = ttk.Label(row, text=title, style="Design.Field.TLabel", width=14)
    label.pack(side="left")
    value = tk.DoubleVar(master=row, value=initial)
    field = tk.StringVar(master=row)
    scale = CanvasScale(row, from_=start, to=stop, variable=value, length=px(length),
                      style="Design.Horizontal.TScale", takefocus=True)
    scale.pack(side="left", fill="x", expand=True, padx=(px(4), px(8)))
    entry = RoundedEntry(row, width=7, textvariable=field, justify="right", style="Design.TEntry")
    entry.pack(side="right")
    jump_slider(scale, focus=True)

    def update(*_):
        field.set(f"{value.get():.{decimals}f}{suffix}")

    def submit(_):
        try:
            number = float(field.get().removesuffix(suffix))
        except ValueError:
            number = value.get()
        if start <= number <= stop:
            value.set(number)
        update()

    def step(event):
        delta = 1 if event.keysym in ("Right", "Up") else -1
        value.set(min(stop, max(start, value.get() + delta)))
        return "break"

    for key in ("Left", "Right", "Up", "Down"):
        scale.bind(f"<{key}>", step)
    label.bind("<Double-Button-1>", lambda _: value.set(initial))
    entry.bind("<Return>", submit)
    entry.bind("<FocusOut>", submit)
    value.trace_add("write", update)
    update()
    return row


class ComponentGallery:
    def __init__(self, root, design):
        self.root = root
        self.design = design
        theme = ttk.Style(root)
        theme.theme_use("clam")
        tokens = json.loads((design / "design-tokens.json").read_text(encoding="utf-8"))
        self.styles = ComponentStyles(root, tokens)
        self.px = px = self.styles.px
        self.colors = c = self.styles.palette
        root.title("PhotoManager · UI Component Gallery")
        root.configure(background=c["Background"])
        root.geometry(f"{px(1120)}x{px(900)}")
        root.minsize(px(940), px(610))
        self.build_navigation()
        self.viewport = tk.Canvas(root, background=c["Background"], highlightthickness=0)
        self.scrollbar = CanvasScrollbar(root, orient="vertical", style="Design.Vertical.TScrollbar",
                                       command=self.viewport.yview)
        self.scrollbar.pack(side="right", fill="y")
        self.viewport.configure(yscrollcommand=self.scrollbar.set)
        self.viewport.pack(side="left", fill="both", expand=True)
        content = self.content = ttk.Frame(self.viewport, style="Design.Bg.TFrame", padding=px(24))
        self.content_item = self.viewport.create_window(0, 0, window=content, anchor="nw")
        content.bind("<Configure>", self.update_scroll)
        self.viewport.bind("<Configure>", self.resize_view)
        root.bind("<MouseWheel>", lambda event: self.viewport.yview_scroll(-event.delta // 120, "units"), add=True)
        self.viewport.configure(yscrollincrement=px(36))
        ttk.Label(content, text="PhotoManager · Design System V2.0", style="Design.Title.TLabel").pack(anchor="w")
        self.build_colors()
        self.build_controls()
        self.build_photos()
        self.build_parameters()

    def build_navigation(self):
        px = self.px
        bar = ttk.Frame(self.root, style="Design.Surface.TFrame")
        bar.pack(fill="x")
        ttk.Label(bar, text="照片管理", style="Design.Brand.TLabel").pack(side="left", padx=(px(16), px(16)))
        tabs = []
        for title in ("浏览", "整理", "调整", "对比图"):
            button = RoundedAction(bar, text=title, style="Design.Tab.TButton")
            button.configure(command=partial(self.select_tab, tabs, button))
            button.pack(side="left", padx=(0, px(4)))
            tabs.append(button)
        self.select_tab(tabs, tabs[0])
        ttk.Label(bar, text="组件展示", style="Design.Muted.TLabel").pack(side="right", padx=px(16))
        ttk.Separator(self.root, style="Design.TSeparator").pack(fill="x")

    @staticmethod
    def select_tab(tabs, active):
        for button in tabs:
            button.state(["selected"] if button == active else ["!selected"])

    def update_scroll(self, _=None):
        self.viewport.configure(scrollregion=self.viewport.bbox(self.content_item))

    def resize_view(self, event):
        self.viewport.itemconfigure(self.content_item, width=event.width)
        self.update_scroll()

    def section(self, title):
        px = self.px
        panel = ttk.Frame(self.content, style="Design.Surface.TFrame", padding=px(16))
        panel.pack(fill="x", pady=(px(16), 0))
        ttk.Label(panel, text=title, style="Design.Section.TLabel").pack(anchor="w", pady=(0, px(12)))
        return panel

    def build_colors(self):
        panel = self.section("颜色")
        px = self.px
        swatches = ttk.Frame(panel, style="Design.Surface.TFrame")
        swatches.pack(fill="x")
        for index, (title, color) in enumerate(self.colors.items()):
            sample = tk.Label(swatches, background=self.colors["Surface"], borderwidth=0)
            img = self.styles.rounded(130, 38, 4, color, self.colors["Border"])
            sample.image = ImageTk.PhotoImage(img, master=sample)
            sample.configure(image=sample.image, anchor="w")
            row, column = divmod(index, 7)
            sample.grid(row=row * 2, column=column, sticky="w")
            ttk.Label(swatches, text=f"{title}\n{color}", style="Design.Muted.TLabel").grid(
                row=row * 2 + 1, column=column, sticky="w", pady=(px(3), px(8)),
            )
            swatches.columnconfigure(column, weight=1, uniform="swatches")

    def build_controls(self):
        panel = self.section("按钮与状态")
        px = self.px
        bar = ttk.Frame(panel, style="Design.Surface.TFrame")
        bar.pack(fill="x")
        for text, role in (("保存调整", "Primary"), ("恢复原图", "Button"), ("取消", "Ghost"),
                           ("↻", "Icon"), ("禁用", "Button")):
            button = RoundedAction(bar, text=text, style=f"Design.{role}.TButton")
            button.pack(side="left", padx=(0, px(8)))
            if text == "禁用":
                button.state(["disabled"])
            elif role == "Icon":
                button.bind("<Enter>", lambda _: self.hint.configure(text="刷新"))
                button.bind("<Leave>", lambda _: self.hint.configure(text=""))
        self.hint = ttk.Label(bar, style="Design.Muted.TLabel")
        self.hint.pack(side="left")
        ttk.Separator(panel, style="Design.TSeparator").pack(fill="x", pady=px(8))
        row = ttk.Frame(panel, style="Design.Surface.TFrame")
        row.pack(fill="x")
        enabled = tk.BooleanVar(master=row, value=True)
        ttk.Checkbutton(row, text="显示拍摄信息", variable=enabled, style="Design.TCheckbutton").pack(side="left")
        mode = tk.StringVar(master=row, value="左右对比")
        for label in ("左右对比", "上下对比"):
            ttk.Radiobutton(row, text=label, variable=mode, value=label,
                            style="Design.TRadiobutton").pack(side="left", padx=(px(12), 0))
        row = ttk.Frame(panel, style="Design.Surface.TFrame")
        row.pack(fill="x", pady=px(8))
        sort = tk.StringVar(master=row, value="拍摄时间")
        self.choice = Choice(row, sort, ("拍摄时间", "文件名", "文件类型"), width=10,
                             style="Design.Button.TButton", menu_style="Design.Button.TButton",
                             selected_menu_style="Design.MenuSelected.TButton", menu_border=self.colors["Border"],
                             indicator="▾")
        self.choice.pack(side="left", padx=(0, px(8)))
        path = RoundedEntry(row, width=34, style="Design.TEntry")
        path.insert(0, "DSC_0001.JPG")
        path.pack(side="left")
        slider_field(panel, self.styles, "预览缩放", 0, 100, 50, "%").pack(fill="x", pady=(0, px(2)))

    def build_photos(self):
        panel = self.section("照片卡片与胶片栏")
        px, c = self.px, self.colors
        cards = ttk.Frame(panel, style="Design.Surface.TFrame")
        cards.pack(fill="x", pady=(0, px(8)))
        film = tk.Canvas(panel, height=px(94), background=c["Surface"], highlightthickness=0)
        strip = ttk.Frame(film, style="Design.Surface.TFrame")
        strip_window = film.create_window(0, 0, window=strip, anchor="nw")
        scroll = CanvasScrollbar(panel, orient="horizontal", command=film.xview, style="Design.Horizontal.TScrollbar")
        film.configure(xscrollcommand=scroll.set)
        strip.bind("<Configure>", lambda _: film.configure(scrollregion=film.bbox(strip_window)))
        film.pack(fill="x")
        scroll.pack(fill="x")
        for parent, count, width, default in ((cards, 6, 140, 1), (strip, 22, 108, 4)):
            samples = []
            def select(active, samples=samples):
                for sample in samples:
                    selected = sample is active
                    if selected != sample.selected:
                        sample.selected = selected
                        sample.paint()
            compact = parent is strip
            for index in range(count):
                caption = f"组 {index:03}" if compact else f"DSC_{index + 1:04}.JPG"
                sample = PhotoSample(parent, self.styles, self.design / "assets" / f"p{index}.webp",
                                     width, caption, select, compact=compact, cover=index == 4)
                sample.pack(side="left", padx=(0, px(6 if compact else 8)))
                samples.append(sample)
            select(samples[default])
            if not compact:
                def resize_cards(event, samples=samples, count=count):
                    ratio = px(100) / 100
                    card_width = int((event.width - px(8) * count) / count / ratio)
                    for sample in samples:
                        sample.resize(max(100, card_width))
                cards.bind("<Configure>", resize_cards)

    def build_parameters(self):
        panel = self.section("参数面板")
        px = self.px
        dock = ttk.Frame(panel, style="Design.Surface.TFrame")
        dock.pack(anchor="w")
        for title, fields in (
            ("平移", (("水平平移 (%)", -100, 100, 0), ("垂直平移 (%)", -100, 100, 0))),
            ("旋转与缩放", (("旋转 (°)", -180, 180, 0), ("等比例缩放 (%)", 0, 200, 100))),
            ("透视", (("左右透视 (%)", -45, 45, 0), ("上下透视 (%)", -45, 45, 0))),
        ):
            ttk.Separator(dock, style="Design.TSeparator").pack(fill="x")
            group = ttk.Frame(dock, style="Design.Surface.TFrame")
            group.pack(fill="x", pady=(0, px(5)))

            def toggle(body, button, title):
                if body.winfo_manager():
                    body.pack_forget()
                    button.configure(text=title + "  ▸")
                else:
                    body.pack(fill="x")
                    button.configure(text=title + "  ▾")

            heading = RoundedAction(group, text=title + "  ▾", style="Design.Section.TButton")
            heading.pack(fill="x")
            body = ttk.Frame(group, style="Design.Surface.TFrame")
            body.pack(fill="x")
            heading.configure(command=partial(toggle, body, heading, title))
            for label, low, high, value in fields:
                slider_field(body, self.styles, label, low, high, value, length=128, decimals=2).pack(
                    fill="x", pady=(0, px(6)),
                )

    def screenshot(self, directory):
        self.root.update_idletasks()
        left, top = self.root.winfo_rootx(), self.root.winfo_rooty()
        bounds = left, top, left + self.root.winfo_width(), top + self.root.winfo_height()

        def capture(filename):
            ImageGrab.grab(bounds, all_screens=True).save(directory / filename)

        def parameters():
            capture("component-gallery-parameters.png")
            self.root.destroy()

        def overview():
            capture("component-gallery.png")
            self.viewport.yview_moveto(1)
            self.root.after(450, parameters)

        def dropdown():
            capture("component-gallery-dropdown.png")
            self.choice.close_menu()
            self.root.after(450, overview)

        self.choice.open_menu()
        self.root.after(450, dropdown)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--design", type=Path, default=Path(__file__).resolve().parents[3] / "design")
    parser.add_argument("--capture", type=Path, help="Save inspection screenshots and then close")
    args = parser.parse_args()
    root = create_root()
    if args.capture:
        root.tk.call("tk", "scaling", 4 / 3)
    gallery = ComponentGallery(root, args.design)
    if args.capture:
        root.geometry("1120x900+30+30")
        root.attributes("-topmost", True)
        args.capture.mkdir(parents=True, exist_ok=True)
        root.after(600, lambda: gallery.screenshot(args.capture))
    root.mainloop()


if __name__ == "__main__":
    main()
