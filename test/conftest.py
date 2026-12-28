import os
import sys
import shutil
import sqlite3
from pathlib import Path
import pytest
from PySide6.QtWidgets import QApplication, QMessageBox
from PySide6.QtCore import qInstallMessageHandler
import traceback
import faulthandler, sys, threading

from src.Model.Configuration import Configuration


def qt_message_handler(msg_type, context, message):
    print(f"Qt Message - Type: {msg_type}")
    print(f"Context: {context}")
    print(f"Message: {message}")
    print(f"Stack trace: {traceback.format_stack()}")


@pytest.fixture(scope="module", autouse=True)
def init_config(request):
    configuration = Configuration("TestConfig.db")
    db_file_path = Path(os.environ["USER_ONKODICOM_HIDDEN"]).joinpath("TestConfig.db")
    configuration.set_db_file_path(db_file_path)
    connection = sqlite3.connect(db_file_path)
    configuration.update_default_directory(Path.cwd().joinpath("test", "testdata"))

    def tear_down():
        connection.close()
        if os.path.isfile(db_file_path):
            os.remove(db_file_path)

    request.addfinalizer(tear_down)
    return connection


@pytest.fixture(scope="session", autouse=True)
def qapp_auto():
    app = QApplication(sys.argv)
    qInstallMessageHandler(qt_message_handler)
    yield app
    app.processEvents()
    app.quit()


REPO_ROOT = Path(__file__).resolve().parent.parent
# Directories the tests change in place: test_merge_rtss rewrites the RTSS in
# test/testdata, the batch tests rewrite test/batchtestdata and delete the
# tracked data/csv/dvh_data.csv and pyradiomics_data.csv.
MUTABLE_DIRS = ("test/testdata", "test/batchtestdata", "data/csv")


def restore_dir(saved, target):
    """
    Put the directory saved back at target, replacing what is there.

    The copy is made beside target first, and target is replaced only once it
    is complete, so a copy that fails or is interrupted leaves target as it
    was. On failure the error names saved, which is not removed.
    """
    saved = Path(saved)
    target = Path(target)
    staging = target.with_name(f".{target.name}.restoring")
    old = target.with_name(f".{target.name}.replaced")
    # A leftover old copy is data an earlier restore failed to put back, and
    # its error said it is there (data/csv can hold real patient identifiers).
    # Never delete it: a person decides.
    if old.exists():
        raise RuntimeError(
            f"{old} is left from an earlier restore that failed, and may be the "
            f"only copy of what was in {target}. Nothing restored; the snapshot "
            f"is kept in {saved}. Move {old} back or remove it, then run again."
        )
    try:
        # A leftover staging copy is only a partial copy of a snapshot.
        if staging.exists():
            shutil.rmtree(staging)
        shutil.copytree(saved, staging, symlinks=True)
        if target.exists():
            target.rename(old)
        staging.rename(target)
        if old.exists():
            shutil.rmtree(old)
    except OSError as error:
        raise RuntimeError(
            f"could not restore {target}; the snapshot is kept in {saved}"
            + (f", and the data that was there is in {old}" if old.exists() else "")
        ) from error


@pytest.fixture(scope="session", autouse=True)
def restore_mutable_dirs(tmp_path_factory):
    """
    Snapshot the directories the tests change, and put them back when the
    session ends, so a second local run starts from the same data as the
    first. A copy per test would cost ~185 MB for each of ~270 tests.
    A session that is killed restores nothing.
    """
    snapshot = tmp_path_factory.mktemp("mutable_dirs")
    saved = []
    for rel in MUTABLE_DIRS:
        target = REPO_ROOT / rel
        if target.is_symlink():
            raise RuntimeError(
                f"{target} is a symbolic link; the restore would replace what it points at. Use a real directory."
            )
        if target.is_dir():
            shutil.copytree(target, snapshot / rel, symlinks=True)
            saved.append(rel)
    yield
    for rel in saved:
        target = REPO_ROOT / rel
        if target.is_symlink():
            raise RuntimeError(
                f"{target} became a symbolic link during the session; not restored. The snapshot is in {snapshot / rel}."
            )
        restore_dir(snapshot / rel, target)
    # data/csv/patientHash.csv can hold real identifier-to-hash pairs (Anon.py
    # appends to it), and pytest keeps old base temp directories, so no copy
    # is left behind once the restore has succeeded.
    shutil.rmtree(snapshot)


def pytest_configure(config):
    """Configure pytest with settings that may help prevent segfaults"""
    config.option.tb_locals = False  # Disable locals in tracebacks
    config.option.showlocals = False  # Disable showing locals in output


@pytest.fixture(autouse=True)
def cleanup_after_test():
    """Cleanup after each test"""
    yield
    import gc

    gc.collect()


# --- gui_e2e: no unexpected modal dialogs ---------------------------------------------------------------
# Guards for the GUI end-to-end tests (marker gui_e2e).
#
# A modal QMessageBox shown by the code under test waits for a click that never comes, so an offscreen run hangs with
# no output until something outside kills it. On 24 Dec 2026 one sat for over two hours in AddOnOptions' "Config file
# error" box. Under gui_e2e, every QMessageBox static dialog and QMessageBox.exec therefore fails the test at once,
# naming the dialog and its text. A test that expects a dialog patches it itself (for example
# ``patch("src.Controller.GUIController.QMessageBox.information", ...)``); its patch sits on top of this one.

_STATIC_DIALOGS = ("critical", "warning", "information", "question", "about")


class UnexpectedModalDialogError(AssertionError):
    """The code under test opened a modal dialog that the test did not expect."""

    def __init__(self, kind: str, args: tuple) -> None:
        texts = [str(a) for a in args if isinstance(a, str)]
        super().__init__(f"unexpected modal QMessageBox.{kind}: {' | '.join(texts) or '(no text)'}")


def _refuse(kind: str):
    def refuse(*args, **kwargs):
        if kind == "exec" and args and isinstance(args[0], QMessageBox):
            box = args[0]
            raise UnexpectedModalDialogError("exec", (box.windowTitle(), box.text()))
        raise UnexpectedModalDialogError(kind, args + tuple(kwargs.values()))

    return refuse


@pytest.fixture(autouse=True)
def no_unexpected_modal_dialogs(request, monkeypatch):
    """Under gui_e2e, turn an unexpected modal QMessageBox into an immediate failure instead of a hang."""
    if request.node.get_closest_marker("gui_e2e") is None:
        yield
        return
    for kind in _STATIC_DIALOGS:
        monkeypatch.setattr(QMessageBox, kind, staticmethod(_refuse(kind)))
    monkeypatch.setattr(QMessageBox, "exec", _refuse("exec"))
    yield


@pytest.fixture(autouse=True)
def stop_before_the_runner_is_out_of_memory(request):
    """With ONKODICOM_TEST_MEMORY_LIMIT_GB set (gui-e2e.yml), stop the run at the first test that ends with the peak
    memory above it, naming the test. A GitHub runner that runs out is shut down with no failed test and no mention of
    memory (run 51698536683). Each test releases what it holds (test/ImageFusion/main_window_release.py)."""
    yield
    limit = float(os.environ.get("ONKODICOM_TEST_MEMORY_LIMIT_GB") or 0)
    if limit:
        import resource  # not on Windows, where no job sets the limit

        peak = resource.getrusage(resource.RUSAGE_SELF).ru_maxrss * (1 if sys.platform == "darwin" else 1024) / 2**30
        if peak > limit:
            pytest.exit(f"peak memory {peak:.1f} GB is over the {limit:g} GB limit after {request.node.nodeid}", returncode=1)
