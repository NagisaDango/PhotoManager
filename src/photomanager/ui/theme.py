"""Shared colors for controls and image workspaces."""
from dataclasses import dataclass


@dataclass(frozen=True)
class Palette:
    background: str
    surface: str
    control: str
    hover: str
    border: str
    text: str
    muted: str
    disabled: str
    accent: str
    selected: str
    scrollbar: str
    light: bool = False


CANVAS = "#17191b"
RATING = "#e9b85d"
REFERENCE = "#649cf5"
ERROR = "#ef6675"
CANVAS_TEXT = "#e7e9ec"

THEMES = {
    "石墨编辑": Palette("#111315", "#1b1e22", "#262a2f", "#30363d", "#353a40",
                       "#e7e9ec", "#9299a1", "#626970", "#80d5ae", "#293b34", "#454a50"),
    "影院暗室": Palette("#101113", "#191b1d", "#232528", "#303337", "#373a3e",
                       "#edf1ef", "#acb3b0", "#737a78", "#7ad7ab", "#263d33", "#50565a"),
    "浅色工作室": Palette("#f2f3f6", "#ffffff", "#e8ebef", "#dce1e7", "#c6ccd5",
                         "#1c2531", "#526171", "#737e8c", "#146ac3", "#d6e8fe", "#a6aeb8", True),
}


# Logical pixels from the V2 visual reference. Runtime themes are self-contained.
TYPOGRAPHY = {'family': 'Segoe UI, Microsoft YaHei UI, sans-serif', 'app': 20, 'page': 22, 'navigation': 14, 'panel': 14, 'body': 13, 'filename': 12, 'metadata': 11}
DIMENSIONS = {'navigation': 48, 'toolbar': 42, 'button': 32, 'icon': 16, 'radius': 4, 'sliderTrack': 4, 'sliderThumb': 12, 'scrollbar': 7, 'panelPadding': 12, 'pagePadding': 16, 'gap': 8, 'rightPanel': 320}


def design_tokens(palette):
    colors = {
        "Background": palette.background,
        "Surface": palette.surface,
        "Canvas": palette.background if palette.light else CANVAS,
        "Control": palette.control,
        "Hover": palette.hover,
        "Border": palette.border,
        "Accent": palette.accent,
        "SelectedBackground": palette.selected,
        "TextPrimary": palette.text,
        "TextSecondary": palette.muted,
        "TextDisabled": palette.disabled,
        "Rating": RATING,
        "ReferenceFrame": REFERENCE,
        "Error": ERROR,
    }
    return {"colors": colors, "typography": TYPOGRAPHY, "dimensions": DIMENSIONS,
            "light": palette.light, "scrollbar": palette.scrollbar}
