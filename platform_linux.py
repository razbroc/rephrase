"""Linux (X11 / Wayland) side: selection, clipboard, dialogs, notifications."""
import ctypes
import fcntl
import hashlib
import os
import subprocess
import time

from common import CONFIG_DIR, read_file, save_private

HELPER_FILE = os.path.join(CONFIG_DIR, "last_helper_window")
# Processes that hold a selection on behalf of an app that doesn't own one itself (e.g. Claude Code in Warp).
SELECTION_HELPERS = {"xclip", "xsel"}
HELPER_MAX_AGE_S = 60  # a helper-held selection older than this is a leftover, not what you just highlighted
# Apps where Ctrl+C always means "copy", so we can press it for the user (needed for keyboard selections,
# which e.g. Firefox doesn't publish as the mouse selection). Everywhere else (terminals, VS Code, JetBrains,
# whose terminal panels would get SIGINT) we only read the mouse selection. Substrings of WM_CLASS.
COPY_APPS = ("firefox", "google-chrome", "chromium", "slack")
# CopyQ doesn't store clipboard content offered with this type, so our placeholder stays out of its history.
CLIP_PLACEHOLDER_TYPE = "application/x-copyq-hidden"
MODIFIER_KEYSYMS = (0xFFE1, 0xFFE2, 0xFFE3, 0xFFE4, 0xFFE9, 0xFFEA, 0xFFEB, 0xFFEC, 0xFE03)  # Shift/Ctrl/Alt/Super/AltGr


class _ClientIdSpec(ctypes.Structure):
    _fields_ = [("client", ctypes.c_ulong), ("mask", ctypes.c_uint)]


class _ClientIdValue(ctypes.Structure):
    _fields_ = [("spec", _ClientIdSpec), ("length", ctypes.c_long), ("value", ctypes.c_void_p)]


_XERR = ctypes.CFUNCTYPE(ctypes.c_int, ctypes.c_void_p, ctypes.c_void_p)


