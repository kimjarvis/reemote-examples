# Copyright (c) 2026 Kim Jarvis.
# SPDX-License-Identifier: EPL-2.0

"""Write a greeting to ``/tmp``, fetch it back over scp, and print it.

The wave writes the greeting to ``/tmp/reemote-hello.txt`` with ``files.install``,
downloads it back into an in-memory buffer with ``files.get``, and prints its
content. No elevation is needed for ``/tmp``.

Run it with the ``local`` action::

    env -u VIRTUAL_ENV uv run reemote local single_inventory.json develop/hello6.py factory
"""

import io
from collections.abc import Generator
from typing import Any

from reemote.core import op
from reemote.hosts import Host
from reemote.modules import files, server
from reemote.stages import Deploy, StageItem, fact

#: The greeting file the wave writes and reads back over scp.
GREETING_DEST = "/tmp/reemote-hello.txt"

#: Per-(host, path) download buffers: module-level and reused so ``files.get``
#: passes the same stream object every time and hosts never share a buffer.
SINKS: dict[tuple[str, str], io.BytesIO] = {}


def _sink(host: Host, dest: str) -> io.BytesIO:
    key = (host.name, dest)
    sink = SINKS.get(key)
    if sink is None:
        sink = SINKS[key] = io.BytesIO()
    return sink


def factory() -> Deploy:

    def deploy(host: Host) -> Generator[StageItem, Any]:
        linux_name = yield fact(server.LinuxName)
        yield op(
            files.install,
            name="Write a greeting",
            content=f"Hello from {host.name} a {linux_name} server.\n",
            dest=GREETING_DEST,
            mode="0644",
        )
        yield op(
            files.get,
            name="Fetch the greeting over scp",
            src=GREETING_DEST,
            dest=_sink(host, GREETING_DEST),
        )
        greeting = _sink(host, GREETING_DEST).getvalue().decode()
        print(greeting, end="")

    return deploy


__all__ = ["factory"]
