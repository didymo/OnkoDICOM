"""A fusion engine that nothing uses any more is freed, with its image volumes and its temporary folders.

It used to register a bound method with atexit, which kept every engine, about 0.5 GB with the test CT, in memory until
OnkoDICOM closed.
"""

import gc
import weakref

from src.Model.VTKEngine import VTKEngine


def test_a_dropped_engine_is_freed_and_its_temporary_folders_removed(qapp_auto, tmp_path) -> None:
    folder = tmp_path / "dicom_slices_left_behind"
    folder.mkdir()
    engine = VTKEngine()
    engine._temp_dirs.append(str(folder))
    released = weakref.ref(engine)
    del engine
    gc.collect()
    assert released() is None, f"still held by {[type(o).__name__ for o in gc.get_referrers(released())]}"
    assert not folder.exists()
