"""Contract tests for SUV2ROI.pet2suv: body-weight SUV as QIBA specifies it.

Reference: QIBA, "SUV vendor-neutral pseudo-code", revision 2018-06-26
(https://qibawiki.rsna.org/index.php/Standardized_Uptake_Value_(SUV)). Its rules, as these tests hold the code to them:

1. SUV is calculated only when Corrected Image (0028,0051) contains ATTN and DECY and Decay Correction (0054,1102)
   is START. Otherwise there is no SUV (the exceptions are rules 6 and 7).
2. Under START the image is decay corrected to the start of the acquisition, so the injected dose must be decayed to
   that same time: decayed dose = Radionuclide Total Dose * 2^(-decay time / Radionuclide Half Life), and
   SUVbw = (stored value * Rescale Slope + Rescale Intercept) * weight in g / decayed dose.
3. The scan time is Series Date and Time, unless that is after Acquisition Date and Time (a post-processed series).
   Then it is GE's private scan Date and Time (0009,100d, "GEMS_PETD_01") when present, else it is back computed
   from the frame: Acquisition Date and Time - Frame Reference Time / 1000 + the average count rate time within the
   frame, (1/lambda) * ln(lambda * d / (1 - exp(-lambda * d))) for frame duration d = Actual Frame Duration / 1000.
   (QIBA also offers the earliest Acquisition Time in the series, and marks it wrong for multi-injection studies.)
4. The injection time is Radiopharmaceutical Start DateTime (0018,1078) when present, else Radiopharmaceutical
   Start Time (0018,1072) on the Series Date, "but consider spanning midnight". Here a start time-of-day more
   than 12 h after the scan start is the previous day; a dynamic scan may start shortly BEFORE injection, and
   the formula then takes the negative decay time as it is, up to 10 min (more is refused as bad data).
5. Rescale Slope may vary per slice, so it is applied per image.
6. Units CNTS: the scale factor is Philips' private (7053,1000, "Philips PET Private Group").
7. Units GML: the scale factor is 1.0 (the values are already SUVbw).

Worked example for rule 2 (F-18, half-life 6586.2 s, 370 MBq, 70 kg, scan 1 h after injection):
decay factor 2^(-3600 / 6586.2) = 0.684633, so 5000 Bq/mL is SUV 5000 * 70000 / (370e6 * 0.684633) = 1.38168.
Without the decay it would be 0.94595, 32% low.
"""

import math
from datetime import datetime, timedelta

import numpy as np
import pytest
from pydicom.dataset import Dataset, FileMetaDataset
from pydicom.sequence import Sequence
from pydicom.uid import ExplicitVRLittleEndian

from src.Model.SUV2ROI import SUV2ROI, failure_message

F18_HALF_LIFE_S = 6586.2
DOSE_BQ = 370e6
WEIGHT_KG = 70.0
INJECTION = datetime(2024, 3, 5, 9, 0, 0)
SCAN_START = INJECTION + timedelta(hours=1)
STORED = np.array([[0, 5000], [10000, 20000]], dtype=np.uint16)


def _tm(t):
    return t.strftime("%H%M%S")


def _da(t):
    return t.strftime("%Y%m%d")


def _pet(
    scan_start=SCAN_START,
    series_time=None,
    acquisition_time=None,
    injection=INJECTION,
    injection_datetime=True,
    slope=1.0,
    units="BQML",
    corrected=("ATTN", "DECY"),
    decay_correction="START",
):
    """A PET image as a scanner writes it. Series and acquisition times default to the scan start."""
    ds = Dataset()
    ds.file_meta = FileMetaDataset()
    ds.file_meta.TransferSyntaxUID = ExplicitVRLittleEndian
    ds.Modality = "PT"
    ds.Units = units
    ds.CorrectedImage = list(corrected) if len(corrected) != 1 else corrected[0]
    ds.DecayCorrection = decay_correction
    ds.PatientWeight = WEIGHT_KG
    series_time = series_time or scan_start
    acquisition_time = acquisition_time or scan_start
    ds.SeriesDate, ds.SeriesTime = _da(series_time), _tm(series_time)
    ds.AcquisitionDate, ds.AcquisitionTime = _da(acquisition_time), _tm(acquisition_time)
    info = Dataset()
    info.RadionuclideHalfLife = F18_HALF_LIFE_S
    info.RadionuclideTotalDose = DOSE_BQ
    info.RadiopharmaceuticalStartTime = _tm(injection)
    if injection_datetime:
        info.RadiopharmaceuticalStartDateTime = injection.strftime("%Y%m%d%H%M%S")
    ds.RadiopharmaceuticalInformationSequence = Sequence([info])
    ds.RescaleSlope = slope
    ds.RescaleIntercept = 0
    ds.Rows, ds.Columns = STORED.shape
    ds.SamplesPerPixel = 1
    ds.PhotometricInterpretation = "MONOCHROME2"
    ds.BitsAllocated, ds.BitsStored, ds.HighBit, ds.PixelRepresentation = 16, 16, 15, 0
    ds.PixelData = STORED.tobytes()
    return ds


