import json
import math
from pathlib import Path

import cv2
import numpy as np
from PIL import Image, ImageOps

from .adjustments import adjustment_matrix, centered_base, decompose_alignment, resize_matrix
from .geometry import MINIMUMS, SIMILARITY_PERSPECTIVE, export_frame, fit, fit_combined, guide_crop, project, warp
from .frame_guide import screenshot_outline
from .color_match import apply_match, working_rgb
from .grid_warp import inverse_surface
from . import visuals
from photomanager.vision.photo_decode import open_photo, RAW_FORMATS


def _image_details(path, original):
    if path.suffix.lower() not in RAW_FORMATS and original.format not in ("JPEG", "PNG", "WEBP", "TIFF", "BMP", "MPO"):
        raise ValueError(f"支持 JPEG、PNG、WebP、TIFF、BMP 和 MPO（首帧）：{path}")
    orientation = original.getexif().get(274, 1)
    size = original.size[::-1] if orientation in (5, 6, 7, 8) else original.size
    return dict(path=str(path.resolve()), format=original.format, frame_index=0,
                raw_size=original.size, orientation=orientation, oriented_size=size)


def load_image(path):
    with open_photo(path) as original:
        details = _image_details(path, original)
        oriented = ImageOps.exif_transpose(original)
        image = working_rgb(oriented)
        if "A" in oriented.getbands() or "transparency" in oriented.info:
            image.info["alignment_alpha"] = oriented.convert("RGBA").getchannel("A")
        details["oriented_size"] = image.size
        return image, details


def write_json(path, value):
    path.write_text(json.dumps(value, ensure_ascii=False, indent=2, allow_nan=False) + "\n", encoding="utf-8")


def read_config(path):
    config = json.loads(path.read_text(encoding="utf-8-sig"))
    if not 0 < config["ransac_error_ratio"] <= 1:
        raise ValueError("ransac_error_ratio 必须大于 0 且不超过 1")
    if type(config["min_reliable_inliers"]) is not int or config["min_reliable_inliers"] < 4:
        raise ValueError("min_reliable_inliers 必须是至少为 4 的整数")
    if not 0 < config["min_reliable_inlier_ratio"] <= 1:
        raise ValueError("min_reliable_inlier_ratio 必须大于 0 且不超过 1")
    return config


def read_points(path, reference_size, photo_size):
    data = json.loads(path.read_text(encoding="utf-8-sig"))
    return decode_points(data, reference_size, photo_size)


def decode_points(data, reference_size, photo_size):
    if isinstance(data, dict):
        for key, size in (("reference", reference_size), ("candidate", photo_size)):
            if key in data and tuple(data[key]["oriented_size"]) != size:
                raise ValueError(f"点文件的 {key} 尺寸和所选图不一致")
        data = data["points"]
    return validate_points(data, reference_size, photo_size)


def validate_points(data, reference_size, photo_size):
    if not isinstance(data, list) or any(not isinstance(item, dict) for item in data):
        raise ValueError("对应点必须是 JSON 对象列表。")
    points = []
    ids = set()
    supplied_ids = {str(item["id"]) for item in data if "id" in item}
    for i, item in enumerate(data):
        generated_id = f"manual-{i:04d}"
        while generated_id in supplied_ids:
            generated_id += "-new"
        point = dict(
            id=str(item.get("id", generated_id)),
            reference_xy=item["reference_xy"], candidate_xy=item["candidate_xy"],
            similarity=item.get("similarity"), source=item.get("source", "manual"),
            role=item.get("role", "fit"), status=item.get("status", "accepted"),
        )
        if point["id"] in ids or point["role"] not in {"fit", "holdout"}:
            raise ValueError(f"点 ID 重复或用途无效：{point['id']}")
        if point["status"] not in {"accepted", "disabled", "not_mutual", "below_threshold"}:
            raise ValueError(f"点状态无效：{point['id']}")
        ids.add(point["id"])
        for key, size in (("reference_xy", reference_size), ("candidate_xy", photo_size)):
            xy = point[key]
            if len(xy) != 2 or not all(0 <= value < bound for value, bound in zip(xy, size)):
                raise ValueError(f"点坐标超出原图：{point['id']} {key}")
        points.append(point)
    return points


def fit_registration(mode, points, photo_size, reference_size, config):
    threshold = config["ransac_error_ratio"] * math.hypot(*reference_size)
    operands = (points, photo_size, reference_size, threshold, config["min_reliable_inliers"])
    options = {"min_inlier_ratio": config["min_reliable_inlier_ratio"]}
    if mode == "combined":
        return fit_combined(*operands, **options)
    if mode == "similarity_perspective":
        return fit_combined(*operands, modes=SIMILARITY_PERSPECTIVE, **options)
    return fit(mode, *operands, **options)


def preview_base(result, photo_size, reference_size):
    if result["status"] == "failed":
        return centered_base(photo_size, reference_size)
    return np.asarray(result["candidate_to_reference"])


