"""Config flow dla integracji XMEye NVR/DVR (NetSurveillance/DVRIP).

Jeden rejestrator = jeden config entry. unique_id opiera się o SerialNo zwracane
przez samo urządzenie (nie o IP — IP może się zmienić przy DHCP), dzięki czemu HA
pozwala dodać wiele różnych rejestratorów (dom + garaż + rodzina, patrz PROTOCOL_NOTES.md),
ale blokuje dodanie tego samego urządzenia dwa razy.
"""
from __future__ import annotations

import logging
from typing import Any

import voluptuous as vol

from homeassistant import config_entries
from homeassistant.const import CONF_HOST, CONF_PASSWORD, CONF_PORT, CONF_USERNAME
from homeassistant.core import HomeAssistant, callback
from homeassistant.data_entry_flow import FlowResult
from homeassistant.helpers import selector

from .client import CannotConnect, DeviceInfo, DVRIPClient, InvalidAuth
from .const import (
    CONF_CHANNEL_NUM,
    CONF_SERIAL,
    CONF_STREAM_TYPE,
    DEFAULT_PORT,
    DEFAULT_STREAM_TYPE,
    DEFAULT_USERNAME,
    DOMAIN,
    STREAM_TYPE_MAIN,
    STREAM_TYPE_SUB,
)

_LOGGER = logging.getLogger(__name__)

STEP_USER_DATA_SCHEMA = vol.Schema(
    {
        vol.Required(CONF_HOST): str,
        vol.Required(CONF_PORT, default=DEFAULT_PORT): int,
        vol.Required(CONF_USERNAME, default=DEFAULT_USERNAME): str,
        vol.Required(CONF_PASSWORD): str,
    }
)


def _connect_and_identify(host: str, port: int, username: str, password: str) -> DeviceInfo:
    """Blokujące I/O (gołe sockety) — wywoływać tylko przez async_add_executor_job."""
    with DVRIPClient(host, port) as client:
        return client.get_device_info(username, password)


async def validate_input(hass: HomeAssistant, data: dict[str, Any]) -> DeviceInfo:
    """Sprawdź połączenie i login, zwróć dane identyfikujące urządzenie."""
    return await hass.async_add_executor_job(
        _connect_and_identify,
        data[CONF_HOST],
        data[CONF_PORT],
        data[CONF_USERNAME],
        data[CONF_PASSWORD],
    )


class ConfigFlow(config_entries.ConfigFlow, domain=DOMAIN):
    """Obsługa config flow dla xmeye_nvr."""

    VERSION = 1

    async def async_step_user(
        self, user_input: dict[str, Any] | None = None
    ) -> FlowResult:
        """Pierwszy (jedyny na razie) krok: host/port/user/hasło."""
        errors: dict[str, str] = {}

        if user_input is not None:
            try:
                info = await validate_input(self.hass, user_input)
            except CannotConnect:
                errors["base"] = "cannot_connect"
            except InvalidAuth:
                errors["base"] = "invalid_auth"
            except Exception:  # noqa: BLE001 - nieznany błąd, logujemy pełny traceback
                _LOGGER.exception("Nieoczekiwany błąd podczas konfiguracji xmeye_nvr")
                errors["base"] = "unknown"
            else:
                await self.async_set_unique_id(info.serial)
                self._abort_if_unique_id_configured()
                return self.async_create_entry(
                    title=f"{info.device_type} ({user_input[CONF_HOST]})",
                    data={
                        **user_input,
                        CONF_SERIAL: info.serial,
                        CONF_CHANNEL_NUM: info.channel_num,
                    },
                )

        return self.async_show_form(
            step_id="user", data_schema=STEP_USER_DATA_SCHEMA, errors=errors
        )

    @staticmethod
    @callback
    def async_get_options_flow(
        config_entry: config_entries.ConfigEntry,
    ) -> OptionsFlow:
        return OptionsFlow(config_entry)


class OptionsFlow(config_entries.OptionsFlow):
    """Ustawienia zmieniane po dodaniu integracji — na razie tylko wybór
    Main/Sub stream dla `camera.py` (patrz PROTOCOL_NOTES.md: Main wymaga kodowania
    "H265", nie "H265+"/Smart, żeby działać niezawodnie przez RTSP)."""

    def __init__(self, config_entry: config_entries.ConfigEntry) -> None:
        self._config_entry = config_entry

    async def async_step_init(
        self, user_input: dict[str, Any] | None = None
    ) -> FlowResult:
        if user_input is not None:
            return self.async_create_entry(data=user_input)

        current = self._config_entry.options.get(CONF_STREAM_TYPE, DEFAULT_STREAM_TYPE)
        schema = vol.Schema(
            {
                vol.Required(CONF_STREAM_TYPE, default=current): selector.SelectSelector(
                    selector.SelectSelectorConfig(
                        options=[STREAM_TYPE_MAIN, STREAM_TYPE_SUB],
                        translation_key=CONF_STREAM_TYPE,
                        mode=selector.SelectSelectorMode.DROPDOWN,
                    )
                ),
            }
        )
        return self.async_show_form(step_id="init", data_schema=schema)
