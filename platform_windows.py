"""Windows side: global shortcuts, selection (via Ctrl+Insert), clipboard, dialogs, popups. Standard library only."""
import ctypes
import msvcrt
import os
import subprocess
import sys
import time
from ctypes import wintypes

from common import CONFIG_DIR, read_file

SCRIPT = os.path.join(os.path.dirname(os.path.abspath(__file__)), "rephrase.py")
HOTKEYS_FILE = os.path.join(CONFIG_DIR, "hotkeys")
LISTENER_FILE = os.path.join(CONFIG_DIR, "listener")
MUTEX_NAME = "Local\\RephraseListener"
DEFAULT_HOTKEYS = {"fix": "ctrl+alt+r", "tone": "ctrl+alt+m"}

CF_UNICODETEXT, GMEM_MOVEABLE, WM_HOTKEY, WM_QUIT = 13, 0x0002, 0x0312, 0x0012
KEYUP, EXTENDED = 0x0002, 0x0001
VK_CONTROL, VK_INSERT = 0x11, 0x2D
MODIFIER_VKS = (0x10, 0x11, 0x12, 0x5B, 0x5C)  # Shift, Ctrl, Alt, both Win keys
MODS = {"alt": 0x1, "ctrl": 0x2, "shift": 0x4, "win": 0x8}
MOD_NOREPEAT = 0x4000

user32 = ctypes.WinDLL("user32", use_last_error=True)
kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)


def _declare(dll, name, restype, *argtypes):
    fn = getattr(dll, name)
    fn.restype, fn.argtypes = restype, argtypes  # without these, 64-bit handles get truncated


_declare(user32, "OpenClipboard", wintypes.BOOL, wintypes.HWND)
_declare(user32, "CloseClipboard", wintypes.BOOL)
_declare(user32, "EmptyClipboard", wintypes.BOOL)
_declare(user32, "GetClipboardData", wintypes.HANDLE, wintypes.UINT)
_declare(user32, "SetClipboardData", wintypes.HANDLE, wintypes.UINT, wintypes.HANDLE)
_declare(user32, "GetClipboardSequenceNumber", wintypes.DWORD)
_declare(user32, "GetAsyncKeyState", ctypes.c_short, ctypes.c_int)
_declare(user32, "keybd_event", None, ctypes.c_ubyte, ctypes.c_ubyte, wintypes.DWORD, ctypes.c_size_t)
_declare(user32, "RegisterHotKey", wintypes.BOOL, wintypes.HWND, ctypes.c_int, wintypes.UINT, wintypes.UINT)
_declare(user32, "GetMessageW", wintypes.BOOL, ctypes.POINTER(wintypes.MSG), wintypes.HWND, wintypes.UINT, wintypes.UINT)
_declare(user32, "PostThreadMessageW", wintypes.BOOL, wintypes.DWORD, wintypes.UINT, wintypes.WPARAM, wintypes.LPARAM)
_declare(user32, "AllowSetForegroundWindow", wintypes.BOOL, wintypes.DWORD)
_declare(user32, "SetForegroundWindow", wintypes.BOOL, wintypes.HWND)
_declare(user32, "GetParent", wintypes.HWND, wintypes.HWND)
_declare(user32, "GetWindowLongW", wintypes.LONG, wintypes.HWND, ctypes.c_int)
_declare(user32, "SetWindowLongW", wintypes.LONG, wintypes.HWND, ctypes.c_int, wintypes.LONG)
_declare(user32, "ShowWindow", wintypes.BOOL, wintypes.HWND, ctypes.c_int)
_declare(kernel32, "GlobalAlloc", wintypes.HGLOBAL, wintypes.UINT, ctypes.c_size_t)
_declare(kernel32, "GlobalLock", wintypes.LPVOID, wintypes.HGLOBAL)
_declare(kernel32, "GlobalUnlock", wintypes.BOOL, wintypes.HGLOBAL)
_declare(kernel32, "GlobalFree", wintypes.HGLOBAL, wintypes.HGLOBAL)
_declare(kernel32, "CreateMutexW", wintypes.HANDLE, wintypes.LPVOID, wintypes.BOOL, wintypes.LPCWSTR)
_declare(kernel32, "OpenMutexW", wintypes.HANDLE, wintypes.DWORD, wintypes.BOOL, wintypes.LPCWSTR)
_declare(kernel32, "CloseHandle", wintypes.BOOL, wintypes.HANDLE)
_declare(kernel32, "GetCurrentThreadId", wintypes.DWORD)


class SelectionError(Exception):
    """A highlight exists but must not be used."""


# ---------------------------------------------------------------- clipboard

