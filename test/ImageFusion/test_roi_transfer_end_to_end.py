"""ROI transfer end to end, with a known answer, and screenshots of the result.

The fixed patient is test/testdata: the test CT and its RTSTRUCT. The moving patient is a copy of the same CT,
written with every slice moved by a known LPS translation (16 columns, 8 rows and 2 slices) as a new series and
frame of reference, with its RTSTRUCT moved by the same amount. The pixels are real and only the geometry changes,
so the right answer is known exactly: the transform from fixed to moving is that translation, and every structure
transferred from moving to fixed must come back where the fixed patient's own copy of it is.

It runs the application's own code: the main window, MovingImageLoader (automatic fusion) or ManualFusionLoader
and VTKEngine (manual fusion), and the ROI Transfer window's save_clicked, then shows both copies of each structure
in the axial view. Dialogs that would block are answered. Screenshots of the original and transferred structures,
side by side, go to $ONKODICOM_E2E_SCREENSHOTS if it is set, and otherwise to the test's temporary directory.

What a transferred structure is compared with: the original rasterised on the same grid the same way. The shift is a
whole number of voxels and the mask is saved as it is (ROIContours), so the two must agree voxel for voxel, holes
included (to a pixel at the edge where the moving grid is mirrored). Before #157 and #160 they were a pixel apart in row and column, with a Dice as low as 0.84.
"""

import os
import shutil
import threading
from pathlib import Path
from unittest.mock import MagicMock, patch

import numpy as np
import pydicom
import pytest
import SimpleITK as sitk
from pydicom.uid import generate_uid
from scipy import ndimage

PIXEL_MM, SLICE_MM = 1.26953125, 4.0
SHIFT_VOXELS = (16, 8, 2)  # columns, rows, slices
SHIFT_LPS = (SHIFT_VOXELS[0] * PIXEL_MM, SHIFT_VOXELS[1] * PIXEL_MM, SHIFT_VOXELS[2] * SLICE_MM)
STRUCTURES = ("SPINALCORD", "HEART", "LUNG_L")
SCREENSHOT_SLICES = (30, 53, 61, 69)
EXACT = (1.0, 0.0)  # Dice at least, Hausdorff distance at most (mm)
WITHIN_A_PIXEL = (0.999, 1.01 * PIXEL_MM)
TESTDATA = Path.cwd().joinpath("test", "testdata", "DICOM-RT-02")

# A dependency of the contour save uses numpy.matrix and warns on every call; pytest would keep each warning.
pytestmark = [
    pytest.mark.gui_e2e,
    pytest.mark.filterwarnings("ignore:the matrix subclass is not the recommended way:PendingDeprecationWarning"),
]


def _write_shifted_copy(source: Path, out: Path, shift) -> None:
    """The CT series and RTSTRUCT in source, moved by shift (LPS mm), as a new series and frame of reference."""
    out.mkdir(parents=True)
    series_uid, frame_uid, sop_map, rtss_path = generate_uid(), generate_uid(), {}, None
    for path in sorted(source.glob("*.dcm")):
        ds = pydicom.dcmread(path)
        if ds.Modality == "RTSTRUCT":
            rtss_path = path
            continue
        if ds.Modality != "CT":
            continue
        sop_map[ds.SOPInstanceUID] = ds.SOPInstanceUID = ds.file_meta.MediaStorageSOPInstanceUID = generate_uid()
        ds.SeriesInstanceUID, ds.FrameOfReferenceUID = series_uid, frame_uid
        ds.ImagePositionPatient = [float(v) + d for v, d in zip(ds.ImagePositionPatient, shift)]
        if "SliceLocation" in ds:
            ds.SliceLocation = float(ds.SliceLocation) + shift[2]
        ds.save_as(out / path.name)
    rs = pydicom.dcmread(rtss_path)
    rs.SOPInstanceUID = rs.file_meta.MediaStorageSOPInstanceUID = generate_uid()
    rs.SeriesInstanceUID = generate_uid()
    for roi in rs.StructureSetROISequence:
        roi.ReferencedFrameOfReferenceUID = frame_uid
    for roi_contour in rs.ROIContourSequence:
        for contour in roi_contour.get("ContourSequence", []):
            contour.ContourData = [float(v) for v in (np.reshape(contour.ContourData, (-1, 3)) + shift).flatten()]
            for image in contour.get("ContourImageSequence", []):
                image.ReferencedSOPInstanceUID = sop_map[image.ReferencedSOPInstanceUID]
    rs.save_as(out / rtss_path.name)


