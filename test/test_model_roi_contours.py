"""Contours to a mask and back (src/Model/ROIContours.py): the mask that comes back is the mask that went in (#157)."""

import numpy as np
import pytest
from scipy import ndimage

from src.Model.ROIContours import contours_to_mask, mask_to_contours


def _back(mask: np.ndarray) -> np.ndarray:
    contours = [(np.array(contour[:-1]), "CLOSED_PLANAR") for contour in mask_to_contours(mask)]
    return contours_to_mask(contours, mask.shape)


def _rectangle(c0: int, c1: int, r0: int, r1: int) -> np.ndarray:
    return np.array([(c0, r0), (c1, r0), (c1, r1), (c0, r1)])


def test_random_shapes_come_back_unchanged() -> None:
    """Contract: every piece of a mask comes back exactly, holes, islands and one-pixel walls included. Only a piece
    with no area (one pixel, or a straight line of them, or a line that bends) may be left out, and then all of it."""
    random = np.random.default_rng(157)
    holes = 0
    for _ in range(300):
        rows, columns = random.integers(5, 60, 2)
        smooth = ndimage.gaussian_filter(random.random((rows, columns)), random.uniform(0, 3.5))
        mask = smooth > np.quantile(smooth, random.uniform(0.1, 0.9))
        back = _back(mask)
        assert not (back & ~mask).any()
        pieces, count = ndimage.label(mask, np.ones((3, 3)))
        for piece in range(1, count + 1):
            here = pieces == piece
            assert np.array_equal(back & here, here) or not (back & here).any()
            if not (back & here).any():
                assert not (ndimage.uniform_filter(here.astype(float), 2, mode="constant") == 1).any(), (
                    "a piece with area was left out"
                )
        holes += ndimage.label(~np.pad(mask, 1, constant_values=False))[1] - 1
    assert holes > 300, "the shapes had too few holes to test them"


def test_a_wall_one_pixel_thick_is_kept() -> None:
    mask = np.zeros((12, 12), dtype=bool)
    mask[2:10, 2:10] = True
    mask[3:9, 3:9] = False
    assert np.array_equal(_back(mask), mask)


def test_nothing_gives_no_contours() -> None:
    assert mask_to_contours(np.zeros((8, 8), dtype=bool)) == []


def test_a_shape_at_the_image_edge_is_kept_there() -> None:
    mask = np.ones((6, 9), dtype=bool)
    mask[2:4, 3:6] = False
    assert np.array_equal(_back(mask), mask)


def test_a_contour_reaching_past_the_image_is_clipped() -> None:
    mask = contours_to_mask([(_rectangle(-5, 3, -5, 2), "CLOSED_PLANAR")], (10, 10))
    expected = np.zeros((10, 10), dtype=bool)
    expected[0:3, 0:4] = True
    assert np.array_equal(mask, expected)


@pytest.mark.parametrize("kind", ["CLOSED_PLANAR", "CLOSEDPLANAR_XOR"])
def test_a_contour_in_a_hole_is_an_island(kind) -> None:
    contours = [(_rectangle(8, 12, 8, 12), kind), (_rectangle(0, 20, 0, 20), kind), (_rectangle(4, 16, 4, 16), kind)]
    expected = np.ones((21, 21), dtype=bool)
    expected[5:16, 5:16] = False
    expected[8:13, 8:13] = True
    assert np.array_equal(contours_to_mask(contours, (21, 21)), expected)


def test_an_outline_given_twice_keeps_its_hole() -> None:
    outer, hole = (_rectangle(0, 10, 0, 10), "CLOSED_PLANAR"), (_rectangle(3, 7, 3, 7), "CLOSED_PLANAR")
    once = contours_to_mask([outer, hole], (11, 11))
    assert not once[5, 5]
    assert np.array_equal(contours_to_mask([outer, hole, outer, hole], (11, 11)), once)


def test_contours_that_overlap_or_repeat_are_added_not_cut_out() -> None:
    """Contract: only a contour wholly inside another is a hole; a contour given twice does not empty itself."""
    a, b = _rectangle(0, 10, 0, 10), _rectangle(6, 16, 0, 10)
    expected = np.zeros((12, 20), dtype=bool)
    expected[0:11, 0:17] = True
    assert np.array_equal(
        contours_to_mask([(a, "CLOSED_PLANAR"), (b, "CLOSED_PLANAR"), (a, "CLOSED_PLANAR")], (12, 20)), expected
    )
