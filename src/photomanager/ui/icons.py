"""PhotoManager's shared 24-unit vector icons from the approved component gallery."""
from math import atan2, ceil, cos, hypot, pi, sin, sqrt

from .dpi import layout_pixels
from .theme import DIMENSIONS, ICON_STROKE


def quadratic(start, control, end):
    return tuple(tuple((1-t)**2*a + 2*t*(1-t)*b + t*t*c
                       for a, b, c in zip(start, control, end))
                 for t in (step/24 for step in range(25)))


def arc(start, end, radius, *, large=False, clockwise=True):
    """Sample the circular SVG A commands at intervals below one view-box unit."""
    x0, y0 = start
    x1, y1 = end
    dx, dy = (x0-x1)/2, (y0-y1)/2
    distance = hypot(dx, dy)
    radius = max(radius, distance)
    offset = sqrt(max(0, radius**2-distance**2))/distance
    if large == clockwise:
        offset = -offset
    cx, cy = (x0+x1)/2 + dy*offset, (y0+y1)/2 - dx*offset
    first, last = atan2(y0-cy, x0-cx), atan2(y1-cy, x1-cx)
    sweep = (last-first) % (2*pi) if clockwise else -((first-last) % (2*pi))
    steps = max(1, ceil(2*radius*abs(sweep)))
    return (start, *((cx+radius*cos(first+sweep*i/steps), cy+radius*sin(first+sweep*i/steps))
                     for i in range(1, steps)), end)


def circle(x, y, radius):
    top, bottom = (x, y-radius), (x, y+radius)
    return arc(top, bottom, radius, clockwise=False) + arc(bottom, top, radius, clockwise=False)[1:]


PATHS = {
    "undo": (((9, 5), (3, 11), (9, 17)), ((3, 11),) + quadratic((15, 11), (21, 11), (21, 18))),
    "redo": (((15, 5), (21, 11), (15, 17)), ((21, 11),) + quadratic((9, 11), (3, 11), (3, 18))),
    "reset": (((4, 4), (4, 10), (10, 10)), arc((4, 10), (5, 18), 8, large=True)),
    "visible": (quadratic((2, 12), (12, -1), (22, 12)) +
                quadratic((22, 12), (12, 25), (2, 12))[1:], circle(12, 12, 3)),
    "locked": (((5, 10), (19, 10), (19, 21), (5, 21), (5, 10)),
               ((8, 10),) + arc((8, 6), (16, 6), 4) + ((16, 10),)),
    "up": (((12, 20), (12, 4)), ((5, 11), (12, 4), (19, 11))),
    "down": (((12, 4), (12, 20)), ((5, 13), (12, 20), (19, 13))),
    "copy": (((8, 8), (21, 8), (21, 21), (8, 21), (8, 8)),
             ((16, 5), (16, 3), (3, 3), (3, 16), (5, 16))),
    "delete": (((3, 6), (21, 6)), ((9, 6), (9, 3), (15, 3), (15, 6)),
               ((5, 6), (6, 21), (18, 21), (19, 6)), ((10, 10), (10, 17)), ((14, 10), (14, 17))),

}
PATHS["hidden"] = PATHS["visible"] + (((3, 3), (21, 21)),)


def draw_icon(canvas, icon, x, y, color, *, tags=()):
    """Draw the CSS 18px icon at the current monitor's scale."""
    px = layout_pixels(canvas)
    if icon not in PATHS:
        draw_legacy_icon(canvas, icon, x, y, color, tags=tags)
        return
    styles = getattr(canvas._root(), "component_styles", None)
    size = styles.dimensions["icon"] if styles else DIMENSIONS["icon"]
    unit = px(size)/24
    stroke = ICON_STROKE * px(100)/100
    for path in PATHS[icon]:
        coordinates = [value for a, b in path for value in (x+(a-12)*unit, y+(b-12)*unit)]
        canvas.create_line(*coordinates, fill=color, width=stroke,
                           capstyle="round", joinstyle="round", tags=tags)

def draw_legacy_icon(canvas, icon, x, y, color, *, tags):
    """Keep the supplied app symbols for tools without a design-gallery path."""
    unit = layout_pixels(canvas)(18)/18

    def coords(points):
        return [value for a, b in points for value in (x+(a-9)*unit, y+(b-9)*unit)]

    def line(*points, smooth=False):
        canvas.create_line(*coords(points), fill=color, width=ICON_STROKE*unit,
                           capstyle="round", joinstyle="round", smooth=smooth, tags=tags)

    if icon == "unlocked":
        line((4,8),(14,8),(14,16),(4,16),(4,8))
        line((6,8),(6,4),(8,2),(14,2),(15,4),(15,6), smooth=True)
    elif icon == "replace":
        line((4,6),(15,6))
        line((7,3),(4,6),(7,9))
        line((3,12),(14,12))
        line((11,9),(14,12),(11,15))
    elif icon == "group":
        for a, b in ((5,7),(13,7),(9,12)):
            canvas.create_oval(*coords(((a-2,b-2),(a+2,b+2))), outline=color,
                               width=ICON_STROKE*unit, tags=tags)
        line((2,14),(2,11),(5,10))
        line((16,14),(16,11),(13,10))
