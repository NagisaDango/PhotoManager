from PIL import Image, ImageDraw, ImageFont, ImageOps


BACKGROUND = (18, 25, 35)
PANEL = (640, 400)
PREVIEW_LONG_EDGE = 1920


def make_thumbnail(image):
    scale = PREVIEW_LONG_EDGE / max(image.size)
    size = tuple(max(1, round(length * scale)) for length in image.size)
    if size == image.size:
        return image
    return image.resize(size, Image.Resampling.LANCZOS, reducing_gap=3.0)


def _layout(panels):
    width, height = PANEL
    output = Image.new("RGB", (len(panels) * (width + 16) + 16, height + 82), BACKGROUND)
    draw = ImageDraw.Draw(output)
    positions = []
    for i, (title, image) in enumerate(panels):
        x = 16 + i * (width + 16)
        draw.text((x, 16), title, font=ImageFont.load_default(size=17), fill="white")
        preview = ImageOps.contain(image, PANEL, Image.Resampling.LANCZOS)
        offset = (x + (width - preview.width) // 2, 48 + (height - preview.height) // 2)
        output.paste(preview, offset)
        positions.append((*offset, preview.width / image.width, preview.height / image.height))
    return output, positions


def matches(reference, photo, points, result, output):
    image, positions = _layout([("Anime reference", reference), ("Original photo", photo)])
    draw = ImageDraw.Draw(image)
    active = set(result["inliers"])
    shown = [point for point in points if point["status"] == "accepted"]
    fitted = "candidate_to_reference" in result
    status = "green: inlier | amber: outlier | blue: holdout" if fitted else "gray: no fit"
    for point in sorted(shown, key=lambda p: p["id"] in active):
        keep = point["id"] in active
        color = (
            "#6dc8ff" if point["role"] == "holdout" else
            "#65f087" if keep else "#ffbd59" if fitted else "#adb8c6"
        )
        endpoints = [
            (x + u * sx, y + v * sy)
            for (x, y, sx, sy), (u, v) in zip(
                positions, (point["reference_xy"], point["candidate_xy"]), strict=True,
            )
        ]
        draw.line(endpoints, fill=color, width=2 if keep else 1)
        for x, y in endpoints:
            draw.ellipse((x-3, y-3, x+3, y+3), outline=color, width=2)
        if keep and point["similarity"] is not None:
            draw.text(endpoints[0], f" {point['similarity']:.2f}", fill=color, stroke_width=1,
                      stroke_fill="#18202a")
    draw.text((16, 456),
              f"{result['status']} | {len(shown)} shown pairs | {len(active)} inliers | {status}",
              fill="white")
    image.save(output)


def alignment(reference, photo, warped, output):
    backdrop = Image.new("RGB", warped.size, BACKGROUND)
    backdrop.paste(warped, mask=warped.getchannel("A"))
    image, _ = _layout([("Anime reference", reference), ("Warped photo", backdrop),
                        ("Original photo", photo)])
    ImageDraw.Draw(image).text((16, 456), "Dark areas in warped panel have no source pixels.", fill="white")
    image.save(output)
