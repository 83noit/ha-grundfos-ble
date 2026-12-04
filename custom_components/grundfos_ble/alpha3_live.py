"""Local experimental ALPHA3 sensors, explicitly enabled in entry options."""

from __future__ import annotations

import asyncio
from contextlib import suppress
from datetime import date, datetime, timedelta
from decimal import Decimal
import logging
import time
from typing import TYPE_CHECKING, Any

from homeassistant.components import bluetooth
from homeassistant.components.sensor import (
    SensorDeviceClass,
    SensorEntity,
    SensorEntityDescription,
    SensorStateClass,
)
from homeassistant.config_entries import ConfigEntry
from homeassistant.const import EntityCategory, Platform
from homeassistant.core import HomeAssistant
from homeassistant.helpers.device_registry import DeviceInfo
from homeassistant.helpers.typing import StateType
from homeassistant.helpers.update_coordinator import (
    CoordinatorEntity,
    DataUpdateCoordinator,
    UpdateFailed,
)

from grundfos_ble import BleTransport, GrundfosError, parse_advertisement

from .alpha3_poll import read_snapshot

if TYPE_CHECKING:
    from .alpha3_controls import Alpha3Controls
    from .alpha3_prober import Alpha3Prober

OPT_ALPHA3_LIVE = "alpha3_live"
_LOGGER = logging.getLogger(__name__)


def live_enabled(entry: ConfigEntry[Any]) -> bool:
    """Opt-in plus exact previously recorded model and firmware."""
    if not entry.options.get(OPT_ALPHA3_LIVE, False):
        return False
    return (
        entry.data.get("collect_only") is True
        and (entry.data.get("family"), entry.data.get("type")) == (52, 1)
        and entry.data.get("model") == "6m GSC ALPHA3 B"
        and entry.data.get("software_version") == "99365052V01.00.06.00429"
        and entry.data.get("ble_software_version") == "99365068V03.00.06.00001"
    )


type Alpha3ConfigEntry = ConfigEntry[Alpha3Coordinator]


class Alpha3Coordinator(DataUpdateCoordinator["dict[str, Any]"]):
    """One serialized poll per minute through the adapter holding the bond."""

    # Set by alpha3_app.async_prepare_app before the first refresh.
    controls: Alpha3Controls | None
    prober: Alpha3Prober | None
    platforms: list[Platform]

    def __init__(self, hass: HomeAssistant, entry: ConfigEntry[Any]) -> None:
        super().__init__(
            hass,
            _LOGGER,
            name="Grundfos ALPHA3",
            config_entry=entry,
            update_interval=timedelta(seconds=60),
        )
        self.address: str = entry.data["address"]
        self.source: str = entry.data["paired_source"]
        self.poll_task: asyncio.Task[Any] | None = None
        self.stopping = False
        self.paused = False
        self.snapshot_options: dict[str, bool] = {}
        self.device_info = DeviceInfo(
            identifiers={("grundfos_ble", self.address)},
            manufacturer="Grundfos",
            model="ALPHA3 25-60 180 (Model B)",
            name="Grundfos ALPHA3",
            sw_version=entry.data["software_version"],
        )

    async def _async_update_data(self) -> dict[str, Any]:
        if self.stopping or self.paused:
            raise UpdateFailed("Polling stopped")
        self.poll_task = asyncio.current_task()
        try:
            info = bluetooth.async_last_service_info(self.hass, self.address, connectable=True)
            if info is None or time.monotonic() - info.time > 40:
                raise UpdateFailed("No recent pump advertisement; GO Remote may be connected")
            advertisement = parse_advertisement(
                info.service_data.get("0000fe5d-0000-1000-8000-00805f9b34fb", b"")
            )
            if advertisement and advertisement.button_pressed:
                raise UpdateFailed("Bluetooth button window reserved for GO Remote")
            paths = bluetooth.async_scanner_devices_by_address(
                self.hass, self.address, connectable=True
            )
            device = next((p.ble_device for p in paths if p.scanner.source == self.source), None)
            if device is None:
                raise UpdateFailed("The bonded local adapter is unavailable")
            transport = BleTransport(
                device,
                name="Grundfos ALPHA3",
                pairing=False,
                max_attempts=1,
                connect_timeout=10.0,
            )
            return await read_snapshot(
                transport, expected_source=self.source, **self.snapshot_options
            )
        except (GrundfosError, ValueError, TimeoutError) as err:
            # Do not log exception text containing Bluetooth addresses or frames.
            raise UpdateFailed(f"ALPHA3 reading failed ({type(err).__name__})") from None
        finally:
            self.poll_task = None

    def pause_polling(self) -> None:
        """Stop scheduled polls from reading the pump (a running one finishes)."""
        self.paused = True

    async def async_wait_idle(self) -> None:
        """Wait for a running poll of another task to end."""
        task = self.poll_task
        if task is not None and task is not asyncio.current_task():
            with suppress(Exception):
                await asyncio.shield(task)

    def resume_polling(self) -> None:
        """Allow scheduled polls again."""
        self.paused = False

    async def async_stop(self) -> None:
        """Cancel an active BLE poll and remove all scheduled updates."""
        self.stopping = True
        await self.async_shutdown()
        task = self.poll_task
        if task is not None and task is not asyncio.current_task():
            task.cancel()
            with suppress(asyncio.CancelledError):
                await task


