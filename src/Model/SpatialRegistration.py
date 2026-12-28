"""The DICOM Spatial Registration object (REG) that image fusion saves, manual and automatic (#166).

DICOM PS3.3 C.20.2: each item of RegistrationSequence registers the images it references to the Registered RCS, which
is this object's own Frame of Reference: here the fixed image's. Its matrix takes a point of the item's images to the
Registered RCS (C.20.2.1.1). For the moving image that is moving -> fixed, in LPS mm.

Fusion works with the opposite direction, fixed -> moving (a resampling transform: MovingDictContainer's "tfm"), so
callers pass that and it is inverted here, in one place.
"""

from __future__ import annotations

import datetime
from collections.abc import Mapping

import numpy as np
from pydicom.dataset import Dataset
from pydicom.uid import SpatialRegistrationStorage, generate_uid
from pydicom.valuerep import format_number_as_ds

RIGID_TOLERANCE = 1e-5

_PATIENT_AND_STUDY = {
    # Type 2 attributes: written empty when the fixed image has none
    "PatientName": "",
    "PatientID": "",
    "PatientBirthDate": "",
    "PatientSex": "",
    "StudyDate": "",
    "StudyTime": "",
    "AccessionNumber": "",
    "ReferringPhysicianName": "",
    "StudyID": "",
}


class RegistrationError(ValueError):
    """A registration that cannot be written as a correct Spatial Registration object."""


def slices(dataset: Mapping) -> list[Dataset]:
    """A patient container's image slices, in slice order: the entries with a number for a key, not "rtss" and so on."""
    return [dataset[key] for key in sorted(key for key in dataset if isinstance(key, int))]


def matrix_type(matrix: np.ndarray) -> str:
    """RIGID for a proper rotation and a translation, otherwise AFFINE (C.20.2.1.2)."""
    rotation = matrix[:3, :3]
    orthonormal = np.allclose(rotation.T @ rotation, np.eye(3), atol=RIGID_TOLERANCE)
    return "RIGID" if orthonormal and np.linalg.det(rotation) > 0 else "AFFINE"


def _checked(fixed_to_moving: np.ndarray) -> np.ndarray:
    matrix = np.asarray(fixed_to_moving, dtype=float)
    if matrix.shape != (4, 4) or not np.isfinite(matrix).all():
        raise RegistrationError(f"The fixed to moving transform is not a finite 4x4 matrix: {matrix}")
    if not np.allclose(matrix[3], [0, 0, 0, 1]) or abs(np.linalg.det(matrix)) < 1e-9:
        raise RegistrationError(f"The fixed to moving transform is not an invertible affine matrix: {matrix}")
    return matrix


def _image_references(images: list[Dataset]) -> list[Dataset]:
    references = []
    for image in images:
        reference = Dataset()
        reference.ReferencedSOPClassUID = image.SOPClassUID
        reference.ReferencedSOPInstanceUID = image.SOPInstanceUID
        references.append(reference)
    return references


def _registration_item(images: list[Dataset], matrix: np.ndarray, frame_of_reference: str | None) -> Dataset:
    transform = Dataset()
    transform.FrameOfReferenceTransformationMatrixType = matrix_type(matrix)
    transform.FrameOfReferenceTransformationMatrix = [format_number_as_ds(float(v)) for v in matrix.flatten()]
    registration = Dataset()
    registration.RegistrationTypeCodeSequence = []
    registration.MatrixSequence = [transform]
    item = Dataset()
    if frame_of_reference:
        item.FrameOfReferenceUID = frame_of_reference
    item.ReferencedImageSequence = _image_references(images)
    item.MatrixRegistrationSequence = [registration]
    return item


def _series_reference(images: list[Dataset]) -> Dataset:
    series = Dataset()
    series.SeriesInstanceUID = images[0].SeriesInstanceUID
    series.ReferencedInstanceSequence = _image_references(images)
    return series


def _add_instance_references(ds: Dataset, fixed: list[Dataset], moving: list[Dataset]) -> None:
    """Common Instance Reference (C.12.2): series of this object's own study at the top, other studies' apart."""
    same_study, other_study = [_series_reference(fixed)], []
    (same_study if moving[0].StudyInstanceUID == ds.StudyInstanceUID else other_study).append(_series_reference(moving))
    ds.ReferencedSeriesSequence = same_study
    if other_study:
        study = Dataset()
        study.StudyInstanceUID = moving[0].StudyInstanceUID
        study.ReferencedSeriesSequence = other_study
        ds.StudiesContainingOtherReferencedInstancesSequence = [study]


