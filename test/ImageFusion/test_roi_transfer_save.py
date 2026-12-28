"""ROI transfer saves each transferred contour on the slice its mask is on.

End to end through the real save path, on the repository's test patient (test/testdata): a mask in the reference
image is saved by UITransferROIWindow.save_roi_to_patient_dict_container, and the saved contours must reference the
slice the mask is on and lie at that slice's position. Until this test, mask slice k was saved on slice
total - k - 1, mirrored about the middle of the volume.
"""

import os
from pathlib import Path
from types import SimpleNamespace

import numpy as np
import pytest
import SimpleITK as sitk
from platipy.imaging.registration.utils import apply_linear_transform
from pydicom import dcmread

from src.Model import ImageLoading
from src.Model.GetPatientInfo import dict_instance_uid
from src.Model.PatientDictContainer import PatientDictContainer
from src.Model.ROITransfer import transform_point_set_from_dicom_struct
from src.View.util.PatientDictContainerHelper import read_dicom_image_to_sitk

TESTDATA = Path.cwd().joinpath("test", "testdata")

# The save path calls into a dependency that uses numpy.matrix, which warns on every call: about 650,000
# PendingDeprecationWarnings for these two tests. pytest keeps every warning it records, which cost the small
# Windows runner memory it does not have. The warning is not about the code under test.
pytestmark = pytest.mark.filterwarnings("ignore:the matrix subclass is not the recommended way:PendingDeprecationWarning")


@pytest.fixture
def patient():
    """The test patient in a PatientDictContainer, set up as ROI transfer reads it. Cleared afterwards."""
    from test_model_roi import find_DICOM_files

    files = find_DICOM_files(TESTDATA)
    if not files:
        pytest.skip(f"test data absent under {TESTDATA}")
    data, names = ImageLoading.get_datasets(files)
    container = PatientDictContainer()
    container.clear()
    container.set_initial_values(os.path.dirname(os.path.commonprefix(files)), data, names)
    rtss = dcmread(names["rtss"])
    container.set("dataset_rtss", rtss)
    container.set("rois", ImageLoading.get_roi_info(rtss))
    container.set("pixluts", ImageLoading.get_pixluts(data))
    container.set("dict_uid", dict_instance_uid(data))
    yield container, read_dicom_image_to_sitk(container.filepaths)
    container.clear()


def _save(container, voxels: np.ndarray, name: str):
    """Save mask voxels (slice, row, column) as ROI name, as the transfer does; return the new ROI's contours."""
    from src.View.ImageFusion.UITransferROIWindow import UITransferROIWindow

    before = len(container.get("dataset_rtss").StructureSetROISequence)
    window = SimpleNamespace(patient_dict_container=container, moving_dict_container=None)
    UITransferROIWindow.save_roi_to_patient_dict_container(window, voxels, name, container)
    rtss = container.get("dataset_rtss")
    assert len(rtss.StructureSetROISequence) == before + 1, f"{name} was not saved"
    return rtss.ROIContourSequence[-1].ContourSequence


def _slice_of(container, sop_instance_uid: str) -> int:
    return next(k for k, ds in container.dataset.items() if isinstance(k, int) and ds.SOPInstanceUID == sop_instance_uid)


