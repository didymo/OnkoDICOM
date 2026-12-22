"""The batch summary explains every SUV2ROI failure reason, in the words the single-patient SUV2ROI uses."""

import pytest

from src.Model.SUV2ROI import FAILURE_MESSAGES, failure_message
from src.View.batchprocessing.BatchSummaryWindow import BatchSummaryWindow


class _Patient:
    patient_id = "P1"


@pytest.mark.parametrize("reason", sorted(FAILURE_MESSAGES))
def test_each_suv2roi_failure_reason_is_explained(qtbot, reason):
    window = BatchSummaryWindow()
    qtbot.addWidget(window)
    patient = _Patient()
    window.set_summary_text([{patient: {"suv2roi": "SUV_" + reason}}, ""])
    assert failure_message(reason).replace("\n", " ") in window.summary_label.text()
