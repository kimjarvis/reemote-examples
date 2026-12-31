# Copyright (c) 2026 Kim Jarvis.
# SPDX-License-Identifier: EPL-2.0

"""Make ``reemote.roles`` and ``reemote.provision`` importable from any venv.

The package's own editable install bridges these via a ``.pth`` hook; pytest
invoked with another repo's interpreter bypasses that site-packages.
"""

from pathlib import Path

import reemote

_HERE = Path(__file__).resolve().parents[1]
for _dir in (
    _HERE / "src" / "reemote",
    _HERE.parent / "reemote-development" / "src" / "reemote",
):
    _entry = str(_dir.resolve())
    if _dir.is_dir() and _entry not in reemote.__path__:
        reemote.__path__.append(_entry)