@pytest.fixture
def fused(request, tmp_path, qapp_auto):
    """The fixed patient open in the main window, and the shifted copy loaded for fusion as request.param says."""
    from main_window_release import release_main_window

    from src.Controller.GUIController import MainWindow
    from src.Model import ImageLoading
    from src.Model.MovingDictContainer import MovingDictContainer
    from src.Model.PatientDictContainer import PatientDictContainer

    if not TESTDATA.is_dir():
        pytest.skip(f"test data absent: {TESTDATA}")
    fixed_dir, moving_dir = tmp_path / "fixed" / TESTDATA.name, tmp_path / "moving" / f"{TESTDATA.name}-shifted"
    shutil.copytree(TESTDATA, fixed_dir, ignore=shutil.ignore_patterns("RTDOSE*", "RTPLAN*", "CSV", "nrrd", "transform*"))
    if request.param == "manual_reversed_rows":
        # The same patient position, each row stored right to left (#163): no shift, so the true relation is the answer
        from test_manual_fusion_geometry_end_to_end import _write_variant

        _write_variant(fixed_dir, moving_dir, "reversed_rows", shift=(0.0, 0.0, 0.0))
    else:
        _write_shifted_copy(fixed_dir, moving_dir, SHIFT_LPS)

    data, names = ImageLoading.get_datasets([str(p) for p in fixed_dir.glob("*.dcm")])
    patient = PatientDictContainer()
    patient.clear()
    MovingDictContainer().clear()
    patient.set_initial_values(str(fixed_dir), data, names)
    rtss = pydicom.dcmread(names["rtss"])
    patient.set("existing_rtss_files", [names["rtss"]])
    patient.set("dataset_rtss", rtss)
    patient.set("rois", ImageLoading.get_roi_info(rtss))
    raw, points = ImageLoading.get_raw_contour_data(rtss)
    patient.set("raw_contour", raw)
    patient.set("num_points", points)
    patient.set("pixluts", ImageLoading.get_pixluts(data))
    main = MainWindow()
    main.resize(1400, 900)
    main.show()

    moving_files = [str(p) for p in moving_dir.glob("*.dcm")]
    engine = None
    if request.param == "auto":
        from src.View.ImageFusion.MovingImageLoader import MovingImageLoader

        assert MovingImageLoader(moving_files, None, main).load(threading.Event(), MagicMock())
        main.update_image_fusion_ui()
    else:
        from src.View.ImageFusion.ManualFusionLoader import ManualFusionLoader

        loader, results = ManualFusionLoader(moving_files, None, "e2e", "e2e"), []
        loader.signal_loaded.connect(results.append)
        loader.load(threading.Event(), lambda *_: None)
        engine = results[0][1]["vtk_engine"]
    yield main, patient, engine, request.param
    release_main_window(main)


def _transfer(names: tuple[str, ...], suffix: str):
    """Run the ROI Transfer window's own transfer, moving to fixed, naming each copy name + suffix."""
    from src.Controller.ROIOptionsController import ROITransferOptionUI

    window = ROITransferOptionUI()
    window.moving_to_fixed_rois = {name: name + suffix for name in names}
    with patch("src.View.ImageFusion.UITransferROIWindow.QMessageBox"):
        assert window.save_clicked(threading.Event(), MagicMock()) is True
    window.close()


def _masks(patient, names: list[str]) -> dict[str, sitk.Image]:
    from src.Model.ROITransfer import transform_point_set_from_dicom_struct
    from src.View.util.PatientDictContainerHelper import read_dicom_image_to_sitk

    masks, found = transform_point_set_from_dicom_struct(
        read_dicom_image_to_sitk(patient.filepaths), patient.get("dataset_rtss"), names
    )
    assert sorted(found) == sorted(names)  # in RTSTRUCT order, not the order asked for
    return dict(zip(found, masks))


