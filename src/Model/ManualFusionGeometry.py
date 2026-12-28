"""The geometry of manual fusion, from each series' own DICOM tags (#163).

One transform, ``tfm``, maps a fixed patient point (LPS, mm) to the moving patient point shown over it. The overlay
(vtkImageReslice's ResliceAxes) and ROI transfer (MovingDictContainer "tfm") are both derived from it, so what the
user sees is what is transferred.

    tfm = C . U
    ResliceAxes = V_m . T_m^-1 . tfm . T_f . V_f^-1

- T (per series): voxel (column i, row j, slice k) -> LPS, from ImageOrientationPatient, PixelSpacing and the
  ImagePositionPatient of the first and last slice in the stack order (image_stack_sort).
- V (per VTK image): voxel -> VTK coordinates, the image's origin + index * spacing.
- C: identity when the true relation is shown. Otherwise the rigid map that sends fixed voxel (0, 0, 0) to moving
  voxel (0, 0, 0) and the fixed voxel axes onto the moving ones, the behaviour before #163 (``first_voxel_alignment``).
- U: the user's controls (see ``control_transform``).

Assumption: the stack is evenly spaced. vtkDICOMImageReader builds a uniform grid, and the slice axis here is
(IPP[last] - IPP[first]) / (n - 1). Uneven stacks are issue #144 and are not settled here.
"""

from __future__ import annotations

from collections.abc import Sequence

import numpy as np
from pydicom.dataset import Dataset

LPS_TO_RAS = np.diag([-1.0, -1.0, 1.0, 1.0])


ORTHONORMAL_TOLERANCE = 1e-6
IOP_TOLERANCE = 1e-4


class SeriesGeometryError(ValueError):
    """A series whose tags cannot give a voxel-to-patient matrix."""

    def __init__(self, reason: str) -> None:
        super().__init__(f"Cannot derive the series geometry: {reason}")
        self.reason = reason


class NonRigidTransformError(SeriesGeometryError):
    """A transform that is not a proper rotation: applied to a structure it would distort it (scale or shear)."""

    def __init__(self, what: str, matrix: np.ndarray, consequence: str = "distort") -> None:
        deviation = float(np.abs(matrix.T @ matrix - np.eye(3)).max())
        super().__init__(
            f"{what} is not a proper rotation (det {np.linalg.det(matrix):+.6f}, off orthonormal by {deviation:.1e}); "
            f"refusing rather than {consequence} a structure"
        )
        self.matrix = matrix


class MirroringTransformError(NonRigidTransformError):
    """A transform with a negative determinant: applied to a structure it would mirror it."""

    def __init__(self, what: str, matrix: np.ndarray) -> None:
        super().__init__(what, matrix, consequence="mirror")


def voxel_to_lps(headers: Sequence[Dataset], single_slice_mm: float) -> np.ndarray:
    """The 4x4 matrix from voxel (column i, row j, slice k) to LPS mm.

    Args:
        headers: the series' slices in stack order (image_stack_sort, the order VTK stacks them in).
        single_slice_mm: the slice thickness to use when the series has one slice; its axis is then along
            -(row x column), the direction image_stack_sort sorts towards.

    Returns:
        The voxel -> LPS matrix. Column 0 is the row direction (IOP[:3]) times the column spacing, column 1 the
        column direction (IOP[3:]) times the row spacing, column 2 the step from one slice to the next.

    Raises:
        SeriesGeometryError: no slices, or a stack whose first and last slice are at the same position.
    """
    if not headers:
        raise SeriesGeometryError("the series has no slices")
    first = headers[0]
    iop = np.array([float(v) for v in first.ImageOrientationPatient])
    row_mm, col_mm = (float(v) for v in first.PixelSpacing)
    origin = np.array([float(v) for v in first.ImagePositionPatient])
    if len(headers) > 1:
        last = np.array([float(v) for v in headers[-1].ImagePositionPatient])
        slice_axis = (last - origin) / (len(headers) - 1)
        if np.linalg.norm(slice_axis) < 1e-6:
            raise SeriesGeometryError("the first and last slices have the same ImagePositionPatient")
    else:
        slice_axis = -np.cross(iop[:3], iop[3:]) * float(single_slice_mm)
    matrix = np.eye(4)
    matrix[:3, 0] = iop[:3] * col_mm
    matrix[:3, 1] = iop[3:] * row_mm
    matrix[:3, 2] = slice_axis
    matrix[:3, 3] = origin
    return matrix


