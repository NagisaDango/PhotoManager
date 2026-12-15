"""Pair-specific CIELAB color matching for pilgrimage adjustments."""

import hashlib
from functools import lru_cache
from io import BytesIO

import cv2
import numpy as np
from PIL import ImageCms


def working_rgb(image):
    profile = image.info.get("icc_profile")
    rgb = image.convert("RGB")
    if profile:
        try:
            rgb = ImageCms.profileToProfile(
                rgb, ImageCms.ImageCmsProfile(BytesIO(profile)), ImageCms.createProfile("sRGB"),
            )
        except (OSError, ValueError, ImageCms.PyCMSError):
            pass
    return rgb


def to_lab(rgb):
    return cv2.cvtColor(np.asarray(rgb, dtype=np.float32) / 255, cv2.COLOR_RGB2LAB)


def _stats(rgb, valid):
    samples = to_lab(rgb)[valid]
    if len(samples) < 128 or not np.isfinite(samples).all():
        raise ValueError("有效像素不足，无法匹配色彩。")
    return samples.mean(axis=0).tolist(), samples.std(axis=0).tolist()


@lru_cache(maxsize=16)
def _reference_stats(size, rgb, mask):
    return _stats(np.frombuffer(rgb, np.uint8).reshape(*size, 3),
                  np.frombuffer(mask, np.bool_).reshape(size))


def analyze(reference, photo, reference_mask, photo_mask):
    ref_bytes, mask_bytes = reference.tobytes(), reference_mask.tobytes()
    ref_mean, ref_std = _reference_stats(reference.shape[:2], ref_bytes, mask_bytes)
    mean, std = _stats(photo, photo_mask)
    return {
        "version": 1, "protection_version": 1,
        "reference_id": hashlib.sha256(ref_bytes + mask_bytes).hexdigest(),
        "source_mean": mean, "source_std": std,
        "reference_mean": ref_mean, "reference_std": ref_std,
    }


def enabled(settings):
    return bool(settings and settings.get("version") == 1
                and (settings["color_strength"] or settings["light_strength"]))


def _linear_rgb(lab):
    l, a, b = lab.T
    y = (l + 16) / 116
    xyz = np.column_stack((y + a / 500, y, y - b / 200))
    xyz = np.where(xyz > 6 / 29, xyz ** 3, 3 * (6 / 29) ** 2 * (xyz - 4 / 29))
    return xyz @ np.array([[3.07996, -.92126, .05289],
                           [-1.53714, 1.87601, -.20403],
                           [-.54282, .04525, 1.15114]], dtype=np.float32)


def _compress_gamut(lab):
    rgb = _linear_rgb(lab)
    outside = np.any((rgb < -.0001) | (rgb > 1.0001), axis=1)
    adjusted = lab[outside]
    low = np.zeros(len(adjusted), np.float32)
    high = np.ones_like(low)
    probe = adjusted.copy()
    for _ in range(8 if len(adjusted) else 0):
        mid = (low + high) * .5
        probe[:, 1:] = adjusted[:, 1:] * mid[:, None]
        rgb = _linear_rgb(probe)
        fits = np.all((rgb >= -.0001) & (rgb <= 1.0001), axis=1)
        low = np.where(fits, mid, low)
        high = np.where(fits, high, mid)
    lab[outside, 1:] *= low[:, None]


def apply_match(rgb, settings, mask, *, lab=None):
    if not enabled(settings):
        return rgb
    source = np.asarray(rgb)
    result = source.copy()
    gain = np.ones(3, np.float32)
    mean = np.asarray(settings["source_mean"], np.float32)
    std = np.asarray(settings["source_std"], np.float32)
    np.divide(settings["reference_std"], std, out=gain, where=std >= .25)
    shift = np.asarray(settings["reference_mean"], np.float32) - mean
    protect = settings["protect"]
    if protect:
        gain = np.clip(gain, .67, 1.5)
        shift = np.clip(shift, [-15, -12, -12], [15, 12, 12]).astype(np.float32)
    color = settings["color_strength"] / 100
    strength = np.array([settings["light_strength"] / 100, color, color], np.float32)
    for start in range(0, len(source), 128):
        rows = slice(start, start + 128)
        valid = mask[rows] > 0
        if not valid.any():
            continue
        original = (to_lab(source[rows]) if lab is None else lab[rows])[valid]
        delta = ((original - mean) * (gain - 1) + shift) * strength
        if protect:
            margin = np.minimum(original[:, 0], 100 - original[:, 0])
            delta[:, 0] *= .25 + .75 * np.clip(margin / 18, 0, 1)
            chroma = np.linalg.norm(original[:, 1:] + delta[:, 1:], axis=1)
            limit = np.linalg.norm(original[:, 1:], axis=1) + 12 * color
            excess = np.maximum(chroma - limit, 0)
            scale = 1 - .7 * excess / np.maximum(chroma, .01)
            delta[:, 1:] = (original[:, 1:] + delta[:, 1:]) * scale[:, None] - original[:, 1:]
        mapped = original + delta
        mapped[:, 0] = np.clip(mapped[:, 0], 0, 100)
        _compress_gamut(mapped)
        pixels = cv2.cvtColor(mapped.reshape(-1, 1, 3), cv2.COLOR_LAB2RGB)[:, 0]
        result[rows][valid] = np.rint(pixels * 255).astype(np.uint8)
    return result