def _slices(patient, name: str) -> set[int]:
    rtss = patient.get("dataset_rtss")
    by_uid = {ds.SOPInstanceUID: k for k, ds in patient.dataset.items() if isinstance(k, int)}
    index = [roi.ROIName for roi in rtss.StructureSetROISequence].index(name)
    return {by_uid[c.ContourImageSequence[0].ReferencedSOPInstanceUID] for c in rtss.ROIContourSequence[index].ContourSequence}


def _agreement(a: sitk.Image, b: sitk.Image) -> tuple[float, float]:
    x, y = sitk.GetArrayViewFromImage(a) > 0, sitk.GetArrayViewFromImage(b) > 0
    hausdorff = sitk.HausdorffDistanceImageFilter()
    hausdorff.Execute(a, b)
    return 2 * float((x & y).sum()) / float(x.sum() + y.sum()), hausdorff.GetHausdorffDistance()


def _centre_shift(a: sitk.Image, b: sitk.Image) -> np.ndarray:
    """Centre of mass of b minus that of a, in voxels (slice, row, column)."""
    return np.array(ndimage.center_of_mass(sitk.GetArrayViewFromImage(b))) - np.array(
        ndimage.center_of_mass(sitk.GetArrayViewFromImage(a))
    )


def _screenshots(main, patient, suffix: str, tag: str, out: Path) -> None:
    """For each screenshot slice: the axial view with the originals, beside it the transferred copies."""
    from PIL import Image, ImageDraw
    from src.View.mainpage.StructureTab import StructureTab

    tab, app = main.structures_tab, qapp_instance()
    with patch.object(StructureTab, "display_confirm_merge", return_value=True), patch("PySide6.QtWidgets.QMessageBox.about"):
        tab.fixed_container_structure_modified((patient.get("dataset_rtss"), {"transfer": None}))
    ids = {roi["name"]: roi_id for roi_id, roi in patient.get("rois").items()}
    view = main.dicom_single_view
    out.mkdir(parents=True, exist_ok=True)
    for k in SCREENSHOT_SLICES:
        panels = []
        for label, names in (("original", STRUCTURES), ("transferred", [n + suffix for n in STRUCTURES])):
            for roi_id in list(patient.get("selected_rois")):
                tab.structure_checked(False, roi_id)
            for name in names:
                tab.structure_checked(True, ids[name])
            view.slider.setValue(k)
            view.update_view()
            app.processEvents()
            image = view.grab().toImage()
            panel = Image.frombytes(
                "RGBA", (image.width(), image.height()), bytes(image.convertToFormat(image.Format.Format_RGBA8888).constBits())
            )
            ImageDraw.Draw(panel).text((400, 20), f"{tag}: {label.upper()}, slice {k}", fill=(255, 255, 0, 255))
            panels.append(panel)
        sheet = Image.new("RGBA", (panels[0].width * 2, panels[0].height))
        sheet.paste(panels[0], (0, 0))
        sheet.paste(panels[1], (panels[0].width, 0))
        sheet.save(out / f"roi_transfer_{tag}_slice{k}.png")
        assert (out / f"roi_transfer_{tag}_slice{k}.png").stat().st_size > 0


def qapp_instance():
    from PySide6.QtWidgets import QApplication

    return QApplication.instance()


def _screenshot_dir(tmp_path: Path) -> Path:
    return Path(os.environ["ONKODICOM_E2E_SCREENSHOTS"]) if os.environ.get("ONKODICOM_E2E_SCREENSHOTS") else tmp_path / "shots"


def _assert_back_where_it_was(patient, suffix: str, bounds=EXACT) -> dict[str, sitk.Image]:
    min_dice, max_hausdorff_mm = bounds
    masks = _masks(patient, [x for n in STRUCTURES for x in (n, n + suffix)])
    for name in STRUCTURES:
        assert _slices(patient, name + suffix) == _slices(patient, name), f"{name} came back on other slices"
        dice, hausdorff = _agreement(masks[name], masks[name + suffix])
        assert dice >= min_dice and hausdorff <= max_hausdorff_mm, f"{name}: Dice {dice:.3f}, Hausdorff {hausdorff:.2f} mm"
    return masks


