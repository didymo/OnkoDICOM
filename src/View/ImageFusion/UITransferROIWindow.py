import SimpleITK as sitk
import numpy as np
import logging
from PySide6 import QtCore, QtGui
from PySide6.QtGui import Qt, QIcon, QPixmap
from PySide6.QtWidgets import (
    QGridLayout,
    QWidget,
    QLabel,
    QPushButton,
    QCheckBox,
    QHBoxLayout,
    QListWidget,
    QListWidgetItem,
    QMessageBox,
)
from platipy.imaging.registration.utils import apply_linear_transform

from src.Controller.PathHandler import resource_path
from src.Model import ROI
from src.Model.MovingDictContainer import MovingDictContainer
from src.Model.PatientDictContainer import PatientDictContainer
from src.Model.ROIContours import contours_to_mask, mask_to_contours
from src.Model.ROITransfer import fraction_outside, transform_point_set_from_dicom_struct
from src.View.ProgressWindow import ProgressWindow
from src.View.StyleSheetReader import StyleSheetReader
from src.View.util.PatientDictContainerHelper import read_dicom_image_to_sitk
from src.View.util.ProgressWindowHelper import check_interrupt_flag
from src.View.util.SaveROIHelper import generate_non_duplicated_name


class ROITransferError(Exception):
    """One ROI could not be transferred. The message completes "<ROI name>: ..." for the user."""


