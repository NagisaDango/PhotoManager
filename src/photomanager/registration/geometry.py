import cv2
import numpy as np

from .adjustments import centered_base, resize_matrix

from .frame_guide import screenshot_outline
from .grid_warp import warp_grid

MINIMUMS = {"similarity": 2, "affine": 3, "homography": 4}
SIMILARITY_PERSPECTIVE = ("similarity", "homography")


def project(matrix, points):
    points = np.asarray(points, dtype=np.float64).reshape(-1, 2)
    homogeneous = np.column_stack((points, np.ones(len(points)))) @ matrix.T
    result = np.full((len(points), 2), np.nan)
    valid = np.abs(homogeneous[:, 2]) > 1e-12
    result[valid] = homogeneous[valid, :2] / homogeneous[valid, 2:]
    return result


def _area(points, size):
    hull = cv2.convexHull(np.asarray(points, dtype=np.float32)) if len(points) >= 3 else None
    return float(cv2.contourArea(hull) / np.prod(size)) if hull is not None else 0.0


def _check_transform(matrix, photo_size, reference_size):
    # Compare shape in dimensionless coordinates so resolutions cannot affect the checks.
    unit = np.diag([1 / reference_size[0], 1 / reference_size[1], 1]) @ matrix @ np.diag(
        [*photo_size, 1],
    )
    if not np.isfinite(unit).all() or np.linalg.matrix_rank(unit) < 3:
        return ["退化或非有限变换"]
    corners = np.array([[0, 0], [1, 0], [1, 1], [0, 1]])
    divisor = corners @ unit[2, :2] + unit[2, 2]
    if divisor.min() <= 0 <= divisor.max() or np.min(np.abs(divisor)) < 1e-9:
        return ["透视投影穿过无穷远线"]
    flags = []
    if np.linalg.det(unit) / divisor[0] ** 3 <= 0:
        flags.append("变换发生翻转")
    if np.max(np.abs(divisor)) / np.min(np.abs(divisor)) > 4:
        flags.append("透视变形过大")
    center = np.array([0.5, 0.5])
    center_samples = project(unit, [center, center + [0.01, 0], center + [0, 0.01]])
    jacobian = (center_samples[1:] - center_samples[0]).T * 100
    singular = np.linalg.svd(jacobian, compute_uv=False)
    if singular[0] > 8 or singular[1] < 0.08 or singular[0] / singular[1] > 4:
        flags.append("缩放或拉伸异常")
    return flags


