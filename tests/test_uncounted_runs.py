"""The notice about runs missing from the operating time, on a pump whose power is switched."""

from __future__ import annotations

from homeassistant.core import HomeAssistant
from homeassistant.helpers import entity_registry as er
from homeassistant.helpers import issue_registry as ir
import pytest
from pytest_homeassistant.common import MockConfigEntry

from custom_components.grundfos_ble.const import (
    DOMAIN,
    ISSUE_RUNS_NOT_COUNTED,
    SWITCHED_PUMPS_URL,
)
from custom_components.grundfos_ble.coordinator import GrundfosCoordinator, PumpData
from grundfos_ble import Statistics

from .conftest import PUMP_ADDRESS

SAVED = 65_088  # 18.08 h


def _enable(hass: HomeAssistant, entry: MockConfigEntry) -> str:
    return (
        er.async_get(hass)
        .async_get_or_create(
            "sensor",
            DOMAIN,
            f"{PUMP_ADDRESS}_operating_time",
            config_entry=entry,
            disabled_by=None,
        )
        .entity_id
    )


@pytest.fixture
async def coordinator(
    hass: HomeAssistant, config_entry_full: MockConfigEntry
) -> GrundfosCoordinator:
    config_entry_full.add_to_hass(hass)
    _enable(hass, config_entry_full)
    assert await hass.config_entries.async_setup(config_entry_full.entry_id)
    await hass.async_block_till_done()
    coordinator: GrundfosCoordinator = config_entry_full.runtime_data
    return coordinator


def _read(coordinator: GrundfosCoordinator, starts: int, saved: int, run: int) -> None:
    coordinator._accept(PumpData(statistics=Statistics(starts, 1, 1, saved + run, run, run, 1, 1)))


def _notice(coordinator: GrundfosCoordinator) -> ir.IssueEntry | None:
    return ir.async_get(coordinator.hass).async_get_issue(
        DOMAIN, f"{ISSUE_RUNS_NOT_COUNTED}_{coordinator.entry.entry_id}"
    )


def _lose_runs(coordinator: GrundfosCoordinator, first: int, count: int) -> None:
    for starts in range(first, first + count):
        for run in (20, 85, 121):
            _read(coordinator, starts, SAVED, run)


async def test_three_runs_in_a_row_that_are_not_counted_raise_it(
    coordinator: GrundfosCoordinator,
) -> None:
    _lose_runs(coordinator, 10, 3)  # two known lost, the third still under way
    assert _notice(coordinator) is None
    _lose_runs(coordinator, 13, 1)
    notice = _notice(coordinator)
    assert notice is not None
    assert notice.learn_more_url == SWITCHED_PUMPS_URL
    assert not notice.is_fixable


async def test_a_second_of_rounding_does_not_hide_a_lost_run(
    coordinator: GrundfosCoordinator,
) -> None:
    for starts, wobble in enumerate((0, 1, 0, 1), start=10):
        _read(coordinator, starts, SAVED + wobble, 60)
    assert _notice(coordinator) is not None


async def test_a_counted_run_closes_it(coordinator: GrundfosCoordinator) -> None:
    _lose_runs(coordinator, 10, 4)
    assert _notice(coordinator) is not None
    _read(coordinator, 14, SAVED + 300, 20)
    assert _notice(coordinator) is None
    _read(coordinator, 15, SAVED + 300, 20)
    assert _notice(coordinator) is None  # it counts from the start again


async def test_it_comes_up_once_per_start_up(coordinator: GrundfosCoordinator) -> None:
    _lose_runs(coordinator, 10, 4)
    _read(coordinator, 14, SAVED + 300, 20)
    assert _notice(coordinator) is None
    _read(coordinator, 15, SAVED, 20)
    _lose_runs(coordinator, 16, 5)
    assert coordinator._uncounted_runs >= 3
    assert _notice(coordinator) is None


async def test_ignoring_it_is_for_good(
    hass: HomeAssistant, coordinator: GrundfosCoordinator
) -> None:
    _lose_runs(coordinator, 10, 4)
    notice = _notice(coordinator)
    assert notice is not None
    ir.async_ignore_issue(hass, DOMAIN, notice.issue_id, True)
    _read(coordinator, 14, SAVED + 300, 20)  # a counted run would close it
    entry = coordinator.entry
    assert await hass.config_entries.async_reload(entry.entry_id)
    await hass.async_block_till_done()
    again: GrundfosCoordinator = entry.runtime_data
    assert again is not coordinator
    _lose_runs(again, 20, 5)
    notice = _notice(again)
    assert notice is not None
    assert notice.dismissed_version is not None
    assert await hass.config_entries.async_remove(entry.entry_id)
    assert _notice(again) is None


async def test_a_long_run_that_loses_its_last_minutes_is_no_reason(
    coordinator: GrundfosCoordinator,
) -> None:
    for day in range(6):
        saved = SAVED + day * 3600
        _read(coordinator, 10 + day, saved, 20)
        _read(coordinator, 10 + day, saved, 3830)  # 230 s of it are lost
    assert _notice(coordinator) is None


async def test_another_pump_starts_over(coordinator: GrundfosCoordinator) -> None:
    _lose_runs(coordinator, 10, 3)
    _read(coordinator, 1, 0, 20)
    assert coordinator._uncounted_runs == 0
    assert _notice(coordinator) is None


async def test_missing_values_are_ignored(coordinator: GrundfosCoordinator) -> None:
    _lose_runs(coordinator, 10, 2)
    coordinator._accept(PumpData(statistics=Statistics(None, None, None, None)))
    _lose_runs(coordinator, 12, 2)
    assert _notice(coordinator) is not None


async def test_only_for_those_who_show_the_operating_time(
    hass: HomeAssistant, coordinator: GrundfosCoordinator
) -> None:
    entity_id = _enable(hass, coordinator.entry)  # type: ignore[arg-type]
    er.async_get(hass).async_update_entity(entity_id, disabled_by=er.RegistryEntryDisabler.USER)
    _lose_runs(coordinator, 10, 5)
    assert _notice(coordinator) is None


async def test_it_goes_when_the_entry_is_unloaded(
    hass: HomeAssistant, coordinator: GrundfosCoordinator
) -> None:
    _lose_runs(coordinator, 10, 4)
    assert _notice(coordinator) is not None
    assert await hass.config_entries.async_unload(coordinator.entry.entry_id)
    assert _notice(coordinator) is None
