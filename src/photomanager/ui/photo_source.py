"""Browse-page controls for choosing and checking photo sources."""
from photomanager.ui.drawn_controls import RoundedEntry, CanvasScrollbar
from photomanager.ui.controls import RoundedAction
from pathlib import Path
import tkinter as tk
from tkinter import filedialog, ttk

from photomanager.domain.catalog import FORMATS
from photomanager.domain.photo_source import PhotoSource, SOURCE_MODES, scan_source
from photomanager.vision.photo_decode import JPEG_FORMATS, RAW_FORMATS
from .dpi import layout_units


class PhotoSourcePanel(ttk.Frame):
    def __init__(self, parent, apply):
        super().__init__(parent, padding=layout_units((0, 6, 0, 0)))
        self.apply = apply
        self.mode = tk.StringVar(master=self)
        self.split = tk.BooleanVar(master=self)
        self.jpeg = tk.StringVar(master=self)
        self.raw = tk.StringVar(master=self)
        self.feedback = tk.StringVar(master=self)
        self.mode_caption = tk.StringVar(master=self)
        ttk.Label(self, textvariable=self.mode_caption).pack(anchor="w", pady=layout_units((0, 4)))
        self.path_rows = ttk.Frame(self)
        self.path_rows.columnconfigure(1, weight=1)
        for row, (label, value) in enumerate((("JPEG 文件夹", self.jpeg), ("RAW 文件夹", self.raw))):
            ttk.Label(self.path_rows, text=label).grid(row=row, column=0, sticky="w", padx=(0, layout_units(8)))
            RoundedEntry(self.path_rows, textvariable=value).grid(row=row, column=1, sticky="ew", pady=layout_units(2))
            RoundedAction(self.path_rows, text="浏览…", command=lambda value=value: self.choose(value)).grid(
                row=row, column=2, padx=layout_units(6))
        self.split_button = ttk.Checkbutton(self, text="RAW 和 JPEG 分开存放",
                                            variable=self.split, command=self.update_layout)
        actions = self.actions = ttk.Frame(self)
        actions.pack(fill="x")
        RoundedAction(actions, text="预览配对", command=self.preview).pack(side="left")
        self.confirm = RoundedAction(actions, text="应用格式", command=self.commit, style="Accent.TButton")
        self.confirm.pack(side="left", padx=layout_units(6))
        self.details = RoundedAction(actions, text="查看未配对", command=self.show_unpaired)
        self.details.pack(side="left", padx=layout_units((0, 6)))
        RoundedAction(actions, text="取消", command=self.pack_forget).pack(side="left")
        ttk.Label(self, textvariable=self.feedback, style="Muted.TLabel").pack(anchor="w", pady=layout_units((4, 0)))
        for value in (self.jpeg, self.raw, self.split, self.mode):
            value.trace_add("write", self.invalidate)

    def open(self, folder, selection, mode=None):
        self.jpeg.set(str(folder))
        self.raw.set(str(selection.raw_folder) if selection.raw_folder else "")
        self.mode.set(mode or selection.mode)
        self.mode_caption.set(f"格式 · {self.mode.get()}")
        self.split.set(bool(selection.raw_folder))
        self.update_layout()
        self.pack(fill="x")

    def invalidate(self, *_):
        self.checked = None
        self.result = None
        self.details.state(["disabled"])
        self.feedback.set("")
        self.confirm.state(["disabled"])

    def update_layout(self):
        self.split_button.pack_forget()
        self.path_rows.pack_forget()
        if self.mode.get() == "RAW + JPEG":
            self.split_button.pack(before=self.actions, anchor="w")
            if self.split.get():
                self.path_rows.pack(before=self.actions, fill="x")

    def choose(self, value):
        initial = Path(value.get()) if value.get() else Path(self.jpeg.get())
        picked = filedialog.askdirectory(parent=self, initialdir=initial)
        if picked:
            value.set(picked)

    def preview(self):
        try:
            folder = Path(self.jpeg.get().strip()).expanduser().resolve()
            split = self.split.get() and self.mode.get() == "RAW + JPEG"
            if split and not self.raw.get().strip():
                raise ValueError("请选择 RAW 文件夹。")
            raw = Path(self.raw.get().strip()).expanduser().resolve() if split else None
            if not folder.is_dir() or (raw is not None and not raw.is_dir()):
                raise ValueError("请选择存在的照片目录。")
            if raw is not None and (raw.is_relative_to(folder) or folder.is_relative_to(raw)):
                raise ValueError("两个目录请分开选；RAW 和 JPEG 放在一起时，取消勾选分开存放。")
            selection = PhotoSource(self.mode.get(), raw)
            result = scan_source(folder, selection, FORMATS)
        except (OSError, ValueError) as error:
            self.feedback.set(str(error))
            return
        summary = result.summary()
        if result.ambiguous:
            names = ", ".join(result.ambiguous[:5])
            summary += f" · {len(result.ambiguous)} 个重名主文件名保留为单张（{names}）"
        self.feedback.set(f"{len(result.photos)} 张照片 · {summary}")
        self.checked = folder, selection
        self.result = result
        self.details.state(["!disabled" if result.raw_only or result.jpeg_only else "disabled"])
        self.confirm.state(["!disabled"])

    def show_unpaired(self):
        if self.result is None:
            return
        window = tk.Toplevel(self)
        window.title("未配对的照片")
        window.transient(self.winfo_toplevel())
        body = ttk.Frame(window, padding=layout_units(12))
        body.pack(fill="both", expand=True)
        text = tk.Text(body, wrap="none", width=76, height=16)
        scroll = CanvasScrollbar(body, command=text.yview)
        scroll.pack(side="right", fill="y")
        text.configure(yscrollcommand=scroll.set)
        text.pack(side="left", fill="both", expand=True)
        for title, formats in (("仅 RAW", RAW_FORMATS), ("仅 JPEG", JPEG_FORMATS)):
            paths = sorted((path for path in self.result.photos
                            if path.suffix.lower() in formats and path not in self.result.pairs),
                           key=lambda path: path.name.casefold())
            names = "\n".join(str(path) for path in paths)
            text.insert("end", f"{title} · {len(paths)} 张\n{names}\n\n")
        text.configure(state="disabled")

    def commit(self):
        if self.checked is not None and self.apply(*self.checked):
            self.pack_forget()
