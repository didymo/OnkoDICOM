"""Manual fusion geometry without the GUI (#163): the voxel-to-patient matrix, the frames, C and U, the refusals,
the saved-session tag and the imageFusion.json setting. The end-to-end contracts are in
test_manual_fusion_geometry_end_to_end.py."""

import json

import numpy as np
import pytest
from pydicom.dataset import Dataset

from src.Model import ManualFusionGeometry as geometry
from src.Model.ImageFusionSettings import (
    ManualTrueRelationSettingError,
    read_manual_true_relation,
    stored_manual_true_relation,
)

AXIAL = [1.0, 0.0, 0.0, 0.0, 1.0, 0.0]


def _slices(iop, positions, spacing=(0.5, 0.75)) -> list[Dataset]:
    slices = []
    for position in positions:
        ds = Dataset()
        ds.ImageOrientationPatient = list(iop)
        ds.ImagePositionPatient = list(position)
        ds.PixelSpacing = list(spacing)
        slices.append(ds)
    return slices


def _descending(n: int, step: float = 3.0) -> list[tuple[float, float, float]]:
    """An axial stack as image_stack_sort orders it: superior first."""
    return [(10.0, 20.0, 30.0 - k * step) for k in range(n)]


def test_the_matrix_takes_its_axes_from_the_tags() -> None:
    """Contract: column axis = IOP row vector x column spacing, row axis = IOP column vector x row spacing."""
    m = geometry.voxel_to_lps(_slices(AXIAL, _descending(4)), single_slice_mm=9.0)
    assert np.allclose(m[:3, 0], (0.75, 0, 0)) and np.allclose(m[:3, 1], (0, 0.5, 0))
    assert np.allclose(m[:3, 2], (0, 0, -3.0)) and np.allclose(m[:3, 3], (10, 20, 30))


@pytest.mark.parametrize("n", [1, 2])
def test_one_and_two_slices_give_a_slice_axis(n) -> None:
    """Boundary: n - 1 = 0 uses the thickness along -(row x column); n - 1 = 1 uses the one step."""
    m = geometry.voxel_to_lps(_slices(AXIAL, _descending(n)), single_slice_mm=9.0)
    assert np.allclose(m[:3, 2], (0, 0, -9.0) if n == 1 else (0, 0, -3.0))


def test_no_slices_is_refused() -> None:
    with pytest.raises(geometry.SeriesGeometryError, match="no slices"):
        geometry.voxel_to_lps([], single_slice_mm=1.0)


def test_slices_at_one_position_are_refused() -> None:
    """Boundary: a stack whose first and last slice coincide has no slice axis; never divide by zero."""
    with pytest.raises(geometry.SeriesGeometryError, match="same ImagePositionPatient"):
        geometry.voxel_to_lps(_slices(AXIAL, [(0, 0, 0), (0, 0, 0)]), single_slice_mm=1.0)


def test_a_tilted_stack_has_an_orthonormal_frame() -> None:
    """Contract: an IPP step with an in-plane component (gantry tilt) still gives a rigid frame along the normal."""
    m = geometry.voxel_to_lps(_slices(AXIAL, [(0, 0, 0), (0, 1.0, -3.0)]), single_slice_mm=1.0)
    axes = geometry.orthonormal_axes(m)
    assert np.allclose(axes.T @ axes, np.eye(3)) and np.allclose(axes[:, 2], (0, 0, -1))


# Tilted about all three axes and written to 4 decimals: row . column is about 1e-5, inside IOP_TOLERANCE (1e-4) but
# outside the 1e-6 that proper_rotation requires (Vivian's example on PR #171).
ROUNDED_OBLIQUE = [0.9974, 0.0091, -0.0709, 0.0, 0.9919, 0.1271]


