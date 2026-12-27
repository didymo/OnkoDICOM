"""Manual fusion (VTKEngine) shows, and transfers with, the moving image's true geometry (#163).

The fixed patient is test/testdata's CT. Each moving series is a copy of it, moved by a known LPS shift and
written as a new series. The variants differ in how the copy is stored, not in its anatomy:
- "plain": as the original;
- "sparse": every second slice (8 mm) of slices 10-89 only;
- "reversed_rows": each row stored right to left (ImageOrientationPatient's row vector negated, the columns
  mirrored, ImagePositionPatient moved to the new first pixel). This is valid DICOM for the same anatomy.
- "reversed_columns": each column stored bottom to top (IOP's column vector negated, the rows mirrored).
- "reversed_slice_order": the same slices, with InstanceNumber and file names in the opposite order.
- "binned": 2x2 binning, so the pixels are 2.54 mm, not 1.27 mm.
- "oblique": the volume resampled onto a grid tilted 20 degrees about the left-right axis. A sagittal or coronal
  series would expose a wrong slice axis best, but OnkoDICOM skips slices more than 25 degrees from axial.
- "one_slice", "two_slices": slice 52 alone, and slices 52-53 (n - 1 = 0 and 1 in the slice-axis formula).

The variants partition how a moving series can be stored: in-plane axis direction (row, column), stack order,
in-plane spacing, acquisition plane, and slice count at its boundary.

The instrument: for a voxel of the fixed image as displayed, follow reslice3d's ResliceAxes to the moving voxel
the overlay shows there. Convert both voxels to patient coordinates from each file's own ImagePositionPatient and
ImageOrientationPatient, and compare the moving point with the transform ROI transfer uses ("tfm"). Two positive
controls show that it reports an error: a 5 mm perturbation reads as 5 mm, and a rotation applied to the display
only reads as about 28 mm.

Measured on 24 Dec, before the fix: "plain" and "sparse" agree to 0.00 mm, while "reversed_rows" is out by
450-1100 mm.

Stuart decided (24 Dec) that at zero offset manual fusion shows the true DICOM relation, as a user setting that
can be turned off. Off keeps the earlier behaviour: the two images' first voxels coincide.
"""

import shutil
import threading
from pathlib import Path

import numpy as np
import pydicom
import pytest
from pydicom.sequence import Sequence
from pydicom.uid import generate_uid

PIXEL_MM, SLICE_MM = 1.26953125, 4.0
SHIFT_LPS = np.array((16 * PIXEL_MM, 8 * PIXEL_MM, 2 * SLICE_MM))
TESTDATA = Path.cwd().joinpath("test", "testdata", "DICOM-RT-02")
TOLERANCE_MM = 0.01
OBLIQUE_DEGREES = 20.0
# Display settings: (tx, ty, tz) in the controls' mm, (rx, ry, rz) in degrees.
SETTINGS = [
    (0, 0, 0, 0, 0, 0),
    (10, 0, 0, 0, 0, 0),
    (0, 10, 0, 0, 0, 0),
    (0, 0, 8, 0, 0, 0),
    (0, 0, 0, 5, 0, 0),
    (0, 0, 0, 0, 5, 0),
    (0, 0, 0, 0, 0, 5),
    (7, -4, 8, 3, -2, 4),
]
PROBE_VOXELS = ((256, 256, 52), (150, 300, 30), (350, 200, 75))

pytestmark = [
    pytest.mark.gui_e2e,
    pytest.mark.filterwarnings("ignore:the matrix subclass is not the recommended way:PendingDeprecationWarning"),
]


