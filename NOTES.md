# Notes and findings

What was learned while building this project, beyond the byte layouts in [PROTOCOL.md](PROTOCOL.md):
what works, what does not, and why. Tested on a Dark Mount (`373f:0001`, QLink `01 00 00 01`) with the
numpad module on the right and the media dock attached, on Linux (KDE Plasma 5.27, X11, PipeWire).

## Where the information came from

- **IO Center Web** (`https://iocenter.bequiet.com/`) is a plain JavaScript single-page app using WebHID.
  Its bundle contains every enum (features, commands, statuses, key indices, effects) and the packet
  builders/parsers, readable after pretty-printing. Search for `createTransmitPacket(this.SessionId,P.…`
  to find how a command's data is built, and `parseIncomingPacket` for the response.
- **IO Center for Windows 1.4.1** was only needed for `SetPlaybackInfo`, which the web app never sends
  (it cannot see what the system plays). The installer is Inno Setup 6.3: innoextract 1.9 cannot unpack
  it, the git master can. The command was found by disassembling the .NET-free native exe with capstone
  around the cross-references of the media dock strings.
- **The keyboard itself**: notifications arrive on the vendor hidraw node, so listening while pressing
  keys shows what a binding really does.

## Sessions and IO Center Web

- One short session per operation (open, run, close) works and needs no keep-alives.
- The keyboard announces every OpenSession/CloseSession to other clients, and IO Center Web reacts to each
  one; a daemon that updates the dock every few seconds makes the web app sluggish. The daemon therefore
  pauses while another process has the hidraw node open (Chrome keeps it open while IO Center Web is
  connected) and resends everything afterwards.
- `GetActiveSessionInfo` is useless for detecting IO Center: the keyboard keeps reporting the last web
  session as active after the tab is closed.
- Notifications (key actions, state changes) arrive on every open descriptor of the hidraw node, without a
  session. Several processes may have the node open at once.

## Media dock

- The font is Windows-1252: UTF-8 shows as mojibake, Cyrillic has to be transliterated.
- The dock does not advance the progress bar itself; the host resends the position.
- The artwork slot is 70×70 RGB565; a bigger image there is drawn as garbage.
- Everything sent to the dock survives unplugging, and `SetPlaybackInfo` takes ≈5 ms (up to ≈45 ms)
  against ≈0.75 ms for a read: it is almost certainly written to flash. Hence the position is refreshed
  only every 10 s, and identical artwork is never re-uploaded.

## Numpad display keys

- 120×120 JPEG, rotated 90° clockwise before encoding; ≈0.6 s per key; stored in flash.
- Good for states that change a few times an hour (power, weather, server, microphone), not for graphs.
  The daemon redraws a key only when its state changes, with a per-source minimum interval, at most 30
  times an hour per key, and remembers what it drew across restarts.
- The bottom edge of a key is hard to see from a normal viewing angle: keep important text high.

## Key bindings

- A binding's action is either carried out by the keyboard or left to software. The keyboard sends HID
  codes for ordinary keys, volume and media keys, and opens the browser itself for **Open Browser**
  (no notification at all).
- **Media → MicMute** and **Media → Volume Mixer** send no HID code: the keyboard only broadcasts
  `BINDINGS / ActionFired` (`key u16, ?, type, action`). On Windows IO Center acts on it; on Linux nothing
  happens unless a program listens. This makes such a binding a free "software key": the daemon toggles
  the microphone for MicMute and opens configured URLs for keys listed in `[open]`.
- On Windows **Volume Mixer** keys open the Windows volume mixer even with no IO Center installed (seen with
  the daemon as the only client; the vendor interface shows nothing but the one ActionFired). MicMute
  does nothing on its own, so `[open]` keys are best bound to MicMute too.
- `SetBinding` (feature 17, command 2) for a Media action takes the same 4 bytes `GetBinding` (6) returns:
  `key u16 LE, function type u8, action u8`, e.g. `6d 00 02 04` = key 109 → Media → MicMute. It answers
  with no data, and `GetBinding` reads the new value back at once. Rebinding this way needs no IO Center.
- Muting the default recording device is invisible to Discord (it shows only its own mute), hence the
  optional `[mic] hotkey`, pressed with every MicMute.

## Lighting

- QLink lighting (`SetLayerConfig`) is persistent configuration: fine to read (the daemon reads the profile
  colour), wrong for anything that changes often.
- The **HID LampArray** interface (USB interface 3, usage page 0x59) is the real-time path: standard,
  documented in the HID Usage Tables, no flash writes, at most one update per 33 ms. 201 lamps: input
  bindings 1–105 are keys (the same indices as bindings), 106–201 the light frame around keyboard and
  numpad. Lamp positions are a coarse grid rather than real geometry.
- `AutonomousMode = 0` takes **all** lamps; there is no partial control. Lamps the host did not set keep
  the host's last colour (not the profile's), so to change only the frame the host fills the keys with the
  profile colour itself. `AutonomousMode = 1` restores the profile immediately; nothing is stored.
- Because of that the daemon takes the lamps only while it shows something (frame alert, volume bar, game
  layout) and hands them back afterwards and on exit (SIGTERM/SIGINT).
- On Windows the same interface is what Windows 11 Dynamic Lighting uses; very few games drive it.
- Reading the lamp table (one request/response per lamp) takes about 1.7 s for 201 lamps. The daemon reads
  it once at start-up and keeps it, so taking the lamps for a volume change costs about 50 ms.

## Game mode

