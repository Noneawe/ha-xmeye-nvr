"""Stałe dla integracji XMEye NVR/DVR (NetSurveillance/DVRIP)."""

DOMAIN = "xmeye_nvr"

CONF_SERIAL = "serial"
CONF_CHANNEL_NUM = "channel_num"
CONF_STREAM_TYPE = "stream_type"

DEFAULT_PORT = 34567
DEFAULT_USERNAME = "admin"

RTSP_PORT = 554

STREAM_TYPE_MAIN = "main"
STREAM_TYPE_SUB = "sub"
DEFAULT_STREAM_TYPE = STREAM_TYPE_MAIN
# RTSP stream=<N> odpowiadające każdemu wyborowi — patrz PROTOCOL_NOTES.md, sekcja o
# stream=0 (Main) vs stream=1 (substream/Extra1).
STREAM_TYPE_TO_RTSP_PARAM = {STREAM_TYPE_MAIN: 0, STREAM_TYPE_SUB: 1}
