# XMEye/DVRIP protocol notes

Technical notes on the NetSurveillance/XMEye/Sofia/DVRIP protocol family
(TCP port 34567) referenced from code comments throughout this integration.
These are general findings about the protocol/firmware family, confirmed
against real hardware during development — not specific to any single
device (no IPs, serial numbers or credentials here; those live in a private
development journal, not in this repo).

## Multi-device support

One config entry = one registrator, with its own dedicated
`DataUpdateCoordinator`/socket (not shared). This lets the integration
support N devices at once (e.g. one at home, one in the garage) without one
unreachable device blocking the others.

## Channel numbering is NOT consistent across commands

- **RTSP** (`camera.py`, `stream_source()`) numbers channels **from 1**.
- **`OPMonitor` / `AlarmInfo` / PTZ (`OPPTZControl`)** number channels
  **from 0**.

Any code that needs to translate between the two conventions does an
explicit `-1`/`+1` — never assume they match.

## Login

- Password hash is `sofia_hash`: MD5 digest of the password, then each pair
  of digest bytes mapped into a base62 alphabet
  (`0-9A-Za-z`), 8 characters total. Confirmed to handle passwords with
  special characters correctly.
- Login payload: `{"EncryptType": "MD5", "LoginType": "DVRIP-Web",
  "PassWord": <sofia_hash>, "UserName": <user>}`, message ID 1000, response
  1001. No salt/challenge — see the security note in the README.
- The login response has a `"DeviceType "` key (**note the trailing space**
  — a firmware typo) containing a readable model string (e.g. `"HVR"`,
  `"NVR"`). `SystemInfo.DeviceType` (message 1020/1021) is instead a
  **numeric** model code — don't confuse the two. `config_flow.py` prefers
  the login response's field for exactly this reason.

## Channel status (`NetWork.ChnStatus`, generic "config get" message 1042)

Returns up to 32 slots (not just the licensed channel count) with
`ChnName`/`CurRes`/`MaxRes`/`Status`. `Status` is one of `"Connected"` /
`"Offline"` / `"NoConfig"` — this is what backs `camera.available` instead
of relying on RTSP connection timeouts.

**On purely analog/AHD devices** (`SystemInfo.DigChannel == 0`), this
command still returns `Ret=100` but with every field empty — it only carries
real information for digital/network channels. `coordinator.py` detects this
case (no non-empty `Status` across all slots, on a `DigChannel=0` device) and
falls back to assuming every channel within `ChannelNum` is available,
rather than incorrectly reporting every camera as unavailable.

## Encoding: avoid "H265+"/"Smart H265" on Main stream

On some devices/firmware, a channel encoded with the proprietary "Smart"/"+"
compression variant (e.g. "H265+" instead of plain "H265") can silently stop
delivering video over the Main RTSP stream, while the device otherwise works
fine (confirmed via the native `OPMonitor` protocol on the same channel).
Audio may still flow normally on the same connection, which is a good sign
that this is an encoding/depacketization issue and not a network problem.
If Main stream stops delivering video unexpectedly, check the channel's
encoding setting in the device's own web panel before debugging network/
client code — switch to the Sub stream (`stream=1`) as a workaround if you
can't change the encoding.

## PTZ (`OPPTZControl`, message 1400)

The device family observed here **returns `Ret=100` (success) for
essentially any command payload**, including made-up direction strings or a
malformed request structure — it does not validate content. A successful
`ptz_move` service call is therefore **not proof** that the camera actually
moved; only a fixed (non-PTZ) test camera was available during development,
so the direction/zoom command names are based on general community
knowledge of the Xiongmai/DVRIP protocol family, not confirmed motion.

## Security: password hashes are readable by any logged-in user

The `Users` command (message 1472) returns every configured account's
password as its `sofia_hash`. Since login has no salt/challenge, this hash
is functionally equivalent to the plaintext password for authentication
purposes — any account that can log in can retrieve credentials sufficient
to log in as any other account (at least for accounts without the separate,
longer `PasswordV2` field some admin accounts have). This is a firmware
limitation, not something fixable from the Home Assistant side — see the
README for the recommended mitigation (dedicated, minimal-permission
account).

## Connection limits and stability

- `NetWork.NetCommon` (also message 1042) includes `TCPMaxConn` (commonly
  `10`), the device's own limit on simultaneous TCP connections to port
  34567. This integration uses at most two per device (status polling +
  alarm push listener) — RTSP live view is a separate port/protocol and
  doesn't count against this limit.
- Long-lived idle DVRIP sessions can die well before the `AliveInterval`
  value returned at login suggests — polling and keepalive intervals in
  this integration are set with a safety margin rather than trusting that
  value literally.
