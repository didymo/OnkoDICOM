"""SUV2ROI and BatchProcessSUV2ROI on real PET data.

The data are two public series from the NCI Imaging Data Commons (IDC v24), both licensed for redistribution with
attribution. They are not in the repository: CI downloads them into test/pet-testdata (see the workflows), and
these tests are skipped, with the reason shown, when they are absent. Locally, copy them from
~/ai/shared/idc-data/pet_suv_testdata/data, or download them with
``idc download-from-selection --series-instance-uid <UID> --download-dir test/pet-testdata``.

- FDG_GE: EAY131 (ECOG-ACRIN), GE scanner, MIM-processed, whole-body FDG, 48 slices. CC BY 4.0.
  The ECOG-ACRIN Cancer Research Group. (2026). The MATCH Screening Trial (EAY131) (Version 1) [Dataset].
  The Cancer Imaging Archive. https://doi.org/10.7937/C5KE-YX42
- FLT_PHILIPS: ACRIN-FLT-Breast (ACRIN 6688), Philips scanner, FLT, 45 slices, a rescale slope per slice, and a
  dynamic acquisition that starts 41 s before the injection. CC BY 3.0.
  Kinahan, P., Muzi, M., Bialecki, B., & Coombs, L. (2017). Data from ACRIN-FLT-Breast (Version 2) [Data set].
  The Cancer Imaging Archive. https://doi.org/10.7937/K9/TCIA.2017.ol20zmxg

The expected SUV scale factors below are worked by hand from each series' header (weight, dose, half-life,
injection and series times), so a wrong calculation cannot agree with them by construction.
"""

import shutil
import threading
from pathlib import Path

import numpy as np
import pytest
from pydicom import dcmread
from scipy.ndimage import map_coordinates

from src.Model import ImageLoading
from src.Model import SUV2ROI as suv2roi_module
from src.Model.batchprocessing.BatchProcess import BatchProcess
from src.Model.batchprocessing.BatchProcessSUV2ROI import BatchProcessSUV2ROI
from src.Model.PatientDictContainer import PatientDictContainer
from src.Model.SUV2ROI import SUV2ROI

PET_TESTDATA = Path.cwd().joinpath("test", "pet-testdata")
FDG_GE = "1.3.6.1.4.1.14519.5.2.1.1620.1226.332333896793406924325706512322"
FLT_PHILIPS = "1.3.6.1.4.1.14519.5.2.1.7009.2401.182946542121908784098913036318"

# FDG_GE: 89 kg, 625.927 MBq, half-life 6588 s, injected 10:00:00 (time only), series 11:01:12 -> 3672 s.
FDG_GE_SCALE = 89000 / (6.25927e8 * 2 ** (-3672 / 6588.0))
# FLT_PHILIPS: 77 kg, 150.959984 MBq, half-life 6586.199707 s, injected 14:06:00, series 14:05:19 -> -41 s.
FLT_PHILIPS_SCALE = 77000 / (150959984 * 2 ** (41 / 6586.199707))


def _series_files(uid):
    files = sorted(PET_TESTDATA.glob(f"**/*{uid}*/*.dcm"))
    if not files:
        pytest.skip(f"PET test data absent: no series {uid} under {PET_TESTDATA} (CI downloads it from IDC)")
    return files


def test_the_github_workflow_downloads_the_series_these_tests_use():
    """If the workflow's series ever differ from these, CI would cache the wrong data and every PET test would skip
    in a green job. This test reads the workflow, so it runs everywhere, data or not."""
    import re

    workflow = Path.cwd().joinpath(".github", "workflows", "pythonapp.yml").read_text()
    found = dict(re.findall(r"^  (PetSeries\w+): '([0-9.]+)'$", workflow, re.MULTILINE))
    assert found == {"PetSeriesFdg": FDG_GE, "PetSeriesFlt": FLT_PHILIPS}


PET_SOP_CLASS = "1.2.840.10008.5.1.4.1.1.128"


class _Series:
    """Stands in for the batch window's series object, which load_images asks for its files."""

    def __init__(self, files):
        self.files = [str(f) for f in files]

    def get_files(self):
        return self.files


def _patient_files(files):
    return {PET_SOP_CLASS: [_Series(files)]}


class _Signal:
    def __init__(self):
        self.emitted = []

    def emit(self, value):
        self.emitted.append(value)


