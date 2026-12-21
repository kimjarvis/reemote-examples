# Copyright (c) 2026 Kim Jarvis.
# SPDX-License-Identifier: EPL-2.0

"""Write the canonical Reemote greeting as a local wave.

This is the wave form of ``examples/articles/alpine/hello.py``: when ``present``
is true it installs the greeting and the host name under ``/tmp`` as two
``files.install`` requests, and when ``present`` is false it removes those two
files. No elevation is needed for ``/tmp``.

Run it with the ``local`` action::

    uv run reemote local single_inventory.json develop/hello1.py hello
"""

from collections.abc import Generator
from typing import Any

from reemote.core import op
from reemote.hosts import Host
from reemote.modules import files
from reemote.stages import Deploy, StageItem

#: The two files the wave installs and removes, matching the greeting example.
GREETING_DEST = "/tmp/reemote-hello.txt"
HOST_DEST = "/tmp/reemote-host.txt"


def hello() -> Deploy:
    """Install Reemote greeting files.

    Returns:
        A deploy for :func:`~reemote.run_waves`.
    """

    def deploy(host: Host) -> Generator[StageItem, Any]:
        yield op(
            files.install,
            name="Write a greeting",
            content="Hello from reemote!\n",
            dest=GREETING_DEST,
            mode="0644",
        )
        yield op(
            files.install,
            name="Record the host name",
            content=f"written on {host.name}\n",
            dest=HOST_DEST,
            mode="0644",
        )
        return

    return deploy


__all__ = ["hello"]
