"""Manual fusion geometry on real archive data (#163).

The data: a small selection from the NCI Imaging Data Commons (IDC data version v24), CC BY 3.0 / CC BY 4.0. Its
ATTRIBUTION.md, kept with the data, holds the licences, the data DOIs and the citations, and must be cited by any
use of it. The series used here:
- EAY131 (ECOG-ACRIN, https://doi.org/10.7937/C5KE-YX42), patient EAY131-5218918, CT "2_5_angles": a 22 degree
  gantry tilt. Its column vector is (0, 0.927, -0.375) while its slices step along z, so its grid is sheared.
- CC-Tumor-Heterogeneity (Mayr et al., https://doi.org/10.7937/ERZ5-QZ59), patient CCTH-A12, MR "AX T2 TSE".
- IDC itself: Fedorov et al., RadioGraphics 43(12), 2023, https://doi.org/10.1148/rg.230180.

These series have an empty StudyID. They load only through OnkoDICOM's fallback for it
(ImageLoading.missing_interop_elements, which reads it as "MissingStudyID"), so these tests rely on that fallback.

The data is found at $ONKODICOM_IDC_FUSION_DATA, else ~/ai/shared/idc-data/onkodicom_fusion_gold. When it is
absent the tests skip, saying so, or fail when ONKODICOM_IDC_FUSION_DATA_REQUIRED=1 (CI): test/ImageFusion/
idc_fusion_data/ holds the helper, the series list, their checksums, a copy of ATTRIBUTION.md and the fetch script.

What is not tested here, and why: the same patient's SAG and COR series. OnkoDICOM loads only slices within 25
degrees of axial (ImageLoading._is_correct_orientation), so they load as no slices at all.

The instrument is the one in test_manual_fusion_geometry_end_to_end.py: the moving voxel the overlay shows at a
fixed voxel, read through reslice3d's ResliceAxes, placed in the patient from each slice's own
ImagePositionPatient and ImageOrientationPatient, and compared with tfm. Probe voxels are chosen inside the moving
image, which here covers only part of the fixed one.
"""

import shutil
import threading
from pathlib import Path

import numpy as np
import pydicom
import pytest

from idc_fusion_data import series_dir
from test_manual_fusion_geometry_end_to_end import (
    SETTINGS,
    TESTDATA,
    TOLERANCE_MM,
    _displayed_moving_voxel,
    _patient_point,
)

TILT_CT = "1.3.6.1.4.1.14519.5.2.1.1620.1226.169823873217334064923095144610"
AX_MR = "1.3.6.1.4.1.14519.5.2.1.242251347292223888422905896423408079809"
# Moving voxels (column, row, slice) as fractions of the moving image's size, spread through it
SPREAD = [(c, r, s) for c in (0.25, 0.5, 0.75) for r in (0.25, 0.5, 0.75) for s in (0.2, 0.5, 0.8)]

pytestmark = [
    pytest.mark.gui_e2e,
    pytest.mark.filterwarnings("ignore:the matrix subclass is not the recommended way:PendingDeprecationWarning"),
]


def _series(uid: str) -> Path:
    return series_dir(uid)


def _image_files(directory: Path) -> list[str]:
    return [str(p) for p in directory.iterdir() if p.is_file() and not p.name.startswith(".")]


def _copy(series: Path, out: Path) -> Path:
    """A byte-for-byte copy of an IDC series. The moving loader writes a temporary rtss.dcm into the moving series'
    directory when it has none, so the downloaded originals are never loaded in place."""
    out.mkdir(parents=True)
    for file in _image_files(series):
        shutil.copy(file, out / Path(file).name)
    return out


@pytest.fixture
def real(request, tmp_path, qapp_auto):
    """Fixed and moving series open for manual fusion, as request.param = (fixed, moving, true_relation) says.

    The IDC files are used unmodified: their StudyID is empty, and they load through OnkoDICOM's fallback, which
    reads it as "MissingStudyID" (ImageLoading.missing_interop_elements).
    """

    from main_window_release import release_main_window

    from src.Controller.GUIController import MainWindow
    from src.Model import ImageLoading
    from src.Model.MovingDictContainer import MovingDictContainer
    from src.Model.PatientDictContainer import PatientDictContainer
    from src.Model.ROI import create_initial_rtss_from_ct
    from src.View.ImageFusion.ManualFusionLoader import ManualFusionLoader

    fixed_name, moving_uid, true_relation = request.param
    moving_dir = _copy(_series(moving_uid), tmp_path / "moving")
    if fixed_name == "test_ct":
        if not TESTDATA.is_dir():
            pytest.skip(f"test data absent: {TESTDATA}")
        fixed_files = [
            str(p)
            for p in TESTDATA.glob("*.dcm")
            if pydicom.dcmread(p, stop_before_pixels=True).Modality in ("CT", "RTSTRUCT")
        ]
    else:
        fixed_files = _image_files(_series(fixed_name))
    # VTKEngine.load_fixed reads the fixed series from the patient's directory, so it gets one of its own
    fixed_dir = tmp_path / "fixed"
    fixed_dir.mkdir()
    for file in fixed_files:
        shutil.copy(file, fixed_dir / Path(file).name)
    data, names = ImageLoading.get_datasets([str(p) for p in fixed_dir.iterdir()])
    patient = PatientDictContainer()
    patient.clear()
    MovingDictContainer().clear()
    patient.set_initial_values(str(fixed_dir), data, names)
    if "rtss" in names:
        rtss = pydicom.dcmread(names["rtss"])
    else:  # as ImageLoader.load_temp_rtss does for a patient without one
        rtss_path = tmp_path / "rtss.dcm"
        rtss = create_initial_rtss_from_ct(data[0], rtss_path, ImageLoading.get_image_uid_list(data))
        rtss.save_as(rtss_path)  # the main window reads it back (InitialModel)
        patient.filepaths["rtss"] = rtss_path
        patient.dataset["rtss"] = rtss
        patient.set("file_rtss", rtss_path)
    patient.set("dataset_rtss", rtss)
    patient.set("rois", ImageLoading.get_roi_info(rtss))
    patient.set("pixluts", ImageLoading.get_pixluts(data))
    main = MainWindow()
    main.show()
    loader, results = ManualFusionLoader(_image_files(moving_dir), None, "e2e", "e2e"), []
    loader.signal_loaded.connect(results.append)
    loader.load(threading.Event(), lambda *_: None)
    assert results and results[0][0] is True, f"manual fusion did not load: {results}"
    engine = results[0][1]["vtk_engine"]
    engine.set_true_relation(true_relation)
    yield engine, patient, MovingDictContainer()
    release_main_window(main)


