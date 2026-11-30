"""Clicking the in-game dice button and moving focus between our window and BG3.

Port of clickBG3DiceButton() from PixelsCpp/App/Tray/TrayApp.cpp: the button
position comes from [display] click_norm_x / click_norm_y in the mod INI.
"""

from __future__ import annotations

import configparser
import ctypes
import logging
import time
from ctypes import wintypes
from pathlib import Path

log = logging.getLogger(__name__)

_user32 = ctypes.WinDLL("user32", use_last_error=True)

INPUT_MOUSE = 0
MOUSEEVENTF_MOVE = 0x0001
MOUSEEVENTF_LEFTDOWN = 0x0002
MOUSEEVENTF_LEFTUP = 0x0004
MOUSEEVENTF_ABSOLUTE = 0x8000
MOUSEEVENTF_VIRTUALDESK = 0x4000
SM_XVIRTUALSCREEN, SM_YVIRTUALSCREEN = 76, 77
SM_CXVIRTUALSCREEN, SM_CYVIRTUALSCREEN = 78, 79
SW_RESTORE = 9


class MOUSEINPUT(ctypes.Structure):
    _fields_ = [
        ("dx", wintypes.LONG), ("dy", wintypes.LONG), ("mouseData", wintypes.DWORD),
        ("dwFlags", wintypes.DWORD), ("time", wintypes.DWORD), ("dwExtraInfo", ctypes.c_size_t),
    ]


class KEYBDINPUT(ctypes.Structure):
    _fields_ = [
        ("wVk", wintypes.WORD), ("wScan", wintypes.WORD), ("dwFlags", wintypes.DWORD),
        ("time", wintypes.DWORD), ("dwExtraInfo", ctypes.c_size_t),
    ]


class HARDWAREINPUT(ctypes.Structure):
    _fields_ = [("uMsg", wintypes.DWORD), ("wParamL", wintypes.WORD), ("wParamH", wintypes.WORD)]


class _INPUTUNION(ctypes.Union):
    _fields_ = [("mi", MOUSEINPUT), ("ki", KEYBDINPUT), ("hi", HARDWAREINPUT)]


class INPUT(ctypes.Structure):
    _fields_ = [("type", wintypes.DWORD), ("u", _INPUTUNION)]


_WNDENUMPROC = ctypes.WINFUNCTYPE(wintypes.BOOL, wintypes.HWND, wintypes.LPARAM)
_user32.EnumWindows.argtypes = [_WNDENUMPROC, wintypes.LPARAM]
_user32.GetClassNameW.argtypes = [wintypes.HWND, wintypes.LPWSTR, ctypes.c_int]
_user32.GetClientRect.argtypes = [wintypes.HWND, ctypes.POINTER(wintypes.RECT)]
_user32.ClientToScreen.argtypes = [wintypes.HWND, ctypes.POINTER(wintypes.POINT)]
_user32.FindWindowW.argtypes = [wintypes.LPCWSTR, wintypes.LPCWSTR]
_user32.FindWindowW.restype = wintypes.HWND
_user32.SetForegroundWindow.argtypes = [wintypes.HWND]
_user32.IsIconic.argtypes = [wintypes.HWND]
_user32.ShowWindow.argtypes = [wintypes.HWND, ctypes.c_int]
_user32.SendInput.argtypes = [wintypes.UINT, ctypes.POINTER(INPUT), ctypes.c_int]
_user32.GetSystemMetrics.argtypes = [ctypes.c_int]
_user32.IsWindowVisible.argtypes = [wintypes.HWND]
_user32.GetWindowThreadProcessId.argtypes = [wintypes.HWND, ctypes.POINTER(wintypes.DWORD)]

_k32 = ctypes.WinDLL("kernel32", use_last_error=True)
PROCESS_QUERY_LIMITED_INFORMATION = 0x1000
_k32.OpenProcess.argtypes = [wintypes.DWORD, wintypes.BOOL, wintypes.DWORD]
_k32.OpenProcess.restype = wintypes.HANDLE
_k32.QueryFullProcessImageNameW.argtypes = [
    wintypes.HANDLE, wintypes.DWORD, wintypes.LPWSTR, ctypes.POINTER(wintypes.DWORD),
]
_k32.CloseHandle.argtypes = [wintypes.HANDLE]


BG3_EXES = {"bg3.exe", "bg3_dx11.exe"}


