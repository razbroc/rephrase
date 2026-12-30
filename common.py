"""Paths and small file helpers shared by every module."""
import os

if os.name == "nt":
    CONFIG_DIR = os.path.join(os.environ.get("APPDATA") or os.path.expanduser("~"), "rephrase")
else:
    CONFIG_DIR = os.path.expanduser("~/.config/rephrase")
KEY_FILE = os.path.join(CONFIG_DIR, "api_key")


def read_file(path):
    try:
        with open(path, encoding="utf-8-sig") as f:  # -sig: Notepad may add a BOM
            return f.read().strip()
    except FileNotFoundError:
        return ""


def save_private(path, value):
    """Owner-only file. On Windows the protection comes from the per-user %APPDATA% folder."""
    os.makedirs(os.path.dirname(path), mode=0o700, exist_ok=True)
    fd = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
    if hasattr(os, "fchmod"):
        os.fchmod(fd, 0o600)  # O_CREAT's mode is ignored for an existing file
    with os.fdopen(fd, "w", encoding="utf-8") as f:
        f.write(value + "\n")
