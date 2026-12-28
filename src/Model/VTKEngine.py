from __future__ import annotations
import os
from pathlib import Path
import numpy as np
from PySide6 import QtCore, QtGui
import vtk
from vtkmodules.util import numpy_support
import pydicom
import tempfile
import shutil
import glob
import logging
import weakref
import SimpleITK as sitk
from src.Controller.PathHandler import data_path
from src.Model import ManualFusionGeometry as geometry
from src.Model.ImageFusionSettings import read_manual_true_relation
from src.Model.PatientDictContainer import PatientDictContainer
from src.Model.MovingDictContainer import MovingDictContainer
from src.View.util.PatientDictContainerHelper import get_dict_slice_to_uid

"""
Definitions:
- LPS: Left-Posterior-Superior coordinate system (DICOM standard)
- RAS: Right-Anterior-Superior coordinate system (used for display in OnkoDICOM and for transforms
       but is converted back to LPS for DICOM export/ROI transfer)
- Voxel: index-based coordinate in image space
- World: physical coordinate in mm
This module provides a VTK-based engine for loading, transforming, and blending. The main process
that happens here is:
1) Load fixed and moving images from DICOM directories using vtkDICOMImageReader
2) Compute each series' voxel->LPS matrix from its own DICOM tags (not from VTK's reader geometry)
3) Build one fixed LPS -> moving LPS transform from the user's controls, and derive both the overlay
   (ResliceAxes) and the ROI transfer transform ("tfm") from it (ManualFusionGeometry, #163)
"""

# Helper functions for DICOM handling and matrix computations
# ------------------------------ DICOM Utilities ------------------------------


def get_first_slice_ipp(filepaths):
    """
    Return the ImagePositionPatient of the first slice, filepaths[0]: the origin SimpleITK gives the series when
    reading it in this order, and the one the ROI transfer uses.

    Read from the file itself, not by loading the series: the origin needs only the first slice. A file that cannot be read raises. It no longer falls back to
    (0, 0, 0), which put the image hundreds of mm from where it is, with only a log line (#143).
    """
    return np.array([float(v) for v in pydicom.dcmread(filepaths[0], stop_before_pixels=True).ImagePositionPatient])


def read_series_headers(filepaths) -> list:
    """The headers of a container's image slices, in its stack order (the int keys of ``filepaths``, ascending)."""
    keys = sorted(key for key in filepaths if isinstance(key, int))
    return [pydicom.dcmread(filepaths[key], stop_before_pixels=True) for key in keys]


def series_voxel_to_lps(filepaths, vtk_image) -> np.ndarray:
    """
    The voxel->LPS matrix of a series, from its files, for the VTK image read from the same files.

    Raises:
        geometry.SeriesGeometryError: VTK stacked a different number of slices than the series holds, so a VTK
            slice index would not name the slice the matrix assumes.
    """
    headers = read_series_headers(filepaths)
    slices = vtk_image.GetDimensions()[2]
    if slices != len(headers):
        raise geometry.SeriesGeometryError(f"VTK read {slices} slices, the series has {len(headers)}")
    return geometry.voxel_to_lps(headers, single_slice_mm=vtk_image.GetSpacing()[2])


def prepare_dicom_slice_dir(input_dir: str) -> str:
    """
    Copy only CT/MR slices into a temporary folder. Ignore RTDOSE, RTPLAN, RTSTRUCT.
    Returns the path to the temporary directory. We do this to avoid VTK import issues.
    The engine removes the temp dir: after loading, or when it is released or the program exits.
    """
    temp_dir = tempfile.mkdtemp(prefix="dicom_slices_")
    found = False

    IMAGE_MODALITIES = ["CT", "MR"]  # only volume-capable modalities

    for f in Path(input_dir).glob("*"):
        if not f.is_file():
            continue
        try:
            ds = pydicom.dcmread(str(f))  # read full DICOM
            modality = getattr(ds, "Modality", "").upper()

            if modality in IMAGE_MODALITIES and hasattr(ds, "PixelData"):
                shutil.copy(str(f), temp_dir)
                found = True

        except (pydicom.errors.InvalidDicomError, Exception):
            continue  # skip non-DICOM or unreadable files

    if not found:
        shutil.rmtree(temp_dir)
        raise ValueError(f"No valid CT/MR slices found in '{input_dir}'")

    return temp_dir