def _expected_suv(decay_seconds, slope=1.0):
    """QIBA rule 2, written out independently of the code under test."""
    decayed_dose = DOSE_BQ * 2 ** (-decay_seconds / F18_HALF_LIFE_S)
    return STORED * slope * (WEIGHT_KG * 1000) / decayed_dose


def _suv(ds):
    suv2roi = SUV2ROI()
    suv2roi.patient_weight = WEIGHT_KG * 1000
    return suv2roi.pet2suv(ds), suv2roi


# --- rule 2: the dose is decayed to the scan start --------------------------------------------------------------


def test_the_worked_example_one_hour_after_injection():
    suv, _ = _suv(_pet())
    assert suv[0, 1] == pytest.approx(1.38168, rel=1e-5)


def test_the_injected_dose_is_decayed_to_the_series_start():
    suv, _ = _suv(_pet())
    np.testing.assert_allclose(suv, _expected_suv(3600), rtol=1e-9)


# --- rule 4: the injection time ---------------------------------------------------------------------------------


def test_without_a_start_datetime_the_start_time_is_taken_on_the_series_date():
    suv, _ = _suv(_pet(injection_datetime=False))
    np.testing.assert_allclose(suv, _expected_suv(3600), rtol=1e-9)


def test_an_injection_before_midnight_and_a_scan_after_it_is_one_hour_not_minus_23():
    injection = datetime(2024, 3, 5, 23, 30, 0)
    suv, _ = _suv(_pet(scan_start=injection + timedelta(hours=1), injection=injection, injection_datetime=False))
    np.testing.assert_allclose(suv, _expected_suv(3600), rtol=1e-9)


@pytest.mark.parametrize("with_date", [True, False], ids=["start-datetime", "start-time-only"])
def test_a_dynamic_scan_that_starts_41_s_before_injection_decays_the_dose_backwards(with_date):
    """QIBA's 2^(-t/T) takes a negative decay time as it is. The case is real: an ACRIN-FLT-Breast Philips series
    has SeriesTime 14:05:19 and injection 14:06:00. A start time-of-day only 41 s after the scan is the same day."""
    injection = datetime(2024, 3, 5, 14, 6, 0)
    suv, _ = _suv(_pet(scan_start=injection - timedelta(seconds=41), injection=injection, injection_datetime=with_date))
    np.testing.assert_allclose(suv, _expected_suv(-41), rtol=1e-9)


@pytest.mark.parametrize("with_date", [True, False], ids=["start-datetime", "start-time-only"])
@pytest.mark.parametrize("after", [timedelta(minutes=11), timedelta(hours=2), timedelta(hours=11, minutes=59)])
def test_an_injection_more_than_10_min_after_the_scan_start_has_no_suv(with_date, after):
    """Bad data, not a dynamic scan: computing it would raise every SUV by 2^(t/T), 2.1x at 2 h for F-18 (Cyril, #126).
    With the time of day only, anything up to 12 h after the scan is the same day, so it is refused too."""
    suv, suv2roi = _suv(_pet(injection=SCAN_START + after, injection_datetime=with_date))
    assert suv is None
    assert suv2roi.failure_reason == "TIME"


