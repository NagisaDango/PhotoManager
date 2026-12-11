"""Namespaced Tk elements for the visual design system."""
from tkinter import ttk

from PIL import Image, ImageDraw, ImageTk

from .dpi import layout_pixels
from .theme import CANVAS, CANVAS_TEXT, DIMENSIONS, design_tokens


class ComponentStyles:
    """Install image-backed ttk elements while keeping native widget behavior."""

    def __init__(self, window, tokens):
        self.style = ttk.Style(window)
        self.palette = tokens["colors"]
        self.px = layout_pixels(window)
        self.dimensions = tokens["dimensions"]
        self.type = tokens["typography"]
        self.light = tokens.get("light", False)
        self.scrollbar_color = tokens.get("scrollbar", "#454a50")
        self.accent_hover = "#2479d2" if self.light else "#a4e5c6"
        self.accent_press = "#0f58a5" if self.light else "#6ec69f"
        self.images = []
        self.window = window
        self.install()
        # Tcl style elements refer to image names, so retain their Python owners.
        window.component_styles = self

    def font(self, role="body", weight="normal"):
        return "Segoe UI", -self.px(self.type[role]), weight

    def rounded(self, width, height, radius, fill, outline=None, *, inset=0):
        width, height = self.px(width), self.px(height)
        image = Image.new("RGBA", (width * 3, height * 3))
        if fill is None and outline is None:
            return image.resize((width, height))
        edge = self.px(inset) * 3
        ImageDraw.Draw(image).rounded_rectangle(
            (edge, edge, width * 3 - edge - 1, height * 3 - edge - 1),
            self.px(radius) * 3, fill=fill, outline=outline, width=3,
        )
        return image.resize((width, height), Image.Resampling.LANCZOS)

    def photo(self, image):
        photo = ImageTk.PhotoImage(image, master=self.window)
        self.images.append(photo)
        return photo

    def element(self, name, image, states=(), **options):
        default = self.photo(image)
        variants = [(state, self.photo(variant)) for state, variant in states]
        self.style.element_create(name, "image", default, *variants, **options)

    def install(self):
        style, c, px = self.style, self.palette, self.px
        # ttk paints its own widget background behind transparent pixels in image elements.
        style.configure(".", background=c["Surface"], foreground=c["TextPrimary"],
                        bordercolor=c["Border"], lightcolor=c["Border"], darkcolor=c["Border"],
                        font=self.font())
        style.configure("Design.Surface.TFrame", background=c["Surface"])
        style.configure("Design.Bg.TFrame", background=c["Background"])
        style.configure("Design.Canvas.TLabel", background=c["Canvas"],
                        foreground=c["TextPrimary"] if self.light else CANVAS_TEXT)
        for name, role, fg, bg, weight in (
            ("Body", "body", "TextPrimary", "Surface", "normal"),
            ("Muted", "metadata", "TextSecondary", "Surface", "normal"),
            ("Field", "body", "TextSecondary", "Surface", "normal"),
            ("Title", "page", "TextPrimary", "Background", "bold"),
            ("Section", "panel", "TextPrimary", "Surface", "bold"),
            ("Brand", "app", "TextPrimary", "Surface", "bold"),
        ):
            style.configure(f"Design.{name}.TLabel", font=self.font(role, weight),
                            foreground=c[fg], background=c[bg])
        self.element("Design.separator", Image.new("RGB", (1, max(1, px(1))), c["Border"]), sticky="ew")
        style.layout("Design.TSeparator", [("Design.separator", {"sticky": "ew"})])
        self.buttons()
        self.entry()
        self.indicators()
        self.range_and_scroll()

    def buttons(self):
        c, px, style = self.palette, self.px, self.style
        height, radius = self.dimensions["button"], self.dimensions["radius"]

        def shell(fill, border=None):
            return self.rounded(22, height, radius, fill, border)

        normal = shell(c["Control"], c["Border"])
        hover = shell(c["Hover"], c["Border"])
        pressed = shell(c["SelectedBackground"], c["Border"])
        focus = shell(c["Control"], c["Accent"])
        transparent = shell(None)
        for role, base, active, down, ink in (
            ("Button", normal, hover, pressed, c["TextPrimary"]),
            ("Primary", shell(c["Accent"]), shell(self.accent_hover), shell(self.accent_press),
             "#ffffff" if self.light else "#14271e"),
            ("Ghost", transparent, shell(c["Hover"]), pressed, c["TextPrimary"]),
            ("Icon", transparent, shell(c["Hover"]), pressed, c["TextPrimary"]),
        ):
            name = "Design." + role
            self.element(name + ".shell", base, (
                ("disabled", normal if role != "Ghost" else transparent),
                ("pressed", down), ("focus", focus if role != "Primary" else shell(c["Accent"], c["TextPrimary"])),
                ("active", active),
            ), border=px(7), padding=0, sticky="nsew")
            style.layout(name + ".TButton", [(name + ".shell", {"sticky": "nsew", "children": [
                ("Button.padding", {"sticky": "nsew", "children": [("Button.label", {"sticky": "nswe"})]})
            ]})])
            style.configure(name + ".TButton", font=self.font("body", "bold" if role == "Primary" else "normal"),
                            foreground=ink, width=0, anchor="center", padding=(px(12), 0))
            style.map(name + ".TButton", foreground=[("disabled", c["TextDisabled"])],
                      background=[("disabled", c["Surface"])])
            if role == "Icon":
                style.configure(name + ".TButton", font=("Segoe UI Symbol", -px(16)),
                                padding=(px(8), 0))

        self.element("Design.MenuSelected.shell", shell(c["SelectedBackground"]),
                     (("active", shell(c["Hover"])), ("focus", shell(c["SelectedBackground"], c["Accent"]))),
                     border=px(7), padding=0, sticky="nsew")
        layout = style.layout("Design.Button.TButton")
        style.layout("Design.MenuSelected.TButton", [("Design.MenuSelected.shell", layout[0][1])])
        style.configure("Design.MenuSelected.TButton", foreground=c["Accent"],
                        font=self.font(), width=0, padding=(px(12), 0))
        style.layout("Design.Section.TButton", style.layout("Design.Ghost.TButton"))
        style.configure("Design.Section.TButton", foreground=c["TextPrimary"],
                        font=self.font("panel", "bold"), width=0, anchor="w", padding=(0, 0))

        def tab(fill, line=False):
            image = Image.new("RGBA", (px(16), px(self.dimensions["navigation"])), fill)
            if line:
                ImageDraw.Draw(image).rectangle((0, image.height - px(2), image.width, image.height),
                                                fill=c["Accent"])
            return image

        self.element("Design.Tab.shell", tab(c["Surface"]), (
            (("selected", "active"), tab(c["Hover"], True)),
            ("selected", tab(c["Surface"], True)), ("focus", tab(c["Control"], True)),
            ("active", tab(c["Hover"])),
        ), border=px(4), sticky="nsew")
        style.layout("Design.Tab.TButton", [("Design.Tab.shell", {"sticky": "nsew", "children": [
            ("Button.padding", {"sticky": "nsew", "children": [("Button.label", {"sticky": "nsew"})]})
        ]})])
        style.configure("Design.Tab.TButton", font=self.font("navigation"), width=0, padding=(px(20), 0),
                        foreground=c["TextSecondary"])
        style.map("Design.Tab.TButton", foreground=[("selected", c["Accent"])])

    def entry(self):
        style, c, px = self.style, self.palette, self.px
        height = self.dimensions["button"]
        def field(border):
            return self.rounded(20, height, self.dimensions["radius"], c["Control"], c[border])
        self.element("Design.Entry.shell", field("Border"), (("focus", field("Accent")),),
                     border=px(6), sticky="nsew")
        style.layout("Design.TEntry", [("Design.Entry.shell", {"sticky": "nsew", "children": [
            ("Entry.padding", {"sticky": "nsew", "children": [("Entry.textarea", {"sticky": "ew"})]})
        ]})])
        style.configure("Design.TEntry", font=self.font(), foreground=c["TextPrimary"],
                        fieldbackground=c["Control"], insertcolor=c["TextPrimary"],
                        selectbackground=c["SelectedBackground"], selectforeground=c["TextPrimary"],
                        padding=(px(6), 0))
        style.map("Design.TEntry", foreground=[("disabled", c["TextDisabled"])])

    def indicators(self):
        c, px, style = self.palette, self.px, self.style
        for widget, radius in (("Checkbutton", 2), ("Radiobutton", 6)):
            name = f"Design.{widget}"
            marker = self.rounded(14, 14, radius, c["Control"], c["TextSecondary"])
            fill = c["Accent"] if widget == "Checkbutton" else c["Control"]
            selected = self.rounded(14, 14, radius, fill, c["Accent"])
            draw = ImageDraw.Draw(selected)
            if widget == "Checkbutton":
                draw.line([(px(3), px(7)), (px(6), px(10)), (px(11), px(4))],
                          fill="#ffffff" if self.light else "#14271e", width=max(1, px(2)))
            else:
                draw.ellipse((px(4), px(4), px(10) - 1, px(10) - 1), fill=c["Accent"])
            self.element(name + ".marker", marker, (("selected", selected),), sticky="")
            style.layout(f"Design.T{widget}", [("Button.padding", {"sticky": "nsew", "children": [
                (name + ".marker", {"side": "left"}), ("Button.label", {"side": "left", "sticky": "w"})
            ]})])
            style.configure(f"Design.T{widget}", font=self.font(), foreground=c["TextPrimary"],
                            background=c["Surface"], padding=(px(2), 0))
            style.map(f"Design.T{widget}", foreground=[("disabled", c["TextDisabled"]),
                                                       ("focus", c["Accent"]), ("active", c["Accent"])])

    def range_and_scroll(self):
        c, px, style = self.palette, self.px, self.style
        track, thumb = (self.dimensions[key] for key in ("sliderTrack", "sliderThumb"))
        rail = Image.new("RGBA", (px(16), px(thumb)))
        rail.alpha_composite(self.rounded(16, track, track // 2, c["Border"]),
                             (0, (px(thumb) - px(track)) // 2))
        self.element("Design.Horizontal.Scale.trough", rail, border=(px(3), 0), sticky="ew")
        self.element("Design.Horizontal.Scale.slider", self.rounded(thumb, thumb, thumb // 2, c["Accent"]), (
            ("disabled", self.rounded(thumb, thumb, thumb // 2, c["TextDisabled"])),
            ("pressed", self.rounded(thumb, thumb, thumb // 2, self.accent_press)),
            ("focus", self.rounded(thumb, thumb, thumb // 2, c["Accent"], c["TextPrimary"])),
            ("active", self.rounded(thumb, thumb, thumb // 2, self.accent_hover)),
        ))
        style.layout("Design.Horizontal.TScale", [("Design.Horizontal.Scale.trough", {
            "sticky": "nswe", "children": [("Design.Horizontal.Scale.slider", {"side": "left", "sticky": ""})]
        })])
        width = self.dimensions["scrollbar"]
        for orient, size, side in (("Vertical", (width, 18), "ns"), ("Horizontal", (18, width), "ew")):
            prefix = f"Design.{orient}.Scrollbar"
            self.element(prefix + ".trough", Image.new("RGBA", tuple(px(x) for x in size), c["Surface"]),
                         sticky="nsew")
            self.element(prefix + ".thumb", self.rounded(*size, 5, self.scrollbar_color),
                         (("active", self.rounded(*size, 5, c["TextSecondary"])),), border=px(3), sticky="nsew")
            style.layout(f"Design.{orient}.TScrollbar", [(prefix + ".trough", {"sticky": "nsew", "children": [
                (prefix + ".thumb", {"expand": 1, "sticky": side})
            ]})])


def apply_component_theme(window, palette):
    """Use the same widget drawings as the gallery, keyed by monitor DPI and theme."""
    style = ttk.Style(window)
    themes = getattr(window, "component_themes", None)
    if themes is None:
        themes = window.component_themes = {}
    key = palette, layout_pixels(window)(100)
    if key in themes:
        name, components = themes[key]
        window.component_styles = components
        if style.theme_use() != name:
            style.theme_use(name)
        return window.component_styles

    name = f"photo-manager-{len(themes)}"
    style.theme_create(name, parent="clam")
    style.theme_use(name)
    components = ComponentStyles(window, design_tokens(palette))
    themes[key] = name, components
    px = components.px
    roles = {
        "TButton": "Design.Button.TButton",
        "Accent.TButton": "Design.MenuSelected.TButton",
        "Primary.TButton": "Design.Primary.TButton",
        "Ghost.TButton": "Design.Ghost.TButton",
        "Icon.TButton": "Design.Icon.TButton",
        "TEntry": "Design.TEntry",
        "TCheckbutton": "Design.TCheckbutton",
        "TRadiobutton": "Design.TRadiobutton",
        "Horizontal.TScale": "Design.Horizontal.TScale",
        "Strip.Horizontal.TScrollbar": "Design.Horizontal.TScrollbar",
        "Strip.Vertical.TScrollbar": "Design.Vertical.TScrollbar",
    }
    for target, source in roles.items():
        style.layout(target, style.layout(source))
        options = style.configure(source)
        if options:
            style.configure(target, **options)
        mapping = style.map(source)
        if mapping:
            style.map(target, **mapping)

    style.configure("TButton", background=palette.control)
    style.configure("Accent.TButton", background=palette.selected)
    for role in ("Ghost.TButton", "Icon.TButton", "Design.Section.TButton"):
        style.configure(role, background=palette.surface)
    style.configure("TFrame", background=palette.surface)
    style.configure("TLabel", background=palette.surface)
    style.configure("Muted.TLabel", foreground=palette.muted, font=components.font("metadata"))
    style.configure("Section.TLabel", font=components.font("panel", "bold"))
    style.configure("SettingsTitle.TLabel", font=components.font("page", "bold"))
    style.configure("Title.TLabel", font=components.font("app", "bold"))
    style.configure("Nav.Icon.TButton", font=("Segoe MDL2 Assets", -px(DIMENSIONS["icon"])), padding=0)
    style.configure("Browser.Treeview", background=palette.surface, fieldbackground=palette.surface,
                    foreground=palette.muted, rowheight=px(26))
    style.map("Browser.Treeview", background=[("selected", palette.selected)], foreground=[("selected", palette.accent)])
    style.configure("Viewport.TFrame", background=palette.border)
    style.configure("Active.Viewport.TFrame", background=palette.accent)
    style.configure("TSpinbox", fieldbackground=palette.control, foreground=palette.text, insertcolor=palette.text)
    style.configure("TCombobox", fieldbackground=palette.control, foreground=palette.text)
    style.map("TCombobox", fieldbackground=[("readonly", palette.control)], foreground=[("readonly", palette.text)])
    for role in ("Scene.TButton", "Scene.Primary.TButton", "Scene.Ghost.TButton"):
        style.configure(role, font=("Segoe UI", -px(12)), padding=(px(4), 0))
    return components


def canvas_colors(widget):
    components = getattr(widget._root(), "component_styles", None)
    if components is None:
        return CANVAS, CANVAS_TEXT
    return components.palette["Canvas"], components.palette["TextPrimary"] if components.light else CANVAS_TEXT


class CardSurfaces:
    """Share three rounded card images among all visible items of a given size."""

    def __init__(self, canvas):
        self.canvas = canvas
        self.key = None
        self.images = {}

    def image(self, width, height, state="normal"):
        styles = self.canvas._root().component_styles
        key = styles, width, height
        if self.key != key:
            self.key = key
            self.images.clear()
        if state not in self.images:
            c = styles.palette
            fill = c[{"normal": "Surface", "hover": "Hover", "selected": "SelectedBackground"}[state]]
            edge = c["Accent"] if state == "selected" else None
            raster = styles.rounded(width, height, styles.dimensions["radius"], fill, edge)
            self.images[state] = ImageTk.PhotoImage(raster, master=self.canvas)
        return self.images[state]