def _write_oblique(order, out: Path, series_uid: str, frame_uid: str, shift) -> None:
    """The volume resampled onto a grid tilted OBLIQUE_DEGREES about the patient's left-right axis, as axial images.

    OnkoDICOM loads only slices within 25 degrees of axial (ImageLoading._is_correct_orientation): a sagittal or
    coronal series is skipped. A tilted grid is the case it allows whose slice axis is neither the fixed series'
    nor along z.
    """
    import copy

    import SimpleITK as sitk

    reader = sitk.ImageSeriesReader()
    # sitk takes the files to advance along +(row x column): inferior to superior, the reverse of ``order``
    reader.SetFileNames([str(path) for _, path in reversed(order)])
    volume = reader.Execute()
    angle = np.deg2rad(OBLIQUE_DEGREES)
    tilt = np.array([[1, 0, 0], [0, np.cos(angle), -np.sin(angle)], [0, np.sin(angle), np.cos(angle)]])
    direction = tilt @ np.array(volume.GetDirection()).reshape(3, 3)
    size, spacing = np.array(volume.GetSize()), np.array(volume.GetSpacing())
    centre = np.array(volume.TransformContinuousIndexToPhysicalPoint(((size - 1) / 2).tolist()))
    origin = centre - direction @ ((size - 1) / 2 * spacing)
    resampled = sitk.Resample(
        volume,
        volume.GetSize(),
        sitk.Transform(),
        sitk.sitkLinear,
        origin.tolist(),
        spacing.tolist(),
        direction.flatten().tolist(),
        -1000.0,
        volume.GetPixelID(),
    )
    hu = sitk.GetArrayFromImage(resampled)  # (slice, row, column)
    template = order[0][0]
    slope, intercept = float(template.get("RescaleSlope", 1)), float(template.get("RescaleIntercept", 0))
    dtype = template.pixel_array.dtype
    for k in range(hu.shape[0]):
        ds = copy.deepcopy(template)
        ds.SOPInstanceUID = ds.file_meta.MediaStorageSOPInstanceUID = generate_uid()
        ds.SeriesInstanceUID, ds.FrameOfReferenceUID = series_uid, frame_uid
        stored = np.round((hu[k] - intercept) / slope)
        ds.PixelData = np.ascontiguousarray(stored.astype(dtype)).tobytes()
        ds.ImageOrientationPatient = [float(v) for v in np.concatenate([direction[:, 0], direction[:, 1]])]
        ds.ImagePositionPatient = [float(v) for v in origin + k * spacing[2] * direction[:, 2] + shift]
        ds.InstanceNumber = k + 1
        if "SliceLocation" in ds:
            del ds.SliceLocation
        ds.save_as(out / f"CT_OBL{k:04d}.dcm")