def test_an_injection_9_min_after_the_scan_start_is_within_the_tolerance():
    suv, _ = _suv(_pet(injection=SCAN_START + timedelta(minutes=9)))
    np.testing.assert_allclose(suv, _expected_suv(-540), rtol=1e-9)


def test_an_uptake_of_exactly_five_half_lives_is_computed():
    injection = SCAN_START - timedelta(seconds=5 * F18_HALF_LIFE_S)
    suv, _ = _suv(_pet(injection=injection))
    np.testing.assert_allclose(suv, _expected_suv(5 * F18_HALF_LIFE_S), rtol=1e-9)


@pytest.mark.parametrize(
    "uptake",
    [timedelta(seconds=5 * F18_HALF_LIFE_S + 60), timedelta(hours=13, minutes=36), timedelta(hours=24)],
    ids=["just-over-5-half-lives", "12-hour-clock-error", "dated-a-day-early"],
)
def test_an_uptake_of_more_than_five_half_lives_has_no_suv(uptake):
    """Real errors in IDC headers: 13.6 h (01:11 for 13:11) and 24 h (injection dated a day early)."""
    suv, suv2roi = _suv(_pet(injection=SCAN_START - uptake))
    assert suv is None
    assert suv2roi.failure_reason == "TIME"


def test_a_long_lived_tracer_scanned_days_later_is_computed():
    """Zr-89 (half-life 78.41 h) scanned 4 days after injection: 1.2 half-lives, well inside the limit."""
    zr89 = 78.41 * 3600
    ds = _pet(injection=SCAN_START - timedelta(days=4))
    ds.RadiopharmaceuticalInformationSequence[0].RadionuclideHalfLife = zr89
    suv, _ = _suv(ds)
    expected = STORED * (WEIGHT_KG * 1000) / (DOSE_BQ * 2 ** (-4 * 86400 / zr89))
    np.testing.assert_allclose(suv, expected, rtol=1e-9)


@pytest.mark.parametrize("hours", [3, 24 * 4 + 3])
def test_a_long_lived_tracer_with_only_a_time_of_day_has_no_suv(hours):
    """Zr-89 recorded as time of day only: 3 h and 4 days 3 h after injection read the same, so neither is guessed."""
    ds = _pet(injection=SCAN_START - timedelta(hours=hours), injection_datetime=False)
    ds.RadiopharmaceuticalInformationSequence[0].RadionuclideHalfLife = 78.41 * 3600
    suv, suv2roi = _suv(ds)
    assert suv is None
    assert suv2roi.failure_reason == "TIME"


@pytest.mark.parametrize("half_life_h, computed", [(2.4, True), (2.41, False)])
def test_time_of_day_injections_are_used_while_five_half_lives_fit_in_12_h(half_life_h, computed):
    ds = _pet(injection_datetime=False)
    ds.RadiopharmaceuticalInformationSequence[0].RadionuclideHalfLife = half_life_h * 3600
    suv, _ = _suv(ds)
    assert (suv is not None) is computed


def test_an_injection_more_than_12_h_after_the_scan_start_has_no_suv():
    suv, suv2roi = _suv(_pet(injection=SCAN_START + timedelta(hours=13)))
    assert suv is None
    assert suv2roi.failure_reason == "TIME"


# --- rule 3: a post-processed series, whose series time is not the scan start -----------------------------------


def test_a_post_processed_series_uses_the_ge_private_scan_time():
    ds = _pet(series_time=SCAN_START + timedelta(hours=4), acquisition_time=SCAN_START + timedelta(minutes=6))
    ds.private_block(0x0009, "GEMS_PETD_01", create=True).add_new(0x0D, "DT", SCAN_START.strftime("%Y%m%d%H%M%S"))
    suv, _ = _suv(ds)
    np.testing.assert_allclose(suv, _expected_suv(3600), rtol=1e-9)


def test_a_post_processed_series_without_the_ge_tag_back_computes_the_scan_start_from_the_frame():
    """Bed position 3: the frame starts 6 min after the scan start and lasts 180 s."""
    frame_start = SCAN_START + timedelta(minutes=6)
    duration_s = 180.0
    decay_constant = math.log(2) / F18_HALF_LIFE_S
    average_count_rate_time = (1 / decay_constant) * math.log(
        decay_constant * duration_s / (1 - math.exp(-decay_constant * duration_s))
    )
    ds = _pet(series_time=SCAN_START + timedelta(hours=4), acquisition_time=frame_start)
    ds.ActualFrameDuration = int(duration_s * 1000)
    ds.FrameReferenceTime = (360.0 + average_count_rate_time) * 1000
    suv, _ = _suv(ds)
    np.testing.assert_allclose(suv, _expected_suv(3600), rtol=1e-6)


