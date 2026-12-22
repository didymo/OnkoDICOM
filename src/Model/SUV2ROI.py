import math
from datetime import datetime, timedelta, timezone

import numpy
from pydicom.valuerep import DA, DT, TM
from skimage import measure
from src.Model import ImageLoading
from src.Model import ROI
from src.Model.PatientDictContainer import PatientDictContainer
from src.View.InputDialogs import PatientWeightDialog


# A start time-of-day more than this after the scan start is taken to be the previous day (an injection before
# midnight, a scan after it). Used only to choose the day.
MIDNIGHT_BOUND = timedelta(hours=12)
# A dynamic acquisition can start shortly before injection (41 s in an ACRIN-FLT-Breast series), giving a small
# negative decay time, which QIBA's formula takes as it is. An injection more than this after the scan start is bad
# data, not a dynamic scan, and gives no SUV: computing it would raise every SUV by 2^(t/half-life), about 3x for
# F-18 at 3 h. The value is a clinical choice.
PRE_INJECTION_TOLERANCE = timedelta(minutes=10)
# The longest uptake computed, in half-lives: 9.2 h for F-18, 16 days for Zr-89. The longest real uptake in a
# survey of 1,114 IDC PET headers was 4.5 h (2.5 F-18 half-lives); the errors it found were 13.6 h and 24 h.
MAX_HALF_LIVES = 5


def _combine(date_value, time_value):
    """A naive datetime from DICOM DA and TM values, or None if either is missing or unreadable."""
    if not date_value or not time_value:
        return None
    try:
        return datetime.combine(DA(date_value), TM(time_value).replace(tzinfo=None))
    except (TypeError, ValueError):
        return None


def _utc_offset(dataset):
    """
    The dataset's Timezone Offset From UTC (0008,0201) as a timezone, or None
    if absent or not a valid offset: &ZZXX, minutes 00-59, from -1200 to +1400
    (PS3.3 C.12.1.1.8). An invalid offset is no offset, never an exception.
    """
    value = str(dataset.get("TimezoneOffsetFromUTC") or "").strip()
    if len(value) != 5 or value[0] not in "+-" or not value[1:].isdigit():
        return None
    hours, minutes = int(value[1:3]), int(value[3:5])
    offset = timedelta(hours=hours, minutes=minutes)
    if minutes > 59 or offset > (timedelta(hours=12) if value[0] == "-" else timedelta(hours=14)):
        return None
    return timezone(-offset if value[0] == "-" else offset)


def _from_dt(value, utc_offset):
    """
    A naive datetime from a DICOM DT value, on the same clock as the dataset's
    DA and TM values, or None if it is missing, unreadable, or cannot be put
    on that clock.
    A DT without an offset is already on that clock (PS3.5 6.2). One with an
    offset is converted to the dataset's Timezone Offset From UTC; without
    that the scan's offset is unknown, so the two cannot be compared.
    :param utc_offset: the dataset's offset, from _utc_offset.
    """
    if not value:
        return None
    try:
        parsed = DT(value)
    except (TypeError, ValueError):
        return None
    if parsed.tzinfo is None:
        return parsed
    if utc_offset is None:
        return None  # better no SUV than one decayed over a time zone difference
    return parsed.astimezone(utc_offset).replace(tzinfo=None)


