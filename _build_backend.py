# Copyright (c) 2026 Kim Jarvis.
# SPDX-License-Identifier: EPL-2.0

"""PEP 517 build backend for reemote-examples.

``reemote`` is a regular package installed editable from ``../reemote``. This
project owns ``src/reemote/roles``, and the sibling ``reemote-development``
checkout owns ``src/reemote/provision`` (neither has ``src/reemote/__init__.py``).
Adding those roots to ``sys.path`` cannot expose subpackages of an existing
regular package, so the installed ``zz_reemote_examples_roles.pth`` extends
``reemote.__path__`` with both directories instead. The ``zz_`` prefix ensures
``reemote.pth`` (which puts ``../reemote/src`` on ``sys.path``) has already run
before the hook imports ``reemote``.
"""

from __future__ import annotations

import base64
import csv
import hashlib
import io
import tarfile
import tomllib
import zipfile
from pathlib import Path

ROOT = Path(__file__).resolve().parent
DIST_INFO = "reemote_examples-0.1.0.dist-info"
WHEEL_NAME = "reemote_examples-0.1.0-py3-none-any.whl"
SDIST_NAME = "reemote_examples-0.1.0.tar.gz"
PTH_NAME = "zz_reemote_examples_roles.pth"


def _project() -> dict:
    with (ROOT / "pyproject.toml").open("rb") as fh:
        return tomllib.load(fh)["project"]


def _metadata_text() -> str:
    project = _project()
    lines = [
        "Metadata-Version: 2.1",
        f"Name: {project['name']}",
        f"Version: {project['version']}",
        f"Summary: {project.get('description', '')}",
        f"Requires-Python: {project['requires-python']}",
    ]
    lines.extend(f"Requires-Dist: {dep}" for dep in project.get("dependencies", []))
    return "\n".join(lines) + "\n"


def _wheel_text() -> str:
    return (
        "Wheel-Version: 1.0\n"
        "Generator: reemote-examples-backend\n"
        "Root-Is-Purelib: true\n"
        "Tag: py3-none-any\n"
    )


def bridge_dirs() -> list[str]:
    """Package search directories contributed to ``reemote.__path__``."""
    return [
        str(ROOT / "src" / "reemote"),
        str((ROOT.parent / "reemote-development" / "src" / "reemote").resolve()),
    ]


def _pth_text() -> str:
    dirs = [d for d in bridge_dirs() if Path(d).is_dir()]
    return (
        f"import os, reemote; _ps = {dirs!r}; "
        "[reemote.__path__.append(p) for p in _ps "
        "if os.path.isdir(p) and p not in reemote.__path__]\n"
    )


def _record_entry(path: str, data: bytes) -> tuple[str, str, str]:
    digest = base64.urlsafe_b64encode(hashlib.sha256(data).digest()).rstrip(b"=")
    return (path, f"sha256={digest.decode('ascii')}", str(len(data)))


def _write_metadata_dir(metadata_directory: str) -> str:
    target = Path(metadata_directory) / DIST_INFO
    target.mkdir(parents=True, exist_ok=True)
    (target / "METADATA").write_text(_metadata_text(), encoding="utf-8")
    (target / "WHEEL").write_text(_wheel_text(), encoding="utf-8")
    return DIST_INFO


def _supported_features() -> list[str]:
    return ["build_editable"]


def get_requires_for_build_wheel(config_settings=None) -> list[str]:
    return []


def get_requires_for_build_editable(config_settings=None) -> list[str]:
    return []


def get_requires_for_build_sdist(config_settings=None) -> list[str]:
    return []


def prepare_metadata_for_build_wheel(
    metadata_directory: str, config_settings=None
) -> str:
    return _write_metadata_dir(metadata_directory)


def prepare_metadata_for_build_editable(
    metadata_directory: str, config_settings=None
) -> str:
    return _write_metadata_dir(metadata_directory)


def _build_wheel(wheel_directory: str) -> str:
    files = {
        PTH_NAME: _pth_text().encode("utf-8"),
        f"{DIST_INFO}/METADATA": _metadata_text().encode("utf-8"),
        f"{DIST_INFO}/WHEEL": _wheel_text().encode("utf-8"),
    }
    buffer = io.StringIO()
    writer = csv.writer(buffer, lineterminator="\n")
    for path, data in files.items():
        writer.writerow(_record_entry(path, data))
    writer.writerow((f"{DIST_INFO}/RECORD", "", ""))
    files[f"{DIST_INFO}/RECORD"] = buffer.getvalue().encode("utf-8")

    destination = Path(wheel_directory) / WHEEL_NAME
    destination.parent.mkdir(parents=True, exist_ok=True)
    with zipfile.ZipFile(destination, "w", compression=zipfile.ZIP_DEFLATED) as wheel:
        for path, data in files.items():
            wheel.writestr(path, data)
    return WHEEL_NAME


def build_wheel(wheel_directory, config_settings=None, metadata_directory=None) -> str:
    return _build_wheel(wheel_directory)


def build_editable(wheel_directory, config_settings=None, metadata_directory=None) -> str:
    return _build_wheel(wheel_directory)


def build_sdist(sdist_directory, config_settings=None) -> str:
    destination = Path(sdist_directory) / SDIST_NAME
    destination.parent.mkdir(parents=True, exist_ok=True)
    prefix = "reemote_examples-0.1.0"
    sources = [
        ROOT / "pyproject.toml",
        ROOT / "README.md",
        ROOT / "_build_backend.py",
        *sorted((ROOT / "src").rglob("*.py")),
    ]
    with tarfile.open(destination, "w:gz") as archive:
        for path in sources:
            if "__pycache__" not in path.parts:
                archive.add(path, arcname=f"{prefix}/{path.relative_to(ROOT).as_posix()}")
        info = tarfile.TarInfo(f"{prefix}/PKG-INFO")
        payload = _metadata_text().encode("utf-8")
        info.size = len(payload)
        archive.addfile(info, io.BytesIO(payload))
    return SDIST_NAME
