"""Minimalny, synchroniczny klient protokołu DVRIP (NetSurveillance/XMEye/Sofia).

Format ramki i sposób logowania (sofia-hash MD5 + baza62) zweryfikowane na żywym
sprzęcie w Fazie 0/1 (patrz PROTOCOL_NOTES.md) — ten moduł to oczyszczona wersja pod
użycie w config_flow (wywoływana przez hass.async_add_executor_job, bo to blokujące
I/O na gołym sockecie).
"""
from __future__ import annotations

import hashlib
import json
import socket
import struct
from dataclasses import dataclass

DEFAULT_PORT = 34567
HEADER_FMT = "<BB2xII2xHI"  # head, wersja, session ID, sequence, msg ID, dł. payloadu
HEADER_LEN = struct.calcsize(HEADER_FMT)

MSG_LOGIN_REQ = 1000
MSG_SYSINFO_REQ = 1020
# Generyczna komenda "config get" (community: python-dvr) — dowolny nazwany blok
# configu przez pole "Name". "ChannelTitle" ma własny, dedykowany kod GET.
MSG_CONFIG_GET = 1042
MSG_CHANNEL_TITLE_GET = 1048
MSG_KEEPALIVE_REQ = 1006
# Subskrypcja push alarmów (Name puste) — wzorzec z community (python-dvr, alarmStart()),
# potwierdzony na żywym sprzęcie w Fazie 1.
MSG_ALARM_SET_REQ = 1500
MSG_ALARM_INFO = 1504
# PTZ (msg_id potwierdzony w community python-dvr, ptz_step()). UWAGA: na naszym
# sprzęcie testowym (kamery bez fizycznego PTZ) serwer akceptuje Ret=100 dla
# DOWOLNEJ wartości "Command" (nawet kompletnie zmyślonej, np. losowy string albo
# całkiem błędna struktura payloadu) — nie waliduje treści. Sukces odpowiedzi NIE
# jest więc dowodem, że dana nazwa komendy jest poprawna ani że kanał faktycznie
# obsługuje PTZ — nazwy komend niżej to ogólna wiedza community dla rodziny
# protokołu Xiongmai/DVRIP, niezweryfikowana wizualnie (brak ruchu kamery do
# potwierdzenia). Patrz PROTOCOL_NOTES.md, Faza 3 "PTZ".
MSG_PTZ_CONTROL = 1400


class DVRIPError(Exception):
    """Błąd bazowy komunikacji z urządzeniem."""


class CannotConnect(DVRIPError):
    """Nie udało się połączyć / utrzymać połączenia TCP z urządzeniem."""


class InvalidAuth(DVRIPError):
    """Urządzenie odrzuciło login (zły użytkownik/hasło)."""


@dataclass
class DeviceInfo:
    """Dane identyfikujące urządzenie, zebrane przy pierwszym połączeniu."""

    serial: str
    device_type: str
    channel_num: int
    hardware: str | None = None
    software_version: str | None = None


def sofia_hash(password: str) -> str:
    """Hash hasła używany przez XMEye/Sofia (MD5 + baza62).

    Potwierdzone działające na żywym sprzęcie, w tym z hasłami zawierającymi
    znaki specjalne (patrz PROTOCOL_NOTES.md, Rejestrator #1).
    """
    md5_digest = hashlib.md5(password.encode("utf-8")).digest()
    chars = "0123456789ABCDEFGHIJKLMNOPQRSTUVWXYZabcdefghijklmnopqrstuvwxyz"
    return "".join(chars[(a + b) % 62] for a, b in zip(md5_digest[::2], md5_digest[1::2]))


