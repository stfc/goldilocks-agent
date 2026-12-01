"""The docs say only what the code and compose files do: their relative links
and anchors resolve, the README links absolutely (GHCR renders it), the
settings and `poe` tasks they name exist, and `configuration.md`'s table of
what `docker-compose.yml` sets matches that file. File reads only.
"""

from __future__ import annotations

import re
import tomllib
from pathlib import Path

import pytest
import yaml

REPO_ROOT = Path(__file__).resolve().parents[1]
DOCS = sorted(
    path
    for path in (REPO_ROOT / "docs").glob("*.md")
    # The design document is an internal dated log, not maintained docs.
    if path.name != "goldilocks-agent-design.md"
)
PAGES = [
    REPO_ROOT / "README.md",
    REPO_ROOT / "AGENTS.md",
    *DOCS,
    REPO_ROOT / "app" / "README.md",
    REPO_ROOT / "app" / "e2e" / "README.md",
    *sorted((REPO_ROOT / "deploy" / "stfc-cloud").glob("*.md")),
    REPO_ROOT / "deploy" / "stfc-cloud" / "analytics" / "README.md",
]
_LINK = re.compile(r"(?<!!)\[[^\]]*\]\(([^)\s]+)\)")
_FENCE = re.compile(r"^```.*?^```", re.MULTILINE | re.DOTALL)


def _prose(path: Path) -> str:
    """The page without its fenced code blocks."""
    return _FENCE.sub("", path.read_text("utf-8"))


def _links(path: Path) -> list[str]:
    return _LINK.findall(_prose(path))


def _slug(heading: str) -> str:
    """A heading's anchor, as GitHub and MkDocs both make it for these pages."""
    text = re.sub(r"[`*_]", "", heading).strip().lower()
    text = re.sub(r"[^\w\- ]", "", text)
    return text.replace(" ", "-")


def _anchors(path: Path) -> set[str]:
    return {
        _slug(match)
        for match in re.findall(r"^#{1,6} +(.+?) *$", _prose(path), re.MULTILINE)
    }


def _rel(path: Path) -> str:
    return str(path.relative_to(REPO_ROOT))


@pytest.mark.parametrize("page", PAGES, ids=_rel)
def test_relative_links_and_anchors_resolve(page: Path) -> None:
    broken = []
    for target in _links(page):
        if re.match(r"[a-z]+:", target):
            continue
        file_part, _, anchor = target.partition("#")
        linked = (page.parent / file_part).resolve() if file_part else page
        if not linked.exists() or (
            anchor and linked.suffix == ".md" and anchor not in _anchors(linked)
        ):
            broken.append(target)
    assert broken == []


def test_the_readme_links_absolutely() -> None:
    # GHCR's package pages render README.md away from the repository.
    relative = [
        target
        for target in _links(REPO_ROOT / "README.md")
        if not target.startswith("https://")
    ]
    assert relative == []


def _settings_read_by_code() -> set[str]:
    source = "\n".join(
        path.read_text("utf-8")
        for path in (REPO_ROOT / "src" / "goldilocks_agent").rglob("*.py")
    )
    return set(re.findall(r'"(GOLDILOCKS_[A-Z_]+)"', source))


def test_the_settings_the_docs_name_are_read_by_the_code() -> None:
    compose_variables = {
        name
        for path in (
            REPO_ROOT / "docker-compose.yml",
            REPO_ROOT / "deploy" / "stfc-cloud" / "docker-compose.yml",
        )
        for name in re.findall(r"\$\{([A-Z_]+)", path.read_text("utf-8"))
    }
    named = {
        name
        for page in PAGES
        for name in re.findall(r"\bGOLDILOCKS_AGENT_[A-Z_]+\b", page.read_text("utf-8"))
    }
    assert named - _settings_read_by_code() - compose_variables == set()


def test_development_lists_every_setting_the_code_reads() -> None:
    page = (REPO_ROOT / "docs" / "development.md").read_text("utf-8")
    settings = page.split("## Settings", 1)[1].split("\n## ", 1)[0]
    listed = set(re.findall(r"`(GOLDILOCKS_[A-Z_]+)`", settings))
    assert _settings_read_by_code() - listed == set()


def test_the_poe_tasks_the_docs_name_exist() -> None:
    pyproject = tomllib.loads((REPO_ROOT / "pyproject.toml").read_text("utf-8"))
    tasks = set(pyproject["tool"]["poe"]["tasks"])
    named = {
        name
        for page in PAGES
        for name in re.findall(r"\bpoe ([a-z][a-z0-9-]*)", page.read_text("utf-8"))
    }
    assert named - tasks == set()


def test_configuration_lists_what_the_compose_file_sets() -> None:
    compose = yaml.safe_load((REPO_ROOT / "docker-compose.yml").read_text("utf-8"))
    environment = compose["services"]["agent"]["environment"]
    page = (REPO_ROOT / "docs" / "configuration.md").read_text("utf-8")
    table = page.split("## What the compose file sets", 1)[1].split("\n## ", 1)[0]
    documented = dict(re.findall(r"^\| `([A-Z_]+)` \| `([^`]*)` \|", table, re.M))
    keys = page.split("## API keys", 1)[1].split("\n## ", 1)[0]

    assert documented == {
        name: str(value) for name, value in environment.items() if value is not None
    }
    # Unset entries pass a key through from `.env`: the API keys table.
    for name, value in environment.items():
        if value is None:
            assert f"`{name}`" in keys