def grid_matrix(origin: Sequence[float], spacing: Sequence[float]) -> np.ndarray:
    """The 4x4 matrix from voxel index to VTK coordinates: origin + index * spacing."""
    matrix = np.diag([float(s) for s in spacing] + [1.0])
    matrix[:3, 3] = [float(o) for o in origin]
    return matrix


def orthonormal_axes(voxel_to_patient: np.ndarray) -> np.ndarray:
    """The series' frame in LPS, as the columns of a 3x3 orthonormal matrix: row direction, column direction, and
    the slice normal (row x column) signed to point the way the stack advances.

    The normal, not the IPP step, is the third axis, so that a tilted stack (IPP step not along the normal) still
    gives a rigid frame. image_stack_sort stacks in descending (row x column) . IPP, so for a loaded series the
    third axis is -(row x column) and every frame has determinant -1.

    Raises:
        SeriesGeometryError: the IOP vectors are not orthogonal unit vectors, or the slices advance within the plane.
    """
    row = voxel_to_patient[:3, 0] / np.linalg.norm(voxel_to_patient[:3, 0])
    column = voxel_to_patient[:3, 1] / np.linalg.norm(voxel_to_patient[:3, 1])
    if abs(float(row @ column)) > IOP_TOLERANCE:
        raise SeriesGeometryError("the ImageOrientationPatient row and column vectors are not orthogonal")
    normal = np.cross(row, column)
    step = voxel_to_patient[:3, 2]
    along = float(step @ normal)
    if abs(along) < 1e-3 * float(np.linalg.norm(step)):
        raise SeriesGeometryError("the slices advance within the image plane")
    # IOP is stored rounded (GE writes 6 significant digits), so row and column can be off orthogonal by up to
    # IOP_TOLERANCE. Return the nearest orthonormal frame (polar decomposition), which keeps the determinant's sign,
    # so the transforms built from it are proper rotations to 1e-6 and the mirroring check still means mirroring.
    u, _, vt = np.linalg.svd(np.column_stack([row, column, np.sign(along) * normal]))
    return u @ vt


def proper_rotation(matrix: np.ndarray, what: str) -> np.ndarray:
    """``matrix`` if it is orthonormal with determinant +1 (within 1e-6).

    Raises:
        MirroringTransformError: the determinant is negative (it would mirror a structure).
        NonRigidTransformError: otherwise not a proper rotation (it would scale or shear a structure).
    """
    if np.linalg.det(matrix) < 0:
        raise MirroringTransformError(what, matrix)
    if (
        not np.allclose(matrix.T @ matrix, np.eye(3), atol=ORTHONORMAL_TOLERANCE)
        or abs(np.linalg.det(matrix) - 1.0) > ORTHONORMAL_TOLERANCE
    ):
        raise NonRigidTransformError(what, matrix)
    return matrix


def voxel_centre(voxel_to_patient: np.ndarray, dimensions: Sequence[int]) -> np.ndarray:
    """The LPS position of the centre of a volume of the given (columns, rows, slices)."""
    index = np.array([(float(n) - 1.0) / 2.0 for n in dimensions] + [1.0])
    return (voxel_to_patient @ index)[:3]


def _rotation(axis: int, degrees: float) -> np.ndarray:
    """The right-handed rotation about one coordinate axis, as vtkTransform.RotateX/Y/Z builds it."""
    c, s = np.cos(np.deg2rad(degrees)), np.sin(np.deg2rad(degrees))
    # The two axes the rotation turns, in right-handed (cyclic) order: y -> z about x, z -> x about y, x -> y about z
    i, j = ((1, 2), (2, 0), (0, 1))[axis]
    rotation = np.eye(3)
    rotation[i, i], rotation[i, j], rotation[j, i], rotation[j, j] = c, -s, s, c
    return rotation


def control_rotation(rx: float, ry: float, rz: float) -> np.ndarray:
    """The rotation the controls set, in the fixed image's voxel axes.

    The display before #163 applied RotateX(-rx), RotateY(-ry), RotateZ(-rz) with PostMultiply, which is
    Rz(-rz) . Ry(-ry) . Rx(-rx). This keeps that order and those signs.
    """
    return _rotation(2, -rz) @ _rotation(1, -ry) @ _rotation(0, -rx)


