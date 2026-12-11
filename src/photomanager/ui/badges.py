"""Artwork used by thumbnail overlays."""
from functools import lru_cache

from PIL import Image, ImageDraw, ImageTk

from .theme import RATING


COVER_STYLES = ("皇冠", "金色照片叠框", "白色照片叠框")


@lru_cache
def crown_raster(size):
    antialias = 3
    side = size * antialias
    image = Image.new("RGBA", (side, side))
    draw = ImageDraw.Draw(image)
    draw.rounded_rectangle((0, 0, side - 1, side - 1), radius=round(side * .2),
                           fill=(17, 20, 25, 194))
    points = [(0.20, 0.32), (0.39, 0.49), (0.50, 0.23), (0.64, 0.49),
              (0.80, 0.32), (0.72, 0.74), (0.28, 0.74)]
    draw.polygon([(round(x * side), round(y * side)) for x, y in points], fill=RATING)
    return image.resize((size, size), Image.Resampling.LANCZOS)


@lru_cache
def cover_raster(style, size):
    if style == "皇冠":
        return crown_raster(size)
    side = size * 3
    image = Image.new("RGBA", (side, side))
    draw = ImageDraw.Draw(image)
    draw.rounded_rectangle((0, 0, side - 1, side - 1), radius=round(side * .18),
                           fill=(17, 20, 25, 216))
    color = "#ffce34" if style == "金色照片叠框" else "#ffffff"
    stroke = max(1, round(side * .065))

    def points(*coords):
        return [(round(x * side), round(y * side)) for x, y in coords]

    draw.line(points((.34,.25), (.79,.25), (.79,.67)), fill=color, width=stroke, joint="curve")
    draw.rectangle(points((.20,.38), (.65,.77)), outline=color, width=stroke)
    draw.line(points((.23,.70), (.37,.55), (.45,.63), (.54,.55), (.63,.65)),
              fill=color, width=stroke, joint="curve")
    draw.ellipse(points((.51,.43), (.59,.51)), fill=color)
    return image.resize((size, size), Image.Resampling.LANCZOS)


def cover_photo(widget, size, style):
    return ImageTk.PhotoImage(cover_raster(style, size), master=widget)
