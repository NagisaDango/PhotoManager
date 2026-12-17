"""Integration smoke test. Uses a private directory and generated images."""
import gc
import hashlib
import json
import sqlite3
import sys
import tempfile
import time
import tkinter as tk
import unittest
from concurrent.futures import ThreadPoolExecutor
from contextlib import closing
from argparse import Namespace
from pathlib import Path
from tkinter import ttk
from unittest.mock import patch

from PIL import Image, ImageDraw

from photomanager.ui import app as gui
from photomanager.registration import gui as registration
from photomanager.ui import color_picker, export_output, studio, viewer
from photomanager.domain.catalog import Catalog, Group
from photomanager.ui.controls import Choice, RoundedAction
from photomanager.ui.drawn_controls import CanvasScale, CanvasScrollbar
from photomanager.ui.badges import cover_raster, crown_raster
from photomanager.storage.thumbnails import ThumbnailCache
from photomanager.storage.ratings import RatingStore
from photomanager.registration.adjustments import DEFAULTS, drag_adjustment
from photomanager.registration import alignment_editor
from photomanager.registration.engine import run


def widgets(container):
    for widget in container.winfo_children():
        yield widget
        yield from widgets(widget)


def buttons(container, title):
    return [w for w in widgets(container) if isinstance(w, RoundedAction) and str(w.cget("text")) == title]


