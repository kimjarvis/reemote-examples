# Copyright (c) 2026 Kim Jarvis.
# SPDX-License-Identifier: EPL-2.0

"""Griffe extension exposing the bridged ``reemote.roles`` package to mkdocstrings.

The role modules live in this repository's ``src/reemote/roles`` tree, while
``reemote`` itself is an editable install from ``../reemote`` (a regular
package). At runtime ``zz_reemote_examples_roles.pth`` extends
``reemote.__path__``, but Griffe resolves ``reemote`` statically to the
sibling package's ``__init__.py`` and only searches its directory for
submodules. Hook ``on_package`` to load ``reemote.roles`` from this
repository and register it under the already-loaded ``reemote`` module.
"""

from __future__ import annotations

from pathlib import Path
from typing import Any

from griffe import Extension, Module

ROLES_DIR = Path(__file__).resolve().parent.parent / "src" / "reemote" / "roles"


def _register(module: Module, modules_collection: Any) -> None:
    modules_collection.set_member(module.path, module)
    for member in module.members.values():
        if isinstance(member, Module):
            _register(member, modules_collection)


class BridgeRoles(Extension):
    """Attach this repository's ``roles`` package under ``reemote``."""

    def on_package(self, *, pkg: Module, loader: Any, **kwargs: Any) -> None:
        """Load and attach ``reemote.roles`` once ``reemote`` is loaded."""
        if pkg.path != "reemote" or "roles" in pkg.members:
            return
        init = ROLES_DIR / "__init__.py"
        if not init.is_file():
            return
        roles_mod = loader._load_module("roles", init, submodules=True, parent=pkg)
        pkg.set_member("roles", roles_mod)
        _register(roles_mod, loader.modules_collection)


def load() -> BridgeRoles:
    """Return the extension instance for Griffe."""
    return BridgeRoles()
