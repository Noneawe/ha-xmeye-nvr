"""Platforma camera dla XMEye NVR/DVR — jedna encja per kanał, strumień przez RTSP.

Format URL RTSP potwierdzony na żywym sprzęcie w Fazie 1 (patrz PROTOCOL_NOTES.md):
    rtsp://<ip>:554/user=<user>&password=<password>&channel=<N>&stream=<0|1>.sdp
gdzie N to numer kanału liczony OD 1 (RTSP) — inaczej niż OPMonitor/AlarmInfo,
które liczą kanały od 0. Tutaj konsekwentnie używamy numeracji 1-based (RTSP-owej),
bo to ona jest tu jedynym protokołem transportu wideo.

Dostępność encji (available) opiera się o NetWork.ChnStatus z coordinatora
("Connected"/"Offline"/"NoConfig") zamiast prób/timeoutów samego streamu RTSP —
dokładnie zgodnie z ustaleniem z Fazy 1 w PROTOCOL_NOTES.md.

Usługa `xmeye_nvr.ptz_move` (services.yaml) — patrz ostrzeżenie przy
`client.MSG_PTZ_CONTROL`: NIEZWERYFIKOWANE wizualnie na żywym sprzęcie (kamery
testowe bez fizycznego PTZ; rejestrator zwraca sukces dla dowolnej treści komendy,
więc nie da się odróżnić "zadziałało" od "kanał nie ma PTZ i urządzenie to
zignorowało"). Nazwy komend to ogólna wiedza community (python-dvr) dla rodziny
protokołu Xiongmai/DVRIP.
"""
from __future__ import annotations

import asyncio
from urllib.parse import quote

import voluptuous as vol
from homeassistant.components import ffmpeg
from homeassistant.components.camera import Camera
from homeassistant.config_entries import ConfigEntry
from homeassistant.core import HomeAssistant
from homeassistant.helpers import entity_platform
from homeassistant.helpers.device_registry import DeviceInfo
from homeassistant.helpers.entity_platform import AddEntitiesCallback
from homeassistant.helpers.update_coordinator import CoordinatorEntity

from .client import DVRIPClient
from .const import (
    CONF_SERIAL,
    CONF_STREAM_TYPE,
    DEFAULT_STREAM_TYPE,
    DOMAIN,
    RTSP_PORT,
    STREAM_TYPE_TO_RTSP_PARAM,
)
from .coordinator import XmeyeCoordinator

SERVICE_PTZ_MOVE = "ptz_move"

# Kierunek usługi -> "Command" w OPPTZControl. NIEZWERYFIKOWANE na żywym sprzęcie
# (patrz docstring modułu) — ogólna wiedza community o rodzinie Xiongmai/DVRIP.
PTZ_DIRECTION_COMMANDS = {
    "up": "DirectionUp",
    "down": "DirectionDown",
    "left": "DirectionLeft",
    "right": "DirectionRight",
    "up_left": "DirectionLeftUp",
    "up_right": "DirectionRightUp",
    "down_left": "DirectionLeftDown",
    "down_right": "DirectionRightDown",
    "zoom_in": "ZoomTele",
    "zoom_out": "ZoomWide",
}


async def async_setup_entry(
    hass: HomeAssistant,
    entry: ConfigEntry,
    async_add_entities: AddEntitiesCallback,
) -> None:
    """Utwórz encje kamer, jedną per kanał rejestratora."""
    coordinator: XmeyeCoordinator = hass.data[DOMAIN][entry.entry_id]
    async_add_entities(
        XmeyeCamera(coordinator, entry, channel)
        for channel in range(1, coordinator.channel_num + 1)
    )

    platform = entity_platform.async_get_current_platform()
    platform.async_register_entity_service(
        SERVICE_PTZ_MOVE,
        {
            vol.Required("direction"): vol.In(PTZ_DIRECTION_COMMANDS),
            vol.Optional("speed", default=5): vol.All(int, vol.Range(min=1, max=8)),
            vol.Optional("duration", default=0.5): vol.All(
                vol.Coerce(float), vol.Range(min=0.1, max=10)
            ),
        },
        "async_ptz_move",
    )


