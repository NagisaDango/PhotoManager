from pathlib import Path
import unittest
from unittest.mock import Mock, patch

from photomanager.storage.folder_watch import FolderWatch


class FolderWatchTest(unittest.TestCase):
    def test_batches_changes_until_ready_to_refresh(self):
        watch = FolderWatch()
        watch.kernel = Mock()
        watch.kernel.FindFirstChangeNotificationW.return_value = 42
        watch.kernel.FindNextChangeNotification.return_value = True
        folder = Path.cwd()
        with patch("photomanager.storage.folder_watch.monotonic") as clock:
            def poll(now, *, changed=False, ready=True):
                clock.return_value = now
                watch.kernel.WaitForSingleObject.return_value = 0 if changed else 258
                return watch.poll(ready=ready)

            clock.return_value = 10
            watch.watch((folder, folder), recursive=True)
            self.assertFalse(poll(10, changed=True))
            self.assertFalse(poll(10.3, changed=True))
            self.assertFalse(poll(10.5))
            self.assertFalse(poll(11, ready=False))
            self.assertTrue(poll(11.1))
            self.assertFalse(poll(11.2))

            for timestamp in (12, 12.4, 12.8, 13.2, 13.6):
                self.assertFalse(poll(timestamp, changed=True))
            self.assertTrue(poll(14, changed=True))

        watch.close()
        watch.kernel.FindCloseChangeNotification.assert_called_once_with(42)