def _process_exe(hwnd: int) -> str:
    pid = wintypes.DWORD(0)
    _user32.GetWindowThreadProcessId(hwnd, ctypes.byref(pid))
    h = _k32.OpenProcess(PROCESS_QUERY_LIMITED_INFORMATION, False, pid.value)
    if not h:
        return ""
    try:
        buf = ctypes.create_unicode_buffer(1024)
        size = wintypes.DWORD(1024)
        if not _k32.QueryFullProcessImageNameW(h, 0, buf, ctypes.byref(size)):
            return ""
        return Path(buf.value).name.lower()
    finally:
        _k32.CloseHandle(h)


def find_bg3_window() -> int | None:
    """Largest visible SDL_app window that belongs to bg3.exe / bg3_dx11.exe.

    Other programs use SDL too (Steam keeps hidden SDL_app windows), so the class
    alone is not enough: clicking one of those would click a random screen spot.
    """
    best: list = [None, 0]

    @_WNDENUMPROC
    def callback(hwnd, _lparam):
        cls = ctypes.create_unicode_buffer(64)
        _user32.GetClassNameW(hwnd, cls, 64)
        if cls.value == "SDL_app" and _user32.IsWindowVisible(hwnd) and _process_exe(hwnd) in BG3_EXES:
            rc = wintypes.RECT()
            _user32.GetClientRect(hwnd, ctypes.byref(rc))
            area = (rc.right - rc.left) * (rc.bottom - rc.top)
            if area > best[1]:
                best[0], best[1] = hwnd, area
        return True

    _user32.EnumWindows(callback, 0)
    if best[0]:
        return best[0]
    hwnd = _user32.FindWindowW(None, "Baldur's Gate 3")
    return hwnd if hwnd and _process_exe(hwnd) in BG3_EXES else None


def focus_window(hwnd: int | None) -> bool:
    if not hwnd:
        return False
    if _user32.IsIconic(hwnd):
        _user32.ShowWindow(hwnd, SW_RESTORE)
    return bool(_user32.SetForegroundWindow(hwnd))


def focus_bg3() -> bool:
    return focus_window(find_bg3_window())


def read_click_position(mod_ini: Path) -> tuple[float, float]:
    x, y = 0.50, 0.43
    if mod_ini.is_file():
        cp = configparser.ConfigParser(inline_comment_prefixes=(";", "#"))
        try:
            cp.read(mod_ini, encoding="utf-8")
            x = cp.getfloat("display", "click_norm_x", fallback=x)
            y = cp.getfloat("display", "click_norm_y", fallback=y)
        except (configparser.Error, ValueError):
            log.warning("Cannot parse %s, using default click position", mod_ini)
    return x, y


def _send_mouse(flags: int, dx: int = 0, dy: int = 0) -> None:
    inp = INPUT(type=INPUT_MOUSE)
    inp.u.mi = MOUSEINPUT(dx=dx, dy=dy, mouseData=0, dwFlags=flags, time=0, dwExtraInfo=0)
    _user32.SendInput(1, ctypes.byref(inp), ctypes.sizeof(INPUT))


def click_dice_button(mode: str, mod_ini: Path) -> bool:
    hwnd = find_bg3_window()
    if not hwnd:
        log.warning("BG3 window not found, cannot click the dice button")
        return False

    norm_x, norm_y = read_click_position(mod_ini)
    if mode in ("advantage", "disadvantage"):
        norm_x -= 0.03

    rc = wintypes.RECT()
    if not _user32.GetClientRect(hwnd, ctypes.byref(rc)):
        return False
    pt = wintypes.POINT(round((rc.right - rc.left) * norm_x), round((rc.bottom - rc.top) * norm_y))
    if not _user32.ClientToScreen(hwnd, ctypes.byref(pt)):
        return False

    vx = _user32.GetSystemMetrics(SM_XVIRTUALSCREEN)
    vy = _user32.GetSystemMetrics(SM_YVIRTUALSCREEN)
    vw = _user32.GetSystemMetrics(SM_CXVIRTUALSCREEN)
    vh = _user32.GetSystemMetrics(SM_CYVIRTUALSCREEN)
    if vw <= 1 or vh <= 1:
        return False

    focus_window(hwnd)
    time.sleep(0.05)
    _send_mouse(
        MOUSEEVENTF_MOVE | MOUSEEVENTF_ABSOLUTE | MOUSEEVENTF_VIRTUALDESK,
        round((pt.x - vx) * 65535.0 / (vw - 1)),
        round((pt.y - vy) * 65535.0 / (vh - 1)),
    )
    time.sleep(0.1)
    _send_mouse(MOUSEEVENTF_LEFTDOWN)
    _send_mouse(MOUSEEVENTF_LEFTUP)
    log.info("Clicked dice button at (%d, %d), mode=%s", pt.x, pt.y, mode)
    return True
