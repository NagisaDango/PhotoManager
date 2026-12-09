"""Bicubic Bezier surface in normalized reference coordinates."""
import cv2
import numpy as np


AXIS = np.linspace(0, 1, 4)
HANDLES = {(0, 0): ((0, 1), (1, 0)), (0, 3): ((0, 2), (1, 3)),
           (3, 0): ((3, 1), (2, 0)), (3, 3): ((3, 2), (2, 3))}
REGULAR = np.stack(np.meshgrid(AXIS, AXIS), axis=-1)


def basis(t):
    s = 1 - t
    return np.stack((s**3, 3*s*s*t, 3*s*t*t, t**3), axis=-1)


def surface(points, controls):
    clipped = np.clip(points, 0, 1)
    u, v = np.moveaxis(clipped, -1, 0)
    return points + np.einsum("...i,ijc,...j->...c", basis(v), controls - REGULAR, basis(u))


def grid_lines():
    axis = np.linspace(0, 1, 61)
    for fixed in AXIS:
        yield np.column_stack((axis, np.full_like(axis, fixed)))
        yield np.column_stack((np.full_like(axis, fixed), axis))


def drag_surface(controls, delta, *, node=None, uv=None):
    moved = controls.copy()
    if node is not None:
        moved[node] += delta
        for handle in HANDLES.get(node, ()):
            moved[handle] += delta
    else:
        weights = np.outer(basis(uv[1]), basis(uv[0]))
        moved += (weights / np.sum(weights**2))[..., None] * delta
    axis = np.linspace(0, 1, 19)
    sample = np.stack(np.meshgrid(axis, axis), axis=-1)
    mapped = surface(sample, moved)
    dx = np.diff(mapped, axis=1)[:-1]
    dy = np.diff(mapped, axis=0)[:, :-1]
    if np.any(dx[..., 0]*dy[..., 1] - dx[..., 1]*dy[..., 0] <= 1e-5):
        return None
    return moved


def inverse_surface(target, controls):
    points = target.copy()
    for _ in range(9):
        mapped = surface(points, controls)
        error = mapped - target
        if np.max(np.abs(error)) < 1e-5:
            break
        dx = (surface(points + (0.001, 0), controls) - mapped) * 1000
        dy = (surface(points + (0, 0.001), controls) - mapped) * 1000
        det = dx[..., 0]*dy[..., 1] - dx[..., 1]*dy[..., 0]
        det = np.where(np.abs(det) < 1e-5, 1e-5, det)
        shift = np.stack((dy[..., 1]*error[..., 0] - dy[..., 0]*error[..., 1],
                          dx[..., 0]*error[..., 1] - dx[..., 1]*error[..., 0]), axis=-1)
        points -= np.clip(shift / det[..., None], -0.25, 0.25)
    return points


def warp_grid(source, linear_map, size, rect, controls, *, flags, border=0):
    if controls is None or np.array_equal(controls, REGULAR):
        return cv2.warpPerspective(source, linear_map, size, flags=flags, borderValue=border)
    left, top, right, bottom = rect
    origin = np.float32([left, top])
    extent = np.float32([right - left, bottom - top])
    inverse = np.linalg.inv(linear_map)
    output = np.empty((size[1], size[0], *source.shape[2:]), dtype=source.dtype)
    for row in range(0, size[1], 64):
        end = min(row + 64, size[1])
        x, y = np.meshgrid(np.arange(size[0], dtype=np.float32),
                           np.arange(row, end, dtype=np.float32))
        target = (np.stack((x, y), axis=-1) - origin) / extent
        points = inverse_surface(target, controls)
        coords = cv2.perspectiveTransform((points * extent + origin).astype(np.float32), inverse)
        output[row:end] = cv2.remap(source, coords, None, flags,
                                    borderMode=cv2.BORDER_CONSTANT, borderValue=border)
    return output


def preview_grid(source, linear_map, size, rect, controls, *, draft, border):
    limit = 80 if draft else 192
    step = max(1, max(size) / limit)
    cols, rows = (max(2, round(length / step)) for length in size)
    x, y = np.meshgrid((np.arange(cols) + .5) * size[0] / cols - .5,
                       (np.arange(rows) + .5) * size[1] / rows - .5)
    left, top, right, bottom = rect
    extent = np.array([right - left, bottom - top])
    origin = np.array([left, top])
    coordinates = np.stack((x, y), axis=-1)
    points = inverse_surface((coordinates - origin) / extent, controls)
    displacement = np.float32(points * extent + origin - coordinates)
    displacement = cv2.resize(displacement, size, interpolation=cv2.INTER_LINEAR)
    displacement[..., 0] += np.arange(size[0], dtype=np.float32)
    displacement[..., 1] += np.arange(size[1], dtype=np.float32)[:, None]
    inverse = np.linalg.inv(linear_map)
    lookup = cv2.perspectiveTransform(displacement, inverse)
    return cv2.remap(source, lookup, None, cv2.INTER_LINEAR, borderValue=border)


def grid_covers_frame(linear_map, source_size, rect, controls):
    axis = np.linspace(0, 1, 33)
    target = np.stack(np.meshgrid(axis, axis), axis=-1)
    points = inverse_surface(target, controls)
    if np.max(np.abs(surface(points, controls) - target)) > 1e-3:
        return False
    left, top, right, bottom = rect
    pixels = points * (right - left, bottom - top) + (left, top)
    inverse = np.linalg.inv(linear_map)
    divisor = pixels @ inverse[2, :2] + inverse[2, 2]
    if not (np.all(divisor > 1e-10) or np.all(divisor < -1e-10)):
        return False
    xy = (pixels @ inverse[:2, :2].T + inverse[:2, 2]) / divisor[..., None]
    return bool(np.all(xy >= -.5 - 1e-5) and np.all(xy <= np.asarray(source_size) - .5 + 1e-5))
