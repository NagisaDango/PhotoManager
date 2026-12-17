"""Coalesce native Windows directory notifications without polling files."""
import ctypes
from ctypes import wintypes
import os
from time import monotonic


class FolderWatch:
    QUIET_SECONDS = .45
    MAX_BATCH_SECONDS = 2
    # File names, directory names, file size and last write time.
    FILTER = 0x01 | 0x02 | 0x08 | 0x10

    def __init__(self):
        self.handles = {}
        self.targets = ()
        self.first_change = self.last_change = None
        self.retry_at = 0
        self.kernel = None
        if os.name == "nt":
            kernel = self.kernel = ctypes.WinDLL("kernel32")
            kernel.FindFirstChangeNotificationW.argtypes = (wintypes.LPCWSTR, wintypes.BOOL, wintypes.DWORD)
            kernel.FindFirstChangeNotificationW.restype = wintypes.HANDLE
            kernel.WaitForSingleObject.argtypes = (wintypes.HANDLE, wintypes.DWORD)
            kernel.WaitForSingleObject.restype = wintypes.DWORD
            kernel.FindNextChangeNotification.argtypes = (wintypes.HANDLE,)
            kernel.FindNextChangeNotification.restype = wintypes.BOOL
            kernel.FindCloseChangeNotification.argtypes = (wintypes.HANDLE,)
            kernel.FindCloseChangeNotification.restype = wintypes.BOOL

    def watch(self, folders, *, recursive):
        targets = tuple((folder, recursive) for folder in dict.fromkeys(folders) if folder is not None)
        if targets != self.targets:
            self.close()
            self.targets = targets
            self.connect(monotonic())

    def connect(self, now):
        if self.kernel is None:
            return
        self.retry_at = now + self.MAX_BATCH_SECONDS
        invalid = ctypes.c_void_p(-1).value
        for folder, recursive in self.targets:
            if folder not in self.handles:
                handle = self.kernel.FindFirstChangeNotificationW(str(folder), recursive, self.FILTER)
                if handle and handle != invalid:
                    self.handles[folder] = handle

    def poll(self, *, ready):
        if self.kernel is None:
            return False
        now = monotonic()
        if now >= self.retry_at and len(self.handles) < len(self.targets):
            previous = len(self.handles)
            self.connect(now)
            if len(self.handles) > previous:
                self.mark_change(now)
        for folder, handle in list(self.handles.items()):
            result = self.kernel.WaitForSingleObject(handle, 0)
            if result == 258:  # WAIT_TIMEOUT
                continue
            self.mark_change(now)
            if result != 0 or not self.kernel.FindNextChangeNotification(handle):
                self.kernel.FindCloseChangeNotification(self.handles.pop(folder))
        if ready and self.first_change is not None and (
            now - self.last_change >= self.QUIET_SECONDS or now - self.first_change >= self.MAX_BATCH_SECONDS
        ):
            self.first_change = self.last_change = None
            return True
        return False

    def mark_change(self, now):
        if self.first_change is None:
            self.first_change = now
        self.last_change = now

    def close(self):
        for handle in self.handles.values():
            self.kernel.FindCloseChangeNotification(handle)
        self.handles.clear()
        self.targets = ()
        self.first_change = self.last_change = None