LPS_TO_RAS = np.diag([-1.0, -1.0, 1.0, 1.0])


def lps_matrix_to_ras(M: np.ndarray) -> np.ndarray:
    """Convert a voxel->LPS matrix into voxel->RAS."""
    return LPS_TO_RAS @ M


def lps_point_to_ras(pt: np.ndarray) -> np.ndarray:
    """Convert a 3- or 4-vector point from LPS to RAS (returns 3-vector)."""
    if pt.shape[0] == 3:
        v = np.array([pt[0], pt[1], pt[2], 1.0], dtype=float)
    else:
        v = pt.astype(float)
    vr = LPS_TO_RAS @ v
    return vr[:3]


def remove_temp_dirs(temp_dirs: list) -> None:
    """Remove the temporary DICOM slice directories in temp_dirs, and empty the list."""
    for d in temp_dirs:
        try:
            shutil.rmtree(d, ignore_errors=True)
        except Exception as e:
            logging.warning(f"[WARN] Failed to clean temp dir {d}: {e}")
    temp_dirs.clear()


def cleanup_old_dicom_temp_dirs(temp_root=None):
    """
    Scan temp folder for old dicom slice dirs and delete them.
    This because the cleanup at exit may leave some behind.
    OS-safe: ignores folders in use.
    """
    if temp_root is None:
        temp_root = tempfile.gettempdir()

    pattern = os.path.join(temp_root, "dicom_slices_*")
    for folder in glob.glob(pattern):
        try:
            shutil.rmtree(folder)
            logging.warning(f"[CLEANUP] Removed old temp folder: {folder}")
        except Exception as e:
            logging.error(f"[WARN] Could not remove {folder}: {e}")


# ------------------------------ VTK Processing Engine ------------------------------

WINDOW_DEFAULT = 400
LEVEL_DEFAULT = 40


