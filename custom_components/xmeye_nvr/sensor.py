"""Platforma sensor — uptime, wersja firmware, liczba podłączonych kanałów.

HDD/storage celowo pominięte: żadna z wypróbowanych nazw configu
(StorageInfo/OPStorageInfo/HddInfo/Hdd/StorageDevice/HDDInfo) nie działa na tym
firmware (`Ret=607` za każdym razem, patrz PROTOCOL_NOTES.md) — priorytet projektu to
weryfikacja na żywym sprzęcie, nie zgadywanie nieistniejącej komendy.

Wszystkie encje tu to `CoordinatorEntity` — dane pochodzą z tego samego pollingu
`NetWork.ChnStatus`/`SystemInfo` co `camera.py` (`coordinator.py`), żadnych
dodatkowych połączeń.
"""
from __future__ import annotations

from datetime import datetime, timedelta, timezone

from homeassistant.components.sensor import (
    SensorDeviceClass,
    SensorEntity,
    SensorStateClass,
)
from homeassistant.config_entries import ConfigEntry
from homeassistant.core import HomeAssistant
from homeassistant.helpers.device_registry import DeviceInfo
from homeassistant.helpers.entity import EntityCategory
from homeassistant.helpers.entity_platform import AddEntitiesCallback
from homeassistant.helpers.update_coordinator import CoordinatorEntity

from .const import CONF_SERIAL, DOMAIN
from .coordinator import XmeyeCoordinator


async def async_setup_entry(
    hass: HomeAssistant,
    entry: ConfigEntry,
    async_add_entities: AddEntitiesCallback,
) -> None:
    """Utwórz encje sensor: uptime, firmware, liczba podłączonych kanałów."""
    coordinator: XmeyeCoordinator = hass.data[DOMAIN][entry.entry_id]
    async_add_entities(
        [
            XmeyeUptimeSensor(coordinator, entry),
            XmeyeFirmwareSensor(coordinator, entry),
            XmeyeConnectedChannelsSensor(coordinator, entry),
        ]
    )


class _XmeyeSensorBase(CoordinatorEntity[XmeyeCoordinator], SensorEntity):
    """Wspólny device_info/unique_id dla sensorów tego rejestratora."""

    _attr_has_entity_name = True

    def __init__(self, coordinator: XmeyeCoordinator, entry: ConfigEntry, key: str) -> None:
        super().__init__(coordinator)
        serial = entry.data[CONF_SERIAL]
        self._attr_unique_id = f"{serial}_{key}"
        self._attr_device_info = DeviceInfo(
            identifiers={(DOMAIN, serial)}, name=entry.title
        )


class XmeyeUptimeSensor(_XmeyeSensorBase):
    """Czas ostatniego uruchomienia (wyliczony z `DeviceRunTime` w SystemInfo)."""

    _attr_name = "Ostatni restart"
    _attr_device_class = SensorDeviceClass.TIMESTAMP
    _attr_entity_category = EntityCategory.DIAGNOSTIC

    def __init__(self, coordinator: XmeyeCoordinator, entry: ConfigEntry) -> None:
        super().__init__(coordinator, entry, "uptime")

    @property
    def native_value(self) -> datetime | None:
        if not self.coordinator.data or self.coordinator.data.uptime_seconds is None:
            return None
        uptime = timedelta(seconds=self.coordinator.data.uptime_seconds)
        return datetime.now(timezone.utc) - uptime


class XmeyeFirmwareSensor(_XmeyeSensorBase):
    """Wersja firmware (SoftWareVersion z SystemInfo)."""

    _attr_name = "Wersja firmware"
    _attr_entity_category = EntityCategory.DIAGNOSTIC

    def __init__(self, coordinator: XmeyeCoordinator, entry: ConfigEntry) -> None:
        super().__init__(coordinator, entry, "firmware")

    @property
    def native_value(self) -> str | None:
        if not self.coordinator.data:
            return None
        return self.coordinator.data.software_version


class XmeyeConnectedChannelsSensor(_XmeyeSensorBase):
    """Liczba kanałów w stanie "Connected" (z NetWork.ChnStatus) - szybki wgląd
    w status rejestratora bez wchodzenia w encje poszczególnych kamer."""

    _attr_name = "Podłączone kanały"
    _attr_icon = "mdi:cctv"
    _attr_state_class = SensorStateClass.MEASUREMENT

    def __init__(self, coordinator: XmeyeCoordinator, entry: ConfigEntry) -> None:
        super().__init__(coordinator, entry, "connected_channels")

    @property
    def native_value(self) -> int | None:
        if not self.coordinator.data:
            return None
        return sum(1 for ch in self.coordinator.data.channels.values() if ch.is_connected)

    @property
    def extra_state_attributes(self) -> dict[str, list[str]] | None:
        if not self.coordinator.data:
            return None
        channels = self.coordinator.data.channels.values()
        return {
            "offline": [ch.name for ch in channels if ch.status == "Offline"],
            "no_config": [ch.name for ch in channels if ch.status == "NoConfig"],
        }
