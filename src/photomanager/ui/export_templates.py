"""Static comparison templates and alpha-window recognition."""
from collections import OrderedDict
from functools import lru_cache, partial
from pathlib import Path
import json
import math
from uuid import uuid4
from time import time

from PIL import Image, ImageChops, ImageColor, ImageFilter, ImageOps
from photomanager.storage.paths import data_dir

RATIOS = (4 / 3, 16 / 9)
RATIO_TOLERANCE = .025
MAX_PIXELS = 150_000_000
MAX_ASSET_BLUR = 40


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
        contour_width, contour_height = w, h
        left, top, pixels_w, pixels_h = cv2.boundingRect(contour)
        if abs(angle) < .001 or abs(abs(angle) - 90) < .001:
            x, y = left + pixels_w / 2, top + pixels_h / 2
            w, h = (pixels_w, pixels_h) if abs(angle) < .001 else (pixels_h, pixels_w)
        else:
            # OpenCV fits pixel centers. In canvas coordinates the centers
            # are offset by half a pixel and a unit pixel square projects
            # onto each rotated axis by |cos(angle)| + |sin(angle)|.
            theta = math.radians(angle)
            coverage = abs(math.cos(theta)) + abs(math.sin(theta))
            x, y = x + .5, y + .5
            w, h = w + coverage, h + coverage
        box = cv2.boxPoints(((x, y), (w, h), angle))
        boxes.append(box.tolist())
        ratio = min(RATIOS, key=lambda ratio: abs(w / max(1, h) - ratio))
        if (min(w, h) < 8 or abs(w / max(1, h) / ratio - 1) > RATIO_TOLERANCE
                or cv2.contourArea(contour) / max(1, contour_width*contour_height) < .98
                or cv2.approxPolyDP(contour, max(1, min(w,h)*.008), True).shape[0] != 4
                or left == 0 or top == 0 or left + pixels_w == image.width or top + pixels_h == image.height
                or min(box[:, 0]) < -.001 or min(box[:, 1]) < -.001
                or max(box[:, 0]) > image.width + .001 or max(box[:, 1]) > image.height + .001):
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
                upgrade_imported_geometry(item)
                result.append(item)
        except (OSError, ValueError, KeyError, TypeError, ImportError):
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


@lru_cache(maxsize=16)
def imported_windows(path, modified):
    with Image.open(path) as image:
        windows, _, error, _ = recognize(image.convert("RGBA"))
    return windows if not error else ()


def upgrade_imported_geometry(item):
    if not item.get("imported") or item.get("window_geometry") == 2:
        return
    path = Path(item["layers"][0]["path"])
    try:
        windows = list(imported_windows(path, path.stat().st_mtime_ns))
    except (OSError, ValueError, ImportError):
        return
    if len(windows) == 2:
        layer = photo_layer(item)
        x, y = layer["windows"][0][:2]
        if math.dist((x, y), windows[1][:2]) < math.dist((x, y), windows[0][:2]):
            windows.reverse()
        layer["windows"] = [window.copy() for window in windows]
        item["window_geometry"] = 2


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
def preview_asset(path, modified, *, full=False):
    with Image.open(path) as picture:
        picture = ImageOps.exif_transpose(picture).convert("RGBA")
        if not full:
            picture.thumbnail((1200, 1200))
        return picture


PREVIEW_OPTIMIZATIONS = (
    ("preview_latest_render", "松手后后台合成（只显示最新结果）"),
    ("preview_keep_controls", "松手时复用右侧参数控件"),
    ("preview_shadow_mask", "复用阴影遮罩"),
    ("preview_layer_stacks", "复用选中层前后的合成结果"),
    ("preview_warm_stack", "后台预合成图层，减少起拖卡顿"),
    ("preview_layer_cache", "缓存已处理的素材图层"),
    ("preview_visibility_region", "图层显隐仅重绘受影响区域"),
    ("preview_thumbnail_cache", "缓存图层缩略图"),
    ("preview_view_cache", "复用缩放和平移预览"),
    ("preview_batch_paint", "合并连续重绘请求"),
)