class VTKEngine:
    ORI_AXIAL = "axial"
    ORI_CORONAL = "coronal"
    ORI_SAGITTAL = "sagittal"

    def __init__(self):
        self.fixed_reader = None
        self.moving_reader = None
        self._blend_dirty = True
        self.patient_dict_container = PatientDictContainer()
        self.moving_image_container = MovingDictContainer()

        # Always initialize window/level to defaults
        # These are the same as "Normal" selection in the slider. Want it to first load as that
        self.window = WINDOW_DEFAULT
        self.level = LEVEL_DEFAULT

        # Cleanup old temp dirs on startup
        self.cleanup_old_temp_dirs()

        # Transform parameters
        self._tx = self._ty = self._tz = 0.0
        self._rx = self._ry = self._rz = 0.0
        self.transform = vtk.vtkTransform()
        self.transform.PostMultiply()

        # Reslice moving image
        self.reslice3d = vtk.vtkImageReslice()
        self.reslice3d.SetInterpolationModeToLinear()
        self.reslice3d.SetBackgroundLevel(0.0)
        self.reslice3d.SetAutoCropOutput(1)

        # Blend
        self.blend = vtk.vtkImageBlend()
        self.blend.SetOpacity(0, 1.0)
        self.blend.SetOpacity(1, 0.5)

        # Legacy offscreen renderer (unused for display but kept for pipeline completeness)
        self.renderer = vtk.vtkRenderer()
        self.render_window = vtk.vtkRenderWindow()
        self.render_window.SetOffScreenRendering(1)
        self.render_window.AddRenderer(self.renderer)
        self.vtk_image_actor = vtk.vtkImageActor()
        self.renderer.AddActor(self.vtk_image_actor)

        # Voxel -> RAS of each series, from its DICOM tags (display/debug only)
        self.fixed_matrix = np.eye(4)
        self.moving_matrix = np.eye(4)

        # Voxel -> LPS of each series from its DICOM tags (ManualFusionGeometry.voxel_to_lps)
        self._fixed_lps = None
        self._moving_lps = None
        # The pivot the controls rotated about before #163, used when the true relation is off (see _control_pivot)
        self._legacy_pivot = None

        # At zero offset, show the true DICOM relation (imageFusion.json "manual_true_relation", default on)
        self.true_relation = read_manual_true_relation(data_path("imageFusion.json"))

        # The fixed LPS -> moving LPS transform shown and transferred (4x4)
        self.fixed_to_moving_lps = np.eye(4)

        # User transform (rotation + translation applied by user)
        self.user_transform = vtk.vtkTransform()
        self.user_transform.Identity()

        # Temporary directories created for DICOM slices
        self._temp_dirs = []
        # Runs when this engine is released, or at program exit. It must not refer to the engine: an atexit handler
        # that did kept every engine, with both image volumes, in memory until OnkoDICOM closed.
        weakref.finalize(self, remove_temp_dirs, self._temp_dirs)

        # SITK transform (for manual calculation and display to user and for ROI transfer)
        self.sitk_transform = sitk.Euler3DTransform()
        self.sitk_matrix = np.eye(4, dtype=np.float64)  # Latest SITK matrix for display (RAS)

    def cleanup_old_temp_dirs(self):
        cleanup_old_dicom_temp_dirs()

    # Loading fixed layer
    def load_fixed(self, dicom_dir: str) -> bool:
        """
        Loads a fixed DICOM image volume from the specified directory and prepares it for visualization.
        This method reads the DICOM slices, computes the voxel-to-RAS transformation, and sets up the VTK pipeline for the fixed image.

        Args:
            dicom_dir (str): Path to the directory containing the fixed DICOM image series.

        Returns:
            bool: True if the fixed image was loaded successfully, False otherwise.
        """
        try:
            slice_dir = prepare_dicom_slice_dir(dicom_dir)
            self._temp_dirs.append(slice_dir)
        except ValueError as e:
            logging.exception(e)
            return False

        r = vtk.vtkDICOMImageReader()
        r.SetDirectoryName(str(slice_dir))
        r.Update()

        # Flip from LPS to RAS
        flip = vtk.vtkImageFlip()
        flip.SetInputConnection(r.GetOutputPort())
        flip.SetFilteredAxis(1)  # flip y-axis to match program orientation elsewhere
        flip.Update()
        self.fixed_reader = flip

        # Voxel -> LPS from the files' own tags, then LPS -> RAS for the log
        self._fixed_lps = series_voxel_to_lps(self.patient_dict_container.filepaths, r.GetOutput())
        self.fixed_matrix = lps_matrix_to_ras(self._fixed_lps)

        logging.info("Fixed voxel->RAS matrix (no flip):\n%s", self.fixed_matrix)

        # Debug: check RAS origin
        ras_origin = np.array([0.0, 0.0, 0.0, 1.0])
        voxel_at_ras0 = np.linalg.inv(self.fixed_matrix) @ ras_origin
        logging.info("Voxel coords of RAS (0,0,0): %s", voxel_at_ras0)

        # Cleanup temp folder
        shutil.rmtree(slice_dir, ignore_errors=True)
        self._temp_dirs.remove(slice_dir)

        # Set background level
        img = r.GetOutput()
        scalars = numpy_support.vtk_to_numpy(img.GetPointData().GetScalars())
        if scalars is not None and scalars.size > 0:
            self.reslice3d.SetBackgroundLevel(float(scalars.min()))

        # Render step
        self._wire_blend()
        self._sync_reslice_output_to_fixed()
        return True

    # Loading moving layer
    def load_moving(self, dicom_dir: str) -> bool:
        """

        Loads a moving DICOM image volume from the specified directory and prepares it for registration and visualization.
        This method reads the DICOM slices, computes the voxel-to-RAS transformation, calculates the pre-registration transform, and sets up the VTK pipeline for the moving image.

        Args:
            dicom_dir (str): Path to the directory containing the moving DICOM image series.

        Returns:
            bool: True if the moving image was loaded successfully, False otherwise.
        """
        self.moving_dir = dicom_dir
        try:
            slice_dir = prepare_dicom_slice_dir(dicom_dir)
            self._temp_dirs.append(slice_dir)
        except ValueError as e:
            logging.exception(e)
            return False

        r = vtk.vtkDICOMImageReader()
        r.SetDirectoryName(str(slice_dir))
        r.Update()

        # Flip from LPS to RAS
        flip = vtk.vtkImageFlip()
        flip.SetInputConnection(r.GetOutputPort())
        flip.SetFilteredAxis(1)
        flip.Update()
        self.moving_reader = flip

        # Voxel -> LPS from the files' own tags, then LPS -> RAS for the log
        self._moving_lps = series_voxel_to_lps(self.moving_image_container.filepaths, r.GetOutput())
        self.moving_matrix = lps_matrix_to_ras(self._moving_lps)
        # Before #163 the controls rotated about the moving first slice's IPP, converted to RAS and read as a VTK
        # coordinate of the reslice output. Kept so that, with the true relation off, legacy sessions reload at
        # the pose their author saw.
        self._legacy_pivot = lps_point_to_ras(get_first_slice_ipp(self.moving_image_container.filepaths))

        logging.info("Moving voxel->RAS matrix (no flip):\n%s", self.moving_matrix)

        # Debug: check RAS origin
        ras_origin = np.array([0.0, 0.0, 0.0, 1.0])
        voxel_at_ras0 = np.linalg.inv(self.moving_matrix) @ ras_origin
        logging.info("Voxel coords of RAS (0,0,0): %s", voxel_at_ras0)

        # Cleanup temp folder
        shutil.rmtree(slice_dir, ignore_errors=True)
        self._temp_dirs.remove(slice_dir)

        # Render step
        self.reslice3d.SetInputConnection(flip.GetOutputPort())
        self._sync_reslice_output_to_fixed()
        self._wire_blend()
        self._apply_transform()
        return True

    # Transformation Utilities
    def set_translation(self, tx: float, ty: float, tz: float):
        self._tx, self._ty, self._tz = float(tx), float(ty), float(tz)
        self._apply_transform()

    def set_rotation_deg(self, rx: float, ry: float, rz: float, orientation=None, slice_idx=None):
        self._rx, self._ry, self._rz = float(rx), float(ry), float(rz)
        self._apply_transform(orientation, slice_idx)

    def set_true_relation(self, enabled: bool) -> None:
        """
        Choose what zero offset shows: the true DICOM relation (on), or the first voxels coinciding (off, the
        behaviour before #163). Re-applies the current controls.
        """
        self.true_relation = bool(enabled)
        self._apply_transform()

    def reset_transform(self):
        self._tx = self._ty = self._tz = 0.0
        self._rx = self._ry = self._rz = 0.0
        self.transform.Identity()
        self._blend_dirty = True
        self._apply_transform()

    def set_opacity(self, alpha: float):
        self.blend.SetOpacity(1, float(np.clip(alpha, 0.0, 1.0)))
        self._blend_dirty = True

    def fixed_extent(self):
        if not self.fixed_reader:
            return None
        return self.fixed_reader.GetOutput().GetExtent()

    # ---------------- Slice Extraction ----------------
    def get_slice_numpy(self, orientation: str, slice_idx: int) -> tuple[np.ndarray | None, np.ndarray | None]:
        """
        Extracts a 2D NumPy slice from the fixed and moving volumes
        based on the chosen orientation (axial, coronal, sagittal).
        """

        if self.fixed_reader is None:
            return None, None

        # Get the fixed (always present) and moving (if available) VTK images
        fixed_img = self.fixed_reader.GetOutput()
        moving_img = self.reslice3d.GetOutput() if self.moving_reader else None
        if self.moving_reader:
            self.reslice3d.Update()

        # Use instance window/level if set, else defaults
        window_center = getattr(self, "level", LEVEL_DEFAULT)
        window_width = getattr(self, "window", WINDOW_DEFAULT)

        # If window/level is set to "auto" (e.g., -1), use per-slice min/max
        if window_center == -1 and window_width == -1:
            # We'll set these per-slice below
            pass

        def vtk_to_np_slice(img, orientation, slice_idx, window_center=40, window_width=400):
            """
            Converts a VTK image into a 2D NumPy slice with window/level applied.
            """

            if img is None or img.GetPointData() is None:
                return None

            # Extract voxel array dimensions from VTK extent
            extent = img.GetExtent()
            nx = extent[1] - extent[0] + 1
            ny = extent[3] - extent[2] + 1
            nz = extent[5] - extent[4] + 1

            # Convert VTK scalars to NumPy
            scalars = numpy_support.vtk_to_numpy(img.GetPointData().GetScalars())
            if scalars is None:
                return None

            # Reshape into 3D volume (z, y, x)
            arr = scalars.reshape((nz, ny, nx))

            # Select 2D slice depending on orientation
            if orientation == VTKEngine.ORI_AXIAL:
                z = int(np.clip(slice_idx - extent[4], 0, nz - 1))
                arr2d = arr[z, :, :]
            elif orientation == VTKEngine.ORI_CORONAL:
                y = int(np.clip(slice_idx - extent[2], 0, ny - 1))
                arr2d = arr[:, y, :]
            elif orientation == VTKEngine.ORI_SAGITTAL:
                x = int(np.clip(slice_idx - extent[0], 0, nx - 1))
                arr2d = arr[:, :, x]
            else:
                return None

            # Apply window/level to map to [0, 255] grayscale
            arr2d = arr2d.astype(np.float32)
            c = window_center
            w = window_width
            arr2d = np.clip((arr2d - (c - 0.5)) / (w - 1) + 0.5, 0, 1)
            arr2d = (arr2d * 255.0).astype(np.uint8)
            return np.ascontiguousarray(arr2d)

        fixed_slice = vtk_to_np_slice(
            fixed_img, orientation, slice_idx, window_center=window_center, window_width=window_width
        )
        moving_slice = (
            vtk_to_np_slice(moving_img, orientation, slice_idx, window_center=window_center, window_width=window_width)
            if moving_img
            else None
        )
        return fixed_slice, moving_slice

    def get_slice_qimage(
        self,
        orientation: str,
        slice_idx: int,
        fixed_color="Purple",
        moving_color="Green",
        coloring_enabled=True,
        mask_rect=None,
    ) -> QtGui.QImage:
        """
        Returns a QImage of the blended fixed and moving slices at the specified orientation and index.

        fixed_color, moving_color: "Grayscale", "Green", "Purple", "Blue", "Yellow", "Red", "Cyan"
        mask_rect: (x, y, size) or None. If set, only show overlay in a square of given size centered at (x, y).
        """

        fixed_slice, moving_slice = self.get_slice_numpy(orientation, slice_idx)
        if fixed_slice is None:
            return QtGui.QImage()
        h, w = fixed_slice.shape

        def aspect_ratio_correct(qimg, h, w, orientation):
            """
            Rescales an image so physical spacing is respected.
            Different orientations require different voxel spacings.
            """
            if self.fixed_reader is None:
                return qimg

            spacing = self.fixed_reader.GetOutput().GetSpacing()
            if orientation == VTKEngine.ORI_AXIAL:
                spacing_y, spacing_x = spacing[1], spacing[0]
            elif orientation == VTKEngine.ORI_CORONAL:
                spacing_y, spacing_x = spacing[2], spacing[0]
            elif orientation == VTKEngine.ORI_SAGITTAL:
                spacing_y, spacing_x = spacing[2], spacing[1]
            else:
                spacing_y, spacing_x = 1.0, 1.0

            # Compute physical dimensions
            phys_h = h * spacing_y
            phys_w = w * spacing_x

            # Scale to match physical aspect ratio
            aspect_ratio = phys_w / phys_h if phys_h != 0 else 1.0
            display_h = h
            display_w = int(round(h * aspect_ratio))
            return qimg.scaled(display_w, display_h, QtCore.Qt.IgnoreAspectRatio, QtCore.Qt.SmoothTransformation)

        # ---------------- Interrogation window (mask_rect) ----------------
        if moving_slice is not None and mask_rect is not None:
            # center + size of square window
            mx, my, msize = mask_rect

            # Compute display dimensions (with aspect ratio correction)
            def get_display_size(h, w, orientation):
                qimg_dummy = QtGui.QImage(w, h, QtGui.QImage.Format_Grayscale8)
                qimg_scaled = aspect_ratio_correct(qimg_dummy, h, w, orientation)
                return qimg_scaled.width(), qimg_scaled.height()

            display_w, display_h = get_display_size(h, w, orientation)

            # Map scene/display coords to image coords
            scale_x = w / display_w if display_w != 0 else 1.0
            scale_y = h / display_h if display_h != 0 else 1.0
            mx_img = mx * scale_x
            my_img = my * scale_y
            msize_img = msize * ((scale_x + scale_y) / 2.0)

            # Build boolean mask
            mask = np.zeros_like(moving_slice, dtype=bool)
            half = int(msize_img // 2)
            x0 = max(0, int(mx_img - half))
            x1 = min(w, int(mx_img + half))
            y0 = max(0, int(my_img - half))
            y1 = min(h, int(my_img + half))
            mask[y0:y1, x0:x1] = True

            # Inside mask → show fixed image only
            fixed_slice = np.where(mask, fixed_slice, fixed_slice)

            # Inside mask → suppress moving contribution
            # Outside mask → keep moving as-is
            moving_slice = np.where(mask, 0, moving_slice)

        # Blend opacity setting for moving image (used later in display pipeline)
        blend = self.blend.GetOpacity(1) if self.moving_reader is not None else 0.0

        # Each lambda takes a 2D grayscale array (arr) and returns a 3D array with shape
        # (height, width, 3), where the last dimension represents the RGB color channels.
        # The mapping is done by stacking arrays along the last axis, with each channel
        # (R, G, B) set to either the original grayscale values or zeros, depending on the
        # desired color.
        color_map = {
            "Grayscale": lambda arr: arr,
            "Green": lambda arr: np.stack([np.zeros_like(arr), arr, np.zeros_like(arr)], axis=-1),
            "Purple": lambda arr: np.stack([arr, np.zeros_like(arr), arr], axis=-1),
            "Blue": lambda arr: np.stack([np.zeros_like(arr), np.zeros_like(arr), arr], axis=-1),
            "Yellow": lambda arr: np.stack([arr, arr, np.zeros_like(arr)], axis=-1),
            "Red": lambda arr: np.stack([arr, np.zeros_like(arr), np.zeros_like(arr)], axis=-1),
            "Cyan": lambda arr: np.stack([np.zeros_like(arr), arr, arr], axis=-1),
        }

        def grayscale_qimage(arr2d, h, w, orientation):
            qimg = QtGui.QImage(arr2d.data, w, h, w, QtGui.QImage.Format_Grayscale8)
            qimg = qimg.copy()
            return aspect_ratio_correct(qimg, h, w, orientation)

        # When greyscale is selected, we can skip color mapping and blending
        if not coloring_enabled:
            if moving_slice is None:
                return grayscale_qimage(fixed_slice, h, w, orientation)
            else:
                alpha = self.blend.GetOpacity(1)
                arr2d = (fixed_slice.astype(np.float32) * (1 - alpha) + moving_slice.astype(np.float32) * alpha).astype(
                    np.uint8
                )
                return grayscale_qimage(arr2d, h, w, orientation)

        # Blending with coloring
        fixed_f = fixed_slice.astype(np.float32)
        if moving_slice is None:
            if fixed_color == "Grayscale":
                return grayscale_qimage(fixed_slice, h, w, orientation)
            else:
                rgb = np.clip(color_map.get(fixed_color, color_map["Purple"])(fixed_slice), 0, 255).astype(np.uint8)
        else:
            moving_f = moving_slice.astype(np.float32)
            if blend <= 0.5:
                fixed_opacity = 1.0
                moving_opacity = blend * 2.0
            else:
                fixed_opacity = 2.0 * (1.0 - blend)
                moving_opacity = 1.0
            if fixed_color == "Grayscale":
                fixed_rgb = np.stack([np.clip(fixed_opacity * fixed_f, 0, 255).astype(np.uint8)] * 3, axis=-1)
            else:
                fixed_rgb = color_map.get(fixed_color, color_map["Purple"])(
                    np.clip(fixed_opacity * fixed_f, 0, 255).astype(np.uint8)
                )
            if moving_color == "Grayscale":
                moving_rgb = np.stack([np.clip(moving_opacity * moving_f, 0, 255).astype(np.uint8)] * 3, axis=-1)
            else:
                moving_rgb = color_map.get(moving_color, color_map["Green"])(
                    np.clip(moving_opacity * moving_f, 0, 255).astype(np.uint8)
                )
            rgb = np.clip(fixed_rgb + moving_rgb, 0, 255).astype(np.uint8)

        qimg = QtGui.QImage(rgb.data, w, h, 3 * w, QtGui.QImage.Format_RGB888)
        qimg = qimg.copy()
        return aspect_ratio_correct(qimg, h, w, orientation)

    def _control_pivot(self) -> np.ndarray:
        """
        The LPS point the rotation controls turn about.

        - True relation on: the centre of the fixed volume.
        - True relation off: the point the display turned about before #163 (the moving first slice's IPP in RAS,
          read as a reslice-output coordinate), mapped to fixed LPS. Legacy sessions then reload at the pose their
          author saw. It is generally not a voxel of either image.
        """
        if self.true_relation:
            return geometry.voxel_centre(self._fixed_lps, self.fixed_reader.GetOutput().GetDimensions())
        output_to_lps = self._fixed_lps @ np.linalg.inv(self._fixed_grid())
        return (output_to_lps @ np.append(self._legacy_pivot, 1.0))[:3]

    def _fixed_grid(self) -> np.ndarray:
        """Voxel -> coordinates of the reslice output, the grid the overlay is sampled on and shown over the fixed image."""
        return geometry.grid_matrix(self.reslice3d.GetOutputOrigin(), self.reslice3d.GetOutputSpacing())

    # Internal transform application
    def _apply_transform(self, orientation=None, slice_idx=None):
        """
        Build the fixed LPS -> moving LPS transform from the controls, and derive the overlay and ROI transfer from it.

        tfm = C . U (ManualFusionGeometry). U is the controls in the fixed image's voxel axes, rotating about
        _control_pivot(); C is identity when the true relation is on, else the rigid map that makes the first
        voxels and the voxel axes coincide. tfm is checked to be a proper rotation plus a translation, so a
        transfer can never mirror a structure. ResliceAxes = V_m . T_m^-1 . tfm . T_f . V_f^-1, and self.transform holds the same matrix.

        Stored:
        - MovingDictContainer "tfm": sitk.AffineTransform, fixed LPS -> moving LPS (ROI transfer, sitk resampling).
        - self.sitktransform: its inverse, moving LPS -> fixed LPS.
        - self.sitk_matrix: moving -> fixed in RAS, for the matrix dialog (the convention before #163).

        Assumes evenly spaced stacks (#144).

        Args:
            orientation (str, optional): unused; kept for callers.
            slice_idx (int, optional): unused; kept for callers.
        """
        if not self.fixed_reader or not self.moving_reader or self._fixed_lps is None or self._moving_lps is None:
            return

        controls = geometry.control_transform(
            (self._tx, self._ty, self._tz),
            (self._rx, self._ry, self._rz),
            geometry.orthonormal_axes(self._fixed_lps),
            self._control_pivot(),
        )
        offset = np.eye(4) if self.true_relation else geometry.first_voxel_alignment(self._fixed_lps, self._moving_lps)
        tfm = offset @ controls
        geometry.proper_rotation(tfm[:3, :3], "the manual fusion transform")
        self.fixed_to_moving_lps = tfm

        moving_image = self.moving_reader.GetOutput()
        axes = geometry.reslice_axes(
            geometry.grid_matrix(moving_image.GetOrigin(), moving_image.GetSpacing()),
            self._moving_lps,
            tfm,
            self._fixed_lps,
            self._fixed_grid(),
        )
        vtkmat = vtk.vtkMatrix4x4()
        for i in range(4):
            for j in range(4):
                vtkmat.SetElement(i, j, float(axes[i, j]))
        self.transform.SetMatrix(vtkmat)

        fixed_to_moving = sitk.AffineTransform(3)
        fixed_to_moving.SetMatrix(tfm[:3, :3].flatten().tolist())
        fixed_to_moving.SetTranslation(tfm[:3, 3].tolist())
        self.sitktransform = fixed_to_moving.GetInverse()
        self.sitk_matrix = LPS_TO_RAS @ np.linalg.inv(tfm) @ LPS_TO_RAS
        self.moving_image_container.set("tfm", fixed_to_moving)

        self.reslice3d.SetResliceAxes(self.transform.GetMatrix())
        self.reslice3d.Modified()
        self._blend_dirty = True

    # Pipeline utilities
    def _wire_blend(self):
        """
        Connects the fixed and moving image volumes to the VTK image blend pipeline.
        This method ensures that the blend input is updated whenever the fixed or moving images change.
        """
        self.blend.RemoveAllInputs()
        if self.fixed_reader is not None:
            self.blend.AddInputConnection(self.fixed_reader.GetOutputPort())
        if self.moving_reader is not None:
            self.blend.AddInputConnection(self.reslice3d.GetOutputPort())
        self._blend_dirty = True

    def _sync_reslice_output_to_fixed(self):
        """
        Synchronizes the output properties of the resliced moving image to match the fixed image.
        This ensures that the resliced moving image has the same origin and extent as the fixed image for accurate overlay and comparison.
        Origin differences are handled by the pre-registration transform.
        """
        if self.fixed_reader is None:
            return
        fixed = self.fixed_reader.GetOutput()
        fixed_origin_lps = np.array(fixed.GetOrigin(), dtype=float)
        fixed_origin_ras = lps_point_to_ras(fixed_origin_lps)

        self.reslice3d.SetOutputSpacing(fixed.GetSpacing())
        self.reslice3d.SetOutputOrigin(tuple(float(x) for x in fixed_origin_ras))
        self.reslice3d.SetOutputExtent(fixed.GetExtent())
        self.reslice3d.Modified()

    def set_interpolation_linear(self, linear: bool = True):
        """
        Sets the interpolation mode for reslicing the moving image.
        Enables linear interpolation if 'linear' is True, otherwise uses nearest neighbor interpolation.

        Args:
            linear (bool): If True, use linear interpolation; if False, use nearest neighbor interpolation.
        """
        if linear:
            self.reslice3d.SetInterpolationModeToLinear()
        else:
            self.reslice3d.SetInterpolationModeToNearestNeighbor()

    def set_window_level(self, window: float, level: float):
        """
        Set the window and level for the VTK rendering pipeline.
        This does not automatically trigger a redraw; the next call to get_slice_qimage will use these values.
        """
        self.window = window
        self.level = level