def _stack_along_normal(iop, n: int = 3, step: float = 3.0) -> list[tuple[float, float, float]]:
    """Slice positions as image_stack_sort orders them: descending along row x column."""
    normal = np.cross(iop[:3], iop[3:])
    return [tuple(np.array((10.0, 20.0, 30.0)) - k * step * normal) for k in range(n)]


@pytest.mark.parametrize("rotation", [(0, 0, 0), (3, -2, 4)], ids=["zero_offset", "rotated"])
@pytest.mark.parametrize("oblique_is", ["fixed", "moving"])
@pytest.mark.parametrize("true_relation", [True, False], ids=["true_relation", "first_voxels"])
def test_a_rounded_oblique_orientation_is_not_refused_as_mirroring(oblique_is, true_relation, rotation) -> None:
    """Contract: an IOP whose rounding leaves row and column a little off orthogonal (within IOP_TOLERANCE) still
    gives a proper rotation, in both modes, as the moving or the fixed series. It is not refused as mirroring."""
    assert 1e-6 < abs(np.dot(ROUNDED_OBLIQUE[:3], ROUNDED_OBLIQUE[3:])) < geometry.IOP_TOLERANCE
    oblique = geometry.voxel_to_lps(_slices(ROUNDED_OBLIQUE, _stack_along_normal(ROUNDED_OBLIQUE)), single_slice_mm=1.0)
    axial = geometry.voxel_to_lps(_slices(AXIAL, _descending(3)), single_slice_mm=1.0)
    fixed, moving = (oblique, axial) if oblique_is == "fixed" else (axial, oblique)
    axes = geometry.orthonormal_axes(fixed)
    assert np.allclose(axes.T @ axes, np.eye(3), atol=1e-12)
    controls = geometry.control_transform((0, 0, 0), rotation, axes, pivot=fixed[:3, 3])
    offset = np.eye(4) if true_relation else geometry.first_voxel_alignment(fixed, moving)
    geometry.proper_rotation((offset @ controls)[:3, :3], "the manual fusion transform")


def _tilted_iop(rng: np.random.Generator, max_deg: float = 10.0) -> np.ndarray:
    """An axial IOP tilted by up to max_deg about each of x, y and z."""
    angles = np.deg2rad(rng.uniform(-max_deg, max_deg, 3))
    rotation = np.eye(3)
    for axis, angle in enumerate(angles):
        c, s = np.cos(angle), np.sin(angle)
        i, j = ((1, 2), (2, 0), (0, 1))[axis]
        turn = np.eye(3)
        turn[i, i], turn[i, j], turn[j, i], turn[j, j] = c, -s, s, c
        rotation = turn @ rotation
    return np.concatenate([rotation[:, 0], rotation[:, 1]])


@pytest.mark.parametrize(
    "rounding",
    [lambda v: float(f"{v:.6g}"), lambda v: round(v, 6), lambda v: round(v, 4)],
    ids=["6_significant_digits", "6_decimals", "4_decimals"],
)
def test_rounded_three_axis_obliques_are_never_refused(rounding) -> None:
    """Contract: over 500 seeded orientations tilted about all three axes, with IOP rounded as scanners write it,
    no series that passes the orthogonality check is refused as mirroring, in either mode. Vivian measured 9-99%
    refused before the fix (PR #171)."""
    rng = np.random.default_rng(171)
    axial = geometry.voxel_to_lps(_slices(AXIAL, _descending(3)), single_slice_mm=1.0)
    checked = 0
    for _ in range(500):
        iop = [rounding(v) for v in _tilted_iop(rng)]
        if abs(np.dot(iop[:3], iop[3:])) > geometry.IOP_TOLERANCE:
            continue  # refused earlier and for its own reason, "not orthogonal"
        oblique = geometry.voxel_to_lps(_slices(iop, _stack_along_normal(iop)), single_slice_mm=1.0)
        for fixed, moving in ((oblique, axial), (axial, oblique)):
            controls = geometry.control_transform((0, 0, 0), (0, 0, 0), geometry.orthonormal_axes(fixed), fixed[:3, 3])
            geometry.proper_rotation(controls[:3, :3], "true relation")
            geometry.proper_rotation((geometry.first_voxel_alignment(fixed, moving) @ controls)[:3, :3], "first voxels")
        checked += 1
    assert checked >= 400, f"only {checked} of 500 orientations reached the check"


