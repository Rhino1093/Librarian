"""Windows-specific helpers: idle detection, low-priority mode, the run lock,
toast notifications, cloud-placeholder handling and sync-client checks.

All of it goes through ctypes or built-in tools, so the app has no third-party
dependencies to install or bundle. Every helper fails soft: being unable to
lower priority or show a toast must never stop files from being handled.
"""
from __future__ import annotations

import base64
import contextlib
import ctypes
import csv
import io
import logging
import msvcrt
import os
import subprocess
import time
from ctypes import wintypes
from pathlib import Path
from typing import Iterable, Optional, Set
from xml.sax.saxutils import escape as xml_escape

from librarian import paths

log = logging.getLogger(__name__)

# Keeps console windows from flashing up when a windowless app runs a tool.
CREATE_NO_WINDOW = 0x08000000

# File attribute bits used by OneDrive / Desktop Connector (Cloud Files API).
FILE_ATTRIBUTE_RECALL_ON_DATA_ACCESS = 0x00400000  # online-only: reading downloads it
FILE_ATTRIBUTE_PINNED = 0x00080000                 # "Always keep on this device"
FILE_ATTRIBUTE_UNPINNED = 0x00100000               # "Free up space"
_SETTABLE_ATTRIBUTES = 0x1 | 0x2 | 0x4 | 0x20 | 0x100 | 0x2000  # RO, hidden, system, archive, temp, not-indexed

# Sync clients, keyed by the root token whose folder they serve. If a rule
# touches that folder while the client isn't running, placeholders can't be
# read and new files won't upload - so the rule is stopped with a clear message.
SYNC_CLIENTS = {
    "ACCDocs": ("Autodesk Desktop Connector", {"desktopconnector.applications.tray.exe"}),
    "OneDrive": ("OneDrive", {"onedrive.exe"}),
}

_kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
_user32 = ctypes.WinDLL("user32", use_last_error=True)


# --------------------------------------------------------------------- processes

def running_process_names() -> Set[str]:
    """Lower-cased names of every running process (via tasklist)."""
    try:
        out = subprocess.run(
            ["tasklist", "/FO", "CSV", "/NH"], capture_output=True, text=True,
            timeout=30, creationflags=CREATE_NO_WINDOW,
        ).stdout
        return {row[0].lower() for row in csv.reader(io.StringIO(out)) if row}
    except Exception:
        log.debug("tasklist failed", exc_info=True)
        return set()


def missing_sync_clients(touched_roots: Iterable[str], running: Optional[Set[str]] = None) -> list:
    """Display names of sync clients needed by touched_roots that aren't running.

    If tasklist itself fails we can't tell, so nothing is reported missing -
    better to try the copy than to block on a broken check.
    """
    needed = [SYNC_CLIENTS[r] for r in set(touched_roots) if r in SYNC_CLIENTS]
    if not needed:
        return []
    running = running if running is not None else running_process_names()
    if not running:
        return []
    return [label for label, exes in needed if not (exes & running)]


# ------------------------------------------------------------------ low priority

THREAD_MODE_BACKGROUND_BEGIN = 0x00010000
THREAD_MODE_BACKGROUND_END = 0x00020000


@contextlib.contextmanager
def background_priority():
    """Run the enclosed block in Windows' background mode on this thread.

    Background mode lowers CPU, disk-I/O and memory priority together, which is
    what keeps a large copy from making Revit or Navisworks stutter. Applied to
    the worker thread only, so the app window stays responsive.
    """
    handle = _kernel32.GetCurrentThread()
    entered = bool(_kernel32.SetThreadPriority(handle, THREAD_MODE_BACKGROUND_BEGIN))
    if not entered:
        log.debug("Could not enter background mode (error %s)", ctypes.get_last_error())
    try:
        yield entered
    finally:
        if entered:
            _kernel32.SetThreadPriority(handle, THREAD_MODE_BACKGROUND_END)


# -------------------------------------------------------------------------- idle

class _LASTINPUTINFO(ctypes.Structure):
    _fields_ = [("cbSize", wintypes.UINT), ("dwTime", wintypes.DWORD)]