# --- rule 5: rescale slope per image ----------------------------------------------------------------------------


def test_the_rescale_slope_is_applied_per_image_with_one_scale_factor_for_the_series():
    suv2roi = SUV2ROI()
    suv2roi.patient_weight = WEIGHT_KG * 1000
    first = suv2roi.pet2suv(_pet(slope=1.0))
    second = suv2roi.pet2suv(_pet(slope=2.5))
    np.testing.assert_allclose(first, _expected_suv(3600, slope=1.0), rtol=1e-9)
    np.testing.assert_allclose(second, _expected_suv(3600, slope=2.5), rtol=1e-9)


# --- rules 6 and 7: other units ---------------------------------------------------------------------------------


def test_gml_values_are_already_suv():
    suv, _ = _suv(_pet(units="GML"))
    np.testing.assert_allclose(suv, STORED.astype(float), rtol=1e-12)


def test_cnts_uses_the_philips_private_scale_factor():
    ds = _pet(units="CNTS")
    ds.private_block(0x7053, "Philips PET Private Group", create=True).add_new(0x00, "DS", 0.000123)
    suv, _ = _suv(ds)
    np.testing.assert_allclose(suv, STORED * 0.000123, rtol=1e-9)


def test_cnts_with_only_the_philips_bqml_factor_is_scaled_to_bqml_then_decayed():
    """QIBA: if (7053,1000) is absent but (7053,1009) is present, (7053,1009) * Rescale Slope gives Bq/mL."""
    ds = _pet(units="CNTS")
    ds.private_block(0x7053, "Philips PET Private Group", create=True).add_new(0x09, "DS", 2.0)
    suv, _ = _suv(ds)
    np.testing.assert_allclose(suv, 2.0 * _expected_suv(3600), rtol=1e-9)


def test_a_post_processed_series_with_no_way_to_find_the_scan_start_has_no_suv():
    ds = _pet(series_time=SCAN_START + timedelta(hours=4), acquisition_time=SCAN_START + timedelta(minutes=6))
    suv, suv2roi = _suv(ds)
    assert suv is None
    assert suv2roi.failure_reason == "TIME"


def test_cnts_without_the_philips_scale_factor_has_no_suv():
    suv, suv2roi = _suv(_pet(units="CNTS"))
    assert suv is None
    assert suv2roi.failure_reason == "UNIT"


# --- rule 1: when there is no SUV -------------------------------------------------------------------------------


@pytest.mark.parametrize(
    "corrected, decay_correction",
    [
        (("ATTN",), "START"),
        (("DECY",), "START"),
        (("ATTN", "SCAT"), "START"),
        (("ATTN", "DECY"), "ADMIN"),
        (("ATTN", "DECY"), "NONE"),
    ],
    ids=["no-DECY", "single-valued-no-ATTN", "no-DECY-multi", "ADMIN", "NONE"],
)
def test_without_attn_and_decy_corrected_to_start_there_is_no_suv(corrected, decay_correction):
    suv, suv2roi = _suv(_pet(corrected=corrected, decay_correction=decay_correction))
    assert suv is None
    assert suv2roi.failure_reason == "DECY"


def test_other_units_have_no_suv():
    suv, suv2roi = _suv(_pet(units="CPS"))
    assert suv is None
    assert suv2roi.failure_reason == "UNIT"


def test_without_a_weight_there_is_no_suv():
    suv2roi = SUV2ROI()
    assert suv2roi.pet2suv(_pet()) is None
    assert suv2roi.failure_reason == "WEIGHT"


@pytest.mark.parametrize("missing", ["RadionuclideHalfLife", "RadionuclideTotalDose"])
def test_without_the_half_life_or_the_dose_there_is_no_suv(missing):
    ds = _pet()
    delattr(ds.RadiopharmaceuticalInformationSequence[0], missing)
    suv, suv2roi = _suv(ds)
    assert suv is None
    assert suv2roi.failure_reason is not None


