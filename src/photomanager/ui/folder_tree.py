"""Lazy folder navigation for the photo browser."""
import os
from photomanager.ui.drawn_controls import CanvasScrollbar
from pathlib import Path
from tkinter import ttk

from .dpi import layout_units


class FolderTree(ttk.Frame):
    def __init__(self, parent, open_folder, current_folder, *, root=None):
        super().__init__(parent, width=layout_units(250))
        self.pack_propagate(False)
        self.open_folder = open_folder
        self.current_folder = current_folder
        ttk.Label(self, text="文件夹").pack(anchor="w", pady=layout_units((0, 6)))
        self.tree = ttk.Treeview(self, show="tree", selectmode="browse", style="Browser.Treeview")
        scroll = CanvasScrollbar(self, command=self.tree.yview, style="Design.Vertical.TScrollbar")
        scroll.pack(side="right", fill="y")
        self.tree.configure(yscrollcommand=scroll.set)
        self.tree.pack(side="left", fill="both", expand=True)
        self.paths = {}
        self.nodes = {}
        self.loaded = set()
        self.root_folder = root
        drives = [root] if root else os.listdrives() if os.name == "nt" else [Path.home().anchor]
        for drive in drives:
            self.add("", Path(drive))
        self.tree.bind("<<TreeviewOpen>>", lambda _: self.expand(self.tree.focus()))
        self.tree.bind("<<TreeviewSelect>>", self.select)

    def add(self, parent, path):
        node = self.tree.insert(parent, "end", text=path.name or str(path))
        self.paths[node] = path
        self.nodes[path] = node
        self.tree.insert(node, "end")
        return node

    def expand(self, node):
        if node not in self.paths or node in self.loaded:
            return
        self.reload(node)

    def reload(self, node):
        try:
            with os.scandir(self.paths[node]) as entries:
                folders = sorted((Path(entry.path) for entry in entries if entry.is_dir()),
                                 key=lambda path: path.name.casefold())
        except OSError:
            return
        self.loaded.add(node)
        existing = {self.paths.get(child): child for child in self.tree.get_children(node)}
        for folder in folders:
            child = existing.pop(folder, None)
            if child is None:
                self.add(node, folder)
            else:
                self.tree.move(child, node, "end")
        for child in existing.values():
            self.remove(child)

    def remove(self, node):
        for child in self.tree.get_children(node):
            self.remove(child)
        path = self.paths.pop(node, None)
        if path is not None:
            self.nodes.pop(path, None)
        self.loaded.discard(node)
        self.tree.delete(node)

    def refresh(self, path):
        # Refresh parents first so a removed branch is never scanned again.
        for node in sorted(self.loaded, key=lambda item: len(self.paths[item].parts)):
            if node in self.paths:
                self.reload(node)
        self.reveal(path)
        node = self.nodes.get(path)
        if node is not None and node not in self.loaded:
            self.expand(node)
            self.tree.item(node, open=True)

    def select(self, _):
        selected = self.tree.selection()
        path = self.paths.get(selected[0]) if selected else None
        if path is not None and path != self.current_folder():
            self.open_folder(path)
            if path != self.current_folder():
                self.reveal(self.current_folder())

    def reveal(self, path):
        for ancestor in reversed(path.parents):
            if self.root_folder is not None and not ancestor.is_relative_to(self.root_folder):
                continue
            node = self.nodes.get(ancestor)
            if node is None and ancestor == Path(path.anchor):
                node = self.add("", ancestor)
            if node is not None:
                self.expand(node)
                self.tree.item(node, open=True)
        node = self.nodes.get(path)
        if node is None and path == Path(path.anchor):
            node = self.add("", path)
        if node is not None:
            self.tree.selection_set(node)
            self.tree.focus(node)
            self.tree.see(node)