def _open_clipboard():
    for _ in range(50):  # another program may hold it for a moment
        if user32.OpenClipboard(None):
            return
        time.sleep(0.02)
    raise OSError("the clipboard is busy")


def read_clipboard():
    """Clipboard text, or None if it holds no text."""
    _open_clipboard()
    try:
        handle = user32.GetClipboardData(CF_UNICODETEXT)
        if not handle:
            return None
        pointer = kernel32.GlobalLock(handle)
        if not pointer:
            return None
        try:
            return ctypes.wstring_at(pointer)
        finally:
            kernel32.GlobalUnlock(handle)
    finally:
        user32.CloseClipboard()


def set_clipboard(text):
    data = text.replace("\r\n", "\n").replace("\n", "\r\n").encode("utf-16-le") + b"\0\0"
    handle = kernel32.GlobalAlloc(GMEM_MOVEABLE, len(data))
    if not handle:
        raise OSError("out of memory")
    ctypes.memmove(kernel32.GlobalLock(handle), data, len(data))
    kernel32.GlobalUnlock(handle)
    try:
        _open_clipboard()
        try:
            user32.EmptyClipboard()
            if not user32.SetClipboardData(CF_UNICODETEXT, handle):
                raise ctypes.WinError(ctypes.get_last_error())
            handle = None  # Windows owns it now
        finally:
            user32.CloseClipboard()
    finally:
        if handle:
            kernel32.GlobalFree(handle)


def clipboard_fingerprint():
    return user32.GetClipboardSequenceNumber()


def capture_selection():
    """(text, restore). Press Ctrl+Insert for the user and read what the focused app copied.

    Ctrl+Insert rather than Ctrl+C: it also copies in terminals, and never interrupts a running command.
    """
    original = read_clipboard()
    end = time.monotonic() + 1.5
    while time.monotonic() < end and any(user32.GetAsyncKeyState(k) & 0x8000 for k in MODIFIER_VKS):
        time.sleep(0.02)  # the shortcut's own Ctrl+Alt are still held
    before = user32.GetClipboardSequenceNumber()
    for vk, flags in ((VK_CONTROL, 0), (VK_INSERT, EXTENDED), (VK_INSERT, EXTENDED | KEYUP), (VK_CONTROL, KEYUP)):
        user32.keybd_event(vk, 0, flags, 0)

    def restore():
        if original is not None and user32.GetClipboardSequenceNumber() == copied_at:
            set_clipboard(original)

    end = time.monotonic() + 1.0
    while time.monotonic() < end:
        if user32.GetClipboardSequenceNumber() != before:
            time.sleep(0.05)  # let the app finish writing all formats
            copied_at = user32.GetClipboardSequenceNumber()
            return (read_clipboard() or "").replace("\r\n", "\n"), restore
        time.sleep(0.02)
    return "", lambda: None


def try_lock(path):
    handle = open(path, "w")
    try:
        msvcrt.locking(handle.fileno(), msvcrt.LK_NBLCK, 1)
    except OSError:
        handle.close()
        return None
    return handle


# ---------------------------------------------------------------- popups and dialogs

def notify(title, body="", ms=4000, transient=False):
    """A small popup from its own process, so it stays up after we exit."""
    subprocess.Popen([sys.executable, SCRIPT, "_toast", title, " ".join(body.split()), str(ms)])


def show_toast(title, body, ms):
    import tkinter as tk
    root = tk.Tk()
    root.withdraw()
    root.overrideredirect(True)
    root.attributes("-topmost", True)
    frame = tk.Frame(root, bg="#222", padx=14, pady=10)
    frame.pack()
    tk.Label(frame, text=title, bg="#222", fg="white", font=("Segoe UI", 10, "bold")).pack(anchor="w")
    if body:
        tk.Label(frame, text=body, bg="#222", fg="#ccc", wraplength=300, justify="left").pack(anchor="w")
    root.update_idletasks()
    x = root.winfo_screenwidth() - root.winfo_reqwidth() - 20
    y = root.winfo_screenheight() - root.winfo_reqheight() - 70
    root.geometry(f"+{x}+{y}")
    hwnd = user32.GetParent(root.winfo_id()) or root.winfo_id()
    # WS_EX_NOACTIVATE | WS_EX_TOOLWINDOW: never take the keyboard away from what you're typing in
    user32.SetWindowLongW(hwnd, -20, user32.GetWindowLongW(hwnd, -20) | 0x08000000 | 0x80)
    user32.ShowWindow(hwnd, 4)  # SW_SHOWNOACTIVATE
    root.after(ms, root.destroy)
    root.mainloop()
    return 0


def _focus(root):
    root.update()
    user32.SetForegroundWindow(user32.GetParent(root.winfo_id()))
    root.focus_force()