class X11:
    """Minimal libX11/libXRes access via ctypes. Raises OSError if X isn't usable."""

    def __init__(self):
        x = ctypes.cdll.LoadLibrary("libX11.so.6")
        self.x = x
        x.XSetErrorHandler.argtypes = [_XERR]
        x.XSetErrorHandler.restype = ctypes.c_void_p
        self._handler = _XERR(lambda d, e: 0)  # Xlib's default handler exit()s the process on BadWindow
        x.XSetErrorHandler(self._handler)
        x.XOpenDisplay.argtypes = [ctypes.c_char_p]
        x.XOpenDisplay.restype = ctypes.c_void_p
        x.XInternAtom.argtypes = [ctypes.c_void_p, ctypes.c_char_p, ctypes.c_int]
        x.XInternAtom.restype = ctypes.c_ulong
        x.XGetSelectionOwner.argtypes = [ctypes.c_void_p, ctypes.c_ulong]
        x.XGetSelectionOwner.restype = ctypes.c_ulong
        x.XDefaultRootWindow.argtypes = [ctypes.c_void_p]
        x.XDefaultRootWindow.restype = ctypes.c_ulong
        x.XGetWindowProperty.argtypes = [
            ctypes.c_void_p, ctypes.c_ulong, ctypes.c_ulong, ctypes.c_long, ctypes.c_long, ctypes.c_int,
            ctypes.c_ulong, ctypes.POINTER(ctypes.c_ulong), ctypes.POINTER(ctypes.c_int),
            ctypes.POINTER(ctypes.c_ulong), ctypes.POINTER(ctypes.c_ulong), ctypes.POINTER(ctypes.c_void_p)]
        x.XFree.argtypes = [ctypes.c_void_p]
        x.XCloseDisplay.argtypes = [ctypes.c_void_p]
        self.d = x.XOpenDisplay(None)
        if not self.d:
            raise OSError("cannot open X display")
        try:
            r = ctypes.cdll.LoadLibrary("libXRes.so.1")
            r.XResQueryExtension.argtypes = [ctypes.c_void_p, ctypes.POINTER(ctypes.c_int), ctypes.POINTER(ctypes.c_int)]
            r.XResQueryClientIds.argtypes = [
                ctypes.c_void_p, ctypes.c_long, ctypes.POINTER(_ClientIdSpec),
                ctypes.POINTER(ctypes.c_long), ctypes.POINTER(ctypes.POINTER(_ClientIdValue))]
            r.XResGetClientPid.argtypes = [ctypes.POINTER(_ClientIdValue)]
            r.XResGetClientPid.restype = ctypes.c_int
            r.XResClientIdsDestroy.argtypes = [ctypes.c_long, ctypes.POINTER(_ClientIdValue)]
            a, b = ctypes.c_int(), ctypes.c_int()
            self.xres = r if r.XResQueryExtension(self.d, ctypes.byref(a), ctypes.byref(b)) else None
        except OSError:
            self.xres = None

        try:
            t = ctypes.cdll.LoadLibrary("libXtst.so.6")
            t.XTestFakeKeyEvent.argtypes = [ctypes.c_void_p, ctypes.c_uint, ctypes.c_int, ctypes.c_ulong]
            t.XTestQueryExtension.argtypes = [ctypes.c_void_p] + [ctypes.POINTER(ctypes.c_int)] * 4
            ints = [ctypes.c_int() for _ in range(4)]
            self.xtst = t if t.XTestQueryExtension(self.d, *[ctypes.byref(i) for i in ints]) else None
        except OSError:
            self.xtst = None
        x.XKeysymToKeycode.argtypes = [ctypes.c_void_p, ctypes.c_ulong]
        x.XKeysymToKeycode.restype = ctypes.c_ubyte
        x.XQueryKeymap.argtypes = [ctypes.c_void_p, ctypes.c_char_p]
        x.XFlush.argtypes = [ctypes.c_void_p]
        x.XSync.argtypes = [ctypes.c_void_p, ctypes.c_int]

    def close(self):
        self.x.XCloseDisplay(self.d)

    def wm_class(self, win):
        typ, fmt, n, after, data = ctypes.c_ulong(), ctypes.c_int(), ctypes.c_ulong(), ctypes.c_ulong(), ctypes.c_void_p()
        ok = self.x.XGetWindowProperty(self.d, win, self.atom("WM_CLASS"), 0, 256, 0, 0, ctypes.byref(typ),
                                       ctypes.byref(fmt), ctypes.byref(n), ctypes.byref(after), ctypes.byref(data))
        try:
            if ok != 0 or not data.value or fmt.value != 8:
                return ""
            return ctypes.string_at(data, n.value).replace(b"\0", b" ").decode(errors="replace").strip().lower()
        finally:
            if data.value:
                self.x.XFree(data)

    def wait_for_modifiers_released(self, timeout=1.5):
        """The shortcut fires while Ctrl+Alt are still held; a synthesized Ctrl+C would arrive as Ctrl+Alt+C."""
        codes = {self.x.XKeysymToKeycode(self.d, k) for k in MODIFIER_KEYSYMS} - {0}
        keys = ctypes.create_string_buffer(32)
        end = time.monotonic() + timeout
        while time.monotonic() < end:
            self.x.XQueryKeymap(self.d, keys)
            if not any(keys.raw[c // 8] & (1 << (c % 8)) for c in codes):
                return True
            time.sleep(0.02)
        return False

    def send_ctrl_c(self):
        ctrl, c = self.x.XKeysymToKeycode(self.d, 0xFFE3), self.x.XKeysymToKeycode(self.d, ord("c"))
        for code, down in ((ctrl, 1), (c, 1), (c, 0), (ctrl, 0)):
            self.xtst.XTestFakeKeyEvent(self.d, code, down, 0)
        self.x.XSync(self.d, 0)

    def atom(self, name):
        return self.x.XInternAtom(self.d, name.encode(), 0)

    def primary_owner(self):
        return self.x.XGetSelectionOwner(self.d, self.atom("PRIMARY"))

    def _cardinal(self, win, prop):
        typ, fmt, n, after, data = ctypes.c_ulong(), ctypes.c_int(), ctypes.c_ulong(), ctypes.c_ulong(), ctypes.c_void_p()
        ok = self.x.XGetWindowProperty(self.d, win, self.atom(prop), 0, 1, 0, 0, ctypes.byref(typ), ctypes.byref(fmt),
                                       ctypes.byref(n), ctypes.byref(after), ctypes.byref(data))
        try:
            if ok != 0 or not data.value or n.value < 1 or fmt.value != 32:
                return 0
            return ctypes.cast(data, ctypes.POINTER(ctypes.c_ulong))[0]
        finally:
            if data.value:
                self.x.XFree(data)

    def active_window(self):
        return self._cardinal(self.x.XDefaultRootWindow(self.d), "_NET_ACTIVE_WINDOW")

    def pid_of(self, win):
        """PID of the X client that created `win` (XRes is authoritative; _NET_WM_PID as a fallback)."""
        if not win:
            return 0
        if self.xres:
            spec = _ClientIdSpec(win, 1 << 1)  # XRES_CLIENT_ID_PID_MASK
            n, vals = ctypes.c_long(), ctypes.POINTER(_ClientIdValue)()
            if self.xres.XResQueryClientIds(self.d, 1, ctypes.byref(spec), ctypes.byref(n), ctypes.byref(vals)) == 0:
                try:
                    for i in range(n.value):
                        pid = self.xres.XResGetClientPid(ctypes.byref(vals[i]))
                        if pid > 0:
                            return pid
                finally:
                    self.xres.XResClientIdsDestroy(n, vals)
        return self._cardinal(win, "_NET_WM_PID")


def process_name(pid):
    try:
        with open(f"/proc/{pid}/comm") as f:
            return f.read().strip()
    except OSError:
        return ""


def newest_helper_age(owner_pid):
    """Age in seconds of the helper process now serving PRIMARY, or None if it can't be found.

    The X client pid is xclip's parent, which exits after forking; the child usually has the next pid.
    Otherwise take the newest live primary-writing helper (each new one takes PRIMARY from the previous).
    """
    def info(pid):
        try:
            with open(f"/proc/{pid}/cmdline", "rb") as f:
                args = f.read().split(b"\0")
            with open(f"/proc/{pid}/stat") as f:
                start_ticks = int(f.read().rsplit(")", 1)[1].split()[19])
        except (OSError, ValueError, IndexError):
            return None
        name = os.path.basename(args[0].decode(errors="replace"))
        argv = [a.decode(errors="replace") for a in args[1:] if a]
        writes_primary = name in SELECTION_HELPERS and "-o" not in argv and "--output" not in argv and \
            "clipboard" not in argv and "-b" not in argv and "secondary" not in argv
        return start_ticks if writes_primary else None

    with open("/proc/uptime") as f:
        uptime = float(f.read().split()[0])
    hz = os.sysconf("SC_CLK_TCK")
    child = info(owner_pid + 1) if owner_pid else None
    if child is not None:
        return uptime - child / hz
    starts = [t for t in (info(int(d)) for d in os.listdir("/proc") if d.isdigit()) if t is not None]
    return uptime - max(starts) / hz if starts else None


def selection_is_fresh():
    """None if fresh, else a short reason. Is the highlighted text from the window you're in now, i.e. not something left over from another app?

    X11 keeps PRIMARY until another app claims it, so pressing the shortcut after highlighting in an app that
    doesn't publish selections would silently send the previous app's text. Rules:
      - owned by the focused window's process -> fresh
      - owned by a helper (xclip/xsel, e.g. Claude Code in Warp) started in the last minute that wasn't
        the owner on the previous press -> fresh
      - otherwise (another app, or the same helper as last time) -> stale
    Only the helper's window id + pid are remembered between presses, never the text.
    If X can't be queried (Wayland, missing libs) we can't tell, so we allow it.
    """
    if os.environ.get("WAYLAND_DISPLAY"):
        return None
    try:
        x = X11()
    except OSError:
        return None
    try:
        owner = x.primary_owner()
        if not owner:
            return None  # nothing owns PRIMARY; get_selection() will report "Nothing selected"
        owner_pid, active_pid = x.pid_of(owner), x.pid_of(x.active_window())
    finally:
        x.close()
    if owner_pid and owner_pid == active_pid:
        return None
    active = process_name(active_pid) or "this window"
    # xclip/xsel fork into the background after connecting, so the X client's recorded pid is the
    # already-exited parent: an unknown or dead pid means a helper too.
    if not owner_pid or process_name(owner_pid) in SELECTION_HELPERS | {""}:
        # X recycles window ids across short-lived clients, so identify the helper by window + client pid
        ident = f"{owner}:{owner_pid}"
        last = read_file(HELPER_FILE)
        save_private(HELPER_FILE, ident)
        age = newest_helper_age(owner_pid)
        if ident == last:
            return "Already used on the previous press."
        if age is None or age > HELPER_MAX_AGE_S:
            return f"Your highlight in {active} wasn't picked up (old text found instead)."
        return None
    return f"Your highlight in {active} wasn't picked up ({process_name(owner_pid)} has it)."


def get_selection():
    cmds = [["wl-paste", "--primary", "--no-newline"]] if os.environ.get("WAYLAND_DISPLAY") else []
    cmds += [["xclip", "-o", "-selection", "primary"], ["xsel", "-p", "-o"]]
    for cmd in cmds:
        try:
            out = subprocess.run(cmd, capture_output=True, timeout=3)
        except (FileNotFoundError, subprocess.TimeoutExpired):
            continue
        if out.returncode == 0 and out.stdout.strip():
            return out.stdout.decode("utf-8", errors="replace")
    return ""


def read_clipboard(target=None):
    cmd = ["xclip", "-o", "-selection", "clipboard"] + (["-t", target] if target else [])
    try:
        out = subprocess.run(cmd, capture_output=True, timeout=2)
    except (FileNotFoundError, subprocess.TimeoutExpired):
        return None
    return out.stdout if out.returncode == 0 else None


def focused_copy_app_or_none():
    """(x11, is_copy_app) for the focused window, or (None, None) if we can't synthesize a copy here."""
    if os.environ.get("WAYLAND_DISPLAY"):
        return None, None
    try:
        x = X11()
    except OSError:
        return None, None
    if not x.xtst:
        x.close()
        return None, None
    cls = x.wm_class(x.active_window())
    return x, any(a in cls for a in COPY_APPS)


def copy_selection_with_keyboard(x):
    """Press Ctrl+C for the user and read what the focused app copied. Works for keyboard selections
    (Shift+arrows), which many apps (e.g. Firefox) don't publish as the mouse selection.

    Returns (text or None, restore) where restore() puts the user's previous clipboard text back.
    A placeholder (hidden from CopyQ) is put on the clipboard first, so "nothing selected" is detectable.
    """
    original = read_clipboard()
    copied = []

    def restore():
        if original is None:
            return
        current = read_clipboard()
        if current is not None and copied and current != copied[0]:
            return  # the user copied something else meanwhile; leave it
        subprocess.run(["xclip", "-selection", "clipboard", "-i"], input=original,
                       stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, timeout=5)

    subprocess.run(["xclip", "-selection", "clipboard", "-t", CLIP_PLACEHOLDER_TYPE, "-i"], input=b"1",
                   stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, timeout=5)
    x.wait_for_modifiers_released()
    x.send_ctrl_c()
    end = time.monotonic() + 1.0
    while time.monotonic() < end:
        targets = read_clipboard("TARGETS")
        if targets and CLIP_PLACEHOLDER_TYPE.encode() not in targets:
            data = read_clipboard()
            if data and data.strip():
                copied.append(data)
                return data.decode("utf-8", errors="replace"), restore
            break
        time.sleep(0.05)
    return None, (lambda: subprocess.run(["xclip", "-selection", "clipboard", "-i"], input=original,
                                         stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, timeout=5)
                  if original is not None else None)


def clipboard_fingerprint():
    """Hash of the current CLIPBOARD (in memory only), to notice if the user copied something while we waited."""
    cmd = ["wl-paste", "--no-newline"] if os.environ.get("WAYLAND_DISPLAY") else ["xclip", "-o", "-selection", "clipboard"]
    try:
        out = subprocess.run(cmd, capture_output=True, timeout=2).stdout
    except (FileNotFoundError, subprocess.TimeoutExpired):
        return None
    return hashlib.sha256(out).digest()


def set_clipboard(text):
    cmd = ["wl-copy"] if os.environ.get("WAYLAND_DISPLAY") else ["xclip", "-selection", "clipboard", "-i"]
    # xclip forks a child that keeps serving the clipboard; inheriting our pipes would block run().
    subprocess.run(cmd, input=text.encode("utf-8"), stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
                   check=True, timeout=5)


def notify(title, body="", ms=4000, transient=False):
    """Normal urgency (GNOME keeps critical ones until clicked). Transient ones stay out of the message tray."""
    cmd = ["notify-send", "-a", "Rephrase", "-u", "normal", "-t", str(ms), "-i", "accessories-text-editor"]
    if transient:
        cmd += ["-h", "int:transient:1"]
    cmd += ["--", title, body]  # "--": a body starting with "-" must not be parsed as an option
    try:
        subprocess.run(cmd, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
    except FileNotFoundError:
        pass


def try_lock(path):
    """An open handle holding the lock, or None if another run has it."""
    handle = open(path, "w")
    try:
        fcntl.flock(handle, fcntl.LOCK_EX | fcntl.LOCK_NB)
    except BlockingIOError:
        handle.close()
        return None
    return handle


class SelectionError(Exception):
    """A highlight exists but must not be used."""


def capture_selection():
    """(text, restore). text is empty when nothing is selected; restore() puts the old clipboard back."""
    x, is_copy_app = focused_copy_app_or_none()
    if x is not None:
        try:
            if is_copy_app:
                text, restore = copy_selection_with_keyboard(x)
                return text or "", restore
        finally:
            x.close()
    text = get_selection()
    if text.strip():
        stale = selection_is_fresh()
        if stale:
            raise SelectionError(stale)
    return text, lambda: None


def pick_tone(rows):
    """rows: [(name, label)]. The chosen name, or None if cancelled."""
    args = ["zenity", "--list", "--title=Rephrase tone", "--text=Pick a tone (type to search, Esc to cancel)",
            "--width=620", "--height=400", "--column=Tone", "--column=Sounds like"]
    for name, label in rows:
        args += [name, label]
    out = subprocess.run(args, capture_output=True, text=True)
    return out.stdout.strip().split("|")[0] if out.returncode == 0 else None


def ask_key(prompt):
    try:
        out = subprocess.run(["zenity", "--entry", "--hide-text", "--title=Rephrase: Gemini API key",
                              "--width=460", f"--text={prompt}"], capture_output=True, text=True)
    except FileNotFoundError:
        return ""
    return out.stdout.strip() if out.returncode == 0 else ""
