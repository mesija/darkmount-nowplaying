"""Command line entry point: darkmount-nowplaying [run|keys|probe|show|clear|autostart]."""
import argparse
import logging
import logging.handlers
import os
import sys

from . import __version__, artwork, paths, protocol
from .text import to_dock_bytes

WINDOWS = sys.platform == "win32"


def cmd_run(args):
    from .daemon import run
    if WINDOWS:
        from . import winsession
        if not winsession.single_instance():
            sys.exit("darkmount-nowplaying is already running")
    run(show_artwork=not args.no_artwork, position_interval=args.position_interval,
        with_keys=not args.no_keys, with_actions=not args.no_actions,
        with_lighting=not args.no_lighting)


def cmd_keys(args):
    import time
    from . import keys
    cfg = keys.load_config(args.config) if args.config else keys.load_config()
    if not keys.start(protocol.Keyboard(args.device), cfg):
        sys.exit(f"no keys configured: add a [keys] table to {paths.CONFIG_FILE}")
    while True:
        time.sleep(3600)


def cmd_probe(args):
    kb = protocol.Keyboard(args.device)
    data = kb.probe()  # read-only, so it may run while the daemon or IO Center is connected
    for key, value in data.items():
        print(f"{key:20} {value.hex(' ')}")
    info = protocol.parse_playback_info(data["dock_playback_info"])
    print("playback:", {k: (v.decode("cp1252", "replace") if isinstance(v, bytes) else v) for k, v in info.items()})


def cmd_show(args):
    kb = protocol.Keyboard(args.device)
    state = {"stopped": protocol.STOPPED, "playing": protocol.PLAYING, "paused": protocol.PAUSED}[args.state]
    kb.set_playback_info(state, args.position, args.duration,
                         to_dock_bytes(args.artist), to_dock_bytes(args.album), to_dock_bytes(args.title))
    if args.image is not None:
        raw = None if args.image == "note" else artwork.fetch(args.image if "://" in args.image
                                                              else "file://" + args.image)
        kb.set_image(protocol.SLOT_ARTWORK, artwork.render(raw), artwork.ART_SIZE, artwork.ART_SIZE)


def cmd_clear(args):
    protocol.Keyboard(args.device).set_playback_info(protocol.STOPPED, 0, 0)


RUN_KEY = r"Software\Microsoft\Windows\CurrentVersion\Run"


def autostart_command(extra=()):
    """pythonw.exe -m darkmount_nowplaying run ...: no console window, logs go to the log file."""
    exe = sys.executable
    if os.path.basename(exe).lower() == "python.exe":
        windowless = os.path.join(os.path.dirname(exe), "pythonw.exe")
        if os.path.exists(windowless):
            exe = windowless
    if getattr(sys, "frozen", False):  # a bundled darkmount-nowplaying.exe
        return " ".join([f'"{exe}"', "run", *extra])
    return " ".join([f'"{exe}"', "-m", "darkmount_nowplaying", "run", *extra])


def cmd_autostart(args):
    import winreg
    with winreg.OpenKey(winreg.HKEY_CURRENT_USER, RUN_KEY, 0, winreg.KEY_READ | winreg.KEY_SET_VALUE) as k:
        if args.action == "on":
            command = autostart_command(args.extra)
            winreg.SetValueEx(k, paths.APP, 0, winreg.REG_SZ, command)
            print(f"starts at logon: {command}")
        elif args.action == "off":
            try:
                winreg.DeleteValue(k, paths.APP)
            except FileNotFoundError:
                pass
            print("autostart removed")
        else:
            try:
                print(winreg.QueryValueEx(k, paths.APP)[0])
            except FileNotFoundError:
                print("autostart is off")


def setup_logging(verbose, log_file):
    level = logging.DEBUG if verbose else logging.INFO
    fmt = logging.Formatter("%(asctime)s %(levelname)s %(message)s", datefmt="%H:%M:%S")
    handlers = []
    if sys.stderr is not None:  # pythonw.exe has no console
        handlers.append(logging.StreamHandler())
    if log_file or sys.stderr is None:
        path = log_file or paths.LOG_FILE
        os.makedirs(os.path.dirname(path) or ".", exist_ok=True)
        handlers.append(logging.handlers.RotatingFileHandler(path, maxBytes=1_000_000, backupCount=1,
                                                             encoding="utf-8"))
        fmt.datefmt = "%Y-%m-%d %H:%M:%S"
    for h in handlers:
        h.setFormatter(fmt)
    logging.basicConfig(level=level, handlers=handlers)
    # comtypes logs every COM call (CoInitializeEx, Release ...) at DEBUG: keep -v to our own messages
    logging.getLogger("comtypes").setLevel(logging.INFO)


def main(argv=None):
    p = argparse.ArgumentParser(prog="darkmount-nowplaying",
                                description="Show the current track on the be quiet! Dark Mount media dock.")
    p.add_argument("--version", action="version", version=__version__)
    p.add_argument("-v", "--verbose", action="store_true")
    p.add_argument("--device", help="device path of the vendor interface (default: autodetect)")
    p.add_argument("--log-file", help="also log to this file (default without a console: "
                                      f"{paths.LOG_FILE})")
    sub = p.add_subparsers(dest="cmd")

    r = sub.add_parser("run", help="follow the media players (default)")
    r.add_argument("--no-artwork", action="store_true", help="do not upload album art")
    r.add_argument("--position-interval", type=int, default=10, metavar="SECONDS",
                   help="refresh the progress position every N seconds while playing; 0 = only on "
                        "track/state changes and seeks (default: 10; the keyboard stores this in flash)")
    r.add_argument("--no-keys", action="store_true", help="do not drive the numpad display keys")
    r.add_argument("--no-actions", action="store_true",
                   help="ignore keys bound to Media -> MicMute (normally the microphone is toggled)")
    r.add_argument("--no-lighting", action="store_true", help="do not show frame alerts (see config.toml)")
    r.set_defaults(func=cmd_run)

    k = sub.add_parser("keys", help="only drive the numpad display keys (see config.toml)")
    k.add_argument("--config", help=f"config file (default: {paths.CONFIG_FILE})")
    k.set_defaults(func=cmd_keys)

    sub.add_parser("probe", help="read-only dump of the dock state").set_defaults(func=cmd_probe)

    s = sub.add_parser("show", help="show arbitrary text on the dock")
    s.add_argument("title")
    s.add_argument("artist", nargs="?", default="")
    s.add_argument("--album", default="")
    s.add_argument("--state", choices=["playing", "paused", "stopped"], default="playing")
    s.add_argument("--position", type=int, default=0, help="seconds")
    s.add_argument("--duration", type=int, default=0, help="seconds")
    s.add_argument("--image", help="path/URL of a cover image, or 'note' for the note icon")
    s.set_defaults(func=cmd_show)

    sub.add_parser("clear", help="send an empty, stopped track").set_defaults(func=cmd_clear)

    if WINDOWS:
        a = sub.add_parser("autostart", help="start the daemon at logon (Windows)")
        a.add_argument("action", choices=["on", "off", "status"])
        a.add_argument("extra", nargs="*", metavar="RUN_OPTION",
                       help="options for `run`, after --, e.g. -- --no-lighting")
        a.set_defaults(func=cmd_autostart)

    args = p.parse_args(argv)
    setup_logging(args.verbose, args.log_file)
    if not getattr(args, "func", None):
        args = p.parse_args(["run"] + (argv or sys.argv[1:]))
    try:
        args.func(args)
    except protocol.QLinkError as e:
        sys.exit(f"error: {e}")


if __name__ == "__main__":
    main()
