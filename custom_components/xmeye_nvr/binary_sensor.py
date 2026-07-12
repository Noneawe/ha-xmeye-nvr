"""Platforma binary_sensor — push AlarmInfo (ruch/twarz/human detection) per kanał.

Encje tworzone DYNAMICZNIE, dopiero gdy faktycznie przyjdzie pierwsze zdarzenie dla
danej pary (kanał, typ zdarzenia) — protokół nie ma komendy, którą dałoby się z góry
zapytać, jakie typy detekcji wspiera dany kanał (patrz PROTOCOL_NOTES.md: kanał 4 wspiera
Face+Human, kanał 5 tylko Motion — to się różni per kamera, nie da się przewidzieć).

WAŻNE: `AlarmInfo` liczy kanały OD 0 (potwierdzone w Fazie 1), a `camera.py`/RTSP
liczy OD 1 — tutaj jawnie mapujemy +1, żeby encje odnosiły się do tego samego
"kanału 4"/"kanału 5" co reszta integracji.
"""
from __future__ import annotations

import logging

from homeassistant.components.binary_sensor import (
    BinarySensorDeviceClass,
    BinarySensorEntity,
)
from homeassistant.config_entries import ConfigEntry
from homeassistant.const import CONF_HOST, CONF_PASSWORD, CONF_PORT, CONF_USERNAME
from homeassistant.core import HomeAssistant, callback
from homeassistant.helpers.device_registry import DeviceInfo
from homeassistant.helpers.entity_platform import AddEntitiesCallback

from .alarm_listener import XmeyeAlarmListener
from .const import CONF_SERIAL, DOMAIN

_LOGGER = logging.getLogger(__name__)

# Wartości "Event" potwierdzone na żywo w Fazie 1 (patrz PROTOCOL_NOTES.md) -> device_class.
# Nieznany typ (nowa kamera, inny firmware) dostaje device_class=None - encja i tak
# działa, tylko bez dedykowanej ikony/semantyki w UI.
EVENT_DEVICE_CLASS: dict[str, BinarySensorDeviceClass] = {
    "VideoMotion": BinarySensorDeviceClass.MOTION,
    "FaceDetect": BinarySensorDeviceClass.OCCUPANCY,
    "appEventHumanDetectAlarm": BinarySensorDeviceClass.OCCUPANCY,
}

EVENT_LABELS: dict[str, str] = {
    "VideoMotion": "Ruch",
    "FaceDetect": "Twarz",
    "appEventHumanDetectAlarm": "Osoba",
}


async def async_setup_entry(
    hass: HomeAssistant,
    entry: ConfigEntry,
    async_add_entities: AddEntitiesCallback,
) -> None:
    """Uruchom nasłuch alarmów i dynamicznie dodawaj encje per (kanał, zdarzenie)."""
    data = entry.data
    entities: dict[tuple[int, str], XmeyeAlarmBinarySensor] = {}

    @callback
    def _handle_event(channel_0based: int, event: str, status: str) -> None:
        channel = channel_0based + 1  # AlarmInfo liczy od 0, reszta integracji od 1
        key = (channel, event)
        entity = entities.get(key)
        if entity is None:
            entity = XmeyeAlarmBinarySensor(entry, channel, event, initial_status=status)
            entities[key] = entity
            async_add_entities([entity])
            return
        entity.handle_status(status)

    def _on_event(channel_0based: int, event: str, status: str) -> None:
        # Wywoływane z osobnego wątku nasłuchu (nie z event loopu HA) - `hass.add_job`
        # bezpiecznie przełoży wywołanie na event loop niezależnie od wątku wołającego.
        hass.add_job(_handle_event, channel_0based, event, status)

    listener = XmeyeAlarmListener(
        host=data[CONF_HOST],
        port=data[CONF_PORT],
        username=data[CONF_USERNAME],
        password=data[CONF_PASSWORD],
        on_event=_on_event,
    )
    listener.start()
    entry.async_on_unload(listener.stop)


class XmeyeAlarmBinarySensor(BinarySensorEntity):
    """Jedna encja per (kanał, typ zdarzenia), tworzona przy pierwszym wystąpieniu."""

    _attr_has_entity_name = True
    _attr_should_poll = False

    def __init__(
        self, entry: ConfigEntry, channel: int, event: str, initial_status: str
    ) -> None:
        self._channel = channel
        self._event = event
        serial = entry.data[CONF_SERIAL]
        self._attr_unique_id = f"{serial}_channel_{channel}_{event}"
        self._attr_device_class = EVENT_DEVICE_CLASS.get(event)
        self._attr_name = f"Kanał {channel} {EVENT_LABELS.get(event, event)}"
        self._attr_device_info = DeviceInfo(
            identifiers={(DOMAIN, serial)}, name=entry.title
        )
        # Stan startowy ustawiony już tu (nie przez async_write_ha_state po dodaniu) -
        # unika wyścigu, zanim encja ma w ogóle przypisany self.hass.
        self._attr_is_on = initial_status == "Start"

    @callback
    def handle_status(self, status: str) -> None:
        """status: "Start" albo "Stop" (patrz PROTOCOL_NOTES.md)."""
        is_on = status == "Start"
        if is_on == self._attr_is_on:
            return
        self._attr_is_on = is_on
        self.async_write_ha_state()