- `KEYBOARD GetState/SetState` bit 0 is game mode (the same as Fn + Pause), bit 1 Snap Tap. The daemon sets
  bit 0 while a game is focused, after the focus has been stable for 2 s, and restores the previous state.
- Steam games, Proton included, can be recognised from `SteamAppId`/`SteamGameId` in the environment of the
  window's process (`_NET_WM_PID`); the Steam client itself does not have it.

## Linux specifics

- udev: all `ATTRS{}` keys of one rule must match the **same** parent device, so `bInterfaceNumber`
  (interface) and `idVendor` (USB device) cannot be combined. The rule matches the device path instead
  (`*:1.[23]/0003:373F:0001.*`), granting access to interfaces 2 (QLink) and 3 (LampArray) only. Granting
  all hidraw nodes of the keyboard would let any user program read keystrokes from interfaces 0 and 1.
- `udevadm trigger` after installing a rule may not re-apply permissions to an existing node; trigger that
  node with `--action=add` or re-plug the keyboard.
- hidraw writes are `0x00` + 64 bytes (no report IDs on the vendor interface); LampArray uses feature
  reports through `HIDIOCSFEATURE` / `HIDIOCGFEATURE`.
- The daemon needs PyGObject from the system, hence `pipx install --system-site-packages`.
- Volume and microphone come from `pactl` (`subscribe` for change events), which works with PipeWire.
- The active window is read with `xprop -spy` (X11 only). On Wayland a KWin script would be needed.

## Windows specifics

Written without the keyboard on a Windows machine: what follows is the design, not yet confirmed.

- Same code as on Linux; only the platform layer differs (`hid.py`, `media.py`, `audio.py`, `presence.py`,
  `games.py`, `winsession.py`). HID goes through `SetupDi*`/`HidD_*` with `ctypes`: the vendor collection
  is found by VID/PID and usage page `0xFF00`, LampArray by usage page `0x59`. Reads are overlapped so that
  they can time out. Windows wants feature report buffers as long as the collection's longest feature report.
- Every open handle of a HID collection gets its own copy of each input report, as with hidraw, so the
  action listener and the request/response code can keep separate handles.
- Track info comes from `GlobalSystemMediaTransportControlsSessionManager` (pywinrt). Spotify reports the
  timeline position only on seeks and state changes, so while playing the position is extrapolated from
  `LastUpdatedTime`. `Changing` (between tracks) counts as playing, so a track change is one dock write and
  not two. The thumbnail has no URL: the artwork key is the app id + title + artist + album.
- Volume and microphone use Core Audio (`IAudioEndpointVolume`, through comtypes), polled every 100 ms;
  a callback object would need a COM server for little gain. comtypes is told to use the multithreaded
  apartment, the one pywinrt uses.
- It cannot be a Windows service: services run in session 0 and see neither the user's media sessions nor
  their audio devices. It is a windowless `pythonw.exe` started from `HKCU\…\Run`. A hidden top-level
  window receives `WM_ENDSESSION`, so the dock is cleared at logoff and shutdown. (A message-only window
  would not get that broadcast.) A named mutex keeps it to one copy.
- Seeing who else has the device open would need handle enumeration (`NtQuerySystemInformation` and a
  name query on every file handle in other processes), which is slow and can hang on pipes. A visible
  window titled "IO Center" stands in for it. A browser window shows only its active tab's title, so IO
  Center Web in a background tab is missed.
- LampArray is also driven by Windows Dynamic Lighting, which can fight over AutonomousMode.

## Media dock menu: CUSTOM

The dock's own menu has CLOCK, ILLUMINATION, BRIGHTNESS, PROFILE, MEDIA and CUSTOM; CUSTOM is an ON/OFF
switch ("CUSTOM MODE"). Toggling it changes none of the readable settings (keyboard config and state,
lighting mode and layers, bindings config, macro config, dock config and profile were compared in both
positions). In IO Center for Windows `customModeData` sits with the lighting properties, the firmware has
a lighting mode `Custom` (2), and IO Center Web says multi-layer "custom lighting with up to 7 layers" is
a desktop-app feature. Most likely CUSTOM switches to those custom lighting layers, which only the Windows
app uploads; with none on the keyboard (`GetLayersLayout` returns `00`) the switch has no visible effect.

The Windows app (1.4.1, disassembled; not tested on the keyboard) uploads custom layers with
`SetLayersLayout` → per layer `SetLayerConfig` → `SetLayerName` → `SetLayerMask` (a bitmask of key indices)
and switches them on with `SetLightingMode(3)`, the value the web app names `Realtime`. It sends no other
command tied to the dock or profiles, so CUSTOM on the dock most likely just selects mode 3. Formats are in
[PROTOCOL.md](PROTOCOL.md#custom-lighting-layers-from-io-center-for-windows-not-tested). Two catches: every
write goes to flash, and IO Center Web resets mode 3 to General when it connects (the layers themselves
most likely stay).

## Ideas not done yet

- Track progress or album colour on the light frame; CPU load or temperature bar.
- Game data on the lighting (e.g. CS2 Game State Integration: health, ammo, bomb).
- The lighting mode `Realtime` (3) with `PerformRealtimeUpdates` over QLink, an alternative to LampArray.
- Profiles: switching (`Profile` binding type) and the profile name on the dock (`SetProfileInfo`).
- Custom lighting layers from Linux (`SetLayersLayout` / `SetLayerConfig` / `SetLayerMask`): a stored
  per-key colour layout that works without the daemon and on any computer, switched with CUSTOM on the
  dock. Formats are known from the Windows app (see above) but untested; every write goes to flash.
