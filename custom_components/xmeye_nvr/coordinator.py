"""DataUpdateCoordinator dla XMEye NVR/DVR — polling statusu kanałów.

Jeden coordinator = jeden rejestrator = jedna sesja/socket (nie współdzielona
między config entries, patrz PROTOCOL_NOTES.md "Wymóg kluczowy": integracja musi
wspierać wiele rejestratorów jednocześnie).

Reconnect: zerwij i połącz od nowa przy błędzie (`_disconnect` w `_async_update_data`,
kolejny poll wywoła `_ensure_connected` od zera) — **potwierdzone na żywym sprzęcie
w Fazie 3**, że to faktycznie wykrywa martwe połączenie i poprawnie się odnawia.

Keep-alive: login zwraca `AliveInterval: 21` (sekundy), ale **potwierdzone empirycznie
na żywym sprzęcie**, że sesja realnie umiera dopiero gdzieś między 35s a 60s
bezczynności (35s: przeżyła; 60s: padła) — `AliveInterval` to raczej sugestia niż
twardy limit. `UPDATE_INTERVAL=20s` zostawia z tego wygodny margines (15s+ zapasu
nawet przy jitterze sieciowym), zamiast pollować blisko granicy 30s.
"""
from __future__ import annotations

import logging
from dataclasses import dataclass
from datetime import timedelta

from homeassistant.config_entries import ConfigEntry
from homeassistant.core import HomeAssistant
from homeassistant.exceptions import ConfigEntryAuthFailed
from homeassistant.helpers.update_coordinator import DataUpdateCoordinator, UpdateFailed

from .client import DVRIPClient, DVRIPError, InvalidAuth

_LOGGER = logging.getLogger(__name__)

UPDATE_INTERVAL = timedelta(seconds=20)


@dataclass
class ChannelState:
    """Stan pojedynczego kanału (indeksowanie 1-based, jak RTSP — patrz PROTOCOL_NOTES.md,
    OPMonitor/AlarmInfo liczą od 0, to jest inna konwencja niż tutaj)."""

    index: int
    name: str
    status: str  # "Connected" / "Offline" / "NoConfig" (NetWork.ChnStatus)
    current_resolution: str | None = None

    @property
    def is_connected(self) -> bool:
        return self.status == "Connected"


@dataclass
class XmeyeData:
    """Dane pollowane co cykl: status kanałów + wybrane pola z SystemInfo."""

    channels: dict[int, ChannelState]
    uptime_seconds: int | None
    software_version: str | None


def _parse_device_run_time(sysinfo: dict) -> int | None:
    """DeviceRunTime to hex string sekund uptime (np. "0x0007A0CA" = ~5.8 dnia) —
    niepotwierdzone jednoznacznie w dokumentacji, ale wartość jest spójna z realnym
    czasem działania na żywym sprzęcie (patrz PROTOCOL_NOTES.md)."""
    raw = sysinfo.get("DeviceRunTime")
    if not raw:
        return None
    try:
        return int(str(raw), 16)
    except ValueError:
        return None


