"""Regression coverage for shared controls on contrasting parent surfaces."""
import tkinter as tk
from tkinter import ttk
import unittest

from photomanager.ui.component_styles import apply_component_theme
from photomanager.ui.controls import RoundedAction, SegmentedSwitch, ToggleSwitch
from photomanager.ui.drawn_controls import CanvasScale, slider_input
from photomanager.ui.theme import THEMES


class ControlSurfaceTest(unittest.TestCase):
    def test_controls_follow_the_parent_surface_without_hiding_their_drawing(self):
        root = tk.Tk()
        self.addCleanup(root.destroy)
        root.withdraw()
        dark, light = THEMES.values()
        styles = apply_component_theme(root, dark)
        for parent, background in (
            (ttk.Frame(root), styles.palette["Surface"]),
            (ttk.Frame(root, style="Notice.TFrame"), styles.palette["Control"]),
            (tk.Frame(root, background="#57636a"), "#57636a"),
        ):
            with self.subTest(background=background):
                value = tk.BooleanVar(parent)
                toggle = ToggleSwitch(parent, value)
                slider = CanvasScale(parent)
                paired_slider, entry = slider_input(parent, tk.StringVar(parent, value="40"),
                                                    from_=0, to=100)
                button = RoundedAction(parent, text="返回", style="Ghost.TButton")
                segments = SegmentedSwitch(parent, ("A", "B"), lambda _: None)
                for widget in (slider, paired_slider, entry, toggle, button, segments):
                    self.assertEqual(widget.cget("background"), background)
                self.assertEqual(button.itemcget(button.shape, "fill"), "")
                self.assertEqual(slider.itemcget(slider.rail, "fill"), styles.palette["SliderTrack"])
                toggle.invoke()
                self.assertEqual(toggle.itemcget(toggle.shape, "fill"), "")
                track = toggle.find_withtag("toggle")[0]
                self.assertEqual(toggle.itemcget(track, "fill"), styles.palette["Accent"])

        parent = ttk.Frame(root, style="Notice.TFrame")
        slider = CanvasScale(parent)
        styles = apply_component_theme(root, light)
        slider.refresh()
        self.assertEqual(slider.cget("background"), styles.palette["Control"])
