"""Confirm the exact directory write plan before moving files."""
import os
from collections import Counter
import tkinter as tk
from photomanager.ui.popup import PopupWindow
from tkinter import filedialog, ttk
from pathlib import Path

from .controls import RoundedAction
from .drawn_controls import CanvasScrollbar, RoundedEntry
from .dpi import layout_units, window_size
from photomanager.domain.catalog import MissingGroupFiles
from photomanager.vision.photo_decode import JPEG_FORMATS, RAW_FORMATS


def show_write_preview(parent, catalog, operation, record, write, source_mode):
    dialog = PopupWindow(parent)
    dialog.title("写入磁盘")
    width, height = window_size(dialog, 720, 720)
    dialog.geometry(f"{min(width, parent.winfo_screenwidth()-40)}x{min(height, parent.winfo_screenheight()-90)}")
    dialog.transient(parent)
    dialog.grab_set()
    body = ttk.Frame(dialog, padding=layout_units(14))
    body.pack(fill="both", expand=True)

    def section(title):
        ttk.Separator(body).pack(fill="x", pady=layout_units(6))
        ttk.Label(body, text=title).pack(anchor="w")

    ttk.Label(body, text="写入磁盘").pack(anchor="w")
    ttk.Label(body, text="按照当前场景分组整理实际文件夹。", style="Muted.TLabel").pack(anchor="w")
    section("文件来源")
    dual = source_mode == "RAW + JPEG"
    raw_root = catalog.source.raw_folder or catalog.root

    def source_row(title, path):
        row = ttk.Frame(body)
        row.pack(fill="x", pady=layout_units(2))
        ttk.Label(row, text=title, width=10).pack(side="left")
        field = RoundedEntry(row)
        field.insert(0, str(path))
        field.configure(state="readonly")
        field.pack(side="left", expand=True, fill="x")
        RoundedAction(row, text="打开", command=lambda: os.startfile(path)).pack(side="right")

    source_row("JPEG 原目录" if dual or source_mode == "JPEG" else "照片目录", catalog.root)
    if dual:
        source_row("RAW 原目录", raw_root)
    section("写入方式")
    methods = {
        "JPEG": (("jpeg", "仅整理 JPEG"),),
        "RAW": (("raw", "仅整理 RAW"),),
        "RAW + JPEG": (("separate", "RAW + JPEG 分别存放"), ("mixed", "RAW + JPEG 混合存放")),
    }.get(source_mode, (("original", "按当前分组整理照片"),))
    mode = tk.StringVar(dialog, "mixed" if dual and not catalog.source.raw_folder else methods[0][0])
    sidecars = tk.BooleanVar(dialog, True)
    covers = tk.BooleanVar(dialog, True)
    approved = []
    for value, label in methods:
        ttk.Radiobutton(body, text=label, value=value, variable=mode,
                        command=lambda: refresh()).pack(anchor="w")
    target_box = ttk.LabelFrame(body, text="目标目录", padding=layout_units(6))
    target_kind = tk.StringVar(dialog, "JPEG 原目录")
    custom = None
    target_text = tk.StringVar(dialog)
    try:
        common = Path(os.path.commonpath((catalog.root, raw_root))) if catalog.root != raw_root else catalog.root.parent
    except ValueError:
        common = None
    locations = {"共同父目录": common, "JPEG 原目录": catalog.root, "RAW 原目录": raw_root}
    for label in (*locations, "自定义目录"):
        btn = ttk.Radiobutton(target_box, text=label, variable=target_kind, value=label,
                              command=lambda: refresh())
        btn.pack(anchor="w")
        if label == "共同父目录" and common is None:
            btn.state(["disabled"])
    target_row = ttk.Frame(target_box)
    target_row.pack(fill="x")
    RoundedEntry(target_row, textvariable=target_text, state="readonly").pack(side="left", fill="x", expand=True)

    def pick_target():
        nonlocal custom
        selected = filedialog.askdirectory(parent=dialog, initialdir=custom or catalog.root, mustexist=True)
        if selected:
            custom = Path(selected).resolve()
            target_kind.set("自定义目录")
            refresh()

    RoundedAction(target_row, text="选择目录", command=pick_target).pack(side="right")

    def destination():
        return locations.get(target_kind.get(), custom) if mode.get() == "mixed" else None

    xmp_option = ttk.Checkbutton(body, text="同时移动关联的 XMP 附属文件", variable=sidecars,
                                 command=lambda: refresh())
    cover_option = ttk.Checkbutton(body, text="将组封面设为文件夹图标", variable=covers,
                                   command=lambda: refresh())
    cover_option.pack(anchor="w")
    section("目录结构预览")
    footer = ttk.Frame(body)
    footer.pack(side="bottom", fill="x", pady=layout_units(5))
    summary = ttk.Label(body)
    note = ttk.Label(body, style="Muted.TLabel")
    note.pack(side="bottom", anchor="w")
    summary.pack(side="bottom", anchor="w", pady=layout_units(5))
    frame = ttk.Frame(body)
    frame.pack(fill="both", expand=True)
    tree = ttk.Treeview(frame, show="tree", height=6, style="Browser.Treeview")
    scroll = CanvasScrollbar(frame, command=tree.yview)
    tree.configure(yscrollcommand=scroll.set_auto)
    tree.pack(side="left", fill="both", expand=True)

    def confirm():
        args = approved.copy(), mode.get(), bool(xmp_option.winfo_manager()) and sidecars.get(), covers.get(), destination()
        dialog.destroy()
        write(*args)

    submit = RoundedAction(footer, text="确认写入", command=confirm, style="Accent.TButton")
    submit.pack(side="right")
    RoundedAction(footer, text="取消", command=dialog.destroy).pack(side="right", padx=layout_units(5))

    def refresh():
        tree.delete(*tree.get_children())
        approved.clear()
        submit.state(["disabled"])
        note.configure(text=f"写入前检查文件冲突，并记录原路径。分组记录：{record.name}")
        xmp_option.pack_forget()
        try:
            target = destination()
            if mode.get() == "mixed":
                target_box.pack(before=cover_option, fill="x")
                target_text.set(str(target) if target else "")
                if target is None:
                    raise ValueError("请选择自定义目标目录。")
            else:
                target_box.pack_forget()
            plan = catalog.move_plan(mode.get(), destination=target)
            if any(side for source, _ in plan for side in catalog.xmp_files(source)):
                xmp_option.pack(before=cover_option, anchor="w")
                if sidecars.get():
                    plan = catalog.move_plan(mode.get(), sidecars=True, destination=target)
            approved.extend(plan)
            folders = {}
            roots = {}
            counts = Counter()
            for source, target in approved:
                folder = target.parent
                if folder not in folders:
                    base = folder.parent
                    if base not in roots:
                        roots[base] = tree.insert("", "end", text=str(base), open=True)
                    folders[folder] = tree.insert(roots[base], "end", text=folder.name, open=len(folders) < 2)
                tree.insert(folders[folder], "end", text=target.name)
                suffix = source.suffix.lower()
                counts["JPG" if suffix in JPEG_FORMATS else "RAW" if suffix in RAW_FORMATS else
                       "XMP" if suffix == ".xmp" else "其他"] += 1
            group_ids = {g.id for g, folder, _ in operation.cover_folders(catalog, approved, mode.get(), destination())
                         if covers.get() or folder in folders}
            summary.configure(text="涉及分组  " + str(len(group_ids)) + "     " +
                              "     ".join(f"{kind} 文件  {count:,}" for kind, count in counts.items()))
            if approved or group_ids:
                submit.state(["!disabled"])
            if not approved:
                note.configure(text="仅更新分组目录封面" if group_ids else "没有需要写入的文件。")
        except MissingGroupFiles as error:
            count = sum(len(names) for _, names in error.groups)
            summary.configure(text=f"无法写入 · {len(error.groups)} 组缺失 {count} 个原片文件")
            note.configure(text=str(error))
            for group, names in error.groups:
                node = tree.insert("", "end", text=group, open=True)
                for name in names:
                    tree.insert(node, "end", text=name)
        except (ValueError, OSError) as error:
            summary.configure(text="无法写入")
            note.configure(text=str(error))

    dialog.bind("<Escape>", lambda _: dialog.destroy())
    refresh()