def test_iop_vectors_that_are_not_orthogonal_are_refused() -> None:
    m = geometry.voxel_to_lps(_slices([1, 0, 0, 0.1, 0.995, 0], _descending(2)), single_slice_mm=1.0)
    with pytest.raises(geometry.SeriesGeometryError, match="not orthogonal"):
        geometry.orthonormal_axes(m)


def test_slices_advancing_within_the_plane_are_refused() -> None:
    m = geometry.voxel_to_lps(_slices(AXIAL, [(0, 0, 0), (2.0, 0, 0)]), single_slice_mm=1.0)
    with pytest.raises(geometry.SeriesGeometryError, match="within the image plane"):
        geometry.orthonormal_axes(m)


def test_aligning_the_first_voxels_maps_voxel_to_voxel() -> None:
    """Contract: C sends fixed voxel 0 to moving voxel 0, and fixed voxel axes onto moving ones, rigidly."""
    fixed = geometry.voxel_to_lps(_slices(AXIAL, _descending(3)), single_slice_mm=1.0)
    reversed_rows = [-1.0, 0.0, 0.0, 0.0, 1.0, 0.0]  # normal flips, so image_stack_sort stacks inferior first
    moving = geometry.voxel_to_lps(_slices(reversed_rows, [(50.0, 0, -6.0), (50.0, 0, -3.0), (50.0, 0, 0)]), 1.0)
    c = geometry.first_voxel_alignment(fixed, moving)
    assert np.allclose(c @ fixed[:, 3], moving[:, 3])
    assert np.allclose(np.linalg.det(c[:3, :3]), 1.0)
    voxel = np.array((2.0, 3.0, 1.0, 1.0))
    assert np.allclose(np.linalg.inv(moving) @ c @ fixed @ voxel, voxel)


def test_aligning_frames_of_opposite_handedness_is_refused() -> None:
    """Contract: a stack not sorted as image_stack_sort sorts (here inferior first) would be mirrored: refused."""
    fixed = geometry.voxel_to_lps(_slices(AXIAL, _descending(3)), single_slice_mm=1.0)
    left_handed = geometry.voxel_to_lps(_slices(AXIAL, list(reversed(_descending(3)))), single_slice_mm=1.0)
    with pytest.raises(geometry.MirroringTransformError, match="not a proper rotation"):
        geometry.first_voxel_alignment(fixed, left_handed)


def test_a_mirroring_matrix_is_refused_as_mirroring() -> None:
    """Contract: a negative determinant is reported as mirroring."""
    with pytest.raises(geometry.MirroringTransformError, match="rather than mirror"):
        geometry.proper_rotation(np.diag([1.0, 1.0, -1.0]), "test")


@pytest.mark.parametrize(
    "matrix",
    [np.diag([1.0, 1.0, 1.01]), np.array([[1.0, 0.01, 0.0], [0.0, 1.0, 0.0], [0.0, 0.0, 1.0]])],
    ids=["scale", "shear"],
)
def test_a_non_rigid_matrix_is_refused_without_calling_it_mirroring(matrix) -> None:
    """Contract: a matrix with a positive determinant that is not orthonormal is refused, and the message says it would
    distort a structure, not mirror it (Connor, PR #171): the message is what a user acts on."""
    with pytest.raises(geometry.NonRigidTransformError, match="rather than distort") as refused:
        geometry.proper_rotation(matrix, "test")
    assert not isinstance(refused.value, geometry.MirroringTransformError)
    assert "mirror" not in str(refused.value)