@pytest.mark.parametrize("fused", ["auto"], indirect=True)
def test_automatic_fusion_transfers_each_structure_back_where_it_was(fused, tmp_path) -> None:
    """Contract: automatic fusion recovers the known shift, and transferred structures land on their originals."""
    from src.Model.MovingDictContainer import MovingDictContainer

    main, patient, _, _ = fused
    point = (0.0, -235.0, 19.0)
    assert np.allclose(MovingDictContainer().get("tfm").TransformPoint(point), np.add(point, SHIFT_LPS), atol=0.01)
    _transfer(STRUCTURES, "_T")
    _assert_back_where_it_was(patient, "_T")
    _screenshots(main, patient, "_T", "auto", _screenshot_dir(tmp_path))


@pytest.mark.parametrize("fused", ["manual"], indirect=True)
def test_manual_fusion_transfers_with_the_offset_the_overlay_shows(fused, tmp_path) -> None:
    """Contract: with no manual offset the structures come back where they were; with an offset they move with it.

    With the true-relation setting off the manual view aligns the two images' first voxels, so with no offset the
    copy is shown aligned and the transform must be the known shift. Then an offset of 10 mm along each control in turn: the transferred
    structure must move by the same number of voxels, in the same direction, as the overlay does on screen.
    """
    from skimage.registration import phase_cross_correlation

    main, patient, engine, _ = fused
    # The first voxels coincide (the setting off), so with no offset the copy's shift is undone
    engine.set_true_relation(False)
    engine.set_translation(0.0, 0.0, 0.0)
    _transfer(STRUCTURES, "_M0")
    baseline = _assert_back_where_it_was(patient, "_M0")
    _screenshots(main, patient, "_M0", "manual_no_offset", _screenshot_dir(tmp_path))

    # Which view shows each control's movement, and which of that view's (row, column) axes moves.
    controls = {
        "x": ((10.0, 0.0, 0.0), "axial", 61, 1, 2),
        "y": ((0.0, 10.0, 0.0), "axial", 61, 0, 1),
        "z": ((0.0, 0.0, 8.0), "coronal", 256, 0, 0),
    }
    for axis, (offset, orientation, index, view_axis, volume_axis) in controls.items():
        engine.set_translation(*offset)
        fixed_slice, moving_slice = engine.get_slice_numpy(orientation, index)
        on_screen = -phase_cross_correlation(fixed_slice.astype(float), moving_slice.astype(float))[0][view_axis]
        _transfer(("HEART",), f"_M{axis}")
        moved = _masks(patient, ["HEART", f"HEART_M{axis}"])
        shift = _centre_shift(moved["HEART"], moved[f"HEART_M{axis}"]) - _centre_shift(baseline["HEART"], baseline["HEART_M0"])
        assert on_screen != 0, f"the overlay did not move for a {axis} offset"
        assert abs(shift[volume_axis] - on_screen) <= 0.5, f"{axis}: overlay moved {on_screen}, structure moved {shift}"
        others = [i for i in range(3) if i != volume_axis]
        assert np.all(np.abs(shift[others]) <= 0.5), f"{axis}: structure moved on other axes too: {shift}"


@pytest.mark.parametrize("fused", ["manual_reversed_rows"], indirect=True)
def test_manual_fusion_with_the_true_relation_transfers_a_reversed_row_series_back_where_it_was(fused, tmp_path) -> None:
    """Contract: a moving series of the same patient position, stored with reversed rows, shown with the true relation
    and no offset, transfers each structure onto the fixed patient's own copy (#163).

    Before #163 this transfer was 450-1100 mm out. Agreement between the overlay and tfm shows only that they are
    consistent; this shows the transfer is right.
    """
    main, patient, engine, _ = fused
    engine.set_true_relation(True)
    engine.set_translation(0.0, 0.0, 0.0)
    engine.set_rotation_deg(0.0, 0.0, 0.0)
    _transfer(STRUCTURES, "_R")
    # A contour point half way between two pixels rounds the other way on the mirrored grid
    _assert_back_where_it_was(patient, "_R", WITHIN_A_PIXEL)
    _screenshots(main, patient, "_R", "manual_reversed_rows", _screenshot_dir(tmp_path))
