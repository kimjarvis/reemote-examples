# Copyright (c) 2026 Kim Jarvis.
# SPDX-License-Identifier: EPL-2.0

"""Offline checks for the prose, sections, and navigation of proxmox.md.

The ``scripts/`` programs the article quotes are not shipped in this repository,
so tests that imported or read those scripts are omitted.
"""

import re
from pathlib import Path

from tests.navigation import nav_targets

REPO_ROOT = Path(__file__).resolve().parent.parent.parent
ARTICLE = REPO_ROOT / "docs" / "articles" / "proxmox.md"

PYTHON_FENCE = re.compile(r"```python\n(.*?)\n```", re.DOTALL)
JSON_FENCE = re.compile(r"```json\n(.*?)\n```", re.DOTALL)
BASH_FENCE = re.compile(r"```bash\n(.*?)\n```", re.DOTALL)
TITLE = "# Automate a Proxmox Lab with Python\n"

#: The two fact-only programs this article adds.
NEW_SCRIPTS = ("qm_inventory", "qm_guest_report")
#: The two programs that build and rebuild guests, quoted in excerpts.
CARRIED_SCRIPTS = ("initilize_templates", "reinitilize_dev_hosts")
ALL_SCRIPTS = NEW_SCRIPTS + CARRIED_SCRIPTS


SECTIONS = (
    "## Why templates, and why cloud images",
    "## What qm does on a Proxmox node",
    "## The Reemote qm module",
    "## Inventory for a real Proxmox node",
    "## The programs this article drives",
    "## Read the node before you touch it",
    "## Build the templates from the cloud images",
    "## Clone the templates into a test fleet",
    "## Build the test environment end to end",
    "## Test the examples",
    "## Further information",
    "## References",
    "## Implementation summary",
)

#: Detail that belongs in the body, never in the two opening paragraphs.
COMMAND_DETAIL = ("`qm create`", "`qm set`", "`pvesh get", "`qm template`")


def block_after(text: str, marker: str) -> str:
    """The prose and fences between one marker and the next level-2 heading."""
    return text.split(marker, 1)[1].split("\n## ", 1)[0]


def first_command_block_after(text: str, marker: str) -> str:
    """The one ``bash`` fence a workflow marker introduces."""
    return BASH_FENCE.search(text.split(marker, 1)[1]).group(1)


# --- the article's own shape -------------------------------------------------


def test_the_article_opens_with_its_title():
    assert ARTICLE.read_text(encoding="utf-8").startswith(TITLE)


def test_the_opening_paragraphs_motivate_rather_than_specify():
    paragraphs = ARTICLE.read_text(encoding="utf-8").split("\n\n")
    assert paragraphs[0] == TITLE.strip()

    motivation = paragraphs[1]
    assert "Reemote" not in motivation
    assert "distribution" in motivation
    assert "test" in motivation

    hypervisor = paragraphs[2]
    assert "Proxmox VE" in hypervisor
    assert "`qm`" in hypervisor

    introduction = paragraphs[3]
    assert "pure-Python configuration-management library" in introduction
    assert "https://reemote.org/drivers/" in introduction

    # The command grammar belongs in the body, not in the opening.
    for paragraph in (motivation, hypervisor, introduction):
        for detail in COMMAND_DETAIL:
            assert detail not in paragraph, detail


def test_the_article_motivates_templates_from_cloud_images():
    text = ARTICLE.read_text(encoding="utf-8")
    section = block_after(text, "## Why templates, and why cloud images")
    assert "cloud images" in section
    assert "cloud-init" in section
    assert "template" in section
    assert "one prepared guest can become many" in section
    assert "reinitialized" in section
    assert "`pvesh`" in section


def test_the_family_initialization_note_follows_the_image_table():
    """Right after the table: the one place the recipe is not uniform."""
    text = ARTICLE.read_text(encoding="utf-8")
    section = block_after(text, "## Why templates, and why cloud images")
    lines = section.splitlines()
    last_row = max(index for index, line in enumerate(lines) if line.startswith("| "))
    note = "\n".join(lines[last_row:])

    # it sits between the table and the paragraph about fetching the images
    assert note.index("ciuser") < note.index("IMAGES_PATH")

    for family in ("**Ubuntu**", "**RedHat**", "**Alpine**"):
        assert family in note, family
    assert "`--ciuser supervisor`" in note
    assert "`--ciupgrade 0 --ciuser supervisor`" in note
    # Alpine keeps the login the image ships, so --ciuser stays unset
    assert "no `--ciuser` at all" in note
    assert "`alpine`" in note


