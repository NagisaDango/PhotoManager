import numpy as np


from photomanager.ui.theme import ERROR as GUIDE_RED, REFERENCE as GUIDE_BLUE


def screenshot_outline(size, to_view):
    width, height = size
    units = max(width / 16, height / 9)
    x, y = (width - 1) / 2, (height - 1) / 2
    corners = np.array([[x - 8 * units, y - 4.5 * units, 1],
                        [x + 8 * units, y + 4.5 * units, 1]]) @ to_view.T
    corners = corners[:, :2] / corners[:, 2:]
    return (*corners[0], *corners[1])


def guide_edges(rect, size):
    # Clip actual edges without drawing a new rectangle along the viewport boundary.
    left, top, right, bottom = rect
    left, top, right, bottom = left - 1, top - 1, right + 1, bottom + 1
    width, height = size
    x0, x1 = max(0, left), min(width - 1, right)
    y0, y1 = max(0, top), min(height - 1, bottom)
    return (
        (x0, top, x1, top) if x0 <= x1 and 0 <= top < height else None,
        (right, y0, right, y1) if y0 <= y1 and 0 <= right < width else None,
        (x0, bottom, x1, bottom) if x0 <= x1 and 0 <= bottom < height else None,
        (left, y0, left, y1) if y0 <= y1 and 0 <= left < width else None,
    )


def guide_is_covered(source_to_view, source_size, guide):
    left, top, right, bottom = guide
    corners = np.array([[left, top, 1], [right, top, 1],
                        [right, bottom, 1], [left, bottom, 1]])
    try:
        mapped = np.linalg.solve(source_to_view, corners.T).T
    except np.linalg.LinAlgError:
        return False
    divisor = mapped[:, 2]
    if not np.isfinite(mapped).all() or not (
        np.all(divisor > 1e-10) or np.all(divisor < -1e-10)
    ):
        return False
    xy = mapped[:, :2] / divisor[:, None]
    return bool(np.all(xy >= -0.5 - 1e-6) and np.all(xy <= np.asarray(source_size) - 0.5 + 1e-6))