# --- found in review of upstream #473 ---------------------------------------------------------------------------


def test_a_scan_before_midnight_and_an_injection_after_it_is_minutes_not_minus_24_hours():
    """A dynamic scan started at 23:58 and injected 7 min later, recorded as time of day only (00:05)."""
    scan = datetime(2024, 3, 5, 23, 58, 0)
    injection = scan + timedelta(minutes=7)
    suv, _ = _suv(_pet(scan_start=scan, injection=injection, injection_datetime=False))
    np.testing.assert_allclose(suv, _expected_suv(-420), rtol=1e-9)


def test_an_unreadable_frame_time_is_no_scan_time_not_an_exception():
    ds = _pet(series_time=SCAN_START + timedelta(hours=4), acquisition_time=SCAN_START + timedelta(minutes=6))
    ds.add_new(0x00181242, "IS", 180000)  # Actual Frame Duration
    ds.add_new(0x00541300, "LO", "not a number")  # Frame Reference Time, unreadable
    suv, suv2roi = _suv(ds)
    assert suv is None
    assert suv2roi.failure_reason == "TIME"


def test_a_second_series_gets_its_own_scale_factor():
    """One SUV2ROI instance (as MainPage keeps) must not reuse the first series' factor for the next."""
    first = _pet()
    first.SeriesInstanceUID = "1.2.3.1"
    second = _pet(scan_start=INJECTION + timedelta(hours=2))
    second.SeriesInstanceUID = "1.2.3.2"
    suv2roi = SUV2ROI()
    suv2roi.patient_weight = WEIGHT_KG * 1000
    suv2roi.pet2suv(first)
    np.testing.assert_allclose(suv2roi.pet2suv(second), _expected_suv(7200), rtol=1e-9)


def test_a_changed_weight_is_used_for_the_next_image():
    ds = _pet()
    suv2roi = SUV2ROI()
    suv2roi.patient_weight = 35000.0
    suv2roi.pet2suv(ds)
    suv2roi.patient_weight = WEIGHT_KG * 1000
    np.testing.assert_allclose(suv2roi.pet2suv(ds), _expected_suv(3600), rtol=1e-9)


class _ConvertsAnotherSeriesWhenItsPixelsAreRead(Dataset):
    """A dataset whose pixel read runs a conversion of another series on the same SUV2ROI first: the window in which
    a second conversion (MainPage reuses one instance, and closing the progress dialog does not stop a running
    worker) replaced the shared scale factor after the first had computed its own."""

    def convert_first(self, suv2roi, other):
        self._suv2roi, self._other = suv2roi, other

    @property
    def pixel_array(self):
        self._suv2roi.pet2suv(self._other)
        return super().pixel_array


def test_a_conversion_keeps_its_own_scale_factor_when_another_runs_meanwhile():
    first = _ConvertsAnotherSeriesWhenItsPixelsAreRead(_pet())
    first.file_meta = _pet().file_meta
    first.SeriesInstanceUID = "1.2.3.1"
    second = _pet(scan_start=INJECTION + timedelta(hours=2))
    second.SeriesInstanceUID = "1.2.3.2"
    suv2roi = SUV2ROI()
    suv2roi.patient_weight = WEIGHT_KG * 1000
    first.convert_first(suv2roi, second)
    np.testing.assert_allclose(suv2roi.pet2suv(first), _expected_suv(3600), rtol=1e-9)


def test_a_weight_changed_while_the_factor_is_computed_is_not_cached_under_the_old_weight(monkeypatch):
    """Another conversion on the same instance sets a new weight while this one is computing its factor."""
    from src.Model import SUV2ROI as suv2roi_module

    suv2roi = SUV2ROI()
    suv2roi.patient_weight = WEIGHT_KG * 1000
    real_scan_time = suv2roi_module.pet_scan_datetime

    def scan_time_while_the_weight_changes(dataset, half_life):
        suv2roi.patient_weight = 35000.0
        return real_scan_time(dataset, half_life)

    monkeypatch.setattr(suv2roi_module, "pet_scan_datetime", scan_time_while_the_weight_changes)
    np.testing.assert_allclose(suv2roi.pet2suv(_pet()), _expected_suv(3600), rtol=1e-9)
    assert suv2roi._scale_cache[0][1] == WEIGHT_KG * 1000


