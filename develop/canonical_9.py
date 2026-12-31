"""Isolate per-host failures and clean every host in a finally pass.

This builds on ``develop/canonical_8.py``. In a single ``run_waves`` call an
operation or generator failure unwinds the whole wave loop, so other hosts
would lose their remaining stages. ``canonical_9.py`` therefore gives each
host its own ``run_waves`` task over a one-entry inventory and runs them
concurrently with ``asyncio.gather(..., return_exceptions=True)``: one host's
exception becomes a value in the results list instead of cancelling peers.

The demo fleet has two ``alpine:3.20`` docker/podman entries:

- ``demo-ok`` installs ``/tmp/reemote-host.txt`` cleanly; ``wave_1`` returns
  ``Wave1Outputs(present=True, notified=frozenset({'demo-ok'}))`` and the
  relay handler (``wave_2``) writes ``/tmp/reemote-relay.txt``.
- ``demo-bad`` has ``roles.wave_1.fail_after_write=True`` in the inventory. It
  also writes ``/tmp/reemote-host.txt``, then runs a ``Shell`` action that
  exits 9; non-zero ``Shell`` exits are data, so ``wave_1`` raises
  ``RuntimeError`` itself *before* reaching its checkpoint or ``return``.
  Consequently ``outputs`` (the closure dict of child return values) never
  gets an entry for ``demo-bad``, even though ``demo-bad`` mutated its disk!

Cleanup therefore combines two closure dicts in ``main()``:

- ``attempted`` records every host that entered ``first_pass`` (both hosts).
  The idempotent undo removes ``files.file(..., present=False)`` for the relay
  marker and host record on each attempted host and checks ``test ! -e ...``.
- ``outputs`` records which hosts completed ``wave_1`` and notified the relay,
  which decides which hosts run the relay pass and how ``main()`` reports each
  host's outcome.

Both the apply passes and the undo pass run one ``run_waves`` task per host
under ``gather(..., return_exceptions=True)``, so a failure on one host (or
even a hypothetical failure during one host's undo) never blocks the other
hosts' execution or cleanup. ``capture_host`` records ``Host`` objects per
host name so ``image_id`` chaining works per host independently, including
for ``demo-bad`` whose ``run_waves`` call closed and committed in its own
``finally`` after raising. Only ``files.install`` and ``files.file`` file
operations run (under ``/tmp``, no elevation); ``fact`` reads ``LinuxName``
and ``act(Shell)`` runs the failure probe, absence check and read-back.

Run it with::

    uv run python develop/canonical_9.py

The ``wave`` and ``wave_1`` factories are also loadable via ``reemote local``
(for example ``uv run reemote local inventory.json develop/canonical_9.py wave_1 -D fail_after_write=False``).
"""

import asyncio
import copy
from collections.abc import Generator, Mapping, Sequence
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
        "host": "demo-ok",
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
    {
        "host": "demo-bad",
        "family": "Alpine",
        "connection": {
            "connector": "docker",
            "identifier": "alpine:3.20",
            "docker_cmd": "podman",
        },
        "roles": {
            "wave_1": {"fail_after_write": True},
            "wave_2": {"note": "relayed from wave_1"},
        },
    },
]

HOST_DEST = "/tmp/reemote-host.txt"
RELAY_DEST = "/tmp/reemote-relay.txt"

RECORD_NAME = "Record the host name"
REMOVE_NAME = "Remove the host name record"
RELAY_NAME = "Record the relay notification"
NOTIFYING_NAMES = (RECORD_NAME, REMOVE_NAME)


