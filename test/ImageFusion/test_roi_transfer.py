"""ROI transfer's model code: contours to a mask on the image grid, and a mask moved by a registration.

Known answers on a real image. The CT is the ACRIN-FLT-Breast CT that test_fusion_image_geometry.py uses (citation
there), loaded as fusion loads it. Contours are placed at voxel centres computed from that image's own geometry, so
the voxels each contour must fill are known exactly, and a transform of whole voxels must move the mask by exactly
those voxels. The tests are skipped, with the reason shown, when the CT is absent (CI downloads it).
"""

from pathlib import Path

import numpy as np
import pytest
import SimpleITK as sitk
from platipy.imaging.registration.utils import apply_linear_transform
from pydicom.dataset import Dataset
from pydicom.sequence import Sequence

from src.Model.ImageLoading import get_datasets
from src.Model.ROITransfer import transform_point_set_from_dicom_struct
from src.View.util.PatientDictContainerHelper import read_dicom_image_to_sitk

PET_TESTDATA = Path.cwd().joinpath("test", "pet-testdata")
FLT_PHILIPS_CT = "1.3.6.1.4.1.14519.5.2.1.7009.2401.874419016376926649794615836826"


@pytest.fixture(scope="module")
def ct() -> sitk.Image:
    files = sorted(str(p) for p in PET_TESTDATA.glob(f"**/*{FLT_PHILIPS_CT}*/*.dcm"))
    if not files:
        pytest.skip(f"test data absent: no series {FLT_PHILIPS_CT} under {PET_TESTDATA} (CI downloads it from IDC)")
    _, file_names = get_datasets(files)
    return read_dicom_image_to_sitk({k: v for k, v in file_names.items() if isinstance(k, int)})


def _contour(image: sitk.Image, slice_index: int, corners: list[tuple[float, float]]) -> list[float]:
    """ContourData through the given (column, row) voxel positions on one slice, in the image's own patient space."""
    points = []
    for col, row in corners:
        points.extend(image.TransformContinuousIndexToPhysicalPoint((float(col), float(row), float(slice_index))))
    return points


def _rectangle(image: sitk.Image, slice_index: int, cols: tuple[int, int], rows: tuple[int, int]) -> list[float]:
    (c0, c1), (r0, r1) = cols, rows
    return _contour(image, slice_index, [(c0, r0), (c1, r0), (c1, r1), (c0, r1)])


def _rtss(rois: dict[str, list[list[float]]]) -> Dataset:
    """A minimal RTSTRUCT: one StructureSetROISequence item and one ROIContourSequence item per ROI, in order."""
    rtss = Dataset()
    rtss.StructureSetROISequence = Sequence()
    rtss.ROIContourSequence = Sequence()
    for number, (name, contours) in enumerate(rois.items(), start=1):
        roi = Dataset()
        roi.ROINumber, roi.ROIName = number, name
        rtss.StructureSetROISequence.append(roi)
        roi_contour = Dataset()
        roi_contour.ReferencedROINumber = number
        roi_contour.ContourSequence = Sequence()
        for data in contours:
            contour = Dataset()
            contour.ContourGeometricType = "CLOSED_PLANAR"
            contour.NumberOfContourPoints = len(data) // 3
            contour.ContourData = data
            roi_contour.ContourSequence.append(contour)
        rtss.ROIContourSequence.append(roi_contour)
    return rtss


def _mask(image: sitk.Image, rois: dict[str, list[list[float]]], wanted: list[str]) -> tuple[list, list]:
    return transform_point_set_from_dicom_struct(image, _rtss(rois), wanted)


def _voxels(mask: sitk.Image) -> set[tuple[int, int, int]]:
    """The filled voxels as (slice, row, column)."""
    return {tuple(int(v) for v in z_r_c) for z_r_c in np.argwhere(sitk.GetArrayViewFromImage(mask) > 0)}


def _box(slice_index: int, cols: tuple[int, int], rows: tuple[int, int]) -> set[tuple[int, int, int]]:
    return {(slice_index, r, c) for r in range(rows[0], rows[1] + 1) for c in range(cols[0], cols[1] + 1)}


