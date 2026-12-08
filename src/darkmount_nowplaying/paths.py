"""Where the config, the state cache and the log live on each platform."""
import os
import sys

APP = "darkmount-nowplaying"

if sys.platform == "win32":
    CONFIG_DIR = os.path.join(os.environ.get("APPDATA") or os.path.expanduser("~\\AppData\\Roaming"), APP)
    CACHE_DIR = os.path.join(os.environ.get("LOCALAPPDATA") or os.path.expanduser("~\\AppData\\Local"), APP)
else:
    CONFIG_DIR = os.path.expanduser(f"~/.config/{APP}")
    CACHE_DIR = os.path.expanduser(f"~/.cache/{APP}")

CONFIG_FILE = os.path.join(CONFIG_DIR, "config.toml")
KEYS_STATE_FILE = os.path.join(CACHE_DIR, "keys.json")
LOG_FILE = os.path.join(CACHE_DIR, "daemon.log")