class ShadowMaskCache:
    def __init__(self):
        self.masks = OrderedDict()
        self.pixels = 0

    def get(self, alpha, spread, size, pad):
        # Color and shadow opacity do not affect the shape of this mask.
        from hashlib import blake2b

        key = alpha.size, blake2b(alpha.tobytes(), digest_size=16).digest(), spread, size
        if key in self.masks:
            self.masks.move_to_end(key)
            return self.masks[key]
        mask = shadow_falloff(alpha, spread, size, pad)
        pixels = mask.width * mask.height
        budget = 8_000_000
        if pixels <= budget:
            while self.pixels + pixels > budget:
                _, old = self.masks.popitem(last=False)
                self.pixels -= old.width * old.height
            self.masks[key] = mask
            self.pixels += pixels
        return mask


class PreviewRegionUnavailable(Exception):
    """The preview region needs source pixels that are not cached."""


def layer_pixel_bounds(rect, scale, layer=None):
    x, y, width, height, angle = rect[:5]
    layer = layer or {}
    padding = (math.ceil(3 * min(layer.get("asset_blur", 0), MAX_ASSET_BLUR) * scale)
               if layer.get("asset_blur", 0) else 0)
    if layer.get("stroke"):
        padding += round(layer.get("stroke_width", 2) * scale)
    w, h = round(width * scale) / 2 + padding, round(height * scale) / 2 + padding
    theta = math.radians(angle)
    c, s = abs(math.cos(theta)), abs(math.sin(theta))
    rx, ry = w*c + h*s + 3, w*s + h*c + 3
    sx = sy = shadow_padding = 0
    if layer.get("shadow"):
        direction, distance, spread, size = shadow_geometry(layer)
        direction = math.radians(direction)
        sx = round(-math.cos(direction) * distance * scale)
        sy = round(math.sin(direction) * distance * scale)
        shadow_padding = math.ceil((spread + size) * scale)
    return (math.floor(x*scale - rx + min(0, sx - shadow_padding)),
            math.floor(y*scale - ry + min(0, sy - shadow_padding)),
            math.ceil(x*scale + rx + max(0, sx + shadow_padding)),
            math.ceil(y*scale + ry + max(0, sy + shadow_padding)))


class LayerPreviewCache:
    """Reuse processed layers when only their position changes."""
    MAX_PIXELS = 12_000_000

    def __init__(self):
        self.images = OrderedDict()
        self.pixels = 0

    def get(self, key, create, *, cache_only=False):
        if key in self.images:
            self.images.move_to_end(key)
            return self.images[key][0]
        if cache_only:
            raise PreviewRegionUnavailable
        result = create()
        image, shadow, _ = result
        pixels = image.width * image.height
        if shadow is not None:
            pixels += shadow.width * shadow.height
        if pixels <= self.MAX_PIXELS:
            while self.pixels + pixels > self.MAX_PIXELS:
                _, (_, removed) = self.images.popitem(last=False)
                self.pixels -= removed
            self.images[key] = result, pixels
            self.pixels += pixels
        return result


class LayerStackPreview:
    """Cache the unchanged lower and upper stacks while editing a single layer."""

    def __init__(self):
        self.key = None

    @staticmethod
    def cache_key(template, photos, scale, selected):
        layers = template["layers"]
        return (tuple(template["size"]), template["color"], scale, selected,
                repr(layers[:selected]), repr(layers[selected+1:]), tuple(id(photo) for photo in photos))

    def prepare(self, template, photos, scale, selected, layer_cache, shadow_cache=None):
        key = self.cache_key(template, photos, scale, selected)
        if self.key == key:
            return
        layers = template["layers"]
        below, above = layers[:selected], layers[selected+1:]
        self.below = render({**template, "layers": below}, photos, scale, layer_cache=layer_cache,
                            shadow_cache=shadow_cache)
        self.above = (render({**template, "layers": above, "color": "#00000000"}, photos, scale,
                             layer_cache=layer_cache, shadow_cache=shadow_cache) if above else None)
        self.key = key

    def render(self, template, photos, scale, selected, layer_cache, shadow_cache=None):
        self.prepare(template, photos, scale, selected, layer_cache, shadow_cache)
        layers = template["layers"]
        canvas = self.below.copy()
        render(template, photos, scale, layer_cache=layer_cache, shadow_cache=shadow_cache, canvas=canvas, layers=layers[selected:selected+1])
        if self.above is not None:
            canvas.alpha_composite(self.above)
        return canvas


