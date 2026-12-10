"""Lazy folder navigation for the photo browser."""
import os
from pathlib import Path
from tkinter import ttk

from .dpi import layout_units


class FolderTree(ttk.Frame):
    def __init__(self, parent, open_folder, current_folder):
        super().__init__(parent, width=layout_units(250))
        self.pack_propagate(False)
        self.open_folder = open_folder
        self.current_folder = current_folder
        ttk.Label(self, text="文件夹").pack(anchor="w", pady=layout_units((0, 6)))
        self.tree = ttk.Treeview(self, show="tree", selectmode="browse", style="Browser.Treeview")
        scroll = ttk.Scrollbar(self, command=self.tree.yview, style="Strip.Vertical.TScrollbar")
        scroll.pack(side="right", fill="y")
        self.tree.configure(yscrollcommand=scroll.set)
        self.tree.pack(side="left", fill="both", expand=True)
        self.paths = {}
        self.nodes = {}
        self.loaded = set()
        drives = os.listdrives() if os.name == "nt" else [Path.home().anchor]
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
        try:
            with os.scandir(self.paths[node]) as entries:
                folders = sorted((Path(entry.path) for entry in entries if entry.is_dir()),
                                 key=lambda path: path.name.casefold())
        except OSError:
            return
        self.loaded.add(node)
        self.tree.delete(*self.tree.get_children(node))
        for folder in folders:
            self.add(node, folder)

    def select(self, _):
        selected = self.tree.selection()
        path = self.paths.get(selected[0]) if selected else None
        if path is not None and path != self.current_folder():
            self.open_folder(path)
            if path != self.current_folder():
                self.reveal(self.current_folder())

    def reveal(self, path):
        for ancestor in reversed(path.parents):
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
