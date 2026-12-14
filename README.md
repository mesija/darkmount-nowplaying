# darkmount-nowplaying

Show the currently playing track — title, artist, progress bar and album art — on the media dock screen
of the **be quiet! Dark Mount** keyboard on **Linux** and **Windows**, and optional status icons (power,
weather, server, microphone) on the numpad display keys.

The official IO Center does this only in its Windows app: the web version cannot see what your system is
playing. On Linux this small daemon follows any [MPRIS](https://specifications.freedesktop.org/mpris-spec/latest/)
player (Spotify, browsers, VLC, mpv with mpris plugin, Rhythmbox, …) and talks to the keyboard directly
over hidraw. On Windows it replaces the IO Center app (which can crash while reading the keyboard's
configuration) and follows the media sessions Windows shows in its volume flyout; see [Windows](#windows).

[Українською](README.uk.md) · [Protocol notes](PROTOCOL.md) · [Findings](NOTES.md)

> Unofficial project, not affiliated with or endorsed by be quiet!. Use at your own risk.

## What it does

- Title (large, scrolling), artist and a progress bar on the dock's media screen. Track, play/pause and
  seeks are sent at once; the progress position is refreshed every 10 s (see *Flash wear* below).
- Album art as a 70×70 square above the title; a note icon when the track has none.
- Picks the playing player; falls back to the last active one when everything is paused.
- Clears the dock (empty track, note icon) when the last player closes and when the daemon stops, so no
  stale track is left on it after logout or shutdown.
- Cyrillic is transliterated, because the dock font only covers Windows-1252.
- Steps aside while IO Center Web has the keyboard open, and catches up when it is closed.
- Optional: status icons on the eight numpad display keys, alerts on the light frame, a volume bar on
  F1–F12 and a game profile (see below).
- Makes keys bound to **Media → MicMute** work on Linux, and opens URLs from your config on key press (see below).

## Requirements

- Linux with `hidraw`, a D-Bus session bus and an MPRIS-capable player
- Python 3.9+, [PyGObject](https://pygobject.gnome.org/) and Pillow
  - Debian/Ubuntu: `sudo apt install python3-gi python3-pil pipx`
  - Fedora: `sudo dnf install python3-gobject python3-pillow pipx`
  - Arch: `sudo pacman -S python-gobject python-pillow python-pipx`
- Tested with a Dark Mount (`373f:0001`) with the media dock attached.

## Install

```sh
git clone https://github.com/mesija/darkmount-nowplaying.git
cd darkmount-nowplaying

# 1. allow your user to access the keyboard (then unplug and re-plug it)
sudo cp contrib/70-darkmount.rules /etc/udev/rules.d/
sudo udevadm control --reload-rules && sudo udevadm trigger

# 2. install the command (system site packages are needed for PyGObject)
pipx install --system-site-packages .

# 3. start it now and on every login
mkdir -p ~/.config/systemd/user
cp contrib/darkmount-nowplaying.service ~/.config/systemd/user/
systemctl --user daemon-reload
systemctl --user enable --now darkmount-nowplaying
```

Open the media (music) screen in the dock menu to see it. Logs: `journalctl --user -u darkmount-nowplaying -f`.

Without installing: `PYTHONPATH=src python3 -m darkmount_nowplaying run`.

## Windows

> The Windows port has not been tested on the keyboard yet. Logs from a first run are welcome.

The daemon runs as a background program of your user, started at logon. It is not a Windows service,
because services cannot see what your session is playing. Quit IO Center for Windows and turn it off in
*Settings → Apps → Startup*, because both programs would drive the keyboard at once. Use IO Center Web for
settings: the daemon steps aside while it is open (see below).

```powershell
winget install Python.Python.3.13          # or from python.org; Python 3.10+
git clone https://github.com/mesija/darkmount-nowplaying.git
cd darkmount-nowplaying
py -m pip install --user .
py -m darkmount_nowplaying probe           # should print what the dock reports
py -m darkmount_nowplaying autostart on    # start at every logon, without a window
pyw -m darkmount_nowplaying run            # start it now, without a window
```

No driver or udev rule is needed. The config is `%APPDATA%\darkmount-nowplaying\config.toml`
(`contrib\config.example.toml` is the template). The log is `%LOCALAPPDATA%\darkmount-nowplaying\daemon.log`.
To watch it live, end `pythonw.exe` in Task Manager and run `py -m darkmount_nowplaying -v run` in a
console. Only one copy runs at a time. `autostart off` removes the logon entry.

| | Linux | Windows |
|---|---|---|
| Track | MPRIS players | Windows media sessions (Spotify, browsers, media players: whatever the volume flyout shows) |
| Album art | `mpris:artUrl` | the session's thumbnail |
| Microphone, volume | default PipeWire/PulseAudio source and sink | default recording and playback devices |
| Game profile | X11: Steam (`SteamAppId`) or `WM_CLASS` | the foreground window: anything under `steamapps\common`, or an exe name / window class from `classes` (e.g. `"game.exe"`) |
| Opening `[open]` targets | `xdg-open` | the default app (`os.startfile`) |
| Stepping aside for IO Center | another process has the hidraw node open | a visible window whose title contains "IO Center" (in a browser, its tab must be the active one) |
| Clearing the dock | on SIGTERM (logout, shutdown) | on logoff and shutdown (`WM_ENDSESSION`), Ctrl+C |

Frame alerts, the volume bar and game keys use HID LampArray, which Windows *Dynamic Lighting* also
drives. If they flicker or do not show, turn Dynamic Lighting off for the Dark Mount in *Settings →
Personalization → Dynamic Lighting*. The numpad icons use Segoe UI unless DejaVu Sans is installed, so they
look a little different from Linux.

## Numpad display keys (optional)

The daemon can also draw status icons on the numpad display keys. Copy the example config and pick a source
for each key (slots 1–4 are the top row, 5–8 the bottom row):

```sh
mkdir -p ~/.config/darkmount-nowplaying
cp contrib/config.example.toml ~/.config/darkmount-nowplaying/config.toml
chmod 600 ~/.config/darkmount-nowplaying/config.toml
```

| Source | Shows | Redrawn |
|---|---|---|
| `power` | white bulb when there is power; struck-out black bulb on a bright red key when there is none; a grey bulb with a “?” when the server has not answered for over a minute; the time of the next scheduled change below | on change |
| `weather` | weather symbol and temperature ([Open-Meteo](https://open-meteo.com/), `[weather] lat/lon`) | at most every 30 min |
| `server` | white server icon when fine; bright red key on a problem (service down, disk ≥ 90 %, CPU ≥ 85 °C) or no connection | at most every 5 min |
| `mic` | white microphone when live; bright red key when the default PipeWire/PulseAudio source is muted | on change |

`power` and `server` read `/api/power` and `/api/server` from the author's home server (`[smart] url`);
the expected JSON fields are in `PowerSource` / `ServerSource` in `keys.py` — adapt them to your own source.
To toggle the microphone from the key, bind it to **Media → MicMute** in IO Center (see below).

Keys are redrawn only when their state changes, at most 30 times an hour per key, and the last drawn state
is kept in `~/.cache/darkmount-nowplaying/keys.json`, so restarts do not rewrite them (see *Flash wear*).
Run with `--no-keys` to leave the keys alone, or `darkmount-nowplaying keys` to drive only the keys.

## Frame alerts and volume bar (optional)

The keyboard also has a standard HID **LampArray** interface (the one Windows Dynamic Lighting uses), which
allows real-time lighting without writing to flash. With `[frame] alerts = true` in `config.toml` the daemon
lights the frame around the keyboard and numpad while something needs attention:

| Alert | Frame |
|---|---|
| no power | solid red |
| server problem or no connection | red pulse |
| power cut scheduled within 15 minutes | orange pulse |

The data comes from the same `[smart] url` as the `power` and `server` keys. While no alert is active the
lighting belongs to the keyboard as usual. LampArray has no partial control, so during an alert the keys are
filled with your profile's colour (read from the keyboard); animated effects pause until the alert is over.
With `[lighting] volume = true`, F1–F12 show the output volume as a white bar for 2 seconds after it changes
(orange above 100 %, all red when muted), whether it was changed from the keyboard's dial or anywhere else.

The lighting is handed back when the daemon stops, and left alone while IO Center Web is open.
`--no-lighting` turns all of this off.

## Game profile (optional; X11 on Linux)

With `[game] enabled = true`, while a game has the focus only the keys it uses are lit (in your profile's
colour, the rest dimmed) and the keyboard's game mode is turned on; both are undone when you switch away or
quit. Steam games, Proton included, are detected from `SteamAppId` in the window's process environment;
add the `WM_CLASS` of other games to `classes` (`xprop WM_CLASS`, then click the window). The keys default
to Esc, Tab, 1–5, Q, W, E, R, F, A, S, D, M, left Shift, left Ctrl and Space; change them with `keys`
(names as on the keycaps: `"W"`, `"SPACE"`, `"LSHIFT"`, `"F5"`, `"KP1"`, …). Frame alerts and the volume
bar still show on top. The active window is followed with `xprop`, so this needs an X11 session.

## MicMute keys and opening URLs

A key bound to **Media → MicMute** in IO Center sends no key code to the computer: the keyboard only
broadcasts a notification on its vendor interface, and IO Center for Windows mutes the microphone itself.
The daemon listens for these notifications (without opening a session, so IO Center Web is not disturbed)
and toggles the default source with `pactl set-source-mute @DEFAULT_SOURCE@ toggle` (Windows: mutes the
default recording device). It works with or without the numpad display keys; run with `--no-actions` to
turn it off.

That mute is system-wide but invisible to apps with their own mute button: Discord, for one, keeps showing
an open microphone. To make the key toggle the app's mute too, give the daemon a shortcut in `[mic]` and set
the same shortcut in the app (Discord: *Settings → Keybinds → Toggle Mute*). The daemon presses it on every
MicMute key press (Windows: `SendInput`; Linux: `xdotool`, X11 only).

```toml
[mic]
hotkey = "ctrl+shift+alt+m"
```

To open a URL with a key, bind it to **Media → MicMute** as well and put the URL in the `[open]` table of
`config.toml` (slots 1–8 as in `[keys]`; a file or folder path works too). A key listed in `[open]` opens its
URL instead of toggling the microphone. The daemon opens it with `xdg-open` (Windows: the default app).
**Media → Volume Mixer** works on Linux too, but on Windows it also opens the Windows volume mixer. Do not use
*Open Browser* for this: the keyboard carries that out by itself and the daemon never hears of it.

```toml
[open]
1 = "https://example.org/dashboard"
2 = "~/Documents"
```

## Commands

```sh
darkmount-nowplaying run [--no-artwork] [--no-keys] [--no-actions] [--no-lighting] [--position-interval 10]   # the daemon (default)
darkmount-nowplaying keys                 # only the numpad display keys
darkmount-nowplaying probe                # read-only dump of what the dock reports
darkmount-nowplaying show "Title" "Artist" --position 30 --duration 60 --image cover.jpg
darkmount-nowplaying clear                # empty, stopped track
darkmount-nowplaying autostart on|off|status   # Windows: start at logon (py -m darkmount_nowplaying ...)
```

`show` can put any text on the dock, e.g. from a script. If the daemon is running it will overwrite it on
the next update.

## Flash wear

The keyboard keeps playback info and artwork across power cycles, and `SetPlaybackInfo` takes noticeably
longer than a read (≈5 ms, up to ≈45 ms), so it most likely writes to flash. The dock does not advance the
progress bar by itself, so the position has to be re-sent. To keep writes low the daemon:

- sends track changes, play/pause and seeks immediately;
- refreshes the position only every `--position-interval` seconds (default 10; `0` disables it);
- never uploads the same artwork twice in a row.

The numpad display keys also store their images in flash (they survive re-plugging), which is why they
only show states, never live graphs.

## IO Center Web

The keyboard only lets one client work at a time, and every session we open makes IO Center Web react.
Before each update the daemon checks whether another program (the browser running IO Center Web) has the
keyboard's hidraw node open; if so it pauses, rechecks every 5 s, and resends everything once it is gone.
(`GetActiveSessionInfo` is not usable for this: the keyboard keeps reporting the last web session as active
after the tab is closed.)

## Troubleshooting

- `Dark Mount not found` — check `lsusb | grep 373f` and that the udev rule is installed; re-plug the keyboard.
- Nothing on the screen — open the media screen from the dock menu; check that `darkmount-nowplaying probe` works.
- A player is not picked up — check it with `busctl --user list | grep mpris`.
- Nothing updates and the log says `IO Center is connected` — close the IO Center Web tab.

## How it was figured out

The media dock commands were reverse-engineered for interoperability; see [PROTOCOL.md](PROTOCOL.md).
Thanks to [darkmount-linux-oss](https://github.com/RJCogburn/darkmount-linux-oss) for documenting the
QLink frame format first — use it for lighting, key bindings and dock settings on Linux.

## License

MIT
