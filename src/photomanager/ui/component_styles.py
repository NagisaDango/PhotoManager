"""Namespaced Tk elements for the visual design system."""
import tkinter as tk
from tkinter import font, ttk

from PIL import Image, ImageDraw, ImageTk

from .dpi import layout_pixels
from .theme import CANVAS, CANVAS_TEXT, DARK_COMPONENT_COLORS, RADIUS_DIALOG, RADIUS_MD, RADIUS_SM, RADIUS_XS, SPLITTER_WIDTH, design_tokens


class SurfaceCanvas(tk.Canvas):
    """Use the containing surface behind a control's drawing.

    Tk canvases are opaque child windows. Resolve the enclosing widget's actual
    background so solid parent surfaces remain visually continuous at the edges.
    """

    def __init__(self, parent, **options):
        super().__init__(parent, **options)
        self.surface_style = ttk.Style(self)
        self.bind("<Map>", self.sync_parent_surface, add=True)

    def sync_parent_surface(self, _=None):
        parent = self.master
        while parent is not None:
            options = parent.keys()
            background = parent.cget("background") if "background" in options else ""
            if not background and isinstance(parent, ttk.Widget):
                role = parent.cget("style") or parent.winfo_class()
                background = self.surface_style.lookup(role, "background", parent.state())
            if background:
                if background != self.cget("background"):
                    tk.Canvas.configure(self, background=background)
                return
            parent = parent.master