def control_transform(
    translation: Sequence[float], rotation_deg: Sequence[float], axes: np.ndarray, pivot: np.ndarray
) -> np.ndarray:
    """U: the 4x4 fixed LPS -> LPS transform the controls set, before C.

    The controls act in the fixed image's voxel axes (``axes``, unit LPS directions of column, row and slice), the
    way the display before #163 acted on VTK coordinates: a point x samples pivot + R (x - pivot + t). So +tx moves
    the overlay towards lower columns, as it did. In LPS:

        U(p) = pivot + A R A^T (p - pivot) + A R t,    A = axes, R = control_rotation, t = translation (mm)

    Args:
        translation: (tx, ty, tz) in mm along the fixed column, row and slice axes.
        rotation_deg: (rx, ry, rz) in degrees about those axes.
        axes: 3x3, the fixed voxel axes' unit directions in LPS.
        pivot: the LPS point the rotation turns about.

    Returns:
        The 4x4 matrix of U.
    """
    rotation = axes @ control_rotation(*rotation_deg) @ axes.T
    pivot = np.asarray(pivot, dtype=float)
    matrix = np.eye(4)
    matrix[:3, :3] = rotation
    matrix[:3, 3] = pivot - rotation @ pivot + axes @ control_rotation(*rotation_deg) @ np.asarray(translation, float)
    return matrix


def first_voxel_alignment(fixed_voxel_to_lps: np.ndarray, moving_voxel_to_lps: np.ndarray) -> np.ndarray:
    """C when the true relation is off: fixed voxel (0, 0, 0) onto moving voxel (0, 0, 0), fixed axes onto moving axes.

        C(p) = q0 + D_m D_f^T (p - p0)

    D_m D_f^T is a proper rotation because both frames come from the same stack sort (``orthonormal_axes``). With
    the same spacing, fixed voxel (i, j, k) then shows moving voxel (i, j, k), as before #163.

    Raises:
        MirroringTransformError: the frames differ in handedness (a stack not sorted by image_stack_sort, or a sort
            tie), so aligning them would mirror the moving image.
    """
    rotation = proper_rotation(
        orthonormal_axes(moving_voxel_to_lps) @ orthonormal_axes(fixed_voxel_to_lps).T, "aligning the two series' axes"
    )
    matrix = np.eye(4)
    matrix[:3, :3] = rotation
    matrix[:3, 3] = moving_voxel_to_lps[:3, 3] - rotation @ fixed_voxel_to_lps[:3, 3]
    return matrix


def reslice_axes(
    moving_grid: np.ndarray,
    moving_voxel_to_lps: np.ndarray,
    tfm: np.ndarray,
    fixed_voxel_to_lps: np.ndarray,
    fixed_grid: np.ndarray,
) -> np.ndarray:
    """ResliceAxes: the reslice output's coordinates -> the moving VTK image's coordinates, through tfm."""
    return moving_grid @ np.linalg.inv(moving_voxel_to_lps) @ tfm @ fixed_voxel_to_lps @ np.linalg.inv(fixed_grid)


# A saved manual fusion session (TranslateRotateMenu's Spatial Registration Object) records the true-relation
# setting it was made with, beside the slider tags (0x7777, 0x0020) and (0x7777, 0x0021): the sliders mean a
# different pose in each mode. A file without it was saved before #163, when zero offset meant the first voxels
# coincide, so it loads with the setting off and reproduces its pose.
TRUE_RELATION_TAG = (0x7777, 0x0022)
_TRUE_RELATION_VALUES = {"1": True, "0": False}


class SavedTrueRelationError(ValueError):
    """A saved session whose true-relation tag is neither "1" nor "0"."""

    def __init__(self, value: object) -> None:
        super().__init__(f"The saved manual fusion true-relation tag must be '1' or '0', not {value!r}")
        self.value = value


def write_true_relation(dataset: Dataset, true_relation: bool) -> None:
    """Record the true-relation setting in a saved session."""
    dataset.add_new(TRUE_RELATION_TAG, "LT", "1" if true_relation else "0")


def saved_true_relation(dataset: Dataset) -> bool:
    """The true-relation setting a saved session was made with; off for a file saved before #163.

    Raises:
        SavedTrueRelationError: the tag is present with another value.
    """
    if TRUE_RELATION_TAG not in dataset:
        return False
    value = str(dataset[TRUE_RELATION_TAG].value).strip()
    if value not in _TRUE_RELATION_VALUES:
        raise SavedTrueRelationError(value)
    return _TRUE_RELATION_VALUES[value]