def seconds_since_input() -> float:
    """Seconds since the last keyboard or mouse input in this session."""
    info = _LASTINPUTINFO(cbSize=ctypes.sizeof(_LASTINPUTINFO))
    if not _user32.GetLastInputInfo(ctypes.byref(info)):
        return 0.0
    # Both values are 32-bit millisecond tick counts; the mask handles the
    # wrap-around every ~49.7 days.
    elapsed_ms = (_kernel32.GetTickCount() - info.dwTime) & 0xFFFFFFFF
    return elapsed_ms / 1000.0


def cpu_percent(sample_seconds: float = 2.0) -> float:
    """Whole-machine CPU use over a short sample, 0-100."""
    def snapshot():
        idle, kernel, user = wintypes.FILETIME(), wintypes.FILETIME(), wintypes.FILETIME()
        _kernel32.GetSystemTimes(ctypes.byref(idle), ctypes.byref(kernel), ctypes.byref(user))
        as_int = lambda ft: (ft.dwHighDateTime << 32) | ft.dwLowDateTime
        return as_int(idle), as_int(kernel), as_int(user)

    i1, k1, u1 = snapshot()
    time.sleep(sample_seconds)
    i2, k2, u2 = snapshot()
    total = (k2 - k1) + (u2 - u1)  # kernel time includes idle time
    return 0.0 if total <= 0 else max(0.0, min(100.0, 100.0 * (total - (i2 - i1)) / total))


def wait_for_idle(idle_minutes: float, cpu_limit: float, max_wait_minutes: float,
                  poll_seconds: float = 60, stop=None) -> str:
    """Block until the PC looks idle, or max_wait_minutes passes.

    Returns 'idle', 'timeout' or 'stopped'. Idle = no input for idle_minutes
    AND CPU below cpu_limit. We do this ourselves instead of using Task
    Scheduler's idle condition because that one gives up and skips the day if
    the PC is never idle - a busy laptop would then never get its daily run.
    """
    deadline = time.monotonic() + max_wait_minutes * 60
    while True:
        if stop is not None and stop.is_set():
            return "stopped"
        quiet_for = seconds_since_input()
        if quiet_for >= idle_minutes * 60:
            load = cpu_percent()
            if load < cpu_limit:
                return "idle"
            log.debug("No input for %.0f min but CPU at %.0f%%, waiting", quiet_for / 60, load)
        if time.monotonic() >= deadline:
            return "timeout"
        time.sleep(poll_seconds)


# ---------------------------------------------------------------------- run lock

class RunLock:
    """Makes sure only one run (window or scheduled) touches files at a time.

    A byte-range lock on a file in the data folder. Windows releases it
    automatically if the process dies, so a crash can never leave it stuck.
    """

    def __init__(self, path: Optional[Path] = None):
        """Prepare the lock; nothing is held until acquire()."""
        self.path = Path(path) if path else paths.data_dir() / "run.lock"
        self._file = None

    def acquire(self) -> bool:
        """Try to take the lock without waiting. True if we now hold it."""
        if self._file:
            return True
        handle = open(self.path, "a+")
        try:
            handle.seek(0)
            msvcrt.locking(handle.fileno(), msvcrt.LK_NBLCK, 1)
        except OSError:
            handle.close()
            return False
        self._file = handle
        return True

    def release(self) -> None:
        """Give the lock back (safe to call when not held)."""
        if self._file:
            try:
                self._file.seek(0)
                msvcrt.locking(self._file.fileno(), msvcrt.LK_UNLCK, 1)
            except OSError:
                pass
            self._file.close()
            self._file = None

    def __enter__(self):
        """'with RunLock() as got:' - got is True when the lock was taken."""
        return self.acquire()

    def __exit__(self, *exc):
        """Release on the way out."""
        self.release()


# --------------------------------------------------------------- cloud placeholders

_kernel32.GetFileAttributesW.argtypes = [wintypes.LPCWSTR]
_kernel32.GetFileAttributesW.restype = wintypes.DWORD
_kernel32.SetFileAttributesW.argtypes = [wintypes.LPCWSTR, wintypes.DWORD]
_kernel32.SetFileAttributesW.restype = wintypes.BOOL
INVALID_FILE_ATTRIBUTES = 0xFFFFFFFF


