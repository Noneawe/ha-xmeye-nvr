"""Integracja XMEye NVR/DVR (NetSurveillance/DVRIP) dla Home Assistant."""
from __future__ import annotations

from homeassistant.config_entries import ConfigEntry
from homeassistant.const import CONF_HOST, CONF_PASSWORD, CONF_PORT, CONF_USERNAME
from homeassistant.core import HomeAssistant

from .const import CONF_CHANNEL_NUM, DOMAIN
from .coordinator import XmeyeCoordinator

PLATFORMS: list[str] = ["camera", "binary_sensor", "sensor"]


async def async_setup_entry(hass: HomeAssistant, entry: ConfigEntry) -> bool:
    """Ustaw config entry: jeden coordinator (jedna sesja/socket) per rejestrator."""
    data = entry.data
    coordinator = XmeyeCoordinator(
        hass,
        entry,
        host=data[CONF_HOST],
        port=data[CONF_PORT],
        username=data[CONF_USERNAME],
        password=data[CONF_PASSWORD],
        channel_num=data[CONF_CHANNEL_NUM],
    )
    # Rzuca ConfigEntryNotReady automatycznie, jeśli pierwszy update się nie uda
    # (np. rejestrator chwilowo offline) — HA sam ponowi próbę setupu później.
    await coordinator.async_config_entry_first_refresh()

    hass.data.setdefault(DOMAIN, {})
    hass.data[DOMAIN][entry.entry_id] = coordinator

    await hass.config_entries.async_forward_entry_setups(entry, PLATFORMS)
    entry.async_on_unload(entry.add_update_listener(_async_update_listener))
    return True


async def _async_update_listener(hass: HomeAssistant, entry: ConfigEntry) -> None:
    """Zmiana opcji (np. Main/Sub stream) — przeładuj cały entry, żeby
    `camera.py` odczytał nową wartość (stream_source() czyta ją przy starcie)."""
    await hass.config_entries.async_reload(entry.entry_id)


async def async_unload_entry(hass: HomeAssistant, entry: ConfigEntry) -> bool:
    """Zdejmij config entry."""
    unload_ok = await hass.config_entries.async_unload_platforms(entry, PLATFORMS)
    if unload_ok:
        coordinator: XmeyeCoordinator = hass.data[DOMAIN].pop(entry.entry_id)
        await coordinator.async_shutdown()
    return unload_ok