def render(template, photos, scale, *, preview=True, layer_cache=None, shadow_cache=None, canvas=None, layers=None,
           region=None, cache_only=False):
    size = tuple(max(1, round(v * scale)) for v in template["size"])
    if max(size) > 32768 or size[0]*size[1] > MAX_PIXELS:
        raise ValueError("输出尺寸超出可用范围，请降低分辨率。")
    if region is not None:
        size = region[2] - region[0], region[3] - region[1]
    if canvas is None:
        canvas = Image.new("RGBA", size, ImageColor.getcolor(template["color"], "RGBA"))
    if layers is None:
        layers = template["layers"]
    imported = template.get("imported", False)
    if imported:
        # Put the original alpha artwork above both photos so its antialiased
        # edges mask the small amount of image overscan.
        layers = [layers[1], layers[0], *layers[2:]]
    for layer in layers:
        if not layer.get("visible", True):
            continue
        if layer["kind"] == "photos":
            roles = (1, 0) if layer.get("reference_front") else (0, 1)
            for role in roles:
                window = layer["windows"][role]
                if imported:
                    fill_imported_window(canvas, photos[role], window, scale)
                else:
                    place(canvas, photos[role], window, scale, stretch=role == 0 and abs(window[-1] - 16/9) < .001,
                          cache=layer_cache, source_key=("photo", role, id(photos[role])),
                          region=region, cache_only=cache_only)
        else:
            path = Path(layer["path"])
            alpha_artwork = imported and layer is layers[1]
            revision = path.stat().st_mtime_ns if preview else None
            if preview:
                asset = partial(preview_asset, path, revision, full=alpha_artwork)
            else:
                with Image.open(path) as picture:
                    asset = ImageOps.exif_transpose(picture).convert("RGBA")
            place(canvas, asset, layer["rect"], scale, layer=layer, alpha_artwork=alpha_artwork,
                  cache=layer_cache, source_key=(path, revision), shadow_cache=shadow_cache,
                  region=region, cache_only=cache_only)
    return canvas


def fill_imported_window(canvas, photo, window, scale):
    import cv2
    import numpy as np

    x, y, w, h, angle, _ = window
    c, s = math.cos(math.radians(angle)), math.sin(math.radians(angle))
    dx, dy = (abs(c)*w + abs(s)*h)*scale/2, (abs(s)*w + abs(c)*h)*scale/2
    x, y = x*scale, y*scale
    left, top = max(0, math.floor(x-dx)-2), max(0, math.floor(y-dy)-2)
    right, bottom = min(canvas.width, math.ceil(x+dx)+2), min(canvas.height, math.ceil(y+dy)+2)
    if right <= left or bottom <= top:
        return
    if photo is None:
        photo = Image.new("RGB", (1, 1), "#8498aa")
    size = max(1, round(w*scale)), max(1, round(h*scale))
    if max(*size, right-left, bottom-top) >= 32767 or size[0]*size[1] > MAX_PIXELS:
        raise ValueError("图层尺寸过大。")
    pixels = np.asarray(photo.resize(size, Image.Resampling.LANCZOS).convert("RGB"))
    sx, sy = size[0]/(w*scale), size[1]/(h*scale)
    tx, ty = left+.5-x, top+.5-y
    transform = np.array([[c*sx, s*sx, (tx*c+ty*s)*sx+(size[0]-1)/2],
                          [-s*sy, c*sy, (-tx*s+ty*c)*sy+(size[1]-1)/2]])
    output = cv2.warpAffine(pixels, transform, (right-left, bottom-top),
                            flags=cv2.INTER_LINEAR | cv2.WARP_INVERSE_MAP, borderMode=cv2.BORDER_REPLICATE)
    # Limit overscan to the rotated window so overlapping axis-aligned bounds
    # cannot paint over a different tilted window.
    yy, xx = np.ogrid[top:bottom, left:right]
    ax, ay = xx+.5-x, yy+.5-y
    mask = (np.abs(ax*c+ay*s) <= w*scale/2+2) & (np.abs(-ax*s+ay*c) <= h*scale/2+2)
    canvas.paste(Image.fromarray(output), (left, top), Image.fromarray(mask.astype("uint8")*255))


