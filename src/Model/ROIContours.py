"""An ROI's contours on one slice to a pixel mask, and a pixel mask back to contours, keeping holes (#157).

Both directions work in pixel indices (column, row), zero-based, and a contour runs through pixel centres. A pixel whose
centre lies on a contour's path belongs to the ROI: DICOM PS3.3 C.8.8.6.3 says so for the keyhole technique, and the
same rule is used throughout, so a mask turned into contours and back is the same mask.

Holes, C.8.8.6.3 and what planning systems write:
- keyhole: one contour whose path runs in to the hole and back out along the same line. The even-odd rule leaves the
  hole out.
- CLOSEDPLANAR_XOR: the contours are combined by exclusive or.
- a CLOSED_PLANAR contour drawn wholly inside another: the standard gives it no meaning, but systems write holes this
  way, so it is read as a hole, and a contour inside that hole as an island in it.
CLOSED_PLANAR contours that only touch or overlap are added together.

Contours are written with the keyhole technique, as CLOSED_PLANAR: a reader that does not know CLOSEDPLANAR_XOR
(OnkoDICOM's Plastimatch export is one) would lose the structure.
"""

from __future__ import annotations

from dataclasses import dataclass

import cv2
import numpy as np
from skimage.measure import grid_points_in_poly

XOR = "CLOSEDPLANAR_XOR"
Point = tuple[int, int]


@dataclass
class _Region:
    """One contour on the pixel grid. ``filled`` is ``inside`` and the pixels on its path."""

    inside: np.ndarray
    path: np.ndarray
    area: float

    @property
    def filled(self) -> np.ndarray:
        return self.inside | self.path

    def contains(self, other: _Region) -> bool:
        mine, theirs = self.filled, other.filled
        return not (theirs & ~mine).any() and (mine & ~theirs).any()

    def same_pixels(self, other: _Region) -> bool:
        return np.array_equal(self.inside, other.inside) and np.array_equal(self.path, other.path)


def _enclosed_area(points: np.ndarray) -> float:
    x, y = points[:, 0], points[:, 1]
    return abs(float(x @ np.roll(y, -1) - y @ np.roll(x, -1))) / 2.0


def _path(points: np.ndarray, shape: tuple[int, int]) -> np.ndarray:
    """The pixels whose centres lie on the closed path. grid_points_in_poly labels them too, but by crossing parity, so
    it misses a stretch the path runs along twice: a keyhole's cut, or a part one pixel wide."""
    pixels = []
    for start, step in zip(points, np.roll(points, -1, axis=0) - points):
        count = max(int(np.gcd(*step)), 1)
        pixels.append(start + np.arange(count)[:, None] * (step // count))
    on_path = np.concatenate(pixels)
    on_path = on_path[((on_path >= 0) & (on_path < [shape[1], shape[0]])).all(axis=1)]
    path = np.zeros(shape, dtype=bool)
    path[on_path[:, 1], on_path[:, 0]] = True
    return path


def _region(points: np.ndarray, shape: tuple[int, int]) -> _Region:
    inside = np.zeros(shape, dtype=bool)
    low = np.maximum(points.min(axis=0), 0)
    high = np.minimum(points.max(axis=0), [shape[1] - 1, shape[0] - 1])
    if (low <= high).all():
        size = (int(high[1] - low[1]) + 1, int(high[0] - low[0]) + 1)
        vertices = (points - low)[:, ::-1].astype(float)
        inside[low[1] : high[1] + 1, low[0] : high[0] + 1] = grid_points_in_poly(size, vertices)
    path = _path(points, shape)
    return _Region(inside & ~path, path, _enclosed_area(points.astype(float)))


def contours_to_mask(contours: list[tuple[np.ndarray, str]], shape: tuple[int, int]) -> np.ndarray:
    """The pixels of one ROI on one plane. Contours drawn on different planes must not be given together: two solid
    ones, the smaller inside the larger, would read as a hole.

    Args:
        contours: each contour's points, an integer array of (column, row), and its ContourGeometricType.
        shape: the slice's (rows, columns).

    Returns:
        A boolean array of that shape.
    """
    regions = [_region(np.asarray(points, dtype=int), shape) for points, _ in contours]
    path = np.zeros(shape, dtype=bool)
    for region in regions:
        path |= region.path
    mask = np.zeros(shape, dtype=bool)
    if any(kind == XOR for _, kind in contours):  # then all of them are (C.8.8.6.1)
        for region in regions:
            mask ^= region.inside
        return mask | path

    # An outline given twice counts once, or the hole in it would have two outlines around it and read as an island
    regions = [r for i, r in enumerate(regions) if not any(r.same_pixels(earlier) for earlier in regions[:i])]
    regions.sort(key=lambda region: region.area, reverse=True)
    for index, region in enumerate(regions):
        depth = sum(outer.contains(region) for outer in regions[:index])
        if depth % 2:
            mask &= ~region.inside
        else:
            mask |= region.inside
    return mask | path


def _keyhole(outline: list[Point], hole: list[Point]) -> list[Point]:
    """``outline`` with ``hole`` joined to it by a cut: left along the row from the hole's leftmost pixel.

    Every edge runs along a row, a column or a diagonal of pixels (cv2 traces them so), so the cut meets it on a pixel.
    """
    start = min(range(len(hole)), key=lambda i: hole[i])
    column, row = hole[start]
    best, edge = None, 0
    for i, (c0, r0) in enumerate(outline):
        c1, r1 = outline[(i + 1) % len(outline)]
        if not min(r0, r1) <= row <= max(r0, r1):
            continue
        if r0 == r1:
            meets = min(max(c0, c1), column) if min(c0, c1) <= column else None
        else:
            meets = c0 + (row - r0) * (c1 - c0) // (r1 - r0)
        if meets is not None and meets <= column and (best is None or meets > best):
            best, edge = meets, i
    if best is None:
        raise ValueError(f"the hole at {hole[start]} is not inside the outline")
    cut = [(best, row), *hole[start:], *hole[:start], hole[start], (best, row)]
    joined = outline[: edge + 1] + cut + outline[edge + 1 :]
    return [point for i, point in enumerate(joined) if point != joined[i - 1]]


def mask_to_contours(mask: np.ndarray) -> list[list[Point]]:
    """The contours of one slice's mask, each a list of (column, row) with the first point repeated at the end.

    Each separate piece of the mask is one contour, its holes cut in with the keyhole technique. A piece that is a
    single pixel or a line one pixel wide encloses no area and cannot be a closed contour, so it is left out; one
    pixel wide around a hole it can, and is kept.
    """
    found, hierarchy = cv2.findContours(
        np.pad(np.asarray(mask, dtype=np.uint8), 1), cv2.RETR_CCOMP, cv2.CHAIN_APPROX_SIMPLE, offset=(-1, -1)
    )
    if not found:
        return []
    rings = [[(int(c), int(r)) for c, r in contour[:, 0, :]] for contour in found]
    parents = hierarchy[0, :, 3]
    contours = []
    for index, outline in enumerate(rings):
        if parents[index] != -1:
            continue
        holes = sorted((rings[i] for i in np.flatnonzero(parents == index)), key=min)
        if not holes and _enclosed_area(np.array(outline, dtype=float)) == 0:
            continue
        for hole in holes:
            outline = _keyhole(outline, hole)
        contours.append([*outline, outline[0]])
    return contours
