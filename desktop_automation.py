"""Win32 desktop automation, clipboard, screen capture, and banner detection."""

from __future__ import annotations

import ctypes
from ctypes import wintypes
from dataclasses import dataclass
from pathlib import Path
import time
import winsound

import cv2
import numpy as np
from PIL import Image, ImageGrab

# 64-bit safe pointer-sized unsigned integer
ULONG_PTR = ctypes.c_uint64 if ctypes.sizeof(ctypes.c_void_p) == 8 else ctypes.c_uint32

INPUT_MOUSE = 0
INPUT_KEYBOARD = 1

MOUSEEVENTF_LEFTDOWN = 0x0002
MOUSEEVENTF_LEFTUP = 0x0004

KEYEVENTF_KEYUP = 0x0002
KEYEVENTF_UNICODE = 0x0004

VK_BACK = 0x08
VK_CONTROL = 0x11
VK_END = 0x23
VK_F8 = 0x77
VK_A = 0x41
VK_V = 0x56

MAPVK_VK_TO_VSC = 0

GMEM_MOVEABLE = 0x0002
CF_UNICODETEXT = 13

SM_XVIRTUALSCREEN = 76
SM_YVIRTUALSCREEN = 77
SM_CXVIRTUALSCREEN = 78
SM_CYVIRTUALSCREEN = 79


class MOUSEINPUT(ctypes.Structure):
    _fields_ = [
        ("dx", wintypes.LONG),
        ("dy", wintypes.LONG),
        ("mouseData", wintypes.DWORD),
        ("dwFlags", wintypes.DWORD),
        ("time", wintypes.DWORD),
        ("dwExtraInfo", ULONG_PTR),
    ]


class KEYBDINPUT(ctypes.Structure):
    _fields_ = [
        ("wVk", wintypes.WORD),
        ("wScan", wintypes.WORD),
        ("dwFlags", wintypes.DWORD),
        ("time", wintypes.DWORD),
        ("dwExtraInfo", ULONG_PTR),
    ]


class HARDWAREINPUT(ctypes.Structure):
    _fields_ = [
        ("uMsg", wintypes.DWORD),
        ("wParamL", wintypes.WORD),
        ("wParamH", wintypes.WORD),
    ]


class _INPUT_UNION(ctypes.Union):
    _fields_ = [
        ("mi", MOUSEINPUT),
        ("ki", KEYBDINPUT),
        ("hi", HARDWAREINPUT),
    ]


class INPUT(ctypes.Structure):
    _anonymous_ = ("_input",)
    _fields_ = [
        ("type", wintypes.DWORD),
        ("_input", _INPUT_UNION),
    ]


class POINT(ctypes.Structure):
    _fields_ = [("x", wintypes.LONG), ("y", wintypes.LONG)]


_user32 = ctypes.windll.user32
_kernel32 = ctypes.windll.kernel32

_user32.GetSystemMetrics.argtypes = [ctypes.c_int]
_user32.GetSystemMetrics.restype = ctypes.c_int

_user32.SetCursorPos.argtypes = [ctypes.c_int, ctypes.c_int]
_user32.SetCursorPos.restype = wintypes.BOOL

_user32.GetCursorPos.argtypes = [ctypes.POINTER(POINT)]
_user32.GetCursorPos.restype = wintypes.BOOL

_user32.GetAsyncKeyState.argtypes = [ctypes.c_int]
_user32.GetAsyncKeyState.restype = ctypes.c_short

_user32.SendInput.argtypes = [wintypes.UINT, ctypes.POINTER(INPUT), ctypes.c_int]
_user32.SendInput.restype = wintypes.UINT

_user32.MapVirtualKeyW.argtypes = [wintypes.UINT, wintypes.UINT]
_user32.MapVirtualKeyW.restype = wintypes.UINT

_user32.OpenClipboard.argtypes = [wintypes.HWND]
_user32.OpenClipboard.restype = wintypes.BOOL

_user32.EmptyClipboard.argtypes = []
_user32.EmptyClipboard.restype = wintypes.BOOL

