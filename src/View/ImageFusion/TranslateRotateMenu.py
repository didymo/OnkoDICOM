import itertools
import threading
import numpy as np
import os
import logging
import pydicom

from PIL.ImageQt import QPixmap
from PySide6 import QtWidgets, QtCore
from PySide6.QtCore import Qt
from PySide6.QtGui import QIcon
from PySide6.QtWidgets import QFileDialog, QMessageBox
from src.View.ImageFusion.TransformMatrixDialog import TransformMatrixDialog
from src.Controller.PathHandler import resource_path
from src.Model.DicomUtils import truncate_ds_fields
from src.Model.MovingDictContainer import MovingDictContainer
from src.Model.PatientDictContainer import PatientDictContainer
from src.Model.SpatialRegistration import (
    RegistrationError,
    caution_for_other_systems,
    saved_controls,
    slices,
    spatial_registration,
    write_controls,
)
from src.Model.ManualFusionGeometry import SavedTrueRelationError, saved_true_relation, write_true_relation
from pydicom.dataset import FileDataset, FileMetaDataset
from pydicom.uid import ImplicitVRLittleEndian

"""
    For all private tags 0x7777, 0x0020 / 0x7777, 0x0021 / etc
    these are private dicom tags for extra info used as fallback if the normal registration tag for loading the saved transform fails.
    (saving normal rego first means it can be used by other programs. Private tags can only be read by onko dicom).
    they must use an odd group number i.e 0x7777 and an element number i.e 0x0010, can be saved as any odd number group
    and must be consistent in the program as it needs to know it to read private tags

    This is saved and set in Translate rotation menu _create_spatial_registration_dicom
    9/10/25 in line 650 & 651

    # Save user translation/rotation as private tags for round-trip
        ds.add_new((0x7777, 0x0020), 'LT', ",".join([str(v) for v in translation]))
        ds.add_new((0x7777, 0x0021), 'LT', ",".join([str(v) for v in rotation]))
        ds.add_new((0x7777, 0x0022), 'LT', "1")  # true-relation setting: "1" on, "0" off; absent = off (#163)

    see links for more details
        https://dicom.nema.org/medical/dicom/current/output/chtml/part05/sect_7.8.html
        https://pydicom.github.io/pydicom/stable/guides/user/private_data_elements.html

"""


def get_color_pair_from_text(text):
    """
    Maps a combo box selection string to corresponding color pair values.

    Args:
        text (str): The string from the color combo box (e.g. "Purple + Green").

    Returns:
        tuple[str, str, bool]: (fixed_color, moving_color, coloring_enabled)
    """
    match text:
        case "No Colors (Grayscale)":
            return "Grayscale", "Grayscale", False
        case "Purple + Green":
            return "Purple", "Green", True
        case "Blue + Yellow":
            return "Blue", "Yellow", True
        case "Red + Cyan":
            return "Red", "Cyan", True
        case _:
            return "Purple", "Green", True