class XmeyeCoordinator(DataUpdateCoordinator[XmeyeData]):
    """Koordynator statusu kanałów dla jednego rejestratora."""

    def __init__(
        self,
        hass: HomeAssistant,
        entry: ConfigEntry,
        host: str,
        port: int,
        username: str,
        password: str,
        channel_num: int,
    ) -> None:
        super().__init__(
            hass,
            _LOGGER,
            name=f"xmeye_nvr ({host})",
            update_interval=UPDATE_INTERVAL,
        )
        self.entry = entry
        self.host = host
        self.port = port
        self.username = username
        self.password = password
        self.channel_num = channel_num
        self.channel_titles: dict[int, str] = {}
        self._client: DVRIPClient | None = None

    def _ensure_connected(self) -> DVRIPClient:
        """Zwraca zalogowanego klienta, łącząc/logując ponownie w razie potrzeby."""
        if self._client is None:
            client = DVRIPClient(self.host, self.port)
            client.connect()
            client.login(self.username, self.password)
            self._client = client
        return self._client

    def _disconnect(self) -> None:
        if self._client is not None:
            self._client.close()
            self._client = None

    def _fetch_data(self) -> XmeyeData:
        """Blokujące I/O (gołe sockety) — wywoływać tylko przez async_add_executor_job."""
        client = self._ensure_connected()

        if not self.channel_titles:
            # Nazwy kanałów zmieniają się rzadko - odczytaj raz, nie przy każdym pollu.
            titles = client.get_channel_titles()
            self.channel_titles = {i + 1: title for i, title in enumerate(titles)}

        # HDD/storage: sprawdzone i celowo pominięte - żadna z wypróbowanych nazw
        # (StorageInfo/OPStorageInfo/HddInfo/...) nie działa na tym firmware
        # (Ret=607 za każdym razem), patrz PROTOCOL_NOTES.md.
        sysinfo = client.get_system_info()
        raw_status = client.get_channel_status()

        # Urządzenia czysto analogowe/AHD (DigChannel=0, patrz PROTOCOL_NOTES.md "Rejestrator #2")
        # zwracają NetWork.ChnStatus z PUSTYMI polami dla każdego slotu — ta komenda
        # dotyczy tylko kanałów sieciowych/cyfrowych, nie analogowych wejść wideo, więc
        # nie niesie żadnej informacji na tym sprzęcie. Nie znaleziono odpowiednika tej
        # informacji dla kanałów analogowych na tym firmware (sprawdzone: AlarmSet nie
        # pushuje spontanicznie VideoLoss w spoczynku, generic "config get" pod nazwami
        # Camera/AVIN/AVSetup -> Ret=607) — więc zamiast fałszywie pokazywać "Offline"
        # dla realnie działających kamer, zakładamy dostępność każdego kanału w zakresie
        # ChannelNum. Na urządzeniach cyfrowych (Status faktycznie wypełniony) ta gałąź
        # się nie uruchamia i zachowanie jest identyczne jak wcześniej.
        analog_only = int(sysinfo.get("DigChannel") or 0) == 0 and not any(
            (raw_status[i].get("Status") if i < len(raw_status) else None)
            for i in range(self.channel_num)
        )

        channels: dict[int, ChannelState] = {}
        for i in range(self.channel_num):
            index = i + 1
            slot = raw_status[i] if i < len(raw_status) else {}
            status = slot.get("Status") or ("Connected" if analog_only else "Unknown")
            channels[index] = ChannelState(
                index=index,
                name=self.channel_titles.get(index) or slot.get("ChnName") or f"D{index:02d}",
                status=status,
                current_resolution=slot.get("CurRes") or None,
            )

        return XmeyeData(
            channels=channels,
            uptime_seconds=_parse_device_run_time(sysinfo),
            software_version=sysinfo.get("SoftWareVersion"),
        )

    async def _async_update_data(self) -> XmeyeData:
        try:
            return await self.hass.async_add_executor_job(self._fetch_data)
        except InvalidAuth as err:
            # Złe hasło/konto usunięte nie naprawi się samo przez ponawianie co
            # UPDATE_INTERVAL — ConfigEntryAuthFailed każe HA poprosić usera o
            # reauth zamiast bić się bez końca o zamknięte drzwi.
            self._disconnect()
            raise ConfigEntryAuthFailed(
                f"Logowanie do rejestratora {self.host} odrzucone — sprawdź dane dostępowe"
            ) from err
        except DVRIPError as err:
            # Zamknij zerwaną sesję — kolejna próba połączy/zaloguje się od nowa.
            self._disconnect()
            raise UpdateFailed(f"Błąd komunikacji z rejestratorem {self.host}: {err}") from err

    async def async_shutdown(self) -> None:
        await self.hass.async_add_executor_job(self._disconnect)
        await super().async_shutdown()