def fit(
    mode, points, photo_size, reference_size, threshold, reliability,
    *, min_inlier_ratio=0.3, prior=None,
):
    selected = [p for p in points if p["status"] == "accepted" and p["role"] == "fit"]
    original_source = np.array([p["candidate_xy"] for p in selected], dtype=np.float64).reshape(-1, 2)
    source = original_source if prior is None else project(prior, original_source)
    target = np.array([p["reference_xy"] for p in selected], dtype=np.float64).reshape(-1, 2)
    result = dict(status="failed", fit_pairs=len(selected), inliers=[], flags=[])
    minimum = MINIMUMS[mode]
    if len(source) < minimum:
        result["flags"].append(f"该模型至少需要 {minimum} 对有效点")
        return result
    if any(
        len(np.unique(xy, axis=0)) < minimum
        or (mode != "similarity" and np.linalg.matrix_rank(xy - xy.mean(axis=0)) < 2)
        for xy in (source, target)
    ):
        result["flags"].append("对应点重复或共线，变换退化")
        return result
    if mode == "homography":
        matrix, mask = cv2.findHomography(
            source, target, cv2.RANSAC, threshold, maxIters=10000, confidence=0.999,
        )
    else:
        estimator = cv2.estimateAffinePartial2D if mode == "similarity" else cv2.estimateAffine2D
        matrix, mask = estimator(
            source, target, method=cv2.RANSAC, ransacReprojThreshold=threshold,
            maxIters=10000, confidence=0.999,
        )
        if matrix is not None:
            matrix = np.vstack((matrix, [0, 0, 1]))
    if matrix is None or mask is None:
        result["flags"].append("RANSAC 无法估计变换")
        return result
    if prior is not None:
        result["stage_matrix"] = matrix.tolist() if np.isfinite(matrix).all() else None
        matrix = matrix @ prior
    errors = np.linalg.norm(project(matrix, original_source) - target, axis=1)
    good = mask.ravel().astype(bool) & np.isfinite(errors) & (errors <= threshold)
    count = int(good.sum())
    coverage = _area(target[good], reference_size)
    result.update(
        candidate_to_reference=matrix.tolist() if np.isfinite(matrix).all() else None,
        inliers=[p["id"] for p, inside in zip(selected, good, strict=True) if inside],
        fit_point_errors_px={
            p["id"]: float(error) if np.isfinite(error) else None
            for p, error in zip(selected, errors, strict=True)
        },
        inlier_ratio=count / len(selected),
        reference_hull_coverage=coverage,
        candidate_hull_coverage=_area(original_source[good], photo_size),
        median_inlier_error_px=float(np.median(errors[good])) if count else None,
    )
    holdout = [p for p in points if p["status"] == "accepted" and p["role"] == "holdout"]
    if holdout:
        expected = np.asarray([p["reference_xy"] for p in holdout])
        projected = project(matrix, [p["candidate_xy"] for p in holdout])
        distances = np.linalg.norm(projected - expected, axis=1)
        result["holdout_errors_px"] = {
            p["id"]: float(error) if np.isfinite(error) else None
            for p, error in zip(holdout, distances, strict=True)
        }
    result["flags"].extend(_check_transform(matrix, photo_size, reference_size))
    if count < minimum:
        result["flags"].append("拟合后有效内点不足")
    if result["flags"]:
        return result
    result["status"] = "ok"
    if count < reliability or coverage < 0.1 or result["candidate_hull_coverage"] < 0.1:
        result["status"] = "weak"
        result["flags"].append("内点数量或覆盖面积偏低，需人工复核")
    if result["inlier_ratio"] < min_inlier_ratio:
        result["status"] = "weak"
        result["flags"].append("内点比例偏低，需人工复核")
    return result


def fit_combined(
    points, photo_size, reference_size, threshold, reliability,
    *, min_inlier_ratio=0.3, modes=tuple(MINIMUMS),
):
    prior = np.eye(3)
    stages = []
    for mode in modes:
        result = fit(
            mode, points, photo_size, reference_size, threshold, reliability,
            min_inlier_ratio=min_inlier_ratio, prior=prior,
        )
        stages.append({
            "mode": mode,
            "status": result["status"],
            "stage_matrix": result.get("stage_matrix"),
            "candidate_to_reference": result.get("candidate_to_reference"),
            "inlier_count": len(result["inliers"]),
            "median_inlier_error_px": result.get("median_inlier_error_px"),
            "flags": result["flags"],
        })
        if result["status"] == "failed":
            result["flags"] = [f"组合模式在 {mode} 阶段停止", *result["flags"]]
            break
        prior = np.asarray(result["candidate_to_reference"])
    result["stages"] = stages
    return result


