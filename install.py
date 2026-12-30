#!/usr/bin/env python3
"""Install, update or remove Rephrase.  python3 install.py [--uninstall] [--no-key]"""
import argparse
import ast
import os
import shlex
import shutil
import subprocess
import sys

HERE = os.path.dirname(os.path.abspath(__file__))
FILES = ["rephrase.py", "common.py", "platform_linux.py", "platform_windows.py"]
SCHEMA = "org.gnome.settings-daemon.plugins.media-keys"
BASE = "/org/gnome/settings-daemon/plugins/media-keys/custom-keybindings"
SHORTCUTS = [("rephrase selection", "fix", "REPHRASE_KEY_FIX", "<Primary><Alt>r"),
             ("rephrase tone", "tone", "REPHRASE_KEY_TONE", "<Primary><Alt>m")]
RUN_KEY = r"Software\Microsoft\Windows\CurrentVersion\Run"


def app_dir():
    if sys.platform == "win32":
        return os.path.join(os.environ["LOCALAPPDATA"], "Rephrase")
    return os.path.expanduser("~/.local/share/rephrase")


def copy_files():
    os.makedirs(app_dir(), exist_ok=True)
    for name in FILES:
        shutil.copyfile(os.path.join(HERE, name), os.path.join(app_dir(), name))
    print(f"Installed to {app_dir()}")


# ---------------------------------------------------------------- Linux

def missing_packages():
    """[(command, apt, dnf, pacman)] for tools that aren't installed."""
    wayland = bool(os.environ.get("WAYLAND_DISPLAY"))
    needed = [("notify-send", "libnotify-bin", "libnotify", "libnotify"),
              ("zenity", "zenity", "zenity", "zenity"),
              ("wl-paste", "wl-clipboard", "wl-clipboard", "wl-clipboard") if wayland
              else ("xclip", "xclip", "xclip", "xclip")]
    return [n for n in needed if not shutil.which(n[0])]


def check_dependencies():
    missing = missing_packages()
    if not missing:
        return
    for column, (tool, command) in enumerate([("apt-get", "sudo apt-get install -y"), ("dnf", "sudo dnf install -y"),
                                              ("pacman", "sudo pacman -S --needed")], 1):
        if shutil.which(tool):
            full = command.split() + [m[column] for m in missing]
            print("Missing packages. Command to install them:\n  " + " ".join(full))
            if sys.stdin.isatty() and input("Run it now? [Y/n] ").strip().lower() in ("", "y", "yes"):
                subprocess.run(full, check=False)
            break
    if missing_packages():
        sys.exit("Still missing: " + ", ".join(m[0] for m in missing_packages()) + ". Install them and run again.")


def gsettings(*args):
    return subprocess.run(["gsettings", *args], capture_output=True, text=True, check=True).stdout.strip()


def has_gnome():
    return bool(shutil.which("gsettings")) and SCHEMA in gsettings("list-schemas").split()


def custom_paths():
    raw = gsettings("get", SCHEMA, "custom-keybindings")
    return ast.literal_eval(raw[raw.index("["):])  # an empty list prints as "@as []"


def entry(path, key):
    return ast.literal_eval(gsettings("get", f"{SCHEMA}.custom-keybinding:{path}", key))


def normalize(accel):
    """'<Ctrl><Alt>R' and '<Alt><Primary>r' are the same shortcut."""
    parts = accel.lower().replace(">", ">\0").split("\0")
    aliases = {"<control>": "<primary>", "<ctrl>": "<primary>"}
    mods = sorted(aliases.get(p, p) for p in parts[:-1])
    return "".join(mods) + parts[-1]