class ComponentStyles:
    """Style native ttk elements and provide rounded artwork for photo cards."""

    def __init__(self, window, tokens):
        self.style = ttk.Style(window)
        self.window = window
        self.indicator_images = {}
        self.surface_images = []
        self.palette = tokens["colors"]
        self.px = layout_pixels(self.window)
        self.dimensions = tokens["dimensions"]
        self.type = tokens["typography"]
        self.light = tokens.get("light", False)
        self.accent_hover = self.palette.get("PrimaryHover", DARK_COMPONENT_COLORS["PrimaryHover"])
        self.accent_press = self.palette.get("PrimaryPressed", DARK_COMPONENT_COLORS["PrimaryPressed"])
        self.install()
        self.window.component_styles = self

    def font(self, role="body", weight=None):
        return self.type["family"].split(",")[0], -max(1, self.px(self.type[role])), weight or self.type.get("weight", "normal")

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

    def surface_element(self, name, radius, surfaces):
        """Create a stateful, stretchable Tk element with fixed-size corners."""
        padding = self.px(radius)+1
        side = 2*radius+4
        images = [(state, ImageTk.PhotoImage(self.rounded(side, side, radius, fill, edge), master=self.window))
                  for state, fill, edge in surfaces]
        self.surface_images.extend(image for _, image in images)
        self.style.element_create(name, "image", images[0][1], *images[1:],
                                  border=padding, padding=1, sticky="nsew")
        return name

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
        style.configure("TSeparator", background=c["Border"])
        style.configure("Design.TSeparator", background=c["Border"])
        style.configure("Tooltip.TLabel", background=c["Hover"], foreground=c["TextPrimary"],
                        bordercolor=c.get("MenuBorder", c["Border"]))
        for name, radius, fill in (
            ("Menu", RADIUS_MD, c.get("Menu", c["Control"])),
            ("Tooltip", RADIUS_SM, c["Hover"]),
            ("Dialog", RADIUS_DIALOG, c["Control"]),
        ):
            element = self.surface_element(f"Design.{name}.surface", radius,
                                           [("", fill, c.get("MenuBorder", c["Border"]))])
            style.layout(f"{name}.TFrame", [(element, {"sticky": "nsew"})])
            style.configure(f"{name}.TFrame", background=fill)
        style.configure("TPanedwindow", background=c["Background"], sashwidth=px(SPLITTER_WIDTH))
        for orientation in ("Horizontal", "Vertical"):
            style.configure(f"{orientation}.TProgressbar", thickness=px(5), borderwidth=0,
                            background=c["Accent"], troughcolor=c["Border"],
                            lightcolor=c["Accent"], darkcolor=c["Accent"])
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
        for role in ("Button", "Primary", "Ghost", "Icon", "MenuSelected", "Danger", "Menu", "Section", "Tab"):
            primary = role == "Primary"
            quiet = role in ("Ghost", "Icon", "Danger", "Menu", "Section", "Tab")
            tab = role == "Tab"
            selected = role == "MenuSelected"
            face = self.font("navigation" if tab else "panel" if role == "Section" else "body",
                             "bold" if primary or role == "Section" else None)
            icon = role == "Icon"
            if icon:
                face = ("Segoe UI Symbol", -self.px(self.dimensions["icon"]))
            fill = c["Surface"] if quiet else c["Accent"] if primary else c["SelectedBackground"] if selected else c["Control"]
            fill = c.get("Menu", c["Control"]) if role == "Menu" else fill
            edge = fill if quiet or primary or selected else c["Border"]
            ink = c.get("PrimaryText", "#17372a") if primary else (
                c["Accent"] if selected else c["TextSecondary"] if tab else c["TextPrimary"])
            inset = {"Tab": 20, "Icon": 0, "Section": 0}.get(role, 12)
            if role == "Danger":
                ink = c["Error"]
            padding = self.control_padding(face, inset, "navigation" if tab else "button")
            name = f"Design.{role}.TButton"
            style.configure(name, font=face, foreground=ink, background=fill, bordercolor=edge,
                            lightcolor=edge, darkcolor=edge, relief="flat", borderwidth=self.px(1), width=0,
                            anchor="w" if role in ("Section", "Menu") else "center",
                            transparentnormal=quiet,
                            padding=padding)
            active = self.accent_hover if primary else c["Hover"]
            down = self.accent_press if primary else c.get("Pressed", c["SelectedBackground"])
            disabled = c["Surface"] if quiet else c["Control"]
            order = ("disabled", "pressed", "active", "focus", "selected")
            defaults = {
                "background": {"disabled": disabled, "pressed": down, "active": active, "selected": c["SelectedBackground"]},
                "foreground": {"disabled": c["TextDisabled"], "selected": c["Accent"]},
                "bordercolor": {"disabled": disabled, "focus": c.get("Focus", c["Accent"]), "selected": c["Accent"],
                                "active": active if quiet or primary else c["Border"]},
            }
            maps = {part: [(state, fallback[state]) for state in order if state in fallback]
                    for part, fallback in defaults.items()}
            border = self.surface_element(
                f"Design.{role}.border", RADIUS_SM, [
                    ("", fill, edge),
                    ("disabled", disabled, disabled),
                    ("pressed focus", down, c.get("Focus", c["Accent"])),
                    ("pressed", down, edge),
                    ("active focus", active, c.get("Focus", c["Accent"])),
                    ("active", active, active if quiet or primary else c["Border"]),
                    ("focus", fill, c.get("Focus", c["Accent"])),
                    ("selected", c["SelectedBackground"], c["Accent"]),
                ])
            style.layout(name, [(border, {"sticky": "nsew", "children": [
                ("Button.padding", {"sticky": "nsew", "children": [("Button.label", {"sticky": "nsew"})]}),
            ]})])
            style.map(name, **maps, lightcolor=maps["bordercolor"], darkcolor=maps["bordercolor"])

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
        field = self.surface_element("Design.Entry.field", RADIUS_SM, [
            ("", c["Control"], c["Border"]), ("disabled", c["Surface"], c["Border"]),
            ("focus", c["Control"], c.get("Focus", c["Accent"])),
        ])
        style.layout("Design.TEntry", [(field, {"sticky": "nsew", "children": [
            ("Entry.padding", {"sticky": "nsew", "children": [("Entry.textarea", {"sticky": "nsew"})]}),
        ]})])
        for widget in ("TSpinbox", "TCombobox"):
            original = style.layout(widget)

            def replace_field(nodes):
                return [(field if name.endswith(".field") else name,
                         {**options, **({"children": replace_field(options["children"])}
                                       if "children" in options else {})}) for name, options in nodes]

            style.layout(widget, replace_field(original))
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

        states = ("normal", "selected", "alternate", "disabled", "disabled selected", "disabled alternate")
        for widget in ("Checkbutton", "Radiobutton"):
            pictures = [self.indicator_image(widget, state) for state in states]
            element = f"Design.{widget}.indicator"
            images = tuple(ImageTk.PhotoImage(picture, master=self.window) for picture in pictures)
            self.indicator_images[widget] = images
            style.element_create(element, "image", images[0],
                                 *zip(reversed(states[1:]), reversed(images[1:])), sticky="")
            style.layout(f"Design.T{widget}", [(f"{widget}.padding", {"sticky": "nsew", "children": [
                (element, {"side": "left", "sticky": ""}),
                (f"{widget}.focus", {"side": "left", "sticky": "w", "children": [
                    (f"{widget}.label", {"sticky": "nsew"}),
                ]}),
            ]})])
        style.layout("Quiet.TCheckbutton", style.layout("Design.TCheckbutton"))
        style.configure("Quiet.TCheckbutton", font=self.font(), foreground=c["TextSecondary"],
                        background=c["Surface"], padding=(px(3), px(5)))
        style.map("Quiet.TCheckbutton", foreground=[("disabled", c["TextDisabled"]),
                                                   ("active", c["TextPrimary"])])

    def indicator_image(self, widget, state):
        c, px = self.palette, self.px
        radio = widget == "Radiobutton"
        height = px(15)
        width = height + px(7)
        image = Image.new("RGBA", (width * 3, height * 3))
        draw = ImageDraw.Draw(image)
        selected = "selected" in state
        mixed = "alternate" in state and not radio
        enabled_fill = c["Accent"]
        bounds = (1, 1, height * 3 - 2, height * 3 - 2)
        border = enabled_fill if selected or mixed else c["TextSecondary"] if radio else c["Border"]
        if radio:
            draw.ellipse(bounds, fill=c["Control"], outline=border, width=3)
            if selected:
                dot = height * 3 / 4
                draw.ellipse((dot, dot, 3*dot, 3*dot), fill=enabled_fill)
        else:
            draw.rounded_rectangle(bounds, radius=px(RADIUS_XS) * 3,
                                   fill=enabled_fill if selected or mixed else c["Control"],
                                   outline=border, width=3)
            points = (3, 8, 12, 8) if mixed else (3, 8, 7, 12, 13, 5)
            if selected or mixed:
                draw.line(tuple(n * height * 3 // 16 for n in points),
                          fill=c.get("PrimaryText", c["Surface"]),
                          width=px(2) * 3, joint="curve")
        if "disabled" in state:
            image.putalpha(image.getchannel("A").point(lambda value: round(value * .4)))
        return image.resize((width, height), Image.Resampling.LANCZOS)

    def range_and_scroll(self):
        c, px, style = self.palette, self.px, self.style
        name = "Design.Horizontal.TScale"
        thumb = px(self.dimensions["sliderThumb"])
        style.configure(name, background=c["Accent"], troughcolor=c.get("SliderTrack", c["Border"]), sliderlength=thumb,
                        sliderthickness=thumb, borderwidth=0, relief="flat")
        style.map(name, background=[("disabled", c["TextDisabled"]), ("pressed", self.accent_press),
                                    ("active", self.accent_hover)])
        for orient, side in (("Vertical", "ns"), ("Horizontal", "ew")):
            prefix = f"{orient}.Scrollbar"
            name = f"Design.{orient}.TScrollbar"
            style.layout(name, [(prefix + ".trough", {"sticky": "nsew", "children": [
                (prefix + ".thumb", {"expand": 1, "sticky": side})
            ]})])
            style.configure(name, background=c["Accent"], troughcolor=c.get("ScrollTrack", c["Border"]),
                            bordercolor=c["SelectedBackground"], lightcolor=c["Accent"],
                            darkcolor=c["Accent"], borderwidth=0, relief="flat",
                            arrowsize=px(self.dimensions["scrollbar"]))
            style.map(name, background=[("active", c["Accent"])])


def apply_component_theme(window, palette):
    """Use the same widget drawings as the gallery, keyed by monitor DPI and theme."""
    style = ttk.Style(window)
    themes = getattr(window, "component_themes", None)
    if themes is None:
        themes = window.component_themes = {}
    key = palette, layout_pixels(window)(100)
    tokens = design_tokens(palette)
    if key in themes:
        name, components = themes[key]
        if style.theme_use() != name:
            style.theme_use(name)
        window.component_styles = components
        return components
    else:
        name = f"photo-manager-{len(themes)}"
        style.theme_create(name, parent="clam")
        style.theme_use(name)
        components = ComponentStyles(window, tokens)
        themes[key] = name, components
    colors = components.palette
    px = components.px
    roles = {
        "TButton": "Design.Button.TButton",
        "Accent.TButton": "Design.MenuSelected.TButton",
        "Primary.TButton": "Design.Primary.TButton",
        "Ghost.TButton": "Design.Ghost.TButton",
        "Icon.TButton": "Design.Icon.TButton",
        "Danger.TButton": "Design.Danger.TButton",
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
        style.configure(f"Strip.{orient}.TScrollbar", gripcolor=colors["ScrollGrip"])
        style.layout(f"{orient}.TScrollbar", style.layout(f"Design.{orient}.TScrollbar"))
        style.configure(f"{orient}.TScrollbar", **style.configure(f"Design.{orient}.TScrollbar"))

    style.configure("Outline.TButton", background=colors["Surface"], foreground=colors["Accent"],
                    bordercolor=colors["Accent"])
    style.map("Outline.TButton",
              background=[("disabled", colors["Control"]), ("pressed", colors["SelectedBackground"]), ("active", colors["Hover"])],
              bordercolor=[("disabled", colors["Border"]), ("!disabled", colors["Accent"])])
    style.configure("TFrame", background=colors["Surface"])
    style.configure("TLabel", background=colors["Surface"])
    style.configure("Muted.TLabel", foreground=colors["TextSecondary"], font=components.font("metadata"))
    style.configure("Section.TLabel", font=components.font("panel", "bold"))
    style.configure("SettingsTitle.TLabel", font=components.font("page", "bold"))
    style.configure("Title.TLabel", font=components.font("app", "bold"))
    icon_font = ("Segoe MDL2 Assets", -px(components.dimensions["icon"]))
    style.configure("Nav.Icon.TButton", background=colors["Surface"], bordercolor=colors["Surface"],
                    font=icon_font, padding=components.control_padding(icon_font, 0))
    style.configure("Nav.Icon.TButton", background=style.lookup("Design.Icon.TButton", "background"))
    style.map("Nav.Icon.TButton", **style.map("Design.Icon.TButton"))
    style.configure("Browser.Treeview", background=colors["Surface"], fieldbackground=colors["Surface"],
                    foreground=colors["TextSecondary"], rowheight=px(26))
    style.map("Browser.Treeview", background=[("selected", colors["SelectedBackground"])], foreground=[("selected", colors["Accent"])])
    style.configure("Viewport.TFrame", background=colors["Border"])
    style.configure("Active.Viewport.TFrame", background=colors["Accent"])
    for role in ("TSpinbox", "TCombobox"):
        style.configure(role, padding=components.control_padding(components.font(), 6 if role == "TSpinbox" else 12),
                        bordercolor=colors["Border"], arrowsize=px(12),
                        fieldbackground=colors["Control"], foreground=colors["TextPrimary"],
                        insertcolor=colors["TextPrimary"])
    style.configure("TCombobox", fieldbackground=colors["Control"], foreground=colors["TextPrimary"])
    style.map("TCombobox", fieldbackground=[("readonly", colors["Control"])], foreground=[("readonly", colors["TextPrimary"])])
    for role in ("Scene.TButton", "Scene.Primary.TButton", "Scene.Ghost.TButton"):
        scene_font = ("Segoe UI", -px(12))
        style.configure(role, font=scene_font, padding=components.control_padding(scene_font, 4))
    return components


def canvas_colors(widget):
    components = getattr(widget._root(), "component_styles", None)
    if components is None:
        return CANVAS, CANVAS_TEXT
    text = components.palette["TextPrimary"] if components.light else CANVAS_TEXT
    return components.palette["Canvas"], text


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
            raster = styles.rounded(width, height, RADIUS_MD, fill, edge)
            self.images[state] = ImageTk.PhotoImage(raster, master=self.canvas)
        return self.images[state]
