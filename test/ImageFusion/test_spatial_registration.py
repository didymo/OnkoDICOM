"""The Spatial Registration files image fusion saves hold the registration DICOM defines (#166).

PS3.3 C.20.2.1.1: the matrix takes a point of the referenced images to the Registered RCS, here moving -> fixed in LPS
mm. Known answers: a fixed point and the moving point a transform sends it to are computed without the code under test,
and the matrix read back from the file must take the second to the first.
"""

import numpy as np
import pydicom
import pytest
import SimpleITK as sitk
from pydicom.dataset import Dataset, FileDataset, FileMetaDataset
from pydicom.uid import CTImageStorage, ImplicitVRLittleEndian, PositronEmissionTomographyImageStorage, generate_uid

from src.Model import ImageFusion
from src.Model.MovingDictContainer import MovingDictContainer
from src.Model.PatientDictContainer import PatientDictContainer
from src.Model.SpatialRegistration import (
    RegistrationError,
    matrix_type,
    saved_controls,
    slices,
    spatial_registration,
    write_controls,
)

FIXED_POINTS = np.array([[50.0, -40.0, 100.0], [-120.0, 80.0, -300.0], [0.0, 0.0, 0.0]])


def _transform() -> sitk.CompositeTransform:
    """A registration as platipy gives it: Euler then versor, rotated and moved, fixed point -> moving point."""
    euler = sitk.Euler3DTransform((10.0, 20.0, -30.0), 0.02, -0.03, np.deg2rad(5), (12.0, -7.0, 40.0))
    versor = sitk.VersorRigid3DTransform()
    versor.SetCenter((5.0, 5.0, 5.0))
    versor.SetTranslation((3.0, 2.0, 1.0))
    composite = sitk.CompositeTransform(3)
    composite.AddTransform(euler)
    composite.AddTransform(versor)
    return composite


def _matrix(transform) -> np.ndarray:
    """The 4x4 of a transform, from where it sends the origin and the unit points."""
    origin = np.array(transform.TransformPoint((0.0, 0.0, 0.0)))
    matrix = np.eye(4)
    matrix[:3, 3] = origin
    for axis in range(3):
        matrix[:3, axis] = np.array(transform.TransformPoint(tuple(np.eye(3)[axis]))) - origin
    return matrix


def _series(count: int, sop_class: str, study: str, frame: str | None) -> dict:
    """A patient container's dataset: ``count`` slices, and an RTSTRUCT entry that is not a slice."""
    series, dataset = generate_uid(), {}
    for k in range(count):
        image = Dataset()
        image.SOPClassUID, image.SOPInstanceUID = sop_class, generate_uid()
        image.StudyInstanceUID, image.SeriesInstanceUID = study, series
        image.PatientName, image.PatientID = "Known^Answer", "P1"
        image.StudyDate = "20260101"
        if frame:
            image.FrameOfReferenceUID = frame
        dataset[k] = image
    dataset["rtss"] = Dataset()
    return dataset


@pytest.fixture
def fixed() -> dict:
    return _series(3, CTImageStorage, generate_uid(), generate_uid())


@pytest.fixture
def moving() -> dict:
    return _series(2, PositronEmissionTomographyImageStorage, generate_uid(), generate_uid())


def _round_trip(ds: Dataset, path) -> Dataset:
    ds.save_as(path, implicit_vr=True, little_endian=True)
    return pydicom.dcmread(path, force=True)


def _saved_matrix(item: Dataset) -> np.ndarray:
    return np.array(item.MatrixRegistrationSequence[0].MatrixSequence[0].FrameOfReferenceTransformationMatrix, float).reshape(
        4, 4
    )


def _assert_registers_moving_to_fixed(item: Dataset) -> None:
    for point in FIXED_POINTS:
        shown_over = np.append(_transform().TransformPoint(tuple(point)), 1.0)
        assert np.allclose((_saved_matrix(item) @ shown_over)[:3], point, atol=1e-6)


def test_the_matrix_takes_a_moving_point_to_the_fixed_point(fixed, moving, tmp_path) -> None:
    """Contract: item 1 is the fixed series, unmoved; item 2 the moving series, with moving -> fixed."""
    ds = spatial_registration(_matrix(_transform()), slices(fixed), slices(moving), "Test")
    saved = _round_trip(ds, tmp_path / "reg.dcm")
    first, second = saved.RegistrationSequence
    assert np.array_equal(_saved_matrix(first), np.eye(4))
    _assert_registers_moving_to_fixed(second)
    assert second.MatrixRegistrationSequence[0].MatrixSequence[0].FrameOfReferenceTransformationMatrixType == "RIGID"