def bind_gnome(command):
    paths = custom_paths()
    for name, mode, variable, default in SHORTCUTS:
        binding = os.environ.get(variable, default)
        path = next((p for p in paths if entry(p, "name") == name), None)
        other = next((p for p in paths if p != path and normalize(entry(p, "binding")) == normalize(binding)), None)
        if other:
            print(f"! {binding} is already used by '{entry(other, 'name')}'. Choose another: "
                  f"{variable}='<Super>{mode[0]}' ./install.sh")
            continue
        if path is None:
            number = 0
            while f"{BASE}/custom{number}/" in paths:
                number += 1
            path = f"{BASE}/custom{number}/"
            paths.append(path)
        target = f"{SCHEMA}.custom-keybinding:{path}"
        gsettings("set", target, "name", name)
        gsettings("set", target, "command", f"{command} {mode}")
        gsettings("set", target, "binding", binding)
        gsettings("set", SCHEMA, "custom-keybindings", str(paths))
        print(f"Shortcut {binding} -> {mode}")


def install_linux():
    check_dependencies()
    copy_files()
    command = f"{shlex.quote(sys.executable)} {shlex.quote(os.path.join(app_dir(), 'rephrase.py'))}"
    if has_gnome():
        bind_gnome(command)
    else:
        print("Not GNOME: add these two custom shortcuts in your desktop's keyboard settings:")
        for _name, mode, _variable, default in SHORTCUTS:
            print(f"  {default}  ->  {command} {mode}")


def uninstall_linux():
    if has_gnome():
        ours = {name for name, *_ in SHORTCUTS}
        paths = custom_paths()
        gone = [p for p in paths if entry(p, "name") in ours and app_dir() in entry(p, "command")]
        if gone:
            gsettings("set", SCHEMA, "custom-keybindings", str([p for p in paths if p not in gone]))
            for p in gone:
                subprocess.run(["gsettings", "reset-recursively", f"{SCHEMA}.custom-keybinding:{p}"], check=False)


# ---------------------------------------------------------------- Windows

def pythonw():
    candidate = os.path.join(os.path.dirname(sys.executable), "pythonw.exe")
    return candidate if os.path.exists(candidate) else sys.executable


def stop_windows_listener():
    sys.path.insert(0, HERE)
    import platform_windows
    platform_windows.stop_listener()


def install_windows():
    import winreg
    try:
        import tkinter  # noqa: F401  (availability check)
    except ImportError:
        sys.exit("This Python has no tkinter. Reinstall Python from python.org with 'tcl/tk' checked.")
    stop_windows_listener()
    copy_files()
    command = [pythonw(), os.path.join(app_dir(), "rephrase.py"), "listen"]
    with winreg.CreateKey(winreg.HKEY_CURRENT_USER, RUN_KEY) as key:
        winreg.SetValueEx(key, "Rephrase", 0, winreg.REG_SZ, subprocess.list2cmdline(command))
    subprocess.Popen(command, creationflags=0x00000008 | 0x00000200)  # detached, own process group
    print("Shortcuts Ctrl+Alt+R (improve) and Ctrl+Alt+M (tone) are active and start with Windows.")


def uninstall_windows():
    import winreg
    stop_windows_listener()
    try:
        with winreg.OpenKey(winreg.HKEY_CURRENT_USER, RUN_KEY, 0, winreg.KEY_SET_VALUE) as key:
            winreg.DeleteValue(key, "Rephrase")
    except FileNotFoundError:
        pass


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--uninstall", action="store_true")
    parser.add_argument("--no-key", action="store_true", help="don't ask for the API key")
    args = parser.parse_args()
    if sys.version_info < (3, 9):
        sys.exit("Python 3.9 or newer is required.")
    windows = sys.platform == "win32"
    if not windows and not sys.platform.startswith("linux"):
        sys.exit("Only Windows and Linux are supported.")

    if args.uninstall:
        (uninstall_windows if windows else uninstall_linux)()
        shutil.rmtree(app_dir(), ignore_errors=True)
        print("Removed. Your settings and API key are kept; delete the 'rephrase' config folder to erase them.")
        return

    (install_windows if windows else install_linux)()
    sys.path.insert(0, HERE)
    from common import KEY_FILE, read_file
    if read_file(KEY_FILE):
        print(f"API key already saved in {KEY_FILE} (change it with "
              "'rephrase.py set-key').")
    elif not args.no_key and sys.stdin.isatty():
        subprocess.run([sys.executable, os.path.join(app_dir(), "rephrase.py"), "set-key"])
    print("Done. Highlight text, press a shortcut, then paste.")


if __name__ == "__main__":
    main()
