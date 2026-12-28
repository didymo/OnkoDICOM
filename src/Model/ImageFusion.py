from PySide6 import QtCore, QtGui

import json
import logging
import numpy as np
import SimpleITK as sitk
import pydicom
import os

from src.constants import CT_RESCALE_INTERCEPT
from src.Controller.PathHandler import data_path

from src.Model.PatientDictContainer import PatientDictContainer
from src.Model.MovingDictContainer import MovingDictContainer
from platipy.imaging.registration.linear import linear_registration
from src.Model.ImageFusionSettings import AUTO_METRIC, DEFAULT_LEVELS, stored_levels, stored_metric
from src.Model.SpatialRegistration import RegistrationError, slices
from src.Model.SpatialRegistration import spatial_registration as registration_object
from platipy.imaging.visualisation.utils import generate_comparison_colormix, return_slice


# Utility Functions
def point2str(point, precision=1):
    """
    Format a point for printing, based on specified precision with
    trailing zeros. Uniform printing for vector-like data (tuple, numpy
    array, list).

    Args:
        point (vector-like): nD point with floating point coordinates.
        precision (int): Number of digits after the decimal point.
    Return:
        String represntation of the given point "xx.xxx yy.yyy
        zz.zzz...".
    """
    return " ".join(f"{c:.{precision}f}" for c in point)


def uniform_random_points(bounds, num_points):
    """
    Generate random (uniform withing bounds) nD point cloud.
    Dimension is based on the number of pairs in the bounds input.

    Args:
        bounds (list(tuple-like)): list where each tuple defines the
        coordinate bounds.
        num_points (int): number of points to generate.

    Returns:
        list containing num_points numpy arrays whose coordinates are
        within the given bounds.
    """
    internal_bounds = [sorted(b) for b in bounds]
    # Generate rows for each of the coordinates according to the given
    # bounds, stack into an array and split into a list of points.
    mat = np.vstack([np.random.uniform(b[0], b[1], num_points) for b in internal_bounds])

    return list(mat[: len(bounds)].T)


def target_registration_errors(tx, point_list, reference_point_list):
    """
    Distances between points transformed by the given transformation and
    their location in another coordinate system. When the points are
    only used to evaluate registration accuracy (not used in the
    registration) this is the target registration error (TRE).
    """
    return [
        np.linalg.norm(np.array(tx.TransformPoint(p)) - np.array(p_ref)) for p, p_ref in zip(point_list, reference_point_list)
    ]


def print_transformation_differences(tx1, tx2):
    """
    Check whether two transformations are "equivalent" in an arbitrary
    spatial region either 3D or 2D, [x=(-10,10), y=(-100,100), z=(-1000,1000)].
    This is just a sanity check, as we are just looking at the effect of the
    transformations on a random set of points in the region.
    """
    if tx1.GetDimension() == 2 and tx2.GetDimension() == 2:
        bounds = [(-10, 10), (-100, 100)]
    elif tx1.GetDimension() == 3 and tx2.GetDimension() == 3:
        bounds = [(-10, 10), (-100, 100), (-1000, 1000)]
    else:
        raise ValueError("Transformation dimensions mismatch, or unsupported transformation dimensionality")
    num_points = 10
    point_list = uniform_random_points(bounds, num_points)
    tx1_point_list = [tx1.TransformPoint(p) for p in point_list]
    differences = target_registration_errors(tx2, point_list, tx1_point_list)
    print(
        tx1.GetName() + "-" + tx2.GetName() + f":\tminDifference: {min(differences):.2f} maxDifference: {max(differences):.2f}"
    )


def convert_composite_to_affine_transform(composite_transform):
    """
    Converts the sitk.CompositeTransform Object into a
    sitk.AffineTransform Object. This currently assumes that only
    Euler3DTransform and Versor3DRigidTransform are in the stack of the
    sitk.CompositeTransform Object. Purpose is to reduce the amount of
    information down to one matrix.

    Args:
        composite_transform (sitk.CompositeTransform): sitk Object
        containing transforms in a stack-like heap.
    Return:
        combined_affine (sitk.AffineTransform): combined_affine

    """
    # Retrieve the 1st Transform
    transform_type = composite_transform.GetNthTransform(0)

    # Downcast from Composite Transform to Euler3D Transform
    euler3d_transform = transform_type.Downcast()

    # Retrieve the 2nd Transform
    transform_type = composite_transform.GetNthTransform(1)
    # Downcast from Composite Transform to VersorRigid3D Transform
    versor_transform = transform_type.Downcast()

    # Assign Matrices to equations
    A0 = np.asarray(euler3d_transform.GetMatrix()).reshape(3, 3)
    c0 = np.asarray(euler3d_transform.GetCenter())
    t0 = np.asarray(euler3d_transform.GetTranslation())

    A1 = np.asarray(versor_transform.GetMatrix()).reshape(3, 3)
    c1 = np.asarray(versor_transform.GetCenter())
    t1 = np.asarray(versor_transform.GetTranslation())

    combined_mat = np.dot(A0, A1)
    combined_center = c1
    combined_translation = np.dot(A0, t1 + c1 - c0) + t0 + c0 - c1
    combined_affine = sitk.AffineTransform(combined_mat.flatten(), combined_translation, combined_center)

    # check_affine_conversion(composite_transform, combined_affine)

    return combined_affine