def test_it_refers_to_the_real_images_and_frames(fixed, moving, tmp_path) -> None:
    """Contract: each item names its own series' frame and every one of its slices; the object is in the fixed frame."""
    saved = _round_trip(spatial_registration(np.eye(4), slices(fixed), slices(moving), "Test"), tmp_path / "reg.dcm")
    assert saved.FrameOfReferenceUID == fixed[0].FrameOfReferenceUID
    assert saved.StudyInstanceUID == fixed[0].StudyInstanceUID
    for item, series in zip(saved.RegistrationSequence, (fixed, moving)):
        assert item.FrameOfReferenceUID == series[0].FrameOfReferenceUID
        named = [(i.ReferencedSOPClassUID, i.ReferencedSOPInstanceUID) for i in item.ReferencedImageSequence]
        assert named == [(s.SOPClassUID, s.SOPInstanceUID) for s in slices(series)]
    assert [s.SeriesInstanceUID for s in saved.ReferencedSeriesSequence] == [fixed[0].SeriesInstanceUID]
    other = saved.StudiesContainingOtherReferencedInstancesSequence[0]
    assert other.StudyInstanceUID == moving[0].StudyInstanceUID
    assert other.ReferencedSeriesSequence[0].SeriesInstanceUID == moving[0].SeriesInstanceUID


def test_it_is_a_new_object_not_one_of_the_images(fixed, moving) -> None:
    """Contract: the object never reuses an image's SOP Instance UID or series."""
    ds = spatial_registration(np.eye(4), slices(fixed), slices(moving), "Test")
    images = slices(fixed) + slices(moving)
    assert ds.SOPInstanceUID not in {image.SOPInstanceUID for image in images}
    assert ds.SeriesInstanceUID not in {image.SeriesInstanceUID for image in images}


def test_series_sharing_a_frame_are_told_apart_by_their_images(moving) -> None:
    """Contract: PET and CT from one scanner share a frame, which cannot be given two different transforms."""
    study = moving[0].StudyInstanceUID
    fixed = _series(2, CTImageStorage, study, moving[0].FrameOfReferenceUID)
    ds = spatial_registration(_matrix(_transform()), slices(fixed), slices(moving), "Test")
    assert all("FrameOfReferenceUID" not in item for item in ds.RegistrationSequence)
    assert all(item.ReferencedImageSequence for item in ds.RegistrationSequence)
    assert [s.SeriesInstanceUID for s in ds.ReferencedSeriesSequence] == [
        fixed[0].SeriesInstanceUID,
        moving[0].SeriesInstanceUID,
    ]
    assert "StudiesContainingOtherReferencedInstancesSequence" not in ds


@pytest.mark.parametrize(
    "matrix",
    [np.eye(3), np.full((4, 4), np.nan), np.diag([1.0, 1.0, 0.0, 1.0]), np.array(np.eye(4)[[0, 1, 3, 2]])],
    ids=["3x3", "nan", "singular", "bad_last_row"],
)
def test_a_transform_that_is_not_one_is_refused(fixed, moving, matrix) -> None:
    with pytest.raises(RegistrationError):
        spatial_registration(matrix, slices(fixed), slices(moving), "Test")


def test_a_series_that_cannot_be_referred_to_is_refused(fixed, moving) -> None:
    """Contract: no slices, or a fixed series with no frame, is an error, never an invented UID."""
    for bad_fixed, bad_moving in (({}, moving), (fixed, {}), (_series(1, CTImageStorage, generate_uid(), None), moving)):
        with pytest.raises(RegistrationError):
            spatial_registration(np.eye(4), slices(bad_fixed), slices(bad_moving), "Test")


def test_a_matrix_that_scales_or_mirrors_is_not_called_rigid() -> None:
    assert matrix_type(np.diag([1.1, 1.0, 1.0, 1.0])) == "AFFINE"
    assert matrix_type(np.diag([-1.0, 1.0, 1.0, 1.0])) == "AFFINE"
    assert matrix_type(_matrix(_transform())) == "RIGID"