class XmeyeCamera(CoordinatorEntity[XmeyeCoordinator], Camera):
    """Kamera per kanał (RTSP: stream_source dla live view, ffmpeg dla snapshotu)."""

    _attr_has_entity_name = True

    def __init__(self, coordinator: XmeyeCoordinator, entry: ConfigEntry, channel: int) -> None:
        super().__init__(coordinator)
        Camera.__init__(self)
        self._entry = entry
        self._channel = channel  # 1-based (konwencja RTSP)
        serial = entry.data[CONF_SERIAL]
        self._attr_unique_id = f"{serial}_channel_{channel}"
        self._attr_device_info = DeviceInfo(
            identifiers={(DOMAIN, serial)},
            name=entry.title,
        )

    @property
    def _channel_state(self):
        if not self.coordinator.data:
            return None
        return self.coordinator.data.channels.get(self._channel)

    @property
    def name(self) -> str:
        state = self._channel_state
        return state.name if state else f"Kanał {self._channel}"

    @property
    def available(self) -> bool:
        if not super().available:
            return False
        state = self._channel_state
        return state is not None and state.is_connected

    async def stream_source(self) -> str | None:
        user = quote(self.coordinator.username, safe="")
        password = quote(self.coordinator.password, safe="")
        # Main (stream=0) vs Sub (stream=1) wybierane przez opcję integracji
        # (Ustawienia → Urządzenia i usługi → XMEye NVR/DVR → Konfiguruj),
        # domyślnie Main. Main potwierdzone działające na obu kanałach
        # ALE tylko z kodowaniem "H265" (standard) na
        # rejestratorze — z "H265+"/Smart Main przez RTSP nie dostarcza wideo
        # w ogóle (ten sam problem zgłaszała oficjalna appka XMEye Pro). Jeśli
        # podgląd się zepsuje, sprawdź najpierw kodowanie w panelu NVR (musi
        # być "H265", nie "H265+"/"Smart H265") — albo przełącz tę opcję na
        # Sub, które działa niezależnie od tego ustawienia. Patrz PROTOCOL_NOTES.md.
        stream_type = self._entry.options.get(CONF_STREAM_TYPE, DEFAULT_STREAM_TYPE)
        stream_param = STREAM_TYPE_TO_RTSP_PARAM[stream_type]
        # WAŻNE: urządzenie wymaga danych logowania OSADZONYCH w ścieżce
        # (user=...&password=...), ALE serwer i tak odpowiada standardowym
        # wyzwaniem RTSP Digest (401), które FFmpeg/PyAV obsłuży automatycznie
        # TYLKO jeśli dane logowania są też w standardowym miejscu URI
        # (user:pass@host) — stąd oba naraz. Bez tego (poprzedni stan tego kodu)
        # FFmpeg/haffmpeg dostaje 401 przy KAŻDEJ próbie (snapshot i live view),
        # potwierdzone bezpośrednio na żywym sprzęcie.
        return (
            f"rtsp://{user}:{password}@{self.coordinator.host}:{RTSP_PORT}/"
            f"user={user}&password={password}&channel={self._channel}&stream={stream_param}.sdp"
        )

    async def async_camera_image(
        self, width: int | None = None, height: int | None = None
    ) -> bytes | None:
        """Zrzut pojedynczej klatki — przez ffmpeg z tego samego RTSP co live view
        (ten sam wzorzec co wbudowana platforma `generic`), nie osobny protokół.

        Wymuszamy `-rtsp_transport tcp` — bez tego ffmpeg domyślnie próbuje
        UDP dla transportu RTP, a na sieciach gdzie zwrotny ruch UDP nie
        dociera (np. HA łączący się z NVR przez routing/VPN) to psuje
        snapshot (`500`/`haffmpeg.tools Timeout reading image`), mimo że
        sam port 554/TCP jest osiągalny i live view (komponent `stream`,
        który wymusza TCP sam) działa bez problemu — zweryfikowane
        bezpośrednio: ręczny klient RTSP przez TCP dostał dane z NVR
        natychmiast, ffmpeg bez tej flagi wisiał pełne 15s i failował.

        UWAGA na miejsce tej flagi: `ha-ffmpeg` (`ImageFrame.get_image` →
        `HAFFmpeg._generate_ffmpeg_cmd`) dokleja `extra_cmd` PO `-i <url>`,
        więc `extra_cmd="-rtsp_transport tcp"` (pierwsza, błędna próba tej
        poprawki) był po prostu ignorowany — to opcja demuxera WEJŚCIA,
        musi być PRZED `-i`. Zamiast tego przekazujemy cały
        `"-rtsp_transport tcp -i <url>"` jako `input_source` — `_put_input()`
        w haffmpeg robi `shlex.split()` i przy >1 tokenie wstawia je do argv
        1:1 (bez automatycznego dopisywania własnego `-i`), więc nasza flaga
        poprawnie ląduje przed `-i`."""
        if not self.available:
            return None
        stream_source = await self.stream_source()
        if stream_source is None:
            return None
        ffmpeg_input = f"-rtsp_transport tcp -i {stream_source}"
        return await ffmpeg.async_get_image(
            self.hass, ffmpeg_input, width=width, height=height
        )

    async def async_ptz_move(self, direction: str, speed: int = 5, duration: float = 0.5) -> None:
        """Usługa `xmeye_nvr.ptz_move` — patrz ostrzeżenie w docstringu modułu:
        NIEZWERYFIKOWANE wizualnie, `Ret=100` nie dowodzi realnego ruchu kamery."""
        command = PTZ_DIRECTION_COMMANDS[direction]
        # OPPTZControl liczy kanały OD 0 (jak OPMonitor/AlarmInfo), self._channel
        # jest 1-based (konwencja RTSP tej platformy) — stąd -1.
        channel = self._channel - 1
        await self.hass.async_add_executor_job(self._send_ptz, command, channel, speed)
        await asyncio.sleep(duration)
        await self.hass.async_add_executor_job(self._send_ptz, command, channel, speed)

    def _send_ptz(self, command: str, channel: int, speed: int) -> None:
        """Blokujące I/O — osobne, krótkotrwałe połączenie per komenda (PTZ jest
        rzadkie/na żądanie, nie ma sensu trzymać dla tego stałej sesji)."""
        with DVRIPClient(self.coordinator.host, self.coordinator.port) as client:
            client.login(self.coordinator.username, self.coordinator.password)
            client.ptz_control(channel, command, step=speed)
