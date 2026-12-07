# darkmount-nowplaying

Show the currently playing track — title, artist, progress bar and album art — on the media dock screen
of the **be quiet! Dark Mount** keyboard on **Linux**.

The official IO Center does this only on Windows: the web version cannot see what your system is
playing. This small daemon follows any [MPRIS](https://specifications.freedesktop.org/mpris-spec/latest/)
player (Spotify, browsers, VLC, mpv with mpris plugin, Rhythmbox, …) and talks to the keyboard directly
over hidraw.

[Українською](README.uk.md) · [Protocol notes](PROTOCOL.md)

> Unofficial project, not affiliated with or endorsed by be quiet!. Use at your own risk.

## What it does

- Title (large, scrolling), artist and a progress bar on the dock's media screen. Track, play/pause and
  seeks are sent at once; the progress position is refreshed every 10 s (see *Flash wear* below).
- Album art as a 70×70 square above the title; a note icon when the track has none.
- Picks the playing player; falls back to the last active one when everything is paused.
- Cyrillic is transliterated, because the dock font only covers Windows-1252.
- Uses a short session per update, so it can coexist with IO Center Web.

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

## Commands

```sh
darkmount-nowplaying run [--no-artwork] [--position-interval 10]   # the daemon (default)
darkmount-nowplaying probe                # read-only dump of what the dock reports
darkmount-nowplaying show "Title" "Artist" --position 30 --duration 60 --image cover.jpg
darkmount-nowplaying clear                # empty, stopped track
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

The numpad display keys also store their images in flash (they survive re-plugging), which is why this
project does not animate them.

## Troubleshooting

- `Dark Mount not found` — check `lsusb | grep 373f` and that the udev rule is installed; re-plug the keyboard.
- Nothing on the screen — open the media screen from the dock menu; check that `darkmount-nowplaying probe` works.
- A player is not picked up — check it with `busctl --user list | grep mpris`.

## How it was figured out

The media dock commands were reverse-engineered for interoperability; see [PROTOCOL.md](PROTOCOL.md).
Thanks to [darkmount-linux-oss](https://github.com/RJCogburn/darkmount-linux-oss) for documenting the
QLink frame format first — use it for lighting, key bindings and dock settings on Linux.

## License

MIT