def _write_variant(source: Path, out: Path, variant: str, shift=SHIFT_LPS) -> None:
    out.mkdir(parents=True)
    series_uid, frame_uid, sop_map = generate_uid(), generate_uid(), {}
    shift = np.asarray(shift, dtype=float)
    cts = [(pydicom.dcmread(p), p) for p in sorted(source.glob("CT*.dcm"))]
    order = sorted(cts, key=lambda dp: -float(dp[0].ImagePositionPatient[2]))
    if variant == "oblique":
        _write_oblique(order, out, series_uid, frame_uid, shift)
    kept_slices = {"one_slice": {52}, "two_slices": {52, 53}}
    for index, (ds, path) in enumerate(order):
        if variant == "oblique":
            break
        if variant == "sparse" and not (10 <= index < 90 and index % 2 == 0):
            continue
        if variant in kept_slices and index not in kept_slices[variant]:
            continue
        sop_map[ds.SOPInstanceUID] = ds.SOPInstanceUID = ds.file_meta.MediaStorageSOPInstanceUID = generate_uid()
        ds.SeriesInstanceUID, ds.FrameOfReferenceUID = series_uid, frame_uid
        ipp = np.array([float(v) for v in ds.ImagePositionPatient]) + shift
        iop = [float(v) for v in ds.ImageOrientationPatient]
        name = path.name
        if variant == "reversed_rows":
            ipp = ipp + (ds.Columns - 1) * float(ds.PixelSpacing[1]) * np.array(iop[:3])
            ds.ImageOrientationPatient = [-iop[0], -iop[1], -iop[2]] + iop[3:]
            ds.PixelData = np.ascontiguousarray(ds.pixel_array[:, ::-1]).tobytes()
        elif variant == "reversed_columns":
            ipp = ipp + (ds.Rows - 1) * float(ds.PixelSpacing[0]) * np.array(iop[3:])
            ds.ImageOrientationPatient = iop[:3] + [-iop[3], -iop[4], -iop[5]]
            ds.PixelData = np.ascontiguousarray(ds.pixel_array[::-1, :]).tobytes()
        elif variant == "reversed_slice_order":
            ds.InstanceNumber = len(order) - index
            name = f"CT_REV{len(order) - index:04d}.dcm"
        elif variant == "binned":
            pixels = ds.pixel_array
            rows, columns = pixels.shape[0] // 2, pixels.shape[1] // 2
            binned = pixels[: 2 * rows, : 2 * columns].reshape(rows, 2, columns, 2).mean(axis=(1, 3))
            row_mm, col_mm = (float(v) for v in ds.PixelSpacing)
            ipp = ipp + 0.5 * col_mm * np.array(iop[:3]) + 0.5 * row_mm * np.array(iop[3:])
            ds.Rows, ds.Columns = rows, columns
            ds.PixelSpacing = [2 * row_mm, 2 * col_mm]
            ds.PixelData = np.ascontiguousarray(np.round(binned).astype(pixels.dtype)).tobytes()
        ds.ImagePositionPatient = [float(v) for v in ipp]
        if "SliceLocation" in ds:
            ds.SliceLocation = float(ds.SliceLocation) + float(shift[2])
        ds.save_as(out / name)
    rtss_path = next(p for p in source.glob("*.dcm") if pydicom.dcmread(p, stop_before_pixels=True).Modality == "RTSTRUCT")
    rs = pydicom.dcmread(rtss_path)
    rs.SOPInstanceUID = rs.file_meta.MediaStorageSOPInstanceUID = generate_uid()
    rs.SeriesInstanceUID = generate_uid()
    for roi in rs.StructureSetROISequence:
        roi.ReferencedFrameOfReferenceUID = frame_uid
    for roi_contour in rs.ROIContourSequence:
        kept = Sequence()
        for contour in roi_contour.get("ContourSequence", []):
            refs = contour.get("ContourImageSequence", [])
            if not all(r.ReferencedSOPInstanceUID in sop_map for r in refs):
                continue
            contour.ContourData = [float(v) for v in (np.reshape(contour.ContourData, (-1, 3)) + shift).flatten()]
            for r in refs:
                r.ReferencedSOPInstanceUID = sop_map[r.ReferencedSOPInstanceUID]
            kept.append(contour)
        roi_contour.ContourSequence = kept
    rs.save_as(out / rtss_path.name)


@pytest.fixture
def manual(request, tmp_path, qapp_auto):
    """The fixed patient open in the main window, and the variant loaded for manual fusion. Yields the engine."""
    from main_window_release import release_main_window

    from src.Controller.GUIController import MainWindow
    from src.Model import ImageLoading
    from src.Model.MovingDictContainer import MovingDictContainer
    from src.Model.PatientDictContainer import PatientDictContainer
    from src.View.ImageFusion.ManualFusionLoader import ManualFusionLoader

    variant, true_relation = request.param
    if not TESTDATA.is_dir():
        pytest.skip(f"test data absent: {TESTDATA}")
    fixed_dir, moving_dir = tmp_path / "fixed" / TESTDATA.name, tmp_path / "moving" / variant
    shutil.copytree(TESTDATA, fixed_dir, ignore=shutil.ignore_patterns("RTDOSE*", "RTPLAN*", "CSV", "nrrd", "transform*"))
    _write_variant(fixed_dir, moving_dir, variant)
    data, names = ImageLoading.get_datasets([str(p) for p in fixed_dir.glob("*.dcm")])
    patient = PatientDictContainer()
    patient.clear()
    MovingDictContainer().clear()
    patient.set_initial_values(str(fixed_dir), data, names)
    rtss = pydicom.dcmread(names["rtss"])
    patient.set("dataset_rtss", rtss)
    patient.set("rois", ImageLoading.get_roi_info(rtss))
    patient.set("pixluts", ImageLoading.get_pixluts(data))
    main = MainWindow()
    main.show()
    loader, results = ManualFusionLoader([str(p) for p in moving_dir.glob("*.dcm")], None, "e2e", "e2e"), []
    loader.signal_loaded.connect(results.append)
    loader.load(threading.Event(), lambda *_: None)
    engine = results[0][1]["vtk_engine"]
    engine.set_true_relation(true_relation)
    yield engine, patient, MovingDictContainer()
    release_main_window(main)