class Wave1Vars(BaseModel):
    """Static inputs of ``wave_1``, bound under ``roles["wave_1"]``."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    present: bool = True
    fail_after_write: bool = False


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
    """Role 1: install host record, optionally fail mid-role, return outputs."""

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
            if hv.fail_after_write:
                # Non-zero Shell exit is data (not an exception); turning it
                # into a RuntimeError here fails THIS host's generator before
                # wave_1 can reach its checkpoint or return Wave1Outputs.
                probe = yield act(
                    Shell,
                    name="Inject mid-role failure",
                    command="exit 9",
                )
                if probe["exit_status"] != 0:
                    raise RuntimeError(
                        f"{host.name}: injected failure after writing "
                        f"{HOST_DEST} (exit_status={probe['exit_status']})"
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
            name=RELAY_NAME,
            content=f"{wv.note} on {host.name}\n",
            dest=RELAY_DEST,
            mode="0644",
        )

    return deploy


def undo_changes(
    outputs: Mapping[str, Wave1Outputs],
    attempted: set[str],
) -> Deploy:
    """Undo role: clean every attempted host with idempotent removals.

    ``outputs`` tells us which hosts completed cleanly; ``attempted`` also
    includes hosts that failed mid-role and may hold partial leftovers.
    Both are read from the caller's closure dicts when the factory is built
    (in ``finally``), so neither needs to be a role ``Vars`` field.
    """
    completed = frozenset(outputs)
    partial = frozenset(attempted) - completed

    def undo(host: Host) -> Generator[StageItem, Any]:
        if host.name not in attempted:
            return
        kind = "partial-failure" if host.name in partial else "completed"
        print(f"[undo {host.name}] cleaning {kind} host state")
        yield op(
            files.file,
            name="Undo relay marker",
            path=RELAY_DEST,
            present=False,
        )
        yield op(
            files.file,
            name="Undo host record",
            path=HOST_DEST,
            present=False,
        )
        check = yield act(
            Shell,
            name="Verify managed files were removed",
            command=f"test ! -e {HOST_DEST} && test ! -e {RELAY_DEST}",
        )
        if check["exit_status"] != 0:
            raise RuntimeError(
                f"{host.name}: undo verification failed "
                f"({check['exit_status']}): {check['stderr']}"
            )

    return undo


def wave(v: VarsSet[WaveVars]) -> Deploy:
    """CLI wave entry: compose wave_1 and wave_2 in one run_waves pass."""
    w1v = VarsSet(
        "wave_1",
        MappingProxyType(
            {
                name: Wave1Vars(present=vw.present, fail_after_write=False)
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

    return deploy


def one_host_inventory(
    host_name: str,
    latest_hosts: Mapping[str, Host],
    base_inventory: Sequence[dict[str, Any]] = INVENTORY,
) -> list[dict[str, Any]]:
    """One-entry inventory for ``host_name`` threaded to its latest image_id."""
    base = next(e for e in base_inventory if e["host"] == host_name)
    inv = copy.deepcopy([base])
    h = latest_hosts.get(host_name)
    image_id = getattr(h, "image_id", None) if h is not None else None
    if image_id:
        inv[0]["connection"]["identifier"] = image_id
    return inv


async def run_per_host(
    host_names: Sequence[str],
    deploy: Deploy,
    latest_hosts: dict[str, Host],
    *,
    dry: bool = False,
) -> dict[str, Any]:
    """Run one independent run_waves task per host concurrently.

    Uses a per-call host_factory that writes into the shared ``latest_hosts``
    map (keyed by host name, so concurrent tasks never overwrite each other).
    Returns ``{host_name: (report, hosts) | BaseException}``.
    """
    def capture_host(entry: dict[str, Any]) -> Host:
        h = Host.from_inventory(entry)
        latest_hosts[entry["host"]] = h
        return h

    outcomes = await asyncio.gather(
        *(
            run_waves(
                one_host_inventory(name, latest_hosts),
                deploy,
                dry=dry,
                host_factory=capture_host,
            )
            for name in host_names
        ),
        return_exceptions=True,
    )
    return dict(zip(host_names, outcomes))


def error_summary(exc: BaseException) -> str:
    """First line of an exception's text (aggregate messages can be multi-line)."""
    return f"{type(exc).__name__}: {str(exc).splitlines()[0] if str(exc) else exc!r}"