def editable_alignment(result, photo_size, reference_size):
    size, reference_map = export_frame(reference_size, photo_size)
    original = reference_map @ centered_base(photo_size, reference_size)
    fitted = reference_map @ preview_base(result, photo_size, reference_size)
    values, shape = decompose_alignment(fitted @ np.linalg.inv(original), size)
    return values, shape


def native_scale(export_size, reference_size, reference_map, camera_to_output, grid):
    center = np.asarray(export_size) / 2
    targets = center + np.array([(0, 0), (1, 0), (0, 1)])
    if grid is not None:
        left, top, right, bottom = screenshot_outline(reference_size, reference_map)
        origin = np.array([left, top])
        span = np.array([right - left, bottom - top])
        targets = inverse_surface((targets - origin) / span, grid) * span + origin
    samples = project(np.linalg.inv(camera_to_output), targets)
    if np.isfinite(samples).all():
        source_per_pixel = np.linalg.svd((samples[1:] - samples[0]).T, compute_uv=False)[-1]
        if source_per_pixel > 0:
            return min(1, source_per_pixel)
    return 1


def render_saved_pair(item, width=None):
    """Render an adjustment recipe at preview size or full export resolution."""
    recipe = json.loads(Path(item["path"]).read_text(encoding="utf-8"))
    settings = recipe["settings"]
    photo, _ = load_image(Path(item["original_photo"]))
    reference, _ = load_image(Path(item["reference"]))
    unit_size, unit_reference = export_frame(reference.size, photo.size)
    edit = adjustment_matrix(settings["values"], unit_size, np.asarray(settings["shape"]))
    base = centered_base(photo.size, reference.size)
    grid = np.asarray(settings["warp_controls"]) if settings.get("warp_enabled") else None
    scale = native_scale(unit_size, reference.size, unit_reference, edit @ unit_reference @ base, grid)
    _, native_reference = export_frame(reference.size, photo.size, scale)
    native_size, _ = guide_crop(reference.size, native_reference)
    if width and width < native_size[0]:
        scale *= width / native_size[0]
    _, frame = export_frame(reference.size, photo.size, scale)
    size, crop = guide_crop(reference.size, frame)
    transform_scale = frame @ np.linalg.inv(unit_reference)
    color, people = settings.get("color_match"), settings.get("characters")
    rgb, mask, _ = warp(photo, base, reference.size, scale,
                        frame_adjustment=transform_scale @ edit @ np.linalg.inv(transform_scale),
                        grid=grid, crop_to_guide=True, preserve_alpha=True)
    if color:
        rgb = apply_match(rgb, color, mask)
    output = Image.fromarray(rgb)
    output.putalpha(Image.fromarray(mask))
    if people:
        from .characters import compose, image_key
        if image_key(reference) != people["key"]:
            raise ValueError("截图已更换，请重新抠像。")
        output = compose(output, reference, people, crop @ frame)
    elif not color:
        background = Image.new("RGB", output.size, "#17191c")
        background.paste(output, mask=output.getchannel("A"))
        output = background
    screenshot = Image.fromarray(cv2.warpPerspective(
        np.asarray(reference), crop @ frame, size, borderValue=visuals.BACKGROUND,
    ))
    return native_size, (screenshot, output)


