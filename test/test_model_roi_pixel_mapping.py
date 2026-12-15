"""Contract tests for the pixel <-> patient-coordinate mapping (OnkoDICOM #125).

DICOM PS3.3 C.7.6.2.1.1: for an axial image, the centre of pixel (column c, row r) is at
ImagePositionPatient + c * column spacing along the row direction, + r * row spacing along the column direction.
ROI.pixel_to_rcs writes ROI points with it; ROI.calculate_pixels / calculate_pixels_sagittal read them back for
display. They used to be off by one in opposite directions, so OnkoDICOM showed contours where they were drawn while
every RTSTRUCT it wrote was one pixel off the image for any other system.

Uses the real CT and RTSTRUCT of the DICOM-RT-02 test set (downloaded into test/testdata by CI).
"""

from pathlib import Path

import numpy as np
import pytest
from pydicom import dcmread

from src.Model import ROI


def _testdata(modality):
    for path in sorted(Path.cwd().joinpath("test", "testdata").rglob("*.dcm")):
        ds = dcmread(path, stop_before_pixels=True)
        if ds.Modality == modality:
            return ds
    raise FileNotFoundError(f"no {modality} under test/testdata (see .github/workflows for DICOM-RT-02)")


@pytest.fixture(scope="module")
def ct():
    ds = _testdata("CT")
    assert [float(v) for v in ds.ImageOrientationPatient] == [1, 0, 0, 0, 1, 0], "an axial, head-first-supine CT"
    return ds


def _expected(ds, column, row):
    x0, y0 = (float(v) for v in ds.ImagePositionPatient[:2])
    row_spacing, column_spacing = (float(v) for v in ds.PixelSpacing)
    return x0 + column * column_spacing, y0 + row * row_spacing


@pytest.mark.parametrize("column, row", [(0, 0), (1, 1), (37, 211), (255, 256), (511, 511)])
def test_a_pixel_is_written_at_its_own_centre(ct, column, row):
    """Before #125 this gave pixel (column - 1, row - 1), and pixel 0 wrapped to the last pixel."""
    pixlut = ROI.calculate_matrix(ct)
    assert ROI.pixel_to_rcs(pixlut, column, row) == pytest.approx(_expected(ct, column, row))


def test_a_point_rounded_past_the_edge_is_clamped_not_wrapped(ct):
    pixlut = ROI.calculate_matrix(ct)
    last = ct.Columns - 1
    assert ROI.pixel_to_rcs(pixlut, last + 1, -1) == pytest.approx(_expected(ct, last, 0))


@pytest.mark.parametrize("reader", [ROI.calculate_pixels, ROI.calculate_pixels_sagittal])
def test_writing_then_displaying_a_pixel_returns_the_same_pixel(ct, reader):
    pixlut = ROI.calculate_matrix(ct)
    pixels = [(0, 0), (1, 0), (0, 1), (100, 200), (ct.Columns - 1, ct.Rows - 1)]
    contour = []
    for column, row in pixels:
        contour.extend([*ROI.pixel_to_rcs(pixlut, column, row), float(ct.ImagePositionPatient[2])])
    assert reader(pixlut, contour) == [[column, row] for column, row in pixels]


def test_another_systems_contour_is_displayed_at_the_nearest_pixel():
    """Every point of a real RTSTRUCT contour lands on the pixel whose centre is nearest it, on the CT slice the
    contour references. Before #125 the "first centre greater than" lookup was up to a whole pixel off."""
    rtss = _testdata("RTSTRUCT")
    cts = {}
    for path in Path.cwd().joinpath("test", "testdata").rglob("*.dcm"):
        ds = dcmread(path, stop_before_pixels=True)
        if ds.Modality == "CT":
            cts[ds.SOPInstanceUID] = ds
    checked = 0
    for roi in rtss.ROIContourSequence:
        for contour in getattr(roi, "ContourSequence", [])[:5]:
            if "ContourImageSequence" not in contour:
                continue
            ct = cts.get(contour.ContourImageSequence[0].ReferencedSOPInstanceUID)
            if ct is None:
                continue
            pixlut = ROI.calculate_matrix(ct)
            row_spacing, column_spacing = (float(v) for v in ct.PixelSpacing)
            data = [float(v) for v in contour.ContourData]
            for (column, row), i in zip(ROI.calculate_pixels(pixlut, data), range(0, len(data), 3)):
                cx, cy = _expected(ct, column, row)
                assert abs(cx - data[i]) <= column_spacing / 2 + 1e-6
                assert abs(cy - data[i + 1]) <= row_spacing / 2 + 1e-6
                checked += 1
    assert checked > 100, "the test set's RTSTRUCT should reference its CT slices"


@pytest.mark.parametrize("prone, feetfirst", [(False, True), (True, False), (True, True)])
def test_mirrored_orientations_round_trip_too(prone, feetfirst):
    """With a reversed axis the table runs downwards; nearest-centre does not depend on direction."""
    xs = list(250.0 - np.arange(512) * 0.9765625)
    ys = list(-250.0 + np.arange(512) * 0.9765625) if not prone else list(250.0 - np.arange(512) * 0.9765625)
    pixlut = [xs, ys]
    pixels = [(0, 0), (3, 7), (511, 511)]
    contour = []
    for column, row in pixels:
        contour.extend([*ROI.pixel_to_rcs(pixlut, column, row), 0.0])
    assert ROI.calculate_pixels(pixlut, contour, prone=prone, feetfirst=feetfirst) == [[c, r] for c, r in pixels]
