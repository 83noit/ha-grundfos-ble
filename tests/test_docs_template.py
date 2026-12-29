"""The run-time estimate in docs/switched-pumps.md, run as it stands on that page."""

from __future__ import annotations

from datetime import timedelta
from pathlib import Path
import re

from freezegun.api import FrozenDateTimeFactory
from homeassistant.core import HomeAssistant
from homeassistant.setup import async_setup_component
from homeassistant.util.yaml import parse_yaml
import pytest
from pytest_homeassistant.common import async_fire_time_changed

PAGE = Path(__file__).parent.parent / "docs" / "switched-pumps.md"
TOTAL = "sensor.my_pump_operating_time_since_commissioning"
RUN = "sensor.my_pump_current_run_time"
STARTS = "sensor.my_pump_start_count"
ESTIMATE = "sensor.my_pump_operating_time_estimated"
SAVED = 65_088  # seconds: 18.08 h


class Pump:
    """The pump's three sensors, and the estimate made from them."""

    def __init__(self, hass: HomeAssistant, freezer: FrozenDateTimeFactory) -> None:
        self.hass = hass
        self.freezer = freezer

    async def read(self, starts: int, saved: int, run: int, unit: str = "h") -> None:
        hours = {"unit_of_measurement": unit}
        self.hass.states.async_set(STARTS, str(starts))
        self.hass.states.async_set(TOTAL, str((saved + run) / 3600), hours)
        self.hass.states.async_set(RUN, str(run / 3600), hours)
        await self._settle()

    async def _settle(self) -> None:
        """Let the two seconds pass that the trigger waits for."""
        await self.hass.async_block_till_done()
        self.freezer.tick(timedelta(seconds=3))
        async_fire_time_changed(self.hass)
        await self.hass.async_block_till_done()

    async def power_off(self) -> None:
        for entity_id in (STARTS, TOTAL, RUN):
            self.hass.states.async_set(entity_id, "unavailable")
        await self._settle()

    @property
    def state(self) -> str:
        found = self.hass.states.get(ESTIMATE)
        assert found is not None
        return found.state

    @property
    def seconds(self) -> float:
        return float(self.state) * 3600


@pytest.fixture
async def pump(hass: HomeAssistant, freezer: FrozenDateTimeFactory, tmp_path: Path) -> Pump:
    hass.config.config_dir = str(tmp_path)  # the template integration writes blueprints there
    blocks = re.findall(r"```yaml\n(.*?)```", PAGE.read_text(encoding="utf-8"), re.DOTALL)
    config = parse_yaml(blocks[0])
    assert isinstance(config, dict)
    assert await async_setup_component(hass, "template", config)
    await hass.async_block_till_done()
    return Pump(hass, freezer)


async def test_it_counts_runs_the_pump_forgets(pump: Pump) -> None:
    for starts in range(10, 14):
        await pump.read(starts, SAVED, 20)
        await pump.read(starts, SAVED, 121)
        await pump.power_off()
    assert pump.seconds == pytest.approx(SAVED + 4 * 121, abs=0.1)


async def test_it_counts_a_saved_run_once(pump: Pump) -> None:
    await pump.read(10, SAVED, 20)
    await pump.read(10, SAVED, 280)
    await pump.power_off()
    await pump.read(11, SAVED + 300, 20)  # all of the last run was saved
    assert pump.seconds == pytest.approx(SAVED + 320, abs=0.1)


async def test_a_clock_that_steps_back_takes_nothing_off(pump: Pump) -> None:
    await pump.read(10, SAVED, 20)
    pump.freezer.tick(timedelta(hours=-1))
    await pump.read(10, SAVED, 120)
    assert pump.seconds == pytest.approx(SAVED + 120, abs=0.1)


async def test_it_waits_while_the_sensors_are_not_in_hours(pump: Pump) -> None:
    await pump.read(10, SAVED, 20, unit="min")
    assert pump.state == "unknown"
    await pump.read(10, SAVED, 60)
    assert pump.seconds == pytest.approx(SAVED + 60, abs=0.1)
