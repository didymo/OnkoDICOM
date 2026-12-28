"""Image fusion loads each series where its files say it is (#140).

The data are a PET and a CT from one Philips GEMINI TF PET/CT study in the NCI Imaging Data Commons (IDC v24),
ACRIN-FLT-Breast (ACRIN 6688), CC BY 3.0. Both were acquired on one scanner and share a FrameOfReferenceUID, so the
scanner's own alignment is the reference for fusion. The PET is the FLT series test/test_model_suv2roi.py uses
(citation there); the CT is the same study's. They are not in the repository: CI downloads them into
test/pet-testdata (see the workflow), and these tests are skipped, with the reason shown, when they are absent.
Locally: ``idc download-from-selection --series-instance-uid <UID> --download-dir test/pet-testdata``.

The two series differ in the way that matters: the CT has SpacingBetweenSlices -4, the PET has none.
"""

import re
from pathlib import Path

import numpy as np
import pydicom
import pytest

from src.Model.ImageLoading import get_datasets
from src.View.util.PatientDictContainerHelper import read_dicom_image_to_sitk

PET_TESTDATA = Path.cwd().joinpath("test", "pet-testdata")
FLT_PHILIPS_PT = "1.3.6.1.4.1.14519.5.2.1.7009.2401.182946542121908784098913036318"
FLT_PHILIPS_CT = "1.3.6.1.4.1.14519.5.2.1.7009.2401.874419016376926649794615836826"
# How far a loaded slice may sit from its file's ImagePositionPatient: rounding only.
POSITION_TOLERANCE_MM = 0.01


def _series_files(uid: str) -> list[str]:
    files = sorted(str(p) for p in PET_TESTDATA.glob(f"**/*{uid}*/*.dcm"))
    if not files:
        pytest.skip(f"fusion test data absent: no series {uid} under {PET_TESTDATA} (CI downloads it from IDC)")
    return files


def _loaded_as_fusion_does(uid: str) -> tuple[object, list[str]]:
    """The image fusion gets, from the slice order OnkoDICOM's loader gives, and the files in that order."""
    _, file_names = get_datasets(_series_files(uid))
    filepaths = {k: v for k, v in file_names.items() if isinstance(k, int)}
    return read_dicom_image_to_sitk(filepaths), [filepaths[k] for k in sorted(filepaths)]


def test_the_github_workflow_downloads_the_ct_these_tests_use() -> None:
    """If the workflow's CT ever differed from this one, every test here would skip in a green job."""
    workflow = Path.cwd().joinpath(".github", "workflows", "pythonapp.yml").read_text()
    assert re.findall(r"^  CtSeriesFlt: '([0-9.]+)'$", workflow, re.MULTILINE) == [FLT_PHILIPS_CT]


def test_the_pet_and_ct_share_one_frame_of_reference() -> None:
    """The precondition that makes the scanner's alignment the reference."""
    frames = {
        pydicom.dcmread(f, stop_before_pixels=True).FrameOfReferenceUID
        for uid in (FLT_PHILIPS_PT, FLT_PHILIPS_CT)
        for f in _series_files(uid)
    }
    assert len(frames) == 1


@pytest.mark.parametrize("uid", [FLT_PHILIPS_CT, FLT_PHILIPS_PT], ids=["CT, SpacingBetweenSlices -4", "PT, none"])
def test_every_slice_is_loaded_where_its_file_says_it_is(uid: str) -> None:
    """Contract: slice k of the loaded image is at file k's ImagePositionPatient, for every k.

    A volume loaded the wrong way along the stack is right at its first slice and wrong everywhere else, so the
    test checks every slice, not the origin.
    """
    image, files = _loaded_as_fusion_does(uid)
    assert image.GetSize()[2] == len(files)
    errors = []
    for k, f in enumerate(files):
        position = np.array([float(v) for v in pydicom.dcmread(f, stop_before_pixels=True).ImagePositionPatient])
        errors.append(float(np.linalg.norm(np.array(image.TransformIndexToPhysicalPoint((0, 0, k))) - position)))
    worst = int(np.argmax(errors))
    assert errors[worst] <= POSITION_TOLERANCE_MM, (
        f"slice {worst} of {len(files)} is {errors[worst]:.1f} mm from its file's ImagePositionPatient"
    )


def test_a_stack_with_a_slice_missing_is_loaded_with_a_warning_not_refused(caplog: pytest.LogCaptureFixture) -> None:
    """Contract: a stack with a slice missing still loads, as it did before #140, and the unevenness is logged.

    Refusing it would turn away series OnkoDICOM loaded before (Stuart, 23 Dec). Placing each slice past the gap
    where its file says is #144; until then the first and last slices are where their files say, and the warning says
    how far the worst slice is from its file's position.
    """
    from src.Model.ImageLoading import read_image_series_to_sitk

    _, files = _loaded_as_fusion_does(FLT_PHILIPS_PT)
    del files[len(files) // 2]
    with caplog.at_level("WARNING", logger="src.Model.ImageLoading"):
        image = read_image_series_to_sitk(files)
    assert image.GetSize()[2] == len(files)
    for k in (0, len(files) - 1):
        position = np.array([float(v) for v in pydicom.dcmread(files[k], stop_before_pixels=True).ImagePositionPatient])
        assert np.linalg.norm(np.array(image.TransformIndexToPhysicalPoint((0, 0, k))) - position) <= POSITION_TOLERANCE_MM
    assert any("not evenly spaced" in r.getMessage() and "(#144)" in r.getMessage() for r in caplog.records)


def test_an_evenly_spaced_stack_loads_without_the_warning(caplog: pytest.LogCaptureFixture) -> None:
    """Contract: the warning is for uneven stacks only."""
    from src.Model.ImageLoading import read_image_series_to_sitk

    _, files = _loaded_as_fusion_does(FLT_PHILIPS_PT)
    with caplog.at_level("WARNING", logger="src.Model.ImageLoading"):
        read_image_series_to_sitk(files)
    assert not any("not evenly spaced" in r.getMessage() for r in caplog.records)


def test_manual_fusion_takes_a_gapped_stacks_origin_from_its_first_slice_not_zero() -> None:
    """Contract: the VTK fusion origin is the first slice's ImagePositionPatient, even for a gapped stack.

    It once came from loading the series, and any error fell back to (0, 0, 0), so a stack with a slice missing was
    fused hundreds of mm from where it is (#143).
    """
    from src.Model.VTKEngine import get_first_slice_ipp

    _, files = _loaded_as_fusion_does(FLT_PHILIPS_PT)
    del files[len(files) // 2]
    first = [float(v) for v in pydicom.dcmread(files[0], stop_before_pixels=True).ImagePositionPatient]
    origin = get_first_slice_ipp(dict(enumerate(files)))
    assert np.allclose(origin, first, atol=POSITION_TOLERANCE_MM), f"origin {origin}, first slice {first}"


def test_manual_fusion_refuses_an_unreadable_first_slice_rather_than_use_zero(tmp_path: Path) -> None:
    """Contract: no origin is made up. A first slice that is not DICOM raises."""
    from src.Model.VTKEngine import get_first_slice_ipp

    not_dicom = tmp_path / "slice.dcm"
    not_dicom.write_bytes(b"not a DICOM file")
    with pytest.raises(Exception):
        get_first_slice_ipp({0: str(not_dicom)})