def is_online_only(path: str) -> bool:
    """True if the file is a cloud placeholder that isn't downloaded yet."""
    attrs = _kernel32.GetFileAttributesW(str(path))
    return attrs != INVALID_FILE_ATTRIBUTES and bool(attrs & FILE_ATTRIBUTE_RECALL_ON_DATA_ACCESS)


def free_up_space(path: str) -> bool:
    """Ask OneDrive/Desktop Connector to make a file online-only again.

    Copying a placeholder downloads it, so after a 600 MB recording is copied
    it would sit on the disk for good. Setting the 'unpinned' attribute is the
    same thing Explorer's "Free up space" does (or 'attrib +U -P').
    """
    attrs = _kernel32.GetFileAttributesW(str(path))
    if attrs == INVALID_FILE_ATTRIBUTES:
        return False
    new_attrs = (attrs & _SETTABLE_ATTRIBUTES) | FILE_ATTRIBUTE_UNPINNED
    ok = bool(_kernel32.SetFileAttributesW(str(path), new_attrs))
    if not ok:
        log.debug("Could not free up space for %s (error %s)", path, ctypes.get_last_error())
    return ok


# ------------------------------------------------------------------ notifications

# Toasts need an app identity Windows already knows. PowerShell's is always
# registered; a custom one would need a Start-menu shortcut to be installed.
_TOAST_APP_ID = r"{1AC14E77-02E7-4E5D-B744-2EB1AE5198B7}\WindowsPowerShell\v1.0\powershell.exe"


def notify(title: str, message: str, open_path: Optional[str] = None) -> bool:
    """Show a Windows toast notification. Returns False (and logs) on failure.

    open_path, if given, is opened when the toast is clicked (e.g. the logs folder).
    """
    launch = ""
    if open_path:
        uri = Path(open_path).resolve().as_uri()
        launch = f' activationType="protocol" launch="{xml_escape(uri, {chr(34): "&quot;"})}"'
    toast_xml = (
        f'<toast{launch}><visual><binding template="ToastGeneric">'
        f"<text>{xml_escape(title)}</text><text>{xml_escape(message)}</text>"
        f"</binding></visual></toast>"
    )
    ps_literal = toast_xml.replace("'", "''")  # PowerShell single-quote escaping
    script = (
        "[Windows.UI.Notifications.ToastNotificationManager, Windows.UI.Notifications, ContentType = WindowsRuntime] > $null;"
        "[Windows.Data.Xml.Dom.XmlDocument, Windows.Data.Xml.Dom.XmlDocument, ContentType = WindowsRuntime] > $null;"
        "$x = New-Object Windows.Data.Xml.Dom.XmlDocument;"
        f"$x.LoadXml('{ps_literal}');"
        "$t = New-Object Windows.UI.Notifications.ToastNotification $x;"
        f"[Windows.UI.Notifications.ToastNotificationManager]::CreateToastNotifier('{_TOAST_APP_ID}').Show($t)"
    )
    # -EncodedCommand (UTF-16LE base64) sidesteps every quoting problem a file
    # name with quotes, ampersands or apostrophes could cause on a command line.
    encoded = base64.b64encode(script.encode("utf-16-le")).decode("ascii")
    try:
        result = subprocess.run(
            ["powershell.exe", "-NoProfile", "-NonInteractive", "-ExecutionPolicy", "Bypass",
             "-EncodedCommand", encoded],
            capture_output=True, text=True, timeout=30, creationflags=CREATE_NO_WINDOW,
        )
        if result.returncode != 0:
            log.warning("Windows notification failed: %s", (result.stderr or "").strip()[:300])
            return False
        return True
    except Exception as e:
        log.warning("Windows notification failed: %s", e)
        return False


def open_in_explorer(path: str) -> None:
    """Open a folder (or select a file) in Explorer."""
    if os.path.isfile(path):
        subprocess.Popen(["explorer", "/select,", os.path.normpath(path)])
    else:
        os.startfile(path)