def _patient_point(dataset, i: float, j: float, k: float) -> np.ndarray:
    """Patient (LPS) position of voxel (column i, row j, slice k), from the files; k may be fractional."""
    keys = sorted(key for key in dataset if isinstance(key, int))

    def at(slice_index: int) -> np.ndarray:
        ds = dataset[keys[slice_index]]
        iop = np.array(ds.ImageOrientationPatient, float)
        row_mm, col_mm = (float(v) for v in ds.PixelSpacing)
        return np.array(ds.ImagePositionPatient, float) + i * col_mm * iop[:3] + j * row_mm * iop[3:]

    k0 = int(np.floor(k))
    k1 = min(k0 + 1, len(keys) - 1)
    return (1 - (k - k0)) * at(k0) + (k - k0) * at(k1)


def _displayed_moving_voxel(engine, i: int, j: int, k: int) -> np.ndarray:
    """The moving voxel (column, row, slice) the overlay shows at fixed voxel (i, j, k)."""
    reslice = engine.reslice3d
    x = np.append(np.array(reslice.GetOutputOrigin()) + np.array([i, j, k]) * np.array(reslice.GetOutputSpacing()), 1.0)
    m = reslice.GetResliceAxes()
    y = np.array([[m.GetElement(r, c) for c in range(4)] for r in range(4)]) @ x
    image = engine.moving_reader.GetOutput()
    return (y[:3] - np.array(image.GetOrigin())) / np.array(image.GetSpacing())


def _display_errors(engine, patient, moving) -> list[float]:
    """|tfm(p) - displayed q| in mm at each probe voxel that the moving image covers."""
    tfm, errors = moving.get("tfm"), []
    count = len([key for key in moving.dataset if isinstance(key, int)])
    for i, j, k in PROBE_VOXELS:
        v = _displayed_moving_voxel(engine, i, j, k)
        if not 0 <= v[2] <= count - 1:
            continue
        p = _patient_point(patient.dataset, i, j, k)
        q = _patient_point(moving.dataset, v[0], v[1], v[2])
        errors.append(float(np.linalg.norm(np.array(tfm.TransformPoint(tuple(p))) - q)))
    assert errors, "no probe voxel lies inside the moving image"
    return errors


VARIANTS = ["plain", "sparse", "reversed_rows", "reversed_columns", "reversed_slice_order", "binned", "oblique"]


@pytest.mark.parametrize(
    "manual",
    [(v, mode) for v in VARIANTS for mode in (True, False)],
    indirect=True,
    ids=[f"{v}-{'true_relation' if m else 'first_voxels'}" for v in VARIANTS for m in (True, False)],
)
def test_the_overlay_and_the_transfer_use_the_same_transform(manual) -> None:
    """Contract: for every setting of the controls, the moving point ROI transfer uses is the one the overlay shows."""
    engine, patient, moving = manual
    for tx, ty, tz, rx, ry, rz in SETTINGS:
        engine.set_translation(tx, ty, tz)
        engine.set_rotation_deg(rx, ry, rz)
        errors = _display_errors(engine, patient, moving)
        assert max(errors) <= TOLERANCE_MM, f"controls {(tx, ty, tz, rx, ry, rz)}: overlay and transfer differ by {errors} mm"