def test_a_rectangle_fills_its_voxels_on_its_own_slice_only(ct: sitk.Image) -> None:
    """Contract: a contour through voxel centres fills exactly the voxels it encloses, vertices included, on its slice.

    The rectangle is 41 columns wide and 11 rows high, so a swap of rows and columns gives a different set.
    """
    k, cols, rows = 20, (200, 240), (300, 310)
    masks, names = _mask(ct, {"Box": [_rectangle(ct, k, cols, rows)]}, ["Box"])
    assert names == ["Box"]
    assert masks[0].GetSize() == ct.GetSize()
    assert _voxels(masks[0]) == _box(k, cols, rows)


def test_only_the_named_rois_are_returned_in_rtss_order(ct: sitk.Image) -> None:
    """Contract: ROIs not asked for are not converted. Names with spaces match in their underscored form."""
    rois = {
        "Left Lung": [_rectangle(ct, 10, (100, 110), (100, 110))],
        "Heart": [_rectangle(ct, 11, (200, 210), (200, 210))],
        "Cord": [_rectangle(ct, 12, (250, 255), (250, 255))],
    }
    masks, names = _mask(ct, rois, ["Cord", "Left_Lung"])
    assert names == ["Left_Lung", "Cord"]
    assert _voxels(masks[0]) == _box(10, (100, 110), (100, 110))
    assert _voxels(masks[1]) == _box(12, (250, 255), (250, 255))


def test_contours_on_several_slices_each_land_on_their_slice(ct: sitk.Image) -> None:
    """Contract: slice k's contour fills slice k, for contours on the first, a middle and the last slice."""
    last = ct.GetSize()[2] - 1
    contours = [_rectangle(ct, k, (150, 160), (150, 160)) for k in (0, 22, last)]
    masks, _ = _mask(ct, {"Body": contours}, ["Body"])
    assert _voxels(masks[0]) == set().union(*(_box(k, (150, 160), (150, 160)) for k in (0, 22, last)))


def test_a_contour_beyond_the_last_slice_is_skipped(ct: sitk.Image) -> None:
    """Contract: a contour one slice past the image fills nothing; the ROI's other contours are kept."""
    beyond = ct.GetSize()[2]
    contours = [_rectangle(ct, 5, (150, 160), (150, 160)), _rectangle(ct, beyond, (150, 160), (150, 160))]
    masks, _ = _mask(ct, {"Body": contours}, ["Body"])
    assert _voxels(masks[0]) == _box(5, (150, 160), (150, 160))


def test_a_contour_before_the_first_slice_is_skipped_not_wrapped_to_the_last(ct: sitk.Image) -> None:
    """Contract: a contour one slice before the image fills nothing.

    Slice index -1 is a valid numpy index: it is the last slice. Painting it there would put the contour at the
    other end of the volume.
    """
    contours = [_rectangle(ct, 5, (150, 160), (150, 160)), _rectangle(ct, -1, (150, 160), (150, 160))]
    masks, _ = _mask(ct, {"Body": contours}, ["Body"])
    assert _voxels(masks[0]) == _box(5, (150, 160), (150, 160))


def test_a_non_square_image_fills_columns_beyond_the_row_count() -> None:
    """Contract: on an image with more columns than rows, a contour at a column past the row count is filled.

    Built on a real CT's geometry, cropped to 60 rows of 512 columns, so rows and columns differ.
    """
    files = sorted(str(p) for p in PET_TESTDATA.glob(f"**/*{FLT_PHILIPS_CT}*/*.dcm"))
    if not files:
        pytest.skip(f"test data absent: no series {FLT_PHILIPS_CT} under {PET_TESTDATA} (CI downloads it from IDC)")
    _, file_names = get_datasets(files)
    full = read_dicom_image_to_sitk({k: v for k, v in file_names.items() if isinstance(k, int)})
    narrow = sitk.RegionOfInterest(full, (512, 60, full.GetSize()[2]), (0, 220, 0))
    k, cols, rows = 3, (400, 420), (10, 20)
    masks, _ = _mask(narrow, {"Box": [_rectangle(narrow, k, cols, rows)]}, ["Box"])
    assert _voxels(masks[0]) == _box(k, cols, rows)