def place(canvas, photo, rect, scale, *, layer=None, stretch=False, alpha_artwork=False,
          cache=None, source_key=None, shadow_cache=None, region=None, cache_only=False):
    if region is not None:
        left, top, right, bottom = layer_pixel_bounds(rect, scale, layer)
        if left >= region[2] or top >= region[3] or right <= region[0] or bottom <= region[1]:
            return
    x, y, w, h, angle = rect[:5]
    size = max(1, round(w*scale)), max(1, round(h*scale))
    if size[0]*size[1] > MAX_PIXELS:
        raise ValueError("图层尺寸过大。")

    def create():
        source = photo() if callable(photo) else photo
        return prepare_layer(source, size, angle, scale, layer, stretch, alpha_artwork, shadow_cache)

    if cache is None and cache_only:
        raise PreviewRegionUnavailable
    if cache is None:
        image, shadow, shadow_offset = create()
    else:
        effects = repr({key: value for key, value in (layer or {}).items() if key not in ("rect", "visible", "locked", "name")})
        key = source_key, size, angle, scale, stretch, alpha_artwork, effects
        image, shadow, shadow_offset = cache.get(key, create, cache_only=cache_only)
    position = round(x*scale-image.width/2), round(y*scale-image.height/2)
    if region is not None:
        position = position[0] - region[0], position[1] - region[1]
    if shadow is not None:
        canvas.alpha_composite(shadow, (position[0]+shadow_offset[0], position[1]+shadow_offset[1]))
    canvas.alpha_composite(image, position)


def prepare_layer(photo, size, angle, scale, layer, stretch, alpha_artwork, shadow_cache=None):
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
        if alpha_artwork:
            image.putalpha(photo.getchannel("A").resize(size, Image.Resampling.BILINEAR))
        if layer.get("flip_x"):
            image = ImageOps.mirror(image)
        if layer.get("flip_y"):
            image = ImageOps.flip(image)
        blur = min(layer.get("asset_blur", 0), MAX_ASSET_BLUR) * scale
        if blur > 0:
            # Filter premultiplied channels so transparent padding cannot darken the edge.
            padded = ImageOps.expand(image, math.ceil(blur * 3)).convert("RGBa")
            image = padded.filter(ImageFilter.GaussianBlur(blur)).convert("RGBA")
        if layer.get("stroke"):
            image = stroke_asset(image, layer, scale)
        if layer.get("opacity", 100) != 100:
            image.putalpha(image.getchannel("A").point(lambda a: round(a*layer["opacity"]/100)))
    if angle:
        image = image.rotate(-angle, Image.Resampling.BICUBIC, expand=True)
    if layer and layer.get("shadow"):
        angle, distance, spread, size = shadow_geometry(layer)
        direction = math.radians(angle)
        spread *= scale
        size *= scale
        pad = math.ceil(spread + size)
        alpha = image.getchannel("A")
        mask = (shadow_cache.get(alpha, spread, size, pad) if shadow_cache is not None
                else shadow_falloff(alpha, spread, size, pad))
        strength = layer.get("shadow_opacity", 50) / 100
        shadow = Image.new("RGBA", mask.size, layer.get("shadow_color", "#000000"))
        shadow.putalpha(mask.point(lambda a: round(a * strength)))
        offset = (round(-math.cos(direction) * distance * scale) - pad,
                  round(math.sin(direction) * distance * scale) - pad)
        return image, shadow, offset
    return image, None, (0, 0)