def _slice_count(container) -> int:
    return len([key for key in container.dataset if isinstance(key, int)])


def _probes(engine, patient, moving) -> list[tuple[int, int, int]]:
    """Fixed voxels whose point tfm sends inside the moving image, from moving voxels spread through it."""
    first = moving.dataset[0]
    size = np.array((first.Columns, first.Rows, _slice_count(moving))) - 1
    inverse = np.linalg.inv(engine.fixed_to_moving_lps)
    fixed_from_lps = np.linalg.inv(engine._fixed_lps)
    probes = []
    for fraction in SPREAD:
        q = _patient_point(moving.dataset, *(np.round(np.array(fraction) * size)))
        voxel = (fixed_from_lps @ inverse @ np.append(q, 1.0))[:3]
        if np.all(voxel >= 0) and np.all(voxel <= np.array(engine.reslice3d.GetOutputExtent()[1::2])):
            probes.append(tuple(int(round(v)) for v in voxel))
    assert probes, "no moving voxel lies over the fixed image"
    return probes


def _errors(engine, patient, moving, probes) -> tuple[list[float], list[float]]:
    """At each probe whose shown moving voxel lies inside the moving image: |tfm(p) - q| and |q - p| in mm."""
    tfm, count = moving.get("tfm"), _slice_count(moving)
    first = moving.dataset[0]
    upper = np.array((first.Columns - 1, first.Rows - 1, count - 1))
    consistency, relation = [], []
    for i, j, k in probes:
        v = _displayed_moving_voxel(engine, i, j, k)
        if not (np.all(v >= 0) and np.all(v <= upper)):
            continue
        p = _patient_point(patient.dataset, i, j, k)
        q = _patient_point(moving.dataset, *v)
        consistency.append(float(np.linalg.norm(np.array(tfm.TransformPoint(tuple(p))) - q)))
        relation.append(float(np.linalg.norm(q - p)))
    return consistency, relation


CASES = [("test_ct", TILT_CT), (AX_MR, AX_MR)]
IDS = ["tilt_ct_on_test_ct", "ax_mr_on_itself"]


@pytest.mark.parametrize("real", [(f, m, True) for f, m in CASES], indirect=True, ids=IDS)
def test_with_the_true_relation_real_series_are_shown_where_they_are(real) -> None:
    """Contract: at zero offset each shown moving point is the fixed point (0.01 mm, from each slice's own tags);
    at every setting the overlay and the transfer agree."""
    engine, patient, moving = real
    engine.set_translation(0, 0, 0)
    engine.set_rotation_deg(0, 0, 0)
    probes = _probes(engine, patient, moving)
    consistency, relation = _errors(engine, patient, moving, probes)
    assert len(relation) == len(probes), (
        f"{len(probes) - len(relation)} of {len(probes)} probes show a voxel outside the moving image"
    )
    assert max(relation) <= TOLERANCE_MM, f"shown moving points are {relation} mm from the fixed points"
    for setting in SETTINGS:
        engine.set_translation(*setting[:3])
        engine.set_rotation_deg(*setting[3:])
        consistency, _ = _errors(engine, patient, moving, probes)
        assert consistency, f"controls {setting}: no probe still inside the moving image"
        assert max(consistency) <= TOLERANCE_MM, f"controls {setting}: overlay and transfer differ by {consistency} mm"


@pytest.mark.parametrize("real", [(f, m, False) for f, m in CASES], indirect=True, ids=IDS)
def test_with_the_setting_off_real_series_show_their_first_voxels_together(real) -> None:
    """Contract: at zero offset fixed voxel (0, 0, 0) shows moving voxel (0, 0, 0); at every setting the overlay and
    the transfer agree."""
    engine, patient, moving = real
    engine.set_translation(0, 0, 0)
    engine.set_rotation_deg(0, 0, 0)
    p0, q0 = _patient_point(patient.dataset, 0, 0, 0), _patient_point(moving.dataset, 0, 0, 0)
    assert np.allclose(moving.get("tfm").TransformPoint(tuple(p0)), q0, atol=TOLERANCE_MM)
    assert np.allclose(_displayed_moving_voxel(engine, 0, 0, 0), (0, 0, 0), atol=1e-3)
    probes = _probes(engine, patient, moving)
    for setting in SETTINGS:
        engine.set_translation(*setting[:3])
        engine.set_rotation_deg(*setting[3:])
        consistency, _ = _errors(engine, patient, moving, probes)
        assert consistency, f"controls {setting}: no probe still inside the moving image"
        assert max(consistency) <= TOLERANCE_MM, f"controls {setting}: overlay and transfer differ by {consistency} mm"
