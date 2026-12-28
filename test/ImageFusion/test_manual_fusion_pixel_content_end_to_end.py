"""Manual fusion shows the right PIXELS where the geometry says (#163).

Every geometry contract in test_manual_fusion_geometry_end_to_end.py maps voxel indices to patient coordinates.
None of them looks at what the images hold, so none would notice if vtkDICOMImageReader stacked the slices in a
different order from image_stack_sort, or if the vtkImageFlip left VTK row j holding some other DICOM row. These
contracts read the pixels:

1. The moving reader's scalar at VTK (column i, row j, slice k) is the stored pixel of the k-th slice of the
   series, at row j and column i, rescaled (vtkDICOMImageReader applies RescaleSlope and RescaleIntercept:
   measured on 24 Dec, the test CT reads stored + (-1024)).
2. With the true relation, no offset and nearest-neighbour interpolation, the overlay at each fixed voxel the moving
   copy covers holds the fixed image's own value at that patient point less the copy's shift: the same anatomy,
   however the copy is stored.
3. Real data (see test_manual_fusion_real_data_end_to_end.py for the source and its citation): the AX MR fused with
   itself shows the fixed image exactly. Its InstanceNumbers run opposite to the stack sort (42 down to 1), so a
   reader that stacked by InstanceNumber would fail here.
"""

import numpy as np
import pytest
from vtkmodules.util import numpy_support

from test_manual_fusion_geometry_end_to_end import SHIFT_LPS, manual  # noqa: F401 (fixture)
from test_manual_fusion_real_data_end_to_end import AX_MR, real  # noqa: F401 (fixture)

SAMPLES = 400
OVERLAY_SAMPLES = 20000
# Pearson correlation the overlay must reach where the copy was resampled when it was written, so equality is not
# possible: "binned" (2x2 means) and "oblique" (linearly resampled onto a tilted grid). Measured on 24 Dec: binned
# 0.9931, oblique 0.9956. With the moving reader's rows flipped the wrong way: 0.6038 and 0.4091; with its slices
# reversed: 0.6702 and 0.4356. 0.98 is below every correct reading and far above every wrong one.
MIN_CORRELATION = 0.98

pytestmark = [
    pytest.mark.gui_e2e,
    pytest.mark.filterwarnings("ignore:the matrix subclass is not the recommended way:PendingDeprecationWarning"),
]


def _volume(image) -> np.ndarray:
    """A VTK image's scalars as a (slice, row, column) array."""
    columns, rows, slices = image.GetDimensions()
    return numpy_support.vtk_to_numpy(image.GetPointData().GetScalars()).reshape(slices, rows, columns)


def _reader_matches_files(engine, moving) -> None:
    keys = sorted(key for key in moving.dataset if isinstance(key, int))
    volume = _volume(engine.moving_reader.GetOutput())
    assert volume.shape[0] == len(keys)
    rng = np.random.default_rng(163)
    pixels = {}
    for _ in range(SAMPLES):
        k = int(rng.integers(len(keys)))
        if k not in pixels:
            ds = moving.dataset[keys[k]]
            stored = ds.pixel_array.astype(np.float64)
            pixels[k] = stored * float(ds.get("RescaleSlope", 1)) + float(ds.get("RescaleIntercept", 0))
        j, i = int(rng.integers(volume.shape[1])), int(rng.integers(volume.shape[2]))
        assert volume[k, j, i] == pixels[k][j, i], (
            f"VTK voxel ({i}, {j}, {k}) holds {volume[k, j, i]}, the file {pixels[k][j, i]}"
        )


@pytest.mark.parametrize(
    "manual",
    [(v, True) for v in ("plain", "reversed_rows", "reversed_slice_order")],
    indirect=True,
    ids=["plain", "reversed_rows", "reversed_slice_order"],
)
def test_the_reader_holds_each_slice_of_the_series_in_stack_order(manual) -> None:
    """Contract: moving reader voxel (i, j, k) is slice k's pixel at row j, column i (rescaled)."""
    engine, _, moving = manual
    _reader_matches_files(engine, moving)


@pytest.mark.parametrize("real", [(AX_MR, AX_MR, True)], indirect=True, ids=["ax_mr"])
def test_the_reader_holds_each_slice_of_a_real_series_in_stack_order(real) -> None:
    """Contract: as above, for a real series whose InstanceNumbers run opposite to the stack sort."""
    engine, _, moving = real
    _reader_matches_files(engine, moving)


