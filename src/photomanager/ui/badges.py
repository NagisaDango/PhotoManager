"""Artwork used by thumbnail overlays."""
from functools import lru_cache

from PIL import Image, ImageDraw, ImageTk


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
    draw.polygon([(round(x * side), round(y * side)) for x, y in points], fill="#ffca35")
    return image.resize((size, size), Image.Resampling.LANCZOS)


def crown_photo(widget, size):
    return ImageTk.PhotoImage(crown_raster(size), master=widget)