class WorkflowTest(unittest.TestCase):
    def test_hd_comparison_crops_non_widescreen_images_to_fill(self):
        for size in ((1920, 1031), (1800, 1080), (1600, 1000)):
            with self.subTest(size=size):
                frame = export_output.output_size(size, size[0], 0, "hd", reference_size=size)
                self.assertEqual(frame, (1920, 1080))
                with Image.new("RGB", size, "red") as screenshot, Image.new("RGB", size, "blue") as photo:
                    reference, real = export_output.frame_pair(screenshot, photo, frame, "左右", export_output.CROP)
                    with reference, real:
                        self.assertEqual(reference.size, frame)
                        self.assertEqual(real.size, frame)
                        self.assertEqual(reference.getpixel((0, 0)), (255, 0, 0, 255))
                        self.assertEqual(real.getpixel((0, 0)), (0, 0, 255, 255))

    def test_ratings_reload_and_follow_app_moves(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            database = root / "ratings.sqlite3"
            store = RatingStore(database)
            store.save(root, ["one.jpg", "two.jpg"], 4)
            store.save(root, ["one.jpg"], 0)
            reopened = RatingStore(database)
            self.assertEqual(reopened.load(root, {"one.jpg": 5, "three.jpg": 2}),
                             {"one.jpg": 0, "two.jpg": 4, "three.jpg": 2})
            reopened.move(root, {"two.jpg": "group/two.jpg"})
            self.assertEqual(reopened.load(root, {}),
                             {"one.jpg": 0, "group/two.jpg": 4, "three.jpg": 2})

    def test_layout_scales_card_and_strip_geometry_at_high_dpi(self):
        self.addCleanup(gc.collect)
        with tempfile.TemporaryDirectory() as folder:
            root = tk.Tk()
            root.attributes("-alpha", 0)
            previous_scaling = root.tk.call("tk", "scaling")
            root.tk.call("tk", "scaling", 2.0)
            with (patch.object(gui, "SETTINGS", Path(folder) / "settings.json"),
                  patch.object(gui.PhotoManager, "refresh")):
                app = gui.PhotoManager(root)
                try:
                    self.assertEqual((app.gallery.WIDTH, app.gallery.HEIGHT, app.gallery.GAP), (276, 264, 21))
                    parent = ttk.Frame(root)
                    parent.pack(fill="x")
                    strip = studio.PhotoStrip(app, parent, [], 0, lambda _: None, {}, "position")
                    self.assertEqual((strip.ITEM_WIDTH, strip.HEIGHT), (171, 159))
                    padding = root.tk.splitlist(ttk.Style(root).lookup("TButton", "padding"))
                    self.assertEqual(root.winfo_pixels(padding[0]), 18)
                    root.update()
                    button_width = app.browse_button.winfo_reqwidth()
                    with patch.object(gui, "window_dpi", return_value=192):
                        app.update_display_scale()
                        root.update()
                        self.assertEqual(app.layout_dpi, 192)
                        self.assertGreater(app.browse_button.winfo_reqwidth(), button_width)
                        self.assertEqual((app.gallery.WIDTH, app.gallery.HEIGHT), (368, 352))
                        self.assertEqual((strip.ITEM_WIDTH, strip.HEIGHT), (228, 212))
                finally:
                    root.tk.call("tk", "scaling", previous_scaling)
                    app.close()

    def test_reopen_last_folder_and_saved_group_record(self):
        self.addCleanup(gc.collect)
        with tempfile.TemporaryDirectory() as directory:
            base = Path(directory).resolve()
            photos = base / "照片"
            photos.mkdir()
            record = base / "已保存分组.json"
            with (patch.object(gui, "SETTINGS", base / "settings.json"),
                  patch.object(gui.PhotoManager, "refresh")):
                def open_app():
                    root = tk.Tk()
                    root.withdraw()
                    return gui.PhotoManager(root)

                app = open_app()
                try:
                    app.open_folder(photos)
                    app.organize()
                    group = Group("相册", ["scene.jpg"], "scene.jpg")
                    app.catalog.groups = [group]
                    app.catalog.assets = list(group.members)
                    app.open_tile(gui.Tile("g:" + group.id, group.name, kind="group"))
                    with patch.object(gui.filedialog, "asksaveasfilename", return_value=str(record)):
                        self.assertTrue(app.save_record())
                finally:
                    app.close()

                reopened = open_app()
                try:
                    self.assertEqual(reopened.directory, photos)
                    self.assertEqual(reopened.record, record)
                    self.assertEqual(reopened.mode, "organize")
                    self.assertEqual(reopened.group_id, group.id)
                    self.assertEqual(reopened.catalog.groups, [group])
                    reopened.catalog.groups[0].name = "未保存的更名"
                    reopened.dirty = True
                finally:
                    with patch.object(gui.messagebox, "askyesnocancel", return_value=False):
                        reopened.close()

                saved_only = open_app()
                try:
                    self.assertEqual(saved_only.catalog.groups[0].name, "相册")
                    saved_only.browse()
                finally:
                    saved_only.close()

                browse_only = open_app()
                try:
                    self.assertEqual(browse_only.directory, photos)
                    self.assertEqual(browse_only.mode, "browse")
                    self.assertEqual(browse_only.record, record)
                    browse_only.organize()
                    self.assertEqual(browse_only.group_id, group.id)
                finally:
                    browse_only.close()

                record.rename(base / "已移动.json")
                missing_record = open_app()
                try:
                    self.assertEqual(missing_record.directory, photos)
                    self.assertEqual(missing_record.mode, "browse")
                    self.assertIsNone(missing_record.catalog)
                    self.assertIsNone(missing_record.record)
                finally:
                    missing_record.close()

    def test_thumbnail_survives_restart_and_regenerates_after_file_change(self):
        with tempfile.TemporaryDirectory() as directory:
            base = Path(directory)
            path = base / "original.png"
            database = base / "cache" / "thumbnails.sqlite3"
            Image.new("RGB", (500, 360), "red").save(path)
            first = ThumbnailCache(database).get(path)
            self.assertTrue(database.is_file())
            with patch("photomanager.storage.thumbnails.decode_thumbnail", side_effect=AssertionError("Original decoded again")):
                saved = ThumbnailCache(database).get(path)
            self.assertEqual(first.size, saved.size)
            self.assertGreater(saved.getpixel((0, 0))[0], 240)
            Image.new("RGB", (620, 340), "blue").save(path)
            updated = ThumbnailCache(database).get(path)
            self.assertNotEqual(updated.size, first.size)
            self.assertGreater(updated.getpixel((0, 0))[2], 240)

    def test_preview_cache_reuses_jobs_until_image_changes(self):
        with tempfile.TemporaryDirectory() as directory, ThreadPoolExecutor() as pool:
            path = Path(directory) / "photo.jpg"
            path.write_bytes(b"first")
            cache = studio.PreviewCache(pool)
            job = cache.request("strip", (path,), lambda: path.read_bytes())
            self.assertIs(job, cache.request("strip", (path,), lambda: None))
            self.assertEqual(job.result(timeout=2), b"first")
            path.write_bytes(b"updated")
            updated = cache.request("strip", (path,), lambda: path.read_bytes())
            self.assertIsNot(updated, job)
            self.assertEqual(updated.result(timeout=2), b"updated")

    def test_original_comparison_keeps_portrait_and_screenshot_content(self):
        with tempfile.TemporaryDirectory() as folder:
            root = Path(folder)
            photo, reference = root / "portrait.jpg", root / "reference.png"
            exif = Image.Exif()
            exif[274] = 6
            Image.new("RGB", (600, 400), "blue").save(photo, exif=exif)
            screenshot = Image.new("RGB", (600, 400), "green")
            ImageDraw.Draw(screenshot).rectangle((500, 0, 599, 399), fill="red")
            screenshot.save(reference)
            catalog = Catalog(root, assets=[photo.name, "unpaired.jpg"],
                              references={photo.name: str(reference)})
            items = studio.comparison_items(catalog)
            self.assertEqual(list(items), [photo.name])
            pair = items[photo.name][0]
            native_size, _ = studio.comparison_preview(pair)
            self.assertEqual(native_size, (400, 600))

            path = studio.export_comparison(pair, root, "左右", .5, border_percent=0)
            with Image.open(path) as exported:
                self.assertEqual(exported.size, (800, 600))
                self.assertEqual(exported.getpixel((10, 300)), (0, 128, 0))
                self.assertEqual(exported.getpixel((390, 300)), (255, 0, 0))

    def test_export_resolution_and_border(self):
        with tempfile.TemporaryDirectory() as directory:
            base = Path(directory)
            reference = base / "scene.png"
            photo = base / "photo.png"
            Image.new("RGB", (320, 240), "white").save(reference)
            Image.new("RGB", (320, 240), "blue").save(photo)
            values = {"translate_x": 0, "translate_y": 0, "rotation": 0, "scale": 200,
                      "perspective_x": 0, "perspective_y": 0}
            shape = [[1, 0, 0], [0, 1, 0], [0, 0, 1]]
            for native_crop, expected in ((False, (320, 240)), (True, (160, 120))):
                output = base / str(native_crop)
                self.assertEqual(run(Namespace(reference=reference, photo=photo, mode="similarity",
                    config=registration.CONFIG, output=output, export_scale=1, points=None, holdout=None,
                    manual_points=[], native_crop=native_crop,
                    absolute_adjustments={"similarity": {"values": values, "shape": shape}})), 0)
                warped = output / "similarity/warped.png"
                with Image.open(warped) as result:
                    self.assertEqual(result.size, expected)
                ref, adjusted = studio.pair_images(dict(path=str(warped), reference=str(reference)), 1920)
                for layout in ("左右", "上下"):
                    combined = studio.composition(ref, adjusted, layout, border=7, color="#b9dcf6")
                    self.assertEqual(combined.getpixel((0, 0)), (185, 220, 246))
                    seam = (expected[0] + 7, 10) if layout == "左右" else (10, expected[1] + 7)
                    self.assertEqual(combined.getpixel(seam), (185, 220, 246))
            zoom_left = drag_adjustment(values, "s", (90, 0), (-90, -1), (0, 0), (300, 200), 1)
            zoom_right = drag_adjustment(values, "s", (90, 0), (-90, 1), (0, 0), (300, 200), 1)
            self.assertAlmostEqual(zoom_left["scale"], zoom_right["scale"])

    def test_first_drag_with_scale_key_already_held(self):
        root = tk.Tk()
        try:
            root.geometry("900x680")
            image = Image.new("RGB", (320, 180), "white")
            identity = [[1, 0, 0], [0, 1, 0], [0, 0, 1]]
            editor = alignment_editor.AlignmentEditor(
                root, image, image, {"default": (identity, "")},
                {"default": {"values": DEFAULTS, "shape": identity}}, inline=True,
            )
            editor.window.pack(fill="both", expand=True)
            root.update()
            if editor.pending is not None:
                editor.window.after_cancel(editor.pending)
                editor._render()
            editor.grid_enabled.set(True)
            x, y, width, height = editor.panel_bounds[-1]
            start_x, start_y = x + 3 * width // 4, y + height // 2
            self.assertFalse(editor.keys)
            with patch.object(alignment_editor, "get_key_state",
                              side_effect=lambda key: 0x8000 if key == ord("S") else 0):
                editor.canvas.event_generate("<ButtonPress-1>", x=start_x, y=start_y)
                self.assertIsNone(editor.grid_drag)
                editor.canvas.event_generate("<B1-Motion>", x=start_x + 20, y=start_y)
                editor.canvas.event_generate("<ButtonRelease-1>", x=start_x + 20, y=start_y)
            self.assertGreater(editor.values["scale"], DEFAULTS["scale"])
            self.assertEqual(editor.values["translate_x"], DEFAULTS["translate_x"])
        finally:
            root.destroy()

    def test_bordered_export_preserves_high_resolution_panels(self):
        with tempfile.TemporaryDirectory() as directory:
            base = Path(directory)
            reference_path, photo_path = base / "reference.png", base / "warped.png"
            size = (2048, 96)
            reference = Image.new("RGB", size, "white")
            photo = Image.new("RGB", size, "blue")
            reference.putpixel((2010, 40), (200, 100, 50))
            photo.putpixel((2010, 40), (50, 100, 200))
            reference.save(reference_path)
            photo.save(photo_path)
            transform = {"reference_to_export": [[1, 0, 0], [0, 1, 0], [0, 0, 1]]}
            photo_path.with_name("transform.json").write_text(json.dumps(transform), encoding="utf-8")
            item = {"reference": str(reference_path), "path": str(photo_path), "source": "original.jpg"}
            w, h = size
            for mode in ("上下", "左右"):
                for percent in (0, 20):
                    border = round(min(size) * percent / 100)
                    vertical = mode == "上下"
                    canvas_size = (w + 2*border, 2*h + 3*border) if vertical else (2*w + 3*border, h + 2*border)
                    x, y = (border, h + 2*border) if vertical else (w + 2*border, border)
                    path = studio.export_comparison(item, base / "output", mode, .5, border_percent=percent)
                    with Image.open(path) as result:
                        self.assertEqual(result.size, canvas_size)
                        self.assertEqual(result.crop((border, border, border + w, border + h)).tobytes(),
                                         reference.tobytes())
                        self.assertEqual(result.crop((x, y, x + w, y + h)).tobytes(), photo.tobytes())
                    small = studio.export_comparison(item, base / "output", mode, .5,
                                                     border_percent=percent, scale_percent=75)
                    with Image.open(small) as result:
                        self.assertEqual(result.size, tuple(round(n * .75) for n in canvas_size))
                full_hd = studio.export_comparison(item, base / "output", mode, .5,
                                                   border_percent=2, scale_percent=75, full_hd=True)
                with Image.open(full_hd) as result:
                    self.assertEqual(result.size, (1964, 2226) if vertical else (3906, 1124))
                    self.assertEqual(result.getpixel((22, 22)), (23, 25, 28))
                    self.assertEqual(result.getpixel((22 + 960, 22 + 540)), (255, 255, 255))
                    seam = (22, 22 + 1080) if vertical else (22 + 1920, 22)
                    self.assertEqual(result.getpixel(seam), (185, 220, 246))

    def test_viewer_navigation_uses_gallery_order_and_only_decodes_final_selection(self):
        self.addCleanup(gc.collect)
        with tempfile.TemporaryDirectory() as folder:
            base = Path(folder)
            paths = [base / name for name in ("second.jpg", "first.jpg", "third.jpg")]
            for path in paths:
                Image.new("RGB", (480, 320), "white").save(path)
            tiles = [gui.Tile(f"p:{path.name}", path.name, path=path) for path in paths]
            root = tk.Tk()
            root.attributes("-alpha", 0)
            with (patch.object(gui, "SETTINGS", base / "settings.json"),
                  patch.object(gui.PhotoManager, "refresh"),
                  patch.object(viewer, "full_photo", wraps=viewer.full_photo) as decode):
                app = gui.PhotoManager(root)

                def wait_for(condition, seconds=4):
                    deadline = time.monotonic() + seconds
                    while not condition() and time.monotonic() < deadline:
                        root.update()
                        time.sleep(.01)
                    self.assertTrue(condition())

                def click(canvas, x, y):
                    canvas.event_generate("<ButtonPress-1>", x=x, y=y)
                    canvas.event_generate("<ButtonRelease-1>", x=x, y=y)

                try:
                    app.preview_mode = "程序内"
                    for path in paths:
                        app.thumbnails.get(path)
                    app.gallery.set_sections([
                        ("group A", [gui.Tile("folder", "folder", kind="folder"), tiles[0]]),
                        ("group B", [tiles[1], tiles[2]]),
                    ])
                    app.open_tile(tiles[1])
                    active = app.inline_viewer
                    root.update()
                    self.assertEqual([tile.key for tile in active.photos], [tile.key for tile in tiles])
                    self.assertEqual(active.position.get(), "2 / 3")
                    self.assertFalse(app.float_photo_strip)
                    self.assertEqual(active.overlay.winfo_manager(), "pack")
                    self.assertEqual(active.filmstrip.strip.winfo_width(), active.window.winfo_width())
                    self.assertGreaterEqual(active.overlay.winfo_rooty(),
                                            active.canvas.winfo_rooty() + active.canvas.winfo_height())
                    size = active.viewport()
                    self.assertIs(active.strip_toggle.master, active.focus_check.master)
                    self.assertTrue(active.strip_toggle.instate(["selected"]))
                    active.strip_toggle.invoke()
                    root.update()
                    self.assertFalse(active.overlay.winfo_ismapped())
                    self.assertFalse(active.filmstrip.strip.winfo_ismapped())
                    self.assertFalse(active.position.winfo_ismapped())
                    self.assertFalse(active.slider.winfo_ismapped())
                    self.assertTrue(active.strip_toggle.winfo_ismapped())
                    self.assertGreater(active.viewport()[1], size[1])
                    active.strip_toggle.invoke()
                    root.update()
                    self.assertTrue(active.filmstrip.strip.winfo_ismapped())
                    self.assertEqual(active.viewport(), size)
                    wait_for(lambda: active.full_loaded)
                    self.assertEqual(active.image.size, (480, 320))
                    with patch.object(active.image, "resize", side_effect=AssertionError("100% must preserve source pixels")):
                        active.mode(True)
                    self.assertEqual((active.display.width(), active.display.height()), (480, 320))
                    active.mode(False)
                    active.details = ["ISO 100"]
                    active.draw()
                    self.assertEqual(active.info_display.width(),
                                     max(active.info_font.measure(text) for text in ("ISO 100", "480 × 320 像素")) + 24)
                    compact_height = active.info_display.height()
                    active.details = ["镜头 " + "测试名称 " * 12]
                    active.draw()
                    self.assertEqual(active.info_display.width(), 285)
                    self.assertGreater(active.info_display.height(), compact_height)
                    self.assertEqual(decode.call_count, 1)

                    click(active.canvas, 8, 60)
                    click(active.canvas, 8, 60)
                    self.assertEqual(active.position.get(), "1 / 3")
                    self.assertEqual(active.slider_index.get(), 0)
                    active.canvas.focus_force()
                    root.update()
                    active.canvas.event_generate("<KeyPress-Right>")
                    self.assertEqual(active.position.get(), "2 / 3")
                    click(active.canvas, active.canvas.winfo_width() - 8, 60)
                    click(active.canvas, active.canvas.winfo_width() - 8, 60)
                    self.assertEqual(active.position.get(), "3 / 3")
                    self.assertEqual(active.filmstrip.index, 2)

                    slider = active.slider
                    y = slider.winfo_height() // 2
                    slider.event_generate("<ButtonPress-1>", x=0, y=y)
                    wait_for(lambda: active.image is not None)
                    self.assertEqual(active.index, 0)
                    self.assertFalse(active.full_loaded)
                    self.assertLess(active.image.width, 480)
                    slider.event_generate("<B1-Motion>", x=slider.winfo_width() - 1, y=y)
                    wait_for(lambda: active.image is not None)
                    self.assertEqual(active.position.get(), "3 / 3")
                    end = time.monotonic() + .25
                    while time.monotonic() < end:
                        root.update()
                        time.sleep(.01)
                    self.assertEqual(decode.call_count, 1)
                    slider.event_generate("<ButtonRelease-1>", x=slider.winfo_width() - 1, y=y)
                    wait_for(lambda: active.full_loaded)
                    self.assertEqual(decode.call_count, 2)
                    self.assertEqual(decode.call_args.args[0], paths[2])
                    self.assertEqual(active.viewport(), size)

                    active.cancel_timer("fade_task")
                    active.fade_navigation()
                    wait_for(lambda: active.opacity == 0)
                    self.assertTrue(active.overlay.winfo_ismapped())
                    active.canvas.event_generate("<Motion>", x=200, y=100)
                    root.update()
                    self.assertGreater(active.opacity, 0)
                    self.assertEqual(active.viewport(), size)
                    click(active.filmstrip.strip, 15, 25)
                    self.assertEqual(active.position.get(), "1 / 3")
                    self.assertEqual(active.slider_index.get(), 0)
                    active.position.delete(0, "end")
                    active.position.insert(0, "2")
                    active.position.editor.event_generate("<FocusOut>")
                    self.assertEqual(active.position.get(), "2 / 3")
                    self.assertEqual(active.slider_index.get(), 1)
                    self.assertEqual(active.filmstrip.index, 1)
                    app.close_inline()
                    app.show_settings()
                    floating_label = next(w for w in widgets(app.settings_page)
                                          if isinstance(w, ttk.Label) and w.cget("text") == "原图缩略图条悬浮")
                    floating_toggle = next(w for w in floating_label.master.grid_slaves(
                        row=int(floating_label.grid_info()["row"]), column=1) if isinstance(w, ttk.Checkbutton))
                    floating_toggle.invoke()
                    self.assertTrue(app.float_photo_strip)
                    self.assertTrue(json.loads(gui.SETTINGS.read_text(encoding="utf-8"))["float_photo_strip"])
                    app.close_settings()
                    app.preview_mode = "新窗口"
                    with patch.object(gui, "PhotoViewer", wraps=viewer.PhotoViewer) as open_viewer:
                        app.open_tile(tiles[0])
                    self.assertEqual([tile.key for tile in open_viewer.call_args.args[1]], [tile.key for tile in tiles])
                    root.update()
                    window = next(w for w in root.winfo_children() if isinstance(w, tk.Toplevel))
                    self.assertEqual(window.title(), paths[0].name)
                    canvas = next(w for w in window.winfo_children() if type(w) is tk.Canvas)
                    strip_overlay = next(w for w in canvas.winfo_children() if w.winfo_manager() == "place")
                    self.assertEqual(strip_overlay.winfo_width(), canvas.winfo_width())
                    toggle = next(w for w in widgets(window)
                                  if isinstance(w, ttk.Checkbutton) and w.cget("text") == "显示横条")
                    toggle.invoke()
                    canvas.event_generate("<Motion>", x=200, y=100)
                    root.update()
                    self.assertFalse(strip_overlay.winfo_ismapped())
                    toggle.invoke()
                    root.update()
                    self.assertTrue(strip_overlay.winfo_ismapped())
                    window.destroy()
                finally:
                    app.close()

    def test_photo_workflow(self):
        with tempfile.TemporaryDirectory() as directory:
            base = Path(directory)
            originals = base / "原片"
            originals.mkdir()
            reference = base / "截图.png"
            image = Image.new("RGB", (480, 320), "#a07221")
            ImageDraw.Draw(image).rectangle((90, 60, 330, 230), fill="navy")
            image.save(originals / "1.jpg")
            image.transpose(Image.Transpose.FLIP_LEFT_RIGHT).save(originals / "2.jpg")
            image.save(originals / "single.jpg")
            image.resize((480, 270)).save(reference)
            def hashes():
                return {p.name: hashlib.sha256(p.read_bytes()).hexdigest() for p in originals.iterdir()}
            before = hashes()
            with (patch.object(gui, "SETTINGS", base / "app/settings.json"),
                  patch.object(gui.PhotoManager, "refresh"),
                  patch.object(color_picker, "data_dir", return_value=base / "app")):
                root = tk.Tk()
                root.attributes("-alpha", 0)
                app = gui.PhotoManager(root)
                self.assertEqual(app.sort_by.get(), "拍摄时间 ↑")
                self.assertEqual(app.layout.get(), "列表")
                scroll_test = ttk.Frame(root)
                scroll_test.pack(fill="x")
                strip_fixture = studio.PhotoStrip(
                    app, scroll_test, [lambda: ("测试", originals / "1.jpg", False, None)] * 30,
                    0, lambda _: None, {}, "position")
                root.update()
                slider = strip_fixture.slider
                tail = ttk.Frame(scroll_test)
                tail.pack(fill="x")
                self.assertEqual(scroll_test.pack_slaves(), [strip_fixture.strip, slider, tail])
                vertical = next(w for w in app.gallery.master.winfo_children() if isinstance(w, CanvasScrollbar))
                self.assertEqual(vertical.cget("style"), "Strip.Vertical.TScrollbar")
                self.assertFalse(vertical.winfo_manager())
                app.gallery.set_sections([(None, [gui.Tile(f"{i}", "照片") for i in range(80)])])
                root.update()
                self.assertEqual(vertical.winfo_manager(), "pack")
                app.gallery.set_sections([(None, [gui.Tile("one", "照片")])])
                root.update()
                self.assertFalse(vertical.winfo_manager())
                asset = Path(gui.__file__).resolve().parents[1] / "assets" / "dango.ico"
                with Image.open(asset) as icon:
                    self.assertIn((16, 16), icon.ico.sizes())
                    self.assertIn((256, 256), icon.ico.sizes())
                    self.assertEqual(icon.getchannel("A").getextrema(), (0, 255))
                with Image.open(asset.with_suffix(".png")) as image:
                    self.assertEqual(image.getchannel("A").getextrema(), (0, 255))
                crown = crown_raster(30)
                self.assertLessEqual(crown.getpixel((0, 0))[3], 2)
                self.assertTrue(0 < crown.getpixel((15, 3))[3] < 255)
                gold = cover_raster("金色照片叠框", 30)
                white = cover_raster("白色照片叠框", 30)
                self.assertNotEqual(gold.tobytes(), white.tobytes())
                self.assertTrue(0 < white.getpixel((15, 3))[3] < 255)
                click_x = round(slider.winfo_width() * .75)
                middle_y = slider.winfo_height() // 2
                slider.event_generate("<ButtonPress-1>", x=click_x, y=middle_y)
                first, last = strip_fixture.strip.xview()
                self.assertAlmostEqual((first + last) / 2, .75, delta=.02)
                pause = tk.BooleanVar(root, value=False)
                root.after(550, lambda: pause.set(True))
                root.wait_variable(pause)
                self.assertEqual(strip_fixture.strip.xview(), (first, last))
                slider.event_generate("<B1-Motion>", x=click_x - 60, y=middle_y)
                slider.event_generate("<ButtonRelease-1>", x=click_x - 60, y=middle_y)
                self.assertLess(strip_fixture.strip.xview()[0], first)
                click_x -= 60
                first = strip_fixture.strip.xview()[0]
                root.update()
                slider.event_generate("<ButtonPress-1>", x=click_x, y=middle_y)
                slider.event_generate("<B1-Motion>", x=click_x - 60, y=middle_y)
                slider.event_generate("<ButtonRelease-1>", x=click_x - 60, y=middle_y)
                self.assertLess(strip_fixture.strip.xview()[0], first)
                canvas = strip_fixture.strip
                strip_fixture.scroll_strip("moveto", .2)
                canvas.event_generate("<ButtonPress-1>", x=500, y=20)
                released = tk.BooleanVar(root, value=False)
                root.after(35, lambda: canvas.event_generate("<B1-Motion>", x=420, y=20))
                root.after(66, lambda: canvas.event_generate("<B1-Motion>", x=355, y=20))
                def release_strip():
                    canvas.event_generate("<ButtonRelease-1>", x=355, y=20)
                    released.set(True)
                root.after(74, release_strip)
                root.wait_variable(released)
                release_position = canvas.xview()[0]
                self.assertIsNotNone(strip_fixture.inertia_task)
                deadline = time.monotonic() + 2
                while strip_fixture.inertia_task is not None and time.monotonic() < deadline:
                    root.update()
                    time.sleep(.02)
                self.assertGreater(canvas.xview()[0], release_position)
                self.assertIsNone(strip_fixture.inertia_task)
                scroll_test.destroy()
                def cleanup():
                    app.dirty = app.busy = False
                    app.close()
                self.addCleanup(cleanup)
                errors = []
                root.report_callback_exception = lambda _, exc, tb: errors.append(exc)
                group = Group("组 000", ["1.jpg", "2.jpg"], "1.jpg")
                app.directory = originals
                app.catalog = Catalog(originals, [group], [*group.members, "single.jpg"])
                app.dates = {originals / "1.jpg": 1, originals / "2.jpg": 2, originals / "single.jpg": 3}
                app.enter_organizer()
                app.render()
                root.update()
                app.show_studio("组内选片")
                root.update()
                strips = [w for w in widgets(app.settings_page) if type(w) is tk.Canvas
                          and w.winfo_pixels(w.cget("height")) == studio.PhotoStrip.HEIGHT]
                labels = [(canvas.itemcget(item, "text"), canvas.coords(item))
                          for canvas in strips for item in canvas.find_all() if canvas.type(item) == "text"]
                self.assertTrue(any(canvas.find_withtag("cover_badge") for canvas in strips))
                self.assertTrue(any(text == "☆" and xy[1] > 80 for text, xy in labels))
                buttons(app.settings_page, "设为本组封面")[0].invoke()
                self.assertEqual(group.cover, "2.jpg")
                app.close_settings()
                app.group_id = group.id
                app.render()
                root.update()
                self.assertFalse(app.rating_tools.winfo_manager())
                _, x, y = app.gallery.visible["p:2.jpg"]
                screen_y = int(y - app.gallery.canvasy(0) + 160)
                app.gallery.event_generate("<Button-1>", x=x+69, y=screen_y)
                app.gallery.event_generate("<ButtonRelease-1>", x=x+69, y=screen_y)
                self.assertEqual(app.catalog.ratings["2.jpg"], 3)
                app.gallery.event_generate("<Button-3>", x=x+69, y=screen_y)
                self.assertEqual(app.catalog.ratings["2.jpg"], 0)
                app.gallery.selected = {"p:2.jpg"}
                app.gallery.changed()
                self.assertEqual(app.rating_tools.winfo_manager(), "pack")
                app.gallery.selected = {"p:1.jpg", "p:2.jpg"}
                app.gallery.changed()
                self.assertEqual(app.rating_tools.winfo_manager(), "pack")
                app.rate(4)
                self.assertEqual([app.catalog.ratings[n] for n in group.members], [4, 4])
                root.update()
                header_y = next(y for y, tile in app.gallery.visible_headers.items() if tile.key == "g:" + group.id)
                y_click = int(header_y - app.gallery.canvasy(0) + 12)
                app.gallery.event_generate("<Button-1>", x=40, y=y_click)
                app.gallery.event_generate("<ButtonRelease-1>", x=40, y=y_click)
                self.assertEqual(app.gallery.selected, {"g:" + group.id})
                self.assertEqual(app.rating_tools.winfo_manager(), "pack")
                with patch("photomanager.ui.app.messagebox.askyesno", return_value=False) as confirm:
                    app.rate(2)
                    confirm.assert_called_once()
                self.assertEqual([app.catalog.ratings[n] for n in group.members], [4, 4])
                app.confirm_group_ratings = False
                with patch("photomanager.ui.app.messagebox.askyesno") as confirm:
                    app.rate(2)
                    confirm.assert_not_called()
                self.assertEqual([app.catalog.ratings[n] for n in group.members], [2, 2])
                app.gallery.selected = {"p:2.jpg"}
                app.rate(5)
                app.grouping_view.set("星级分组")
                app.change_grouping_view()
                self.assertFalse(app.tools.winfo_manager())
                self.assertEqual(len(app.gallery.sections), 6)
                self.assertEqual(app.gallery.sections[0][1][0].path.name, "2.jpg")
                app.grouping_view.set("场景分组")
                app.change_grouping_view()
                self.assertEqual(app.tools.winfo_manager(), "pack")
                self.assertEqual(app.tools.master.master, app.review_tools)
                self.assertEqual(app.tools.pack_info()["padx"], (22, 0))
                root.geometry("880x650")
                app.group_id = group.id
                app.render()
                root.update()
                self.assertTrue(all(w.winfo_ismapped() and w.winfo_width() >= w.winfo_reqwidth()
                                    for w in app.tools.grid_slaves()),
                                [(w.cget("text"), w.winfo_width(), w.winfo_reqwidth())
                                 for w in app.tools.grid_slaves()])
                widths = [w.winfo_width() for w in app.tools.grid_slaves()]
                heights = [w.winfo_height() for w in app.tools.grid_slaves()]
                self.assertLessEqual(max(widths) - min(widths), 1)
                self.assertEqual(len(set(heights)), 1)
                root.geometry("1240x810")
                root.update()
                self.assertLess(app.tools.winfo_width(), root.winfo_width() - 180)
                app.show_settings()
                root.update()
                self.assertFalse(app.organize_button.instate(["selected"]))
                self.assertEqual(buttons(app.settings_page, "← 返回")[0].master,
                                 buttons(app.settings_page, "重置为默认值")[0].master)
                actions = buttons(app.settings_page, "← 返回")[0].master
                self.assertEqual(actions.pack_info()["side"], "bottom")
                theme = next(w for w in widgets(app.settings_page) if isinstance(w, Choice) and "浅色工作室" in w.options)
                options = theme.master
                labels_left = [widget.winfo_x() for widget in options.grid_slaves(column=0)]
                controls_right = [widget.winfo_x() + widget.winfo_width()
                                  for widget in options.grid_slaves(column=1) if isinstance(widget, Choice)]
                self.assertEqual(len(set(labels_left)), 1)
                self.assertEqual(len(set(controls_right)), 1)
                cover_choice = next(w for w in widgets(app.settings_page)
                                    if isinstance(w, Choice) and "白色照片叠框" in w.options)
                cover_choice.choose("白色照片叠框")
                self.assertEqual(app.cover_style, "白色照片叠框")
                for name in gui.THEMES:
                    theme.choose(name)
                    self.assertEqual(app.gallery.cget("background"), gui.THEMES[name].background)
                    self.assertEqual(json.loads(gui.SETTINGS.read_text(encoding="utf-8"))["theme"], name)
                buttons(app.settings_page, "重置为默认值")[0].invoke()
                self.assertEqual(app.theme, next(iter(gui.THEMES)))
                self.assertTrue(app.confirm_group_ratings)
                self.assertEqual(app.cache_location, base / "app/Cache")
                custom_cache = base / "custom_cache"
                custom_cache.mkdir()
                with patch.object(gui.filedialog, "askdirectory", return_value=str(custom_cache)):
                    buttons(app.settings_page, "选择目录")[0].invoke()
                self.assertEqual(app.cache_location, custom_cache)
                self.assertEqual(app.gallery.thumbnails.database, custom_cache / "thumbnails.sqlite3")
                self.assertEqual(app.engine.cache, custom_cache / "features.sqlite3")
                self.assertEqual(Path(json.loads(gui.SETTINGS.read_text(encoding="utf-8"))["cache_folder"]), custom_cache)
                app.thumbnails.get(originals / "1.jpg")
                with closing(sqlite3.connect(app.engine.cache)) as db, db:
                    db.execute("CREATE TABLE features (id TEXT PRIMARY KEY, vector BLOB)")
                    db.execute("INSERT INTO features VALUES ('sample', NULL)")
                marker = custom_cache / "keep.txt"
                marker.write_text("keep")
                for action, cleared, retained, count in (
                    ("清理缩略图", "thumbnails", "features", 1),
                    ("清理运算结果", "features", "thumbnails", 1),
                ):
                    with patch.object(gui.messagebox, "askyesno", return_value=True):
                        buttons(app.settings_page, action)[0].invoke()
                    deadline = time.monotonic() + 8
                    while app.busy and time.monotonic() < deadline:
                        root.update()
                        time.sleep(.01)
                    self.assertFalse(app.busy)
                    for table, expected in ((cleared, 0), (retained, count)):
                        with closing(sqlite3.connect(custom_cache / (table + ".sqlite3"))) as db:
                            self.assertEqual(db.execute(f"SELECT COUNT(*) FROM {table}").fetchone()[0], expected)
                    if cleared == "thumbnails":
                        app.thumbnails.get(originals / "1.jpg")
                self.assertTrue(marker.exists())
                self.assertEqual(app.catalog.ratings["2.jpg"], 5)
                buttons(app.settings_page, "重置为默认值")[0].invoke()
                self.assertEqual(app.cache_location, base / "app/Cache")
                self.assertFalse((custom_cache / "thumbnails.sqlite3").exists())
                self.assertFalse((custom_cache / "features.sqlite3").exists())
                self.assertTrue(marker.exists())
                with closing(sqlite3.connect(app.thumbnails.database)) as db:
                    self.assertEqual(db.execute("SELECT COUNT(*) FROM thumbnails").fetchone()[0], 1)
                buttons(app.settings_page, "← 返回")[0].invoke()
                self.assertTrue(app.organize_button.instate(["selected"]))
                slider = next(w for w in widgets(app.group_panel) if isinstance(w, CanvasScale))
                app.show_group_panel()
                root.update()
                slider.event_generate("<ButtonPress-1>", x=slider.winfo_width() // 2, y=slider.winfo_height() // 2)
                slider.event_generate("<ButtonRelease-1>", x=slider.winfo_width() // 2, y=slider.winfo_height() // 2)
                self.assertAlmostEqual(float(app.group_threshold.get()), .5, delta=.08)
                app.group_panel.pack_forget()
                sessions = []
                init = registration.RegistrationWindow.__init__
                def capture(session, *args, **kwargs):
                    init(session, *args, **kwargs)
                    sessions.append(session)
                with patch.object(registration.RegistrationWindow, "__init__", capture):
                    app.show_studio("调整")
                    root.update()
                    strip = next(w for w in widgets(app.settings_page) if type(w) is tk.Canvas)
                    strip.event_generate("<Button-1>", x=160, y=20)
                    strip.event_generate("<ButtonRelease-1>", x=160, y=20)
                    self.assertEqual(Path(sessions[-1].photo.get()).name, "single.jpg")
                    self.assertEqual(len([w for w in widgets(app.settings_page) if type(w) is tk.Canvas
                                          and w.winfo_pixels(w.cget("height")) == studio.PhotoStrip.HEIGHT]), 1)
                    self.assertTrue(any(isinstance(w, CanvasScrollbar) and
                                        w.cget("style") == "Strip.Horizontal.TScrollbar" and not w.winfo_manager()
                                        for w in widgets(app.settings_page)))
                    strip.event_generate("<Button-1>", x=30, y=20)
                    strip.event_generate("<ButtonRelease-1>", x=30, y=20)
                    self.assertEqual(Path(sessions[-1].photo.get()).name, "2.jpg")
                    root.update()
                    candidate = [w for w in widgets(app.settings_page) if type(w) is tk.Canvas
                                 and w.winfo_pixels(w.cget("height")) == studio.PhotoStrip.HEIGHT][1]
                    candidate.event_generate("<Button-1>", x=30, y=20)
                    candidate.event_generate("<ButtonRelease-1>", x=30, y=20)
                    self.assertEqual(Path(sessions[-1].photo.get()).name, "1.jpg")
                    candidate.event_generate("<Button-1>", x=150, y=20)
                    candidate.event_generate("<ButtonRelease-1>", x=150, y=20)
                session = sessions[-1]
                root.update()
                transform = next(w for w in widgets(session.form) if isinstance(w, Choice) and "相似" in w.options)
                resolution = next(w for w in widgets(session.form) if isinstance(w, Choice) and "原片分辨率" in w.options)
                self.assertGreaterEqual(resolution.winfo_y() - transform.winfo_y() - transform.winfo_height(), 8)
                self.assertFalse(any(isinstance(w, ttk.Entry) and w.get() == str(originals / "2.jpg")
                                     for w in widgets(app.settings_page)))
                self.assertEqual(session.resolution.get(), "实际裁切分辨率")
                session.reference.set(str(reference))
                editor_class = registration.AlignmentEditor
                def inspect_editor(*args, **kwargs):
                    editor = editor_class(*args, **kwargs)
                    def apply():
                        try:
                            for mode in ("上下对比", "左右对比", "重叠模式"):
                                editor.view_mode.set(mode)
                                editor._render()
                                if mode == "上下对比":
                                    self.assertLess(editor.panel_bounds[0][1], editor.panel_bounds[1][1])
                                self.assertEqual(editor.dock.side, "bottom" if mode == "左右对比" else "right")
                            values, photo_canvas = dict(editor.values), editor.canvas
                            editor.dock.position.set("停靠底部")
                            editor.dock.change_position()
                            self.assertIs(editor.canvas, photo_canvas)
                            self.assertEqual(editor.values, values)
                            editor.dock.position.set("自动布局")
                            editor.dock.change_position()
                        finally:
                            buttons(editor.window, "保存调整")[0].invoke()
                    editor.window.after(50, apply)
                    return editor
                with patch.object(registration, "AlignmentEditor", inspect_editor), patch.object(session, "_start"):
                    session._preview()
                self.assertTrue(session.adjustments)
                point_class = registration.PointEditor
                def mark_points(*args, **kwargs):
                    editor = point_class(*args, **kwargs)
                    self.assertIsInstance(editor.window, ttk.Frame)
                    def mark():
                        for x, y in ((50, 50), (400, 50), (400, 260), (50, 260), (230, 150)):
                            editor._pick_reference((x, y*270/320))
                            editor._pick_photo((x, y))
                        editor._save()
                    editor.window.after(30, mark)
                    return editor
                with patch.object(registration, "PointEditor", mark_points), patch.object(
                        registration, "AlignmentEditor", inspect_editor):
                    session._edit_points()
                    root.update()
                self.assertEqual(len(session.pairs), 5)
                self.assertTrue(list(session._point_directory().glob("*.json")))
                other_ref = base / "另一张截图.png"
                image.resize((480, 270)).save(other_ref)
                session.reference.set(str(other_ref))
                self.assertFalse(session._current_pairs((other_ref, originals / "2.jpg")))
                session.reference.set(str(reference))
                self.assertEqual(len(session._current_pairs((reference, originals / "2.jpg"))), 5)
                deadline = time.monotonic() + 20
                while app.busy and time.monotonic() < deadline:
                    root.update()
                    time.sleep(.01)
                self.assertFalse(app.busy)
                self.assertEqual(len(app.catalog.adjustments), 1, session.status.get())
                item = app.catalog.adjustments[0]
                self.assertTrue(Path(item["path"]).is_file())
                self.assertEqual(item["source"], "2.jpg")
                self.assertEqual(Path(item["reference_source"]), reference)
                self.assertNotEqual(Path(item["reference"]), reference)
                self.assertTrue(Path(item["reference"]).is_file())
                copy_path = base / "另存调整.png"
                with patch.object(registration.filedialog, "asksaveasfilename", return_value=str(copy_path)):
                    session.save_copy.invoke()
                self.assertEqual(copy_path.read_bytes(), Path(item["path"]).read_bytes())
                app.show_studio("对比图")
                root.update()
                comparison_page = app.settings_page
                app.show_settings()
                self.assertFalse(app.studio_tabs["对比图"].instate(["selected"]))
                app.close_settings()
                self.assertIs(app.settings_page, comparison_page)
                self.assertTrue(app.studio_tabs["对比图"].instate(["selected"]))
                root.update()
                mode_field = next(w for w in widgets(app.settings_page)
                                  if isinstance(w, Choice) and "循环 GIF" in w.options)
                canvas = next(w for w in widgets(app.settings_page) if w.winfo_name() == "comparison_canvas")
                dock = canvas.master.master
                self.assertEqual(dock.side, "right")
                mode_field.choose("左右")
                self.assertEqual(dock.side, "bottom")
                mode_field.choose("上下")
                dock.position.set("停靠底部")
                dock.change_position()
                self.assertEqual(dock.side, "bottom")
                self.assertIs(canvas, dock.preview.nametowidget("comparison_canvas"))
                root.update()
                expanded_height = canvas.winfo_height()
                dock.toggle()
                root.update()
                self.assertGreater(canvas.winfo_height(), expanded_height)
                dock.toggle()
                mode_field.choose("左右")
                self.assertEqual(dock.position.get(), "自动布局")
                mode_field.choose("上下")
                self.assertEqual(dock.position.get(), "停靠底部")
                app.save_session()
                session = gui.WorkspaceSession.load(gui.SETTINGS.with_name("session.json"))
                self.assertEqual(session.docks["对比图"]["上下"]["position"], "停靠底部")
                root.update()
                self.assertIn("▼", mode_field.cget("text"))
                mode_field.invoke()
                self.assertIsNotNone(mode_field.popup)
                toolbar = mode_field.master
                color_button = toolbar.nametowidget("border_options.border_color")
                border_slider = toolbar.nametowidget("border_options.border_width")
                gif_slider = toolbar.nametowidget("gif_options.gif_duration")
                self.assertTrue(color_button.winfo_ismapped())
                self.assertFalse(gif_slider.winfo_ismapped())
                version_state = app.studio_state[(originals, "对比图")][group.id]
                output_options = toolbar.nametowidget("export_options")
                output_scale = output_options.nametowidget("output_scale")
                border_field = toolbar.nametowidget("border_options.border_percent")
                scale_field = output_options.nametowidget("scale_percent")
                resolution = output_options.nametowidget("output_resolution")
                root.geometry("880x650")
                root.update()
                self.assertLessEqual(toolbar.winfo_reqwidth(), toolbar.winfo_width())
                compact_widths = [slider.winfo_width() for slider in (border_slider, output_scale)]
                root.geometry("1240x810")
                root.update()
                for slider, compact in zip((border_slider, output_scale), compact_widths, strict=True):
                    self.assertGreater(slider.winfo_width(), compact)
                    self.assertLessEqual(slider.winfo_width(), 120)
                export_button = buttons(app.settings_page, "导出作品")[0]
                self.assertGreater(export_button.winfo_rooty(), canvas.winfo_rooty())
                width_field, height_field = (resolution.nametowidget(name) for name in ("width", "height"))

                def enter(field, value):
                    field.delete(0, "end")
                    field.insert(0, str(value))
                    field.editor.event_generate("<FocusOut>")

                enter(border_field, "7.5%")
                self.assertEqual(version_state["border_percent"], 7.5)
                self.assertAlmostEqual(border_slider.get(), 7.5)
                enter(scale_field, "75%")
                self.assertEqual(version_state["export_scale"], 75)
                self.assertEqual(output_scale.get(), 75)
                with Image.open(item["path"]) as saved_photo:
                    native_size = saved_photo.size
                expected_size = studio.comparison_size(native_size, "上下", 7.5, 75)
                deadline = time.monotonic() + 5
                while width_field.get() == "—" and time.monotonic() < deadline:
                    root.update()
                    time.sleep(.01)
                self.assertEqual((int(width_field.get()), int(height_field.get())), expected_size)
                zoom = next(w for w in widgets(app.settings_page) if w.winfo_name() == "preview_zoom")
                zoom.set(65)
                self.assertEqual(version_state["preview_zoom"], 65)
                self.assertEqual((int(width_field.get()), int(height_field.get())), expected_size)
                base_size = studio.comparison_size(native_size, "上下", 7.5, 100)
                target_width = round(base_size[0] * .6)
                width_field.delete(0, "end")
                width_field.insert(0, str(target_width))
                self.assertAlmostEqual(output_scale.get(), target_width / base_size[0] * 100)
                self.assertEqual(int(height_field.get()), round(target_width / base_size[0] * base_size[1]))
                enter(width_field, base_size[0] + 50)
                self.assertEqual(output_scale.get(), 100)
                enter(scale_field, "-5")
                self.assertTrue(buttons(app.settings_page, "导出作品")[0].instate(["disabled"]))
                height_field.delete(0, "end")
                height_field.insert(0, str(expected_size[1]))
                percent = expected_size[1] / base_size[1] * 100
                self.assertAlmostEqual(output_scale.get(), percent)
                self.assertEqual(int(width_field.get()), round(base_size[0] * percent / 100))
                enter(scale_field, "75%")
                hd = buttons(output_options, "1080p")[0]
                hd.invoke()
                self.assertTrue(hd.instate(["selected"]))
                self.assertTrue(output_scale.instate(["disabled"]))
                self.assertEqual((int(width_field.get()), int(height_field.get())), (2082, 2403))
                hd.invoke()
                self.assertFalse(hd.instate(["selected"]))
                self.assertEqual(output_scale.get(), 75)
                destination = base / "成品"
                with patch.object(studio.filedialog, "askdirectory", return_value=str(destination)):
                    buttons(app.settings_page, "导出作品")[0].invoke()
                with Image.open(next(destination.glob("*.png"))) as result:
                    self.assertEqual(result.size, expected_size)
                open_windows = [w for w in root.winfo_children() if isinstance(w, tk.Toplevel)]
                color_button.invoke()
                root.update()
                picker_panel = app.settings_page.nametowidget("color_picker")
                self.assertEqual(picker_panel.winfo_manager(), "place")
                self.assertEqual([w for w in root.winfo_children() if isinstance(w, tk.Toplevel)], open_windows)
                hex_entry = next(w for w in widgets(picker_panel) if w.winfo_name() == "hex")
                sv = next(w for w in widgets(picker_panel) if w.winfo_name() == "sv")
                hue = next(w for w in widgets(picker_panel) if w.winfo_name() == "hue")
                self.assertGreater(sv.winfo_width(), sv.winfo_height())
                hue.event_generate("<ButtonPress-1>", x=45, y=10)
                sv.event_generate("<ButtonPress-1>", x=150, y=50)
                self.assertNotEqual(hex_entry.get(), "#b9dcf6")
                self.assertEqual(version_state["color"], "#b9dcf6")
                buttons(picker_panel, "取消")[0].invoke()
                self.assertEqual(version_state["color"], "#b9dcf6")
                self.assertFalse(picker_panel.winfo_exists())
                color_button.invoke()
                picker_panel = app.settings_page.nametowidget("color_picker")
                hex_entry = next(w for w in widgets(picker_panel) if w.winfo_name() == "hex")
                hex_entry.delete(0, "end")
                hex_entry.insert(0, "XYZ")
                buttons(picker_panel, "应用")[0].invoke()
                self.assertTrue(picker_panel.winfo_exists())
                hex_entry.delete(0, "end")
                hex_entry.insert(0, "112233")
                buttons(picker_panel, "应用")[0].invoke()
                self.assertFalse(picker_panel.winfo_exists())
                self.assertEqual(version_state["color"], "#112233")
                history = base / "app/recent-border-colors.json"
                self.assertEqual(json.loads(history.read_text(encoding="utf-8")), ["#112233"])
                color_button.invoke()
                picker_panel = app.settings_page.nametowidget("color_picker")
                self.assertEqual(len([w for w in widgets(picker_panel)
                                      if isinstance(w, tk.Button) and w.cget("image")]), 8)
                buttons(picker_panel, "取消")[0].invoke()
                mode_field.choose("分割")
                root.update()
                self.assertFalse(color_button.winfo_ismapped())
                self.assertFalse(gif_slider.winfo_ismapped())
                deadline = time.monotonic() + 5
                while len(canvas.find_all()) < 2 and time.monotonic() < deadline:
                    root.update()
                    time.sleep(.01)
                before_line = canvas.coords(canvas.find_all()[1])
                canvas.event_generate("<Button-1>", x=0, y=canvas.winfo_height() // 2)
                canvas.event_generate("<ButtonRelease-1>", x=0, y=canvas.winfo_height() // 2)
                root.update()
                self.assertNotEqual(before_line, canvas.coords(canvas.find_all()[1]))
                mode_field.choose("循环 GIF")
                root.update()
                self.assertFalse(color_button.winfo_ismapped())
                self.assertTrue(gif_slider.winfo_ismapped())
                gif_slider.set(6)
                self.assertEqual(version_state["gif_seconds"], 6.0)
                for mode in ("上下", "左右", "分割", "循环 GIF"):
                    path = studio.export_comparison(item, base / "作品", mode, .3, gif_seconds=6, scale_percent=50)
                    with Image.open(path) as result:
                        self.assertEqual(result.size, studio.comparison_size(native_size, mode, 2, 50))
                        if mode == "循环 GIF":
                            self.assertGreater(result.n_frames, 60)
                            self.assertEqual(result.info["loop"], 0)
                            total_duration = 0
                            for frame in range(result.n_frames):
                                result.seek(frame)
                                total_duration += result.info["duration"]
                            self.assertEqual(total_duration, 6000)
                app.close_settings()
                record = base / "分组.json"
                app.catalog.save(record)
                loaded = Catalog.load(record)
                self.assertEqual(loaded.groups[0].screenshot, str(reference))
                self.assertEqual(loaded.ratings["2.jpg"], 5)
                self.assertEqual(loaded.adjustments, [item])
                legacy = base / "旧分组.json"
                legacy.write_text(json.dumps({"version": 1, "root": str(originals),
                                              "groups": [{"name": "旧组", "members": ["1.jpg"],
                                                          "cover": "1.jpg"}]}), encoding="utf-8")
                old = Catalog.load(legacy)
                self.assertEqual(old.groups[0].cover, "1.jpg")
                self.assertFalse(old.ratings or old.adjustments or old.groups[0].screenshot)
                self.assertEqual(before, hashes())
                loaded.apply_moves(loaded.move_plan(), record)
                source = loaded.adjustments[0]["source"]
                self.assertIn(source, loaded.groups[0].members)
                self.assertEqual(loaded.ratings[source], 5)
                app.adjustment_store.move(originals, {item["source"]: source})
                reference.unlink()
                app.catalog = Catalog(originals)
                app.enter_organizer()
                self.assertEqual(app.catalog.adjustments, [{**item, "source": source}])
                self.assertIn(source, app.catalog.assets)
                reopened = app.catalog.adjustments[0]
                self.assertTrue(Path(reopened["reference"]).is_file())
                app.show_studio("对比图")
                resolution = next(w for w in widgets(app.settings_page) if w.winfo_name() == "output_resolution")
                width = resolution.nametowidget("width")
                deadline = time.monotonic() + 5
                while width.get() == "—" and time.monotonic() < deadline:
                    root.update()
                    time.sleep(.01)
                self.assertGreater(int(width.get()), 0)
                exported = studio.export_comparison(reopened, base / "恢复后的导出", "左右", .5)
                self.assertTrue(exported.is_file())
                self.assertFalse(errors, errors)


if __name__ == "__main__":
    unittest.main()
