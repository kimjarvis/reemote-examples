"""Compose two roles with scope, typed vars, outputs and a notification relay.

This extends ``develop/canonical_5.py`` from component reuse to full role
composition using only ``yield from``, ``scoped`` and ordinary return values:

- ``wave_1`` (role 1) manages the host record ``/tmp/reemote-host.txt``. It
  takes a typed ``VarsSet[Wave1Vars]`` and returns a typed ``Wave1Outputs``
  (``present`` plus ``notified``, the hosts whose record operation changed).
  Immediately after its stage it yields a ``checkpoint`` barrier and reads
  ``changed_hosts`` from the returned scope-sliced ``ApplyReport``.
- ``wave_2`` (role 2, acting as the notifying handler) takes its own typed
  ``VarsSet[Wave2Vars]`` plus the dynamic ``notified`` host set, and installs
  ``/tmp/reemote-relay.txt`` only on notified hosts. ``notified`` is a run
  result, not a static variable, so it is a separate factory argument rather
  than a field on ``Wave2Vars``. Note ``wave_2`` therefore has two parameters
  and is called by ``wave`` (not used directly as a CLI wave entry point).
- ``wave`` is the composing program. It delegates to ``wave_1`` through
  ``scoped("wave_1", ...)`` and captures its ``return`` value from
  ``yield from`` (``yield from`` forwards both ``send()`` barrier results and
  ``StopIteration.value``). ``scoped`` labels the report-tree branch without
  renaming operations, so ``changed_hosts`` name matching and ``checkpoint``
  scope slicing both keep working. ``wave`` then relays ``out.notified`` into
  ``scoped("wave_2", wave_2(w2v, out.notified))(host)`` and, when
  ``out.present`` is true, reads the host record back with a ``Shell`` action.
  The read-back runs after the relay so it neither delays ``wave_2`` nor lands
  inside ``wave_1``'s checkpoint wave.

``wave`` forwards its ``present`` knob into a per-host ``VarsSet[Wave1Vars]``
and resolves ``Wave2Vars`` from ``roles["wave_2"]`` in ``INVENTORY``. Default
``dry=True`` in ``main()`` stops at ``wave_1``'s first ``fact`` barrier (so the
preview shows wave 0 only); the apply run exercises the checkpoint and relay.
A converged second run reports no record change, so ``notified`` is empty and
``wave_2`` yields nothing. No elevation is needed for ``/tmp``.

Run it with the ``local`` action::

    uv run reemote local inventory_dev_docker.json develop/canonical_6.py wave -D present=True
    uv run reemote local inventory_dev_docker.json develop/canonical_6.py wave -D present=False

``wave_1`` is also a standalone wave entry point (bound under ``roles["wave_1"]``):

    uv run reemote local inventory_dev_docker.json develop/canonical_6.py wave_1 -D present=True
"""

import asyncio
from collections.abc import Generator
from dataclasses import dataclass
from types import MappingProxyType
from typing import Any

from pydantic import BaseModel, ConfigDict
from reemote.core import op
from reemote.hosts import Host
from reemote.modules import files, server
from reemote.rolevars import VarsSet
from reemote.stages import Deploy, StageItem, act, checkpoint, fact, scoped

from reemote import Shell, changed_hosts, format_waves, resolve_vars, run_waves

INVENTORY = [
    {
        "host": "demo",
        "family": "Alpine",
        "connection": {
            "connector": "docker",
            "identifier": "alpine:3.20",
            "docker_cmd": "podman",
        },
        "roles": {
            "wave_2": {"note": "relayed from wave_1"},
        },
    },
]

HOST_DEST = "/tmp/reemote-host.txt"
RELAY_DEST = "/tmp/reemote-relay.txt"

RECORD_NAME = "Record the host name"
REMOVE_NAME = "Remove the host name record"
NOTIFYING_NAMES = (RECORD_NAME, REMOVE_NAME)


class Wave1Vars(BaseModel):
    """Static inputs of ``wave_1``, bound under ``roles["wave_1"]``."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    present: bool = True


class Wave2Vars(BaseModel):
    """Static inputs of ``wave_2``, bound under ``roles["wave_2"]``."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    note: str = "host record changed"


