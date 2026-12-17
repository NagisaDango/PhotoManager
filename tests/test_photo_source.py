"""RAW source selection and paired filesystem operations."""
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest

from photomanager.domain.catalog import Catalog, FORMATS, Group
from photomanager.domain.photo_source import SOURCE_MODES, PhotoSource, asset_name, scan_source
from photomanager.storage.directory_write import DirectoryWrite


class PhotoSourceTest(unittest.TestCase):
    def test_separate_write_moves_shared_sidecar_with_paired_raw(self):
        with TemporaryDirectory() as directory:
            root = Path(directory).resolve()
            jpeg, raw = root / "one.jpg", root / "one.NEF"
            shared = root / "one.xmp"
            jpeg_sidecar = root / "one.jpg.xmp"
            originals = {jpeg: b"jpeg", raw: b"raw", shared: b"shared", jpeg_sidecar: b"jpeg edits"}
            for path, contents in originals.items():
                path.write_bytes(contents)
            catalog = Catalog(root, [Group("Test", [jpeg.name], jpeg.name)], [jpeg.name],
                              pairs={jpeg.name: raw.name})
            plan = catalog.move_plan("separate", sidecars=True)
            targets = dict(plan)
            self.assertEqual(targets[shared], targets[raw].with_suffix(".xmp"))
            self.assertEqual(targets[jpeg_sidecar].parent, targets[jpeg].parent)

            operation = DirectoryWrite(root)
            record = root / "groups.json"
            self.assertEqual(operation.apply(catalog, plan, record, False, mode="separate", sidecars=True), [])
            self.assertEqual(targets[shared].read_bytes(), originals[shared])
            self.assertFalse((targets[jpeg].parent / shared.name).exists())
            self.assertEqual(operation.undo(Catalog.load(record), operation.undo_plan(), record), [])
            for path, contents in originals.items():
                self.assertEqual(path.read_bytes(), contents)

    def test_auto_pairs_only_unambiguous_names(self):
        with TemporaryDirectory() as directory:
            root = Path(directory).resolve()
            for name in ("one.jpg", "ONE.NEF", "two.NEF", "two.CR3", "two.jpg", "three.png"):
                (root / name).touch()
            result = scan_source(root, PhotoSource(), FORMATS)
            self.assertEqual(result.pairs, {root / "one.jpg": root / "ONE.NEF"})
            self.assertEqual(result.ambiguous, ["two"])
            self.assertEqual(set(path.name for path in result.photos),
                             {"one.jpg", "two.NEF", "two.CR3", "two.jpg", "three.png"})
            self.assertEqual((result.raw_only, result.jpeg_only), (2, 1))
            self.assertEqual(len(scan_source(root, PhotoSource("RAW"), FORMATS).photos), 3)
            self.assertEqual(len(scan_source(root, PhotoSource("JPEG"), FORMATS).photos), 2)

    def test_auto_detects_formats_and_manual_choice_wins(self):
        with TemporaryDirectory() as directory:
            root = Path(directory).resolve()
            self.assertNotIn(PhotoSource().mode, SOURCE_MODES)
            self.assertEqual(scan_source(root, PhotoSource(), FORMATS).format_mode, "")
            jpeg, raw = root / "one.jpg", root / "one.NEF"
            jpeg.touch()
            self.assertEqual(scan_source(root, PhotoSource(), FORMATS).format_mode, "JPEG")
            raw.touch()
            self.assertEqual(scan_source(root, PhotoSource(), FORMATS).format_mode, "RAW + JPEG")
            jpeg.unlink()
            self.assertEqual(scan_source(root, PhotoSource(), FORMATS).format_mode, "RAW")
            self.assertEqual(scan_source(root, PhotoSource("JPEG"), FORMATS).format_mode, "JPEG")

    def test_split_pair_collision_and_undo(self):
        with TemporaryDirectory() as directory:
            base = Path(directory).resolve()
            jpeg, raw = base / "JPEG", base / "RAW"
            jpeg.mkdir()
            raw.mkdir()
            for path in (jpeg / "one.jpg", raw / "one.NEF", raw / "two.NEF",
                         jpeg / "wrong.NEF", raw / "wrong.jpg", jpeg / "other.png"):
                path.touch()
            selection = PhotoSource("RAW + JPEG", raw)
            scan = scan_source(jpeg, selection, FORMATS)
            self.assertEqual(set(scan.photos), {jpeg / "one.jpg", raw / "two.NEF"})
            self.assertFalse(selection.accepts_split_path(jpeg, jpeg / "wrong.NEF"))
            self.assertFalse(selection.accepts_split_path(jpeg, raw / "wrong.jpg"))
            members = [asset_name(jpeg, path) for path in scan.photos]
            catalog = Catalog(jpeg, [Group("Test", members, "one.jpg")], members, source=selection,
                              pairs={"one.jpg": str(raw / "one.NEF")})
            plan = catalog.move_plan()
            self.assertEqual(len(plan), 3)
            target = next(dest for start, dest in plan if start == raw / "one.NEF")
            target.parent.mkdir()
            target.touch()
            with self.assertRaises(ValueError):
                catalog.move_plan()
            target.unlink()
            target.parent.rmdir()

            record = jpeg / "groups.json"
            operation = DirectoryWrite(jpeg, raw)
            self.assertEqual(operation.apply(catalog, plan, record, False), [])
            loaded = Catalog.load(record)
            self.assertEqual(loaded.source, selection)
            self.assertEqual(set(loaded.pairs.values()), {str(target)})
            self.assertEqual(operation.undo(loaded, operation.undo_plan(), record), [])
            self.assertEqual(Catalog.load(record).pairs, {"one.jpg": str(raw / "one.NEF")})
            self.assertTrue((jpeg / "one.jpg").is_file())
            self.assertTrue((raw / "two.NEF").is_file())