def _load(files):
    """Load a series into the PatientDictContainer the way batch processing does, with an RT Struct for ROIs."""
    PatientDictContainer().clear()
    assert BatchProcessSUV2ROI.load_images(_patient_files(files), ["pet"])
    from src.Model import InitialModel

    InitialModel.create_initial_model_batch()
    BatchProcess.create_new_rtstruct(_Signal())
    return PatientDictContainer()


@pytest.fixture
def fdg_ge(tmp_path):
    """A copy of FDG_GE: batch processing writes rtss.dcm beside the images."""
    for f in _series_files(FDG_GE):
        shutil.copy(f, tmp_path / f.name)
    yield sorted(tmp_path.glob("*.dcm"))
    PatientDictContainer().clear()


# --- the SUV scale factor on real headers -------------------------------------------------------------------------


def test_fdg_ge_suv_is_the_hand_worked_scale_factor_times_bq_per_ml():
    ds = dcmread(_series_files(FDG_GE)[20])
    suv2roi = SUV2ROI()
    suv2roi.set_patient_weight(89000)
    suv = suv2roi.pet2suv(ds)
    expected = (ds.pixel_array * float(ds.RescaleSlope) + float(ds.RescaleIntercept)) * FDG_GE_SCALE
    np.testing.assert_allclose(suv, expected, rtol=1e-9)


def test_flt_philips_decays_backwards_and_applies_each_slices_own_slope():
    files = _series_files(FLT_PHILIPS)
    suv2roi = SUV2ROI()
    suv2roi.set_patient_weight(77000)
    slopes = set()
    for f in files[::11]:
        ds = dcmread(f)
        slopes.add(float(ds.RescaleSlope))
        expected = (ds.pixel_array * float(ds.RescaleSlope) + float(ds.RescaleIntercept)) * FLT_PHILIPS_SCALE
        np.testing.assert_allclose(suv2roi.pet2suv(ds), expected, rtol=1e-9)
    assert len(slopes) > 1, "this series is chosen for its per-slice rescale slopes"


# --- weight -------------------------------------------------------------------------------------------------------


def test_the_weight_comes_from_the_dataset_in_grams():
    suv2roi = SUV2ROI()
    suv2roi.get_patient_weight(dcmread(_series_files(FDG_GE)[0], stop_before_pixels=True))
    assert suv2roi.patient_weight == 89000


@pytest.mark.parametrize("accepted, expected", [(True, 72500), (False, None)], ids=["entered", "cancelled"])
def test_without_a_weight_in_the_dataset_the_user_is_asked(monkeypatch, accepted, expected):
    class Dialog:
        def exec(self):
            return accepted

        def get_input(self):
            return 72.5

    monkeypatch.setattr(suv2roi_module, "PatientWeightDialog", Dialog)
    ds = dcmread(_series_files(FDG_GE)[0], stop_before_pixels=True)
    del ds.PatientWeight
    suv2roi = SUV2ROI()
    suv2roi.get_patient_weight(ds)
    assert suv2roi.patient_weight == expected


# --- the pipeline -------------------------------------------------------------------------------------------------


def test_every_fdg_ge_image_is_attenuation_corrected(fdg_ge):
    _load(fdg_ge)
    found = SUV2ROI().find_PET_datasets()
    assert len(found["PT CTAC"]) == len(fdg_ge)
    assert found["PT NAC"] == []


def test_each_suv_contour_lies_on_its_suv_level(fdg_ge):
    """find_contours draws iso-lines: the SUV interpolated at every contour point equals the level's SUV."""
    container = _load(fdg_ge)
    suv2roi = SUV2ROI()
    suv2roi.set_patient_weight(89000)
    contours = suv2roi.calculate_contours()
    assert "SUV-1" in contours and "SUV-2" in contours
    checked = 0
    for name, slices in contours.items():
        level = int(name.split("-")[1])
        for slider_id, slice_contours in slices[:3]:
            suv = suv2roi.pet2suv(container.dataset[slider_id])
            assert level < suv.max(), f"{name} drawn on a slice whose SUV never reaches it"
            for contour in slice_contours:
                values = map_coordinates(suv, contour.T, order=1)
                np.testing.assert_allclose(values, level, atol=1e-6)
                checked += len(contour)
    assert checked > 0