def test_a_contour_that_is_not_on_one_slice_raises_rather_than_ending_the_program(ct: sitk.Image) -> None:
    """Contract: a contour whose points lie on different slices is an error the caller can handle."""
    tilted = _contour(ct, 0, [(150, 150), (160, 150)]) + _contour(ct, 1, [(160, 160)])
    with pytest.raises(ValueError):
        _mask(ct, {"Body": [tilted]}, ["Body"])


HOLE = [(210, 220), (303, 307)]


@pytest.mark.parametrize("technique", ["nested", "xor", "keyhole"])
def test_a_hole_is_left_out_of_the_mask(ct: sitk.Image, technique) -> None:
    """Contract: a ring's hole is not filled, however it is written (PS3.3 C.8.8.6.3, and nested CLOSED_PLANAR, which
    planning systems write). The hole's own outline belongs to the ring."""
    k, cols, rows = 20, (200, 240), (300, 310)
    if technique == "keyhole":
        outer = [(200, 300), (240, 300), (240, 310), (200, 310), (200, 305)]
        inner = [(210, 305), (210, 307), (220, 307), (220, 303), (210, 303), (210, 305), (200, 305)]
        rtss = _rtss({"Ring": [_contour(ct, k, outer + inner)]})
    else:
        rtss = _rtss({"Ring": [_rectangle(ct, k, *HOLE), _rectangle(ct, k, cols, rows)]})
    if technique == "xor":
        for contour in rtss.ROIContourSequence[0].ContourSequence:
            contour.ContourGeometricType = "CLOSEDPLANAR_XOR"
    masks, _ = transform_point_set_from_dicom_struct(ct, rtss, ["Ring"])
    assert _voxels(masks[0]) == _box(k, cols, rows) - _box(k, (211, 219), (304, 306))


@pytest.mark.parametrize("shift", [(0, 0, 0), (3, 0, 0), (0, -5, 0), (0, 0, 2), (4, -2, 1)])
def test_a_whole_voxel_translation_moves_the_mask_by_exactly_those_voxels(ct: sitk.Image, shift) -> None:
    """Contract: transferring a mask with a translation of whole voxels moves every voxel by that many voxels.

    The transform maps the reference (output) image's points to the input's, as SimpleITK resampling does, so a
    translation by +d voxels moves the content by -d voxels.
    """
    k, cols, rows = 20, (200, 240), (300, 310)
    masks, _ = _mask(ct, {"Box": [_rectangle(ct, k, cols, rows)]}, ["Box"])
    dx, dy, dz = shift
    direction = np.array(ct.GetDirection()).reshape(3, 3)
    offset = direction @ (np.array(shift) * np.array(ct.GetSpacing()))
    moved = apply_linear_transform(masks[0], ct, sitk.TranslationTransform(3, tuple(offset)), is_structure=True)
    expected = {(z - dz, r - dy, c - dx) for z, r, c in _box(k, cols, rows)}
    assert _voxels(moved) == expected


def test_a_rigid_transform_then_its_inverse_returns_the_mask(ct: sitk.Image) -> None:
    """Contract: the fixed-to-moving transfer uses the inverse; applying a transform and then its inverse is identity.

    A rotation about the image centre by 5 degrees with a translation, as a registration result would be. Nearest
    neighbour resampling can move boundary voxels, so the round trip must keep at least 95% of the voxels and add
    no more than 5%.
    """
    k, cols, rows = 20, (200, 240), (300, 310)
    masks, _ = _mask(ct, {"Box": [_rectangle(ct, k, cols, rows)]}, ["Box"])
    centre = ct.TransformContinuousIndexToPhysicalPoint([(s - 1) / 2 for s in ct.GetSize()])
    tfm = sitk.Euler3DTransform(centre, 0.0, 0.0, np.deg2rad(5.0), (6.0, -4.0, 0.0))
    there = apply_linear_transform(masks[0], ct, tfm, is_structure=True)
    back = _voxels(apply_linear_transform(there, ct, tfm.GetInverse(), is_structure=True))
    original = _voxels(masks[0])
    assert len(back & original) >= 0.95 * len(original)
    assert len(back - original) <= 0.05 * len(original)
