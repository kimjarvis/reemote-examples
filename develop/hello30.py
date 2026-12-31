# Copyright (c) 2026 Kim Jarvis.
# SPDX-License-Identifier: EPL-2.0

"""Write a greeting, read it back as a fact, then record the host.

This is the two-run split form of the greeting example, written for up-front
planning: a deploy body may branch on a read-only fact but never on a mutating
operation's result. The read-back that used to ride an action barrier moves
out of the plan and into the gap between two complete runs:

1. ``deploy_greeting`` -- a branch-free deploy that installs the greeting.
   Its ``dry=True`` preview is complete because it contains no barriers.
2. ``gather_fact(..., files.FileContents, path=GREETING_DEST)`` -- the
   post-write snapshot, taken once run 1 has applied. The greeting file is
   now pre-existing host state, so the fact is an honest plan-time input
   for run 2.
3. ``build_deploy_host_record(greetings)`` -- a factory closing over the
   frozen ``{host.name: content}`` snapshot. Run 2 resolves the same
   requests in its dry preview and its apply pass, so its plan is complete
   and does not depend on anything the deploy itself produces.

The inventory is read from the file named by ``--inventory`` (for example
``single_inventory.json``). ``--dry`` previews run 1 and exits without
changing any host; without ``--yes`` the script previews and prompts before
each applying run (run 1 apply, then run 2 preview and confirm, then run 2
apply); ``--yes`` applies both runs immediately without previewing or
prompting.

The inventory must point at a persistent target (an SSH host or an existing
container): run 1 and run 2 are separate driver calls, so an image-identifier
docker inventory would commit and remove its container after run 1 and the
greeting would not survive to the snapshot. No elevation is needed for
``/tmp``.

Run it with::

    uv run python develop/hello30.py --inventory single_inventory.json --dry
    uv run python develop/hello30.py --inventory single_inventory.json
    uv run python develop/hello30.py --inventory single_inventory.json --yes
"""

import argparse
import asyncio
import json
import sys
from collections.abc import Generator
from pathlib import Path
from typing import Any

from reemote.core import op
from reemote.hosts import Host
from reemote.modules import files
from reemote.stages import Deploy, StageItem

from reemote import (
    CommandError,
    HostConnectionError,
    InventoryError,
    PrivilegeError,
    format_waves,
    gather_fact,
    run_waves,
    validate_inventory,
)

#: The two files the example writes, matching the greeting example.
GREETING_DEST = "/tmp/reemote-hello.txt"
HOST_DEST = "/tmp/reemote-host.txt"

PROMPT = "Detected changes displayed above, skip this step with --yes"


def _existing_file(value: str) -> Path:
    path = Path(value)
    if not path.is_file():
        raise argparse.ArgumentTypeError(f"not a file: {value}")
    return path


def build_parser() -> argparse.ArgumentParser:
    """Build the parser for the inventory path and run-mode flags."""
    parser = argparse.ArgumentParser(
        description="Write a greeting, read it back, then record the host."
    )
    parser.add_argument(
        "-i",
        "--inventory",
        type=_existing_file,
        required=True,
        help="inventory JSON file",
    )
    parser.add_argument(
        "--dry",
        action="store_true",
        help="preview only: show the run-1 plan and exit without changing hosts",
    )
    parser.add_argument(
        "-y",
        "--yes",
        action="store_true",
        help="apply immediately without previewing or prompting",
    )
    return parser


def confirm(message: str) -> bool:
    """Ask for confirmation, defaulting to no; EOF or interrupt refuses."""
    print(f"\n    {message}")
    try:
        answer = input("    Execute? [y/n] (n): ")
    except (EOFError, KeyboardInterrupt):
        print()
        return False
    return answer.strip().lower() in ("y", "yes")


def deploy_greeting(host: Host) -> Generator[StageItem, Any]:
    """Run 1: write the greeting file, branch-free."""
    yield op(
        files.install,
        name="Write a greeting",
        content="Hello from reemote!\n",
        dest=GREETING_DEST,
        mode="0644",
    )


def build_deploy_host_record(greetings: dict[str, str]) -> Deploy:
    """Run 2 factory: close over the frozen read-back snapshot."""

    def deploy_host_record(host: Host) -> Generator[StageItem, Any]:
        """Record the host name and the greeting read back."""
        yield op(
            files.install,
            name="Record the host name",
            content=f"{host.name} read back: {greetings[host.name]}",
            dest=HOST_DEST,
            mode="0644",
        )

    return deploy_host_record


async def main(argv: list[str] | None = None) -> int:
    parser = build_parser()
    args = parser.parse_args(argv)
    try:
        inventory = json.loads(args.inventory.read_text(encoding="utf-8"))
        validate_inventory(inventory)
    except (OSError, json.JSONDecodeError) as exc:
        print(f"\nERROR: {exc}", file=sys.stderr)
        return 1
    except InventoryError as exc:
        print(f"\nERROR: {exc}", file=sys.stderr)
        return 1

    print(f"== Inventory loaded from {args.inventory} ==")
    print(", ".join(entry["host"] for entry in inventory))

    try:
        # --dry previews run 1 only: run 2 reads the file run 1 writes, so it
        # cannot be previewed honestly without applying run 1 first.
        if args.dry:
            report, _ = await run_waves(inventory, deploy_greeting, dry=True)
            print("\n== Run 1 dry plan (greeting) ==")
            print(format_waves(report))
            print(
                "\nDry run only: no changes made "
                "(run 2 is previewed only after run 1 applies)."
            )
            return 0

        if not args.yes:
            report, _ = await run_waves(inventory, deploy_greeting, dry=True)
            print("\n== Run 1 dry plan (greeting) ==")
            print(format_waves(report))
            if not confirm(PROMPT):
                print("Aborted: no changes were executed.")
                return 0
        else:
            print("\n--> Skipping change detection")

        report, hosts = await run_waves(inventory, deploy_greeting)
        print("\n== Run 1 applied (greeting) ==")
        print(format_waves(report))

        # The read-back snapshot between the runs. run_waves closed the hosts,
        # but connect is lazy, so gather_fact re-opens them; close them again.
        try:
            snapshot = await gather_fact(
                hosts,
                files.FileContents,
                path=GREETING_DEST,
            )
        finally:
            for host in hosts:
                await host.aclose()

        missing = [name for name, content in snapshot.items() if content is None]
        if missing:
            print(
                f"\nERROR: reading {GREETING_DEST} failed on: "
                f"{', '.join(missing)} (file absent after run 1)",
                file=sys.stderr,
            )
            return 1

        greetings: dict[str, str] = {
            name: content for name, content in snapshot.items() if content is not None
        }
        print("\n== Read-back snapshot (files.FileContents) ==")
        for name, content in sorted(greetings.items()):
            print(f"{name}: {content!r}")

        deploy_host_record = build_deploy_host_record(greetings)

        if not args.yes:
            report, _ = await run_waves(inventory, deploy_host_record, dry=True)
            print("\n== Run 2 dry plan (host record) ==")
            print(format_waves(report))
            if not confirm(PROMPT):
                print("Aborted: run 2 not applied (run 1 already applied).")
                return 0

        report, _ = await run_waves(inventory, deploy_host_record)
        print("\n== Run 2 applied (host record) ==")
        print(format_waves(report))
        results = report.results()
        if results:
            print("\n--> Results:")
            print(results)
        return 0
    except (CommandError, HostConnectionError, PrivilegeError) as exc:
        print(f"\nERROR: {exc}", file=sys.stderr)
        return 1


if __name__ == "__main__":
    raise SystemExit(asyncio.run(main()))
