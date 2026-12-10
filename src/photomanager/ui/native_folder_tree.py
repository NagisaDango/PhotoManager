"""Windows Shell namespace tree hosted inside the Tk browser sidebar."""
from contextlib import contextmanager
import ctypes as C
from ctypes import wintypes as W
import os
from pathlib import Path
from tkinter import ttk
from uuid import UUID

from .dpi import layout_units

PTR = C.c_void_p
OUT = C.POINTER(PTR)
DWORD = W.DWORD
HRESULT = C.c_long

# CLSID_NameSpaceTreeControl and the interfaces used by the host.
TREE_CLASS = "AE054212-3535-4430-83ED-D501AA6680E6"
TREE_INTERFACE = "028212A3-B627-47E9-8856-C14265554E4F"
ITEM_INTERFACE = "43826D1E-E718-42EE-BC55-A1E261C37BFE"
WINDOW_INTERFACE = "00000114-0000-0000-C000-000000000046"
DESKTOP_FOLDER = "B4BFCC3A-DB2C-424C-B029-7FE99A87C641"

# IUnknown methods occupy slots 0–2. Other slots follow the Windows SDK declarations.
INITIALIZE, APPEND_ROOT, REMOVE_ROOTS = 3, 6, 9
SET_ITEM_STATE, GET_SELECTED_ITEMS, ENSURE_VISIBLE = 11, 13, 16
ITEM_AT, DISPLAY_NAME, GET_WINDOW = 8, 5, 3
TREE_STYLE = 0x1 | 0x8 | 0x40 | 0x80 | 0x1000 | 0x10000 | 0x20000
FOLDERS_ONLY, HIDDEN_EXPANDED, SELECTED = 0x20, 0x3, 0x1
FILESYSTEM_PATH = 0x80058000
SET_BACKGROUND, SET_TEXT_COLOR = 0x111D, 0x111E


class ScrollInfo(C.Structure):
    _fields_ = [("size", W.UINT), ("mask", W.UINT), ("minimum", C.c_int),
                ("maximum", C.c_int), ("page", W.UINT), ("position", C.c_int),
                ("tracking_position", C.c_int)]


def guid(value):
    return (C.c_ubyte * 16).from_buffer_copy(UUID(value).bytes_le)


def com(pointer, slot, argument_types, *args, result=HRESULT):
    vtable = C.cast(pointer, C.POINTER(C.POINTER(PTR))).contents
    return C.WINFUNCTYPE(result, PTR, *argument_types)(vtable[slot])(pointer, *args)


def checked(result, operation):
    if result < 0:
        raise OSError(f"{operation} 失败（0x{result & 0xffffffff:08X}）")


@contextmanager
def released(pointer):
    try:
        yield pointer
    finally:
        if pointer:
            com(pointer, 2, (), result=W.ULONG)