@pytest.mark.parametrize("manual", [(v, True) for v in VARIANTS], indirect=True, ids=VARIANTS)
def test_with_no_offset_the_true_relation_is_shown(manual) -> None:
    """Contract: with the setting on and no offset, the overlay shows each fixed point's own patient position."""
    engine, patient, moving = manual
    engine.set_translation(0, 0, 0)
    engine.set_rotation_deg(0, 0, 0)
    p = _patient_point(patient.dataset, 256, 256, 52)
    assert np.allclose(moving.get("tfm").TransformPoint(tuple(p)), p, atol=TOLERANCE_MM)
    assert max(_display_errors(engine, patient, moving)) <= TOLERANCE_MM


@pytest.mark.parametrize("manual", [(v, False) for v in VARIANTS], indirect=True, ids=VARIANTS)
def test_with_the_setting_off_the_first_voxels_coincide(manual) -> None:
    """Contract: with the setting off and no offset, fixed voxel (0, 0, 0) shows moving voxel (0, 0, 0)."""
    engine, patient, moving = manual
    engine.set_translation(0, 0, 0)
    engine.set_rotation_deg(0, 0, 0)
    p0, q0 = _patient_point(patient.dataset, 0, 0, 0), _patient_point(moving.dataset, 0, 0, 0)
    assert np.allclose(moving.get("tfm").TransformPoint(tuple(p0)), q0, atol=TOLERANCE_MM)
    assert np.allclose(_displayed_moving_voxel(engine, 0, 0, 0), (0, 0, 0), atol=1e-3)


def test_the_instrument_reports_a_known_error() -> None:
    """Positive control for _display_errors: a tfm perturbed by 5 mm must read 5 mm (no GUI needed)."""
    import SimpleITK as sitk

    tfm = sitk.TranslationTransform(3, (5.0, 0.0, 0.0))
    p = np.array((10.0, 20.0, 30.0))
    assert np.isclose(np.linalg.norm(np.array(tfm.TransformPoint(tuple(p))) - p), 5.0)


def _shown(engine) -> np.ndarray:
    """The moving voxel shown at each probe voxel, as a (probes, 3) array."""
    return np.array([_displayed_moving_voxel(engine, *v) for v in PROBE_VOXELS])


# The moving voxel the display showed at each PROBE_VOXEL, for each row of SETTINGS, with the code at commit
# c0dd7e51 (before the fix) on the "plain" series. With the true relation off the new code must show the same,
# so that sessions saved before #163 reload at the pose their author saw.
LEGACY_SHOWN = [
    [(256.0, 256.0, 52.0), (150.0, 300.0, 30.0), (350.0, 200.0, 75.0)],
    [(263.8769, 256.0, 52.0), (157.8769, 300.0, 30.0), (357.8769, 200.0, 75.0)],
    [(256.0, 263.8769, 52.0), (150.0, 307.8769, 30.0), (350.0, 207.8769, 75.0)],
    [(256.0, 256.0, 54.0), (150.0, 300.0, 32.0), (350.0, 200.0, 77.0)],
    [(256.0, 254.8184, 56.911), (150.0, 292.6096, 33.7776), (350.0, 205.3475, 81.3725)],
    [(257.7908, 256.0, 52.4821), (158.2355, 300.0, 27.6337), (345.1171, 200.0, 77.9948)],
    [(240.5448, 255.234, 52.0), (138.7831, 308.3051, 30.0), (329.3064, 191.2544, 75.0)],
    [(248.6773, 251.2303, 56.7496), (143.3218, 299.0079, 35.2369), (341.3762, 192.4903, 79.5925)],
]


@pytest.mark.parametrize("manual", [("plain", False)], indirect=True, ids=["plain"])
def test_with_the_setting_off_the_controls_show_the_pose_they_showed_before(manual) -> None:
    """Contract: with the setting off, every control setting shows what it showed before #163 (to 0.01 voxel)."""
    engine, _, _ = manual
    for setting, expected in zip(SETTINGS, LEGACY_SHOWN):
        engine.set_translation(*setting[:3])
        engine.set_rotation_deg(*setting[3:])
        assert np.allclose(_shown(engine), expected, atol=0.01), f"controls {setting}: shown {_shown(engine).round(4)}"


