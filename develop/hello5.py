# Copyright (c) 2026 Kim Jarvis.
# SPDX-License-Identifier: EPL-2.0

"""Write a greeting, record the host, then fetch both files over scp and print them.

The wave is a single operation deploy: it writes the greeting to ``/tmp``,
downloads it over scp with ``files.get`` to build the host record, and finally
downloads both files over scp with ``files.get`` and prints their content. No
elevation is needed for ``/tmp``.

Run it with the ``local`` action::

    uv run reemote local single_inventory.json develop/hello5.py hello3
"""

import io
from collections.abc import Generator
from typing import Any

from reemote.core import op
from reemote.hosts import Host
from reemote.modules import files, server
from reemote.stages import Deploy, StageItem, fact

#: The two files the wave writes, matching the greeting example.
GREETING_DEST = "/tmp/reemote-hello.txt"
HOST_DEST = "/tmp/reemote-host.txt"

#: Per-(host, path) download buffers: module-level and reused so ``files.get``
#: passes the same stream object every time and hosts never share a buffer.
SINKS: dict[tuple[str, str], io.BytesIO] = {}


def _sink(host: Host, dest: str) -> io.BytesIO:
    key = (host.name, dest)
    sink = SINKS.get(key)
    if sink is None:
        sink = SINKS[key] = io.BytesIO()
    return sink


def hello() -> Deploy:

    def deploy(host: Host) -> Generator[StageItem, Any]:
        linux_name = yield fact(server.LinuxName)
        yield op(
            files.install,
            name="Write a greeting",
            content=f"Hello from {linux_name}\n",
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
        yield op(
            files.install,
            name="Record the host name",
            content=f"{host.name} read back: {greeting}",
            dest=HOST_DEST,
            mode="0644",
        )
        for label, dest in (
            ("Greeting", GREETING_DEST),
            ("Host record", HOST_DEST),
        ):
            yield op(
                files.get,
                name=f"Fetch {dest} over scp",
                src=dest,
                dest=_sink(host, dest),
            )
            print(f"{label} ({dest}):\n{_sink(host, dest).getvalue().decode()}", end="")

    return deploy


__all__ = ["hello"]