def check_affine_conversion(composite_transform, combined_affine):
    """
    Checks the conversion from composite transformation to the
    combined affine transformation. Print statements
    shows how much the transformation matrix
    differs between the two.
    Args:
        composite_transform (sitk.CompositeTransform): sitk Object
        containing transforms in a stack-like heap.
        combined_affine (sitk.AffineTransform): sitk Object containing
        transforms in a stack-like heap.

    """
    print("Apply the two transformations to the same point cloud:")
    print("\t", end="")
    print_transformation_differences(composite_transform, combined_affine)

    print("Transform parameters:")
    print("\tComposite transform: " + point2str(composite_transform.GetParameters(), 2))
    print("\tCombined affine: " + point2str(combined_affine.GetParameters(), 2))

    print("Fixed parameters:")
    print("\tComposite transform: " + point2str(composite_transform.GetFixedParameters(), 2))
    print("\tCombined affine: " + point2str(combined_affine.GetFixedParameters(), 2))

    print("combined_affine")
    print(combined_affine)


def convert_combined_affine_to_matrix(combined_affine):
    """
    Conversion of the 3x3 transform matrix from the AffineTransform
    object(keeping in mind it is a RIGID) to a 4x4 transformation
    matrix where last row is (0, 0, 0, 1).
    """
    A = np.array(combined_affine.GetMatrix()).reshape(3, 3)
    c = np.array(combined_affine.GetCenter())
    t = np.array(combined_affine.GetTranslation())
    overall = np.eye(4)
    overall[0:3, 0:3] = A
    overall[0:3, 3] = -np.dot(A, c) + t + c

    return overall


def write_transform_to_dcm(affine_matrix):
    """
    Save the registration of the moving image to the fixed image as a DICOM Spatial Registration object,
    transform.dcm in the fixed patient's folder (src/Model/SpatialRegistration.py).

    Args:
        affine_matrix (numpy.ndarray): 4x4, fixed patient point -> moving patient point (LPS, mm), as registration
            gives it. The object holds the inverse, moving -> fixed, as DICOM defines it.
    """
    patient_dict_container = PatientDictContainer()
    spatial_registration = registration_object(
        affine_matrix,
        slices(patient_dict_container.dataset),
        slices(MovingDictContainer().dataset),
        "Image Registration",
    )
    reg_type = pydicom.dataset.Dataset()
    reg_type.CodeValue = "125024"
    reg_type.CodingSchemeDesignator = "DCM"
    reg_type.CodeMeaning = "Image Content-based Alignment"
    moving_item = spatial_registration.RegistrationSequence[1]
    moving_item.MatrixRegistrationSequence[0].RegistrationTypeCodeSequence = [reg_type]

    # Place path into Patient->Study folder
    filepath = os.path.join(patient_dict_container.path, "transform.dcm")

    # A plain Dataset without file meta: the encoding is given to save_as, not set as the flags pydicom 4 removes.
    # Without file meta no reader opens it unforced, OnkoDICOM included: opening a patient with a REG file selected
    # is refused as an unsupported class (ImageLoading.allowed_classes).
    spatial_registration.save_as(filepath, implicit_vr=True, little_endian=True)


def create_fused_model(old_images, new_image, fixed_modality=None, moving_modality=None):
    """
    Performs the image fusion and stores fusion information.

    Args:
        old_images(sitk): Image set from Primary/Fixed Image
        new_image(sitk): Image set from the Secondary/Moving Image
        fixed_modality (str | None): DICOM Modality of old_images
        moving_modality (str | None): DICOM Modality of new_image
    """
    patient_dict_container = PatientDictContainer()
    fused_image = register_images(old_images, new_image, fixed_modality, moving_modality)
    patient_dict_container.set("fused_images", fused_image)

    if fused_image[2]:
        combined_affine = convert_composite_to_affine_transform(fused_image[1])
        affine_matrix = convert_combined_affine_to_matrix(combined_affine)
        try:
            write_transform_to_dcm(affine_matrix)
        except RegistrationError:
            # The fused images do not depend on this file
            logging.exception("transform.dcm was not written")