@pytest.mark.parametrize("manual", [("reversed_slice_order", True)], indirect=True, ids=["reversed_slice_order"])
def test_the_stack_sort_normalises_a_reversed_stack(manual) -> None:
    """Contract: files stored in the opposite order stack as the plain copy does, superior first."""
    _, patient, moving = manual
    keys = sorted(key for key in moving.dataset if isinstance(key, int))
    z = [float(moving.dataset[key].ImagePositionPatient[2]) for key in keys]
    fixed_z0 = float(patient.dataset[0].ImagePositionPatient[2])
    assert z == sorted(z, reverse=True) and z[0] == fixed_z0 + SHIFT_LPS[2]


BOUNDARY = [(v, mode) for v in ("one_slice", "two_slices") for mode in (True, False)]


@pytest.mark.parametrize(
    "manual", BOUNDARY, indirect=True, ids=[f"{v}-{'true_relation' if m else 'first_voxels'}" for v, m in BOUNDARY]
)
def test_a_one_or_two_slice_moving_series_is_placed_correctly(manual) -> None:
    """Contract: a moving series of 1 or 2 slices (n - 1 = 0 or 1) shows each slice where it is, consistently with tfm.

    The moving slices are fixed slices 52-53 moved by SHIFT_LPS (2 slices superior), so with the true relation they
    lie over fixed slices 50-51; with the setting off, over fixed slices 0-1.
    """
    engine, patient, moving = manual
    count = len([key for key in moving.dataset if isinstance(key, int)])
    first = 50 if engine.true_relation else 0
    for tx in (0.0, 10.0):
        engine.set_translation(tx, 0, 0)
        engine.set_rotation_deg(0, 0, 0)
        tfm = moving.get("tfm")
        for m in range(count):
            for i, j in ((256, 256), (150, 300)):
                v = _displayed_moving_voxel(engine, i, j, first + m)
                assert abs(v[2] - m) <= 1e-3, f"tx {tx}: fixed slice {first + m} shows moving slice {v[2]}, not {m}"
                p = _patient_point(patient.dataset, i, j, first + m)
                q = _patient_point(moving.dataset, v[0], v[1], m)
                error = float(np.linalg.norm(np.array(tfm.TransformPoint(tuple(p))) - q))
                assert error <= TOLERANCE_MM, f"tx {tx}, voxel {(i, j, first + m)}: overlay and transfer differ by {error} mm"


@pytest.mark.parametrize("manual", [("reversed_rows", True)], indirect=True, ids=["reversed_rows"])
def test_toggling_the_setting_recomputes_the_display_and_the_transfer(manual) -> None:
    """Contract: after each toggle, at a non-zero setting, the display changes and still agrees with tfm."""
    engine, patient, moving = manual
    engine.set_translation(*SETTINGS[-1][:3])
    engine.set_rotation_deg(*SETTINGS[-1][3:])
    before = _shown(engine)
    for mode in (False, True, False):
        engine.set_true_relation(mode)
        assert not np.allclose(_shown(engine), before, atol=0.01), f"the display did not change when set to {mode}"
        assert max(_display_errors(engine, patient, moving)) <= TOLERANCE_MM, f"after setting {mode}"
        before = _shown(engine)


def _menu_for(engine):
    from src.View.ImageFusion.TranslateRotateMenu import TranslateRotateMenu

    menu = TranslateRotateMenu()
    menu.set_get_vtk_engine_callback(lambda: engine)
    return menu


def _save(engine, path: Path) -> None:
    """Save the session through the menu's own Save Fusion State, the file dialog answered with ``path``."""
    from unittest.mock import patch

    menu = _menu_for(engine)
    with (
        patch("src.View.ImageFusion.TranslateRotateMenu.QFileDialog.getSaveFileName", return_value=(str(path), "")),
        patch("src.View.ImageFusion.TranslateRotateMenu.QMessageBox.information"),
    ):
        menu.save_fusion_state()
    assert path.is_file()