def spatial_registration(
    fixed_to_moving: np.ndarray, fixed: list[Dataset], moving: list[Dataset], series_description: str
) -> Dataset:
    """The Spatial Registration object for a fusion.

    Args:
        fixed_to_moving: 4x4, a fixed patient point (LPS, mm) to the moving patient point shown over it.
        fixed: the fixed series' slices.
        moving: the moving series' slices.
        series_description: the SeriesDescription to give the object.

    Returns:
        The dataset, without file meta information. Its first registration item is the fixed series (identity), its
        second the moving series.

    Raises:
        RegistrationError: a series has no slices, the fixed series has no Frame of Reference, or the transform is
            not an invertible, finite affine matrix.
    """
    if not fixed or not moving:
        raise RegistrationError(f"The {'moving' if fixed else 'fixed'} series has no image slices to refer to")
    fixed_frame = fixed[0].get("FrameOfReferenceUID")
    if not fixed_frame:
        raise RegistrationError("The fixed series has no Frame of Reference UID to register to")
    moving_frame = moving[0].get("FrameOfReferenceUID")
    moving_to_fixed = np.linalg.inv(_checked(fixed_to_moving))

    now = datetime.datetime.now()
    date, time = now.strftime("%Y%m%d"), now.strftime("%H%M%S")
    ds = Dataset()
    ds.SOPClassUID = SpatialRegistrationStorage
    ds.SOPInstanceUID = generate_uid()
    for keyword, empty in _PATIENT_AND_STUDY.items():
        setattr(ds, keyword, fixed[0].get(keyword, empty))
    if fixed[0].get("SpecificCharacterSet"):
        ds.SpecificCharacterSet = fixed[0].SpecificCharacterSet
    ds.StudyInstanceUID = fixed[0].StudyInstanceUID
    if fixed[0].get("StudyDescription"):
        ds.StudyDescription = fixed[0].StudyDescription
    ds.Modality = "REG"
    ds.SeriesInstanceUID = generate_uid()
    ds.SeriesNumber = 1
    ds.SeriesDescription = series_description
    ds.SeriesDate, ds.SeriesTime = date, time
    ds.InstanceNumber = 1
    ds.InstanceCreationDate, ds.InstanceCreationTime = date, time
    ds.ContentDate, ds.ContentTime = date, time
    ds.ContentLabel = "REGISTRATION"
    ds.ContentDescription = series_description
    ds.ContentCreatorName = ""
    ds.Manufacturer = "OnkoDICOM"
    ds.FrameOfReferenceUID = fixed_frame
    ds.PositionReferenceIndicator = fixed[0].get("PositionReferenceIndicator", "")

    # Two series sharing one Frame of Reference are told apart by their images alone: naming the frame in both items
    # would state two different transforms for it.
    shared = moving_frame == fixed_frame
    ds.RegistrationSequence = [
        _registration_item(fixed, np.eye(4), None if shared else fixed_frame),
        _registration_item(moving, moving_to_fixed, None if shared else moving_frame),
    ]
    _add_instance_references(ds, fixed, moving)
    return ds


def caution_for_other_systems(ds: Dataset) -> str | None:
    """What to tell the user when another system may not use this registration, or None.

    It is matched to the moving series by Frame of Reference. When the moving series shares the fixed one's, or has
    none, its item can name no frame, and IHE-RO MMRO-III has a display treat series in one frame as already aligned.
    """
    if ds.RegistrationSequence[1].get("FrameOfReferenceUID"):
        return None
    return (
        "Caution: the moving series has no Frame of Reference of its own. Another system may ignore this registration "
        "and show the images as they were acquired, without this alignment. Check the alignment there."
    )


# A session saved by manual fusion also holds its controls, as comma-separated text: the controls restore the pose, not
# the matrix. ManualFusionGeometry.TRUE_RELATION_TAG, beside them, says which mode they were set in.
TRANSLATION_TAG = (0x7777, 0x0020)
ROTATION_TAG = (0x7777, 0x0021)


def write_controls(ds: Dataset, translation, rotation) -> None:
    """Record the manual fusion controls: translation in mm and rotation in degrees, each (x, y, z)."""
    ds.add_new(TRANSLATION_TAG, "LT", ",".join(str(v) for v in translation))
    ds.add_new(ROTATION_TAG, "LT", ",".join(str(v) for v in rotation))


def _three_numbers(ds: Dataset, tag: tuple[int, int], what: str) -> list[float]:
    try:
        values = [float(v) for v in str(ds[tag].value).split(",")]
    except ValueError:
        values = []
    if len(values) != 3 or not np.isfinite(values).all():
        raise RegistrationError(f"Its saved {what} is not three numbers: {ds[tag].value!r}")
    return values


def saved_controls(ds: Dataset) -> tuple[list[float], list[float]]:
    """The (translation, rotation) controls of a session saved by manual fusion.

    A session from before the control tags existed holds only the display's matrix, directly in
    MatrixRegistrationSequence; its translation is read from there, with no rotation, as it always was.

    Raises:
        RegistrationError: the file is not a saved manual fusion session (a registration from another system, or from
            automatic fusion), or its controls cannot be read. Its matrix is not used in their place: the controls
            would be shown in the wrong pose.
    """
    if TRANSLATION_TAG in ds or ROTATION_TAG in ds:
        translation = _three_numbers(ds, TRANSLATION_TAG, "translation") if TRANSLATION_TAG in ds else [0.0, 0.0, 0.0]
        rotation = _three_numbers(ds, ROTATION_TAG, "rotation") if ROTATION_TAG in ds else [0.0, 0.0, 0.0]
        return translation, rotation
    try:
        display = ds.RegistrationSequence[0].MatrixRegistrationSequence[0].FrameOfReferenceTransformationMatrix
    except (AttributeError, IndexError):
        raise RegistrationError("It was not saved by OnkoDICOM's manual fusion, so its position cannot be restored") from None
    return [float(display[i]) for i in (3, 7, 11)], [0.0, 0.0, 0.0]
