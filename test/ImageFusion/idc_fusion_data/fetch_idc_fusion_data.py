"""Fetch the IDC series the real-data fusion tests use, and verify them against SHA256SUMS.

    python fetch_idc_fusion_data.py DEST                 fetch SERIES into DEST/data, copy ATTRIBUTION.md, verify
    python fetch_idc_fusion_data.py DEST --verify-only   verify only (standard library; no download)

The fetch needs idc-index 0.12.5 and idc-index-data 24.x (IDC data version v24, which idc-index takes from
idc-index-data's major version), for example:
    uvx --python 3.12 --from idc-index==0.12.5 --with idc-index-data==24.2.2 --with 'pyarrow>=19.0.1' \
        python fetch_idc_fusion_data.py DEST
"uv run --no-project" inside this repository takes pyarrow 19.0.0 from uv.lock, which cannot read IDC's index.

The download call is the one in kindled-idc-tools' tools/fetch_with_attribution.py: download_from_selection with
idc-index's default directory template, %collection_id/%PatientID/%StudyInstanceUID/%Modality_%SeriesInstanceUID,
the layout SHA256SUMS records. The data is CC BY; ATTRIBUTION.md holds the licences and citations its users owe.

Verification: every SHA256SUMS entry is present with its hash, and DEST/data holds no other .dcm file. The first
bad file is named and the exit status is 1.
"""

import argparse
import hashlib
import shutil
import sys
from pathlib import Path

HERE = Path(__file__).resolve().parent
IDC_INDEX_VERSION = "0.12.5"
IDC_DATA_VERSION = "v24"


class FetchError(Exception):
    """The data could not be fetched or does not match SHA256SUMS."""


def series() -> list[str]:
    lines = (HERE / "SERIES").read_text(encoding="utf-8").splitlines()
    return [line.strip() for line in lines if line.strip() and not line.startswith("#")]


def expected() -> dict[str, str]:
    """Relative path -> sha256, from SHA256SUMS."""
    entries = {}
    for line in (HERE / "SHA256SUMS").read_text(encoding="utf-8").splitlines():
        digest, path = line.split(maxsplit=1)
        entries[path.strip()] = digest
    return entries


def sha256(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as stream:
        for block in iter(lambda: stream.read(1 << 20), b""):
            digest.update(block)
    return digest.hexdigest()


def verify(dest: Path) -> int:
    """Raise FetchError naming the first file that is missing, differs, or is not in SHA256SUMS."""
    entries = expected()
    for relative, digest in sorted(entries.items()):
        path = dest / relative
        if not path.is_file():
            raise FetchError(f"missing: {path}")
        actual = sha256(path)
        if actual != digest:
            raise FetchError(f"sha256 differs: {path} is {actual}, SHA256SUMS says {digest}")
    extra = sorted(str(p.relative_to(dest)) for p in (dest / "data").rglob("*.dcm") if str(p.relative_to(dest)) not in entries)
    if extra:
        raise FetchError(f"not in SHA256SUMS: {dest / extra[0]} ({len(extra)} such files)")
    return len(entries)


def fetch(dest: Path) -> None:
    import idc_index

    if idc_index.__version__ != IDC_INDEX_VERSION:
        raise FetchError(f"idc-index {idc_index.__version__} installed; {IDC_INDEX_VERSION} is required")
    client = idc_index.IDCClient()
    if client.get_idc_version() != IDC_DATA_VERSION:
        raise FetchError(f"IDC data version {client.get_idc_version()}; {IDC_DATA_VERSION} is required (idc-index-data 24.x)")
    (dest / "data").mkdir(parents=True, exist_ok=True)
    shutil.copyfile(HERE / "ATTRIBUTION.md", dest / "ATTRIBUTION.md")  # the citations travel with the data
    client.download_from_selection(downloadDir=str(dest / "data"), seriesInstanceUID=series(), quiet=True)


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("dest", type=Path)
    parser.add_argument("--verify-only", action="store_true")
    args = parser.parse_args(argv)
    dest = args.dest.expanduser().resolve()
    try:
        if not args.verify_only:
            fetch(dest)
        count = verify(dest)
    except FetchError as err:
        print(f"IDC fusion data: {err}", file=sys.stderr)
        return 1
    print(f"IDC fusion data: {count} files verified in {dest}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
