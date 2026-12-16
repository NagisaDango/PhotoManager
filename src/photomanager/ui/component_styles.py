"""Namespaced Tk elements for the visual design system."""
from tkinter import font, ttk

from PIL import Image, ImageDraw, ImageTk

from .dpi import layout_pixels
from .theme import CANVAS, CANVAS_TEXT, DIMENSIONS, MINT_ACCENT, design_tokens


class ComponentStyles:
    """Style native ttk elements and provide rounded artwork for photo cards."""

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
        self.window = window
        self.install()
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

    def install(self):
        style, c, px = self.style, self.palette, self.px
        style.configure(".", background=c["Surface"], foreground=c["TextPrimary"],
                        bordercolor=c["Border"], lightcolor=c["Border"], darkcolor=c["Border"],
                        font=self.font())
        style.configure("Design.Surface.TFrame", background=c["Surface"])
        style.configure("Design.Surface.TLabel", background=c["Surface"], foreground=c["TextPrimary"])
        style.configure("Design.Surface.Section.TLabel", background=c["Surface"], foreground=c["TextPrimary"],
                        font=self.font("panel", "bold"))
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
        style.configure("Notice.TFrame", background=c["Control"])
        style.configure("Notice.TLabel", background=c["Control"])
        style.configure("Notice.Section.TLabel", background=c["Control"], font=self.font("panel", "bold"))
        style.configure("Photo.Outline.TButton", background=c["Control"], bordercolor=c["TextSecondary"])
        style.map("Photo.Outline.TButton", background=[("pressed", c["SelectedBackground"]), ("active", c["Hover"])],
                  bordercolor=[("focus", c["Accent"]), ("!focus", c["TextSecondary"])])
        style.configure("Notice.TRadiobutton", background=c["Control"])
        style.configure("Notice.TButton", background=c["Control"], bordercolor=c["Control"],
                        lightcolor=c["Control"], darkcolor=c["Control"], padding=(px(8), px(4)),
                        foreground=c["TextSecondary"])
        style.configure("Undo.Notice.TButton", foreground=c["Accent"])
        style.map("Notice.TButton", background=[("active", c["Hover"])],
                  bordercolor=[("focus", c["Accent"])])
        style.configure("Design.TSeparator", background=c["Border"])
        self.buttons()
        self.entry()
        self.indicators()
        self.range_and_scroll()

    def control_padding(self, face, horizontal, height="button"):
        lines = font.Font(root=self.window, font=face).metrics("linespace")
        extra = max(0, self.px(self.dimensions[height]) - lines - 2)
        return self.px(horizontal), extra // 2, self.px(horizontal), extra - extra // 2

    def buttons(self):
        c, style = self.palette, self.style
        layout = [("Button.border", {"sticky": "nsew", "children": [
            ("Button.padding", {"sticky": "nsew", "children": [("Button.label", {"sticky": "nsew"})]})
        ]})]
        for role in ("Button", "Primary", "Ghost", "Icon", "MenuSelected", "Section", "Tab"):
            primary = role == "Primary"
            quiet = role in ("Ghost", "Icon", "Section", "Tab")
            tab = role == "Tab"
            selected = role == "MenuSelected"
            face = self.font("navigation" if tab else "panel" if role == "Section" else "body",
                             "bold" if primary or role == "Section" else "normal")
            if role == "Icon":
                face = ("Segoe UI Symbol", -self.px(16))
            fill = c["Surface"] if quiet else c["Accent"] if primary else c["SelectedBackground"] if selected else c["Control"]
            edge = fill if quiet or primary or selected else c["Border"]
            ink = ("#ffffff" if self.light else "#14271e") if primary else (
                c["Accent"] if selected else c["TextSecondary"] if tab else c["TextPrimary"])
            inset = {"Tab": 20, "Icon": 8, "Section": 0}.get(role, 12)
            name = f"Design.{role}.TButton"
            style.layout(name, layout)
            style.configure(name, font=face, foreground=ink, background=fill, bordercolor=edge,
                            lightcolor=edge, darkcolor=edge, relief="flat", borderwidth=1, width=0,
                            anchor="w" if role == "Section" else "center",
                            padding=self.control_padding(face, inset, "navigation" if tab else "button"))
            active = self.accent_hover if primary else c["Hover"]
            down = self.accent_press if primary else c["SelectedBackground"]
            disabled = c["Surface"] if quiet else c["Control"]
            edges = [("disabled", disabled), ("focus", c["Accent"]), ("selected", c["Accent"]),
                     ("active", active if quiet or primary else c["Border"])]
            style.map(name, foreground=[("disabled", c["TextDisabled"]), ("selected", c["Accent"])],
                      background=[("disabled", disabled), ("pressed", down), ("active", active),
                                  ("selected", c["SelectedBackground"])],
                      bordercolor=edges, lightcolor=edges, darkcolor=edges)

    def entry(self):
        c, style = self.palette, self.style
        face = self.font()
        style.configure("Design.TEntry", font=face, foreground=c["TextPrimary"], relief="flat", borderwidth=1,
                        fieldbackground=c["Control"], insertcolor=c["TextPrimary"],
                        selectbackground=c["SelectedBackground"], selectforeground=c["TextPrimary"],
                        padding=self.control_padding(face, 6))
        style.map("Design.TEntry", foreground=[("disabled", c["TextDisabled"])],
                  fieldbackground=[("disabled", c["Surface"]), ("readonly", c["Control"])],
                  bordercolor=[("focus", c["Accent"])])
        style.layout("Design.Inset.TEntry", [("Entry.field", {"sticky": "nsew", "children": [
            ("Entry.textarea", {"sticky": "nsew"}),
        ]})])
        style.configure("Design.Inset.TEntry", font=face, borderwidth=0, relief="flat",
                        foreground=c["TextPrimary"], fieldbackground=c["Control"],
                        insertcolor=c["TextPrimary"], selectbackground=c["SelectedBackground"],
                        selectforeground=c["TextPrimary"])
        fills = [("disabled", c["Surface"]), ("readonly", c["Control"])]
        style.map("Design.Inset.TEntry", fieldbackground=fills, background=fills,
                  bordercolor=fills+[("!disabled", c["Control"])],
                  lightcolor=fills+[("!disabled", c["Control"])], darkcolor=fills+[("!disabled", c["Control"])])

    def indicators(self):
        c, px, style = self.palette, self.px, self.style
        for widget in ("Checkbutton", "Radiobutton"):
            name = f"Design.T{widget}"
            style.configure(name, font=self.font(), foreground=c["TextPrimary"], background=c["Surface"],
                            indicatorbackground=c["Control"], indicatorforeground=c["TextPrimary"],
                            padding=(px(2), 0))
            style.map(name, foreground=[("disabled", c["TextDisabled"]), ("focus", c["Accent"]),
                                       ("active", c["Accent"])],
                      indicatorbackground=[("selected", c["Accent"])])

        self.quiet_check_images = tuple(self.quiet_check_image(selected) for selected in (False, True))
        off, on = self.quiet_check_images
        style.element_create("Quiet.Checkbutton.indicator", "image", off, ("selected", on), sticky="")
        style.layout("Quiet.TCheckbutton", [("Checkbutton.padding", {"sticky": "nsew", "children": [
            ("Quiet.Checkbutton.indicator", {"side": "left", "sticky": ""}),
            ("Checkbutton.focus", {"side": "left", "sticky": "w", "children": [
                ("Checkbutton.label", {"sticky": "nsew"}),
            ]}),
        ]})])
        style.configure("Quiet.TCheckbutton", font=self.font(), foreground=c["TextSecondary"],
                        background=c["Surface"], padding=(px(3), px(5)))
        style.map("Quiet.TCheckbutton", foreground=[("disabled", c["TextDisabled"]),
                                                   ("active", c["TextPrimary"])])

    def quiet_check_image(self, selected):
        c, px = self.palette, self.px
        width, height = px(23), px(16)
        image = Image.new("RGBA", (width * 3, height * 3))
        draw = ImageDraw.Draw(image)

        def point(x, y):
            return x * height * 3 // 16, y * height * 3 // 16

        draw.rounded_rectangle((1, 1, height * 3 - 2, height * 3 - 2), radius=px(4) * 3,
                               fill=c["Accent"] if selected else c["Surface"],
                               outline=c["Accent"] if selected else c["TextSecondary"], width=3)
        if selected:
            draw.line((point(3, 8), point(7, 12), point(13, 5)), fill=c["Surface"],
                      width=px(2) * 3, joint="curve")
        return ImageTk.PhotoImage(image.resize((width, height), Image.Resampling.LANCZOS), master=self.window)

    def range_and_scroll(self):
        c, px, style = self.palette, self.px, self.style
        name = "Design.Horizontal.TScale"
        thumb = px(self.dimensions["sliderThumb"])
        style.configure(name, background=c["Accent"], troughcolor=c["Border"], sliderlength=thumb,
                        sliderthickness=thumb, borderwidth=0, relief="flat")
        style.map(name, background=[("disabled", c["TextDisabled"]), ("pressed", self.accent_press),
                                    ("active", self.accent_hover)])
        for orient, side in (("Vertical", "ns"), ("Horizontal", "ew")):
            prefix = f"{orient}.Scrollbar"
            name = f"Design.{orient}.TScrollbar"
            style.layout(name, [(prefix + ".trough", {"sticky": "nsew", "children": [
                (prefix + ".thumb", {"expand": 1, "sticky": side})
            ]})])
            style.configure(name, background=self.scrollbar_color, troughcolor=c["Surface"],
                            bordercolor=c["Surface"], lightcolor=self.scrollbar_color,
                            darkcolor=self.scrollbar_color, borderwidth=0, relief="flat",
                            arrowsize=px(self.dimensions["scrollbar"]))
            style.map(name, background=[("active", c["TextSecondary"])])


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

    for orient in ("Horizontal", "Vertical"):
        role = f"Strip.{orient}.TScrollbar"
        style.configure(role, background=MINT_ACCENT, troughcolor=palette.border if palette.light else "#404f4e",
                        gripcolor="#396a58")
        style.map(role, background=[("active", "#a4e5c6")])

    style.configure("TButton", background=palette.control)
    style.configure("Accent.TButton", background=palette.selected)
    style.configure("Outline.TButton", background=palette.surface, foreground=palette.accent,
                    bordercolor=palette.accent)
    style.map("Outline.TButton",
              background=[("disabled", palette.control), ("pressed", palette.selected), ("active", palette.hover)],
              bordercolor=[("disabled", palette.border), ("!disabled", palette.accent)])
    for role in ("Ghost.TButton", "Icon.TButton", "Design.Section.TButton"):
        style.configure(role, background=palette.surface)
    style.configure("TFrame", background=palette.surface)
    style.configure("TLabel", background=palette.surface)
    style.configure("Muted.TLabel", foreground=palette.muted, font=components.font("metadata"))
    style.configure("Section.TLabel", font=components.font("panel", "bold"))
    style.configure("SettingsTitle.TLabel", font=components.font("page", "bold"))
    style.configure("Title.TLabel", font=components.font("app", "bold"))
    icon_font = ("Segoe MDL2 Assets", -px(DIMENSIONS["icon"]))
    style.configure("Nav.Icon.TButton", background=palette.surface, bordercolor=palette.surface,
                    font=icon_font, padding=components.control_padding(icon_font, 0))
    style.map("Nav.Icon.TButton", **style.map("Design.Icon.TButton"))
    style.configure("Browser.Treeview", background=palette.surface, fieldbackground=palette.surface,
                    foreground=palette.muted, rowheight=px(26))
    style.map("Browser.Treeview", background=[("selected", palette.selected)], foreground=[("selected", palette.accent)])
    style.configure("Viewport.TFrame", background=palette.border)
    style.configure("Active.Viewport.TFrame", background=palette.accent)
    style.configure("TSpinbox", fieldbackground=palette.control, foreground=palette.text, insertcolor=palette.text)
    style.configure("TCombobox", fieldbackground=palette.control, foreground=palette.text)
    style.map("TCombobox", fieldbackground=[("readonly", palette.control)], foreground=[("readonly", palette.text)])
    for role in ("Scene.TButton", "Scene.Primary.TButton", "Scene.Ghost.TButton"):
        scene_font = ("Segoe UI", -px(12))
        style.configure(role, font=scene_font, padding=components.control_padding(scene_font, 4))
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
            fill = c[{"normal": "Surface", "hover": "Hover", "selected": "SelectedBackground",
                      "folder": "Hover", "folder_hover": "Control"}[state]]
            edge = c["Accent"] if state == "selected" else c["Border"] if state.startswith("folder") else None
            raster = styles.rounded(width, height, styles.dimensions["radius"], fill, edge)
            self.images[state] = ImageTk.PhotoImage(raster, master=self.canvas)
        return self.images[state]