def get_fused_window(level, window):
    """
    Apply windowing on the fixed and moving (linear-registered) images.

    Args:
        level(int): the level (midpoint) of windowing
        window(any): the window (range) of windowing

    Return:
        color_axial (QtGui.QPixmap): pixmap of the registered image from axial
        view
        color_sagittal (QtGui.QPixmap): pixmap of the registered image from
        sagittal view
        color_coronal (QtGui.QPixmap): pixmap of the registered image from
        coronal view
        tfm (sitk.CompositeTransform): transformation object containing data
        that is a product from linear_registration
    """

    patient_dict_container = PatientDictContainer()
    old_images = patient_dict_container.get("sitk_original")
    fused_image = patient_dict_container.get("fused_images")
    tfm = fused_image[1]
    array = sitk.GetArrayFromImage(old_images).shape

    axial_slice_count = array[0]
    coronal_slice_count = array[1]
    sagittal_slice_count = array[1]

    sp_plane, _, sp_slice = old_images.GetSpacing()
    asp = (1.0 * sp_slice) / sp_plane

    color_axial = {}
    color_sagittal = {}
    color_coronal = {}

    windowing = (int(level - CT_RESCALE_INTERCEPT), int(window))

    for i in range(axial_slice_count):
        color_axial[i] = get_fused_pixmap(old_images, fused_image[0], asp, i, "axial", windowing)

    for i in range(sagittal_slice_count):
        color_sagittal[i] = get_fused_pixmap(old_images, fused_image[0], asp, i, "sagittal", windowing)

    for i in range(coronal_slice_count):
        color_coronal[i] = get_fused_pixmap(old_images, fused_image[0], asp, i, "coronal", windowing)

    return color_axial, color_sagittal, color_coronal, tfm


def default_metric(fixed_modality, moving_modality):
    """
    The registration metric that suits this pair of modalities.

    Mean squares compares intensities directly, so it only suits two images
    whose intensities mean the same thing: CT on CT, both in Hounsfield units.
    Every other pairing (PET or MR with CT, MR on MR, PET on PET, or an
    unknown modality) gets Mattes mutual information, which needs only a
    statistical relationship between the intensities.

    Args:
        fixed_modality (str | None): DICOM Modality of the fixed image
        moving_modality (str | None): DICOM Modality of the moving image
    Return:
        str: a platipy linear_registration metric name
    """
    if fixed_modality == "CT" and moving_modality == "CT":
        return "mean_squares"
    return "mattes_mi"


def resolve_metric(configured, fixed_modality, moving_modality):
    """
    The metric to register with: the configured one, unless it is "auto" or
    missing, in which case the one that suits the modalities.

    Args:
        configured (str | None): the "metric" value from imageFusion.json
        fixed_modality (str | None): DICOM Modality of the fixed image
        moving_modality (str | None): DICOM Modality of the moving image
    Return:
        str: a platipy linear_registration metric name
    """
    if configured in (None, AUTO_METRIC):
        return default_metric(fixed_modality, moving_modality)
    return configured


# Can be expanded to peform all of platipy's registrations
def register_images(image_1, image_2, fixed_modality=None, moving_modality=None):
    """
    Registers the moving and fixed image.
    Args:
        image_1 (Image Matrix)
        image_2 (Image Matrix)
        fixed_modality (str | None): DICOM Modality of image_1
        moving_modality (str | None): DICOM Modality of image_2
    Return:
        img_ct (Array)
        tfm (sitk.CompositeTransform)
    """

    store_object_into_dcm = False

    # Check to see if the imageWindowing.csv file exists
    if os.path.exists(data_path("imageFusion.json")):
        # If it exists, read data from file into the dictionary
        with open(data_path("imageFusion.json"), "r") as file_input:
            dict_fusion = json.load(file_input)
        levels = stored_levels(dict_fusion)

        img_ct, tfm = linear_registration(
            image_1,
            image_2,
            reg_method=dict_fusion["reg_method"],
            metric=resolve_metric(stored_metric(dict_fusion), fixed_modality, moving_modality),
            optimiser=dict_fusion["optimiser"],
            shrink_factors=levels["shrink_factors"],
            smooth_sigmas=levels["smooth_sigmas"],
            sampling_rate=levels["sampling_rate"],
            final_interp=dict_fusion["final_interp"],
            number_of_iterations=levels["number_of_iterations"],
            default_value=dict_fusion["default_value"],
            verbose=False,
        )

        # Flag for when a given registration method is rigid.
        # As DICOM Frame of Reference Transformation Matrix allows
        # RIGID, RIGID_SCALE or AFFINE

        if dict_fusion["reg_method"] == "rigid":
            store_object_into_dcm = True
    else:
        # If csv does not exist, initialize registration normally
        img_ct, tfm = linear_registration(
            image_1,
            image_2,
            shrink_factors=DEFAULT_LEVELS["shrink_factors"],
            smooth_sigmas=DEFAULT_LEVELS["smooth_sigmas"],
            sampling_rate=DEFAULT_LEVELS["sampling_rate"],
            number_of_iterations=DEFAULT_LEVELS["number_of_iterations"],
            reg_method="rigid",
            metric=default_metric(fixed_modality, moving_modality),
            verbose=False,
        )
        store_object_into_dcm = True

    return img_ct, tfm, store_object_into_dcm