class NativeFolderTree(ttk.Frame):
    def __init__(self, parent, open_folder, current_folder):
        if os.name != "nt":
            raise OSError("Windows 原生目录树仅在 Windows 上可用。")
        super().__init__(parent, width=layout_units(250))
        self.pack_propagate(False)
        self.open_folder, self.current_folder = open_folder, current_folder
        self.ole = C.OleDLL("ole32")
        self.shell = C.OleDLL("shell32")
        self.user = C.WinDLL("user32")
        self.tree = PTR()
        self.child = W.HWND()
        self.timer = None
        self.last = None
        self.com_initialized = False
        self.bind("<Destroy>", self.destroy_tree, add=True)

        ttk.Label(self, text="文件夹").pack(anchor="w", pady=layout_units((0, 6)))
        self.host = ttk.Frame(self)
        self.host.pack(side="left", fill="both", expand=True)
        self.scrollbar = ttk.Scrollbar(self, orient="vertical", style="Strip.Vertical.TScrollbar",
                                       command=self.scroll)
        self.scroll_view = None
        self.scrollbar_width = 0

        try:
            self.start()
        except (OSError, AttributeError):
            self.destroy()
            raise

        self.host.bind("<Configure>", self.resize, add=True)
        self.timer = self.after(120, self.poll_selection)

    def start(self):
        self.ole.CoInitializeEx.argtypes = (PTR, DWORD)
        self.ole.CoInitializeEx(None, 2)  # COINIT_APARTMENTTHREADED
        self.com_initialized = True
        self.ole.CoCreateInstance.argtypes = (PTR, PTR, DWORD, PTR, OUT)
        self.ole.CoCreateInstance(guid(TREE_CLASS), None, 1, guid(TREE_INTERFACE), C.byref(self.tree))
        self.ole.CoTaskMemFree.argtypes = (PTR,)
        self.ole.CoTaskMemFree.restype = None
        self.shell.SHCreateItemInKnownFolder.argtypes = (PTR, DWORD, W.LPCWSTR, PTR, OUT)
        self.shell.SHCreateItemFromParsingName.argtypes = (W.LPCWSTR, PTR, PTR, OUT)
        self.user.GetClientRect.argtypes = (W.HWND, C.POINTER(W.RECT))
        self.user.MoveWindow.argtypes = (W.HWND, C.c_int, C.c_int, C.c_int, C.c_int, W.BOOL)
        self.user.GetScrollInfo.argtypes = (W.HWND, C.c_int, C.POINTER(ScrollInfo))
        self.user.GetDpiForWindow.argtypes = (W.HWND,)
        self.user.GetSystemMetricsForDpi.argtypes = (C.c_int, W.UINT)
        self.user.SendMessageW.argtypes = (W.HWND, W.UINT, W.WPARAM, W.LPARAM)
        self.user.SendMessageW.restype = C.c_ssize_t
        bounds = W.RECT(0, 0, 1, 1)
        checked(com(self.tree, INITIALIZE, (W.HWND, C.POINTER(W.RECT), DWORD),
                    self.host.winfo_id(), C.byref(bounds), TREE_STYLE), "初始化目录树")
        handle = PTR()
        checked(com(self.tree, 0, (PTR, OUT), guid(WINDOW_INTERFACE), C.byref(handle)), "获取目录树窗口")
        with released(handle):
            checked(com(handle, GET_WINDOW, (C.POINTER(W.HWND),), C.byref(self.child)), "获取目录树句柄")
        self.append_desktop()
        self.scroll_view = self.native_tree_view()

    def append_desktop(self):
        desktop = PTR()
        self.shell.SHCreateItemInKnownFolder(guid(DESKTOP_FOLDER), 0, None, guid(ITEM_INTERFACE), C.byref(desktop))
        with released(desktop):
            checked(com(self.tree, APPEND_ROOT, (PTR, DWORD, DWORD, PTR),
                        desktop, FOLDERS_ONLY, HIDDEN_EXPANDED, None), "加载桌面目录树")

    def resize(self, _=None):
        if self.child:
            bounds = W.RECT()
            if self.user.GetClientRect(self.host.winfo_id(), C.byref(bounds)):
                # Let the host clip the system scrollbar; the TreeView still handles scrolling.
                self.user.MoveWindow(self.child, 0, 0, bounds.right + self.scrollbar_width, bounds.bottom, True)

    def scroll_info(self):
        info = ScrollInfo(C.sizeof(ScrollInfo), 0x7)  # SIF_RANGE | SIF_PAGE | SIF_POS
        if self.scroll_view and self.user.GetScrollInfo(self.scroll_view, 1, C.byref(info)):
            return info
        return None

    def sync_scrollbar(self):
        info = self.scroll_info()
        total = info.maximum - info.minimum + 1 if info is not None else 0
        if info is None or not 0 < info.page < total:
            width = 0
            self.scrollbar.pack_forget()
        else:
            first = (info.position - info.minimum) / total
            self.scrollbar.set(first, min(1, first + info.page / total))
            if not self.scrollbar.winfo_manager():
                self.scrollbar.pack(side="right", fill="y", before=self.host)
            dpi = self.user.GetDpiForWindow(self.scroll_view) or 96
            width = self.user.GetSystemMetricsForDpi(2, dpi)  # SM_CXVSCROLL
        if self.scrollbar_width != width:
            self.scrollbar_width = width
            self.resize()

    def scroll(self, action, value, units=None):
        info = self.scroll_info()
        if info is None:
            return
        send = self.user.SendMessageW
        if action == "moveto":
            total = info.maximum - info.minimum + 1
            target = max(info.minimum, min(info.maximum - max(info.page - 1, 0),
                                           info.minimum + round(float(value) * total)))
            # Move the first visible item without changing the selected folder.
            item = send(self.scroll_view, 0x110A, 5, 0)  # TVM_GETNEXTITEM / TVGN_FIRSTVISIBLE
            step = 6 if target > info.position else 7  # TVGN_NEXTVISIBLE / TVGN_PREVIOUSVISIBLE
            for _ in range(abs(target - info.position)):
                if not item:
                    break
                item = send(self.scroll_view, 0x110A, step, item)
            if item:
                send(self.scroll_view, 0x110B, 5, item)  # TVM_SELECTITEM / TVGN_FIRSTVISIBLE
        else:
            count = int(value)
            command = (2 if units == "pages" else 0) + (count > 0)
            for _ in range(abs(count)):
                send(self.scroll_view, 0x0115, command, 0)
        self.sync_scrollbar()

    def native_tree_view(self):
        get_class = self.user.GetClassNameW
        get_class.argtypes = (W.HWND, W.LPWSTR, C.c_int)
        name = C.create_unicode_buffer(64)
        control = self.child.value
        if get_class(control, name, len(name)) and name.value == "SysTreeView32":
            return control
        tree = None
        callback = C.WINFUNCTYPE(W.BOOL, W.HWND, W.LPARAM)

        @callback
        def find(window, _):
            nonlocal tree
            if get_class(window, name, len(name)) and name.value == "SysTreeView32":
                tree = window
                return False
            return True

        self.user.EnumChildWindows.argtypes = (W.HWND, callback, W.LPARAM)
        self.user.EnumChildWindows(control, find, 0)
        return tree

    def set_colors(self, background, foreground):
        view = self.scroll_view
        if not view:
            return
        send = self.user.SendMessageW
        for message, color in ((SET_BACKGROUND, background), (SET_TEXT_COLOR, foreground)):
            rgb = self.winfo_rgb(color)
            color_ref = sum((channel >> 8) << (8 * index) for index, channel in enumerate(rgb))
            send(view, message, 0, color_ref)

    def selected_path(self):
        items = PTR()
        result = com(self.tree, GET_SELECTED_ITEMS, (OUT,), C.byref(items))
        if result < 0 or not items:
            return None
        with released(items):
            item = PTR()
            if com(items, ITEM_AT, (DWORD, OUT), 0, C.byref(item)) < 0 or not item:
                return None
            with released(item):
                name = PTR()
                if com(item, DISPLAY_NAME, (DWORD, OUT), FILESYSTEM_PATH, C.byref(name)) < 0 or not name:
                    return None
                try:
                    return Path(C.wstring_at(name))
                finally:
                    self.ole.CoTaskMemFree(name)

    def poll_selection(self):
        self.timer = None
        if self.winfo_ismapped():
            self.sync_scrollbar()
            path = self.selected_path()
            if path != self.last:
                self.last = path
                if path is not None and path != self.current_folder() and path.is_dir():
                    self.open_folder(path)
                    if path != self.current_folder():
                        self.reveal(self.current_folder())
        if self.winfo_exists():
            self.timer = self.after(120, self.poll_selection)

    def reveal(self, path):
        item = PTR()
        try:
            self.shell.SHCreateItemFromParsingName(str(path), None, guid(ITEM_INTERFACE), C.byref(item))
        except OSError:
            return
        with released(item):
            com(self.tree, ENSURE_VISIBLE, (PTR,), item)
            com(self.tree, SET_ITEM_STATE, (PTR, DWORD, DWORD), item, SELECTED, SELECTED)
        self.last = self.selected_path()

    def refresh(self, path):
        checked(com(self.tree, REMOVE_ROOTS, ()), "刷新目录树")
        self.append_desktop()
        self.reveal(path)

    def destroy_tree(self, event):
        if event.widget is not self:
            return
        if self.timer is not None:
            self.after_cancel(self.timer)
            self.timer = None
        if self.tree:
            com(self.tree, 2, (), result=W.ULONG)
            self.tree = PTR()
        if self.com_initialized:
            self.ole.CoUninitialize()
            self.com_initialized = False