def _overlay_against_fixed(engine) -> tuple[np.ndarray, np.ndarray, np.ndarray]:
    """At random fixed voxels the copy covers: the overlay's value, and the fixed image's value at the same patient
    point less SHIFT_LPS (the anatomy the copy holds there). Nearest-neighbour, true relation, no offset."""
    engine.set_interpolation_linear(False)
    engine.set_translation(0, 0, 0)
    engine.set_rotation_deg(0, 0, 0)
    engine.reslice3d.Update()
    overlay = _volume(engine.reslice3d.GetOutput())
    fixed = _volume(engine.fixed_reader.GetOutput())
    moving_image = engine.moving_reader.GetOutput()
    moving_upper = np.array(moving_image.GetDimensions()) - 1
    m = engine.transform.GetMatrix()
    axes = np.array([[m.GetElement(r, c) for c in range(4)] for r in range(4)])
    origin, spacing = np.array(engine.reslice3d.GetOutputOrigin()), np.array(engine.reslice3d.GetOutputSpacing())
    to_moving_voxel = (
        np.diag(list(1.0 / np.array(moving_image.GetSpacing())) + [1.0])
        @ np.vstack([np.hstack([np.eye(3), -np.array(moving_image.GetOrigin())[:, None]]), [0, 0, 0, 1]])
        @ axes
    )
    fixed_lps = engine._fixed_lps
    unshift = np.linalg.inv(fixed_lps) @ np.vstack([np.hstack([np.eye(3), -SHIFT_LPS[:, None]]), [0, 0, 0, 1]]) @ fixed_lps
    rng = np.random.default_rng(163)
    shape = np.array(overlay.shape[::-1])  # (columns, rows, slices)
    voxels = np.column_stack([rng.integers(0, n, OVERLAY_SAMPLES) for n in shape] + [np.ones(OVERLAY_SAMPLES)])
    out = np.column_stack([origin + voxels[:, :3] * spacing, np.ones(OVERLAY_SAMPLES)])
    in_moving = (to_moving_voxel @ out.T).T[:, :3]
    source = np.rint((unshift @ voxels.T).T[:, :3]).astype(int)
    keep = np.all(in_moving >= -1e-6, axis=1) & np.all(in_moving <= moving_upper + 1e-6, axis=1)
    keep &= np.all(source >= 0, axis=1) & np.all(source < shape, axis=1)
    v = voxels[keep, :3].astype(int)
    s = source[keep]
    assert len(v) > OVERLAY_SAMPLES // 10, f"only {len(v)} sampled voxels lie in the moving copy"
    return overlay[v[:, 2], v[:, 1], v[:, 0]].astype(float), fixed[s[:, 2], s[:, 1], s[:, 0]].astype(float), in_moving[keep]


EXACT = ["plain", "sparse", "reversed_rows", "reversed_columns", "reversed_slice_order"]


@pytest.mark.parametrize("manual", [(v, True) for v in EXACT], indirect=True, ids=EXACT)
def test_the_overlay_shows_the_same_anatomy_however_the_copy_is_stored(manual) -> None:
    """Contract: exactly the fixed image's value at the same anatomy, at every sampled voxel on a moving slice."""
    engine, _, _ = manual
    overlay, expected, in_moving = _overlay_against_fixed(engine)
    on_slice = np.all(np.abs(in_moving - np.rint(in_moving)) < 1e-6, axis=1)  # "sparse": every second fixed slice
    wrong = np.flatnonzero(overlay[on_slice] != expected[on_slice])
    assert on_slice.sum() > 1000 and wrong.size == 0, f"{wrong.size} of {on_slice.sum()} voxels show other anatomy"


@pytest.mark.parametrize("manual", [(v, True) for v in ("binned", "oblique")], indirect=True, ids=["binned", "oblique"])
def test_a_resampled_copy_shows_the_same_anatomy(manual) -> None:
    """Contract: where the copy was resampled when written, the overlay correlates with the same anatomy."""
    engine, _, _ = manual
    overlay, expected, _ = _overlay_against_fixed(engine)
    correlation = float(np.corrcoef(overlay, expected)[0, 1])
    assert correlation >= MIN_CORRELATION, f"the overlay correlates {correlation:.4f} with the same anatomy"


@pytest.mark.parametrize("real", [(AX_MR, AX_MR, True)], indirect=True, ids=["ax_mr"])
def test_a_real_series_fused_with_itself_shows_the_fixed_image_exactly(real) -> None:
    """Contract: nearest-neighbour, true relation, no offset: the overlay is the fixed image, voxel for voxel."""
    engine, _, _ = real
    engine.set_interpolation_linear(False)
    engine.set_translation(0, 0, 0)
    engine.set_rotation_deg(0, 0, 0)
    engine.reslice3d.Update()
    overlay, fixed = _volume(engine.reslice3d.GetOutput()), _volume(engine.fixed_reader.GetOutput())
    assert overlay.shape == fixed.shape
    differ = int(np.count_nonzero(overlay != fixed))
    assert differ == 0, f"{differ} of {fixed.size} voxels differ from the fixed image"