def pet_scan_datetime(dataset, half_life):
    """
    The time a START decay-corrected PET image is corrected to, per QIBA:
    Series Date and Time, unless that is after Acquisition Date and Time
    (a post-processed series). Then GE's private scan Date and Time when
    present, else back computed from the frame: Acquisition Date and Time
    minus Frame Reference Time plus the average count rate time within the
    frame. None if it cannot be determined.
    :param dataset: a DICOM PET dataset.
    :param half_life: Radionuclide Half Life in seconds.
    """
    # With Decay Correction START the scanner has corrected every frame (every bed position) to ONE reference time:
    # the start of the whole acquisition. The dose has to be decayed to that same time, so that is what we need.
    series = _combine(dataset.get("SeriesDate"), dataset.get("SeriesTime"))
    acquisition = _combine(dataset.get("AcquisitionDate"), dataset.get("AcquisitionTime"))

    # Normal case: Series Date/Time is the acquisition start. It is not later than this image's Acquisition Date/Time,
    # which is the start of this image's bed position (later bed positions start later). We do not use the
    # per-image Acquisition Time itself: that would decay each bed position by a different amount, when the scanner
    # has already put them all on one clock.
    if series is not None and acquisition is not None and series <= acquisition:
        return series

    # Series Date/Time after Acquisition Date/Time: a post-processed series (a vendor rewrote the series time when
    # it created the series), so the series time says nothing about the acquisition. GE records the true scan start
    # privately; use it when present.
    try:
        ge_scan = _from_dt(dataset.get_private_item(0x0009, 0x0D, "GEMS_PETD_01").value, _utc_offset(dataset))
    except KeyError:
        ge_scan = None
    if ge_scan is not None:
        return ge_scan

    # Otherwise back compute the scan start from this frame, which QIBA calls reliable in all cases. Frame Reference
    # Time (ms) is the offset from the scan start to the frame's average count rate time; Acquisition Date/Time is
    # the start of the frame. (QIBA's other option, the earliest Acquisition Time in the series, is wrong for
    # multi-injection studies, so it is not used.)
    frame_reference_ms = dataset.get("FrameReferenceTime")
    frame_duration_ms = dataset.get("ActualFrameDuration")
    if acquisition is None or not frame_reference_ms or not frame_duration_ms:
        return None  # no way to know the scan start: better no SUV than a wrong one
    try:
        frame_reference_ms, frame_duration_ms = float(frame_reference_ms), float(frame_duration_ms)
    except (TypeError, ValueError):
        return None  # an unreadable frame time is no scan time, not a crash
    if frame_reference_ms <= 0 or frame_duration_ms <= 0:
        return None
    # Activity decays during the frame, so the counts are weighted towards its start. The time at which the
    # instantaneous count rate equals the frame's average is (1/lambda) * ln(lambda*d / (1 - exp(-lambda*d))) after
    # the frame starts, for frame duration d. For F-18 and d = 180 s that is 89.86 s, a little before the midpoint.
    decay_constant = math.log(2) / half_life
    decay_during_frame = decay_constant * float(frame_duration_ms) / 1000
    average_count_rate_time = (1 / decay_constant) * math.log(decay_during_frame / (1 - math.exp(-decay_during_frame)))
    # scan start = frame start + average count rate time within the frame - Frame Reference Time
    return acquisition - timedelta(seconds=float(frame_reference_ms) / 1000 - average_count_rate_time)


def _has_offset(value):
    """Whether a DICOM DT value is readable and carries a UTC offset."""
    try:
        return bool(value) and DT(value).tzinfo is not None
    except (TypeError, ValueError):
        return False


