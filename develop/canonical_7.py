"""Capture child outputs in a closure dict and use them after run_waves.

This extends ``develop/canonical_6.py``. A child's ``return Wave1Outputs(...)``
travels back to its immediate caller through ``yield from``, not to
``run_waves``: ``await run_waves(...)`` always returns ``(WaveReport, hosts)``.
When ``main()`` itself needs child outputs after a ``run_waves`` call returns
-- for example to build a later ``run_waves`` pass -- the composing per-host
generator writes what ``yield from`` gives it into a dict closed over from
``main()``'s scope, keyed by ``host.name``.

``main()`` demonstrates that cross-pass hand-off directly:

1. A default ``dry=True`` preview runs ``first_pass`` with its own empty
   ``preview_captured`` dict. Because the default dry preview stops at
   ``wave_1``'s first ``fact`` barrier, the ``yield from`` never returns and
   ``preview_captured`` stays empty: dry previews plan, they do not publish
   role outputs.
2. An apply ``run_waves`` runs ``first_pass`` with ``outputs = {}`` and scopes
   ``wave_1`` under ``"wave_1"``. After ``run_waves`` returns, ``outputs`` holds
   one ``Wave1Outputs`` per completed host; ``main()`` prints them and unions
   their ``notified`` sets into plain Python ``frozenset`` values.
3. A second ``run_waves`` pass takes that union computed in ``main()`` and runs
   ``wave_2``'s relay handler under scope ``"wave_2"`` on the notified hosts.
   Between the two passes ``next_inventory`` threads the committed docker
   ``image_id`` forward when an inventory entry used an image identifier (an
   existing-container identifier is reused unchanged), so pass 2 runs on the
   same filesystem state pass 1 just produced.

Run it directly (dry preview, apply pass 1, then relay pass 2)::

    uv run python develop/canonical_7.py

Or run the single-process composed ``wave`` with the ``local`` action::

    uv run reemote local inventory_dev_docker.json develop/canonical_7.py wave -D present=True
    uv run reemote local inventory_dev_docker.json develop/canonical_7.py wave_1 -D present=True

No elevation is needed for ``/tmp``.
"""

import asyncio
import copy
from collections.abc import Generator
from dataclasses import dataclass
from types import MappingProxyType
from typing import Any

from pydantic import BaseModel, ConfigDict

from reemote import Shell, changed_hosts, format_waves, resolve_vars, run_waves
from reemote.core import op
from reemote.hosts import Host
from reemote.modules import files, server
from reemote.rolevars import VarsSet
from reemote.stages import Deploy, StageItem, act, checkpoint, fact, scoped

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
    """Typed value ``wave_1`` returns to its caller."""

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

        report = yield checkpoint("wave_1 record stage")
        notified = changed_hosts(report, NOTIFYING_NAMES)
        return Wave1Outputs(present=hv.present, notified=notified)

    return deploy


def wave_2(v: VarsSet[Wave2Vars], notified: frozenset[str]) -> Deploy:
    """Role 2 handler: write the relay marker only on notified hosts."""

    def deploy(host: Host) -> Generator[StageItem, Any]:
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
    """CLI wave entry: compose wave_1 and wave_2 in one run_waves pass."""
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
    captured: dict[str, Wave1Outputs] = {}

    def deploy(host: Host) -> Generator[StageItem, Any]:
        out = yield from scoped("wave_1", wave_1(w1v))(host)
        captured[host.name] = out
        yield from scoped("wave_2", wave_2(w2v, out.notified))(host)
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


def next_inventory(hosts: list[Host]) -> list[dict[str, Any]]:
    """Inventory for a follow-up run_waves pass on the same docker state.

    Image-identifier runs commit each throwaway container on close and expose
    its short id as ``host.image_id``; existing-container runs have no
    ``image_id`` and are reused unchanged.
    """
    inv = copy.deepcopy(INVENTORY)
    for entry, h in zip(inv, hosts):
        image_id = getattr(h, "image_id", None)
        if image_id:
            entry["connection"]["identifier"] = image_id
    return inv


async def main():
    w1v = resolve_vars(Wave1Vars, "wave_1", INVENTORY)
    w2v = resolve_vars(Wave2Vars, "wave_2", INVENTORY)

    # 1. Dry preview: the closure dict is separate per attempt and stays empty
    # because the first_pass generator parks on `fact` and is never resumed.
    preview_captured: dict[str, Wave1Outputs] = {}

    def dry_first_pass(host: Host) -> Generator[StageItem, Any]:
        preview_captured[host.name] = yield from scoped(
            "wave_1", wave_1(w1v)
        )(host)

    dry_report, _ = await run_waves(INVENTORY, dry_first_pass, dry=True)
    print("== Dry preview (one wave deep) ==")
    print(format_waves(dry_report))
    print(f"preview_captured after dry run: {preview_captured!r}")

    # 2. Apply pass 1: `outputs` belongs to main(), so it outlives run_waves.
    outputs: dict[str, Wave1Outputs] = {}

    def first_pass(host: Host) -> Generator[StageItem, Any]:
        out = yield from scoped("wave_1", wave_1(w1v))(host)
        outputs[host.name] = out  # capture before anything else can run

    report1, hosts1 = await run_waves(INVENTORY, first_pass)
    print("\n== Apply pass 1 (wave_1) ==")
    print(format_waves(report1))

    # After run_waves has returned: read child outputs as plain Python values.
    print("== Captured outputs in main() after run_waves ==")
    for name in sorted(outputs):
        out = outputs[name]
        print(
            f"{name}: present={out.present} "
            f"notified={sorted(out.notified)}"
        )
    notified_union = frozenset().union(
        *(out.notified for out in outputs.values())
    )
    print(f"Union of notified host names: {sorted(notified_union)}")

    # 3. Pass 2 is built from the value main() computed after pass 1 returned.
    # Relay runs in its own top-level run_waves call (not nested in wave_1's
    # scope), while still wrapped in scoped("wave_2", ...) for its own label.
    def second_pass(host: Host) -> Generator[StageItem, Any]:
        yield from scoped("wave_2", wave_2(w2v, notified_union))(host)

    inv2 = next_inventory(hosts1)
    report2, _ = await run_waves(inv2, second_pass)
    print("\n== Pass 2 (wave_2 relay from captured outputs) ==")
    print(format_waves(report2))
    results2 = report2.results()
    if results2:
        print("\n--> Pass 2 results:")
        print(results2)


if __name__ == "__main__":
    asyncio.run(main())