class DVRIPClient:
    """Blokujący klient TCP do jednorazowej weryfikacji/identyfikacji urządzenia."""

    def __init__(self, host: str, port: int = DEFAULT_PORT, timeout: float = 5.0) -> None:
        self.host = host
        self.port = port
        self.timeout = timeout
        self._sock: socket.socket | None = None
        self.session_id = 0
        self._sequence = 0

    def connect(self) -> None:
        try:
            self._sock = socket.create_connection((self.host, self.port), timeout=self.timeout)
        except OSError as err:
            raise CannotConnect(str(err)) from err

    def close(self) -> None:
        if self._sock is not None:
            self._sock.close()
            self._sock = None

    def __enter__(self) -> DVRIPClient:
        self.connect()
        return self

    def __exit__(self, *exc_info: object) -> None:
        self.close()

    def _send(self, msg_id: int, payload: dict) -> None:
        assert self._sock is not None
        body = json.dumps(payload).encode("utf-8") + b"\x0a\x00"
        header = struct.pack(
            HEADER_FMT, 0xFF, 0x00, self.session_id, self._sequence, msg_id, len(body)
        )
        try:
            self._sock.sendall(header + body)
        except OSError as err:
            raise CannotConnect(str(err)) from err
        self._sequence += 1

    def _recv_exact(self, n: int) -> bytes:
        assert self._sock is not None
        data = b""
        while len(data) < n:
            try:
                chunk = self._sock.recv(n - len(data))
            except OSError as err:
                raise CannotConnect(str(err)) from err
            if not chunk:
                raise CannotConnect("połączenie zamknięte przez urządzenie")
            data += chunk
        return data

    def _recv_json(self) -> dict:
        header_raw = self._recv_exact(HEADER_LEN)
        _, _, _, _, _, payload_len = struct.unpack(HEADER_FMT, header_raw)
        payload_raw = self._recv_exact(payload_len) if payload_len else b""
        text = payload_raw.rstrip(b"\x00\x0a").decode("utf-8", errors="replace")
        try:
            return json.loads(text)
        except ValueError as err:
            raise CannotConnect(f"nieoczekiwana odpowiedź: {text[:80]!r}") from err

    def set_timeout(self, timeout: float | None) -> None:
        """Zmień timeout gniazda w trakcie życia połączenia (do pętli nasłuchu push)."""
        assert self._sock is not None
        self._sock.settimeout(timeout)

    def _recv_some(self, n: int) -> bytes | None:
        """Jak `_recv_exact`, ale zwraca None (zamiast rzucać) gdy timeout nastąpi,
        zanim odebrano JAKIKOLWIEK bajt nowej ramki — do użycia w pętli nasłuchu push,
        gdzie brak danych w danym oknie czasowym jest normalny, nie błędem."""
        assert self._sock is not None
        data = b""
        while len(data) < n:
            try:
                chunk = self._sock.recv(n - len(data))
            except socket.timeout:
                if not data:
                    return None
                # Timeout w środku ramki = desync, bezpieczniej zerwać niż zgadywać.
                raise CannotConnect("timeout w trakcie odbierania ramki") from None
            except OSError as err:
                raise CannotConnect(str(err)) from err
            if not chunk:
                raise CannotConnect("połączenie zamknięte przez urządzenie")
            data += chunk
        return data

    def recv_frame(self) -> tuple[int, bytes] | None:
        """Odbierz jedną ramkę z bieżącym timeoutem gniazda (patrz `set_timeout`).
        Zwraca None, jeśli nic nie przyszło w tym oknie — normalne przy nasłuchu push."""
        header_raw = self._recv_some(HEADER_LEN)
        if header_raw is None:
            return None
        _, _, _, _, msg_id, payload_len = struct.unpack(HEADER_FMT, header_raw)
        payload_raw = self._recv_exact(payload_len) if payload_len else b""
        return msg_id, payload_raw

    def send_keepalive(self) -> None:
        self._send(MSG_KEEPALIVE_REQ, {"Name": "KeepAlive", "SessionID": f"0x{self.session_id:08X}"})

    def subscribe_alarms(self) -> None:
        """Włącz push AlarmInfo (msg 1504) na tym połączeniu (Name puste, wzorzec
        z community `alarmStart()`, potwierdzony na żywo w Fazie 1)."""
        self._get_named(MSG_ALARM_SET_REQ, "")

    def _send_named(self, msg_id: int, name: str, inner: dict) -> dict:
        """Wzorzec 'set' (inaczej niż `_get_named`): payload ma dodatkowo klucz
        `name` z właściwą treścią komendy, nie tylko `Name`+`SessionID`."""
        self._send(msg_id, {"Name": name, "SessionID": f"0x{self.session_id:08X}", name: inner})
        data = self._recv_json()
        if data.get("Ret") not in (100, "100"):
            raise DVRIPError(f"komenda {name} nieudana (Ret={data.get('Ret')})")
        return data

    def ptz_control(self, channel: int, command: str, step: int = 5) -> None:
        """Wyślij komendę PTZ. `channel` liczony OD 0 (jak OPMonitor/AlarmInfo,
        NIE jak RTSP) — potwierdzone na żywo. Patrz ostrzeżenie przy MSG_PTZ_CONTROL:
        `Ret=100` nie dowodzi, że kanał faktycznie ma fizyczny PTZ."""
        params = {
            "AUX": {"Number": 0, "Status": "On"},
            "Channel": channel,
            "MenuOpts": "Enter",
            "POINT": {"bottom": 0, "left": 0, "right": 0, "top": 0},
            "Pattern": "SetBegin",
            "Preset": 65535,
            "Step": step,
            "Tour": 0,
        }
        self._send_named(MSG_PTZ_CONTROL, "OPPTZControl", {"Command": command, "Parameter": params})

    def login(self, username: str, password: str) -> dict:
        self._send(
            MSG_LOGIN_REQ,
            {
                "EncryptType": "MD5",
                "LoginType": "DVRIP-Web",
                "PassWord": sofia_hash(password),
                "UserName": username,
            },
        )
        data = self._recv_json()
        if data.get("Ret") not in (100, "100"):
            raise InvalidAuth(f"login odrzucony (Ret={data.get('Ret')})")
        self.session_id = int(data["SessionID"], 16)
        return data

    def get_system_info(self) -> dict:
        self._send(
            MSG_SYSINFO_REQ,
            {"Name": "SystemInfo", "SessionID": f"0x{self.session_id:08X}"},
        )
        data = self._recv_json()
        if data.get("Ret") not in (100, "100"):
            raise DVRIPError(f"zapytanie SystemInfo nieudane (Ret={data.get('Ret')})")
        return data.get("SystemInfo", data)

    def _get_named(self, msg_id: int, name: str) -> dict:
        self._send(msg_id, {"Name": name, "SessionID": f"0x{self.session_id:08X}"})
        data = self._recv_json()
        if data.get("Ret") not in (100, "100"):
            raise DVRIPError(f"zapytanie {name} nieudane (Ret={data.get('Ret')})")
        return data

    def get_channel_status(self) -> list[dict]:
        """Status per kanał (32 sloty niezależnie od licencjonowanej liczby kanałów,
        patrz PROTOCOL_NOTES.md). Pola: ChnName/CurRes/MaxRes/Status
        ('Connected'/'Offline'/'NoConfig')."""
        data = self._get_named(MSG_CONFIG_GET, "NetWork.ChnStatus")
        return data.get("NetWork.ChnStatus", [])

    def get_channel_titles(self) -> list[str]:
        """Nazwy kanałów skonfigurowane na urządzeniu (mogą być nadpisane, np.
        "CAM01"/"HIPC" zamiast domyślnego "D04"/"D05" — patrz PROTOCOL_NOTES.md)."""
        data = self._get_named(MSG_CHANNEL_TITLE_GET, "ChannelTitle")
        return data.get("ChannelTitle", [])

    def get_device_info(self, username: str, password: str) -> DeviceInfo:
        """Zaloguj i zbierz dane identyfikujące urządzenie (do użycia w config_flow)."""
        login_data = self.login(username, password)
        sysinfo = self.get_system_info()

        # UWAGA: login zwraca czytelny string pod kluczem "DeviceType " z końcową
        # spacją (literówka w firmware, potwierdzone na żywym sprzęcie: "HVR").
        # SystemInfo.DeviceType to NUMERYCZNY kod modelu (np. 305201157), nie string —
        # dlatego login_data ma pierwszeństwo, sysinfo jest tylko awaryjnym fallbackiem.
        device_type = (
            login_data.get("DeviceType ")
            or login_data.get("DeviceType")
            or sysinfo.get("DeviceType")
            or "unknown"
        )

        # SerialNo (nie IP!) jako unique_id — IP może się zmienić przy DHCP.
        serial = sysinfo.get("SerialNo") or sysinfo.get("Pid")
        if not serial:
            raise DVRIPError("urządzenie nie zwróciło numeru seryjnego (SerialNo/Pid)")

        channel_num = (
            sysinfo.get("ChannelNum")
            or sysinfo.get("DigChannel")
            or login_data.get("ChannelNum")
            or 0
        )

        return DeviceInfo(
            serial=str(serial),
            device_type=str(device_type),
            channel_num=int(channel_num),
            hardware=sysinfo.get("HardWare"),
            software_version=sysinfo.get("SoftWareVersion"),
        )