class TranslateRotateMenu(QtWidgets.QWidget):
    """
    Widget for manual image fusion controls.

    Provides:
      - Color selection for overlay visualization.
      - Translation sliders (LR, PA, IS).
      - Rotation sliders (LR, PA, IS).
      - Mouse interaction modes (translate, rotate, interrogation).
      - Opacity adjustment.
      - Buttons for reset/save/load/show transform matrix.
    """

    def __init__(self, _back_callback=None):
        """
        Initializes the TranslateRotateMenu widget.

        Args:
            _back_callback (callable, optional): Callback invoked when going 'back'.
        """
        super().__init__()
        self.offset_changed_callback = None
        self.mouse_mode = None

        # Main layout (vertical stacking of all sections)
        layout = QtWidgets.QVBoxLayout()

        # Initialize all UI sections
        self._init_color_pair_section(layout)
        self._init_translate_section(layout)
        self._init_mouse_mode_toolbar(layout)
        self._init_rotate_section(layout)
        self._init_opacity_section(layout)
        self._init_transform_buttons(layout)

        # Add stretch so content stays at top, flexible space at bottom
        layout.addStretch(1)
        self.setLayout(layout)

        # Matrix dialog instance (created on demand)
        self._matrix_dialog = None
        self._get_vtk_engine_callback = None

        # Store current colour/enable state
        self.fixed_color = "Purple"
        self.moving_color = "Green"
        self.coloring_enabled = True

        # Mouse mode callback (set by parent)
        self.mouse_mode_changed_callback = None

    def _init_color_pair_section(self, layout):
        """
        Creates the overlay color pair selection combo box.
        """
        color_pair_options = ["No Colors (Grayscale)", "Purple + Green", "Blue + Yellow", "Red + Cyan"]
        color_pair_hbox = QtWidgets.QHBoxLayout()
        color_pair_hbox.addWidget(QtWidgets.QLabel("Overlay Colors:"))

        # Combo box with predefined color pair options
        self.color_pair_combo = QtWidgets.QComboBox()
        self.color_pair_combo.addItems(color_pair_options)
        self.color_pair_combo.setCurrentText("Purple + Green")
        color_pair_hbox.addWidget(self.color_pair_combo)

        # Add section to main layout
        layout.addLayout(color_pair_hbox)

        # Initialize with default colors
        self.fixed_color, self.moving_color, self.coloring_enabled = get_color_pair_from_text("Purple + Green")

        # Connect event when color selection changes
        self.color_pair_combo.currentTextChanged.connect(self._on_color_pair_changed)

    def _init_translate_section(self, layout):
        """
        Creates translation sliders for LR, PA, and IS axes.
        Each slider controls translation in millimeters.
        """
        layout.addSpacing(4)
        layout.addWidget(QtWidgets.QLabel("Translate:"), alignment=Qt.AlignLeft)
        self.translate_sliders = []
        self.translate_labels = []

        # Loop over the three anatomical axes
        for i, axis in enumerate(["LR", "PA", "IS"]):
            hbox = QtWidgets.QHBoxLayout()
            label = QtWidgets.QLabel(axis)

            # Axis label
            label.setFixedWidth(30)

            # Slider with mm range
            slider = QtWidgets.QSlider(Qt.Horizontal)
            slider.setMinimum(-500)
            slider.setMaximum(500)
            slider.setValue(0)
            slider.setSingleStep(1)  # 1mm per step
            slider.setPageStep(1)
            slider.setTickInterval(0)
            slider.setTracking(True)
            slider.valueChanged.connect(self._make_offset_change_handler(i))

            # Display value label
            value_label = QtWidgets.QLabel("0 mm")
            value_label.setFixedWidth(50)

            # Pack row
            hbox.addWidget(label)
            hbox.addWidget(slider)
            hbox.addWidget(value_label)
            layout.addLayout(hbox)

            # Keep references
            self.translate_sliders.append(slider)
            self.translate_labels.append(value_label)

    def _init_mouse_mode_toolbar(self, layout):
        """
        Creates toolbar for mouse interaction modes (translate, rotate, interrogation).
        Allows toggling between exclusive modes.
        """
        mouse_mode_hbox = QtWidgets.QHBoxLayout()
        mouse_mode_hbox.setSpacing(5)
        mouse_mode_hbox.setContentsMargins(5, 2, 5, 2)

        # Buttons for each mode
        self.mouse_translate_btn = QtWidgets.QPushButton()
        self.mouse_rotate_btn = QtWidgets.QPushButton()
        self.mouse_interrogation_btn = QtWidgets.QPushButton()
        self.mouse_none_btn = QtWidgets.QPushButton()

        # Tooltips
        self.mouse_translate_btn.setToolTip("Enable mouse translation mode")
        self.mouse_rotate_btn.setToolTip("Enable mouse rotation mode")
        self.mouse_interrogation_btn.setToolTip("Enable interrogation window mode (focus overlay in a square around mouse)")

        # Icon sizes
        self.mouse_translate_btn.setIconSize(QtCore.QSize(20, 20))
        self.mouse_rotate_btn.setIconSize(QtCore.QSize(20, 20))
        self.mouse_interrogation_btn.setIconSize(QtCore.QSize(20, 22))

        # Use QIcon's built-in modes for checked/unchecked states
        self.mouse_translate_btn.setCheckable(True)
        self.mouse_rotate_btn.setCheckable(True)
        self.mouse_interrogation_btn.setCheckable(True)

        # Set alternate icons for checked state using addPixmap
        translate_icon = QIcon()
        translate_icon.addPixmap(
            QPixmap(resource_path("res/images/btn-icons/translate_arrow_icon.png")), QIcon.Mode.Normal, QIcon.State.Off
        )
        translate_icon.addPixmap(
            QPixmap(resource_path("res/images/btn-icons/translate_arrow_icon_black_border.png")),
            QIcon.Mode.Normal,
            QIcon.State.On,
        )
        self.mouse_translate_btn.setIcon(translate_icon)

        rotate_icon = QIcon()
        rotate_icon.addPixmap(
            QPixmap(resource_path("res/images/btn-icons/rotate_arrow_icon.png")), QIcon.Mode.Normal, QIcon.State.Off
        )
        rotate_icon.addPixmap(
            QPixmap(resource_path("res/images/btn-icons/rotate_arrow_icon_black_border.png")),
            QIcon.Mode.Normal,
            QIcon.State.On,
        )
        self.mouse_rotate_btn.setIcon(rotate_icon)

        interrogation_icon = QIcon()
        interrogation_icon.addPixmap(
            QPixmap(resource_path("res/images/btn-icons/interrogation_window_icon.png")), QIcon.Mode.Normal, QIcon.State.Off
        )
        interrogation_icon.addPixmap(
            QPixmap(resource_path("res/images/btn-icons/interrogation_window_icon_black_border.png")),
            QIcon.Mode.Normal,
            QIcon.State.On,
        )
        self.mouse_interrogation_btn.setIcon(interrogation_icon)

        # Center buttons horizontally
        mouse_mode_hbox.addStretch(1)
        mouse_mode_hbox.addWidget(self.mouse_translate_btn)
        mouse_mode_hbox.addWidget(self.mouse_rotate_btn)
        mouse_mode_hbox.addWidget(self.mouse_interrogation_btn)
        mouse_mode_hbox.addStretch(1)

        # Insert below color pair section with spacing
        layout.insertSpacing(1, 8)
        layout.insertLayout(2, mouse_mode_hbox)

        # Make buttons mutually exclusive
        self.mouse_mode_group = QtWidgets.QButtonGroup(self)
        self.mouse_mode_group.setExclusive(True)
        self.mouse_mode_group.addButton(self.mouse_translate_btn)
        self.mouse_mode_group.addButton(self.mouse_rotate_btn)

        self.mouse_mode_group.addButton(self.mouse_interrogation_btn)

        # Track last checked for "toggle off" behavior
        self._last_checked_button = None

        def on_mouse_mode_btn_clicked(btn):
            """
            Handles mouse mode button clicks to toggle between translation, rotation, and interrogation modes.
            Updates the internal mouse mode state and triggers the mouse mode changed callback if set.
            """
            if self._last_checked_button == btn and btn.isChecked():
                # Toggle off if same button clicked twice
                self.mouse_mode_group.setExclusive(False)
                btn.setChecked(False)
                self.mouse_mode_group.setExclusive(True)
                self._last_checked_button = None
                self.mouse_mode = None
            else:
                # Otherwise set mode accordingly
                self._last_checked_button = btn
                if btn == self.mouse_translate_btn:
                    self.mouse_mode = "translate"
                elif btn == self.mouse_rotate_btn:
                    self.mouse_mode = "rotate"

                elif btn == self.mouse_interrogation_btn:
                    self.mouse_mode = "interrogation"
                elif btn == self.mouse_none_btn:
                    self.mouse_mode = None

            # Notify parent if callback set
            if self.mouse_mode_changed_callback:
                self.mouse_mode_changed_callback(self.mouse_mode)

        # Connect signals
        self.mouse_translate_btn.clicked.connect(lambda: on_mouse_mode_btn_clicked(self.mouse_translate_btn))
        self.mouse_rotate_btn.clicked.connect(lambda: on_mouse_mode_btn_clicked(self.mouse_rotate_btn))
        self.mouse_interrogation_btn.clicked.connect(lambda: on_mouse_mode_btn_clicked(self.mouse_interrogation_btn))

    def _init_rotate_section(self, layout):
        """
        Creates rotation sliders for LR, PA, and IS axes.
        Each slider controls rotation in degrees (0.1° per step).
        """
        layout.addSpacing(5)

        # Add the rotation sliders
        layout.addWidget(QtWidgets.QLabel("Rotate:"), alignment=Qt.AlignLeft)
        self.rotate_sliders = []
        self.rotate_labels = []
        self.rotation_changed_callback = None

        # Loop over the three anatomical axes
        for i, axis in enumerate(["LR", "PA", "IS"]):
            hbox = QtWidgets.QHBoxLayout()

            # Axis label
            label = QtWidgets.QLabel(axis)
            label.setFixedWidth(30)

            # Slider with degrees range
            slider = QtWidgets.QSlider(Qt.Horizontal)
            slider.setMinimum(-1800)  # -180.0 deg (in 0.1 deg steps)
            slider.setMaximum(1800)  # +180.0 deg (in 0.1 deg steps)
            slider.setValue(0)
            slider.setSingleStep(1)  # 0.1 deg per step
            slider.valueChanged.connect(self._make_rotation_change_handler(i))

            # Display value label
            value_label = QtWidgets.QLabel("0°")
            value_label.setFixedWidth(50)

            # Pack row
            hbox.addWidget(label)
            hbox.addWidget(slider)
            hbox.addWidget(value_label)
            layout.addLayout(hbox)

            # Keep references
            self.rotate_sliders.append(slider)
            self.rotate_labels.append(value_label)

    def _init_opacity_section(self, layout):
        """
        Creates an opacity slider (0–100%).
        """
        layout.addSpacing(5)
        layout.addWidget(QtWidgets.QLabel("Opacity:"), alignment=Qt.AlignLeft)

        # Setting the values and adding the widget
        self.opacity_slider = QtWidgets.QSlider(Qt.Horizontal)
        self.opacity_slider.setMinimum(0)
        self.opacity_slider.setMaximum(100)
        self.opacity_slider.setValue(50)
        layout.addWidget(self.opacity_slider)

    def _init_transform_buttons(self, layout):
        """
        Adds transform-related action buttons:
          - Reset transform
          - Save/load state
          - Show transform matrix
        """
        # Reset button
        reset_btn = QtWidgets.QPushButton("Reset Transform")
        reset_btn.setToolTip("Reset all translation and rotation to zero")
        reset_btn.clicked.connect(self.reset_transform)
        layout.addWidget(reset_btn)

        # Save button
        save_button = QtWidgets.QPushButton("Save Fusion State")
        save_button.clicked.connect(self.save_fusion_state)
        layout.addWidget(save_button)

        # Load button
        load_button = QtWidgets.QPushButton("Load Fusion State")
        load_button.clicked.connect(self.load_fusion_state)
        layout.addWidget(load_button)

        # Show matrix button
        show_matrix_btn = QtWidgets.QPushButton("Show Transform Matrix")
        show_matrix_btn.setToolTip("Show the current 4x4 transformation matrix")
        show_matrix_btn.clicked.connect(self.show_transform_matrix)
        layout.addWidget(show_matrix_btn)

    def set_mouse_mode_changed_callback(self, callback):
        """
        Allows external code to register a callback for mouse mode changes.
        Args:
            callback: A function that takes a string: "translate", "rotate", or None.
        """
        self.mouse_mode_changed_callback = callback

    def get_mouse_mode(self):
        """
        Returns the current mouse mode: "translate", "rotate", or None.
        """
        return self.mouse_mode

    def set_mouse_mode(self, mode):
        """
        Set the mouse mode programmatically.
        """
        if mode == "translate":
            self.mouse_translate_btn.setChecked(True)
            self.mouse_rotate_btn.setChecked(False)
            self.mouse_interrogation_btn.setChecked(False)
        elif mode == "rotate":
            self.mouse_translate_btn.setChecked(False)
            self.mouse_interrogation_btn.setChecked(False)
            self.mouse_rotate_btn.setChecked(True)
        elif mode == "interrogation":
            self.mouse_translate_btn.setChecked(False)
            self.mouse_interrogation_btn.setChecked(True)
            self.mouse_rotate_btn.setChecked(False)
        else:
            self.mouse_translate_btn.setChecked(False)
            self.mouse_rotate_btn.setChecked(False)
            self.mouse_interrogation_btn.setChecked(False)
        self.mouse_mode = mode
        if self.mouse_mode_changed_callback:
            self.mouse_mode_changed_callback(mode)

    def on_offset_change(self, axis_index, value):
        """
        When a slider value changes, this method collects the current x, y, z offsets and
        calls the registered offset_changed_callback with the new values.

        Args:
            axis_index: The index of the axis that was changed (0 for x, 1 for y, 2 for z).
            value: The new value of the changed slider.
        """
        self.translate_labels[axis_index].setText(f"{value} mm")
        if self.offset_changed_callback:
            x = self.translate_sliders[0].value()
            y = self.translate_sliders[1].value()
            z = self.translate_sliders[2].value()
            self.offset_changed_callback((x, y, z))
        # Update matrix dialog if open
        if self._matrix_dialog and self._get_vtk_engine_callback:
            engine = self._get_vtk_engine_callback()
            if engine is not None and hasattr(engine, "transform"):
                self._matrix_dialog.set_matrix(engine.sitk_matrix)

    def set_offset_changed_callback(self, callback):
        """
        This method allows external code to register a callback that will be
        invoked with the new (x, y, z) offset when a slider is adjusted.

        Args:
            callback: A function that takes a tuple or list representing
            the new (x, y, z) offset.
        """
        self.offset_changed_callback = callback

    def set_rotation_changed_callback(self, callback):
        """
        Allows external code to register a callback for rotation changes.
        Args:
            callback: A function that takes a tuple (rx, ry, rz) in degrees.
        """
        self.rotation_changed_callback = callback

    def set_color_pair_changed_callback(self, callback):
        """
        Allows external code to register a callback for color pair changes.
        Args:
            callback: A function that takes (fixed_color, moving_color, coloring_enabled).
        """
        self.color_pair_changed_callback = callback

    def _make_rotation_change_handler(self, idx):
        return lambda value: self.on_rotation_change(idx, value)

    def on_rotation_change(self, axis_index, value):
        """
        Called when a rotation slider value changes.
        """
        # Show value in degrees (float, 1 decimal)
        self.rotate_labels[axis_index].setText(f"{value / 10.0:.1f}°")
        if self.rotation_changed_callback:
            rx = self.rotate_sliders[0].value() / 10.0
            ry = self.rotate_sliders[1].value() / 10.0
            rz = self.rotate_sliders[2].value() / 10.0
            self.rotation_changed_callback((rx, ry, rz))
        # Update matrix dialog if open
        if self._matrix_dialog and self._get_vtk_engine_callback:
            engine = self._get_vtk_engine_callback()
            if engine is not None and hasattr(engine, "transform"):
                self._matrix_dialog.set_matrix(engine.sitk_matrix)

    def set_offsets(self, offsets):
        """
        This method updates the slider positions for the x, y, z axes without
        emitting value changed signals.

        Args:
            offsets: A tuple or list containing the new x, y, z offset values.
        """

        for i in range(3):
            self.translate_sliders[i].blockSignals(True)
            self.translate_sliders[i].setValue(int(round(offsets[i])))
            self.translate_labels[i].setText(f"{int(round(offsets[i]))} mm")
            self.translate_sliders[i].blockSignals(False)

    def reset_trans(self):
        """
        This method sets each translation slider to zero and updates the
        corresponding label to "0 mm".
        """
        for slider, label in zip(self.translate_sliders, self.translate_labels):
            slider.blockSignals(True)
            slider.setValue(0)
            label.setText("0 mm")
            slider.blockSignals(False)

    def reset_rot(self):
        """
        This method sets each rotation slider to zero.
        """
        for slider, label in zip(self.rotate_sliders, self.rotate_labels):
            slider.blockSignals(True)
            slider.setValue(0)
            label.setText("0°")
            slider.blockSignals(False)

    def reset_transform(self):
        """
        Resets both translation and rotation sliders to zero and calls callbacks.
        """
        self.reset_trans()
        self.reset_rot()
        # Call callbacks to update the views/engine
        if self.offset_changed_callback:
            x = self.translate_sliders[0].value()
            y = self.translate_sliders[1].value()
            z = self.translate_sliders[2].value()
            self.offset_changed_callback((x, y, z))
        if self.rotation_changed_callback:
            rx = self.rotate_sliders[0].value()
            ry = self.rotate_sliders[1].value()
            rz = self.rotate_sliders[2].value()
            self.rotation_changed_callback((rx, ry, rz))
        # Update matrix dialog if open
        if self._matrix_dialog and self._get_vtk_engine_callback:
            engine = self._get_vtk_engine_callback()
            if engine is not None and hasattr(engine, "transform"):
                self._matrix_dialog.set_matrix(engine.sitk_matrix)

    def _make_offset_change_handler(self, idx):
        return lambda value: self.on_offset_change(idx, value)

    def _on_color_pair_changed(self, text):
        """
        Handle changes to the color pair combo box.
        Updates the internal color state and emits a signal/callback if set.
        """
        self.fixed_color, self.moving_color, self.coloring_enabled = get_color_pair_from_text(text)

        # If a callback is set, notify external listeners (e.g., the main view/controller)
        if hasattr(self, "color_pair_changed_callback") and callable(self.color_pair_changed_callback):
            self.color_pair_changed_callback(self.fixed_color, self.moving_color, self.coloring_enabled)

    def set_get_vtk_engine_callback(self, callback):
        """
        Set a callback that returns the current VTKEngine instance.
        """
        self._get_vtk_engine_callback = callback

    def show_transform_matrix(self):
        """
        Show the transformation matrix dialog for the current VTKEngine.
        """
        if self._matrix_dialog is None:
            self._matrix_dialog = TransformMatrixDialog(self)
        # Get the VTKEngine instance from the callback
        engine = self._get_vtk_engine_callback() if self._get_vtk_engine_callback else None
        if engine is not None and hasattr(engine, "transform"):
            self._matrix_dialog.set_matrix(engine.sitk_matrix)
        self._matrix_dialog.show()
        self._matrix_dialog.raise_()
        self._matrix_dialog.activateWindow()

    def save_fusion_state(self):
        """
        Save the current fusion transform as a DICOM Spatial Registration Object (SRO).
        The SRO holds the moving to fixed transform of the pose shown, in patient coordinates, and references the
        fixed and moving images (src/Model/SpatialRegistration.py). The user is prompted
        to select the save location and filename for the DICOM file.
        Returns:
            None
        """

        vtk_engine = (
            self._get_vtk_engine_callback()
            if hasattr(self, "_get_vtk_engine_callback") and self._get_vtk_engine_callback
            else None
        )
        if vtk_engine is None:
            QMessageBox.warning(self, "Error", "No VTK engine found.")
            logging.error("No VTK engine found in save_fusion_state")
            return

        try:
            ds = self._create_spatial_registration_dicom(vtk_engine)
        except RegistrationError as e:
            logging.exception("Cannot save the fusion state")
            QMessageBox.critical(self, "Error", f"The fusion state was not saved. {e}")
            return

        moving_dir = getattr(vtk_engine, "moving_dir", None)

        initial_path = os.path.join(moving_dir, "transform.dcm") if moving_dir else "transform.dcm"
        filename, _ = QFileDialog.getSaveFileName(self, "Save Spatial Registration (SRO)", initial_path, "DICOM Files (*.dcm)")
        if filename:
            truncate_ds_fields(ds)
            ds.save_as(filename)
            saved = f"Spatial Registration (SRO) saved to {filename}"
            if caution := caution_for_other_systems(ds):
                saved += f"\n\n{caution}"
            QMessageBox.information(self, "Saved", saved)

    def _create_spatial_registration_dicom(self, vtk_engine):
        """
        The session as a DICOM Spatial Registration Object: the moving to fixed transform of what is shown, for any
        reader, and the controls in private tags, to restore the session in OnkoDICOM.

        Args:
            vtk_engine: The VTKEngine instance.

        Returns:
            pydicom FileDataset representing the SRO.

        Raises:
            RegistrationError: the registration cannot be described (e.g. no Frame of Reference in the fixed image).
        """
        registration = spatial_registration(
            vtk_engine.fixed_to_moving_lps,
            slices(PatientDictContainer().dataset or {}),
            slices(MovingDictContainer().dataset or {}),
            "Manual Fusion Spatial Registration",
        )
        file_meta = FileMetaDataset()
        file_meta.MediaStorageSOPClassUID = registration.SOPClassUID
        file_meta.MediaStorageSOPInstanceUID = registration.SOPInstanceUID
        file_meta.TransferSyntaxUID = ImplicitVRLittleEndian
        ds = FileDataset("transform.dcm", registration, file_meta=file_meta, preamble=b"\0" * 128)

        write_controls(ds, (vtk_engine._tx, vtk_engine._ty, vtk_engine._tz), (vtk_engine._rx, vtk_engine._ry, vtk_engine._rz))
        # The sliders mean a different pose in each mode, so the mode is saved with them (0x7777, 0x0022), #163
        write_true_relation(ds, bool(getattr(vtk_engine, "true_relation", False)))
        return ds

    def load_fusion_state(self):
        """
        Load a fusion transform state from a DICOM Spatial Registration Object (SRO).
        This function reads the controls from a DICOM SRO file (created by the Save Fusion State function) and
        applies them to the current fusion session.
        The user is prompted to select the DICOM file to load.
        Returns:
            None
        """

        vtk_engine = (
            self._get_vtk_engine_callback()
            if hasattr(self, "_get_vtk_engine_callback") and self._get_vtk_engine_callback
            else None
        )
        if vtk_engine is None:
            logging.error("No VTK engine found in load_fusion_state")
            return

        moving_dir = getattr(vtk_engine, "moving_dir", None)

        initial_path = moving_dir or ""
        filename, _ = QFileDialog.getOpenFileName(self, "Load Fusion State", initial_path, "DICOM Files (*.dcm)")

        if filename:
            try:
                ds = pydicom.dcmread(filename)
            except Exception as e:
                logging.error(f"Could not read DICOM file:\n{e}")
                return

            # Check for Spatial Registration Object
            if hasattr(ds, "RegistrationSequence"):
                self._extracted_from_load_fusion_state_sro(ds, np, vtk_engine, filename)
            # fallback to private tags if above failed
            elif (0x7777, 0x0020) in ds or (0x7777, 0x0021) in ds:
                self._extracted_from_load_fusion_state_sro(ds, np, vtk_engine, filename)
            else:
                logging.error(
                    "No spatial registration found in DICOM file.\nPlease select a transform.dcm file "
                    "created by the Save Fusion State function."
                )

    def _extracted_from_load_fusion_state_sro(self, ds, np, vtk_engine, filename):
        """
        Apply a loaded fusion transform from a DICOM SRO to the current session.
        Given a session saved by Save Fusion State, this method applies its controls to the VTK engine, updates the
        GUI sliders, and refreshes the fusion views.
        Args:
            ds: The loaded pydicom Dataset containing the SRO.
            np: The numpy module.
            vtk_engine: The VTKEngine instance to update.
            filename: The filename of the loaded DICOM file.
        Returns:
            None
        """
        # Import main window here to avoid circular imports
        from src.View.mainpage.MainPage import UIMainWindow

        # The controls restore the pose. The mode they were saved in: a file saved before #163 has none, and loads with it off
        try:
            translation, rotation = saved_controls(ds)
            true_relation = saved_true_relation(ds)
        except (RegistrationError, SavedTrueRelationError) as e:
            logging.exception("Cannot load fusion state from %s", filename)
            QMessageBox.critical(self, "Error", f"Cannot load the fusion state from {filename}. {e}")
            return

        main_window = next(
            (w for w in QtWidgets.QApplication.topLevelWidgets() if isinstance(w, UIMainWindow)),
            None,
        )
        if main_window is not None:
            main_window.apply_controls_to_engine(
                vtk_engine=vtk_engine,
                translation=translation,
                rotation=rotation,
                menu=self,
                true_relation=true_relation,
            )

        mw = next(
            (widget for widget in QtWidgets.QApplication.topLevelWidgets() if isinstance(widget, UIMainWindow)),
            None,
        )
        if mw is not None:
            mw.update_views()

        if threading.current_thread() is threading.main_thread():
            QMessageBox.information(self, "Loaded", f"Spatial Registration loaded from {filename}")
        else:
            logging.error(f"[INFO] Spatial Registration loaded from {filename}")
