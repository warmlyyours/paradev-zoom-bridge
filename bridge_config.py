"""Configuration is local to the bridge user and independent of the checkout."""
import json
import os
import re
import stat
import tempfile
from pathlib import Path
from uuid import UUID
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

CONFIG = Path.home() / ".config/paradev-zoom-bridge"
STATE = Path.home() / ".local/state/paradev-zoom-bridge"
CREDENTIALS = ("ZOOM_CLIENT_ID", "ZOOM_CLIENT_SECRET", "ZOOM_BOT_JID", "ZOOM_WEBHOOK_SECRET")
IDENTITIES = ("ZOOM_ACCOUNT_ID", "ZOOM_OPERATOR_ID")


def identifier(value):
    return isinstance(value, str) and re.fullmatch(r"[A-Za-z0-9_-]{1,128}", value)


def settings():
    data = json.loads((CONFIG / "settings.json").read_text())
    if not all(identifier(data[key]) for key in ("owner", "host", "chat_workspace")):
        raise ValueError("Check owner, host and chat_workspace")
    if type(data["port"]) is not int or not 1024 <= data["port"] <= 65535:
        raise ValueError("Choose a loopback port from 1024 to 65535")
    routes = data["routes"]
    if not isinstance(routes, list) or not routes:
        raise ValueError("Configure at least one automation")
    names, ids = set(), set()
    for route in routes:
        name, key = route["name"], route["id"]
        if not isinstance(name, str) or not name.strip() or name != name.strip() or not name.isprintable():
            raise ValueError("Expected a short display name")
        if key != str(UUID(key)) or key in ids or name.casefold() in names:
            raise ValueError("Use unique names and canonical automation UUIDs")
        if not identifier(route["host"]) or (route["workspace"] is not None and not identifier(route["workspace"])):
            raise ValueError("Check the target host and workspace")
        if type(route["continued"]) is not bool:
            raise ValueError("continued must be a boolean")
        try:
            ZoneInfo(route["timezone"])
        except ZoneInfoNotFoundError:
            raise ValueError("Unknown time zone") from None
        names.add(name.casefold())
        ids.add(key)
    return data


def pairing():
    path = CONFIG / "pairing.json"
    if not path.exists():
        return None
    if stat.S_IMODE(path.stat().st_mode) & 0o077 or path.is_symlink():
        raise ValueError("pairing.json must be a private file (mode 0600)")
    data = json.loads(path.read_text())
    if not all(isinstance(data[key], str) and data[key].strip() for key in CREDENTIALS):
        raise ValueError("Missing Zoom credentials")
    if not all(identifier(data[key]) for key in IDENTITIES):
        raise ValueError("Invalid Zoom identity")
    channels = data["channels"]
    if (not isinstance(channels, dict) or not all(identifier(ch) for ch in channels.values())
            or len(set(channels.values())) != len(channels)):
        raise ValueError("Invalid or duplicate Zoom channel")
    return data


def save_pairing(data):
    CONFIG.mkdir(parents=True, exist_ok=True, mode=0o700)
    with tempfile.NamedTemporaryFile(dir=CONFIG, mode="w", delete=False) as out:
        path = Path(out.name)
        try:
            json.dump(data, out)
            out.flush()
            os.fsync(out.fileno())
            path.replace(CONFIG / "pairing.json")
        finally:
            path.unlink(missing_ok=True)
