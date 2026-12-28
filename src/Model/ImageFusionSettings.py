"""What a stored imageFusion.json means for the registration metric and levels.

Every install holds a copy of the shipped data/json/imageFusion.json in ~/.OnkoDICOM/data, made once and never
overwritten (Configuration.copy_data_folder). A file can't show whether a value was chosen or merely copied, so the
file's "settings_version" says which of its values are choices:

- Version 1 (no field): neither the metric nor the levels were chosen. Until version 2 the shipped file said
  "mean_squares", which suits CT on CT only, so the metric is read as "auto".
- Version 2: the metric is a choice. The levels were still the shipped ones, unless someone changed them.
- Version 3: the levels are a choice as well.

Before version 3 the shipped levels (one level, shrink 8, smoothing 10 mm, 50 iterations, sampling 0.25) left PET to
CT registration 7.6 to 9.6 mm out (#141). A file before version 3 whose levels are exactly those is read as never
having chosen them, and gets the new defaults. Anyone who chose exactly those values through the add-on before
version 3 gets the new defaults too: a file can't tell them apart. Fast Mode writes those values under version 3, and
a version 3 file is kept as stored.

Saving from the image fusion add-on writes the current version, and from then on the stored values are kept.
"""

import copy
import json
from pathlib import Path

# The metric setting that means "choose from the two images' modalities" (ImageFusion.default_metric).
AUTO_METRIC = "auto"

# Version 3: the stored levels are a choice. Files without the field are version 1.
SETTINGS_VERSION = 3

# The settings that make up the registration's levels and work per level.
LEVEL_FIELDS = ("shrink_factors", "smooth_sigmas", "number_of_iterations", "sampling_rate")

# The levels shipped before version 3. Fast Mode still sets these: they take about 0.2 s on PET to CT.
LEGACY_LEVELS = {"shrink_factors": [8], "smooth_sigmas": [10], "number_of_iterations": 50, "sampling_rate": 0.25}
FAST_LEVELS = LEGACY_LEVELS

# The default levels from version 3. On PET to CT they recover a known 5° / 10 mm or 10° / 20 mm displacement to
# 3.8-4.6 mm (three runs each), against 7.6 and 9.6 mm with LEGACY_LEVELS, in 2.4-8 s (#141).
DEFAULT_LEVELS = {"shrink_factors": [4, 2, 1], "smooth_sigmas": [4, 2, 0], "number_of_iterations": 100, "sampling_rate": 0.25}


def _version(settings):
    return settings.get("settings_version", 1)


def stored_metric(settings):
    """
    The metric a stored settings dict asks for: its "metric" if the file is version 2 or later, otherwise "auto".

    Args:
        settings (dict): the contents of imageFusion.json
    Return:
        str: "auto" or a platipy linear_registration metric name
    """
    if _version(settings) < 2:
        return AUTO_METRIC
    return settings.get("metric", AUTO_METRIC)


def _normalised(value):
    """A level value as a tuple of floats, so [8], 8 and 8.0 compare equal. None if it isn't numeric."""
    values = value if isinstance(value, (list, tuple)) else [value]
    try:
        return tuple(float(v) for v in values)
    except (TypeError, ValueError):
        return None


def _is_legacy(levels):
    return all(_normalised(levels[field]) == _normalised(LEGACY_LEVELS[field]) for field in LEVEL_FIELDS)


def stored_levels(settings):
    """
    The levels a stored settings dict asks for. A file before version 3 holding exactly the old shipped levels never
    chose them, and gets DEFAULT_LEVELS. A missing field takes its default.

    Args:
        settings (dict): the contents of imageFusion.json
    Return:
        dict: shrink_factors, smooth_sigmas, number_of_iterations and sampling_rate
    """
    levels = {field: copy.deepcopy(settings.get(field, DEFAULT_LEVELS[field])) for field in LEVEL_FIELDS}
    if _version(settings) < 3 and _is_legacy(levels):
        return copy.deepcopy(DEFAULT_LEVELS)
    return levels


# Manual fusion: at zero offset, show the true DICOM relation (a fixed patient point over the same moving patient
# point). Off, the first voxels coincide, the behaviour before #163. A file without the key means on (Stuart, 24 Dec).
MANUAL_TRUE_RELATION = "manual_true_relation"
MANUAL_TRUE_RELATION_DEFAULT = True


class ManualTrueRelationSettingError(ValueError):
    """imageFusion.json holds a manual_true_relation that is not true or false."""

    def __init__(self, value):
        super().__init__(f'imageFusion.json "{MANUAL_TRUE_RELATION}" must be true or false, not {value!r}')
        self.value = value


def stored_manual_true_relation(settings):
    """
    Whether a stored settings dict asks manual fusion to show the true DICOM relation. Absent means the default, on.

    Args:
        settings (dict): the contents of imageFusion.json
    Return:
        bool
    Raises:
        ManualTrueRelationSettingError: the value is present and not a JSON boolean.
    """
    value = settings.get(MANUAL_TRUE_RELATION, MANUAL_TRUE_RELATION_DEFAULT)
    if not isinstance(value, bool):
        raise ManualTrueRelationSettingError(value)
    return value


def read_manual_true_relation(path):
    """
    The manual_true_relation setting of the imageFusion.json at ``path``; the default (on) if there is no file.

    Args:
        path (str | os.PathLike): the imageFusion.json to read
    Return:
        bool
    Raises:
        ManualTrueRelationSettingError: the stored value is not a JSON boolean.
        json.JSONDecodeError: the file is not JSON.
    """
    file = Path(path)
    if not file.exists():
        return MANUAL_TRUE_RELATION_DEFAULT
    with file.open() as stream:
        return stored_manual_true_relation(json.load(stream))
