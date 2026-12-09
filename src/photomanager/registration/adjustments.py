import math

import numpy as np


CONTROLS = (
    ("translate_x", "水平平移 (%)", -100, 100, 0),
    ("translate_y", "垂直平移 (%)", -100, 100, 0),
    ("rotation", "旋转 (°)", -180, 180, 0),
    ("scale", "等比例缩放 (%)", 25, 400, 100),
    ("perspective_x", "左右透视 (%)", -45, 45, 0),
    ("perspective_y", "上下透视 (%)", -45, 45, 0),
)
DEFAULTS = {key: default for key, _, _, _, default in CONTROLS}


def translation(x, y):
    return np.array([[1, 0, x], [0, 1, y], [0, 0, 1]])


def resize_matrix(source_size, target_size):
    x, y = np.asarray(target_size, dtype=float) / source_size
    return np.array([[x, 0, (x - 1) / 2], [0, y, (y - 1) / 2], [0, 0, 1]])


def preview_view_matrix(size, zoom, offset):
    center = (np.asarray(size) - 1) / 2
    displacement = np.asarray(offset) * size
    return translation(*(center + displacement)) @ np.diag([zoom, zoom, 1]) @ translation(*-center)


def zoom_offset(offset, anchor, old_zoom, new_zoom):
    ratio = new_zoom / old_zoom
    return tuple(current * ratio + point * (1 - ratio) for current, point in zip(offset, anchor, strict=True))


def centered_base(photo_size, reference_size):
    scale = min(t / s for s, t in zip(photo_size, reference_size, strict=True))
    x, y = ((t - s * scale + scale - 1) / 2
            for s, t in zip(photo_size, reference_size, strict=True))
    return np.array([[scale, 0, x], [0, scale, y], [0, 0, 1]])


def decompose_alignment(matrix, size):
    """Return editable values and the part of the fitted shape they cannot represent."""
    width, height = size
    x, y = (width - 1) / 2, (height - 1) / 2
    centered = translation(-x, -y) @ matrix @ translation(x, y)
    if abs(centered[2, 2]) < 1e-12:
        raise ValueError("拟合结果在画布中心不稳定")
    centered /= centered[2, 2]
    dx, dy = centered[:2, 2]
    local = centered[:2, :2] - np.outer((dx, dy), centered[2, :2])
    a = (local[0, 0] + local[1, 1]) / 2
    b = (local[1, 0] - local[0, 1]) / 2
    similarity = np.array([[a, -b], [b, a]])
    try:
        perspective = np.linalg.solve(local.T, centered[2, :2])
        remainder = np.eye(3)
        remainder[:2, :2] = np.linalg.solve(similarity, local)
    except np.linalg.LinAlgError as error:
        raise ValueError("拟合结果无法拆分成可调整的参数") from error
    values = {
        **DEFAULTS,
        "translate_x": dx * 100 / width,
        "translate_y": dy * 100 / height,
        "rotation": math.degrees(math.atan2(b, a)),
        "scale": math.hypot(a, b) * 100,
        "perspective_x": perspective[0] * 50 * width,
        "perspective_y": perspective[1] * 50 * height,
    }
    return values, remainder


def adjustment_matrix(values, size, shape=None):
    p = {**DEFAULTS, **values}
    width, height = size
    if not all(math.isfinite(p[key]) for key in DEFAULTS) or p["scale"] <= 0:
        raise ValueError("请输入有效的数值，并将等比例缩放设为正数。")
    x, y = (width - 1) / 2, (height - 1) / 2
    shift = translation(width * p["translate_x"] / 100, height * p["translate_y"] / 100)
    radians = math.radians(p["rotation"])
    scale = p["scale"] / 100
    a, b = scale * math.cos(radians), scale * math.sin(radians)
    similarity = np.array([[a, -b, 0], [b, a, 0], [0, 0, 1]])
    perspective = np.array([
        [1, 0, 0], [0, 1, 0],
        [p["perspective_x"] / (50 * width), p["perspective_y"] / (50 * height), 1],
    ])
    shape = np.eye(3) if shape is None else shape
    return shift @ translation(x, y) @ perspective @ similarity @ shape @ translation(-x, -y)


def drag_adjustment(values, tool, start, current, pivot, size, zoom):
    dx, dy = np.subtract(current, start)
    width, height = size
    if tool == "move":
        return {
            "translate_x": values["translate_x"] + 100 * dx / (width * zoom),
            "translate_y": values["translate_y"] + 100 * dy / (height * zoom),
        }
    if tool == "p":
        return {
            "perspective_x": values["perspective_x"] + 100 * dx / (width * zoom),
            "perspective_y": values["perspective_y"] + 100 * dy / (height * zoom),
        }
    a, b = np.subtract(start, pivot), np.subtract(current, pivot)
    r0, r1 = math.hypot(*a), math.hypot(*b)
    if tool == "r":
        if min(r0, r1) < 2:
            return {}
        cross = a[0] * b[1] - a[1] * b[0]
        angle = math.degrees(math.atan2(cross, np.dot(a, b)))
        return {"rotation": (values["rotation"] + angle + 180) % 360 - 180}
    # Project onto a fixed drag axis. Moving across the pivot cannot flip the sign.
    distance = (dx - dy) / math.sqrt(2) if r0 < 12 else np.dot((dx, dy), a / r0)
    amount = min(4, max(-4, 2 * distance / (min(size) * zoom)))
    return {"scale": values["scale"] * 2 ** amount}
