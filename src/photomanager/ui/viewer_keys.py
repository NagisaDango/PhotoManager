"""Read physical number keys in the Windows viewer's GUI thread."""
import ctypes
from ctypes import wintypes
import os
from collections import deque


KEYPAD_SCORES = {0x52: 0, 0x4F: 1, 0x50: 2, 0x51: 3, 0x4B: 4, 0x4C: 5}


def physical_score(flags, virtual_key=0):
    if flags & ((1 << 24) | (1 << 29) | (1 << 31)):
        return None
    scan = (flags >> 16) & 0xFF
    if 0x02 <= scan <= 0x06:
        return scan - 1
    if scan == 0x0B:
        return 0
    if scan in KEYPAD_SCORES:
        return KEYPAD_SCORES[scan]
    if 0x60 <= virtual_key <= 0x65:
        return virtual_key - 0x60
    if 0x30 <= virtual_key <= 0x35:
        return virtual_key - 0x30
    return None


class ViewerNumberKeys:
    def __init__(self, window, position):
        self.pending = deque()
        self.window_handle = window.winfo_id()
        self.position_handle = position.winfo_id()
        self.handle = None
        self.focused = False
        if os.name != "nt":
            return

        api = self.api = ctypes.WinDLL("user32", use_last_error=True)
        result = ctypes.c_ssize_t
        callback = ctypes.WINFUNCTYPE(result, ctypes.c_int, wintypes.WPARAM, wintypes.LPARAM)
        api.SetWindowsHookExW.argtypes = (ctypes.c_int, callback, wintypes.HINSTANCE, wintypes.DWORD)
        api.SetWindowsHookExW.restype = wintypes.HANDLE
        api.CallNextHookEx.argtypes = (wintypes.HANDLE, ctypes.c_int, wintypes.WPARAM, wintypes.LPARAM)
        api.CallNextHookEx.restype = result
        api.UnhookWindowsHookEx.argtypes = (wintypes.HANDLE,)
        api.GetAncestor.argtypes = (wintypes.HWND, wintypes.UINT)
        api.GetAncestor.restype = wintypes.HWND
        self.top_handle = api.GetAncestor(self.window_handle, 2)  # GA_ROOT
        api.IsChild.argtypes = (wintypes.HWND, wintypes.HWND)
        api.IsChild.restype = wintypes.BOOL
        api.GetKeyState.argtypes = (ctypes.c_int,)
        api.GetKeyState.restype = ctypes.c_short
        self.callback = callback(self.handle_key)
        self.handle = api.SetWindowsHookExW(3, self.callback, None, ctypes.windll.kernel32.GetCurrentThreadId())

    def handle_key(self, code, removal, address):
        if code == 0 and removal == 1:
            message = ctypes.cast(address, ctypes.POINTER(wintypes.MSG)).contents
            score = physical_score(message.lParam, message.wParam) if message.message == 0x0100 else None
            hwnd = message.hWnd
            if (score is not None and hwnd and hwnd != self.position_handle
                    and (hwnd == self.window_handle or self.api.IsChild(self.window_handle, hwnd)
                         or (self.focused and hwnd == self.top_handle))
                    and not any(self.api.GetKeyState(vk) < 0 for vk in (0x11, 0x12))):
                self.pending.append(score)
                message.message = 0  # WM_NULL, so Tk does not process it again.
        return self.api.CallNextHookEx(self.handle, code, removal, address)

    def close(self):
        if self.handle:
            self.api.UnhookWindowsHookEx(self.handle)
            self.handle = None
        self.pending.clear()