def test_an_injection_datetime_with_an_offset_is_put_on_the_scans_clock():
    """Injected 09:00 UTC, scanned 23:00 at +1300 (10:00 UTC): one hour, not 14."""
    ds = _pet(scan_start=datetime(2024, 3, 5, 23, 0, 0))
    ds.TimezoneOffsetFromUTC = "+1300"
    ds.RadiopharmaceuticalInformationSequence[0].RadiopharmaceuticalStartDateTime = "20240305090000+0000"
    suv, _ = _suv(ds)
    np.testing.assert_allclose(suv, _expected_suv(3600), rtol=1e-9)


def test_an_injection_datetime_with_an_offset_and_no_scan_offset_has_no_suv():
    """The scan's own offset is unknown, so the uptake time is too; the time of day would carry the same doubt."""
    ds = _pet()
    ds.RadiopharmaceuticalInformationSequence[0].RadiopharmaceuticalStartDateTime = "20240305090000+0000"
    suv, suv2roi = _suv(ds)
    assert suv is None
    assert suv2roi.failure_reason == "TIME"


@pytest.mark.parametrize("offset", ["+2500", "+0099", "-1300", "+1401", "1300", "+13:00"])
def test_an_invalid_scan_offset_does_not_stop_times_without_offsets(offset):
    ds = _pet()
    ds.TimezoneOffsetFromUTC = offset
    suv, _ = _suv(ds)
    np.testing.assert_allclose(suv, _expected_suv(3600), rtol=1e-9)


@pytest.mark.parametrize("offset, misread_hours", [("+2500", 0), ("+0960", 10), ("+1500", 15), ("-1300", -13)])
def test_an_invalid_scan_offset_with_an_offset_injection_datetime_has_no_suv(offset, misread_hours):
    """Injected at UTC 09:00. Each scan is one hour later if the invalid offset were read at face value, so only
    refusing the offset (not the uptake checks) gives TIME."""
    ds = _pet(scan_start=datetime(2024, 3, 5, 10, 0, 0) + timedelta(hours=misread_hours))
    ds.TimezoneOffsetFromUTC = offset
    ds.RadiopharmaceuticalInformationSequence[0].RadiopharmaceuticalStartDateTime = "20240305090000+0000"
    suv, suv2roi = _suv(ds)
    assert suv is None
    assert suv2roi.failure_reason == "TIME"


@pytest.mark.parametrize("offset, hours", [("-1200", -12), ("+1400", 14), ("+0545", 5.75)])
def test_the_extreme_and_fractional_scan_offsets_are_used(offset, hours):
    """Injected at UTC 09:00; the scan is one hour later on the dataset's own clock."""
    ds = _pet(scan_start=datetime(2024, 3, 5, 10, 0, 0) + timedelta(hours=hours))
    ds.TimezoneOffsetFromUTC = offset
    ds.RadiopharmaceuticalInformationSequence[0].RadiopharmaceuticalStartDateTime = "20240305090000+0000"
    suv, _ = _suv(ds)
    np.testing.assert_allclose(suv, _expected_suv(3600), rtol=1e-9)


def test_an_unreadable_injection_datetime_still_falls_back_to_the_time_of_day():
    ds = _pet()
    ds.RadiopharmaceuticalInformationSequence[0].RadiopharmaceuticalStartDateTime = "not a datetime"
    suv, _ = _suv(ds)
    np.testing.assert_allclose(suv, _expected_suv(3600), rtol=1e-9)


@pytest.mark.parametrize("reason", ["UNIT", "DECY", "WEIGHT", "DOSE", "TIME"])
def test_every_failure_reason_has_its_own_message(reason):
    """pet2suv documents these five reasons; the user must be told which one, not a general failure."""
    assert failure_message(reason) != failure_message(None)
    assert len({failure_message(r) for r in ["UNIT", "DECY", "WEIGHT", "DOSE", "TIME"]}) == 5
