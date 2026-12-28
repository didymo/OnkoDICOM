"""Where the real-data fusion tests find the IDC series, and what happens when they are absent.

$ONKODICOM_IDC_FUSION_DATA names the directory (fetch_idc_fusion_data.py's DEST); otherwise
~/ai/shared/idc-data/onkodicom_fusion_gold. Absent data skips the test, saying so, unless
ONKODICOM_IDC_FUSION_DATA_REQUIRED=1 (CI sets it), when it fails: a skipped real-data test must not pass unseen.
The data's licences and citations are in ATTRIBUTION.md beside this file.
"""

import os
from pathlib import Path

import pytest

DATA = Path(os.environ.get("ONKODICOM_IDC_FUSION_DATA", Path.home() / "ai" / "shared" / "idc-data" / "onkodicom_fusion_gold"))


def series_dir(uid: str) -> Path:
    """The directory of one IDC series; skips, or fails when the data is required, if the data is absent."""
    if not DATA.is_dir():
        reason = f"IDC fusion data absent: {DATA} (set ONKODICOM_IDC_FUSION_DATA)"
        if os.environ.get("ONKODICOM_IDC_FUSION_DATA_REQUIRED") == "1":
            pytest.fail(f"{reason}; ONKODICOM_IDC_FUSION_DATA_REQUIRED=1")
        pytest.skip(reason)
    found = list(DATA.glob(f"data/*/*/*/*_{uid}"))
    if len(found) != 1:
        pytest.fail(f"series {uid} found {len(found)} times under {DATA}")
    return found[0]
