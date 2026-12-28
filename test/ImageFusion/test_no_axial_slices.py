"""A selection with no axial slice is refused with a message naming its plane (#165).

OnkoDICOM opens only axial image series. ImageLoading.get_datasets skips each slice more than about 25 degrees from
axial. When every slice was skipped, a fusion load went on with an empty series and crashed later
(MovingModel.create_moving_model, KeyError: 0), telling the user nothing. Now get_datasets raises
NoAxialSlicesError, and the fusion loaders report it through their error path. A partly axial selection still loads
its axial slices, as before.

The real series are CC-Tumor-Heterogeneity CCTH-A12 "SAG T2 TSE" and "COR T2 TSE" from the IDC selection described,
with its citation, in test_manual_fusion_real_data_end_to_end.py (see its ATTRIBUTION.md). Those tests skip,
saying so, when the data is absent (fail with ONKODICOM_IDC_FUSION_DATA_REQUIRED=1); the synthetic ones run
everywhere.
"""

import threading
from pathlib import Path
from unittest.mock import MagicMock, patch

import numpy as np
import pydicom
import pytest

from src.Model import ImageLoading
from idc_fusion_data import series_dir

TESTDATA = Path.cwd().joinpath("test", "testdata", "DICOM-RT-02")
SAG_MR = "1.3.6.1.4.1.14519.5.2.1.268517530123736082769568607014667870658"
COR_MR = "1.3.6.1.4.1.14519.5.2.1.89143107376525892491622786501005629615"
PLANES = {"sagittal": [0.0, 1.0, 0.0, 0.0, 0.0, -1.0], "coronal": [1.0, 0.0, 0.0, 0.0, 0.0, -1.0]}


def _ct_slices() -> list[Path]:
    if not TESTDATA.is_dir():
        pytest.skip(f"test data absent: {TESTDATA}")
    return sorted(TESTDATA.glob("CT*.dcm"))[:4]


def _write(out: Path, plane: str | None, paths: list[Path]) -> list[str]:
    """Copies of CT slices; with a plane, re-oriented to it (one slice per mm along its normal)."""
    out.mkdir(parents=True, exist_ok=True)
    written = []
    for n, path in enumerate(paths):
        ds = pydicom.dcmread(path)
        if plane is not None:
            iop = PLANES[plane]
            ds.ImageOrientationPatient = iop
            ds.ImagePositionPatient = [float(v) for v in np.cross(iop[:3], iop[3:]) * n]
            ds.SOPInstanceUID = ds.file_meta.MediaStorageSOPInstanceUID = pydicom.uid.generate_uid()
        name = out / f"{plane or 'axial'}_{n}.dcm"
        ds.save_as(name)
        written.append(str(name))
    return written


def _real(uid: str) -> list[str]:
    return [str(p) for p in series_dir(uid).iterdir() if p.is_file() and not p.name.startswith(".")]


@pytest.mark.parametrize("plane", ["sagittal", "coronal"])
def test_a_series_with_no_axial_slice_is_refused_naming_its_plane(tmp_path, plane) -> None:
    files = _write(tmp_path, plane, _ct_slices())
    with pytest.raises(ImageLoading.NoAxialSlicesError, match=rf"all 4 of them are {plane}\. .*only open axial"):
        ImageLoading.get_datasets(files)


@pytest.mark.parametrize(("uid", "plane", "count"), [(SAG_MR, "sagittal", 30), (COR_MR, "coronal", 42)], ids=["SAG", "COR"])
def test_a_real_sagittal_or_coronal_series_is_refused_naming_its_plane(uid, plane, count) -> None:
    with pytest.raises(ImageLoading.NoAxialSlicesError, match=rf"all {count} of them are {plane}\."):
        ImageLoading.get_datasets(_real(uid))


def test_a_mixed_selection_still_loads_its_axial_slices(tmp_path) -> None:
    """Contract: unchanged: one sagittal file among axial ones is skipped, and the axial slices load."""
    slices = _ct_slices()
    files = _write(tmp_path, None, slices[:3]) + _write(tmp_path, "sagittal", slices[3:])
    data, _ = ImageLoading.get_datasets(files)
    assert len([key for key in data if isinstance(key, int)]) == 3


@pytest.fixture
def fixed_patient():
    """The test CT as the open patient, which manual fusion fuses onto."""
    from src.Model.MovingDictContainer import MovingDictContainer
    from src.Model.PatientDictContainer import PatientDictContainer

    files = [str(p) for p in TESTDATA.glob("*.dcm") if pydicom.dcmread(p, stop_before_pixels=True).Modality == "CT"]
    data, names = ImageLoading.get_datasets(files)
    patient = PatientDictContainer()
    patient.clear()
    MovingDictContainer().clear()
    patient.set_initial_values(str(TESTDATA), data, names)
    yield patient
    patient.clear()
    MovingDictContainer().clear()


def test_manual_fusion_reports_a_series_with_no_axial_slice(tmp_path, qtbot, fixed_patient) -> None:
    """Contract: ManualFusionLoader emits the error itself on signal_error, and nothing raises (no KeyError)."""
    from src.View.ImageFusion.ManualFusionLoader import ManualFusionLoader

    files = _write(tmp_path / "moving", "sagittal", _ct_slices())
    loader, errors, loaded = ManualFusionLoader(files, None, "e2e", "e2e"), [], []
    loader.signal_error.connect(errors.append)
    loader.signal_loaded.connect(loaded.append)
    loader.load(threading.Event(), lambda *_: None)
    assert not loaded
    assert len(errors) == 1 and isinstance(errors[0][1], ImageLoading.NoAxialSlicesError), f"reported {errors}"
    _shows_the_message("src.View.ImageFusion.ImageFusionWindow.UIImageFusionWindow", errors[0], "sagittal")


def test_automatic_fusion_reports_a_series_with_no_axial_slice(tmp_path, qtbot, fixed_patient) -> None:
    """Contract: MovingImageLoader, run by the progress window's Worker, emits the error on the worker's error signal."""
    from src.Model.Worker import Worker
    from src.View.ImageFusion.MovingImageLoader import MovingImageLoader

    files = _write(tmp_path / "moving", "coronal", _ct_slices())
    worker, errors = Worker(MovingImageLoader(files, None, None).load, threading.Event(), progress_callback=True), []
    worker.signals.error.connect(errors.append)
    worker.run()
    assert len(errors) == 1 and isinstance(errors[0][1], ImageLoading.NoAxialSlicesError), f"reported {errors}"
    _shows_the_message("src.View.ImageFusion.ImageFusionWindow.UIImageFusionWindow", errors[0], "coronal")
    _shows_the_message("src.View.PTCTFusion.OpenPTCTPatientWindow.UIOpenPTCTPatientWindow", errors[0], "coronal")


def _shows_the_message(window_class: str, error: tuple, plane: str) -> None:
    """The window's on_loading_error shows the error's own message and closes the progress window."""
    import importlib

    module_name, class_name = window_class.rsplit(".", 1)
    window = getattr(importlib.import_module(module_name), class_name)
    stub = MagicMock()
    with patch(f"{module_name}.QMessageBox.about") as about:
        window.on_loading_error(stub, error)
    about.assert_called_once()
    assert plane in about.call_args.args[2] and "axial" in about.call_args.args[2]
    stub.progress_window.close.assert_called_once()
