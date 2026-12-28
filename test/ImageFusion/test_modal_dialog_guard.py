"""The gui_e2e modal-dialog guard (test/conftest.py) turns a hang into a failure.

Positive control on the case it was written for: on 24 Dec 2026 a configuration read raised SqlError while the main
window was being built, AddOnOptions showed its modal "Config file error" box, and the offscreen run waited for over
two hours.
"""

from unittest.mock import patch

import pytest
from PySide6.QtWidgets import QMessageBox

pytestmark = pytest.mark.gui_e2e


def test_a_static_dialog_fails_at_once_naming_its_text() -> None:
    with pytest.raises(AssertionError, match=r"unexpected modal QMessageBox\.critical: Title \| Body"):
        QMessageBox.critical(None, "Title", "Body")


def test_an_exec_dialog_fails_at_once_naming_its_text() -> None:
    box = QMessageBox()
    box.setWindowTitle("Title")
    box.setText("Body")
    with pytest.raises(AssertionError, match=r"unexpected modal QMessageBox\.exec: .*Body"):
        box.exec()


def test_the_config_file_error_that_hung_for_two_hours_now_fails_the_test(qapp_auto) -> None:
    """Contract: the 24 Dec hang, reproduced, ends in an immediate failure naming the dialog.

    It drives ChangeDefaultDirectory, the add-on option the main window builds and the frame the hang was in
    (AddOnOptions.create_change_default_directory_frame). Raising out of a half-built MainWindow instead leaves Qt
    objects that segfault when they are garbage-collected later in the run.
    """
    from PySide6.QtWidgets import QWidget

    from src.Model.Configuration import Configuration, SqlError
    from src.View.AddOnOptions import ChangeDefaultDirectory

    window = QWidget()
    try:
        with (
            patch.object(Configuration, "get_default_directory", side_effect=SqlError("simulated")),
            patch.object(Configuration, "set_up_config_db"),
            pytest.raises(AssertionError, match="unexpected modal QMessageBox.critical: Config file error"),
        ):
            ChangeDefaultDirectory(window)
    finally:
        window.deleteLater()


def test_a_dialog_the_test_patches_itself_is_still_allowed() -> None:
    """Contract: a test that expects a dialog patches it, and its patch wins over the guard."""
    with patch.object(QMessageBox, "information", return_value=QMessageBox.Ok):
        assert QMessageBox.information(None, "t", "x") == QMessageBox.Ok
