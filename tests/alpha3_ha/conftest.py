"""Real HA fixtures; Bluetooth is mocked by the official test package."""

import pytest


@pytest.fixture(autouse=True)
def custom_integrations(enable_custom_integrations):
    """Allow the integration built alongside this tests directory."""


@pytest.fixture(autouse=True)
def bluetooth_stack(enable_bluetooth):
    """Use a simulated adapter; never connect to the host Bluetooth stack."""
