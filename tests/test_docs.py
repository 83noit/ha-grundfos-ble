"""The documentation pages: every link leads somewhere, and every YAML example parses."""

from __future__ import annotations

from pathlib import Path
import re

from homeassistant.util.yaml import parse_yaml
import pytest

ROOT = Path(__file__).parent.parent
DOCS = ROOT / "docs"
PAGES = [ROOT / "README.md", ROOT / "SUPPORT.md", ROOT / "CHANGELOG.md", *sorted(DOCS.glob("*.md"))]
ON_MAIN = re.compile(
    r"https://github\.com/83noit/ha-grundfos-ble/blob/main/([\w./-]+)(?:#([\w-]+))?"
)
LINKED_FROM_RELEASES = ("new-pump.md", "switched-pumps.md")
"""Repair notices of released versions link to these on ``main``: never rename or remove one."""


def _text(path: Path) -> str:
    return path.read_text(encoding="utf-8")


def _anchors(page: Path) -> set[str]:
    """The anchors GitHub gives the page's headings."""
    headings = re.findall(r"^#+ (.+)$", _text(page), re.MULTILINE)
    return {re.sub(r"[^\w\- ]", "", h.lower()).replace(" ", "-") for h in headings}


def _broken(target: Path, anchor: str) -> bool:
    if not target.exists():
        return True
    return bool(anchor) and anchor not in _anchors(target)


@pytest.mark.parametrize("page", PAGES, ids=lambda p: str(p.relative_to(ROOT)))
def test_links_between_pages_lead_somewhere(page: Path) -> None:
    broken = []
    for link in re.findall(r"\]\(([^)\s]+)\)", _text(page)):
        if on_main := ON_MAIN.fullmatch(link):
            target, anchor = ROOT / on_main[1], on_main[2] or ""
        elif "://" in link:
            continue
        else:
            path, _, anchor = link.partition("#")
            target = page.parent / path if path else page
        if _broken(target, anchor):
            broken.append(link)
    assert broken == []


def test_links_from_the_code_and_the_issue_forms_lead_somewhere() -> None:
    files = [
        path
        for folder in (ROOT / "custom_components", ROOT / ".github")
        for path in folder.rglob("*")
        if path.suffix in {".py", ".json", ".yml", ".yaml"}
    ]
    links = [match for path in files for match in ON_MAIN.finditer(_text(path))]
    assert links
    assert [m[0] for m in links if _broken(ROOT / m[1], m[2] or "")] == []


@pytest.mark.parametrize("name", LINKED_FROM_RELEASES)
def test_pages_that_released_versions_link_to_stay(name: str) -> None:
    assert (DOCS / name).exists()


def test_the_index_lists_every_page() -> None:
    index = _text(DOCS / "README.md")
    missing = [p.name for p in DOCS.glob("*.md") if p.name != "README.md" and p.name not in index]
    assert missing == []


@pytest.mark.parametrize("page", PAGES, ids=lambda p: str(p.relative_to(ROOT)))
def test_yaml_examples_parse(page: Path) -> None:
    for block in re.findall(r"^```yaml\n(.*?)^```", _text(page), re.DOTALL | re.MULTILINE):
        assert isinstance(parse_yaml(block), dict | list)