class UITransferROIWindow:
    def setup_ui(
        self,
        transfer_roi_window_instance,
        signal_roi_transferred_to_fixed_container,
        signal_roi_transferred_to_moving_container,
    ):
        self.patient_dict_container = PatientDictContainer()
        self.moving_dict_container = MovingDictContainer()
        self.fixed_image_initial_rois = self.patient_dict_container.get("rois")
        self.moving_image_initial_rois = self.moving_dict_container.get("rois")
        self.transfer_roi_window_instance = transfer_roi_window_instance
        self.signal_roi_transferred_to_fixed_container = signal_roi_transferred_to_fixed_container
        self.signal_roi_transferred_to_moving_container = signal_roi_transferred_to_moving_container
        self.fixed_to_moving_rois = {}
        self.moving_to_fixed_rois = {}
        self.transfer_problems = []
        self.add_suffix = True
        self.progress_window = ProgressWindow(self, QtCore.Qt.WindowTitleHint | QtCore.Qt.WindowCloseButtonHint)
        self.progress_window.setFixedSize(250, 100)
        self.progress_window.signal_loaded.connect(self.onTransferRoiFinished)
        self.progress_window.signal_error.connect(self.onTransferRoiError)

        self.init_layout()

    def retranslate_ui(self, transfer_roi_window_instance):
        _translate = QtCore.QCoreApplication.translate
        transfer_roi_window_instance.setWindowTitle(
            _translate("TransferRoiWindowInstance", "OnkoDICOM - Transfer Region of Interest")
        )
        self.add_suffix_checkbox.setText(_translate("AddSuffixCheckBox", "Add Suffix"))
        self.patient_A_label.setText(_translate("PatientAROILabel", "First Image Set ROIs"))
        self.patient_B_label.setText(_translate("PatientBROILabel", "Second Image Set ROIs"))
        self.transfer_all_rois_to_patient_B_button.setText(_translate("ROITransferToBButton", "All"))
        self.transfer_all_rois_to_patient_A_button.setText(_translate("ROITransferToAButton", "All"))
        self.save_button.setText(_translate("SaveButton", "Save"))
        self.reset_button.setText(_translate("ResetButton", "Reset"))

    def init_layout(self):
        """
        Initialize the layout for the Transfer ROI Window.
        """
        window_icon = QIcon()
        window_icon.addPixmap(QPixmap(resource_path("res/images/icon.ico")), QIcon.Normal, QIcon.Off)
        self.transfer_roi_window_instance.setObjectName("TransferRoiWindowInstance")
        self.transfer_roi_window_instance.setWindowIcon(window_icon)

        # Creating a grid layout to hold all elements
        self.transfer_roi_window_grid_layout = QGridLayout()
        self.transfer_roi_window_grid_layout.setColumnStretch(0, 1)
        self.transfer_roi_window_grid_layout.setColumnStretch(1, 1)
        self.transfer_roi_window_grid_layout.setColumnStretch(2, 1)

        self.init_patient_labels()
        self.init_transfer_arrow_buttons()
        self.init_patient_A_initial_roi_list()
        self.init_patient_B_rois_to_A_layout()
        self.init_patient_A_rois_to_B_layout()
        self.init_patient_B_initial_roi_list()
        self.init_add_suffix_checkbox()
        self.init_save_and_reset_button_layout()

        # Create a new central widget to hold the grid layout
        self.transfer_roi_window_instance_central_widget = QWidget()
        self.transfer_roi_window_instance_central_widget.setLayout(self.transfer_roi_window_grid_layout)
        self.retranslate_ui(self.transfer_roi_window_instance)
        self.transfer_roi_window_instance.setStyleSheet(StyleSheetReader().get_stylesheet())
        self.transfer_roi_window_instance.setCentralWidget(self.transfer_roi_window_instance_central_widget)
        QtCore.QMetaObject.connectSlotsByName(self.transfer_roi_window_instance)

    def init_transfer_arrow_buttons(self):
        """
        Initialize the layout for arrow buttons

        """
        self.transfer_all_rois_to_patient_B_button = QPushButton()
        self.transfer_all_rois_to_patient_B_button.setObjectName("ROITransferToBButton")

        transfer_all_rois_to_patient_B_icon = QtGui.QIcon()
        transfer_all_rois_to_patient_B_icon.addPixmap(
            QtGui.QPixmap(resource_path("res/images/btn-icons/forward_slide_icon.png")), QtGui.QIcon.Normal, QtGui.QIcon.On
        )
        self.transfer_all_rois_to_patient_B_button.setIcon(transfer_all_rois_to_patient_B_icon)
        self.transfer_all_rois_to_patient_B_button.clicked.connect(self.transfer_all_rois_to_patient_B_button_clicked)
        self.transfer_roi_window_grid_layout.addWidget(self.transfer_all_rois_to_patient_B_button, 1, 1)

        self.transfer_all_rois_to_patient_A_button = QPushButton()
        self.transfer_all_rois_to_patient_A_button.setObjectName("ROITransferToAButton")
        self.transfer_all_rois_to_patient_A_button.setMaximumWidth(100)
        transfer_all_rois_to_patient_A_icon = QtGui.QIcon()
        transfer_all_rois_to_patient_A_icon.addPixmap(
            QtGui.QPixmap(resource_path("res/images/btn-icons/backward_slide_icon.png")), QtGui.QIcon.Normal, QtGui.QIcon.On
        )
        self.transfer_all_rois_to_patient_A_button.setIcon(transfer_all_rois_to_patient_A_icon)
        self.transfer_all_rois_to_patient_A_button.clicked.connect(self.transfer_all_rois_to_patient_A_button_clicked)
        self.transfer_roi_window_grid_layout.addWidget(self.transfer_all_rois_to_patient_A_button, 2, 1)

    def transfer_all_rois_to_patient_B_button_clicked(self):
        """
        This function is triggered when the right arrow button is clicked.
        """
        self.fixed_to_moving_rois.clear()
        self.patient_A_rois_to_B_list_widget.clear()

        for i in range(0, len(self.fixed_image_initial_rois)):
            self.patient_A_initial_roi_double_clicked(self.patient_A_initial_rois_list_widget.item(i))

    def transfer_all_rois_to_patient_A_button_clicked(self):
        """
        This function is triggered when the left arrow button is clicked.
        """
        self.moving_to_fixed_rois.clear()
        self.patient_B_rois_to_A_list_widget.clear()

        for i in range(0, len(self.moving_image_initial_rois)):
            self.patient_B_initial_roi_double_clicked(self.patient_B_initial_rois_list_widget.item(i))

    def init_add_suffix_checkbox(self):
        """
        Initialize the layout for add suffix checkbox
        """
        self.add_suffix_checkbox = QCheckBox()
        self.add_suffix_checkbox.setObjectName("AddSuffixCheckBox")
        self.add_suffix_checkbox.setChecked(self.add_suffix)
        self.add_suffix_checkbox.clicked.connect(self.add_suffix_checkbox_clicked)
        self.transfer_roi_window_grid_layout.addWidget(self.add_suffix_checkbox, 3, 0)

    def init_patient_labels(self):
        """
        Initialize the layout for two patient labels
        """
        self.patient_A_label = QLabel()
        self.patient_A_label.setObjectName("PatientAROILabel")
        self.patient_A_label.setMinimumHeight(50)
        self.patient_A_label.setAlignment(Qt.AlignCenter)
        self.patient_A_label.setStyleSheet(
            "QLabel { background-color : green; color : white; font-size: 15pt; font-weight: bold;}"
        )

        self.patient_B_label = QLabel()
        self.patient_B_label.setObjectName("PatientBROILabel")
        self.patient_B_label.setMinimumHeight(50)
        self.patient_B_label.setAlignment(Qt.AlignCenter)
        self.patient_B_label.setStyleSheet(
            "QLabel { background-color : red; color : white; font-size: 15pt; font-weight: bold;}"
        )

        self.transfer_roi_window_grid_layout.addWidget(self.patient_A_label, 0, 0)
        self.transfer_roi_window_grid_layout.addWidget(self.patient_B_label, 0, 2)

    def init_save_and_reset_button_layout(self):
        """
        Initialize the layout for save and reset buttons
        """
        self.reset_and_save_buttons_layout = QHBoxLayout()
        self.reset_button = QPushButton()
        self.reset_button.setObjectName("ResetButton")
        self.reset_button.clicked.connect(self.reset_clicked)
        self.save_button = QPushButton()
        self.save_button.setObjectName("SaveButton")
        self.save_button.setDisabled(True)
        self.save_button.clicked.connect(self.transfer_roi_clicked)

        self.reset_and_save_buttons_layout.setAlignment(Qt.AlignRight)
        self.reset_and_save_buttons_layout.addWidget(self.reset_button)
        self.reset_and_save_buttons_layout.addWidget(self.save_button)

        # Create a widget to hold Reset and Save buttons
        self.reset_and_save_button_central_widget = QWidget()
        self.reset_and_save_button_central_widget.setLayout(self.reset_and_save_buttons_layout)

        self.transfer_roi_window_grid_layout.addWidget(self.reset_and_save_button_central_widget, 3, 2)

    def add_suffix_checkbox_clicked(self):
        """
        This function is triggered when the add suffix checkbox is clicked
        """
        self.add_suffix = self.add_suffix_checkbox.isChecked()

    def init_patient_B_rois_to_A_layout(self):
        """
        Initialize the layout for transfer rois from B to A container
        """
        # Create scrolling area widget to contain the content.
        self.patient_B_rois_to_A_list_widget = QListWidget(self)
        self.transfer_roi_window_grid_layout.addWidget(self.patient_B_rois_to_A_list_widget, 2, 0)
        self.patient_B_rois_to_A_list_widget.itemDoubleClicked.connect(self.patient_B_to_A_rois_double_clicked)

    def init_patient_A_rois_to_B_layout(self):
        """
        Initialize the layout for transfer rois from A to B container
        """
        self.patient_A_rois_to_B_list_widget = QListWidget(self)
        self.transfer_roi_window_grid_layout.addWidget(self.patient_A_rois_to_B_list_widget, 1, 2)
        self.patient_A_rois_to_B_list_widget.itemDoubleClicked.connect(self.patient_A_to_B_rois_double_clicked)

    def init_patient_A_initial_roi_list(self):
        """
        Initialize the layout for patient A's roi list
        """
        self.patient_A_initial_rois_list_widget = QListWidget(self)
        self.patient_A_initial_rois_list_widget.itemDoubleClicked.connect(self.patient_A_initial_roi_double_clicked)
        if not self.fixed_image_initial_rois:
            logging.warning("No fixed_image_initial_rois found when initialising list")
        for idx in self.fixed_image_initial_rois:
            roi_label = QListWidgetItem(self.fixed_image_initial_rois[idx]["name"])
            roi_label.setForeground(Qt.darkGreen)
            roi_label.setData(Qt.UserRole, self.fixed_image_initial_rois[idx])
            self.patient_A_initial_rois_list_widget.addItem(roi_label)
        self.transfer_roi_window_grid_layout.addWidget(self.patient_A_initial_rois_list_widget, 1, 0)

    def init_patient_B_initial_roi_list(self):
        """
        Initialize the layout for patient B's roi list
        """
        self.patient_B_initial_rois_list_widget = QListWidget(self)
        self.patient_B_initial_rois_list_widget.itemDoubleClicked.connect(self.patient_B_initial_roi_double_clicked)
        if not self.moving_image_initial_rois:
            logging.warning("No moving_image_initial_rois found when initialising list")
        for idx in self.moving_image_initial_rois:
            roi_label = QListWidgetItem(self.moving_image_initial_rois[idx]["name"])
            roi_label.setForeground(Qt.red)
            roi_label.setData(Qt.UserRole, self.moving_image_initial_rois[idx])

            self.patient_B_initial_rois_list_widget.addItem(roi_label)
        self.transfer_roi_window_grid_layout.addWidget(self.patient_B_initial_rois_list_widget, 2, 2)

    def patient_A_to_B_rois_double_clicked(self, item):
        """
        This function is triggered when a roi in "A to B" list is
        double-clicked.
        """
        roi_to_remove = item.data(Qt.UserRole)
        to_delete_value = roi_to_remove["name"]
        self.fixed_to_moving_rois.pop(to_delete_value)
        self.patient_A_rois_to_B_list_widget.clear()
        for key, value in self.fixed_to_moving_rois.items():
            roi_label = QListWidgetItem(value)
            roi_label.setForeground(Qt.red)
            roi_label.setData(Qt.UserRole, {"name": key})
            self.patient_A_rois_to_B_list_widget.addItem(roi_label)
        if self.transfer_list_is_empty():
            self.save_button.setDisabled(True)

    def patient_B_to_A_rois_double_clicked(self, item):
        """
        This function is triggered when a roi in "B to A" list is
        double-clicked.
        """
        roi_to_remove = item.data(Qt.UserRole)
        to_delete_value = roi_to_remove["name"]
        self.moving_to_fixed_rois.pop(to_delete_value)
        self.patient_B_rois_to_A_list_widget.clear()
        for key, value in self.moving_to_fixed_rois.items():
            roi_label = QListWidgetItem(value)
            roi_label.setForeground(Qt.red)
            roi_label.setData(Qt.UserRole, {"name": key})
            self.patient_B_rois_to_A_list_widget.addItem(roi_label)
        if self.transfer_list_is_empty():
            self.save_button.setDisabled(True)

    def patient_A_initial_roi_double_clicked(self, item):
        """
        This function is triggered when a roi in patient A's roi list is
        double-clicked.
        """
        roi_to_add = item.data(Qt.UserRole)
        transferred_roi_name = roi_to_add["name"]

        # If the clicked roi is already transferred, return
        if transferred_roi_name in self.fixed_to_moving_rois.keys():
            QMessageBox.about(self, "Transfer Failed", "Chosen ROI has already been transferred!")
            return
        # Create a set to store all current roi names in target patient
        # including both initial rois name and added roi names so far
        patient_B_initial_roi_name_list = set()

        for item in self.fixed_to_moving_rois.values():
            patient_B_initial_roi_name_list.add(item)
        for idx in self.moving_image_initial_rois:
            patient_B_initial_roi_name_list.add(self.moving_image_initial_rois[idx]["name"])

        # Check if clicked roi name has duplicate
        # in patient B's initial roi names list
        if transferred_roi_name in patient_B_initial_roi_name_list:
            if self.add_suffix:
                transferred_roi_name = generate_non_duplicated_name(transferred_roi_name, patient_B_initial_roi_name_list)
            else:
                QMessageBox.about(self, "Transfer Failed", "Duplicated ROI name. Please consider adding suffix.")
                return

        # Add clicked roi to transferred list
        self.fixed_to_moving_rois[roi_to_add["name"]] = transferred_roi_name
        roi_label = QListWidgetItem(transferred_roi_name)
        roi_label.setForeground(Qt.red)
        roi_label.setData(Qt.UserRole, roi_to_add)
        self.patient_A_rois_to_B_list_widget.addItem(roi_label)
        self.save_button.setDisabled(False)

    def patient_B_initial_roi_double_clicked(self, item):
        """
        This function is triggered when a roi in patient B's roi list is
        double-clicked.
        """
        roi_to_add = item.data(Qt.UserRole)
        transferred_roi_name = roi_to_add["name"]

        # If the clicked roi is already transferred, return
        if transferred_roi_name in self.moving_to_fixed_rois.keys():
            QMessageBox.about(self, "Transfer Failed", "Chosen ROI has already been transferred!")
            return

        # Create a set to store all current roi names in target patient
        # including both initial rois name and added roi names so far
        patient_A_current_roi_name_list = set()

        for item in self.moving_to_fixed_rois.values():
            patient_A_current_roi_name_list.add(item)

        for idx in self.fixed_image_initial_rois:
            patient_A_current_roi_name_list.add(self.fixed_image_initial_rois[idx]["name"])

        # Check if clicked roi name has duplicate in
        # target patient's roi names list
        if transferred_roi_name in patient_A_current_roi_name_list:
            # if add suffix is ticked, iteratively try adding suffix
            # from _A to _Z, stop when no duplicate found
            if self.add_suffix:
                transferred_roi_name = generate_non_duplicated_name(transferred_roi_name, patient_A_current_roi_name_list)
            else:
                QMessageBox.about(self, "Transfer Failed", "Duplicated ROI name. Please consider adding suffix.")
                return

        # Add clicked roi to transferred list
        self.moving_to_fixed_rois[roi_to_add["name"]] = transferred_roi_name
        roi_label = QListWidgetItem(transferred_roi_name)
        roi_label.setForeground(Qt.red)
        roi_label.setData(Qt.UserRole, roi_to_add)
        self.patient_B_rois_to_A_list_widget.addItem(roi_label)
        self.save_button.setDisabled(False)

    def reset_clicked(self):
        """
        This function is triggered when reset button is clicked.
        """
        self.fixed_to_moving_rois.clear()
        self.moving_to_fixed_rois.clear()
        self.patient_A_rois_to_B_list_widget.clear()
        self.patient_B_rois_to_A_list_widget.clear()
        self.save_button.setDisabled(True)

    def transfer_list_is_empty(self):
        """
        This function is to check if the transfer list is empty
        """
        return len(self.fixed_to_moving_rois) == 0 and len(self.moving_to_fixed_rois) == 0

    def save_clicked(self, interrupt_flag, progress_callback):
        """
        This function is triggered when the save button is clicked. It contains
        all steps in the ROI transferring process.

        :param interrupt_flag: interrupt flag to stop process
        :param progress_callback: signal that receives the current
                                  progress of the loading.
        :return: True when the transfer ran to its end, with anything that was not transferred listed in
            self.transfer_problems; False when the user cancelled it.
        :raises Exception: the transfer could not run. The progress window reports it (onTransferRoiError).
        """
        self.transfer_problems = []
        try:
            progress_callback.emit(("Fetching image sets", 0))

            # check if interrupt flag is set
            if not check_interrupt_flag(interrupt_flag):
                return False

            rtss = self.patient_dict_container.get("dataset_rtss")

            # get sitk for the fixed image
            dicom_image = read_dicom_image_to_sitk(self.patient_dict_container.filepaths)

            if not check_interrupt_flag(interrupt_flag):
                return False

            # get array of roi indexes from sitk images
            fixed_problems, moving_problems = {}, {}
            rois_images_fixed = transform_point_set_from_dicom_struct(
                dicom_image,
                rtss,
                self._normalize_keys(self.fixed_to_moving_rois.keys()),
                spacing_override=None,
                interrupt_flag=interrupt_flag,
                problems=fixed_problems,
            )

            moving_rtss = self.moving_dict_container.get("dataset_rtss")

            if not check_interrupt_flag(interrupt_flag):
                return False

            # get sitk for the moving image
            moving_dicom_image = read_dicom_image_to_sitk(self.moving_dict_container.filepaths)

            if not check_interrupt_flag(interrupt_flag):
                return False

            # get array of roi indexes from sitk images
            progress_callback.emit(("Retrieving ROIs from \nboth image sets", 20))

            # check if interrupt flag is set
            if not check_interrupt_flag(interrupt_flag):
                return False

            if moving_rtss:
                rois_images_moving = transform_point_set_from_dicom_struct(
                    moving_dicom_image,
                    moving_rtss,
                    self._normalize_keys(self.moving_to_fixed_rois.keys()),
                    spacing_override=None,
                    interrupt_flag=interrupt_flag,
                    problems=moving_problems,
                )

            else:
                rois_images_moving = ([], [])

            if not check_interrupt_flag(interrupt_flag):
                return False

            # Both transforms before anything is saved, so that a failure here leaves both image sets as they were.
            # None (no registration) is reported for each ROI.
            tfm = self.moving_dict_container.get("tfm")
            inv_tfm = tfm.GetInverse() if tfm is not None and self.fixed_to_moving_rois else None

            # Check if there are any ROIs to process ---
            if not self.moving_to_fixed_rois and not self.fixed_to_moving_rois:
                progress_callback.emit(("No ROIs selected for transfer.", 90))
                return True

            progress_callback.emit(("Transfering ROIs from moving \nto fixed image set", 40))

            # check if interrupt flag is set
            if not check_interrupt_flag(interrupt_flag):
                return False

            # transform roi from moving_dict to fixed_dict
            if self.moving_to_fixed_rois:
                self.transfer_rois(
                    self.moving_to_fixed_rois,
                    tfm,
                    dicom_image,
                    rois_images_moving,
                    self.patient_dict_container,
                    moving_problems,
                )

            progress_callback.emit(("Transfering ROIs from fixed \nto moving image set", 60))

            if not check_interrupt_flag(interrupt_flag):
                return False

            # transform roi from fixed_dict to moving_dict
            if self.fixed_to_moving_rois:
                self.transfer_rois(
                    self.fixed_to_moving_rois,
                    inv_tfm,
                    moving_dicom_image,
                    rois_images_fixed,
                    self.moving_dict_container,
                    fixed_problems,
                )

            progress_callback.emit(("Saving ROIs to RTSS", 80))

            # check if interrupt flag is set
            if not check_interrupt_flag(interrupt_flag):
                return False

            progress_callback.emit(("Reloading window", 90))
            return True

        except Exception:
            logging.exception("ROI transfer failed")
            raise

    def transfer_roi_clicked(self):
        """
        telling progress window to start ROI transfer
        """
        self.progress_window.start(self.save_clicked)

    def onTransferRoiError(self, exception):
        """
        This function is triggered when there is an error in the
        ROI transferring process.

        :param exception: the worker's (type, exception, traceback)
        """
        logging.error(f"ROI transfer error: {exception}")
        QMessageBox.about(
            self.progress_window,
            "Unable to transfer ROIs",
            f"No ROIs were transferred: {exception[1]}\n\nPlease check your image set and ROI data.",
        )
        self.progress_window.close()

    def onTransferRoiFinished(self, result):
        """
        This function is triggered when ROI transferring process is finished.
        """
        # emit changed dataset to structure_modified function and
        # auto_save_roi function
        if result[0] is True:
            if len(self.fixed_to_moving_rois) > 0:
                self.signal_roi_transferred_to_moving_container.emit(
                    (self.moving_dict_container.get("dataset_rtss"), {"transfer": None})
                )
            if len(self.moving_to_fixed_rois) > 0:
                self.signal_roi_transferred_to_fixed_container.emit(
                    (self.patient_dict_container.get("dataset_rtss"), {"transfer": None})
                )
            self.progress_window.close()
            if self.transfer_problems:
                QMessageBox.warning(
                    self.transfer_roi_window_instance,
                    "Not everything was transferred",
                    "Check these ROIs before using them:\n\n" + "\n".join(self.transfer_problems),
                )
            else:
                QMessageBox.about(self.transfer_roi_window_instance, "Saved", "ROIs are successfully transferred!")
        else:
            QMessageBox.about(self.transfer_roi_window_instance, "Cancelled", "ROIs Transfer is cancelled.")
        self.closeWindow()

    def transfer_rois(
        self, transfer_dict, tfm, reference_image, original_roi_list, patient_dict_container, source_problems=None
    ):
        """
        Converting (transferring) ROIs from one image set to another and save
        the transferred rois to rtss. An ROI that fails is added to self.transfer_problems, with why, and the others
        are still transferred.
        :param transfer_dict: dictionary of rois to be transfer.
        key is original roi names, value is the name after transferred.
        :param original_roi_list: tuple of sitk rois from the base image.
        :param tfm: the transform matrix for transferring rois
        :param reference_image: the reference (base) image
        :param patient_dict_container: container of the transfer image set.
        :param source_problems: what transform_point_set_from_dicom_struct found wrong, by structure name

        """
        for roi_name, new_roi_name in transfer_dict.items():
            source_problem = (source_problems or {}).get(self._normalize_keys([roi_name])[0])
            try:
                missing = self._transfer_roi(
                    roi_name, new_roi_name, tfm, reference_image, original_roi_list, patient_dict_container, source_problem
                )
            except ROITransferError as e:
                logging.error(f"ROI '{roi_name}' was not transferred: {e}")
                self.transfer_problems.append(f"{roi_name}: not transferred. {e}")
            except Exception as e:
                logging.exception(f"ROI '{roi_name}' was not transferred")
                self.transfer_problems.append(f"{roi_name}: not transferred. {type(e).__name__}: {e}")
            else:
                if missing:
                    logging.warning(f"ROI '{roi_name}' was transferred incomplete: {missing}")
                    self.transfer_problems.append(f"{roi_name}: transferred, but part is missing. {' '.join(missing)}")

    def _transfer_roi(
        self, roi_name, new_roi_name, tfm, reference_image, original_roi_list, patient_dict_container, source_problem
    ):
        """
        Transfer one ROI and save it as new_roi_name. The parameters are those of transfer_rois.

        :return: list of sentences saying what part of it is missing; empty when all of it was transferred.
        :raises ROITransferError: it cannot be transferred.
        """
        if tfm is None:
            # Without a transform the ROI would be copied across as if the two images were already aligned
            raise ROITransferError("There is no registration between the two images.")
        masks, names = original_roi_list
        # The exact name: "PTV" and "ptv" are two ROIs
        name = self._normalize_keys([roi_name])[0]
        if name not in names:
            raise ROITransferError(source_problem or "It is not in its own structure set.")
        mask = masks[names.index(name)]
        missing = [source_problem] if source_problem else []

        outside = fraction_outside(mask, tfm, reference_image)
        moved = apply_linear_transform(input_image=mask, transform=tfm, reference_image=reference_image, is_structure=True)
        voxels = np.transpose(sitk.GetArrayViewFromImage(moved).nonzero())
        if len(voxels) == 0:
            empty = np.count_nonzero(sitk.GetArrayViewFromImage(mask)) == 0
            raise ROITransferError(
                source_problem if empty and source_problem else "No part of it lies inside the other image."
            )
        if outside > 0:
            percent = f"{outside:.0%}" if outside >= 0.01 else "Less than 1%"
            missing.append(f"{percent} of it lies outside the other image.")
        too_small, slices = self.save_roi_to_patient_dict_container(voxels, new_roi_name, patient_dict_container)
        if too_small:
            missing.append(f"{too_small} voxel(s) on {slices} slice(s) are in pieces too small to outline.")
        return missing

    def save_roi_to_patient_dict_container(self, voxels, roi_name, patient_dict_container):
        """
        Save the transferred ROI to the corresponding rtss.

        :param voxels: np array of the ROI's voxels, each (slice, row, column) in the reference image, which
            read_dicom_image_to_sitk builds from the container's filepaths in index order, so slice k is dataset[k].
        :param roi_name: name of the ROI to be saved
        :param patient_dict_container: container of the transfer image set.
        :return: (voxels, slices): how many voxels are not in the saved contours, and on how many slices. They are in
            pieces that enclose no area.
        :raises ROITransferError: no contour could be made on any slice.

        """
        rois_to_save, too_small, slices = {}, 0, 0
        for key in np.unique(voxels[:, 0]).tolist():
            image = patient_dict_container.dataset[key]
            mask = np.zeros((image.Rows, image.Columns), dtype=bool)
            on_slice = voxels[voxels[:, 0] == key]
            mask[on_slice[:, 1], on_slice[:, 2]] = True
            contours = mask_to_contours(mask)
            if contours:
                rois_to_save[key] = {"ds": image, "coords": contours}
            saved = contours_to_mask([(np.array(contour), "CLOSED_PLANAR") for contour in contours], mask.shape)
            lost = int((mask & ~saved).sum())
            too_small += lost
            slices += lost > 0
        if not rois_to_save:
            raise ROITransferError("It is too small to outline on the other image.")

        roi_list = ROI.convert_hull_list_to_contours_data(rois_to_save, patient_dict_container)
        owner = "MOVING" if isinstance(patient_dict_container, MovingDictContainer) else "PATIENT"
        new_rtss = ROI.create_roi(patient_dict_container.get("dataset_rtss"), roi_name, roi_list, rtss_owner=owner)
        patient_dict_container.set("dataset_rtss", new_rtss)
        patient_dict_container.set("rtss_modified", True)
        return too_small, slices

    def closeWindow(self):
        """
        function to close transfer roi window
        """
        self.close()

    def _normalize_keys(self, keys):
        """
        Normalizes a list of ROI names by replacing spaces with underscores.
        This function is used to standardize ROI names for consistent matching and processing.
        """
        return ["_".join(k.split()) for k in keys]