_user32.SetClipboardData.argtypes = [wintypes.UINT, wintypes.HANDLE]
_user32.SetClipboardData.restype = wintypes.HANDLE

_user32.CloseClipboard.argtypes = []
_user32.CloseClipboard.restype = wintypes.BOOL

_user32.GetForegroundWindow.argtypes = []
_user32.GetForegroundWindow.restype = wintypes.HWND

_user32.GetShellWindow.argtypes = []
_user32.GetShellWindow.restype = wintypes.HWND

_user32.SetForegroundWindow.argtypes = [wintypes.HWND]
_user32.SetForegroundWindow.restype = wintypes.BOOL

_user32.GetWindowThreadProcessId.argtypes = [wintypes.HWND, ctypes.POINTER(wintypes.DWORD)]
_user32.GetWindowThreadProcessId.restype = wintypes.DWORD

_user32.AttachThreadInput.argtypes = [wintypes.DWORD, wintypes.DWORD, wintypes.BOOL]
_user32.AttachThreadInput.restype = wintypes.BOOL

_kernel32.GetCurrentThreadId.argtypes = []
_kernel32.GetCurrentThreadId.restype = wintypes.DWORD

_kernel32.GlobalAlloc.argtypes = [wintypes.UINT, ctypes.c_size_t]
_kernel32.GlobalAlloc.restype = wintypes.HGLOBAL

_kernel32.GlobalLock.argtypes = [wintypes.HGLOBAL]
_kernel32.GlobalLock.restype = ctypes.c_void_p

_kernel32.GlobalUnlock.argtypes = [wintypes.HGLOBAL]
_kernel32.GlobalUnlock.restype = wintypes.BOOL

_kernel32.GlobalFree.argtypes = [wintypes.HGLOBAL]
_kernel32.GlobalFree.restype = wintypes.HGLOBAL


def enable_dpi_awareness() -> None:
    """Enable Per-Monitor V2 DPI awareness so coordinates match physical pixels."""
    try:
        # DPI_AWARENESS_CONTEXT_PER_MONITOR_AWARE_V2 = -4
        _user32.SetProcessDpiAwarenessContext.argtypes = [ctypes.c_void_p]
        _user32.SetProcessDpiAwarenessContext.restype = wintypes.BOOL
        if _user32.SetProcessDpiAwarenessContext(ctypes.c_void_p(-4)):
            return
    except (AttributeError, OSError):
        pass
    try:
        ctypes.windll.shcore.SetProcessDpiAwareness(2)
    except (AttributeError, OSError):
        pass


def get_virtual_screen_bounds() -> tuple[int, int, int, int]:
    """Return (left, top, width, height) of the full Windows virtual screen."""
    left = int(_user32.GetSystemMetrics(SM_XVIRTUALSCREEN))
    top = int(_user32.GetSystemMetrics(SM_YVIRTUALSCREEN))
    width = int(_user32.GetSystemMetrics(SM_CXVIRTUALSCREEN))
    height = int(_user32.GetSystemMetrics(SM_CYVIRTUALSCREEN))
    return (left, top, width, height)


def get_cursor_pos() -> tuple[int, int]:
    """Return current physical cursor coordinates (x, y)."""
    pt = POINT()
    _user32.GetCursorPos(ctypes.byref(pt))
    return (int(pt.x), int(pt.y))


def is_stop_key_pressed() -> bool:
    """Return True if F8 is currently pressed."""
    return bool(_user32.GetAsyncKeyState(VK_F8) & 0x8000)


def is_failsafe_corner() -> bool:
    """Return True if mouse is placed in top-left (0..2, 0..2) failsafe corner."""
    x, y = get_cursor_pos()
    return x <= 2 and y <= 2


