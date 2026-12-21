# Copyright (c) 2026 Kim Jarvis.
# SPDX-License-Identifier: EPL-2.0

"""Write a greeting.

Run it with the ``local`` action::

    uv run reemote local single_inventory.json develop/hello2.py hello
"""

from reemote.core import op
from reemote.modules import files, server
from reemote.stages import fact

def hello():
    def deploy(host):
        linux_name = yield fact(server.LinuxName)
        yield op(
            files.install,
            content=f"{host.name} is a {linux_name} host.\n",
            dest="/tmp/reemote-host.txt",
        )
        return
    return deploy