def get_fused_pixmap(orig_image, fused_image, aspect, slice_num, view, windowing=(-250, 500)):
    """
    Generates a colored pixmap of the array from the inputted view.
    Args:
        orig_image(ndarray): N dimension array containing signed int8 values
        fused_image(ndarray): N dimension array containing signed int8 values
        aspect(Any): currently not used
        slice_num(int): slice number of the array
        view(String): specified flag that can be sagittal, coronal or axial
        windowing: upper and lower bound for windowing
    windowing: target level and window of the fused image
    Returns:
        pixmap (QtGui.QPixmap): returns the pixmap of co-registered fixed and
        moving images.
    """
    # Get dimension /could also input dimensions as parameters
    image_array = sitk.GetArrayFromImage(orig_image)
    if view == "sagittal":
        image_slice = return_slice("x", slice_num)

        pixel_array_color = np.array(
            generate_comparison_colormix([orig_image, fused_image], arr_slice=image_slice, window=windowing)
        )

        # resize dimensions to stop image stretch
        pixel_array_color = np.resize(pixel_array_color, (512, 345, 3))

        # first adjusts rgb (0,1) scale to greyscale (0,255)
        # then converts type and formats it to color.
        qimage2 = QtGui.QImage(
            ((255 * pixel_array_color).astype(np.uint8)),
            image_array.shape[1],
            image_array.shape[0],
            QtGui.QImage.Format_RGB888,
        )

        # Then continues to convert to pixmap just like in onko
        pixmap = QtGui.QPixmap(qimage2)

        pixmap = pixmap.scaled(512, 512, QtCore.Qt.IgnoreAspectRatio, QtCore.Qt.SmoothTransformation)
    elif view == "coronal":
        image_slice = return_slice("y", slice_num)

        pixel_array_color = np.array(
            generate_comparison_colormix([orig_image, fused_image], arr_slice=image_slice, window=windowing)
        )

        # resize dimensions to stop image stretch
        pixel_array_color = np.resize(pixel_array_color, (512, 345, 3))

        # first adjusts rgb (0,1) scale to greyscale (0,255)
        # then converts type and formats it to color.
        qimage2 = QtGui.QImage(
            ((255 * pixel_array_color).astype(np.uint8)),
            image_array.shape[1],
            image_array.shape[0],
            QtGui.QImage.Format_RGB888,
        )

        # Then continues to convert to pixmap just like in onko
        pixmap = QtGui.QPixmap(qimage2)
        pixmap = pixmap.scaled(512, 512, QtCore.Qt.IgnoreAspectRatio, QtCore.Qt.SmoothTransformation)
    else:
        image_slice = return_slice("z", slice_num)

        pixel_array_color = np.array(
            generate_comparison_colormix([orig_image, fused_image], arr_slice=image_slice, window=windowing)
        )

        # first adjusts rgb (0,1) scale to greyscale (0,255)
        # then converts type and formats it to color.
        qimage = QtGui.QImage(
            ((255 * pixel_array_color).astype(np.uint8)),
            image_array.shape[1],
            image_array.shape[1],
            QtGui.QImage.Format_RGB888,
        )

        # Then continues to convert to pixmap just like in onko
        pixmap = QtGui.QPixmap(qimage)
        pixmap = pixmap.scaled(512, 512, QtCore.Qt.IgnoreAspectRatio, QtCore.Qt.SmoothTransformation)

    # Generates an rgb color overlaid image,
    # convert to contiguous array,
    # and also flip the array if it is a coronal (y) or sagittal (x)
    return pixmap


def scaled_size(width, height):
    if width > height:
        height = 512 / width * height
        width = 512
    else:
        width = 512 / height * width
        height = 512
    return width, height