def fit_selected_points(mode, points, photo_size, reference_size):
    """Fit the supplied points with equal weight and no outlier rejection."""
    source = np.asarray([p["candidate_xy"] for p in points], dtype=float).reshape(-1, 2)
    target = np.asarray([p["reference_xy"] for p in points], dtype=float).reshape(-1, 2)
    modes = (SIMILARITY_PERSPECTIVE if mode == "similarity_perspective"
             else tuple(MINIMUMS) if mode == "combined" else (mode,))
    matrix = np.eye(3)
    for stage in modes:
        if len(source) < MINIMUMS[stage]:
            return None
        xy = project(matrix, source)
        if not np.isfinite(xy).all():
            return None
        if stage == "homography":
            transform, _ = cv2.findHomography(xy, target, method=0)
            if transform is None:
                return None
        elif stage == "affine":
            design = np.column_stack((xy, np.ones(len(xy))))
            values, _, rank, _ = np.linalg.lstsq(design, target, rcond=None)
            if rank < 3:
                return None
            transform = np.vstack((values.T, [0, 0, 1]))
        else:
            x, y = xy.T
            ones, zeros = np.ones(len(x)), np.zeros(len(x))
            design = np.stack((np.column_stack((x, -y, ones, zeros)),
                               np.column_stack((y, x, zeros, ones))), axis=1).reshape(-1, 4)
            values, _, rank, _ = np.linalg.lstsq(design, target.ravel(), rcond=None)
            if rank < 4:
                return None
            a, b, tx, ty = values
            transform = np.array([[a, -b, tx], [b, a, ty], [0, 0, 1]])
        matrix = transform @ matrix
    if _check_transform(matrix, photo_size, reference_size):
        return None
    return {"status": "ok", "candidate_to_reference": matrix}


def export_frame(reference_size, photo_size, scale=1):
    out_size = tuple(max(1, round(length * scale)) for length in photo_size)
    # A centered, unadjusted photo must land back on its original pixel grid.
    reference_to_photo = np.linalg.inv(centered_base(photo_size, reference_size))
    reference_map = resize_matrix(photo_size, out_size) @ reference_to_photo
    return out_size, reference_map


def guide_crop(reference_size, reference_map, width=None):
    left, top, right, bottom = screenshot_outline(reference_size, reference_map)
    span_x, span_y = right - left, bottom - top
    if not np.isfinite((span_x, span_y, left, top)).all() or min(span_x, span_y) <= 0:
        raise ValueError("调整方案的裁切范围无效。")
    units = max(1, round(span_x / 16))
    if width is not None:
        units = min(units, max(1, width // 16))
    size = 16 * units, 9 * units
    sx, sy = size[0] / span_x, size[1] / span_y
    return size, np.array([[sx, 0, -left * sx - .5], [0, sy, -top * sy - .5], [0, 0, 1]])


def warp(image, matrix, reference_size, scale, *, frame_adjustment=None, grid=None, crop_to_guide=False, preserve_alpha=False):
    out_size, reference_map = export_frame(reference_size, image.size, scale)
    output_map = reference_map @ matrix
    if frame_adjustment is not None:
        output_map = frame_adjustment @ output_map
    if crop_to_guide:
        out_size, crop_map = guide_crop(reference_size, reference_map)
        reference_map = crop_map @ reference_map
        output_map = crop_map @ output_map
    source = np.asarray(image)
    center = np.array([image.width / 2, image.height / 2])
    samples = project(output_map, [center, center + [1, 0], center + [0, 1]])
    local_scale = (
        np.linalg.svd((samples[1:] - samples[0]).T, compute_uv=False)[0]
        if np.isfinite(samples).all() else 1.0
    )
    if 0 < local_scale < 0.8:
        # Low-pass the original before a strong reduction to avoid roof and floor aliasing.
        sigma = min(20.0, 0.5 * np.sqrt(1 / local_scale ** 2 - 1))
        source = cv2.GaussianBlur(source, (0, 0), sigmaX=sigma)
    alpha = image.info.get("alignment_alpha") if preserve_alpha else None
    source_mask = np.asarray(alpha) if alpha is not None else np.full(
        (image.height, image.width), 255, dtype=np.uint8,
    )
    if grid is None:
        rgb = cv2.warpPerspective(source, output_map, out_size, flags=cv2.INTER_LINEAR)
        mask = cv2.warpPerspective(source_mask, output_map, out_size, flags=cv2.INTER_NEAREST)
    else:
        rect = screenshot_outline(reference_size, reference_map)
        rgb = warp_grid(source, output_map, out_size, rect, grid, flags=cv2.INTER_LINEAR)
        mask = warp_grid(source_mask, output_map, out_size, rect, grid, flags=cv2.INTER_NEAREST)
    return rgb, mask, output_map