def injection_datetime(radiopharmaceutical_info, scan, utc_offset=None, half_life=None):
    """
    The injection time: Radiopharmaceutical Start DateTime when present, else
    Radiopharmaceutical Start Time on the scan's date, a day earlier if that
    would be more than MIDNIGHT_BOUND after the scan (an injection before
    midnight), a day later if more than MIDNIGHT_BOUND before it (a scan
    started before midnight, injected after). QIBA says the Series Date; the
    scan date is the same when the series time is trusted, and still right
    for a post-processed series.
    None if neither is present, or if only the time of day is recorded for
    a tracer whose accepted uptake (MAX_HALF_LIVES half-lives) exceeds
    MIDNIGHT_BOUND: its uptake can be days, which a time of day cannot tell.
    :param radiopharmaceutical_info: an item of Radiopharmaceutical Information Sequence.
    :param scan: the scan start, from pet_scan_datetime.
    :param utc_offset: the dataset's Timezone Offset From UTC, from _utc_offset.
    :param half_life: Radionuclide Half Life in seconds; None skips the long-lived tracer check.
    """
    # The full date and time of injection, when recorded, is unambiguous.
    recorded = radiopharmaceutical_info.get("RadiopharmaceuticalStartDateTime")
    start = _from_dt(recorded, utc_offset)
    if start is not None:
        return start
    # An offset that cannot be put on the scan's clock: the time of day would carry the same doubt, so no injection
    # time. (An unreadable value still falls back to the time of day, as before.)
    if _has_offset(recorded):
        return None
    # A time of day fixes the injection only to within whole days. That is enough when every accepted uptake is
    # under MIDNIGHT_BOUND (F-18: 5 half-lives = 9.2 h), because the nearest reading is then the only one accepted.
    # A long-lived tracer (Cu-64, Zr-89, I-124) is scanned up to days later, so the date cannot be guessed: no
    # injection time, rather than an SUV decayed over the wrong number of days (Stuart, 18 Dec 2026).
    if half_life is not None and timedelta(seconds=MAX_HALF_LIVES * half_life) > MIDNIGHT_BOUND:
        return None
    # Older data records only the time of day. An injection at 23:30 and a scan at 00:30 would otherwise give
    # -23 hours, so a start time far later than the scan on the same date belongs to the day before. Only FAR
    # later: a dynamic acquisition can start shortly before injection (an ACRIN-FLT-Breast Philips series starts
    # 41 s before it), and moving that injection back a day would be a 24 h error. 12 h separates the two.
    start = _combine(scan.strftime("%Y%m%d"), radiopharmaceutical_info.get("RadiopharmaceuticalStartTime"))
    if start is not None and start - scan > MIDNIGHT_BOUND:
        start -= timedelta(days=1)
    # The other side of midnight: a dynamic scan started at 23:58 and injected at 00:05 records 00:05, which on the
    # scan's date is almost 24 h BEFORE the scan. Time-only data cannot tell a real uptake of over 12 h from this, and
    # over 12 h is already refused for F-18 (MAX_HALF_LIVES), so the nearer reading wins.
    elif start is not None and scan - start > MIDNIGHT_BOUND:
        start += timedelta(days=1)
    return start


FAILURE_MESSAGES = {
    "UNIT": (
        "The PET units are not supported. OnkoDICOM can calculate SUV from Bq/mL,\n"
        "from Philips counts with a scale factor, or from images already in SUV (g/mL)."
    ),
    "DECY": (
        "The PET images are not corrected for attenuation and for decay to the\n"
        "start of the scan, so SUV cannot be calculated from them."
    ),
    "WEIGHT": "No patient weight was given. SUV needs the patient's weight.",
    "DOSE": "The PET images do not record a usable injected dose or radionuclide half-life.",
    "TIME": (
        "The scan or injection time in the PET images is missing or implausible,\n"
        "so the injected dose cannot be decayed to the scan time."
    ),
}


def failure_message(reason):
    """
    The message shown to a user when SUV2ROI fails, for a failure_reason
    set by SUV2ROI (one of FAILURE_MESSAGES' keys), or a general one.
    """
    return FAILURE_MESSAGES.get(reason, "The SUV2ROI process has failed.")