def set_clipboard_text(text: str) -> None:
    """Write Unicode text to the Windows clipboard safely on 64-bit Windows."""
    encoded = (text + "\0").encode("utf-16-le")
    opened = False
    for _ in range(5):
        if _user32.OpenClipboard(None):
            opened = True
            break
        time.sleep(0.03)
    if not opened:
        raise OSError("Cannot open Windows clipboard")

    hmem = None
    try:
        _user32.EmptyClipboard()
        hmem = _kernel32.GlobalAlloc(GMEM_MOVEABLE, len(encoded))
        if not hmem:
            raise MemoryError("GlobalAlloc failed")
        ptr = _kernel32.GlobalLock(hmem)
        if not ptr:
            raise MemoryError("GlobalLock failed")
        try:
            ctypes.memmove(ptr, encoded, len(encoded))
        finally:
            _kernel32.GlobalUnlock(hmem)
        if not _user32.SetClipboardData(CF_UNICODETEXT, hmem):
            raise OSError("SetClipboardData failed")
        hmem = None  # Ownership transferred to the system clipboard
    finally:
        if hmem:
            _kernel32.GlobalFree(hmem)
        _user32.CloseClipboard()


def _map_vk_to_scan(vk: int) -> int:
    """Return hardware scan code for a virtual key (required by emulators like LDPlayer)."""
    return int(_user32.MapVirtualKeyW(int(vk), MAPVK_VK_TO_VSC))


def is_running_as_admin() -> bool:
    """Return True if the current process has Administrator privileges."""
    try:
        return bool(ctypes.windll.shell32.IsUserAnAdmin())
    except (AttributeError, OSError):
        return False


def deactivate_foreground_window() -> None:
    """Briefly focus the desktop shell window so emulators (LDPlayer) re-sync clipboard on click."""
    try:
        shell_hwnd = _user32.GetShellWindow()
        fg_hwnd = _user32.GetForegroundWindow()
        if not shell_hwnd or not fg_hwnd or fg_hwnd == shell_hwnd:
            return
        cur_tid = _kernel32.GetCurrentThreadId()
        fg_tid = _user32.GetWindowThreadProcessId(fg_hwnd, None)
        attached = False
        if fg_tid and fg_tid != cur_tid:
            attached = bool(_user32.AttachThreadInput(cur_tid, fg_tid, True))
        try:
            _user32.SetForegroundWindow(shell_hwnd)
        finally:
            if attached:
                _user32.AttachThreadInput(cur_tid, fg_tid, False)
    except (AttributeError, OSError):
        pass


def _send_inputs(*inputs: INPUT) -> None:
    arr = (INPUT * len(inputs))(*inputs)
    _user32.SendInput(len(inputs), arr, ctypes.sizeof(INPUT))


def click_at(x: int, y: int) -> None:
    """Move cursor to (x, y) and perform a left mouse click."""
    _user32.SetCursorPos(int(x), int(y))
    time.sleep(0.05)
    down = INPUT(type=INPUT_MOUSE)
    down.mi = MOUSEINPUT(dx=0, dy=0, mouseData=0, dwFlags=MOUSEEVENTF_LEFTDOWN, time=0, dwExtraInfo=0)
    _send_inputs(down)
    time.sleep(0.03)
    up = INPUT(type=INPUT_MOUSE)
    up.mi = MOUSEINPUT(dx=0, dy=0, mouseData=0, dwFlags=MOUSEEVENTF_LEFTUP, time=0, dwExtraInfo=0)
    _send_inputs(up)


def send_vk(vk: int, hold: float = 0.025) -> None:
    """Press and release a virtual key with its hardware scan code."""
    scan = _map_vk_to_scan(vk)
    down = INPUT(type=INPUT_KEYBOARD)
    down.ki = KEYBDINPUT(wVk=vk, wScan=scan, dwFlags=0, time=0, dwExtraInfo=0)
    _send_inputs(down)
    if hold > 0:
        time.sleep(hold)
    up = INPUT(type=INPUT_KEYBOARD)
    up.ki = KEYBDINPUT(wVk=vk, wScan=scan, dwFlags=KEYEVENTF_KEYUP, time=0, dwExtraInfo=0)
    _send_inputs(up)


