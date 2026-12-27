from collections import defaultdict

import numpy as np
import SimpleITK as sitk
import logging
from platipy.dicom.io.rtstruct_to_nifti import fix_missing_data

from src.Model.ROIContours import contours_to_mask
from src.View.util.ProgressWindowHelper import check_interrupt_flag


def transform_point_set_from_dicom_struct(
    dicom_image, dicom_struct, struct_name_sequence, spacing_override=None, interrupt_flag=None, problems=None
):
    """Converts a set of points from a DICOM RTSTRUCT into a mask array.
    This function is modified from the function
    platipy.dicom.io.transform_point_set_from_dicom_struct to align with
    the specific usage of OnkoDICOM.

    Args:
        dicom_image (sitk.Image): The reference image
        dicom_struct (pydicom.Dataset): The DICOM RTSTRUCT
        struct_name_sequence: the name of ROIs to be transformed
        spacing_override (list): The spacing to override. Defaults to None
        interrupt_flag: interrupt flag to stop the process
        problems (dict): if given, filled with {structure name: what is missing from its mask, or why it has none}
    Returns:
        tuple: Returns a list of masks and a list of structure names

    Raises:
        ValueError: if a contour's points do not all lie on one slice of dicom_image.

    """
    if spacing_override:
        current_spacing = list(dicom_image.GetSpacing())
        new_spacing = tuple([current_spacing[k] if spacing_override[k] == 0 else spacing_override[k] for k in range(3)])
        dicom_image.SetSpacing(new_spacing)

    problems = {} if problems is None else problems
    # An ROI's name and its contours are linked by ROI number: the two sequences need not be in the same order, and an
    # ROI with no contours may be absent from the second (PS3.3 C.8.8.6).
    contours_by_number = {int(item.ReferencedROINumber): item for item in dicom_struct.ROIContourSequence}
    rois = defaultdict(list)
    for roi in dicom_struct.StructureSetROISequence:
        roi_name = "_".join(roi.ROIName.split())
        if roi_name in struct_name_sequence:
            rois[roi_name].append(contours_by_number.get(int(roi.ROINumber)))

    struct_list = []
    final_struct_name_sequence = []

    for struct_name, matches in rois.items():
        if interrupt_flag is not None and not check_interrupt_flag(interrupt_flag):
            return [], []

        logging.debug(f"Converting structure {struct_name}")
        if len(matches) > 1:
            problems[struct_name] = f"{len(matches)} ROIs in its structure set have this name."
            continue
        contour_sequence = matches[0].get("ContourSequence") if matches[0] is not None else None
        if not contour_sequence:
            problems[struct_name] = "It has no contours in its own structure set."
            continue
        mask = np.zeros(dicom_image.GetSize()[::-1], dtype=np.uint8)
        contours_on_plane = defaultdict(list)
        outside = 0

        for contour in contour_sequence:
            if interrupt_flag is not None and not check_interrupt_flag(interrupt_flag):
                return [], []

            contour_data = fix_missing_data(contour.ContourData)

            struct_slice_contour_data = np.array(contour_data, dtype=np.double)
            vertex_arr_physical = struct_slice_contour_data.reshape(struct_slice_contour_data.shape[0] // 3, 3)

            point_arr = np.array([dicom_image.TransformPhysicalPointToIndex(i) for i in vertex_arr_physical]).T

            z_index = point_arr[2][0]
            if np.any(point_arr[2] != z_index):
                # This used to call quit(), which ended OnkoDICOM.
                raise ValueError(
                    f"a contour of {struct_name} does not lie on one slice: its points are on slices "
                    f"{sorted(set(int(z) for z in point_arr[2]))}"
                )

            # Outside the image on either side. A negative index must not reach the array: in numpy it counts from
            # the end, and would paint the contour on a slice at the other end of the volume.
            if z_index < 0 or z_index >= dicom_image.GetSize()[2]:
                outside += 1
                continue
            columns, rows = dicom_image.GetSize()[:2]
            if point_arr[:2].min() < 0 or point_arr[0].max() >= columns or point_arr[1].max() >= rows:
                outside += 1

            kind = contour.get("ContourGeometricType", "CLOSED_PLANAR")
            contours_on_plane[int(z_index), _plane(contour, dicom_image, vertex_arr_physical[0])].append(
                (point_arr[:2].T, kind)
            )

        # One plane's contours are taken together: one drawn inside another is a hole in it (ROIContours). Planes that
        # share an image slice are added: both ends of a tapering organ have each contour inside its neighbour, and
        # both are solid.
        for (z_index, _), contours in contours_on_plane.items():
            mask[z_index] |= contours_to_mask(contours, mask.shape[1:])

        if outside:
            problems[struct_name] = f"{outside} of its contours lie partly or wholly outside its own image."

        struct_image = sitk.GetImageFromArray(mask)
        struct_image.CopyInformation(dicom_image)
        struct_list.append(sitk.Cast(struct_image, sitk.sitkUInt8))
        final_struct_name_sequence.append(struct_name)

    return struct_list, final_struct_name_sequence


def _plane(contour, image, point):
    """What tells one contour's plane from another's: the image it names, if any, and its position, in slices.

    Neither is enough alone. OnkoDICOM saves contour z rounded to a whole millimetre (#154), so on slices under 1 mm
    apart two neighbours can have one position. Contours drawn on planes closer together than the slices can name one
    image. The position is to a tenth of a slice, so that rounding in the file does not part a hole from its outline.
    """
    images = contour.get("ContourImageSequence")
    named = str(images[0].ReferencedSOPInstanceUID) if images else None
    return named, round(image.TransformPhysicalPointToContinuousIndex(tuple(point))[2], 1)


def fraction_outside(mask, transform, reference_image):
    """How much of a structure falls outside the image it is transferred to.

    Args:
        mask (sitk.Image): the structure on its own image
        transform (sitk.Transform): reference image point -> mask image point, linear, as apply_linear_transform takes it
        reference_image (sitk.Image): the image it is transferred to
    Returns:
        float: the fraction of its voxels whose centres are not in any voxel of reference_image; 1.0 for an empty mask
    """
    index = np.argwhere(sitk.GetArrayViewFromImage(mask) > 0)[:, ::-1]
    if len(index) == 0:
        return 1.0

    def affine(function):
        origin = np.array(function((0.0, 0.0, 0.0)))
        return np.column_stack([np.array(function(tuple(unit))) - origin for unit in np.eye(3)]), origin

    to_point, first = affine(mask.TransformContinuousIndexToPhysicalPoint)
    linear, offset = affine(transform.TransformPoint)
    to_reference_point, reference_first = affine(reference_image.TransformContinuousIndexToPhysicalPoint)
    points = np.linalg.solve(linear, (index @ to_point.T + first - offset).T)
    where = np.linalg.solve(to_reference_point, points - reference_first[:, None]).T
    # Half a voxel beyond the outer voxel centres is the image's edge; the margin is for rounding
    inside = ((where >= -0.501) & (where <= np.array(reference_image.GetSize()) - 0.499)).all(axis=1)
    return 1.0 - float(inside.mean())