async def main():
    w1v = resolve_vars(Wave1Vars, "wave_1", INVENTORY)
    w2v = resolve_vars(Wave2Vars, "wave_2", INVENTORY)
    all_names = [e["host"] for e in INVENTORY]

    # 1. Dry preview across both hosts concurrently: per-host dicts stay empty.
    preview_captured: dict[str, Wave1Outputs] = {}

    def dry_pass(host: Host) -> Generator[StageItem, Any]:
        preview_captured[host.name] = yield from scoped(
            "wave_1", wave_1(w1v)
        )(host)

    dry_results = await run_per_host(all_names, dry_pass, {}, dry=True)
    print("== Dry preview (per-host run_waves, wave 0) ==")
    for name in all_names:
        res = dry_results[name]
        if isinstance(res, BaseException):
            print(f"{name}: DRY FAILED {error_summary(res)}")
        else:
            print(f"{name}:\n{format_waves(res[0])}")
    print(f"preview_captured after dry run: {preview_captured!r}")

    # 2-4. Apply, relay and finally undo, all per host and failure-isolated.
    attempted: set[str] = set()
    outputs: dict[str, Wave1Outputs] = {}
    latest_hosts: dict[str, Host] = {}

    def first_pass(host: Host) -> Generator[StageItem, Any]:
        attempted.add(host.name)
        out = yield from scoped("wave_1", wave_1(w1v))(host)
        outputs[host.name] = out

    undo_ok: dict[str, bool] = {}
    try:
        print("\n== Apply pass 1 (concurrent per-host run_waves) ==")
        apply_results = await run_per_host(all_names, first_pass, latest_hosts)
        failures: dict[str, str] = {}
        for name in all_names:
            res = apply_results[name]
            if isinstance(res, BaseException):
                failures[name] = error_summary(res)
                print(f"{name}: FAILED (isolated): {failures[name]}")
            else:
                print(f"{name}: OK\n{format_waves(res[0])}")

        print("\n== Closure dicts after pass 1 ==")
        print(f"attempted hosts: {sorted(attempted)}")
        print(f"outputs keys (completed wave_1 only): {sorted(outputs)}")
        for name in sorted(outputs):
            print(f"  {name}: notified={sorted(outputs[name].notified)}")

        notified_union = frozenset().union(
            *(out.notified for out in outputs.values())
        )
        relay_hosts = sorted(notified_union)
        print(f"\n== Pass 2 relay on notified hosts only: {relay_hosts} ==")
        if relay_hosts:
            def second_pass(host: Host) -> Generator[StageItem, Any]:
                yield from scoped(
                    "wave_2", wave_2(w2v, notified_union)
                )(host)

            relay_results = await run_per_host(
                relay_hosts, second_pass, latest_hosts
            )
            for name, res in relay_results.items():
                if isinstance(res, BaseException):
                    print(f"{name}: RELAY FAILED {error_summary(res)}")
                else:
                    print(f"{name}:\n{format_waves(res[0])}")
    finally:
        print("\n== Finally per-host undo pass (clean every attempted host) ==")
        undo_deploy = undo_changes(outputs, attempted)
        undo_results = await run_per_host(
            all_names, undo_deploy, latest_hosts
        )
        for name in all_names:
            res = undo_results[name]
            if isinstance(res, BaseException):
                undo_ok[name] = False
                print(f"{name}: UNDO FAILED (isolated): {error_summary(res)}")
            else:
                undo_ok[name] = True
                print(f"{name}: undo OK\n{format_waves(res[0])}")

    # Post-finally summary: verify the isolation thesis itself.
    print("\n== Isolation summary ==")
    assert "demo-bad" in failures, "expected demo-bad to fail its wave_1 pass"
    assert "demo-ok" not in failures and "demo-ok" in outputs, (
        "demo-ok must still succeed and return outputs despite demo-bad failing"
    )
    assert all(undo_ok.values()), f"every host's undo must succeed: {undo_ok}"
    print(f"demo-bad failed in isolation: {failures['demo-bad']}")
    print(f"demo-ok completed and relayed; outputs keys: {sorted(outputs)}")
    print(f"undo succeeded on all attempted hosts: {sorted(undo_ok)}")


if __name__ == "__main__":
    asyncio.run(main())
