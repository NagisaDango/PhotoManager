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
MINT_ACCENT = "#7ad7ab"
DARK_COMPONENT_COLORS = {
    "Pressed": "#41464b", "PrimaryText": "#17372a", "PrimaryHover": "#98e3bd",
    "PrimaryPressed": "#5db98e", "SegmentTrack": "#222528", "SliderTrack": "#3b4043",
    "SliderZero": "#777777", "SwitchOff": "#44494d", "SwitchThumb": "#dce0e2",
    "Menu": "#292d30", "MenuBorder": "#41464b", "ScrollTrack": "#40504e",
    "ScrollGrip": "#37675a",
}
# V0.3 corner radii in logical pixels.
RADIUS_NONE = 0
RADIUS_XS = 3
RADIUS_SM = 6
RADIUS_MD = 8
RADIUS_LG = 10
RADIUS_DIALOG = 12
RADIUS_FULL = 999

SEGMENT_HEIGHT, SEGMENT_INSET, SEGMENT_GAP = 34, 2, 2
SWITCH_WIDTH, SWITCH_HEIGHT, SWITCH_THUMB, SWITCH_INSET = 34, 18, 12, 3
SLIDER_HEIGHT = 22
SLIDER_INPUT_WIDTH = 72
COMPACT_HEIGHT = 28
CONTROL_BORDER = 1
MENU_ROW_HEIGHT = 30
MENU_PADDING = 4
SPLITTER_WIDTH = 8
SCROLLBAR_WIDTH = 12
ICON_STROKE = 1.7

THEMES = {
    "影院暗室": Palette("#191b1d", "#191b1d", "#232528", "#303337", "#393d40",
                       "#e7e9ec", "#92999f", "#737a78", MINT_ACCENT, "#263d33", MINT_ACCENT),
    "浅色工作室": Palette("#f2f3f6", "#ffffff", "#e8ebef", "#dce1e7", "#c6ccd5",
                         "#1c2531", "#526171", "#737e8c", "#146ac3", "#d6e8fe", "#a6aeb8", True),
}


# Runtime typography and dimensions in logical pixels.
TYPOGRAPHY = {'family': 'Segoe UI, Microsoft YaHei UI, sans-serif', 'app': 20, 'page': 20, 'navigation': 13, 'panel': 13, 'body': 13, 'filename': 12, 'metadata': 12}
DIMENSIONS = {'navigation': 48, 'toolbar': 42, 'button': 32, 'icon': 18, 'radius': RADIUS_SM, 'sliderTrack': 4, 'sliderThumb': 12, 'scrollbar': SCROLLBAR_WIDTH, 'panelPadding': 12, 'pagePadding': 16, 'gap': 8, 'rightPanel': 320}


def design_tokens(palette):
    colors = {
        "Background": palette.background,
        "Surface": palette.surface,
        "Canvas": palette.background if palette.light else CANVAS,
        "Control": palette.control,
        "Hover": palette.hover,
        "Border": palette.border,
        "Accent": palette.accent,
        "Focus": palette.accent,
        "SelectedBackground": palette.selected,
        "TextPrimary": palette.text,
        "TextSecondary": palette.muted,
        "TextDisabled": palette.disabled,
        "Rating": RATING,
        "ReferenceFrame": REFERENCE,
        "Error": ERROR,
    }
    colors.update(DARK_COMPONENT_COLORS if not palette.light else {
        "Pressed": palette.selected, "PrimaryText": "#ffffff", "PrimaryHover": "#2479d2",
        "PrimaryPressed": "#0f58a5", "SegmentTrack": palette.control, "SliderTrack": palette.border,
        "SliderZero": palette.muted, "SwitchOff": palette.border, "SwitchThumb": palette.text,
        "Menu": palette.control, "MenuBorder": palette.border, "ScrollTrack": palette.border,
        "ScrollGrip": palette.surface,
    })
    return {"colors": colors, "typography": TYPOGRAPHY, "dimensions": DIMENSIONS,
            "light": palette.light, "scrollbar": palette.scrollbar}
