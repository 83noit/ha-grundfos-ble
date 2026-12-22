"""manifest.json is what Home Assistant installs; CI must test a version it would install.

grundfos-ble is pinned exactly. ble-bond takes a range, so that a new ble-bond 1.x doesn't need a
release of this integration; Home Assistant then installs the newest version in that range,
and uv.lock should be kept at it.
"""

from __future__ import annotations

import json
from pathlib import Path
import tomllib

from packaging.requirements import Requirement
from packaging.specifiers import SpecifierSet

ROOT = Path(__file__).parent.parent


def _specs(requirements: list[str]) -> dict[str, SpecifierSet]:
    specs = {}
    for text in requirements:
        requirement = Requirement(text)
        assert requirement.specifier, f"{text} names no version"
        specs[requirement.name.lower()] = requirement.specifier
    return specs


def test_manifest_requirements_match_pyproject_and_the_lockfile() -> None:
    """The dev group (what CI installs) asks for what the manifest does; uv.lock satisfies it."""
    manifest = json.loads(
        (ROOT / "custom_components" / "grundfos_ble" / "manifest.json").read_text("utf-8")
    )
    pyproject = tomllib.loads((ROOT / "pyproject.toml").read_text("utf-8"))
    lock = tomllib.loads((ROOT / "uv.lock").read_text("utf-8"))
    locked = {package["name"]: package["version"] for package in lock["package"]}

    manifest_specs = _specs(manifest["requirements"])
    dev = [
        r
        for r in pyproject["dependency-groups"]["dev"]
        if Requirement(r).name.lower() in manifest_specs
    ]
    assert manifest_specs == _specs(dev)
    for name, spec in manifest_specs.items():
        assert locked.get(name) in spec, f"{name}: manifest {spec}, uv.lock {locked.get(name)}"


def test_grundfos_ble_is_pinned_exactly() -> None:
    """The protocol library changes with this integration, so it is released in step with it."""
    manifest = json.loads(
        (ROOT / "custom_components" / "grundfos_ble" / "manifest.json").read_text("utf-8")
    )
    spec = _specs(manifest["requirements"])["grundfos-ble"]
    assert [s.operator for s in spec] == ["=="]
