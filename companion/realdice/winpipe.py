"""Minimal Windows named-pipe server helpers (ctypes, no pywin32).

The BG3 mod DLL talks to us with newline-delimited JSON over byte-mode pipes,
the same way the original Smart Dice Rolls DLL talks to PixelsTray.
"""

from __future__ import annotations

import ctypes
import logging
import threading
from ctypes import wintypes
from typing import Callable

log = logging.getLogger(__name__)

_k32 = ctypes.WinDLL("kernel32", use_last_error=True)

INVALID_HANDLE_VALUE = ctypes.c_void_p(-1).value
PIPE_ACCESS_DUPLEX = 0x00000003
PIPE_TYPE_BYTE = 0x00000000
PIPE_READMODE_BYTE = 0x00000000
PIPE_WAIT = 0x00000000
PIPE_UNLIMITED_INSTANCES = 255
ERROR_PIPE_CONNECTED = 535
ERROR_NO_DATA = 232

_k32.CreateNamedPipeW.argtypes = [
    wintypes.LPCWSTR, wintypes.DWORD, wintypes.DWORD, wintypes.DWORD,
    wintypes.DWORD, wintypes.DWORD, wintypes.DWORD, ctypes.c_void_p,
]
_k32.CreateNamedPipeW.restype = wintypes.HANDLE
_k32.ConnectNamedPipe.argtypes = [wintypes.HANDLE, ctypes.c_void_p]
_k32.ConnectNamedPipe.restype = wintypes.BOOL
_k32.DisconnectNamedPipe.argtypes = [wintypes.HANDLE]
_k32.DisconnectNamedPipe.restype = wintypes.BOOL
_k32.ReadFile.argtypes = [
    wintypes.HANDLE, ctypes.c_void_p, wintypes.DWORD,
    ctypes.POINTER(wintypes.DWORD), ctypes.c_void_p,
]
_k32.ReadFile.restype = wintypes.BOOL
_k32.WriteFile.argtypes = [
    wintypes.HANDLE, ctypes.c_void_p, wintypes.DWORD,
    ctypes.POINTER(wintypes.DWORD), ctypes.c_void_p,
]
_k32.WriteFile.restype = wintypes.BOOL
_k32.FlushFileBuffers.argtypes = [wintypes.HANDLE]
_k32.FlushFileBuffers.restype = wintypes.BOOL
_k32.CloseHandle.argtypes = [wintypes.HANDLE]
_k32.CloseHandle.restype = wintypes.BOOL


class PipeConnection:
    """One connected client on a server pipe instance."""

    def __init__(self, handle: int):
        self._h = handle
        self._buf = b""

    def read_line(self) -> str | None:
        """Return the next line (without newline) or None when the client is gone."""
        while b"\n" not in self._buf:
            chunk = ctypes.create_string_buffer(4096)
            read = wintypes.DWORD(0)
            ok = _k32.ReadFile(self._h, chunk, 4096, ctypes.byref(read), None)
            if not ok or read.value == 0:
                return None
            self._buf += chunk.raw[: read.value]
        line, self._buf = self._buf.split(b"\n", 1)
        return line.decode("utf-8", errors="replace").strip()

    def write_line(self, text: str) -> bool:
        data = (text + "\n").encode("utf-8")
        written = wintypes.DWORD(0)
        ok = _k32.WriteFile(self._h, data, len(data), ctypes.byref(written), None)
        if ok:
            _k32.FlushFileBuffers(self._h)
        return bool(ok) and written.value == len(data)


def _create_instance(name: str, max_instances: int) -> int | None:
    h = _k32.CreateNamedPipeW(
        name,
        PIPE_ACCESS_DUPLEX,
        PIPE_TYPE_BYTE | PIPE_READMODE_BYTE | PIPE_WAIT,
        max_instances,
        4096,
        4096,
        0,
        None,
    )
    if h is None or h == INVALID_HANDLE_VALUE:
        return None
    return h


def _close_instance(h: int) -> None:
    _k32.DisconnectNamedPipe(h)
    _k32.CloseHandle(h)


def serve(
    name: str,
    handler: Callable[[PipeConnection], None],
    stop: threading.Event,
    *,
    concurrent: bool = False,
) -> None:
    """Accept clients on pipe `name` until `stop` is set (blocking; run in a thread).

    concurrent=False: one client at a time (the roll pipe: the DLL keeps a single
    long-lived connection). concurrent=True: every client is handled in its own
    thread and the next instance is created right away, so short-lived event
    connections never find the pipe missing.
    """
    max_instances = PIPE_UNLIMITED_INSTANCES if concurrent else 1
    while not stop.is_set():
        h = _create_instance(name, max_instances)
        if h is None:
            err = ctypes.get_last_error()
            log.warning("CreateNamedPipe(%s) failed: %s", name, err)
            stop.wait(2.0)
            continue

        ok = _k32.ConnectNamedPipe(h, None)
        if not ok and ctypes.get_last_error() not in (ERROR_PIPE_CONNECTED, ERROR_NO_DATA):
            _k32.CloseHandle(h)
            continue
        if stop.is_set():
            _close_instance(h)
            break

        def run(handle: int = h) -> None:
            try:
                handler(PipeConnection(handle))
            except Exception:  # never let one client kill the server
                log.exception("Pipe handler crashed (%s)", name)
            finally:
                _close_instance(handle)

        if concurrent:
            threading.Thread(target=run, daemon=True, name=f"pipe-client {name}").start()
        else:
            run()


def wake(name: str) -> None:
    """Connect once to our own pipe so a blocked ConnectNamedPipe returns (used on stop)."""
    try:
        with open(name, "r+b", buffering=0):
            pass
    except OSError:
        pass