class WaveVars(BaseModel):
    """Static inputs of the composing ``wave``, bound under ``roles["wave"]``."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    present: bool = True


@dataclass(frozen=True)
class Wave1Outputs:
    """Typed value ``wave_1`` returns to its caller (frozen and hashable)."""

    present: bool
    notified: frozenset[str]


def wave_1(v: VarsSet[Wave1Vars]) -> Deploy:
    """Role 1: manage the host record and publish who changed it."""

    def deploy(host: Host) -> Generator[StageItem, Any]:
        hv = v.for_host(host)
        if hv.present:
            linux_name = yield fact(server.LinuxName)
            yield op(
                files.install,
                name=RECORD_NAME,
                content=f"{host.name} is a {linux_name} host.\n",
                dest=HOST_DEST,
                mode="0644",
            )
        else:
            yield op(
                files.file,
                name=REMOVE_NAME,
                path=HOST_DEST,
                present=False,
            )

        # Immediately after the stage's last request. When the caller wraps
        # this deploy in scoped("wave_1", ...), the checkpoint itself carries
        # scope ("wave_1",) and its report slice excludes wave_2's requests.
        report = yield checkpoint("wave_1 record stage")
        notified = changed_hosts(report, NOTIFYING_NAMES)
        return Wave1Outputs(present=hv.present, notified=notified)

    return deploy


def wave_2(v: VarsSet[Wave2Vars], notified: frozenset[str]) -> Deploy:
    """Role 2 handler: write the relay marker only on notified hosts."""

    def deploy(host: Host) -> Generator[StageItem, Any]:
        # host.name is static, and `notified` was frozen by wave_1 before
        # this deploy started, so the branch is stable within the wave.
        if host.name not in notified:
            return
        wv = v.for_host(host)
        yield op(
            files.install,
            name="Record the relay notification",
            content=f"{wv.note} on {host.name}\n",
            dest=RELAY_DEST,
            mode="0644",
        )

    return deploy


def wave(v: VarsSet[WaveVars]) -> Deploy:
    """Compose wave_1 and wave_2 with scoped delegation and a relay."""
    # Adapt wave's `present` knob into wave_1's own model per host; VarsSet is
    # an ordinary frozen dataclass (role name, host-name -> model mapping).
    w1v = VarsSet(
        "wave_1",
        MappingProxyType(
            {
                name: Wave1Vars(present=vw.present)
                for name, vw in v.values.items()
            }
        ),
    )
    w2v = resolve_vars(Wave2Vars, "wave_2", INVENTORY)

    def deploy(host: Host) -> Generator[StageItem, Any]:
        # `yield from` captures wave_1's `return Wave1Outputs(...)` value and
        # scoped() forwards it unchanged (it also forwards gen.send results).
        out = yield from scoped("wave_1", wave_1(w1v))(host)

        # Explicit cross-role relay: wave hands wave_1's frozen notification
        # set to wave_2, each under its own report-tree label.
        yield from scoped("wave_2", wave_2(w2v, out.notified))(host)

        # Branch on the returned output, not on re-reading host state.
        if out.present:
            result = yield act(
                Shell,
                name="Read the host record back",
                command=f"cat {HOST_DEST}",
            )
            if result["exit_status"] != 0:
                raise RuntimeError(
                    f"{host.name}: reading {HOST_DEST} failed "
                    f"({result['exit_status']}): {result['stderr']}"
                )
            print(result["stdout"].strip())

    return deploy


async def main():
    v = resolve_vars(WaveVars, "wave", INVENTORY)
    deploy = wave(v)
    report, _ = await run_waves(INVENTORY, deploy, dry=True)
    print("== Dry run ==")
    print(format_waves(report))

    report, _ = await run_waves(INVENTORY, deploy)
    print("\n== Applied ==")
    print(format_waves(report))
    results = report.results()
    if results:
        print("\n--> Results:")
        print(results)


if __name__ == "__main__":
    asyncio.run(main())
