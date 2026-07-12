"""Nasłuch push AlarmInfo (ruch/twarz/human detection) w osobnym wątku.

Celowo OSOBNE, dedykowane połączenie DVRIP od `DataUpdateCoordinator` (który polluje
`NetWork.ChnStatus`) — miksowanie bloku "czekaj na push" z okresowymi zapytaniami na
tym samym sockecie byłoby trudniejsze do poprawnego zsynchronizowania niż dwie osobne
sesje. Zgadza się to zresztą z tym, co robi oficjalny klient Windows (osobne
połączenie dla OPMonitor) — patrz PROTOCOL_NOTES.md, Faza 3 "wiele równoległych sesji per
rejestrator".

Wzorzec zweryfikowany na żywo: login (plain
JSON, sofia-hash — BEZ trybu RSA używanego przez appkę Windows) → `subscribe_alarms()`
→ pętla odbierająca `AlarmInfo` (msg_id 1504) jako czytelny JSON. Kanały w AlarmInfo
liczone są OD 0 (inaczej niż RTSP/camera.py, które liczy od 1) — mapowanie na 1-based
robi warstwa wyżej (binary_sensor.py), nie ten moduł.
"""
from __future__ import annotations

import json
import logging
import threading
import time
from collections.abc import Callable

from .client import DVRIPClient, DVRIPError, InvalidAuth, MSG_ALARM_INFO

_LOGGER = logging.getLogger(__name__)

SOCKET_POLL_TIMEOUT = 2.0
KEEPALIVE_INTERVAL = 15.0
RECONNECT_DELAY = 10.0
# Złe hasło/usunięte konto nie naprawi się samo przez ponawianie co RECONNECT_DELAY —
# długi backoff zamiast tłuczenia urządzenia co 10s żądaniami skazanymi na porażkę.
AUTH_FAIL_RECONNECT_DELAY = 300.0

# (kanał 0-based, typ zdarzenia, "Start"|"Stop") -> None. Wywoływane z WĄTKU nasłuchu,
# nie z event loopu HA — wywołujący musi sam bezpiecznie przełożyć to na event loop
# (np. `hass.add_job`).
AlarmCallback = Callable[[int, str, str], None]


class XmeyeAlarmListener:
    """Trzyma własne połączenie DVRIP wyłącznie pod push AlarmInfo."""

    def __init__(
        self,
        host: str,
        port: int,
        username: str,
        password: str,
        on_event: AlarmCallback,
    ) -> None:
        self._host = host
        self._port = port
        self._username = username
        self._password = password
        self._on_event = on_event
        self._stop_event = threading.Event()
        self._thread: threading.Thread | None = None

    def start(self) -> None:
        self._thread = threading.Thread(
            target=self._run, name=f"xmeye_alarm_{self._host}", daemon=True
        )
        self._thread.start()

    def stop(self) -> None:
        self._stop_event.set()
        if self._thread is not None:
            self._thread.join(timeout=SOCKET_POLL_TIMEOUT + 2)
            self._thread = None

    def _run(self) -> None:
        while not self._stop_event.is_set():
            delay = RECONNECT_DELAY
            try:
                self._listen_once()
            except InvalidAuth as err:
                delay = AUTH_FAIL_RECONNECT_DELAY
                _LOGGER.error(
                    "Nasłuch alarmów %s: logowanie odrzucone (%s) — sprawdź dane "
                    "dostępowe, ponawiam za %.0fs zamiast co %.0fs",
                    self._host, err, delay, RECONNECT_DELAY,
                )
            except DVRIPError as err:
                _LOGGER.warning(
                    "Nasłuch alarmów %s przerwany (%s) — ponawiam za %.0fs",
                    self._host,
                    err,
                    delay,
                )
            if not self._stop_event.is_set():
                self._stop_event.wait(delay)

    def _listen_once(self) -> None:
        with DVRIPClient(self._host, self._port) as client:
            client.login(self._username, self._password)
            client.subscribe_alarms()
            client.set_timeout(SOCKET_POLL_TIMEOUT)
            _LOGGER.debug("Nasłuch alarmów %s uruchomiony", self._host)

            last_keepalive = time.monotonic()
            while not self._stop_event.is_set():
                now = time.monotonic()
                if now - last_keepalive > KEEPALIVE_INTERVAL:
                    client.send_keepalive()
                    last_keepalive = now

                frame = client.recv_frame()
                if frame is None:
                    continue
                msg_id, payload_raw = frame
                if msg_id == MSG_ALARM_INFO:
                    self._handle_alarm_frame(payload_raw)

    def _handle_alarm_frame(self, payload_raw: bytes) -> None:
        try:
            text = payload_raw.rstrip(b"\x00\x0a").decode("utf-8", errors="replace")
            info = json.loads(text)["AlarmInfo"]
            channel = int(info["Channel"])
            event = str(info["Event"])
            status = str(info["Status"])
        except (ValueError, KeyError, TypeError) as err:
            _LOGGER.debug("Nieparsowalna ramka AlarmInfo z %s: %s", self._host, err)
            return
        self._on_event(channel, event, status)
