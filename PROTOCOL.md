# be quiet! Dark Mount — protocol notes

What is documented here was worked out for interoperability on Linux: from the public
IO Center web app (`https://iocenter.bequiet.com/`, plain JavaScript), from the Windows IO Center 1.4.1
(only to learn the layout of one command the web app does not use) and by testing on a real keyboard
(firmware reporting QLink version `01 00 00 01`). No vendor code is included in this repository.

The general frame format was first documented by
[darkmount-linux-oss](https://github.com/RJCogburn/darkmount-linux-oss); the media dock parts
(`SetPlaybackInfo`, `SetImage` artwork slot) are new here.

Practical findings (what works, what does not, Linux specifics, flash wear) are collected in
[NOTES.md](NOTES.md).

## Transport

| | |
|---|---|
| USB ID | `373f:0001` (be quiet! Dark Mount) |
| Interface | #2, HID usage page `0xFF00`, 64-byte input/output reports, no report IDs |
| Linux node | `/dev/hidrawN` (write `0x00` + 64 bytes; reads return 64 bytes) |
| Windows | the HID collection with usage page `0xFF00` (`WriteFile`/`ReadFile` of `0x00` + 64 bytes) |

## Frames

All requests and responses are 64-byte frames, CRC-16/Modbus over bytes 0–61, stored little-endian in bytes 62–63.

First frame:

| Byte | Meaning |
|---|---|
| 0 | payload length = data length + 6 |
| 1 | sequence: `0` for single-frame messages; for multi-frame messages `index \| 0x80` while more frames follow |
| 2 | session ID (0 before a session is opened) |
| 3 | status (`0` in requests; result code in responses) |
| 4 | request ID (1–255, echoed in the response) |
| 5 | feature ID |
| 6 | command ID |
| 7–61 | data (up to 55 bytes) |
| 62–63 | CRC |

Continuation frame (index ≥ 1): byte 0 = data length + 2, byte 1 = sequence, byte 2 = session,
bytes 3–61 = data (up to 59 bytes).

Status codes: 0 SUCCESS, 1 INVALID_SESSION_ID, 2 INVALID_FEATURE_ID, 3 INVALID_COMMAND_ID,
4 INVALID_REQUEST_ID, 5 INVALID_PARAMETER, 6 TIMEOUT, 7 BUSY, 8 NOT_AUTHORIZED, 9 NOT_ACTIVE,
10 INVALID_STATE, 11 INVALID_SIZE, 12 INSUFFICIENT_RESOURCES, 13 NOT_SUPPORTED.

The keyboard also sends unsolicited notification frames (e.g. session state changes); skip frames whose
request ID / feature / command do not match the pending request.

## Sessions (feature 1, ROOT)

| Command | ID | Request data | Response data |
|---|---|---|---|
| OpenSession | 1 | nonce u32 LE, client type u8 (1 = desktop app, 2 = web) | connection id u32, session id u8, state u8, timeout u8 (s) |
| CloseSession | 2 | session id u8 | |
| KeepAlive | 3 | | |
| GetSupportedFeatures | 4 | | count u8, then (feature u8, version u8) pairs |
| GetQLinkVersion | 5 | | 4 bytes |
| GetActiveSessionInfo | 6 | (works with session 0) | session id u8, timeout u8, client type u8 |

Client types: 0 Unspecified, 1 QControl (desktop app), 2 Web. Session states: 0 Inactive, 1 Active.
ROOT notifications: SessionStateChanged 1, ActiveSessionChanged 2, StateChangeRequested 3,
StateChangeDecision 4.

Opening a short session for each operation and closing it afterwards works well and does not need
keep-alives. Every OpenSession/CloseSession is announced to other connected clients, and IO Center Web
reacts to each one, so do not open sessions while it is connected.

`GetActiveSessionInfo` keeps reporting the last web session (client type 2) as active even after the
IO Center Web tab has been closed, so it cannot tell whether IO Center is still there. On Linux, checking
whether another process has the hidraw node open works.

## Media dock (feature 33)

| Command | ID |
|---|---|
| GetState | 1 — `state u8` (1 = connected), `position u8` (1 left, 2 right) |
| GetConfig / SetConfig | 2 / 3 — accent colour RGB, clock mode (0 = 12 h, 1 = 24 h), screensaver mode (0 off, 1 clock, 2 image), screensaver timeout u16, screen-off timeout u16 |
| GetDateTime / SetDateTime | 4 / 5 — local time as epoch seconds, u32 LE |
| GetImage / SetImage | 6 / 7 — see below |
| GetProfileInfo / SetProfileInfo | 8 / 9 — `len u8` + profile name |
| GetPlaybackInfo / SetPlaybackInfo | 10 / 11 — see below |

### SetPlaybackInfo (11)

```
state     u8      0 = stopped, 1 = playing, 2 = paused
position  u16 LE  seconds
duration  u16 LE  seconds (the progress bar shows position / duration)
artist    u8 length + bytes
album     u8 length + bytes
title     u8 length + bytes
```

The keyboard stores the payload as-is (`GetPlaybackInfo` echoes it back); the dock parses it when drawing
the media screen: title in large scrolling text, artist below it, then the progress bar.
The album is not shown.

Strings are rendered with a **Windows-1252** font. UTF-8 shows up as mojibake (`Ð`, `Ñ`, `€` …), so
non-Latin text has to be transliterated.

Multi-frame payloads (e.g. 134 bytes) are accepted.

The dock does **not** advance the progress bar on its own while `state = playing`; the host has to send
new positions. The payload survives unplugging the keyboard, and `SetPlaybackInfo` takes ≈5 ms (max ≈45 ms)
versus ≈0.75 ms for reads, so it is most likely written to flash: avoid sending it more often than needed.

### SetImage (7)

Request data: `slot u8`, `offset u32 LE`, then bytes. Slot `0` = screensaver (320×240), slot `1` = artwork.

The upload is a header written at offset 0, followed by the pixel data in chunks written at
`offset = 9 + pixel byte index` (IO Center uses 49-byte chunks so each request fits in one frame):

```
total size u32 LE   pixel bytes + 9
width      u16 LE
height     u16 LE
format     u8       1 = RGB565 (2 = PNG, 3 = JPEG, 4 = WebP exist in the enum; only RGB565 was tested)
```

Pixels are RGB565 little-endian, row-major.

The **artwork slot is drawn as a 70×70 square** above the title on the media screen (where the note icon is
by default). A 70×70 upload takes about 0.4 s and survives power cycles. Uploading a 320×240 image there produces garbage.

## Numpad display keys (feature 32)

| Command | ID |
|---|---|
| GetState | 1 — `state u8` (1 = connected), `position u8` |
| SetImage / GetImage | 2 / 3 |

`SetImage` request data: `key id u16 LE`, `offset u32 LE`, bytes — same header/chunk scheme as the dock
(header at offset 0, data at `9 + index`, 49-byte chunks). Key IDs 109–116: top row left to right, then the
bottom row. IO Center sends a 120×120 **JPEG** (format 3), rotated 90° clockwise before encoding.
A ~3.7 KB image takes ≈0.6 s and is stored in flash (it survives re-plugging), so these keys are
not suitable for frequently changing content.

## Binding notifications (feature 17, BINDINGS)

When a key with a software action is pressed, the keyboard broadcasts an **ActionFired** notification
(command 2) on the vendor interface. It reaches every process that has the hidraw node open, even
without an open session. Data: `key id u16 LE`, one byte (seen as `01`), `function type u8`, `action u8`.

Example, numpad key 112 bound to Media → MicMute:

```
0b 00 e4 00 00 11 02 | 70 00 01 02 04
```

Function types: 0 Default, 1 StandardKey, 2 Media, 3 Mouse, 4 OpenFolder, 5 OpenFile, 6 OpenBrowser,
7 WindowsShortcut, 8 Profile, 9 Backlight, 10 Macro, 11 AltCode, 12 Disable.
Media actions: 1 IncreaseVolume, 2 DecreaseVolume, 3 Mute, 4 MicMute, 5 NextTrack, 6 PrevTrack,
7 PlayPause, 8 Stop, 9 LaunchVolume, 10 SpecificSound.

Not every binding is announced. Media → MicMute and Media → Volume Mixer (LaunchVolume), which IO Center
for Windows carries out in software, are. Open Browser is carried out by the keyboard itself (the URL is
stored on it, `SetBinding` data: `len u8` + ASCII string) and produces no notification.

MicMute sends no HID key code at all (the microphone state does not change on Linux), so the host has to
act on this notification. Other commands of the feature: GetBindings 1, SetBinding 2, ClearBinding 3,
GetConfig 4, SetConfig 5, GetBinding 6; notifications BindingChanged 1, ConfigChanged 3.

## Keyboard state (feature 7, KEYBOARD)

`GetState` (4) returns one byte and `SetState` (5) takes one: bit 0 = game mode (also toggled with
Fn + Pause), bit 1 = Snap Tap. The keyboard announces changes with the `StateChanged` (2) notification.

## LampArray (USB interface 3)

Besides QLink, the keyboard exposes a standard HID LampArray (usage page `0x59`) with feature reports only:

| Report | Content |
|---|---|
| 1 LampArrayAttributes | lamp count u16, bounding box w/h/d u32 µm (440×140×50 mm), kind u32 (1 = keyboard), min update interval u32 µs (33 333) |
| 2 LampAttributesRequest | lamp id u16 |
| 3 LampAttributesResponse | lamp id u16, x/y/z u32, update latency u32, purposes u32, red/green/blue level counts u8, programmable u8, input binding u8 |
| 4 LampMultiUpdate | count u8, flags u8 (1 = update complete), 8 lamp ids u16, 8 × RGB |
| 5 LampRangeUpdate | flags u8, first id u16, last id u16, RGB |
| 6 LampArrayControl | autonomous mode u8 |

There are 201 lamps. Their positions form a coarse grid rather than real geometry. The input binding is
the keyboard's own key index: 1–105 are keys (87 Esc, 88–99 F1–F12), 106–201 the light frame around the
keyboard and numpad.

Setting autonomous mode to 0 hands every lamp to the host; setting it back to 1 restores the keyboard's
lighting profile. Nothing is stored. There is no partial control: lamps the host has not set keep the last
colour the host gave them (not the profile's), so a host that only wants to change the frame has to fill
the keys itself. The profile is readable over QLink: LIGHTINGS (16) `GetLayerConfig` (5) with layer 0
returns `effect u8 (0 Static … 6 Off), direction u8, brightness u8 (%), speed u8, colour mode u8
(0 single, 1 dual, 2 gradient, 3 oriented gradient)`, then the colours (single: RGB at bytes 5–7).

## Feature IDs

| ID | Feature | | ID | Feature |
|---|---|---|---|---|
| 1 | ROOT | | 16 | LIGHTINGS |
| 2 | DFU | | 17 | BINDINGS |
| 3 | DEVICE_INFO | | 18 | MACROS |
| 4 | STORAGE | | 32 | NUMPAD_MODULE |
| 5 | HUB | | 33 | MEDIA_DOCK_MODULE |
| 6 | USB_DEVICE (GetPollingRate / SetPollingRate) | | 48 | SENSORS |
| 7 | KEYBOARD | | 49 | CONTROLS |
| 8 | MOUSE | | 50 | ARGB_DEVICE |
| 9 | BATTERY | | 51 | DISPLAY_UNIT |
| 10 | PAIRING | | 52 | KEY_VALUE_STORAGE |
| | | | 53 / 64 | ONE_CORD_DEVICE / STANDALONE_DISPLAY |

This is the enum shared by all be quiet! devices in IO Center; `GetSupportedFeatures` lists the ones a
device really has. Notification of feature F, number N, is a frame with feature F and command N whose
request ID does not belong to a pending request. DEVICE_INFO sends DeviceInfoChanged 1.

## Keyboard commands (feature 7, KEYBOARD)

GetLayout 1, GetConfig 2, SetConfig 3, GetState 4, SetState 5, GetSnapTapConfig 6, SetSnapTapConfig 7.
Notifications: ConfigChanged 1, StateChanged 2 (data[1] = state byte), SnapTapConfigChanged 3.

`SetConfig` takes one byte, IO Center's `keyConfig` bitmask of shortcuts to disable (most likely while
game mode is on; not tested): SHIFT_TAB 1, ALT_F4 2, Win 4, ALT_TAB 8, CAPS_LOCK 16.

## Lighting commands (feature 16, LIGHTINGS)

GetLightingMode 1, SetLightingMode 2, GetLayersLayout 3, SetLayersLayout 4, GetLayerConfig 5,
SetLayerConfig 6, GetLayerMask 7, SetLayerMask 8, GetLayerName 9, SetLayerName 10, GetPlaybackState 11,
SetPlaybackState 12, PerformRealtimeUpdates 13, GetGlobalLayers 14, GetCalibration 15, SetCalibration 16.

Lighting modes (web app's names): 0 Off, 1 General, 2 Custom, 3 Realtime; see below for what 3 really is.
IO Center Web resets any mode above 1 to General
when it connects. Effects: 0 Static, 1 ColorWave, 2 Tornado, 3 Breathing, 4 Reactive, 5 Matrix, 6 Off,
7 Ripple. Colour modes: 0 single, 1 dual, 2 gradient (byte 5 = stop count, then RGB + position per stop),
3 oriented gradient (byte 8 = stop count). `PerformRealtimeUpdates` is called without data by the web app;
its payload was not worked out because LampArray (below) does the same job with a documented protocol.
`SetLayerConfig` is stored on the keyboard: do not use it for animations.

### Custom lighting layers (from IO Center for Windows, not tested)

IO Center Web never writes these; the formats below come from disassembling IO Center for Windows 1.4.1 and
have **not** been tried on the keyboard. All fields are u8 (u16 little-endian where noted); every Set command
is stored in flash.

| Command | Data |
|---|---|
| SetLayersLayout 4 | `count`, then `count` layer IDs (1, 2, 3…) in stacking order; `00` = no custom layers |
| SetLayerConfig 6 | `layerId`, `effect`, `direction`, `brightness` (%), `speed`, `colourMode`, colours (as for layer 0), for Ripple 3 more bytes |
| SetLayerMask 8 | `layerId`, `maskLen`, mask: one bit per key index (bit *n* = key *n*, LSB first, about 15 bytes for 105 keys) |
| SetLayerName 10 | `layerId`, `len`, UTF-8 name |
| GetLayersLayout 3 / GetLayerConfig 5 / GetLayerMask 7 / GetLayerName 9 | `layerId` (none for 3); reply as the Set data |

The Windows app uploads the layout first, then for each layer config → name → mask, and activates the
layers with `SetLightingMode` **3**: on the wire 3 is the mode the web app's enum calls `Realtime`, while the
Windows app calls it `Custom` and never sends 2. Layer 0 is the general (profile) layer; `GetLayerMask(0)`
answers INVALID_PARAMETER. On a keyboard that never met the Windows app: layout `00`, mode 1.

## Macros (feature 18, MACROS)

GetMacros 1, SetMacros 2, GetMacroConfig 3, SetMacroConfig 4, GetMacroEvents 5, SetMacroEvents 6,
GetMacroName 7, SetMacroName 8, StartRecording 9, StopRecording 10, AbortPlayback 11.
Notifications: MacrosChanged 1, MacroConfigChanged 2, MacroEventsChanged 3, MacroNameChanged 4,
InputEvent 5 (key events while recording). Not used by this project.

## Key indices

Used by bindings, ActionFired notifications and as LampArray input bindings:

| | |
|---|---|
| 1–14 | `` ` `` 1 2 3 4 5 6 7 8 9 0 - = Backspace |
| 15–28 | Tab Q W E R T Y U I O P [ ] \ |
| 29–41 | CapsLock A S D F G H J K L ; ' Enter |
| 42–53 | LShift Z X C V B N M , . / RShift |
| 54–59 | LCtrl Fn LAlt Space RAlt RCtrl |
| 60–69 | Insert Delete Left Home End Up Down PageUp PageDown Right |
| 70–86 | numpad: NumLock 7 4 1 / 8 5 2 0 * 9 6 3 . - + Enter |
| 87–99 | Esc F1–F12 |
| 100–105 | PrintScreen ScrollLock Pause LWin Menu ISO-key |
| 106–108 | (not keys; LampArray uses 106–201 for the light frame) |
| 109–116 | numpad display keys B1–B8 (top row left to right, then bottom row) |
| 117–120 | dock: Mute, PlayPause, PreviousTrack, NextTrack |

(The media dock's own buttons use a second table, `KEY_ID2_*`, in bindings.)

## Tools

`darkmount-nowplaying probe` dumps what the dock reports without changing anything, and
`darkmount-nowplaying show "Title" "Artist" --position 30 --duration 60 --image note`
sends arbitrary data.
