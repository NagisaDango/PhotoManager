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
                       "#e7e9ec", "#a3aab2", "#727982", "#80d5ae", "#293b34", "#555b63"),
    "影院暗室": Palette("#101113", "#191b1d", "#232528", "#303337", "#373a3e",
                       "#edf1ef", "#acb3b0", "#737a78", "#7ad7ab", "#263d33", "#50565a"),
    "浅色工作室": Palette("#f2f3f6", "#ffffff", "#e8ebef", "#dce1e7", "#c6ccd5",
                         "#1c2531", "#526171", "#737e8c", "#146ac3", "#d6e8fe", "#a6aeb8", True),
}


def configure_buttons(style, palette, padding):
    style.configure("TButton", background=palette.control, foreground=palette.text,
                    padding=padding, relief="flat", borderwidth=1)
    style.map("TButton",
              background=[("disabled", palette.surface), ("pressed", palette.selected),
                          ("selected", palette.selected), ("active", palette.hover)],
              foreground=[("disabled", palette.disabled)],
              bordercolor=[("focus", palette.accent), ("!focus", palette.border)])
    style.configure("Accent.TButton", background=palette.selected, foreground=palette.text)
    style.configure("Primary.TButton", background=palette.accent,
                    foreground="#ffffff" if palette.light else "#111315")
    style.map("Primary.TButton",
              background=[("disabled", palette.surface), ("pressed", palette.accent),
                          ("active", palette.accent)],
              foreground=[("disabled", palette.disabled)])
