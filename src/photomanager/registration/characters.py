"""Immutable screenshot masks and screenshot-space character composition."""

import hashlib
import json
import math
import os
from functools import lru_cache
from uuid import uuid4

import cv2
import numpy as np
from PIL import Image

from photomanager.storage.paths import data_dir
from photomanager.ui.export_templates import place

from . import character_models as models


def directory(key):
    if len(key) != 64 or any(c not in "0123456789abcdef" for c in key):
        raise ValueError("截图标识无效")
    return data_dir() / "PilgrimageMasks" / key


def image_key(image):
    digest = hashlib.sha256(str(image.size).encode())
    digest.update(image.tobytes())
    return digest.hexdigest()


def atomic(path, write):
    path.parent.mkdir(parents=True, exist_ok=True)
    temp = path.with_suffix("." + uuid4().hex)
    try:
        write(temp)
        os.replace(temp, path)
    finally:
        temp.unlink(missing_ok=True)


def save_mask(key, mask):
    version = uuid4().hex
    atomic(directory(key) / (version + ".png"), lambda p: mask.save(p, format="PNG"))
    return version


@lru_cache(maxsize=24)
def read_mask(key, version):
    if len(version) != 32 or not version.isalnum():
        raise ValueError("人物蒙版版本无效")
    with Image.open(directory(key) / (version + ".png")) as image:
        return image.convert("L")


def instance(key, mask, model, score=None, prompts=(), box=None):
    left, top, right, bottom = mask.getbbox()
    return {
        "instance": uuid4().hex,
        "version": save_mask(key, mask),
        "model": model,
        "score": score,
        "prompts": prompts,
        "box": box,
        "origin": [(left + right) / 2, (top + bottom) / 2, right - left, bottom - top, 0],
    }


def share_masks(state):
    # Share the source masks only. Transform, visibility and styling belong to the pair.
    unique = {}
    fields = ("instance", "version", "model", "score", "prompts", "box", "origin")
    for item in state["layers"]:
        if included(item, state["threshold"]) and item["visible"]:
            unique[(item["version"], brush_key(item))] = {field: item[field] for field in fields}
            if item.get("brush"):
                unique[(item["version"], brush_key(item))]["brush"] = item["brush"]
    if unique:
        path = directory(state["key"]) / "saved.json"
        atomic(path, lambda p: p.write_text(json.dumps(list(unique.values())), encoding="utf-8"))


def shared_masks(key):
    records = json.loads((directory(key) / "saved.json").read_text(encoding="utf-8"))
    result = []
    for number, record in enumerate(records, 1):
        read_mask(key, record["version"])
        result.append(dict(layer(record, number), edited=True))
    return result


def detect(image, key, refresh):
    path = directory(key) / ("sam3.json" if models.sam3_path() else "torchvision.json")
    if not refresh and path.exists():
        records = json.loads(path.read_text(encoding="utf-8"))
        if all((path.parent / (r["version"] + ".png")).is_file() for r in records):
            return records
    model, masks = models.detect(image)
    records = [instance(key, mask, model, score) for mask, score in masks]
    atomic(path, lambda p: p.write_text(json.dumps(records), encoding="utf-8"))
    return records


def correct(image, key, prompts, box, previous):
    model, mask = models.segment(image, key, prompts, box)
    record = instance(key, mask, model, prompts=prompts, box=box)
    if previous:
        record["instance"] = previous["instance"]
    return record


def refine(image, key, version):
    mask = read_mask(key, version)
    index = directory(key) / (version + ".matte")
    if index.exists():
        cached = index.read_text()
        if len(cached) == 32 and cached.isalnum() and (index.parent / (cached + ".png")).is_file():
            return cached
    result = save_mask(key, models.refine(image, mask))
    atomic(index, lambda p: p.write_text(result))
    return result


def layer(record, number):
    return dict(
        **record,
        id=uuid4().hex,
        name=f"图层 {number:02d}",
        rect=list(record["origin"]),
        visible=True,
        locked=False,
        edited=record["score"] is None,
    )


def included(item, threshold):
    return item["edited"] or item["score"] is None or item["score"] * 100 >= threshold


def overlap(item, record):
    ax, ay, aw, ah, _ = item["origin"]
    bx, by, bw, bh, _ = record["origin"]
    width = max(0, min(ax + aw / 2, bx + bw / 2) - max(ax - aw / 2, bx - bw / 2))
    height = max(0, min(ay + ah / 2, by + bh / 2) - max(ay - ah / 2, by - bh / 2))
    intersection = width * height
    return intersection / max(1, aw * ah + bw * bh - intersection)


def brush_key(item):
    return json.dumps(item.get("brush", []), separators=(",", ":"))