def test_the_article_credits_no_other_author_or_article():
    """The examples stand on their own: only Reemote's own sources are named."""
    text = ARTICLE.read_text(encoding="utf-8")
    for marker in ("dev.to", "gist.github.com", "sebos", "zidenis"):
        assert marker not in text, marker


def test_the_article_never_mentions_the_demo_fleet_script():
    """Only the three-guest dev fleet is built here; the seven-guest script is
    not part of this article and must not be named."""
    text = ARTICLE.read_text(encoding="utf-8")
    assert "reinitilize_hosts" not in text
    assert "reinitilize_dev_hosts" in text


def test_the_qm_module_page_is_described():
    text = ARTICLE.read_text(encoding="utf-8")
    section = block_after(text, "## The Reemote qm module")
    assert "https://reemote.org/modules/qm/" in section
    assert "QemuVms" in section
    assert "QemuLocalNode" in section
    assert "seven facts and twelve operations" in section
    assert "`qm.disk`" in section


def test_the_further_information_section_names_the_background_notes():
    text = ARTICLE.read_text(encoding="utf-8")
    section = text.split("## Further information", 1)[1].split("\n## ", 1)[0]
    background = "https://www.stephane-robert.info/en/docs/proxmox/fundamentals/"
    assert background in section
    assert "https://reemote.org/modules/qm/" in section


def test_sections_run_in_execution_order():
    text = ARTICLE.read_text(encoding="utf-8")
    positions = [text.index(heading) for heading in SECTIONS]
    assert positions == sorted(positions)


def test_the_canonical_container_quickstart_is_gone():
    text = ARTICLE.read_text(encoding="utf-8")
    assert "## Try the canonical example first" not in text
    assert "hello.py" not in text


def test_the_inventory_section_introduces_the_real_node():
    text = ARTICLE.read_text(encoding="utf-8")
    section = block_after(text, "## Inventory for a real Proxmox node")
    assert "192.168.0.20" in section
    assert "standalone" in section
    assert "known_hosts" in section
    assert "`SUDO = True`" in section
    assert "all four scripts" in section


def test_the_example_index_lists_every_script():
    text = ARTICLE.read_text(encoding="utf-8")
    index = block_after(text, "## The programs this article drives")
    for name in ALL_SCRIPTS:
        assert f"`scripts/{name}.py`" in index
    assert "uv sync --group dev" in index


def test_the_example_index_links_every_script_to_github():
    text = ARTICLE.read_text(encoding="utf-8")
    index = block_after(text, "## The programs this article drives")
    for name in ALL_SCRIPTS:
        link = (
            f"[`scripts/{name}.py`]"
            f"(https://github.com/kimjarvis/reemote/blob/main/scripts/{name}.py)"
        )
        assert link in index, name


def test_the_workflow_sequences_are_the_three_commands():
    text = ARTICLE.read_text(encoding="utf-8")
    initial = first_command_block_after(text, "<!-- initial-workflow -->")
    converged = first_command_block_after(text, "<!-- converged-workflow -->")

    build = "uv run python scripts/initilize_templates.py --apply"
    fleet = "uv run python scripts/reinitilize_dev_hosts.py --apply"
    check = "uv run python scripts/qm_guest_report.py --check"
    assert initial.index(build) < initial.index(fleet) < initial.index(check)

    # the rebuild is destructive, so it is deliberately absent from the repeat
    assert build in converged
    assert check in converged
    assert fleet not in converged


# --- every Python fence is a real extract ------------------------------------


def test_navigation_registers_the_article():
    # The navigation label is the site's own choice; the path is what this gate
    # pins, so a relabelled entry still counts as registered.
    assert "articles/proxmox.md" in nav_targets()


# --- qm_inventory.py, offline ------------------------------------------------


# --- qm_guest_report.py, offline ---------------------------------------------


# --- initilize_templates.py, offline ------------------------------------------


