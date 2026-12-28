"""A series whose StudyID is empty or absent loads, and reads back StudyID "MissingStudyID".

OnkoDICOM requires a StudyID and supplies "MissingStudyID" when there is none (ImageLoading.missing_interop_elements,
acb3977b). Until this fix the fallback assigned read_file["StudyID"] = "MissingStudyID", which pydicom refuses with
a TypeError, so such a series could not be opened at all. Real archive data often has an empty StudyID: every CT
and MR series in the IDC fusion set does.
"""

from pathlib import Path

import pydicom
import pytest

from src.Model import ImageLoading

TESTDATA = Path.cwd().joinpath("test", "testdata", "DICOM-RT-02")


@pytest.mark.parametrize("change", ["empty", "absent"])
def test_a_series_without_a_study_id_loads_with_missing_study_id(tmp_path, change) -> None:
    """Contract: an empty or absent StudyID loads, and reads back "MissingStudyID"."""
    if not TESTDATA.is_dir():
        pytest.skip(f"test data absent: {TESTDATA}")
    for path in sorted(TESTDATA.glob("CT*.dcm"))[:3]:
        ds = pydicom.dcmread(path)
        if change == "empty":
            ds.StudyID = ""
        else:
            del ds.StudyID
        ds.save_as(tmp_path / path.name)
    data, _ = ImageLoading.get_datasets([str(p) for p in tmp_path.glob("*.dcm")])
    slices = [data[key] for key in data if isinstance(key, int)]
    assert len(slices) == 3
    assert all(ds.StudyID == "MissingStudyID" for ds in slices)