@lru_cache(maxsize=8)
def painted_mask(key, version, strokes):
    base = read_mask(key, version)
    if strokes == "[]":
        return base
    alpha = np.array(base)
    for add, size, hardness, points in json.loads(strokes):
        radius = max(1, round(size / 2))
        sigma = radius * (1 - hardness / 100) / 2
        pad = radius + math.ceil(4 * sigma) + 2
        left = max(0, math.floor(min(x for x, _ in points)) - pad)
        top = max(0, math.floor(min(y for _, y in points)) - pad)
        right = min(base.width, math.ceil(max(x for x, _ in points)) + pad + 1)
        bottom = min(base.height, math.ceil(max(y for _, y in points)) + pad + 1)
        if left >= right or top >= bottom:
            continue
        path = [(round(x) - left, round(y) - top) for x, y in points]
        coverage = np.zeros((bottom - top, right - left), np.uint8)
        cv2.circle(coverage, path[0], radius, 255, -1, cv2.LINE_AA)
        for start, end in zip(path, path[1:]):
            cv2.line(coverage, start, end, 255, 2 * radius, cv2.LINE_AA)
        if sigma >= 0.35:
            coverage = cv2.GaussianBlur(coverage, (0, 0), sigma)
        region = alpha[top:bottom, left:right]
        weight = coverage.astype(np.float32) / 255
        region[:] = np.rint(region * (1 - weight) + (255 if add else 0) * weight)
    return Image.fromarray(alpha)


def mask_key(item):
    return (
        item.get("matte") or item["version"],
        item.get("expand", 0),
        item.get("feather", 0),
        item.get("clean", False),
        brush_key(item),
    )


def asset(image, key, options):
    version, expand, feather, clean, strokes = options
    source = painted_mask(key, version, strokes)
    bounds = source.getbbox()
    if not bounds:
        return None, None
    left, top, right, bottom = bounds
    box = max(0, left - 22), max(0, top - 22), min(image.width, right + 22), min(image.height, bottom + 22)
    alpha = np.asarray(source.crop(box))
    if expand:
        radius = int(abs(expand))
        kernel = cv2.getStructuringElement(cv2.MORPH_ELLIPSE, (2 * radius + 1,) * 2)
        alpha = (cv2.erode if expand < 0 else cv2.dilate)(alpha, kernel)
    rgb = image.crop(box)
    if clean:
        interior = cv2.erode(alpha, np.ones((5, 5), np.uint8)) > 200
        if interior.any():
            _, labels = cv2.distanceTransformWithLabels(
                (~interior).astype(np.uint8), cv2.DIST_L2, 5, labelType=cv2.DIST_LABEL_PIXEL
            )
            pixels = np.array(rgb)
            edge = ~interior & (alpha > 0)
            pixels[edge] = pixels[interior][labels[edge] - 1]
            rgb = Image.fromarray(pixels)
    if feather:
        alpha = cv2.GaussianBlur(alpha, (0, 0), feather)
    rgb.putalpha(Image.fromarray(alpha))
    return rgb, box


def projected(item, box, offset):
    x, y, w, h, angle = item["rect"]
    cx, cy, ow, oh, _ = item["origin"]
    left, top, right, bottom = box
    dx = ((left + right) / 2 - cx) * w / ow * (-1 if item.get("flip_x") else 1)
    dy = ((top + bottom) / 2 - cy) * h / oh * (-1 if item.get("flip_y") else 1)
    c, s = math.cos(math.radians(angle)), math.sin(math.radians(angle))
    return [
        x + dx * c - dy * s + offset[0],
        y + dx * s + dy * c + offset[1],
        (right - left) * w / ow,
        (bottom - top) * h / oh,
        angle,
    ]


def compose(background, reference, state, matrix, cache=None, assets=None):
    key = state["key"]
    canvas = background.convert("RGBA")
    scale = float(matrix[0, 0])
    offset = ((matrix[0, 2] + 0.5) / scale - 0.5, (matrix[1, 2] + 0.5) / scale - 0.5)
    for item in state["layers"]:
        if not item["visible"] or not included(item, state["threshold"]):
            continue
        options = mask_key(item)
        photo, box = assets(options) if assets else asset(reference, key, options)
        if photo is None:
            continue
        rect = projected(item, box, offset)
        if cache and max(rect[2:4]) * scale > 4096:
            # Avoid allocating a zoom-sized intermediate for off-screen content.
            ratio = 4096 / (max(rect[2:4]) * scale)
            small = Image.new("RGBA", tuple(max(1, round(n * ratio)) for n in canvas.size))
            place(small, photo, rect, scale * ratio, layer=item, alpha_artwork=True)
            canvas.alpha_composite(small.resize(canvas.size, Image.Resampling.BILINEAR))
        else:
            place(canvas, photo, rect, scale, layer=item, alpha_artwork=True, cache=cache, source_key=options)
    return canvas
