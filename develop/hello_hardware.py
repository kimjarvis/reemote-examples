# Copyright (c) 2026 Kim Jarvis.
# SPDX-License-Identifier: EPL-2.0

"""Write the Reemote greeting with hardware facts as a local wave.

When ``present`` is true it installs the greeting and the host record under
``/tmp`` as two ``files.install`` requests, and when ``present`` is false it
removes those two files. Before writing the host record it reads the
``hardware.Memory`` and ``hardware.Cpus`` facts, and the record carries the
host name, the inventory connection address and those two values. No elevation
is needed for ``/tmp``.

Run it with the ``local`` action::

    uv run reemote local single_inventory.json develop/hello_hardware.py hello_hardware -D present=True

The fourth positional wave name (``hello_hardware``) is also the inventory
role key, so per-host values can be set under ``roles["hello_hardware"]``.
"""

from collections.abc import Generator
from typing import Any

from pydantic import BaseModel, ConfigDict

from reemote.core import op
from reemote.hosts import Host
from reemote.modules import files, hardware
from reemote.rolevars import VarsSet
from reemote.stages import Deploy, StageItem, fact

#: The two files the wave installs and removes, matching the greeting example.
GREETING_DEST = "/tmp/reemote-hello.txt"
HOST_DEST = "/tmp/reemote-host.txt"


class HelloHardwareVars(BaseModel):
    """The wave's static inputs, bound under ``roles["hello_hardware"]``.

    The model is frozen so the resolved variables stay hashable through the
    deploy body, and unknown keys are rejected by pydantic in addition to
    :func:`~reemote.rolevars.resolve_vars`' spelling gate.
    """

    model_config = ConfigDict(frozen=True, extra="forbid")

    #: Whether the greeting files should be present (``True``) or absent
    #: (``False``).
    present: bool = True


def _connection_address(host: Host) -> str:
    """Return the inventory connection address for ``host``."""
    conn = host.connection
    address = conn.get("address") or conn.get("host") or conn.get("hostname")
    return str(address) if address is not None else ""


def hello_hardware(v: VarsSet[HelloHardwareVars]) -> Deploy:
    """Install or remove the greeting files, recording hardware facts.

    Args:
        v: The wave's resolved variables, one :class:`HelloHardwareVars` per
            host (``resolve_vars(HelloHardwareVars, "hello_hardware",
            inventory)``).

    Returns:
        A deploy for :func:`~reemote.run_waves`.
    """

    def deploy(host: Host) -> Generator[StageItem, Any]:
        hv = v.for_host(host)
        if hv.present:
            yield op(
                files.install,
                name="Write a greeting",
                content="Hello from reemote!\n",
                dest=GREETING_DEST,
                mode="0644",
            )
            memory = yield fact(hardware.Memory, name="Read memory")
            cpus = yield fact(hardware.Cpus, name="Read CPUs")
            address = _connection_address(host)
            yield op(
                files.install,
                name="Record the host name",
                content=(
                    f"written on {host.name} at {address}: "
                    f"memory={memory} MB, cpus={cpus}\n"
                ),
                dest=HOST_DEST,
                mode="0644",
            )
            return

        yield op(
            files.file,
            name="Remove the greeting",
            path=GREETING_DEST,
            present=False,
        )
        yield op(
            files.file,
            name="Remove the host name record",
            path=HOST_DEST,
            present=False,
        )

    return deploy


__all__ = ["HelloHardwareVars", "hello_hardware"]
