"""Contract tests for src.Model.DicomUtils.truncate_ds_fields.

The contract, from DICOM PS3.5 Table 6.2-1: every Decimal String value written out is at most 16 characters,
and still represents the number it was given. The function runs on the RTSTRUCT built for a moving image
(MovingImageLoader) and on the exported Spatial Registration Object (TranslateRotateMenu), both of which
carry values computed in floating point, and most of them multi-valued (ContourData, the transformation matrix).
"""

import math
from pathlib import Path

import numpy as np
import pytest
from pydicom import dcmread
from pydicom.dataset import Dataset
from pydicom.sequence import Sequence

from src.Model.DicomUtils import truncate_ds_fields

DS_MAX_LENGTH = 16


def _ds_strings(ds):
    """Every DS value in the dataset, nested sequences included, as the string that would be written."""
    found = []
    for elem in ds.iterall():
        if elem.VR != "DS" or elem.value is None or elem.value == "":
            continue
        values = elem.value if elem.VM > 1 else [elem.value]
        found.extend(str(v) for v in values)
    return found


def _real_rtstruct():
    """The RTSTRUCT from the DICOM-RT-02 test set (downloaded into test/testdata by CI)."""
    for path in sorted(Path.cwd().joinpath("test", "testdata").rglob("*.dcm")):
        ds = dcmread(path, stop_before_pixels=True)
        if ds.Modality == "RTSTRUCT":
            return ds
    raise FileNotFoundError("no RTSTRUCT under test/testdata; see .github/workflows for the DICOM-RT-02 download")


def _rigid_transform(degrees, translation):
    theta = math.radians(degrees)
    rotation = np.array([[math.cos(theta), -math.sin(theta), 0.0], [math.sin(theta), math.cos(theta), 0.0], [0.0, 0.0, 1.0]])
    return rotation, np.array(translation)


def test_transformed_contours_from_a_real_rtstruct_are_written_within_16_characters():
    """ContourData moved by a rigid transform, as image fusion does, comes out valid and unchanged in meaning."""
    ds = _real_rtstruct()
    rotation, translation = _rigid_transform(5.0, [1.25, -3.5, 0.75])
    expected = {}
    for roi_index, roi in enumerate(ds.ROIContourSequence):
        for contour_index, contour in enumerate(getattr(roi, "ContourSequence", [])):
            points = np.asarray(contour.ContourData, dtype=float).reshape(-1, 3)
            moved = (points @ rotation.T + translation).ravel().tolist()
            contour.ContourData = moved
            expected[(roi_index, contour_index)] = moved
    assert expected, "the test RTSTRUCT has no contours"
    assert max(len(str(v)) for values in expected.values() for v in values) > DS_MAX_LENGTH, (
        "the transform must produce values longer than 16 characters, or this test proves nothing"
    )

    truncate_ds_fields(ds)

    assert max(len(s) for s in _ds_strings(ds)) <= DS_MAX_LENGTH
    for (roi_index, contour_index), moved in expected.items():
        written = ds.ROIContourSequence[roi_index].ContourSequence[contour_index].ContourData
        assert len(written) == len(moved), "no coordinate may be dropped or added"
        assert [float(v) for v in written] == pytest.approx(moved, rel=1e-9, abs=1e-9)


def test_a_registration_matrix_computed_in_float32_is_written_within_16_characters():
    """The Spatial Registration Object's 4x4 matrix, built from float32 as TranslateRotateMenu builds it."""
    rotation, translation = _rigid_transform(7.3, [12.5, -4.25, 0.5])
    matrix = np.eye(4, dtype=np.float32)
    matrix[:3, :3] = rotation
    matrix[:3, 3] = translation
    values = [float(v) for v in matrix.ravel()]
    ds = Dataset()
    ds.RegistrationSequence = Sequence([Dataset()])
    ds.RegistrationSequence[0].FrameOfReferenceTransformationMatrix = values

    truncate_ds_fields(ds)

    written = ds.RegistrationSequence[0].FrameOfReferenceTransformationMatrix
    assert len(written) == 16
    assert max(len(str(v)) for v in written) <= DS_MAX_LENGTH
    assert [float(v) for v in written] == pytest.approx(values, rel=1e-9, abs=1e-9)


@pytest.mark.parametrize(
    "value",
    [1 / 3, -123.456789012345, 1.2345678901234568e18, -1.2345678901e-100, 0.0, -0.0, 42.0],
    ids=["third", "negative-long", "large", "tiny-3-digit-exponent", "zero", "negative-zero", "short"],
)
def test_a_single_value_is_written_within_16_characters_and_keeps_its_value(value):
    ds = Dataset()
    ds.SliceThickness = value

    truncate_ds_fields(ds)

    assert len(str(ds.SliceThickness)) <= DS_MAX_LENGTH
    assert float(ds.SliceThickness) == pytest.approx(value, rel=1e-9)


def test_a_value_that_cannot_be_formatted_is_kept_so_the_value_count_never_changes():
    """A non-finite value has no DS form; dropping it would shift every later coordinate in a contour."""
    ds = Dataset()
    ds.ContourData = [1 / 3, float("nan"), 2.0]

    truncate_ds_fields(ds)

    assert len(ds.ContourData) == 3
    assert float(ds.ContourData[0]) == pytest.approx(1 / 3, rel=1e-9)
    assert math.isnan(float(ds.ContourData[1]))
    assert float(ds.ContourData[2]) == 2.0


def test_elements_that_are_not_decimal_strings_are_left_alone():
    ds = Dataset()
    ds.PatientName = "Test^Patient"
    ds.ROINumber = 12345678
    ds.SliceThickness = 1 / 3

    truncate_ds_fields(ds)

    assert ds.PatientName == "Test^Patient"
    assert ds.ROINumber == 12345678
