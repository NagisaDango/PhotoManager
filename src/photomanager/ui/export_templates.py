"""Static comparison templates and alpha-window recognition."""
from functools import lru_cache
from pathlib import Path
import json
from uuid import uuid4
from time import time

from PIL import Image, ImageColor, ImageOps
from photomanager.storage.paths import data_dir

RATIOS = (4 / 3, 16 / 9)
RATIO_TOLERANCE = .025
MAX_PIXELS = 150_000_000


def recognize(image):
    import cv2
    import numpy as np

    alpha = np.asarray(image.getchannel("A"))
    contours, _ = cv2.findContours((alpha < 128).astype("uint8"), cv2.RETR_EXTERNAL, cv2.CHAIN_APPROX_SIMPLE)
    boxes = []
    windows = []
    error = ""
    for contour in contours:
        if cv2.contourArea(contour) < 16:
            continue
        (x, y), (w, h), angle = cv2.minAreaRect(contour)
        if w < h:
            w, h, angle = h, w, angle + 90
        angle = (angle + 90) % 180 - 90
        box = cv2.boxPoints(((x, y), (w, h), angle))
        boxes.append(box.tolist())
        ratio = min(RATIOS, key=lambda ratio: abs(w / max(1, h) - ratio))
        if (min(w, h) < 8 or abs(w / max(1, h) / ratio - 1) > RATIO_TOLERANCE
                or cv2.contourArea(contour) / max(1, w*h) < .98
                or cv2.approxPolyDP(contour, max(1, min(w,h)*.008), True).shape[0] != 4
                or min(box[:, 0]) <= 0 or min(box[:, 1]) <= 0
                or max(box[:, 0]) >= image.width-1 or max(box[:, 1]) >= image.height-1):
            error = "窗口不完整、触及边缘或无法准确识别。"
        windows.append([float(x), float(y), float(w), float(h), float(angle), ratio])
    if len(windows) != 2:
        return [], boxes, "需要两个独立的透明矩形窗口。", ""
    if windows[0][-1] != windows[1][-1]:
        error = "两个窗口的比例必须一致。"
    if cv2.intersectConvexConvex(*(np.asarray(b, dtype="float32") for b in boxes))[0] > 1:
        error = "窗口互相重叠。"
    axis = 0 if abs(windows[0][1]-windows[1][1]) < min(w[3] for w in windows)*.25 else 1
    windows.sort(key=lambda w: (w[axis], w[1-axis]))
    warning = "两个窗口尺寸不同，可以保存。" if abs(windows[0][2]-windows[1][2]) > 2 else ""
    return windows, boxes, error, warning


def library():
    return data_dir() / "ExportTemplates"


def templates():
    result = []
    for file in sorted(library().glob("*/template.json")):
        try:
            item = json.loads(file.read_text(encoding="utf-8"))
            if item["version"] == 1:
                if "imported" not in item:
                    item["imported"] = legacy_imported(item)
                result.append(item)
        except (OSError, ValueError, KeyError, TypeError):
            continue
    return result


def legacy_imported(item):
    # Older templates did not store their creation route. Imported backgrounds
    # fill a transparent canvas and precede the two recognized windows.
    layers = item.get("layers", [])
    if item.get("color") != "#00000000" or len(layers) not in (2, 3):
        return False
    first, second = layers[:2]
    w, h = item["size"]
    return (first["kind"] == "image" and second["kind"] == "photos"
            and first["rect"] == [w/2, h/2, w, h, 0]
            and (len(layers) == 2 or layers[2]["kind"] == "image"))