def test_the_controls_rotate_about_the_pivot_and_translate_along_the_axes() -> None:
    """Contract: U fixes the pivot under a pure rotation, and a translation moves along the given axes."""
    axes, pivot = np.diag([1.0, 1.0, -1.0]), np.array((5.0, -7.0, 11.0))
    rotated = geometry.control_transform((0, 0, 0), (3, -2, 4), axes, pivot)
    assert np.allclose(rotated @ np.append(pivot, 1), np.append(pivot, 1))
    moved = geometry.control_transform((1.0, 2.0, 3.0), (0, 0, 0), axes, pivot)
    assert np.allclose(moved[:3, 3], (1.0, 2.0, -3.0)) and np.allclose(moved[:3, :3], np.eye(3))


@pytest.mark.parametrize("axis", [0, 1, 2])
def test_each_rotation_control_turns_as_vtk_did(axis) -> None:
    """Contract: control_rotation matches vtkTransform.RotateX/Y/Z(-angle), the display before #163."""
    import vtk

    angles = [0.0, 0.0, 0.0]
    angles[axis] = 7.0
    t = vtk.vtkTransform()
    (t.RotateX, t.RotateY, t.RotateZ)[axis](-7.0)
    m = t.GetMatrix()
    expected = np.array([[m.GetElement(r, c) for c in range(3)] for r in range(3)])
    assert np.allclose(geometry.control_rotation(*angles), expected)


@pytest.mark.parametrize(("stored", "expected"), [("1", True), ("0", False)])
def test_a_saved_session_records_the_setting(stored, expected) -> None:
    ds = Dataset()
    geometry.write_true_relation(ds, expected)
    assert ds[geometry.TRUE_RELATION_TAG].value == stored
    assert geometry.saved_true_relation(ds) is expected


def test_a_session_saved_before_the_setting_reads_as_off() -> None:
    assert geometry.saved_true_relation(Dataset()) is False


def test_an_invalid_saved_setting_is_refused() -> None:
    ds = Dataset()
    ds.add_new(geometry.TRUE_RELATION_TAG, "LT", "yes")
    with pytest.raises(geometry.SavedTrueRelationError):
        geometry.saved_true_relation(ds)


def test_the_loader_passes_the_saved_setting_on() -> None:
    """Contract: ManualFusionLoader's transform data carries the session's setting (off without the tag)."""
    from src.View.ImageFusion.ManualFusionLoader import ManualFusionLoader

    ds = Dataset()
    matrix = Dataset()
    matrix.FrameOfReferenceTransformationMatrix = [float(v) for v in np.eye(4).flatten()]
    registration = Dataset()
    registration.MatrixRegistrationSequence = [matrix]
    ds.RegistrationSequence = [registration]
    assert ManualFusionLoader._extracted_from__load_with_vtk_62(None, ds, np, "f")["true_relation"] is False
    geometry.write_true_relation(ds, True)
    assert ManualFusionLoader._extracted_from__load_with_vtk_62(None, ds, np, "f")["true_relation"] is True


@pytest.mark.parametrize(
    ("settings", "expected"), [({}, True), ({"manual_true_relation": True}, True), ({"manual_true_relation": False}, False)]
)
def test_the_setting_reads_from_image_fusion_json(tmp_path, settings, expected) -> None:
    """Contract: no key means on; true and false are read as stored."""
    path = tmp_path / "imageFusion.json"
    path.write_text(json.dumps({"reg_method": "rigid", **settings}))
    assert read_manual_true_relation(path) is expected


def test_no_settings_file_means_on(tmp_path) -> None:
    assert read_manual_true_relation(tmp_path / "absent.json") is True


@pytest.mark.parametrize("value", ["false", 0, 1, None])
def test_a_setting_that_is_not_a_boolean_is_refused(value) -> None:
    """Contract: "false" (a string) or 0 is not guessed at; manual fusion refuses to load until it is fixed."""
    with pytest.raises(ManualTrueRelationSettingError):
        stored_manual_true_relation({"manual_true_relation": value})
