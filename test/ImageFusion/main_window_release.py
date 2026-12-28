"""Release a test's main window and all it holds, so that memory does not grow with the number of tests.

OnkoDICOM makes one MainWindow and reuses it for each patient. The gui_e2e fixtures make one per test, and closing it
is not enough: its views, its signal connections and the add-on options still refer to it, with its pixmaps, the
fusion engine and both image volumes. That was about 0.5 GB per test, and GitHub's 16 GB runner was shut down at test
24 of 64 (run 51698536683).
"""

import gc
from unittest.mock import patch

from PySide6.QtCore import QEvent
from PySide6.QtWidgets import QApplication, QMessageBox

from src.Model.MovingDictContainer import MovingDictContainer
from src.Model.PatientDictContainer import PatientDictContainer


def release_main_window(main) -> None:
    """Close main without saving, destroy it, and drop what it and the image containers hold."""
    # A transfer modifies the RTSTRUCT, so closing would ask to save it and wait for an answer forever.
    with patch("src.Controller.GUIController.QMessageBox.information", return_value=QMessageBox.Discard):
        main.close()
    PatientDictContainer().clear()
    MovingDictContainer().clear()
    main.deleteLater()
    QApplication.sendPostedEvents(None, QEvent.Type.DeferredDelete.value)
    vars(main).clear()  # whatever still refers to the window now holds an empty shell
    gc.collect()
