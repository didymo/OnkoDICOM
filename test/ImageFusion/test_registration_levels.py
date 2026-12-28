"""Registration levels: the shipped defaults, and how a stored file's levels are read (ImageFusionSettings, #141).

Before settings version 3 the shipped levels left PET to CT registration 7.6 to 9.6 mm out. A file before version 3
holding exactly those levels never chose them and gets the new defaults; any other levels, or any version 3 file,
are kept.
"""

import json
import pathlib

import pytest
from PySide6.QtWidgets import QWidget

from src.Model import ImageFusion, ImageFusionSettings
from src.Model.MovingDictContainer import MovingDictContainer
from src.Model.PatientDictContainer import PatientDictContainer
from src.Model.ImageFusionSettings import DEFAULT_LEVELS, FAST_LEVELS, LEGACY_LEVELS, LEVEL_FIELDS, stored_levels
from src.View.addons.ImageFusionAddOnOption import ImageFusionOptions

SHIPPED = pathlib.Path(__file__).parents[2] / "data" / "json" / "imageFusion.json"

OTHER_SETTINGS = {
    "reg_method": "rigid",
    "metric": "auto",
    "optimiser": "gradient_descent",
    "final_interp": 2,
    "default_value": -1000,
}

# A value for each level field that differs from LEGACY_LEVELS.
CHANGED = {"shrink_factors": [4], "smooth_sigmas": [2], "number_of_iterations": 60, "sampling_rate": 0.5}


def _file(levels, version):
    settings = {**OTHER_SETTINGS, **levels}
    if version is not None:
        settings["settings_version"] = version
    return settings


def test_the_shipped_file_carries_the_default_levels_as_a_choice():
    shipped = json.loads(SHIPPED.read_text())
    assert shipped["settings_version"] == ImageFusionSettings.SETTINGS_VERSION == 3
    assert {field: shipped[field] for field in LEVEL_FIELDS} == DEFAULT_LEVELS
    assert stored_levels(shipped) == DEFAULT_LEVELS


def test_the_defaults_differ_from_the_old_levels_and_fast_mode_keeps_the_old_ones():
    assert DEFAULT_LEVELS != LEGACY_LEVELS
    assert FAST_LEVELS == LEGACY_LEVELS


@pytest.mark.parametrize("version", [None, 1, 2])
def test_the_old_shipped_levels_before_version_3_were_never_chosen(version):
    assert stored_levels(_file(LEGACY_LEVELS, version)) == DEFAULT_LEVELS


def test_the_old_levels_in_a_version_3_file_are_a_choice():
    assert stored_levels(_file(LEGACY_LEVELS, 3)) == LEGACY_LEVELS


@pytest.mark.parametrize("version", [None, 2, 3])
@pytest.mark.parametrize("field", LEVEL_FIELDS)
def test_any_changed_level_marks_the_levels_as_chosen(version, field):
    levels = {**LEGACY_LEVELS, field: CHANGED[field]}
    assert stored_levels(_file(levels, version)) == levels


@pytest.mark.parametrize(
    "levels",
    [
        {"shrink_factors": 8, "smooth_sigmas": 10, "number_of_iterations": 50, "sampling_rate": 0.25},
        {"shrink_factors": [8.0], "smooth_sigmas": [10.0], "number_of_iterations": 50.0, "sampling_rate": 0.25},
    ],
)
def test_the_old_levels_are_recognised_however_the_numbers_are_written(levels):
    assert stored_levels(_file(levels, 2)) == DEFAULT_LEVELS


def test_a_non_numeric_level_is_kept_as_stored():
    levels = {**LEGACY_LEVELS, "shrink_factors": ["eight"]}
    assert stored_levels(_file(levels, 2)) == levels


def test_a_missing_level_takes_its_default():
    settings = _file({**CHANGED}, 3)
    del settings["sampling_rate"]
    assert stored_levels(settings) == {**CHANGED, "sampling_rate": DEFAULT_LEVELS["sampling_rate"]}


def test_the_returned_levels_can_be_changed_without_changing_the_defaults():
    stored_levels(_file(LEGACY_LEVELS, 1))["shrink_factors"].append(99)
    stored_levels(_file(CHANGED, 3))["shrink_factors"].append(99)
    assert DEFAULT_LEVELS["shrink_factors"] == [4, 2, 1]


def test_a_version_3_file_keeps_its_metric():
    assert ImageFusionSettings.stored_metric(_file(LEGACY_LEVELS, 3) | {"metric": "mean_squares"}) == "mean_squares"


@pytest.fixture
def captured_registration(monkeypatch):
    """Replace platipy's registration with a recorder; nothing is registered."""
    calls = []

    def fake_linear_registration(image_1, image_2, **kwargs):
        calls.append(kwargs)
        return image_2, None

    monkeypatch.setattr(ImageFusion, "linear_registration", fake_linear_registration)
    return calls


def _registered_levels(monkeypatch, tmp_path, captured_registration, settings):
    path = tmp_path / "imageFusion.json"
    if settings is not None:
        path.write_text(json.dumps(settings))
    monkeypatch.setattr(ImageFusion, "data_path", lambda name: str(path))
    ImageFusion.register_images("fixed", "moving", "CT", "PT")
    (call,) = captured_registration
    return {field: call[field] for field in LEVEL_FIELDS}


@pytest.mark.parametrize(
    ("settings", "expected"),
    [
        (_file(LEGACY_LEVELS, 2), DEFAULT_LEVELS),
        (_file(LEGACY_LEVELS, 3), LEGACY_LEVELS),
        (_file(CHANGED, 1), CHANGED),
        (None, DEFAULT_LEVELS),
    ],
    ids=["old-levels-version-2", "fast-mode-version-3", "chosen-version-1", "no-settings-file"],
)
def test_register_images_passes_the_levels_it_reads(monkeypatch, tmp_path, captured_registration, settings, expected):
    assert _registered_levels(monkeypatch, tmp_path, captured_registration, settings) == expected


@pytest.fixture
def options(qtbot):
    # The add-on reads the open patient and moving image when built; start with neither, whatever ran before.
    PatientDictContainer().clear()
    MovingDictContainer().clear()
    window = QWidget()
    qtbot.addWidget(window)
    return ImageFusionOptions(window)


def _shown_levels(options, settings):
    for key, value in settings.items():
        options.set_value(key, value)
    options.set_gridLayout()
    return {
        "shrink_factors": [int(x) for x in options.shrink_factor_qLineEdit.text().split(",")],
        "smooth_sigmas": [int(x) for x in options.smooth_sigmas_qLineEdit.text().split(",")],
        "number_of_iterations": options.no_of_iterations_spinBox.value(),
        "sampling_rate": options.sampling_rate_spinBox.value(),
    }


@pytest.mark.parametrize(
    ("settings", "expected"),
    [(_file(LEGACY_LEVELS, 2), DEFAULT_LEVELS), (_file(LEGACY_LEVELS, 3), LEGACY_LEVELS), (_file(CHANGED, 2), CHANGED)],
    ids=["old-levels-version-2", "fast-mode-version-3", "chosen-version-2"],
)
def test_the_add_on_shows_the_levels_registration_will_use(options, settings, expected):
    assert _shown_levels(options, settings) == expected


def test_fast_mode_saved_from_the_add_on_is_kept(options):
    _shown_levels(options, _file(LEGACY_LEVELS, 2))
    options.set_fast_mode()
    saved = options.get_values_from_UI()
    assert {field: saved[field] for field in LEVEL_FIELDS} == FAST_LEVELS
    assert stored_levels(saved) == FAST_LEVELS
