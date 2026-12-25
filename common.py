"""Settings and small checks shared by alerts.py and describe.py. Python standard library only."""
import ipaddress
import json
import os
import re
import urllib.parse


def fail(message):
    raise SystemExit("settings: " + message)


def text(name, default=""):
    return os.environ.get(name, default).strip()


def switch(name, default="0"):
    value = text(name, default)
    if value not in ("0", "1"):
        fail(f"{name} must be 0 or 1")
    return value == "1"


def number(name, default, low, high, kind=int):
    try:
        value = kind(text(name, str(default)))
    except ValueError:
        fail(f"{name} must be a number")
    if not low <= value <= high:
        fail(f"{name} must be between {low} and {high}")
    return value


def names(name, default=""):
    return {part.strip() for part in text(name, default).split(",") if part.strip()}


def pairs(name):
    """'driveway:one,porch:two' as a dict."""
    result = {}
    for part in names(name):
        key, colon, value = part.partition(":")
        if not (colon and key.strip() and value.strip()):
            fail(f"{name} must look like camera:value,camera:value")
        result[key.strip()] = value.strip()
    return result


def secret(name):
    """A secret from the variable NAME, or from the file named by NAME_FILE. Never printed."""
    value, path = text(name), text(name + "_FILE")
    if value and path:
        fail(f"set either {name} or {name}_FILE, not both")
    if path:
        try:
            with open(path, encoding="utf-8") as f:
                value = f.read().strip()
        except (OSError, UnicodeDecodeError) as e:
            fail(f"{name}_FILE can't be read ({type(e).__name__})")
        if not value:
            fail(f"{name}_FILE is empty")
    if value and not re.fullmatch(r"[\x21-\x7e]+", value):
        fail(f"{name} may only hold plain characters without spaces")
    return value


def address(name, default=""):
    """A checked http(s) address without a trailing slash; '' when it is not set."""
    value = text(name, default).rstrip("/")
    if not value:
        return ""
    try:
        parsed = urllib.parse.urlsplit(value)
        parsed.port  # raises when it is not a number
    except ValueError:
        fail(f"{name} is not a proper address")
    if parsed.scheme not in ("http", "https") or not parsed.hostname:
        fail(f"{name} must start with http:// or https://")
    if parsed.username is not None or parsed.query or parsed.fragment:
        fail(f"{name} can't hold a user name, password, ? or #")
    return value


def is_loopback(host):
    if host == "localhost":
        return True
    try:
        return ipaddress.ip_address(host).is_loopback
    except ValueError:
        return False


def json_object(name):
    try:
        value = json.loads(text(name) or "{}")
    except ValueError:
        value = None
    if not isinstance(value, dict):
        fail(f"{name} must be a JSON object")
    return value


def read_control(d):
    """Checks a whole answer of the pause/mute/privacy feed before any of it is used. Raises when it is not a proper one."""
    until, muted, privacy = d.get("paused_until"), d.get("muted"), d.get("privacy")
    if isinstance(until, bool) or not isinstance(until, (int, float, type(None))):
        raise ValueError("paused_until")
    if not all(isinstance(v, list) and all(isinstance(c, str) for c in v) for v in (muted, privacy)):
        raise ValueError("camera list")
    return until or 0, set(muted), set(privacy)