def send_hotkey_ctrl(vk_char: int) -> None:
    """Press Ctrl+<key> with hardware scan codes and timed holds for emulators."""
    ctrl_scan = _map_vk_to_scan(VK_CONTROL)
    key_scan = _map_vk_to_scan(vk_char)

    ctrl_down = INPUT(type=INPUT_KEYBOARD)
    ctrl_down.ki = KEYBDINPUT(wVk=VK_CONTROL, wScan=ctrl_scan, dwFlags=0, time=0, dwExtraInfo=0)
    key_down = INPUT(type=INPUT_KEYBOARD)
    key_down.ki = KEYBDINPUT(wVk=vk_char, wScan=key_scan, dwFlags=0, time=0, dwExtraInfo=0)
    key_up = INPUT(type=INPUT_KEYBOARD)
    key_up.ki = KEYBDINPUT(
        wVk=vk_char, wScan=key_scan, dwFlags=KEYEVENTF_KEYUP, time=0, dwExtraInfo=0
    )
    ctrl_up = INPUT(type=INPUT_KEYBOARD)
    ctrl_up.ki = KEYBDINPUT(
        wVk=VK_CONTROL, wScan=ctrl_scan, dwFlags=KEYEVENTF_KEYUP, time=0, dwExtraInfo=0
    )

    _send_inputs(ctrl_down)
    time.sleep(0.04)
    _send_inputs(key_down)
    time.sleep(0.04)
    _send_inputs(key_up)
    time.sleep(0.04)
    _send_inputs(ctrl_up)


def type_unicode_text(text: str) -> None:
    """Type ASCII digits/letters via hardware VK scan codes (emulator-safe), Unicode fallback otherwise."""
    for ch in text:
        if ("0" <= ch <= "9") or ("A" <= ch.upper() <= "Z"):
            send_vk(ord(ch.upper()), hold=0.02)
            time.sleep(0.025)
            continue
        code = ord(ch)
        down = INPUT(type=INPUT_KEYBOARD)
        down.ki = KEYBDINPUT(wVk=0, wScan=code, dwFlags=KEYEVENTF_UNICODE, time=0, dwExtraInfo=0)
        up = INPUT(type=INPUT_KEYBOARD)
        up.ki = KEYBDINPUT(
            wVk=0,
            wScan=code,
            dwFlags=KEYEVENTF_UNICODE | KEYEVENTF_KEYUP,
            time=0,
            dwExtraInfo=0,
        )
        _send_inputs(down, up)
        time.sleep(0.02)


def paste_phone_and_check(
    phone: str,
    phone_pos: tuple[int, int],
    check_pos: tuple[int, int] | None = None,
    use_typing: bool = False,
) -> None:
    """Click the phone input field, select all, paste (or type) phone, and optionally click."""
    if use_typing:
        click_at(phone_pos[0], phone_pos[1])
        time.sleep(0.20)
        send_hotkey_ctrl(VK_A)
        time.sleep(0.06)
        send_vk(VK_BACK)
        time.sleep(0.04)
        send_vk(VK_END)
        for _ in range(12):
            send_vk(VK_BACK, hold=0.015)
            time.sleep(0.015)
        time.sleep(0.05)
        type_unicode_text(phone)
    else:
        set_clipboard_text(phone)
        deactivate_foreground_window()
        time.sleep(0.10)
        click_at(phone_pos[0], phone_pos[1])
        time.sleep(0.25)
        send_hotkey_ctrl(VK_A)
        time.sleep(0.12)
        send_hotkey_ctrl(VK_V)

    if check_pos is not None:
        time.sleep(0.25)
        click_at(check_pos[0], check_pos[1])


def expand_region(
    region: tuple[int, int, int, int],
    pad: int = 40,
    bounds: tuple[int, int, int, int] | None = None,
) -> tuple[int, int, int, int]:
    """Expand (x1, y1, x2, y2) by `pad` pixels on all sides, clamped to screen bounds."""
    x1, y1, x2, y2 = region
    vx, vy, vw, vh = bounds if bounds is not None else get_virtual_screen_bounds()
    return (
        max(vx, int(x1) - pad),
        max(vy, int(y1) - pad),
        min(vx + vw, int(x2) + pad),
        min(vy + vh, int(y2) + pad),
    )