@pytest.fixture
def containers(fixed, moving, tmp_path):
    patient, other = PatientDictContainer(), MovingDictContainer()
    patient.clear()
    other.clear()
    patient.set_initial_values(str(tmp_path), fixed, {})
    other.set_initial_values(str(tmp_path), moving, {})
    yield
    patient.clear()
    other.clear()


def test_automatic_fusion_saves_moving_to_fixed(containers, moving, tmp_path) -> None:
    """Contract: the file written after a registration holds its inverse, moving -> fixed, for the moving images."""
    affine = ImageFusion.convert_composite_to_affine_transform(_transform())
    ImageFusion.write_transform_to_dcm(ImageFusion.convert_combined_affine_to_matrix(affine))
    item = pydicom.dcmread(tmp_path / "transform.dcm", force=True).RegistrationSequence[1]
    _assert_registers_moving_to_fixed(item)
    assert item.ReferencedImageSequence[0].ReferencedSOPInstanceUID == moving[0].SOPInstanceUID
    assert item.MatrixRegistrationSequence[0].RegistrationTypeCodeSequence[0].CodeValue == "125024"


@pytest.mark.parametrize("frame", ["own", "shared", "none"])
def test_saving_says_when_another_system_may_ignore_the_alignment(fixed, moving, tmp_path, frame) -> None:
    """Contract: a PET and CT from one scanner share a frame, so a correction made by hand may not be seen elsewhere.
    The user is told when it is saved, and only then."""
    from types import SimpleNamespace
    from unittest.mock import patch

    from src.View.ImageFusion.TranslateRotateMenu import TranslateRotateMenu

    for image in slices(moving):
        if frame == "shared":
            image.FrameOfReferenceUID = fixed[0].FrameOfReferenceUID
        elif frame == "none":
            del image.FrameOfReferenceUID
    file_meta = FileMetaDataset()
    file_meta.TransferSyntaxUID = ImplicitVRLittleEndian
    registration = spatial_registration(_matrix(_transform()), slices(fixed), slices(moving), "Test")
    ds = FileDataset("transform.dcm", registration, file_meta=file_meta)
    menu = SimpleNamespace(
        _get_vtk_engine_callback=lambda: SimpleNamespace(moving_dir=""), _create_spatial_registration_dicom=lambda engine: ds
    )
    path, module = tmp_path / "transform.dcm", "src.View.ImageFusion.TranslateRotateMenu"
    with (
        patch(f"{module}.QFileDialog.getSaveFileName", return_value=(str(path), "")),
        patch(f"{module}.QMessageBox.information") as told,
    ):
        TranslateRotateMenu.save_fusion_state(menu)
    message = told.call_args.args[2]
    assert str(path) in message
    assert ("may ignore this registration" in message) is (frame != "own")


def test_the_controls_round_trip() -> None:
    ds = Dataset()
    write_controls(ds, (1.5, -2.0, 30.0), (0.1, 0.0, -5.0))
    assert saved_controls(ds) == ([1.5, -2.0, 30.0], [0.1, 0.0, -5.0])


def test_a_session_from_before_the_control_tags_keeps_its_translation() -> None:
    display = Dataset()
    display.FrameOfReferenceTransformationMatrix = [1, 0, 0, 4, 0, 1, 0, 5, 0, 0, 1, 6, 0, 0, 0, 1]
    item = Dataset()
    item.MatrixRegistrationSequence = [display]
    ds = Dataset()
    ds.RegistrationSequence = [item]
    assert saved_controls(ds) == ([4.0, 5.0, 6.0], [0.0, 0.0, 0.0])


def test_a_registration_that_is_not_a_saved_session_is_refused(fixed, moving) -> None:
    """Contract: a file from another system has no controls. It is refused, not shown with its rotation dropped."""
    ds = spatial_registration(_matrix(_transform()), slices(fixed), slices(moving), "Test")
    with pytest.raises(RegistrationError):
        saved_controls(ds)


@pytest.mark.parametrize("value", ["1,2", "a,b,c", "", "nan,0,0"])
def test_controls_that_cannot_be_read_are_refused(value) -> None:
    ds = Dataset()
    write_controls(ds, (0, 0, 0), (0, 0, 0))
    ds[0x7777, 0x0021].value = value
    with pytest.raises(RegistrationError):
        saved_controls(ds)
