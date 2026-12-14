"""Choose the source folders for a new RAW + JPEG workspace."""
from pathlib import Path
import tkinter as tk
from photomanager.ui.popup import PopupWindow
from tkinter import filedialog, ttk

from photomanager.domain.photo_source import PhotoSource
from photomanager.vision.photo_decode import JPEG_FORMATS, RAW_FORMATS
from .controls import RoundedAction, SegmentedSwitch
from .drawn_controls import RoundedEntry
from .dpi import layout_units


def require_photos(folder, formats, label):
    if not any(path.suffix.lower() in formats and path.is_file() for path in folder.iterdir()):
        raise ValueError(f"所选目录中没有 {label} 照片。")


def choose_dual_source(parent, initial, apply):
    dialog = PopupWindow(parent)
    dialog.title("打开 RAW + JPEG 照片")
    dialog.transient(parent)
    dialog.grab_set()
    body = ttk.Frame(dialog, padding=layout_units(18))
    body.pack(fill="both", expand=True)
    ttk.Label(body, text="文件来源").pack(anchor="w")
    mode = tk.StringVar(dialog, "同一文件夹")
    jpeg = tk.StringVar(dialog)
    raw = tk.StringVar(dialog)
    feedback = tk.StringVar(dialog)
    switch = SegmentedSwitch.for_variable(body, mode, ("同一文件夹", "不同文件夹"),
                                          lambda: refresh(), width=230)
    switch.pack(anchor="w", pady=layout_units(8))

    def row(variable):
        frame = ttk.Frame(body)
        title = ttk.Label(frame)
        title.pack(anchor="w")
        field = ttk.Frame(frame)
        field.pack(fill="x")

        def browse():
            picked = filedialog.askdirectory(parent=dialog, initialdir=initial, mustexist=True)
            if picked:
                variable.set(picked)

        RoundedEntry(field, textvariable=variable, width=46).pack(side="left", fill="x", expand=True)
        RoundedAction(field, text="浏览…", command=browse).pack(side="right")
        return frame, title

    first, caption = row(jpeg)
    first.pack(fill="x")
    second, raw_caption = row(raw)
    raw_caption.configure(text="RAW 文件夹")
    hint = ttk.Label(body, textvariable=feedback, style="Muted.TLabel")
    hint.pack(anchor="w", pady=layout_units(10))
    ttk.Separator(body).pack(fill="x")
    footer = ttk.Frame(body)
    footer.pack(fill="x", pady=layout_units((8, 0)))

    def confirm():
        try:
            folder = Path(jpeg.get().strip()).expanduser().resolve()
            other = Path(raw.get().strip()).expanduser().resolve() if mode.get() == "不同文件夹" else None
            if other and (folder.is_relative_to(other) or other.is_relative_to(folder)):
                raise ValueError("请选择两个独立的目录，或切换到同一文件夹。")
            require_photos(folder, JPEG_FORMATS, "JPEG")
            require_photos(other or folder, RAW_FORMATS, "RAW")
            if apply(folder, PhotoSource("RAW + JPEG", other)):
                dialog.destroy()
        except (OSError, ValueError) as error:
            feedback.set(str(error))

    submit = RoundedAction(footer, text="打开照片", command=confirm, style="Accent.TButton")
    submit.pack(side="right")
    RoundedAction(footer, text="取消", command=dialog.destroy).pack(side="right", padx=layout_units(6))

    def refresh(*_):
        split = mode.get() == "不同文件夹"
        caption.configure(text="JPEG 文件夹" if split else "RAW + JPEG 文件夹")
        if split:
            second.pack(before=hint, fill="x", pady=layout_units((8, 0)))
        else:
            second.pack_forget()
        ready = jpeg.get().strip() and (not split or raw.get().strip())
        submit.state(["!disabled" if ready else "disabled"])
        feedback.set("先临时关联，产生业务数据后自动保存。" if split else "加载后自动关联同名 RAW 与 JPEG 文件。")

    for variable in (jpeg, raw):
        variable.trace_add("write", refresh)
    dialog.bind("<Escape>", lambda _: dialog.destroy())
    refresh()