def capture_screen_bgr(
    region: tuple[int, int, int, int] | None = None, pad: int = 0
) -> np.ndarray:
    """Capture full virtual screen or (x1, y1, x2, y2) region as a BGR numpy array."""
    if region is not None and pad > 0:
        region = expand_region(region, pad=pad)
    img = ImageGrab.grab(bbox=region, all_screens=True).convert("RGB")
    return cv2.cvtColor(np.array(img), cv2.COLOR_RGB2BGR)


@dataclass
class DetectionResult:
    """Outcome of matching the invalid-user banner template against a screenshot."""

    is_invalid: bool
    score: float
    scale: float
    match_box: tuple[int, int, int, int] | None


class BannerDetector:
    """Multi-scale OpenCV color template matcher for the invalid-user banner."""

    SCALES = (
        0.50,
        0.60,
        0.70,
        0.75,
        0.85,
        0.90,
        0.95,
        1.0,
        1.05,
        1.10,
        1.20,
        1.25,
        1.40,
        1.50,
        1.60,
        1.75,
        2.00,
        2.25,
        2.50,
    )

    def __init__(self, template_path: str | Path) -> None:
        self.template_path = Path(template_path)
        pil_img = Image.open(self.template_path).convert("RGB")
        tpl_bgr = cv2.cvtColor(np.array(pil_img), cv2.COLOR_RGB2BGR)
        h, w = tpl_bgr.shape[:2]
        if h > 20 and w > 20:
            tpl_bgr = tpl_bgr[4 : h - 4, 4 : w - 4]
        # Trim empty uniform padding around the icon/text so tight ROIs still match.
        th, tw = tpl_bgr.shape[:2]
        bg = tpl_bgr[0, 0].astype(np.int16)
        diff = np.abs(tpl_bgr.astype(np.int16) - bg).sum(axis=2)
        ys, xs = np.where(diff > 30)
        if len(xs) > 0 and len(ys) > 0:
            y1 = max(0, int(ys.min()) - 4)
            y2 = min(th, int(ys.max()) + 5)
            x1 = max(0, int(xs.min()) - 4)
            x2 = min(tw, int(xs.max()) + 5)
            if (y2 - y1) >= 16 and (x2 - x1) >= 16:
                tpl_bgr = tpl_bgr[y1:y2, x1:x2]
        self.template_bgr = tpl_bgr

    def detect(self, screen_bgr: np.ndarray, threshold: float = 0.78) -> DetectionResult:
        """Return DetectionResult indicating whether the invalid banner is present."""
        scr_h, scr_w = screen_bgr.shape[:2]
        tpl_h, tpl_w = self.template_bgr.shape[:2]

        best_score = -1.0
        best_scale = 1.0
        best_box: tuple[int, int, int, int] | None = None

        for scale in self.SCALES:
            new_w = max(1, int(round(tpl_w * scale)))
            new_h = max(1, int(round(tpl_h * scale)))
            if new_w > scr_w or new_h > scr_h:
                continue

            if scale == 1.0:
                scaled_tpl = self.template_bgr
            else:
                interp = cv2.INTER_AREA if scale < 1.0 else cv2.INTER_LINEAR
                scaled_tpl = cv2.resize(self.template_bgr, (new_w, new_h), interpolation=interp)

            res = cv2.matchTemplate(screen_bgr, scaled_tpl, cv2.TM_CCOEFF_NORMED)
            _, max_val, _, max_loc = cv2.minMaxLoc(res)
            if max_val > best_score:
                best_score = float(max_val)
                best_scale = float(scale)
                best_box = (int(max_loc[0]), int(max_loc[1]), new_w, new_h)

        return DetectionResult(
            is_invalid=(best_score >= threshold),
            score=best_score,
            scale=best_scale,
            match_box=best_box,
        )


def play_found_alert() -> None:
    """Play an audible 3-tone alert when a valid phone number is found."""
    try:
        for freq in (880, 1100, 1320):
            winsound.Beep(freq, 180)
    except RuntimeError:
        pass