def run(args):
    config = read_config(args.config)
    reference, ref_info = load_image(args.reference)
    photo, photo_info = load_image(args.photo)
    manual_points = getattr(args, "manual_points", None)
    if manual_points is not None:
        points = validate_points(manual_points, reference.size, photo.size)
    elif args.points:
        points = read_points(args.points, reference.size, photo.size)
    else:
        raise ValueError("请用 --points 加载手动对应点文件。")
    if args.holdout:
        holdout = read_points(args.holdout, reference.size, photo.size)
        if {point["id"] for point in points} & {point["id"] for point in holdout}:
            raise ValueError("验证点的 ID 与现有点重名")
        points.extend({**point, "role": "holdout"} for point in holdout)

    out = args.output
    out.mkdir(parents=True, exist_ok=False)
    info = dict(reference=ref_info, candidate=photo_info,
                coordinate_system="original resolution after EXIF orientation, xy from top left",
                points=points)
    write_json(out / "points.json", info)
    threshold = config["ransac_error_ratio"] * math.hypot(*reference.size)
    divisor = math.gcd(*photo.size)
    aspect = f"{photo.width // divisor}:{photo.height // divisor}"
    summary = dict(model=None, parameters=config, threshold_px=threshold, export_scale=args.export_scale,
                   output_aspect_ratio=aspect, modes={})
    export_size, reference_map = export_frame(reference.size, photo.size, args.export_scale)
    adjustments = getattr(args, "adjustments", None)
    frame_adjustment = adjustment_matrix(adjustments, export_size) if adjustments is not None else None
    absolute_adjustments = getattr(args, "absolute_adjustments", None) or {}
    modes = list(MINIMUMS) if args.mode == "all" else [args.mode]
    for name in modes:
        folder = out / name
        folder.mkdir()
        result = fit_registration(name, points, photo.size, reference.size, config)
        visuals.matches(reference, photo, points, result, folder / "matches.png")
        base = preview_base(result, photo.size, reference.size)
        export_adjustment = frame_adjustment
        grid = None
        values = adjustments
        if name in absolute_adjustments:
            settings = absolute_adjustments[name]
            values = settings["values"]
            if "fit_source" in settings:
                result["manual_fit_source"] = settings["fit_source"]
            if "warp_controls" in settings:
                enabled = settings.get("warp_enabled", False)
                result["manual_grid"] = {"enabled": enabled, "bezier_controls": settings["warp_controls"],
                                         "coordinates": "normalized 16:9 reference frame"}
                if enabled:
                    grid = np.asarray(settings["warp_controls"], dtype=float)
            base = centered_base(photo.size, reference.size)
            shape = np.asarray(settings["shape"])
            if args.export_scale != 1:
                unit_size, unit_reference = export_frame(reference.size, photo.size)
                to_export = reference_map @ np.linalg.inv(unit_reference)
                unit_matrix = adjustment_matrix(values, unit_size, shape)
                export_adjustment = to_export @ unit_matrix @ np.linalg.inv(to_export)
            else:
                export_adjustment = adjustment_matrix(values, export_size, shape)
            result["manual_adjustments_reference"] = "centered_original"
        elif adjustments is not None:
            result["manual_adjustments_reference"] = "fitted_alignment"
        if export_adjustment is not None:
            result["manual_adjustments"] = values
            result["manual_frame_matrix"] = export_adjustment.tolist()
            result["export_base_candidate_to_reference"] = base.tolist()
            if result["status"] == "failed":
                result["candidate_to_reference"] = base.tolist()
                result["status"] = "manual"
                result["flags"].append("从居中预览应用手动调整")
        if result["status"] != "failed":
            scale = args.export_scale
            final_size, final_reference = export_size, reference_map
            if getattr(args, "native_crop", False):
                camera_to_output = reference_map @ base
                if export_adjustment is not None:
                    camera_to_output = export_adjustment @ camera_to_output
                scale *= native_scale(export_size, reference.size, reference_map, camera_to_output, grid)
                final_size, final_reference = export_frame(reference.size, photo.size, scale)
                if export_adjustment is not None:
                    resize = final_reference @ np.linalg.inv(reference_map)
                    export_adjustment = resize @ export_adjustment @ np.linalg.inv(resize)
            crop_to_guide = getattr(args, "crop_to_guide", False)
            if crop_to_guide:
                final_size, crop_map = guide_crop(reference.size, final_reference)
                final_reference = crop_map @ final_reference
                result["output_frame"] = "reference_16_9"
            color = absolute_adjustments.get(name, {}).get("color_match")
            rgb, mask, output_map = warp(
                photo, base, reference.size, scale,
                frame_adjustment=export_adjustment, grid=grid, crop_to_guide=crop_to_guide,
                preserve_alpha=bool(color or absolute_adjustments.get(name, {}).get("characters")),
            )
            if color:
                rgb = apply_match(rgb, color, mask)
                result["color_match"] = color
            warped = Image.fromarray(rgb)
            warped.putalpha(Image.fromarray(mask))
            characters = absolute_adjustments.get(name, {}).get("characters")
            if characters:
                from .characters import compose, image_key
                if image_key(reference) != characters["key"]:
                    raise ValueError("截图已更换，请重新抠像。")
                warped = compose(warped, reference, characters, final_reference)
                result["characters"] = characters
            warped.save(folder / "warped.png")
            if getattr(args, "save_reference", False):
                reference.save(folder / "reference.png")
            Image.fromarray(mask).save(folder / "mask.png")
            comparison = ImageOps.contain(warped, (1280, 900), Image.Resampling.LANCZOS)
            reference_preview = Image.fromarray(cv2.warpPerspective(
                np.asarray(reference), resize_matrix(final_size, comparison.size) @ final_reference,
                comparison.size, borderValue=visuals.BACKGROUND,
            ))
            visuals.alignment(reference_preview, photo, comparison, folder / "comparison.png")
            overlay = Image.blend(reference_preview, comparison.convert("RGB"), 0.5)
            overlay = Image.composite(overlay, reference_preview, comparison.getchannel("A"))
            overlay.save(folder / "overlay.png")
            result["candidate_to_export"] = output_map.tolist()
            result["reference_to_export"] = final_reference.tolist()
            result["output_size"] = warped.size
            result["valid_pixel_coverage"] = float(np.count_nonzero(mask) / mask.size)
        write_json(folder / "transform.json", result)
        if result.get("characters"):
            from .characters import share_masks
            share_masks(result["characters"])
        summary["modes"][name] = {
            "status": result["status"], "inliers": len(result["inliers"]),
            "coverage": result.get("valid_pixel_coverage"), "flags": result["flags"],
        }
        print(f"{name}: {result['status']} | {len(result['inliers'])} inliers | {'；'.join(result['flags'])}")
    write_json(out / "summary.json", summary)
    print(f"输出目录：{out.resolve()}")
    return 0 if any(value["status"] != "failed" for value in summary["modes"].values()) else 1