def save(template, *, copy=False):
    from shutil import copy2

    item = dict(template)
    if copy or not item.get("id"):
        item["id"] = uuid4().hex
    folder = library() / item["id"]
    folder.mkdir(parents=True, exist_ok=True)
    item["layers"] = [dict(layer) for layer in item["layers"]]
    for layer in item["layers"]:
        if layer["kind"] != "image":
            continue
        source = Path(layer["path"])
        if source.parent != folder:
            target = folder / (uuid4().hex + source.suffix.lower())
            copy2(source, target)
            layer["path"] = str(target)
    item.update(version=1, updated=time())
    thumb = render(item, (None, None), min(1, 400/max(item["size"])))
    thumb.thumbnail((400, 400))
    thumb.save(folder / "thumbnail.png")
    pending = folder / "template.tmp"
    pending.write_text(json.dumps(item, ensure_ascii=False), encoding="utf-8")
    pending.replace(folder / "template.json")
    return item


@lru_cache(maxsize=8)
def preview_asset(path, modified):
    with Image.open(path) as picture:
        picture = ImageOps.exif_transpose(picture).convert("RGBA")
        picture.thumbnail((1200, 1200))
        return picture


def render(template, photos, scale, *, preview=True):
    size = tuple(max(1, round(v * scale)) for v in template["size"])
    if max(size) > 32768 or size[0]*size[1] > MAX_PIXELS:
        raise ValueError("输出尺寸超出可用范围，请降低分辨率。")
    canvas = Image.new("RGBA", size, ImageColor.getcolor(template["color"], "RGBA"))
    for layer in template["layers"]:
        if not layer.get("visible", True):
            continue
        if layer["kind"] == "photos":
            roles = (1, 0) if layer.get("reference_front") else (0, 1)
            for role in roles:
                window = layer["windows"][role]
                place(canvas, photos[role], window, scale, stretch=role == 0 and abs(window[-1] - 16/9) < .001)
        else:
            path = Path(layer["path"])
            if preview:
                asset = preview_asset(path, path.stat().st_mtime_ns)
            else:
                with Image.open(path) as picture:
                    asset = ImageOps.exif_transpose(picture).convert("RGBA")
            place(canvas, asset, layer["rect"], scale, layer=layer)
    return canvas


def place(canvas, photo, rect, scale, *, layer=None, stretch=False):
    x, y, w, h, angle = rect[:5]
    size = max(1, round(w*scale)), max(1, round(h*scale))
    if size[0]*size[1] > MAX_PIXELS:
        raise ValueError("图层尺寸过大。")
    if photo is None:
        image = Image.new("RGBA", size, "#8498aa")
    elif stretch:
        image = photo.resize(size, Image.Resampling.LANCZOS).convert("RGBA")
    elif layer is None:
        # Preserve the source aspect ratio and center it inside the window.
        fitted = ImageOps.contain(photo, size, Image.Resampling.LANCZOS).convert("RGBA")
        image = Image.new("RGBA", size, "#17191c")
        image.alpha_composite(fitted, ((size[0]-fitted.width)//2, (size[1]-fitted.height)//2))
    else:
        image = photo.resize(size, Image.Resampling.LANCZOS).convert("RGBA")
        if layer.get("flip_x"):
            image = ImageOps.mirror(image)
        if layer.get("flip_y"):
            image = ImageOps.flip(image)
        if layer.get("opacity", 100) != 100:
            image.putalpha(image.getchannel("A").point(lambda a: round(a*layer["opacity"]/100)))
    if angle:
        image = image.rotate(-angle, Image.Resampling.BICUBIC, expand=True)
    canvas.alpha_composite(image, (round(x*scale-image.width/2), round(y*scale-image.height/2)))


def default_template(size=(1200, 1600), ratio=16/9):
    w, h = size
    width = min(w*.8, h*.37*ratio)
    return {"name": "新模板", "size": list(size), "color": "#ffffff",
            "layers": [{"kind": "photos", "name": "照片模板",
                        "windows": [[w/2, h*f, width, width/ratio, 0, ratio] for f in (.28, .72)]}]}


def photo_layer(template):
    return next(layer for layer in template["layers"] if layer["kind"] == "photos")