def test_a_mask_on_one_slice_is_saved_on_that_slice(patient) -> None:
    """Contract: a mask on slice k is saved as contours referencing slice k, at slice k's position.

    Checked on the second, the middle and the third-last slice: a mirrored mapping is right only in the middle.
    """
    container, image = patient
    n = image.GetSize()[2]
    for k in (2, n // 2, n - 3):
        voxels = np.array([(k, r, c) for r in range(200, 230) for c in range(240, 280)])
        contours = _save(container, voxels, f"Box{k}")
        slices = {_slice_of(container, c.ContourImageSequence[0].ReferencedSOPInstanceUID) for c in contours}
        assert slices == {k}, f"mask slice {k} saved on slices {sorted(slices)}"
        z = float(container.dataset[k].ImagePositionPatient[2])
        assert {float(c.ContourData[2]) for c in contours} == {round(z)}


def test_a_real_roi_transferred_with_no_motion_stays_on_its_slices(patient) -> None:
    """Contract: rasterise a real ROI, transfer it with the identity transform, save it: it is on the slices it was on.

    The whole model path of a transfer: transform_point_set_from_dicom_struct, apply_linear_transform onto the
    reference image, then the save.
    """
    container, image = patient
    rtss = container.get("dataset_rtss")
    names = ["_".join(roi.ROIName.split()) for roi in rtss.StructureSetROISequence]
    index = max(range(len(names)), key=lambda i: len(getattr(rtss.ROIContourSequence[i], "ContourSequence", [])))
    original = {
        _slice_of(container, c.ContourImageSequence[0].ReferencedSOPInstanceUID)
        for c in rtss.ROIContourSequence[index].ContourSequence
    }
    masks, _ = transform_point_set_from_dicom_struct(image, rtss, [names[index]])
    moved = apply_linear_transform(masks[0], image, sitk.Transform(3, sitk.sitkIdentity), is_structure=True)
    voxels = np.transpose(sitk.GetArrayViewFromImage(moved).nonzero())
    contours = _save(container, voxels, f"{names[index]}_transferred")
    saved = {_slice_of(container, c.ContourImageSequence[0].ReferencedSOPInstanceUID) for c in contours}
    assert saved == original, f"{names[index]} was on slices {sorted(original)}, saved on {sorted(saved)}"


def _reread(container, image, name: str) -> set[tuple[int, int, int]]:
    """The saved ROI's voxels (slice, row, column), read back through the transfer's own contour reader."""
    masks, names = transform_point_set_from_dicom_struct(image, container.get("dataset_rtss"), [name])
    assert names == [name]
    return {tuple(int(v) for v in voxel) for voxel in np.argwhere(sitk.GetArrayViewFromImage(masks[0]) > 0)}


def test_a_ring_with_an_island_is_saved_and_read_back_voxel_for_voxel(patient) -> None:
    """Contract: what is saved is the transferred mask itself: its holes are kept (#157) and it does not move (#160)."""
    container, image = patient
    k = image.GetSize()[2] // 2
    mask = np.zeros((image.GetSize()[1], image.GetSize()[0]), dtype=bool)
    mask[200:240, 240:300] = True
    mask[210:230, 250:270] = False
    mask[210:230, 275:290] = False
    mask[216:224, 256:264] = True
    voxels = np.array([(k, r, c) for r, c in np.argwhere(mask)])
    contours = _save(container, voxels, "Ring")
    assert {c.ContourGeometricType for c in contours} == {"CLOSED_PLANAR"}
    assert len(contours) == 2, "the ring, its two holes cut in, and the island"
    assert _reread(container, image, "Ring") == {tuple(int(v) for v in voxel) for voxel in voxels}


def _window(container, **attributes):
    from src.View.ImageFusion.UITransferROIWindow import UITransferROIWindow

    window = SimpleNamespace(patient_dict_container=container, moving_dict_container=None, transfer_problems=[], **attributes)
    for method in (
        "transfer_rois",
        "_transfer_roi",
        "_normalize_keys",
        "save_roi_to_patient_dict_container",
        "onTransferRoiFinished",
    ):
        setattr(window, method, getattr(UITransferROIWindow, method).__get__(window))
    return window


def _box_mask(image, slices, rows, cols) -> sitk.Image:
    array = np.zeros(image.GetSize()[::-1], dtype=np.uint8)
    array[slice(*slices), slice(*rows), slice(*cols)] = 1
    mask = sitk.GetImageFromArray(array)
    mask.CopyInformation(image)
    return mask


def test_each_roi_that_fails_is_named_with_why_and_the_others_are_transferred(patient) -> None:
    """Contract (#159): no failure is only logged. Absent, outside the image, too small, or an unexpected error."""
    container, image = patient
    k = image.GetSize()[2] // 2
    good = _box_mask(image, (k, k + 1), (200, 230), (240, 280))
    empty = _box_mask(image, (0, 0), (0, 0), (0, 0))
    speck = _box_mask(image, (k, k + 1), (200, 201), (240, 241))
    window = _window(container)
    rois = {name: f"{name}_T" for name in ("Good", "Absent", "Outside", "Speck", "Broken")}
    masks = ([good, empty, speck, None], ["Good", "Outside", "Speck", "Broken"])
    window.transfer_rois(rois, sitk.Transform(3, sitk.sitkIdentity), image, masks, container)
    named = [problem.split(":")[0] for problem in window.transfer_problems]
    assert named == ["Absent", "Outside", "Speck", "Broken"]
    assert "not in its own structure set" in window.transfer_problems[0]
    assert "inside the other image" in window.transfer_problems[1]
    assert "too small" in window.transfer_problems[2]
    saved = [roi.ROIName for roi in container.get("dataset_rtss").StructureSetROISequence]
    assert "Good_T" in saved and not {"Absent_T", "Outside_T", "Speck_T", "Broken_T"} & set(saved)


def test_without_a_registration_nothing_is_transferred(patient) -> None:
    """Contract: no transform is a failure, not an identity transform."""
    container, image = patient
    window = _window(container)
    before = len(container.get("dataset_rtss").StructureSetROISequence)
    window.transfer_rois(
        {"Box": "Box_T"}, None, image, ([_box_mask(image, (5, 6), (200, 230), (240, 280))], ["Box"]), container
    )
    assert "no registration" in window.transfer_problems[0]
    assert len(container.get("dataset_rtss").StructureSetROISequence) == before


def test_an_error_while_saving_is_reported(patient, monkeypatch) -> None:
    """Contract: an exception from the RTSTRUCT writer reaches the user's list (the case #159 was seen with)."""
    container, image = patient
    container.set("rois", None)
    window = _window(container)
    window.transfer_rois(
        {"Box": "Box_T"},
        sitk.Transform(3, sitk.sitkIdentity),
        image,
        ([_box_mask(image, (5, 6), (200, 230), (240, 280))], ["Box"]),
        container,
    )
    assert len(window.transfer_problems) == 1 and window.transfer_problems[0].startswith("Box: not transferred")


def test_two_rois_whose_names_differ_only_in_case_are_two_rois(patient) -> None:
    """Contract: each gets its own contours."""
    container, image = patient
    masks = [_box_mask(image, (5, 6), (200, 230), (240, 280)), _box_mask(image, (9, 10), (100, 120), (140, 160))]
    window = _window(container)
    window.transfer_rois(
        {"PTV": "A_T", "ptv": "B_T"}, sitk.Transform(3, sitk.sitkIdentity), image, (masks, ["PTV", "ptv"]), container
    )
    assert window.transfer_problems == []
    for name, mask in zip(("A_T", "B_T"), masks):
        assert _reread(container, image, name) == {
            tuple(int(v) for v in voxel) for voxel in np.argwhere(sitk.GetArrayViewFromImage(mask) > 0)
        }


def test_a_structure_cut_off_by_the_other_images_edge_is_reported(patient) -> None:
    """Contract: a PET or MR covering less than the CT loses part of a structure, and the user is told how much."""
    container, image = patient
    source = _box_mask(image, (20, 30), (200, 230), (240, 280))
    smaller = sitk.RegionOfInterest(image, (260, 512, 60), (0, 0, 0))  # columns 240-259 of 240-279, every slice
    window = _window(container)
    window.transfer_rois({"Box": "Box_T"}, sitk.Transform(3, sitk.sitkIdentity), smaller, ([source], ["Box"]), container)
    assert window.transfer_problems == ["Box: transferred, but part is missing. 50% of it lies outside the other image."]


def test_what_was_missing_at_the_source_is_reported(patient) -> None:
    container, image = patient
    window = _window(container)
    masks = ([_box_mask(image, (5, 6), (200, 230), (240, 280))], ["My_Box"])
    problems = {"My_Box": "2 of its contours lie partly or wholly outside its own image.", "Twin": "2 ROIs have this name."}
    window.transfer_rois(
        {"My Box": "Box_T", "Twin": "Twin_T"}, sitk.Transform(3, sitk.sitkIdentity), image, masks, container, problems
    )
    assert window.transfer_problems == [
        "My Box: transferred, but part is missing. 2 of its contours lie partly or wholly outside its own image.",
        "Twin: not transferred. 2 ROIs have this name.",
    ]


def test_slices_too_small_to_outline_are_reported(patient) -> None:
    """Contract: pieces that enclose no area cannot be outlined; an ROI saved without them says how much is missing,
    on a slice of their own (21) and beside a larger piece (20)."""
    container, image = patient
    voxels = np.array([(20, r, c) for r in range(200, 230) for c in range(240, 280)] + [(21, 210, 250), (20, 300, 300)])
    array = np.zeros(image.GetSize()[::-1], dtype=np.uint8)
    array[tuple(voxels.T)] = 1
    mask = sitk.GetImageFromArray(array)
    mask.CopyInformation(image)
    window = _window(container)
    window.transfer_rois({"Box": "Box_T"}, sitk.Transform(3, sitk.sitkIdentity), image, ([mask], ["Box"]), container)
    assert window.transfer_problems == [
        "Box: transferred, but part is missing. 2 voxel(s) on 2 slice(s) are in pieces too small to outline."
    ]


@pytest.mark.parametrize("problems", [[], ["HEART: not transferred. No part of it lies inside the other image."]])
def test_success_is_claimed_only_when_everything_was_transferred(problems) -> None:
    from unittest.mock import MagicMock, patch

    container = MagicMock()
    window = _window(
        container,
        transfer_roi_window_instance=None,
        progress_window=MagicMock(),
        closeWindow=MagicMock(),
        fixed_to_moving_rois={},
        moving_to_fixed_rois={"HEART": "HEART_T"},
        signal_roi_transferred_to_fixed_container=MagicMock(),
    )
    window.transfer_problems = problems
    with patch("src.View.ImageFusion.UITransferROIWindow.QMessageBox") as box:
        window.onTransferRoiFinished((True, None))
    if problems:
        assert problems[0] in box.warning.call_args.args[2]
        box.about.assert_not_called()
    else:
        assert "successfully" in box.about.call_args.args[2]
        box.warning.assert_not_called()
