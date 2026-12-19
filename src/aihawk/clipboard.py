"""The computer's clipboard, read for Ctrl+V in AIHawk's inputs, and what a paste is cleaned to before it goes in a field.

Textual's own Ctrl+V pastes Textual's clipboard, which holds only what was copied inside the app: in a terminal that hands Ctrl+V
to the program (Git Bash, the old Windows console, most Linux terminals) a key copied from a browser pasted nothing. And a paste
the terminal sends itself kept only its first line, so a key copied with a line break before it came in empty."""

from __future__ import annotations

import shutil
import subprocess
import sys

# The commands that print the clipboard, tried in order, on a computer that is not Windows.
READERS = (("pbpaste",), ("wl-paste", "--no-newline"), ("xclip", "-selection", "clipboard", "-o"), ("xsel", "--clipboard", "--output"))


def read() -> str:
    """The text on the computer's clipboard, or "" when there is none or it cannot be read. Never raises."""
    try:
        return _windows() if sys.platform == "win32" else _command()
    except Exception:  # noqa: BLE001  A clipboard that cannot be read is an empty one: the paste falls back to the app's own.
        return ""


def _windows() -> str:
    import ctypes
    from ctypes import wintypes

    user32 = ctypes.WinDLL("user32", use_last_error=True)
    kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
    user32.GetClipboardData.restype = wintypes.HANDLE
    kernel32.GlobalLock.argtypes = [wintypes.HGLOBAL]
    kernel32.GlobalLock.restype = wintypes.LPVOID
    kernel32.GlobalUnlock.argtypes = [wintypes.HGLOBAL]
    unicode_text = 13
    if not user32.OpenClipboard(None):
        return ""
    try:
        handle = user32.GetClipboardData(unicode_text)
        if not handle:
            return ""
        pointer = kernel32.GlobalLock(handle)
        if not pointer:
            return ""
        try:
            return ctypes.wstring_at(pointer)
        finally:
            kernel32.GlobalUnlock(handle)
    finally:
        user32.CloseClipboard()


def _command() -> str:
    for command in READERS:
        if shutil.which(command[0]):
            done = subprocess.run(command, capture_output=True, timeout=2, check=False)
            if done.returncode == 0:
                return done.stdout.decode("utf-8", "replace")
    return ""


def cleaned(text: str, joiner: str = " ") -> str:
    """A paste as one line of a field: the lines it holds joined with `joiner` (", " for a list), the empty ones dropped, and
    the spaces and quotes round it, which a copied key or a dragged path brings, taken off."""
    lines = [line.strip() for line in text.replace("\r", "\n").split("\n")]
    joined = joiner.join(line for line in lines if line).strip()
    if len(joined) >= 2 and joined[0] == joined[-1] and joined[0] in "\"'":
        joined = joined[1:-1].strip()
    return joined