def shadow_geometry(layer):
    x, y = layer.get("shadow_x", 4), layer.get("shadow_y", 4)
    angle = math.degrees(math.atan2(y, -x)) if x or y else 0
    return (layer.get("shadow_angle", angle), layer.get("shadow_distance", math.hypot(x, y)),
            layer.get("shadow_spread", 0), layer.get("shadow_size", layer.get("shadow_blur", 8)))


def shadow_falloff(alpha, spread, size, pad):
    mask = ImageOps.expand(alpha, pad)
    radius = round(spread)
    if radius:
        import cv2
        import numpy as np

        kernel = cv2.getStructuringElement(cv2.MORPH_ELLIPSE, (2 * radius + 1, 2 * radius + 1))
        mask = Image.fromarray(cv2.dilate(np.asarray(mask), kernel))

    # Blur the expanded alpha as one continuous mask so the original edge
    # cannot leave a lighter seam between the silhouette and its expansion.
    if size > 0:
        mask = mask.filter(ImageFilter.GaussianBlur(size / 3))
    return mask


def stroke_asset(image, layer, scale):
    import cv2
    import numpy as np

    width = round(layer.get("stroke_width", 2) * scale)
    if width <= 0:
        return image
    mask = image.getchannel("A")
    scope = layer.get("stroke_scope", "全部轮廓")
    if scope == "矩形边界":
        mask = Image.new("L", image.size, 255)
    elif scope == "仅外轮廓":
        alpha = np.asarray(mask)
        solid = np.pad((alpha >= 128).astype(np.uint8), 1)
        # Mark only the transparent region connected to the outside.
        outside = 1 - solid
        cv2.floodFill(outside, None, (0, 0), 2, flags=4)
        outside = (outside == 2).astype(np.uint8)
        edge = cv2.getStructuringElement(cv2.MORPH_CROSS, (3, 3))
        near_outside = cv2.dilate(outside, edge)[1:-1, 1:-1] != 0
        near_solid = cv2.dilate(solid, edge)[1:-1, 1:-1] != 0
        # Keep the original antialiasing at the outer edge, but ignore faint
        # pixels farther out and fill holes before generating the stroke.
        mask = Image.fromarray(np.where(near_outside, np.where(near_solid, alpha, 0), 255).astype(np.uint8))

    position = layer.get("stroke_position", "外侧")
    outer = width if position == "外侧" else (width + 1)//2 if position == "居中" else 0
    inner = width - outer
    # Pad so erosion sees transparency even for a fully opaque rectangle.
    padded_mask = ImageOps.expand(mask, width)
    pixels = np.asarray(padded_mask)
    high, low = padded_mask, padded_mask
    if outer:
        kernel = cv2.getStructuringElement(cv2.MORPH_ELLIPSE, (2*outer+1, 2*outer+1))
        high = Image.fromarray(cv2.dilate(pixels, kernel))
    if inner:
        kernel = cv2.getStructuringElement(cv2.MORPH_ELLIPSE, (2*inner+1, 2*inner+1))
        low = Image.fromarray(cv2.erode(pixels, kernel))
    result = ImageOps.expand(image, width)
    stroke = Image.new("RGBA", result.size, layer.get("stroke_color", "#FFFFFF"))
    stroke.putalpha(ImageChops.subtract(high, low))
    result.alpha_composite(stroke)
    return result


def default_template(size=(1200, 1600), ratio=16/9):
    w, h = size
    width = min(w*.8, h*.37*ratio)
    return {"name": "新模板", "size": list(size), "color": "#ffffff",
            "layers": [{"kind": "photos", "name": "照片模板",
                        "windows": [[w/2, h*f, width, width/ratio, 0, ratio] for f in (.28, .72)]}]}


def photo_layer(template):
    return next(layer for layer in template["layers"] if layer["kind"] == "photos")