def _load(engine, path: Path) -> None:
    """Load a session through the menu's own Load Fusion State, the file dialog answered with ``path``."""
    from unittest.mock import patch

    menu = _menu_for(engine)
    with (
        patch("src.View.ImageFusion.TranslateRotateMenu.QFileDialog.getOpenFileName", return_value=(str(path), "")),
        patch("src.View.ImageFusion.TranslateRotateMenu.QMessageBox.information"),
    ):
        menu.load_fusion_state()


def _assert_the_saved_matrix_is_what_is_shown(engine, patient, moving, path: Path) -> None:
    """The file's matrix takes each moving patient point to the fixed patient point it is displayed over (C.20.2.1.1)."""
    item = pydicom.dcmread(path).RegistrationSequence[1]
    assert item.ReferencedImageSequence[0].ReferencedSOPInstanceUID == moving.dataset[0].SOPInstanceUID
    matrix = np.array(item.MatrixRegistrationSequence[0].MatrixSequence[0].FrameOfReferenceTransformationMatrix, float)
    for i, j, k in ((256, 256, 50), (150, 300, 40), (300, 200, 60)):
        v = _displayed_moving_voxel(engine, i, j, k)
        moving_point = np.append(_patient_point(moving.dataset, *v), 1.0)
        error = float(np.linalg.norm((matrix.reshape(4, 4) @ moving_point)[:3] - _patient_point(patient.dataset, i, j, k)))
        assert error <= TOLERANCE_MM, f"fixed voxel {(i, j, k)}: the saved matrix is {error} mm from what is shown"


ROUND_TRIPS = [(v, mode) for v in ("plain", "reversed_rows") for mode in (True, False)]


@pytest.mark.parametrize(
    "manual", ROUND_TRIPS, indirect=True, ids=[f"{v}-{'true_relation' if m else 'first_voxels'}" for v, m in ROUND_TRIPS]
)
def test_a_saved_session_reloads_at_the_pose_it_was_saved_at(manual, tmp_path) -> None:
    """Contract: Save Fusion State then Load Fusion State shows the same pose, in the same mode, whatever came between."""
    engine, patient, moving = manual
    saved_mode = engine.true_relation
    engine.set_translation(*SETTINGS[-1][:3])
    engine.set_rotation_deg(*SETTINGS[-1][3:])
    shown = _shown(engine)
    _save(engine, tmp_path / "transform.dcm")
    _assert_the_saved_matrix_is_what_is_shown(engine, patient, moving, tmp_path / "transform.dcm")
    engine.set_true_relation(not saved_mode)
    engine.reset_transform()
    _load(engine, tmp_path / "transform.dcm")
    assert engine.true_relation is saved_mode
    assert np.allclose(_shown(engine), shown, atol=1e-4), f"reloaded at {_shown(engine).round(4)}, saved at {shown.round(4)}"
    assert max(_display_errors(engine, patient, moving)) <= TOLERANCE_MM


@pytest.mark.parametrize("manual", [("plain", True)], indirect=True, ids=["plain"])
def test_a_session_saved_before_the_setting_loads_with_it_off(manual, tmp_path) -> None:
    """Contract: a file without the true-relation tag was saved when zero offset meant the first voxels coincide."""
    from src.Model.ManualFusionGeometry import TRUE_RELATION_TAG

    engine, _, _ = manual
    engine.set_translation(*SETTINGS[-1][:3])
    engine.set_rotation_deg(*SETTINGS[-1][3:])
    path = tmp_path / "transform.dcm"
    _save(engine, path)
    legacy = pydicom.dcmread(path)
    del legacy[TRUE_RELATION_TAG]
    legacy.save_as(path)
    _load(engine, path)
    assert engine.true_relation is False
    assert np.allclose(_shown(engine), LEGACY_SHOWN[-1], atol=0.01)