def _converted_suv1_points(fdg_ge):
    """Run the conversion; return the first SUV-1 contour as (rows, columns) of its image, and that image's SUV."""
    container = _load(fdg_ge)
    suv2roi = SUV2ROI()
    suv2roi.set_patient_weight(89000)
    assert suv2roi.start_conversion(threading.Event(), _Signal()) is True
    assert suv2roi.suv2roi_status is True

    rtss = container.get("dataset_rtss")
    names = {roi.ROINumber: roi.ROIName for roi in rtss.StructureSetROISequence}
    assert "SUV-1" in names.values()
    by_z = {
        round(float(ds.ImagePositionPatient[2]), 3): ds for ds in container.dataset.values() if "ImagePositionPatient" in ds
    }
    roi_contour = next(rc for rc in rtss.ROIContourSequence if names[rc.ReferencedROINumber] == "SUV-1")
    points = np.asarray(roi_contour.ContourSequence[0].ContourData, dtype=float).reshape(-1, 3)
    image = by_z[round(points[0, 2], 3)]
    assert np.allclose(points[:, 2], float(image.ImagePositionPatient[2]))
    # Axial images: x = origin x + column * column spacing, y = origin y + row * row spacing, on whole pixels.
    row_spacing, column_spacing = (float(v) for v in image.PixelSpacing)
    columns = (points[:, 0] - float(image.ImagePositionPatient[0])) / column_spacing
    rows = (points[:, 1] - float(image.ImagePositionPatient[1])) / row_spacing
    np.testing.assert_allclose(columns, np.round(columns), atol=1e-3)
    np.testing.assert_allclose(rows, np.round(rows), atol=1e-3)
    assert columns.min() >= 0 and columns.max() < image.Columns and rows.min() >= 0 and rows.max() < image.Rows
    suv = SUV2ROI()
    suv.set_patient_weight(89000)
    return np.round(rows).astype(int), np.round(columns).astype(int), suv.pet2suv(image)


def _off_the_boundary(rows, columns, suv_image, reach):
    """Points where the SUV does not cross 1 within `reach` pixels."""
    off = []
    for row, column in zip(rows, columns):
        around = suv_image[max(row - reach, 0) : row + reach + 1, max(column - reach, 0) : column + reach + 1]
        if not around.min() <= 1 <= around.max():
            off.append((row, column))
    return off


def test_the_conversion_writes_suv_rois_exactly_at_their_pixels(fdg_ge):
    """Each written point is within one pixel of where the SUV crosses 1, as the iso-line it came from is.

    Before Gitea OnkoDICOM #125 every point was written one pixel up and left of its pixel, so this failed.
    It also fails for a row/column swap or a contour written on the wrong slice.
    """
    rows, columns, suv_image = _converted_suv1_points(fdg_ge)
    assert _off_the_boundary(rows, columns, suv_image, reach=1) == []


def test_an_interrupted_conversion_stops_before_drawing_anything(fdg_ge):
    container = _load(fdg_ge)
    before = len(container.get("dataset_rtss").StructureSetROISequence)
    interrupt = threading.Event()
    interrupt.set()
    suv2roi = SUV2ROI()
    suv2roi.set_patient_weight(89000)
    assert suv2roi.start_conversion(interrupt, _Signal()) is False
    assert len(container.get("dataset_rtss").StructureSetROISequence) == before


def test_a_conversion_that_cannot_compute_suv_reports_failure(fdg_ge):
    _load(fdg_ge)
    suv2roi = SUV2ROI()  # no weight
    assert suv2roi.start_conversion(threading.Event(), _Signal()) is False
    assert suv2roi.failure_reason == "WEIGHT"


# --- batch processing ---------------------------------------------------------------------------------------------


def test_batch_suv2roi_saves_an_rt_struct_with_suv_rois(fdg_ge):
    process = BatchProcessSUV2ROI(_Signal(), threading.Event(), _patient_files(fdg_ge), 89000)
    assert process.start() is True
    saved = dcmread(fdg_ge[0].parent / "rtss.dcm")
    assert "SUV-1" in {roi.ROIName for roi in saved.StructureSetROISequence}


def test_batch_suv2roi_without_a_weight_reports_why(fdg_ge):
    process = BatchProcessSUV2ROI(_Signal(), threading.Event(), _patient_files(fdg_ge), None)
    assert process.start() is False
    assert process.summary == "SUV_WEIGHT"


def test_batch_suv2roi_interrupted_or_without_pet_does_nothing(fdg_ge):
    interrupt = threading.Event()
    interrupt.set()
    interrupted = BatchProcessSUV2ROI(_Signal(), interrupt, _patient_files(fdg_ge), 89000)
    assert interrupted.start() is False
    assert interrupted.summary == "INTERRUPT"
    empty = BatchProcessSUV2ROI(_Signal(), threading.Event(), {}, 89000)
    assert empty.start() is False
    assert empty.summary == "SKIP"
    assert not (fdg_ge[0].parent / "rtss.dcm").exists()
