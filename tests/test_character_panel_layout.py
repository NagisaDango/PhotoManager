"""Geometry regression coverage for the independently scrolling cutout panes."""
import _tkinter
import tkinter as tk
from tkinter import ttk
from types import SimpleNamespace
import unittest

from PIL import Image

from photomanager.registration.character_panel import CharacterPanel
from photomanager.ui.component_styles import apply_component_theme
from photomanager.ui.dock import DockedWorkspace
from photomanager.ui.theme import THEMES


def settle(root):
    for _ in range(10000):
        if not root.tk.dooneevent(_tkinter.ALL_EVENTS | _tkinter.DONT_WAIT):
            return
    raise AssertionError("Tk geometry did not settle")


class CharacterPanelLayoutTest(unittest.TestCase):
    def test_stacked_panes_split_evenly_and_scroll_independently(self):
        root = tk.Tk()
        self.addCleanup(root.destroy)
        root.geometry("1100x850")
        apply_component_theme(root, THEMES["影院暗室"])
        dock = DockedWorkspace(root, {"test": {"right": 350}}, name="调整参数")
        dock.pack(fill="both", expand=True)
        dock.set_mode("test", "right")
        preview = tk.Canvas(dock.preview)
        preview.pack()
        editor = SimpleNamespace(window=root, dock=dock, canvas=preview, _schedule=lambda: None)
        panel = CharacterPanel(editor, dock.controls, Image.new("RGB", (32, 32)), None)
        dock.controls.columnconfigure(0, weight=1)
        dock.controls.rowconfigure(0, weight=1)
        dock.set_outer_scroll(False)
        panel.frame.grid(sticky="nsew")
        settle(root)

        self.assertEqual(panel.layout_mode, "stacked")
        self.assertLessEqual(abs(panel.layer_view.winfo_height() - panel.props_view.winfo_height()), 1)
        self.assertEqual(panel.layer_view.winfo_rooty() + panel.layer_view.winfo_height(),
                         panel.splitter.winfo_rooty())
        self.assertEqual(panel.splitter.winfo_rooty() + panel.splitter.winfo_height(),
                         panel.props_view.winfo_rooty())

        line = panel.splitter.coords(panel.splitter_line)
        grip = panel.splitter.coords(panel.splitter_grip)
        self.assertEqual(line[1], panel.splitter.winfo_height() / 2)
        self.assertEqual((grip[0] + grip[2]) / 2, panel.splitter.winfo_width() / 2)
        palette = root.component_styles.palette
        self.assertEqual(panel.splitter.itemcget(panel.splitter_grip, "fill"), palette["TextSecondary"])
        panel.highlight_splitter(True)
        self.assertEqual(panel.splitter.itemcget(panel.splitter_grip, "fill"), palette["Accent"])
        panel.highlight_splitter(False)

        for extreme, pane in ((1, panel.layer_scroll), (10000, panel.props_scroll)):
            panel.layer_height = extreme
            panel.queue_viewport_resize()
            settle(root)
            self.assertEqual(pane.yview(), (0.0, 1.0))

        panel.layer_height = None
        for index in range(40):
            ttk.Label(panel.layers, text=str(index)).pack()
        settle(root)
        self.assertLess(panel.layer_scroll.yview()[1], 1.0)
        self.assertEqual(panel.props_scroll.yview(), (0.0, 1.0))
        self.assertTrue(any(widget.winfo_ismapped() for widget in panel.layer_scroll.winfo_children()
                            if widget is not panel.left))
        self.assertFalse(dock.scrollbar.winfo_ismapped())
        self.assertEqual(dock.scroller.yview(), (0.0, 1.0))

        for index in range(40):
            ttk.Label(panel.props, text=str(index)).pack()
        settle(root)
        self.assertLess(panel.props_scroll.yview()[1], 1.0)
        panel.props_scroll.yview_moveto(0.5)
        settle(root)
        self.assertGreater(panel.props_scroll.yview()[0], 0.0)
        self.assertEqual(panel.layer_scroll.yview()[0], 0.0)
