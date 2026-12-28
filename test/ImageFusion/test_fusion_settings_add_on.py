"""The image fusion add-on shows and saves the metric the way registration reads it (ImageFusionSettings)."""

import pytest
from PySide6.QtWidgets import QWidget

from src.Model.ImageFusionSettings import SETTINGS_VERSION
from src.View.addons.ImageFusionAddOnOption import ImageFusionOptions

OLD_SHIPPED_DEFAULTS = {
    "reg_method": "rigid",
    "metric": "mean_squares",
    "optimiser": "gradient_descent",
    "shrink_factors": [8],
    "smooth_sigmas": [10],
    "sampling_rate": 0.25,
    "final_interp": 2,
    "number_of_iterations": 50,
    "default_value": -1000,
}


@pytest.fixture
def options(qtbot):
    window = QWidget()
    qtbot.addWidget(window)
    return ImageFusionOptions(window)


def _loaded(options, settings):
    for key, value in settings.items():
        options.set_value(key, value)
    options.set_gridLayout()
    return options


def test_a_file_from_before_settings_version_2_shows_auto(options):
    assert _loaded(options, OLD_SHIPPED_DEFAULTS).metric_comboBox.currentText() == "auto"


@pytest.mark.parametrize("metric", ["correlation", "mean_squares", "mattes_mi", "joint_hist_mi", "auto"])
def test_a_version_2_file_shows_its_metric(options, metric):
    loaded = _loaded(options, {**OLD_SHIPPED_DEFAULTS, "metric": metric, "settings_version": SETTINGS_VERSION})
    assert loaded.metric_comboBox.currentText() == metric


def test_saving_writes_the_settings_version_so_a_chosen_metric_is_kept(options):
    _loaded(options, OLD_SHIPPED_DEFAULTS).metric_comboBox.setCurrentText("mean_squares")
    saved = options.get_values_from_UI()
    assert saved["metric"] == "mean_squares"
    assert saved["settings_version"] == SETTINGS_VERSION


def test_fast_mode_chooses_auto(options):
    options.set_fast_mode()
    assert options.metric_comboBox.currentText() == "auto"


@pytest.mark.parametrize(
    ("stored", "checked"), [({}, True), ({"manual_true_relation": True}, True), ({"manual_true_relation": False}, False)]
)
def test_the_manual_true_relation_checkbox_shows_the_stored_setting(options, stored, checked):
    """Contract: no key shows on (the default, #163); true and false show as stored."""
    loaded = _loaded(options, {**OLD_SHIPPED_DEFAULTS, "settings_version": SETTINGS_VERSION, **stored})
    assert loaded.manual_true_relation_checkBox.isChecked() is checked


@pytest.mark.parametrize("checked", [True, False])
def test_saving_writes_the_manual_true_relation_checkbox(options, checked):
    _loaded(options, OLD_SHIPPED_DEFAULTS).manual_true_relation_checkBox.setChecked(checked)
    assert options.get_values_from_UI()["manual_true_relation"] is checked


def test_a_stored_setting_that_is_not_a_boolean_shows_the_default_with_a_warning(options):
    loaded = _loaded(options, {**OLD_SHIPPED_DEFAULTS, "manual_true_relation": "false"})
    assert loaded.manual_true_relation_checkBox.isChecked() is True
    assert "manual_true_relation" in loaded.warning_label.text()