def pick_tone(rows):
    """rows: [(name, label)]. The chosen name, or None if cancelled."""
    import tkinter as tk
    root = tk.Tk()
    root.title("Rephrase tone")
    root.attributes("-topmost", True)
    tk.Label(root, text="Pick a tone (arrows, Enter; Esc to cancel)").pack(padx=10, pady=(10, 4), anchor="w")
    box = tk.Listbox(root, width=100, height=min(len(rows), 15), activestyle="none")
    for name, label in rows:
        box.insert("end", f"{name}  —  {label}")
    box.pack(padx=10, pady=(0, 10))
    box.selection_set(0)
    box.activate(0)
    chosen = []

    def accept(_event=None):
        if box.curselection():
            chosen.append(rows[box.curselection()[0]][0])
            root.destroy()

    def move(step):
        current = box.curselection()[0] if box.curselection() else 0
        new = max(0, min(len(rows) - 1, current + step))
        box.selection_clear(0, "end")
        box.selection_set(new)
        box.activate(new)
        box.see(new)
        return "break"

    root.bind("<Return>", accept)
    root.bind("<Double-Button-1>", accept)
    root.bind("<Escape>", lambda _e: root.destroy())
    box.bind("<Up>", lambda _e: move(-1))
    box.bind("<Down>", lambda _e: move(1))
    _focus(root)
    box.focus_set()
    root.mainloop()
    return chosen[0] if chosen else None


def ask_key(prompt):
    import tkinter as tk
    from tkinter import simpledialog
    root = tk.Tk()
    root.withdraw()
    root.attributes("-topmost", True)
    value = simpledialog.askstring("Rephrase: Gemini API key", prompt, show="*", parent=root)
    root.destroy()
    return (value or "").strip()


# ---------------------------------------------------------------- shortcuts

def parse_hotkey(spec):
    """'ctrl+alt+r' -> (modifier flags, virtual key code). Letters, digits and F1-F12."""
    *mods, key = [p.strip().lower() for p in spec.split("+")]
    if not mods or any(m not in MODS for m in mods):
        raise ValueError(f"bad shortcut: {spec}")
    if len(key) == 1 and key.isascii() and key.isalnum():
        vk = ord(key.upper())
    elif key.startswith("f") and key[1:].isdigit() and 1 <= int(key[1:]) <= 12:
        vk = 0x6F + int(key[1:])
    else:
        raise ValueError(f"bad shortcut: {spec}")
    flags = 0
    for m in mods:
        flags |= MODS[m]
    return flags, vk


def load_hotkeys():
    keys = dict(DEFAULT_HOTKEYS)
    for line in read_file(HOTKEYS_FILE).splitlines():
        name, sep, spec = line.partition("=")
        if sep and name.strip() in keys:
            keys[name.strip()] = spec.strip()
    return keys


def listener_running():
    handle = kernel32.OpenMutexW(0x00100000, False, MUTEX_NAME)  # SYNCHRONIZE
    if handle:
        kernel32.CloseHandle(handle)
    return bool(handle)


def stop_listener():
    if listener_running():
        thread_id = read_file(LISTENER_FILE)
        if thread_id.isdigit():
            user32.PostThreadMessageW(int(thread_id), WM_QUIT, 0, 0)
        for _ in range(50):
            if not listener_running():
                return
            time.sleep(0.1)


def listen():
    mutex = kernel32.CreateMutexW(None, False, MUTEX_NAME)
    if not mutex or ctypes.get_last_error() == 183:  # ERROR_ALREADY_EXISTS
        return 0
    os.makedirs(CONFIG_DIR, exist_ok=True)
    modes, problems = {}, []
    for number, (mode, spec) in enumerate(load_hotkeys().items(), 1):
        try:
            flags, vk = parse_hotkey(spec)
        except ValueError as e:
            problems.append(str(e))
            continue
        if user32.RegisterHotKey(None, number, flags | MOD_NOREPEAT, vk):
            modes[number] = mode
        else:
            problems.append(f"{spec} is used by another program")
    if problems:
        notify("Rephrase shortcut problem", "; ".join(problems) + f". Edit {HOTKEYS_FILE}", ms=10000)
    if not modes:
        return 1
    with open(LISTENER_FILE, "w", encoding="utf-8") as f:
        f.write(str(kernel32.GetCurrentThreadId()))
    message = wintypes.MSG()
    while user32.GetMessageW(ctypes.byref(message), None, 0, 0) > 0:
        if message.message == WM_HOTKEY and message.wParam in modes:
            child = subprocess.Popen([sys.executable, SCRIPT, modes[message.wParam]])
            user32.AllowSetForegroundWindow(child.pid)  # so its dialog can come to the front
    return 0
