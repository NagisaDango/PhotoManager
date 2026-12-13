"""Cross-directory source lifecycle without opening native windows."""
import tempfile
import unittest
from pathlib import Path
from unittest.mock import Mock, patch

from photomanager.domain.catalog import Catalog, Group
from photomanager.domain.photo_source import PhotoSource
from photomanager.storage.session import WorkspaceSession
from photomanager.ui import app as gui


class LinkedSourceLifecycleTest(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        root = Path(temp.name)
        self.jpeg, self.raw = root / "JPEG", root / "RAW"
        self.jpeg.mkdir()
        self.raw.mkdir()
        self.settings = root / "settings.json"
        settings_patch = patch.object(gui, "SETTINGS", self.settings)
        settings_patch.start()
        self.addCleanup(settings_patch.stop)
        self.app = gui.PhotoManager.__new__(gui.PhotoManager)
        app = self.app
        app.directory, app.mode, app.workspace_docks = self.jpeg, "browse", {}
        app.photo_sources, app.scan_cache, app.page_positions = {}, {}, {}
        app.single_source_view = app.catalog = app.record = None
        app.busy = app.dirty = False
        app.gallery, app.browse, app.keep_record = Mock(), Mock(), Mock(return_value=True)
        self.link = PhotoSource("RAW + JPEG", self.raw)

    def sources_on_disk(self):
        return WorkspaceSession.load(self.settings.with_name("session.json")).sources

    def test_temporary_browse_and_exit(self):
        app = self.app
        app.apply_source(self.jpeg, self.link)
        app.save_session()
        self.assertFalse(self.sources_on_disk())
        app.apply_source(self.raw, PhotoSource("RAW"), single_view=True)
        self.assertFalse(app.photo_sources)
        self.assertFalse(self.sources_on_disk())

    def test_group_result_pause_restart_resume(self):
        app = self.app
        app.apply_source(self.jpeg, self.link)
        app.catalog = Catalog(self.jpeg, assets=["a.jpg"], source=self.link)
        app.catalog.groups.append(Group("场景", ["a.jpg"], "a.jpg"))
        self.assertTrue(app.save_linked_business())
        key = str(self.jpeg)
        self.assertEqual(self.sources_on_disk()[key]["state"], "active")
        data_root = app.business_root(self.jpeg)
        snapshot = app.association_snapshot(self.jpeg)
        app.apply_source(self.raw, PhotoSource("RAW"), single_view=True)
        app.photo_sources = self.sources_on_disk()
        app.single_source_view = None
        self.assertEqual(app.photo_sources[key]["state"], "paused")
        self.assertEqual(app.photo_source(self.raw).mode, "RAW")
        self.assertEqual(app.photo_source(self.jpeg).mode, "JPEG")
        self.assertNotEqual(app.business_root(self.jpeg), data_root)
        app.apply_source(self.jpeg, self.link)
        self.assertEqual(self.sources_on_disk()[key]["state"], "active")
        self.assertEqual(app.business_root(self.jpeg), data_root)
        self.assertEqual(Catalog.load(snapshot).groups[0].name, "场景")

    def test_failed_persistence_blocks_sync(self):
        app = self.app
        app.apply_source(self.jpeg, self.link)
        app.root, app.job = Mock(), Mock()
        with patch.object(WorkspaceSession, "save", side_effect=OSError("disk full")), patch.object(gui.messagebox, "showerror"):
            app.run_directory_write([], "", Mock())
        app.job.assert_not_called()
        self.assertFalse(self.sources_on_disk())
        self.assertEqual(app.photo_sources[str(self.jpeg)]["state"], "temporary")