SENSORS = (
    SensorEntityDescription(
        key="flow_m3h",
        name="Durchfluss geschätzt",
        native_unit_of_measurement="m³/h",
        device_class=SensorDeviceClass.VOLUME_FLOW_RATE,
        state_class=SensorStateClass.MEASUREMENT,
        suggested_display_precision=2,
    ),
    SensorEntityDescription(
        key="head_m",
        name="Förderhöhe geschätzt",
        native_unit_of_measurement="m",
        icon="mdi:water-pump",
        state_class=SensorStateClass.MEASUREMENT,
        suggested_display_precision=2,
    ),
    SensorEntityDescription(
        key="power_w",
        name="Leistung",
        native_unit_of_measurement="W",
        device_class=SensorDeviceClass.POWER,
        state_class=SensorStateClass.MEASUREMENT,
        suggested_display_precision=1,
    ),
    SensorEntityDescription(
        key="speed_rpm",
        name="Drehzahl",
        native_unit_of_measurement="rpm",
        icon="mdi:rotate-right",
        state_class=SensorStateClass.MEASUREMENT,
        suggested_display_precision=0,
    ),
    SensorEntityDescription(
        key="voltage_v",
        name="Spannung",
        native_unit_of_measurement="V",
        device_class=SensorDeviceClass.VOLTAGE,
        state_class=SensorStateClass.MEASUREMENT,
        suggested_display_precision=1,
    ),
    SensorEntityDescription(
        key="current_a",
        name="Strom",
        native_unit_of_measurement="A",
        device_class=SensorDeviceClass.CURRENT,
        state_class=SensorStateClass.MEASUREMENT,
        suggested_display_precision=3,
    ),
    SensorEntityDescription(
        key="energy_kwh",
        name="Energie",
        native_unit_of_measurement="kWh",
        device_class=SensorDeviceClass.ENERGY,
        state_class=SensorStateClass.TOTAL_INCREASING,
        suggested_display_precision=1,
    ),
    SensorEntityDescription(
        key="operating_time_s",
        name="Betriebszeit",
        native_unit_of_measurement="s",
        suggested_unit_of_measurement="h",
        device_class=SensorDeviceClass.DURATION,
        state_class=SensorStateClass.TOTAL_INCREASING,
        entity_category=EntityCategory.DIAGNOSTIC,
        suggested_display_precision=0,
    ),
    SensorEntityDescription(
        key="start_count",
        name="Anzahl Starts",
        icon="mdi:counter",
        state_class=SensorStateClass.TOTAL_INCREASING,
        entity_category=EntityCategory.DIAGNOSTIC,
    ),
    SensorEntityDescription(
        key="last_success",
        name="Letzte Messung",
        device_class=SensorDeviceClass.TIMESTAMP,
    ),
)


class Alpha3Sensor(CoordinatorEntity[Alpha3Coordinator], SensorEntity):
    """A fresh read-only value; never restore old readings as live data."""

    _attr_has_entity_name = True

    def __init__(
        self, coordinator: Alpha3Coordinator, description: SensorEntityDescription
    ) -> None:
        super().__init__(coordinator)
        self.entity_description = description
        self._attr_unique_id = f"{coordinator.address}_alpha3_{description.key}"
        self._attr_device_info = coordinator.device_info

    @property
    def available(self) -> bool:
        """Available while the last poll delivered this value."""
        return (
            super().available
            and self.coordinator.data is not None
            and self.coordinator.data.get(self.entity_description.key) is not None
        )

    @property
    def native_value(self) -> StateType | date | datetime | Decimal:
        """Return the fresh value of this sensor's key."""
        if not self.available:
            return None
        value: StateType | date | datetime | Decimal = self.coordinator.data[
            self.entity_description.key
        ]
        return value

    @property
    def extra_state_attributes(self) -> dict[str, Any]:
        """Mark the sensors as experimental."""
        return {
            "experimental": True,
            "display_comparison_pending": True,
            "poll_interval_seconds": 60,
        }
