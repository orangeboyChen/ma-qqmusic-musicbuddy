"""Validate a local copy of the original QQ web view for a private installation."""

import argparse
import hashlib
import json
import os
import tempfile
import zipfile
from pathlib import Path
from urllib.request import urlopen

WEB_DIR = Path(__file__).resolve().parents[1] / "qqmusic_musicbuddy" / "web"
ASSET_ROOT = "https://y.qq.com/n3/wk_v20/entry/"
REACT_ROOT = "https://y.qq.com/lib/commercial/h5/"
SKIN = "https://music-file6.y.qq.com/cosmetic/css/pc-css/skin_deep_default.css"


def read_asset(filename: str, directory: Path | None) -> bytes:
    """Only the manual preparation step can request a pinned web asset."""
    if directory is not None:
        return (directory / filename).read_bytes()
    if filename == "skin_deep_default.css":
        url = SKIN
    elif filename.startswith(("react-", "react-dom-")) and filename.endswith(".min.js"):
        url = REACT_ROOT + filename
    else:
        url = ASSET_ROOT + filename
    with urlopen(url, timeout=25) as response:
        return response.read(4 * 1024 * 1024)


def prepare(destination: Path, directory: Path | None) -> None:
    """Only replace a previous installation once the entire view has been verified."""
    hashes = json.loads((WEB_DIR / "assets.json").read_text())
    destination.parent.mkdir(parents=True, exist_ok=True)
    with tempfile.TemporaryDirectory(dir=destination.parent) as scratch:
        archive = Path(scratch) / "view.zip"
        with zipfile.ZipFile(archive, "w", compression=zipfile.ZIP_DEFLATED) as bundle:
            for name, digest in hashes.items():
                data = read_asset(name, directory)
                if hashlib.sha256(data).hexdigest() != digest:
                    raise ValueError(f"{name} changed. Review the new QQ build before using it.")
                bundle.writestr(name, data)
        os.replace(archive, destination)


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    options = parser.add_mutually_exclusive_group(required=True)
    options.add_argument(
        "--from-directory", type=Path, help="Directory of authorized QQ web assets"
    )
    options.add_argument(
        "--fetch-public-ui", action="store_true", help="Fetch the pinned UI from QQ"
    )
    parser.add_argument("destination", type=Path, help="Output musicbuddy-view.zip")
    args = parser.parse_args()
    prepare(args.destination, args.from_directory)