class SUV2ROI:
    """
    This class is for converting SUV levels to ROIs.
    """

    def __init__(self):
        self.patient_weight = None
        # ((SeriesInstanceUID, patient weight), scale factor) for the last series converted. One attribute, read and
        # replaced whole, so a conversion never pairs one series' key with another's factor.
        self._scale_cache = None
        self.suv2roi_status = False
        self.failure_reason = None

    def start_conversion(self, interrupt_flag, progress_callback):
        """
        Goes the the steps of the SUV2ROI conversion.
        :param interrupt_flag: interrupt flag to stop process.
        :param progress_callback: signal that receives the current
                                  progress of the process.
        :return: False if unsuccessful, True if successful.
        """
        # Get PET datasets
        progress_callback.emit(("Getting PET Data", 20))
        selected_files = self.find_PET_datasets()

        # Stop loading
        if interrupt_flag.is_set():
            # TODO: convert print to logging
            print("Stopped SUV2ROI")
            return False

        # Calculate contours
        progress_callback.emit(("Calculating Boundaries", 40))
        contour_data = self.calculate_contours()

        # Stop loading
        if interrupt_flag.is_set():
            # TODO: convert print to logging
            print("Stopped SUV2ROI")
            return False

        if not contour_data:
            # TODO: convert print to logging
            print("Boundaries could not be calculated.")
            return False

        # Generate ROIs
        progress_callback.emit(("Generating ROIs", 60))
        self.generate_ROI(contour_data, progress_callback)
        progress_callback.emit(("Reloading Window. Please Wait...", 95))
        self.suv2roi_status = True
        return True

    def find_PET_datasets(self):
        """
        Function to find datasets of PET files in currently open DICOM
        image dataset.
        :return: Dictionary where key is PET Image type (NAC or CTAC)
                 and value is a list of PET datasets of that type.
        """
        dicom_files = {"PT CTAC": [], "PT NAC": []}

        patient_dict_container = PatientDictContainer()
        dataset = patient_dict_container.dataset

        for ds in dataset:
            if dataset[ds].SOPClassUID == "1.2.840.10008.5.1.4.1.1.128":
                if "CorrectedImage" in dataset[ds]:
                    if "ATTN" in dataset[ds].CorrectedImage:
                        dicom_files["PT CTAC"].append(dataset[ds])
                    else:
                        dicom_files["PT NAC"].append(dataset[ds])

        return dicom_files

    def get_patient_weight(self, dataset):
        """
        Attempts to set the patient weight from the dataset, then from
        the user. Sets the class' patient_weight variable with the
        patient's weight in grams.
        :param dataset: a DICOM PET dataset.
        """
        # Try get patient weight from dataset. An AttributeError will be
        # raised if the dataset does not contain patient weight
        try:
            self.patient_weight = dataset.PatientWeight * 1000
            return
        except AttributeError:
            # Since weight is not present, keep prompting the user for
            # it until they enter a valid number or close the dialog box
            dialog = PatientWeightDialog()
            if dialog.exec():
                self.patient_weight = dialog.get_input() * 1000
                return
            else:
                self.patient_weight = None
                return

    def set_patient_weight(self, weight_in_grams):
        """
        Sets the patient weight to the value specified by the parameter.
        Used for batch processing.
        """
        self.patient_weight = weight_in_grams

    def pet2suv(self, dataset):
        """
        Converts DICOM PET pixel array values to body-weight SUV, following
        QIBA's vendor-neutral pseudo-code (revision 2018-06-26,
        https://qibawiki.rsna.org/index.php/Standardized_Uptake_Value_(SUV)).
        SUV is calculated only for images corrected for attenuation and
        decay (Corrected Image contains ATTN and DECY) with Decay Correction
        START, in units BQML, CNTS (Philips private scale factor) or GML.
        For BQML the injected dose is decayed to the scan start, the time
        the image is decay corrected to.
        :param dataset: the DICOM PET dataset.
        :return: DICOM PET pixel data in SUV, or None with failure_reason
                 set ("DECY", "UNIT", "WEIGHT", "DOSE" or "TIME").
        """
        # SUV is only meaningful for activity concentration that has been corrected for attenuation (ATTN) and
        # decay (DECY), with the decay correction to the acquisition start (START), which is the time the dose is
        # decayed to below. Anything else would need a different decay reference, so no SUV is given.
        # Corrected Image holds one value as a string and several as a sequence; compare values, not a list.
        corrected = dataset.get("CorrectedImage", [])
        corrected = [corrected] if isinstance(corrected, str) else list(corrected)
        if not ("ATTN" in corrected and "DECY" in corrected and dataset.get("DecayCorrection") == "START"):
            self.failure_reason = "DECY"
            return None

        # One scale factor per series and weight. Cached because every image of a series shares it, but never
        # reused for another series or after the weight changes: a stale factor gives a wrong SUV silently.
        # The factor is kept in a local: another conversion on this instance may replace the cache meanwhile. The
        # weight is read once, so the factor is computed with the weight its cache key records.
        weight = self.patient_weight
        scale_for = (dataset.get("SeriesInstanceUID"), weight)
        cache = self._scale_cache
        if cache is not None and cache[0] == scale_for:
            scale_factor = cache[1]
        else:
            scale_factor = self._suv_scale_factor(dataset, weight)
            if scale_factor is None:
                return None
            self._scale_cache = (scale_for, scale_factor)

        # Rescale slope may vary per slice (GE), so it is applied per image
        rescale_slope = dataset.RescaleSlope
        rescale_intercept = dataset.RescaleIntercept
        pixel_array = dataset.pixel_array
        return (pixel_array * rescale_slope + rescale_intercept) * scale_factor

    def _suv_scale_factor(self, dataset, weight):
        """
        QIBA's SUVbwScaleFactor for one series, or None with failure_reason set.
        :param dataset: a DICOM PET dataset of the series.
        :param weight: patient weight in grams, or None.
        """
        units = dataset.get("Units")
        if units == "GML":
            return 1.0  # already SUV (g/mL); QIBA assumes body-weight SUV, not lean body mass
        if units == "CNTS":
            # Philips stores counts. Its private SUV scale factor converts them directly...
            try:
                return float(dataset.get_private_item(0x7053, 0x00, "Philips PET Private Group").value)
            except KeyError:
                pass
            # ...or, failing that, its counts-to-Bq/mL factor; then proceed as for BQML.
            try:
                to_bqml = float(dataset.get_private_item(0x7053, 0x09, "Philips PET Private Group").value)
            except KeyError:
                self.failure_reason = "UNIT"
                return None
            bqml_factor = self._bqml_scale_factor(dataset, weight)
            return None if bqml_factor is None else to_bqml * bqml_factor
        if units != "BQML":
            self.failure_reason = "UNIT"
            return None
        return self._bqml_scale_factor(dataset, weight)

    def _bqml_scale_factor(self, dataset, weight):
        """
        Patient weight (g) over the injected dose decayed to the scan start (Bq).
        :param weight: patient weight in grams, or None.
        """
        if weight is None:
            self.failure_reason = "WEIGHT"
            return None
        try:
            info = dataset.RadiopharmaceuticalInformationSequence[0]
            half_life = float(info.RadionuclideHalfLife)
            injected_dose = float(info.RadionuclideTotalDose)
        except (AttributeError, IndexError, TypeError, ValueError):
            self.failure_reason = "DOSE"
            return None
        if half_life <= 0 or injected_dose <= 0:
            self.failure_reason = "DOSE"
            return None

        scan = pet_scan_datetime(dataset, half_life)
        injection = injection_datetime(info, scan, _utc_offset(dataset), half_life) if scan is not None else None
        # An injection a little after the scan start is real (a dynamic acquisition started before injection);
        # QIBA's formula takes the negative decay time as it is. One more than PRE_INJECTION_TOLERANCE after is not.
        if scan is None or injection is None or injection - scan > PRE_INJECTION_TOLERANCE:
            self.failure_reason = "TIME"
            return None

        # SUVbw = activity concentration (Bq/mL) / (dose (Bq) / weight (g)), taking 1 g/mL for tissue.
        # Radionuclide Total Dose is the activity at injection. The image is decay corrected to the scan start, so
        # the dose must be decayed to the scan start too, or SUV is low by the decay in between. Worked example:
        # F-18 (half-life 6586.2 s), 370 MBq, 70 kg, scan 1 h after injection: decayed dose = 370 MBq * 2^(-3600/6586.2)
        # = 253.3 MBq, so 5000 Bq/mL is SUV 5000 * 70000 / 253.3e6 = 1.382 (0.946, 32% low, without the decay).
        # As QIBA notes, residual activity in the syringe is not subtracted: Radionuclide Total Dose does not record it.
        decay_time = (scan - injection).total_seconds()
        # An uptake time of more than MAX_HALF_LIVES half-lives is bad data (an injection dated a day early, a
        # 12-hour clock error), not a scan: computing it would raise SUV by 2^(decay time / half-life), about
        # 8,900x for F-18 at 24 h. Measured in half-lives so long-lived tracers (Zr-89, scanned days later) still work.
        if decay_time > MAX_HALF_LIVES * half_life:
            self.failure_reason = "TIME"
            return None
        decayed_dose = injected_dose * 2 ** (-decay_time / half_life)
        return weight / decayed_dose

    def calculate_contours(self):
        """
        Calculate SUV boundaries for each slice from an SUV value of 1
        all the way to the maximum SUV value in that slice.
        :return: Dictionary where key is SUV ROI name and value is
                 a list containing tuples of slice id and lists of
                 contours.
        """
        # Create dictionary to store contour data
        contour_data = {}

        # Initialise variables needed for function
        patient_dict_container = PatientDictContainer()
        slider_min = 0
        slider_max = len(patient_dict_container.get("pixmaps_axial"))

        # Loop through each PET image in the dataset
        for slider_id in range(slider_min, slider_max):
            # Get SUV data from PET file
            temp_ds = patient_dict_container.dataset[slider_id]
            suv_data = self.pet2suv(temp_ds)

            # Return None if PET 2 SUV failed
            if suv_data is None:
                return None

            # Set current and max SUV for the current slice
            current_suv = 1
            max_suv = numpy.amax(suv_data)

            # Continue calculating SUV contours for the slice until the
            # max SUV has been reached.
            while current_suv < max_suv:
                # Find the contours for the SUV (i)
                contours = measure.find_contours(suv_data, current_suv)

                # Get the SUV name
                name = "SUV-" + str(current_suv)
                if name not in contour_data:
                    contour_data[name] = []
                contour_data[name].append((slider_id, contours))
                current_suv += 1

        # Return contour data
        return contour_data

    def generate_ROI(self, contours, progress_callback):
        """
        Generates new ROIs based on contour data.
        :param contours: dictionary of contours to turn into ROIs.
        :param progress_callback: signal that receives the current
                                  progress of the loading.
        """
        # Initialise variables needed for function
        patient_dict_container = PatientDictContainer()
        dataset_rtss = patient_dict_container.get("dataset_rtss")

        # Get existing ROIs
        existing_rois = []
        rois = patient_dict_container.get("dataset_rtss")
        if rois:
            for roi in rois.StructureSetROISequence:
                existing_rois.append(roi.ROIName)

        # Loop through each SUV level
        item_count = len(contours)
        current_progress = 60
        progress_increment = round((95 - 60) / item_count)
        for item in contours:
            # Delete ROI if it already exists to recreate it
            if item in existing_rois:
                dataset_rtss = ROI.delete_roi(dataset_rtss, item)

                # Update patient dict container
                current_rois = patient_dict_container.get("rois")
                keys = []
                for key, value in current_rois.items():
                    if value["name"] == item:
                        keys.append(key)
                for key in keys:
                    del current_rois[key]
                patient_dict_container.set("rois", current_rois)

            progress_callback.emit(("Generating ROIs", current_progress))
            current_progress += progress_increment

            # Loop through each slice
            for i in range(len(contours[item])):
                slider_id = contours[item][i][0]
                dataset = patient_dict_container.dataset[slider_id]
                pixlut = patient_dict_container.get("pixluts")
                pixlut = pixlut[dataset.SOPInstanceUID]
                z_coord = dataset.SliceLocation

                # List storing lists that contain all points for a
                # contour.
                single_array = []

                # Loop through each contour
                for j in range(len(contours[item][i][1])):
                    single_array.append([])
                    # Loop through every point in the contour
                    for point in contours[item][i][1][j]:
                        # Convert pixel coordinates to RCS points
                        rcs_pixels = ROI.pixel_to_rcs(pixlut, round(point[1]), round(point[0]))
                        # Append RCS points to the single array
                        single_array[j].append(rcs_pixels[0])
                        single_array[j].append(rcs_pixels[1])
                        single_array[j].append(z_coord)

                # Create the ROI(s)
                for array in single_array:
                    rtss = ROI.create_roi(dataset_rtss, item, [{"coords": array, "ds": dataset}], "")

                    # Save the updated rtss
                    patient_dict_container.set("dataset_rtss", rtss)
                    patient_dict_container.set("rois", ImageLoading.get_roi_info(rtss))
