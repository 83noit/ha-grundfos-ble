"""manifest.json is what Home Assistant installs; it must name the versions CI tests against."""

from __future__ import annotations

import json
from pathlib import Path
import tomllib

ROOT = Path(__file__).parent.parent


def _pins(requirements: list[str]) -> dict[str, str]:
    pins = {}
    for requirement in requirements:
        name, sep, version = requirement.partition("==")
        assert sep, f"{requirement} is not pinned exactly"
        pins[name.strip().lower()] = version.strip()
    return pins


def test_manifest_pins_match_pyproject_and_the_lockfile() -> None:
    """The dev group (what CI installs) and uv.lock must pin what the manifest asks for."""
    manifest = json.loads(
        (ROOT / "custom_components" / "grundfos_ble" / "manifest.json").read_text("utf-8")
    )
    pyproject = tomllib.loads((ROOT / "pyproject.toml").read_text("utf-8"))
    lock = tomllib.loads((ROOT / "uv.lock").read_text("utf-8"))
    locked = {package["name"]: package["version"] for package in lock["package"]}

    manifest_pins = _pins(manifest["requirements"])
    dev = [r for r in pyproject["dependency-groups"]["dev"] if r.split("==")[0] in manifest_pins]
    assert manifest_pins == _pins(dev)
    for name, version in manifest_pins.items():
        assert locked.get(name) == version, (
            f"{name}: manifest {version}, uv.lock {locked.get(name)}"
        )
