"""Tkinter GUI tool: rent ViOTP numbers, paste into Windows app, check until valid."""

from __future__ import annotations

import csv
from datetime import datetime
import json
import os
from pathlib import Path
import re
import threading
import time
import tkinter as tk
from tkinter import filedialog, messagebox, scrolledtext, ttk
from typing import Callable

import cv2
import numpy as np
from PIL import Image, ImageTk
import requests

from adb_automation import (
    AdbController,
    AdbDevice,
    crop_bgr_region,
    find_default_adb_path,
)
from desktop_automation import (
    BannerDetector,
    DetectionResult,
    capture_screen_bgr,
    enable_dpi_awareness,
    get_cursor_pos,
    get_virtual_screen_bounds,
    is_failsafe_corner,
    is_running_as_admin,
    is_stop_key_pressed,
    paste_phone_and_check,
    play_found_alert,
    set_clipboard_text,
)
from viotp_client import TokenPool, ViOTPClient, ViOTPError, format_phone_with_zero

APP_DIR = Path(__file__).resolve().parent
ENV_PATH = APP_DIR / ".env"
CONFIG_PATH = APP_DIR / "config.json"
HISTORY_PATH = APP_DIR / "history.csv"
DEFAULT_TEMPLATE_PATH = APP_DIR / "assets" / "invalid_banner.png"
ADB_TEMPLATE_PATH = APP_DIR / "assets" / "invalid_banner_adb.png"
DEFAULT_TEST_PHONES = "0900000001, 0900000002"

FATAL_ERROR_CODES = {
    "invalid_token",
    "api_disabled",
    "api_not_supported",
    "service_closed",
    "invalid_carrier",
    "invalid_prefix",
}

RUNNING_STATUS_TEXT = "Đang chạy (F8 hoặc đưa chuột góc trên-trái để dừng)"
RUNNING_STATUS_ADB_TEXT = "Đang chạy ngầm ADB (F8 để dừng — dùng laptop bình thường)"


def decide_rent_error_action(
    err: ViOTPError,
    waiting_limit_sleep: float,
    low_balance_sleep: float,
) -> tuple[str, float, str]:
    """Decide whether a ViOTP rent error should pause/retry or stop the loop."""
    if err.code == "insufficient_balance":
        return (
            "wait",
            float(low_balance_sleep),
            f"Hết tiền ({err.detail}). Tạm dừng chờ hoàn tiền {low_balance_sleep / 60:.1f} phút ({low_balance_sleep:.0f}s) rồi thử lại...",
        )
    if err.code in FATAL_ERROR_CODES:
        return ("stop", 0.0, f"LỖI DỪNG TOOL [{err.code}]: {err.detail}")
    if err.code == "waiting_limit":
        return (
            "wait",
            float(waiting_limit_sleep),
            f"Chạm waiting_limit ({err.detail}). Các số bỏ qua tự hết hạn sau 4-7 phút. Nghỉ {waiting_limit_sleep:.0f}s...",
        )
    if err.code == "too_many_requests":
        wait_s = max(err.retry_after or 5.0, 5.0)
        return ("wait", wait_s, f"Rate limit (too_many_requests). Chờ {wait_s:.1f}s...")
    return ("wait", 5.0, f"Lỗi tạm thời [{err.code}]: {err.detail}. Thử lại sau 5s...")


def parse_test_phones(raw: str) -> list[str]:
    """Parse comma/newline/semicolon-separated test phone numbers normalized with leading 0."""
    tokens = re.split(r"[\s,;]+", raw.strip())
    return [format_phone_with_zero(tok, "VN") for tok in tokens if tok.strip()]


def evaluate_test_phones(
    phones: list[str],
    check_one: Callable[[str], DetectionResult | None],
) -> str | None:
    """Run check_one over test phones in order and return the first valid phone."""
    for phone in phones:
        res = check_one(phone)
        if res is None:
            return None

        if not res.is_invalid:
            return phone
    return None



def parse_api_tokens(raw: str) -> list[str]:
    """Parse newline/comma/semicolon-separated API tokens, ignoring comments and duplicates."""
    tokens: list[str] = []
    seen: set[str] = set()
    for raw_line in raw.splitlines():
        line = raw_line.strip()
        if not line or line.startswith("#"):
            continue
        for part in re.split(r"[,;]+", line):
            tok = part.strip()
            if tok and tok not in seen:
                seen.add(tok)
                tokens.append(tok)
    return tokens


def _strip_env_quotes(val: str) -> str:
    cleaned = val.strip()
    if len(cleaned) >= 2 and cleaned[0] == cleaned[-1] and cleaned[0] in ('"', "'"):
        cleaned = cleaned[1:-1].strip()
    return cleaned


def load_env_tokens(env_path: Path = ENV_PATH) -> list[str]:
    """Load one or more ViOTP API tokens from .env (VIOTP_API_TOKENS / VIOTP_API_TOKEN) or os.environ."""
    env_map: dict[str, str] = {}
    if env_path.exists():
        for raw_line in env_path.read_text(encoding="utf-8").splitlines():
            line = raw_line.strip()
            if not line or line.startswith("#") or "=" not in line:
                continue
            key, val = line.split("=", 1)
            env_map[key.strip()] = _strip_env_quotes(val)

    for key in ("VIOTP_API_TOKENS", "VIOTP_API_TOKEN"):
        if env_map.get(key):
            return parse_api_tokens(env_map[key])
    for key in ("VIOTP_API_TOKENS", "VIOTP_API_TOKEN"):
        os_val = os.environ.get(key, "").strip()
        if os_val:
            return parse_api_tokens(os_val)
    return []


def load_env_token(env_path: Path = ENV_PATH) -> str:
    """Load primary VIOTP_API_TOKEN from .env file first, falling back to process env."""
    tokens = load_env_tokens(env_path)
    return tokens[0] if tokens else ""


def _upsert_env_keys(updates: dict[str, str], env_path: Path) -> None:
    lines = env_path.read_text(encoding="utf-8").splitlines() if env_path.exists() else []
    updated: list[str] = []
    seen_keys: set[str] = set()
    for raw_line in lines:
        stripped = raw_line.strip()
        if not stripped.startswith("#") and "=" in stripped:
            key, _ = stripped.split("=", 1)
            k = key.strip()
            if k in updates:
                updated.append(f"{k}={updates[k]}")
                seen_keys.add(k)
                continue
        updated.append(raw_line)
    if not updated:
        updated.append("# ViOTP API Token (32 ky tu)")
    for k, v in updates.items():
        if k not in seen_keys:
            updated.append(f"{k}={v}")
    env_path.write_text("\n".join(updated) + "\n", encoding="utf-8")


def save_env_token(token: str, env_path: Path = ENV_PATH) -> None:
    """Persist single VIOTP_API_TOKEN into .env while preserving comments and other keys."""
    _upsert_env_keys({"VIOTP_API_TOKEN": token.strip()}, env_path)


def save_env_tokens(tokens: list[str], env_path: Path = ENV_PATH) -> None:
    """Persist multiple ViOTP API tokens into .env (VIOTP_API_TOKEN & VIOTP_API_TOKENS)."""
    cleaned = parse_api_tokens("\n".join(tokens))
    primary = cleaned[0] if cleaned else ""
    joined = ",".join(cleaned)
    _upsert_env_keys(
        {"VIOTP_API_TOKEN": primary, "VIOTP_API_TOKENS": joined},
        env_path,
    )

class ScreenPickerOverlay(tk.Toplevel):
    """Full virtual-screen translucent overlay for picking a point or dragging an ROI."""

    def __init__(
        self,
        master: tk.Tk,
        mode: str,
        prompt: str,
        on_done: Callable[[tuple[int, ...] | None], None],
    ) -> None:
        super().__init__(master)
        self.mode = mode
        self.on_done = on_done
        self._start: tuple[int, int] | None = None
        self._rect_id: int | None = None

        vx, vy, vw, vh = get_virtual_screen_bounds()
        self.vx = vx
        self.vy = vy

        self.overrideredirect(True)
        self.attributes("-topmost", True)
        self.attributes("-alpha", 0.25)
        self.configure(bg="black", cursor="crosshair")
        self.geometry(f"{vw}x{vh}+{vx}+{vy}")

        self.canvas = tk.Canvas(self, bg="black", highlightthickness=0, cursor="crosshair")
        self.canvas.pack(fill="both", expand=True)
        self.canvas.create_text(
            vw // 2,
            40,
            text=f"{prompt}  (Nhấn ESC để hủy)",
            fill="#00FF99",
            font=("Segoe UI", 14, "bold"),
        )

        self.bind("<Escape>", self._cancel)
        self.canvas.bind("<ButtonPress-1>", self._on_press)
        if mode == "region":
            self.canvas.bind("<B1-Motion>", self._on_drag)
            self.canvas.bind("<ButtonRelease-1>", self._on_release)

        self.focus_force()
        self.grab_set()

    def _cancel(self, _event: tk.Event | None = None) -> None:
        self.grab_release()
        self.destroy()
        self.on_done(None)

    def _on_press(self, event: tk.Event) -> None:
        px, py = get_cursor_pos()
        if self.mode == "point":
            self.grab_release()
            self.destroy()
            self.on_done((px, py))
            return

        self._start = (px, py)
        cx, cy = event.x, event.y
        if self._rect_id is not None:
            self.canvas.delete(self._rect_id)
        self._rect_id = self.canvas.create_rectangle(
            cx, cy, cx, cy, outline="#FF2E2E", width=3
        )
        self._canvas_start = (cx, cy)

    def _on_drag(self, event: tk.Event) -> None:
        if self._rect_id is None:
            return
        x0, y0 = self._canvas_start
        self.canvas.coords(self._rect_id, x0, y0, event.x, event.y)

    def _on_release(self, _event: tk.Event) -> None:
        if self._start is None:
            return
        ex, ey = get_cursor_pos()
        sx, sy = self._start
        x1, x2 = min(sx, ex), max(sx, ex)
        y1, y2 = min(sy, ey), max(sy, ey)
        self.grab_release()
        self.destroy()
        if (x2 - x1) < 10 or (y2 - y1) < 10:
            messagebox.showwarning("Vùng quá nhỏ", "Vui lòng kéo chọn vùng tối thiểu 10x10 pixel.")
            self.on_done(None)
            return
        self.on_done((x1, y1, x2, y2))


class AdbScreenPickerDialog(tk.Toplevel):
    """Pick a point or drag an ROI directly on an Android ADB screenshot."""

    def __init__(
        self,
        master: tk.Tk,
        screen_bgr: np.ndarray,
        mode: str,
        prompt: str,
        on_done: Callable[[tuple[int, ...] | None], None],
    ) -> None:
        super().__init__(master)
        self.mode = mode
        self.on_done = on_done
        self._start: tuple[int, int] | None = None
        self._rect_id: int | None = None

        src_h, src_w = screen_bgr.shape[:2]
        self.src_w = src_w
        self.src_h = src_h
        self.scale = min(1.0, 900.0 / max(1, src_w), 720.0 / max(1, src_h))
        disp_w = max(1, int(round(src_w * self.scale)))
        disp_h = max(1, int(round(src_h * self.scale)))

        rgb = cv2.cvtColor(screen_bgr, cv2.COLOR_BGR2RGB)
        pil_img = Image.fromarray(rgb)
        if self.scale < 1.0:
            pil_img = pil_img.resize((disp_w, disp_h), Image.Resampling.LANCZOS)
        self._photo = ImageTk.PhotoImage(pil_img)

        self.title(f"Chọn trên màn hình Android ({src_w}x{src_h})")
        self.resizable(False, False)
        self.attributes("-topmost", True)

        ttk.Label(
            self,
            text=f"{prompt}  (ESC để hủy)",
            font=("Segoe UI", 10, "bold"),
            padding=(8, 6),
        ).pack(fill="x")

        self.canvas = tk.Canvas(
            self, width=disp_w, height=disp_h, cursor="crosshair", highlightthickness=0
        )
        self.canvas.pack()
        self.canvas.create_image(0, 0, anchor="nw", image=self._photo)

        self.bind("<Escape>", self._cancel)
        self.protocol("WM_DELETE_WINDOW", self._cancel)
        self.canvas.bind("<ButtonPress-1>", self._on_press)
        if mode == "region":
            self.canvas.bind("<B1-Motion>", self._on_drag)
            self.canvas.bind("<ButtonRelease-1>", self._on_release)

        self.focus_force()
        self.grab_set()

    def _to_android_xy(self, dx: int, dy: int) -> tuple[int, int]:
        ax = int(round(dx / self.scale))
        ay = int(round(dy / self.scale))
        return (
            max(0, min(self.src_w - 1, ax)),
            max(0, min(self.src_h - 1, ay)),
        )

    def _cancel(self, _event: tk.Event | None = None) -> None:
        self.grab_release()
        self.destroy()
        self.on_done(None)

    def _on_press(self, event: tk.Event) -> None:
        if self.mode == "point":
            ax, ay = self._to_android_xy(event.x, event.y)
            self.grab_release()
            self.destroy()
            self.on_done((ax, ay))
            return

        self._start = (event.x, event.y)
        if self._rect_id is not None:
            self.canvas.delete(self._rect_id)
        self._rect_id = self.canvas.create_rectangle(
            event.x, event.y, event.x, event.y, outline="#FF2E2E", width=3
        )

    def _on_drag(self, event: tk.Event) -> None:
        if self._rect_id is None or self._start is None:
            return
        self.canvas.coords(self._rect_id, self._start[0], self._start[1], event.x, event.y)

    def _on_release(self, event: tk.Event) -> None:
        if self._start is None:
            return
        x1, y1 = self._to_android_xy(self._start[0], self._start[1])
        x2, y2 = self._to_android_xy(event.x, event.y)
        ax1, ax2 = min(x1, x2), max(x1, x2)
        ay1, ay2 = min(y1, y2), max(y1, y2)
        self.grab_release()
        self.destroy()
        if (ax2 - ax1) < 10 or (ay2 - ay1) < 10:
            messagebox.showwarning("Vùng quá nhỏ", "Vui lòng kéo chọn vùng tối thiểu 10x10 pixel.")
            self.on_done(None)
            return
        self.on_done((ax1, ay1, ax2, ay2))


class App(tk.Tk):
    """Main desktop automation GUI for ViOTP phone verification."""

    def __init__(self) -> None:
        super().__init__()
        self.title("ViOTP Auto Check SĐT")
        self.geometry("860x850")
        self.minsize(780, 750)

        self._stop_event = threading.Event()
        self._worker_thread: threading.Thread | None = None
        self._services: list[dict] = []
        self._adb_devices: list[AdbDevice] = []
        self._attempts = 0
        self._last_valid_rental_id: int | None = None
        self._last_valid_token: str = ""
        self._active_coord_mode = "desktop"
        self._desktop_coords: dict = {
            "phone_x": "0",
            "phone_y": "0",
            "check_x": "0",
            "check_y": "0",
            "use_check_click": False,
            "roi": None,
        }
        self._adb_coords: dict = {
            "phone_x": "0",
            "phone_y": "0",
            "check_x": "0",
            "check_y": "0",
            "use_check_click": False,
            "roi": None,
        }

        self._build_vars()
        self._build_ui()
        self._load_config()
        self._apply_mode_ui_state()
        self._update_template_label()
        if self.var_mode.get() == "desktop" and not is_running_as_admin():
            self._log(
                "Lưu ý: Tool đang chạy quyền thường. Nếu dùng với LDPlayer/giả lập chế độ Desktop, hãy chạy bằng run_admin.bat — hoặc chuyển sang chế độ 'ADB (Chạy ngầm)' để vừa chạy vừa dùng laptop."
            )
        self.protocol("WM_DELETE_WINDOW", self._on_close)

    def _build_vars(self) -> None:
        self.var_token_count = tk.StringVar(value="0 API")
        self.var_service_display = tk.StringVar()
        self.var_service_id = tk.StringVar(value="1")
        self.var_carriers = tk.StringVar()
        self.var_include_prefixes = tk.StringVar()
        self.var_exclude_prefixes = tk.StringVar()

        self.var_mode = tk.StringVar(value="desktop")
        self.var_adb_path = tk.StringVar(value=find_default_adb_path())
        self.var_adb_serial = tk.StringVar()
        self.var_adb_port = tk.StringVar(value="5044")
        self.var_adb_device_display = tk.StringVar()

        self.var_phone_x = tk.StringVar(value="0")
        self.var_phone_y = tk.StringVar(value="0")
        self.var_check_x = tk.StringVar(value="0")
        self.var_check_y = tk.StringVar(value="0")
        self.var_use_check_click = tk.BooleanVar(value=False)
        self.roi: list[int] | None = None
        self.var_roi_text = tk.StringVar(value="Toàn màn hình")
        self.var_template_status = tk.StringVar()

        self.var_wait_after_click = tk.StringVar(value="2.5")
        self.var_min_rent_interval = tk.StringVar(value="3.2")
        self.var_waiting_limit_sleep = tk.StringVar(value="15")
        self.var_low_balance_wait_min = tk.StringVar(value="7")
        self.var_threshold = tk.StringVar(value="0.78")
        self.var_use_typing = tk.BooleanVar(value=False)
        self.var_test_phones = tk.StringVar(value=DEFAULT_TEST_PHONES)

        self.var_balance = tk.StringVar(value="Số dư: --")
        self.var_attempts = tk.StringVar(value="Đã thử: 0")
        self.var_status = tk.StringVar(value="Trạng thái: Sẵn sàng")
        self.var_valid_phone = tk.StringVar(value="--")
        self.var_valid_id = tk.StringVar(value="--")

    def _build_ui(self) -> None:
        pad = {"padx": 8, "pady": 4}
        container = ttk.Frame(self, padding=10)
        container.pack(fill="both", expand=True)

        # --- Khung 1: Kết nối ViOTP ---
        f_api = ttk.LabelFrame(container, text="1. Kết nối ViOTP", padding=8)
        f_api.pack(fill="x", **pad)
        f_api.columnconfigure(1, weight=1)

        ttk.Label(f_api, text="API Token\n(mỗi dòng 1 key):").grid(
            row=0, column=0, sticky="nw", padx=4, pady=3
        )
        tok_frame = ttk.Frame(f_api)
        tok_frame.grid(row=0, column=1, columnspan=3, sticky="ew", padx=4, pady=3)
        tok_frame.columnconfigure(0, weight=1)
        self.txt_tokens = scrolledtext.ScrolledText(
            tok_frame, height=3, font=("Consolas", 9), wrap="none"
        )
        self.txt_tokens.grid(row=0, column=0, sticky="ew")
        self.txt_tokens.bind("<KeyRelease>", lambda _e: self._update_token_count())

        tok_right = ttk.Frame(tok_frame)
        tok_right.grid(row=0, column=1, padx=(6, 0), sticky="n")
        self.btn_load_services = ttk.Button(
            tok_right, text="Tải dịch vụ & Số dư", command=self._on_load_services
        )
        self.btn_load_services.pack(fill="x")
        ttk.Label(tok_right, textvariable=self.var_token_count, font=("Segoe UI", 8)).pack(
            pady=(4, 0)
        )

        ttk.Label(f_api, text="Dịch vụ:").grid(row=1, column=0, sticky="w", padx=4, pady=3)
        self.combo_service = ttk.Combobox(
            f_api, textvariable=self.var_service_display, state="readonly"
        )
        self.combo_service.grid(row=1, column=1, sticky="ew", padx=4, pady=3)
        self.combo_service.bind("<<ComboboxSelected>>", self._on_service_selected)

        ttk.Label(f_api, text="Service ID:").grid(row=1, column=2, sticky="e", padx=4, pady=3)
        ttk.Entry(f_api, textvariable=self.var_service_id, width=10).grid(
            row=1, column=3, sticky="w", padx=4, pady=3
        )

        ttk.Label(f_api, text="Nhà mạng (tuỳ chọn):").grid(
            row=2, column=0, sticky="w", padx=4, pady=3
        )
        ttk.Entry(f_api, textvariable=self.var_carriers).grid(
            row=2, column=1, sticky="ew", padx=4, pady=3
        )
        ttk.Label(f_api, text="VD: VIETTEL,VINAPHONE (trống = tất cả)").grid(
            row=2, column=2, columnspan=2, sticky="w", padx=4, pady=3
        )

        ttk.Label(f_api, text="Đầu số lấy:").grid(row=3, column=0, sticky="w", padx=4, pady=3)
        pref_frame = ttk.Frame(f_api)
        pref_frame.grid(row=3, column=1, columnspan=3, sticky="ew", padx=4, pady=3)
        pref_frame.columnconfigure(0, weight=1)
        pref_frame.columnconfigure(2, weight=1)
        ttk.Entry(pref_frame, textvariable=self.var_include_prefixes).grid(
            row=0, column=0, sticky="ew"
        )
        ttk.Label(pref_frame, text="Đầu số loại trừ:").grid(row=0, column=1, padx=(10, 4))
        ttk.Entry(pref_frame, textvariable=self.var_exclude_prefixes).grid(
            row=0, column=2, sticky="ew"
        )

        # --- Khung 2: Tọa độ & Nhận diện cửa sổ đích ---
        f_ui = ttk.LabelFrame(
            container, text="2. Chế độ điều khiển, Tọa độ & Nhận diện", padding=8
        )
        f_ui.pack(fill="x", **pad)
        f_ui.columnconfigure(5, weight=1)

        mode_row = ttk.Frame(f_ui)
        mode_row.grid(row=0, column=0, columnspan=6, sticky="ew", padx=4, pady=(0, 4))
        ttk.Label(mode_row, text="Chế độ:").pack(side="left", padx=(0, 8))
        ttk.Radiobutton(
            mode_row,
            text="Desktop (Click màn hình)",
            value="desktop",
            variable=self.var_mode,
            command=self._on_mode_changed,
        ).pack(side="left", padx=(0, 14))
        ttk.Radiobutton(
            mode_row,
            text="ADB (Chạy ngầm — vừa chạy vừa dùng laptop)",
            value="adb",
            variable=self.var_mode,
            command=self._on_mode_changed,
        ).pack(side="left")

        self.adb_frame = ttk.Frame(f_ui)
        self.adb_frame.grid(row=1, column=0, columnspan=6, sticky="ew", padx=4, pady=(0, 6))
        self.adb_frame.columnconfigure(1, weight=1)
        self.adb_frame.columnconfigure(4, weight=1)

        ttk.Label(self.adb_frame, text="adb.exe:").grid(row=0, column=0, sticky="w", padx=(0, 4))
        self.entry_adb_path = ttk.Entry(self.adb_frame, textvariable=self.var_adb_path)
        self.entry_adb_path.grid(row=0, column=1, sticky="ew")
        self.btn_browse_adb = ttk.Button(
            self.adb_frame, text="Chọn...", width=7, command=self._browse_adb_path
        )
        self.btn_browse_adb.grid(row=0, column=2, padx=(4, 10))

        ttk.Label(self.adb_frame, text="Thiết bị:").grid(row=0, column=3, sticky="w", padx=(0, 4))
        self.combo_adb_device = ttk.Combobox(
            self.adb_frame, textvariable=self.var_adb_device_display, state="readonly"
        )
        self.combo_adb_device.grid(row=0, column=4, sticky="ew")
        self.combo_adb_device.bind("<<ComboboxSelected>>", self._on_adb_device_selected)
        self.btn_scan_adb = ttk.Button(
            self.adb_frame, text="Quét thiết bị (5044/5037)", command=self._scan_adb_devices
        )
        self.btn_scan_adb.grid(row=0, column=5, padx=(6, 0))

        ttk.Label(f_ui, text="Ô nhập SĐT (X, Y):").grid(
            row=2, column=0, sticky="w", padx=4, pady=3
        )
        ttk.Entry(f_ui, textvariable=self.var_phone_x, width=7).grid(row=2, column=1, padx=2)
        ttk.Entry(f_ui, textvariable=self.var_phone_y, width=7).grid(row=2, column=2, padx=2)
        ttk.Button(
            f_ui,
            text="Chọn điểm",
            command=lambda: self._pick_point("phone"),
        ).grid(row=2, column=3, padx=6, sticky="w")

        ttk.Label(f_ui, text="Click Kiểm tra / ra ngoài (X, Y):").grid(
            row=3, column=0, sticky="w", padx=4, pady=3
        )
        ttk.Entry(f_ui, textvariable=self.var_check_x, width=7).grid(row=3, column=1, padx=2)
        ttk.Entry(f_ui, textvariable=self.var_check_y, width=7).grid(row=3, column=2, padx=2)
        check_btns = ttk.Frame(f_ui)
        check_btns.grid(row=3, column=3, sticky="w", padx=6)
        ttk.Button(
            check_btns,
            text="Chọn điểm",
            command=lambda: self._pick_point("check"),
        ).pack(side="left")
        ttk.Checkbutton(
            check_btns,
            text="Bật click này",
            variable=self.var_use_check_click,
        ).pack(side="left", padx=(6, 0))

        ttk.Button(f_ui, text="Test dán thử SĐT", command=self._test_paste).grid(
            row=2, column=4, rowspan=2, padx=8, sticky="ns"
        )

        ttk.Label(f_ui, text="Vùng kết quả (ROI):").grid(
            row=4, column=0, sticky="w", padx=4, pady=3
        )
        ttk.Label(f_ui, textvariable=self.var_roi_text).grid(
            row=4, column=1, columnspan=2, sticky="w", padx=4
        )
        roi_btns = ttk.Frame(f_ui)
        roi_btns.grid(row=4, column=3, columnspan=3, sticky="w", padx=4, pady=3)
        ttk.Button(roi_btns, text="Khoanh vùng", command=self._pick_roi).pack(
            side="left", padx=(0, 6)
        )
        ttk.Button(
            roi_btns,
            text="Xóa vùng (quét toàn màn hình)",
            command=self._clear_roi,
        ).pack(side="left")

        ttk.Label(f_ui, text="Ảnh mẫu báo lỗi:").grid(
            row=5, column=0, sticky="w", padx=4, pady=3
        )
        ttk.Label(f_ui, textvariable=self.var_template_status).grid(
            row=5, column=1, columnspan=2, sticky="w", padx=4
        )
        tpl_btns = ttk.Frame(f_ui)
        tpl_btns.grid(row=5, column=3, columnspan=3, sticky="w", padx=4, pady=3)
        ttk.Button(
            tpl_btns, text="Chụp lại ảnh mẫu lỗi", command=self._recapture_template
        ).pack(side="left", padx=(0, 6))
        ttk.Button(
            tpl_btns, text="Test nhận diện ngay", command=self._test_detect
        ).pack(side="left")

        # --- Khung 3: Tham số chạy ---
        f_cfg = ttk.LabelFrame(container, text="3. Tham số chạy", padding=8)
        f_cfg.pack(fill="x", **pad)

        ttk.Label(f_cfg, text="Chờ sau khi dán SĐT (s):").grid(
            row=0, column=0, sticky="w", padx=4, pady=3
        )
        ttk.Entry(f_cfg, textvariable=self.var_wait_after_click, width=7).grid(
            row=0, column=1, padx=4
        )

        ttk.Label(f_cfg, text="Nghỉ giữa 2 lần thuê (s):").grid(
            row=0, column=2, sticky="w", padx=(12, 4), pady=3
        )
        ttk.Entry(f_cfg, textvariable=self.var_min_rent_interval, width=7).grid(
            row=0, column=3, padx=4
        )

        ttk.Label(f_cfg, text="Chờ khi chạm waiting_limit (s):").grid(
            row=1, column=0, sticky="w", padx=4, pady=3
        )
        ttk.Entry(f_cfg, textvariable=self.var_waiting_limit_sleep, width=7).grid(
            row=1, column=1, padx=4
        )

        ttk.Label(f_cfg, text="Ngưỡng khớp lỗi (0-1):").grid(
            row=1, column=2, sticky="w", padx=(12, 4), pady=3
        )
        ttk.Entry(f_cfg, textvariable=self.var_threshold, width=7).grid(
            row=1, column=3, padx=4
        )

        ttk.Label(f_cfg, text="Chờ khi hết tiền (phút):").grid(
            row=2, column=0, sticky="w", padx=4, pady=3
        )
        ttk.Entry(f_cfg, textvariable=self.var_low_balance_wait_min, width=7).grid(
            row=2, column=1, padx=4
        )

        ttk.Checkbutton(
            f_cfg,
            text="Gõ từng số thay vì dán (Ctrl+V)",
            variable=self.var_use_typing,
        ).grid(row=0, column=4, rowspan=3, padx=(14, 4), sticky="w")

        # --- Khung 4: Điều khiển & Kết quả hợp lệ ---
        f_ctrl = ttk.LabelFrame(
            container, text="4. Điều khiển & Số hợp lệ tìm thấy", padding=8
        )
        f_ctrl.pack(fill="x", **pad)

        btn_row = ttk.Frame(f_ctrl)
        btn_row.pack(fill="x", pady=(0, 6))

        self.btn_start = tk.Button(
            btn_row,
            text="BẮT ĐẦU",
            bg="#15803D",
            fg="white",
            activebackground="#166534",
            activeforeground="white",
            font=("Segoe UI", 10, "bold"),
            width=14,
            command=self._start_loop,
        )
        self.btn_start.pack(side="left", padx=(0, 8))

        self.btn_stop = tk.Button(
            btn_row,
            text="DỪNG (F8)",
            bg="#B91C1C",
            fg="white",
            activebackground="#991B1B",
            activeforeground="white",
            font=("Segoe UI", 10, "bold"),
            width=14,
            state="disabled",
            command=self._stop_loop,
        )
        self.btn_stop.pack(side="left", padx=(0, 14))

        ttk.Label(btn_row, textvariable=self.var_balance, font=("Segoe UI", 9, "bold")).pack(
            side="left", padx=(0, 14)
        )
        ttk.Label(btn_row, textvariable=self.var_attempts).pack(side="left", padx=(0, 14))
        ttk.Label(btn_row, textvariable=self.var_status).pack(side="left")

        test_row = ttk.Frame(f_ctrl)
        test_row.pack(fill="x", pady=(0, 6))
        ttk.Label(test_row, text="Chạy thử (Không gọi API):").pack(side="left", padx=(0, 6))
        ttk.Entry(test_row, textvariable=self.var_test_phones).pack(
            side="left", fill="x", expand=True, padx=(0, 8)
        )
        self.btn_start_test = tk.Button(
            test_row,
            text="CHẠY THỬ (NO API)",
            bg="#1D4ED8",
            fg="white",
            activebackground="#1E40AF",
            activeforeground="white",
            font=("Segoe UI", 9, "bold"),
            width=18,
            command=self._start_test_loop,
        )
        self.btn_start_test.pack(side="left")

        found_row = ttk.Frame(f_ctrl)
        found_row.pack(fill="x")
        ttk.Label(found_row, text="Số hợp lệ tìm thấy:").pack(side="left", padx=(0, 6))
        ttk.Label(
            found_row,
            textvariable=self.var_valid_phone,
            font=("Consolas", 13, "bold"),
            foreground="#15803D",
        ).pack(side="left", padx=(0, 12))
        ttk.Label(found_row, text="Rental ID:").pack(side="left", padx=(0, 4))
        ttk.Label(found_row, textvariable=self.var_valid_id, font=("Consolas", 10)).pack(
            side="left", padx=(0, 12)
        )
        ttk.Button(found_row, text="Copy SĐT", command=self._copy_valid_phone).pack(
            side="left", padx=(0, 6)
        )
        ttk.Button(found_row, text="Kiểm tra OTP", command=self._check_valid_otp).pack(
            side="left"
        )

        # --- Khung 5: Nhật ký hoạt động ---
        f_log = ttk.LabelFrame(container, text="5. Nhật ký hoạt động", padding=8)
        f_log.pack(fill="both", expand=True, **pad)
        self.txt_log = scrolledtext.ScrolledText(
            f_log, height=12, state="disabled", font=("Consolas", 9)
        )
        self.txt_log.pack(fill="both", expand=True)

    # --- Helpers ---
    def _log(self, msg: str) -> None:
        ts = datetime.now().strftime("%H:%M:%S")
        line = f"[{ts}] {msg}\n"

        def _append() -> None:
            self.txt_log.configure(state="normal")
            self.txt_log.insert("end", line)
            self.txt_log.see("end")
            self.txt_log.configure(state="disabled")

        self.after(0, _append)

    def _get_tokens_from_ui(self) -> list[str]:
        return parse_api_tokens(self.txt_tokens.get("1.0", "end"))

    def _set_tokens_in_ui(self, tokens: list[str]) -> None:
        self.txt_tokens.delete("1.0", "end")
        if tokens:
            self.txt_tokens.insert("1.0", "\n".join(tokens))
        self._update_token_count()

    def _update_token_count(self) -> None:
        count = len(self._get_tokens_from_ui())
        self.var_token_count.set(f"{count} API")

    def _active_template_path(self) -> Path:
        if self.var_mode.get() == "adb" and ADB_TEMPLATE_PATH.exists():
            return ADB_TEMPLATE_PATH
        return DEFAULT_TEMPLATE_PATH

    def _update_template_label(self) -> None:
        tpl_path = self._active_template_path()
        if tpl_path.exists():
            self.var_template_status.set(f"Sẵn sàng ({tpl_path.name})")
        else:
            self.var_template_status.set("Chưa có ảnh mẫu!")

    def _sync_coords_to_store(self, mode: str) -> None:
        store = self._adb_coords if mode == "adb" else self._desktop_coords
        store["phone_x"] = self.var_phone_x.get().strip()
        store["phone_y"] = self.var_phone_y.get().strip()
        store["check_x"] = self.var_check_x.get().strip()
        store["check_y"] = self.var_check_y.get().strip()
        store["use_check_click"] = bool(self.var_use_check_click.get())
        store["roi"] = list(self.roi) if self.roi else None

    def _load_coords_from_store(self, mode: str) -> None:
        store = self._adb_coords if mode == "adb" else self._desktop_coords
        self.var_phone_x.set(str(store.get("phone_x", "0")))
        self.var_phone_y.set(str(store.get("phone_y", "0")))
        self.var_check_x.set(str(store.get("check_x", "0")))
        self.var_check_y.set(str(store.get("check_y", "0")))
        self.var_use_check_click.set(bool(store.get("use_check_click", False)))
        roi_val = store.get("roi")
        self.roi = list(roi_val) if isinstance(roi_val, list) and len(roi_val) == 4 else None
        self._update_roi_label()

    def _apply_mode_ui_state(self) -> None:
        is_adb = self.var_mode.get() == "adb"
        state = "normal" if is_adb else "disabled"
        self.entry_adb_path.configure(state=state)
        self.btn_browse_adb.configure(state=state)
        self.btn_scan_adb.configure(state=state)
        self.combo_adb_device.configure(state="readonly" if is_adb else "disabled")

    def _on_mode_changed(self) -> None:
        new_mode = self.var_mode.get()
        if new_mode != self._active_coord_mode:
            self._sync_coords_to_store(self._active_coord_mode)
            self._active_coord_mode = new_mode
            self._load_coords_from_store(new_mode)
        self._apply_mode_ui_state()
        self._update_template_label()
        self._save_config()
        if new_mode == "adb" and not self.var_adb_serial.get().strip():
            self._scan_adb_devices()

    def _browse_adb_path(self) -> None:
        chosen = filedialog.askopenfilename(
            title="Chọn file adb.exe",
            filetypes=[("ADB Executable", "adb.exe"), ("Executable", "*.exe"), ("All", "*.*")],
        )
        if chosen:
            self.var_adb_path.set(chosen)
            self._save_config()

    def _on_adb_device_selected(self, _event: tk.Event) -> None:
        idx = self.combo_adb_device.current()
        if 0 <= idx < len(self._adb_devices):
            dev = self._adb_devices[idx]
            self.var_adb_serial.set(dev.serial)
            self.var_adb_port.set(str(dev.port))
            self._save_config()

    def _scan_adb_devices(self) -> None:
        adb_path = self.var_adb_path.get().strip() or find_default_adb_path()
        self.var_adb_path.set(adb_path)
        self.btn_scan_adb.configure(state="disabled")
        self._log("Đang quét thiết bị ADB trên cổng 5044 (APKStart) và 5037 (LDPlayer/USB)...")

        def _task() -> None:
            devices = AdbController.discover_devices(adb_path)

            def _apply() -> None:
                self._adb_devices = devices
                labels = [d.label for d in devices]
                self.combo_adb_device["values"] = labels
                self._apply_mode_ui_state()
                if not devices:
                    self._log(
                        "Không thấy thiết bị ADB nào đang chạy. Hãy mở máy ảo APKStart (hoặc LDPlayer bật Gỡ lỗi ADB) rồi bấm Quét lại."
                    )
                    return

                cur_serial = self.var_adb_serial.get().strip()
                cur_port = self.var_adb_port.get().strip()
                match_idx = next(
                    (
                        i
                        for i, d in enumerate(devices)
                        if d.serial == cur_serial and str(d.port) == cur_port
                    ),
                    None,
                )
                if match_idx is None:
                    match_idx = next(
                        (i for i, d in enumerate(devices) if d.state == "device"), 0
                    )
                chosen = devices[match_idx]
                self.var_adb_device_display.set(chosen.label)
                self.var_adb_serial.set(chosen.serial)
                self.var_adb_port.set(str(chosen.port))
                self._save_config()
                self._log(f"Đã tìm thấy {len(devices)} thiết bị ADB. Đang chọn: {chosen.label}")

            self.after(0, _apply)

        threading.Thread(target=_task, daemon=True).start()

    def _build_adb_controller(self) -> AdbController | None:
        adb_path = self.var_adb_path.get().strip() or find_default_adb_path()
        serial = self.var_adb_serial.get().strip()
        if not serial:
            messagebox.showwarning(
                "Chưa chọn thiết bị ADB",
                "Hãy mở máy ảo Android rồi bấm 'Quét thiết bị (5044/5037)' để chọn thiết bị.",
            )
            return None
        try:
            port = int(self.var_adb_port.get().strip() or "5044")
        except ValueError:
            port = 5044
        return AdbController(adb_path=adb_path, serial=serial, server_port=port)

    def _update_roi_label(self) -> None:
        if self.roi and len(self.roi) == 4:
            x1, y1, x2, y2 = self.roi
            self.var_roi_text.set(f"({x1}, {y1}) -> ({x2}, {y2})")
        else:
            self.var_roi_text.set("Toàn màn hình")

    def _parse_csv_list(self, raw: str) -> list[str]:
        return [item.strip() for item in raw.split(",") if item.strip()]

    def _load_config(self) -> None:
        self._set_tokens_in_ui(load_env_tokens())
        if not CONFIG_PATH.exists():
            return
        try:
            cfg = json.loads(CONFIG_PATH.read_text(encoding="utf-8"))
        except Exception as exc:
            self._log(f"Không đọc được config.json: {exc}")
            return

        self.var_service_id.set(str(cfg.get("service_id", "1")))
        self.var_carriers.set(str(cfg.get("carriers", "")))
        self.var_include_prefixes.set(str(cfg.get("include_prefixes", "")))
        self.var_exclude_prefixes.set(str(cfg.get("exclude_prefixes", "")))

        self._desktop_coords = {
            "phone_x": str(cfg.get("phone_x", "0")),
            "phone_y": str(cfg.get("phone_y", "0")),
            "check_x": str(cfg.get("check_x", "0")),
            "check_y": str(cfg.get("check_y", "0")),
            "use_check_click": bool(cfg.get("use_check_click", False)),
            "roi": cfg.get("roi"),
        }
        self._adb_coords = {
            "phone_x": str(cfg.get("adb_phone_x", "0")),
            "phone_y": str(cfg.get("adb_phone_y", "0")),
            "check_x": str(cfg.get("adb_check_x", "0")),
            "check_y": str(cfg.get("adb_check_y", "0")),
            "use_check_click": bool(cfg.get("adb_use_check_click", False)),
            "roi": cfg.get("adb_roi"),
        }

        mode = str(cfg.get("mode", "desktop"))
        if mode not in ("desktop", "adb"):
            mode = "desktop"
        self.var_mode.set(mode)
        self._active_coord_mode = mode
        self._load_coords_from_store(mode)

        if cfg.get("adb_path"):
            self.var_adb_path.set(str(cfg.get("adb_path")))
        self.var_adb_serial.set(str(cfg.get("adb_serial", "")))
        self.var_adb_port.set(str(cfg.get("adb_port", "5044")))
        if self.var_adb_serial.get():
            self.var_adb_device_display.set(
                f"{self.var_adb_serial.get()} | port {self.var_adb_port.get()}"
            )

        self.var_wait_after_click.set(str(cfg.get("wait_after_click", "2.5")))
        self.var_min_rent_interval.set(str(cfg.get("min_rent_interval", "3.2")))
        self.var_waiting_limit_sleep.set(str(cfg.get("waiting_limit_sleep", "15.0")))
        self.var_low_balance_wait_min.set(str(cfg.get("low_balance_wait_minutes", "7")))
        self.var_threshold.set(str(cfg.get("threshold", "0.78")))
        self.var_use_typing.set(bool(cfg.get("use_typing", False)))
        self.var_test_phones.set(str(cfg.get("test_phones", DEFAULT_TEST_PHONES)))

    def _save_config(self) -> None:
        save_env_tokens(self._get_tokens_from_ui())
        self._sync_coords_to_store(self.var_mode.get())
        cfg = {
            "mode": self.var_mode.get(),
            "adb_path": self.var_adb_path.get().strip(),
            "adb_serial": self.var_adb_serial.get().strip(),
            "adb_port": self.var_adb_port.get().strip(),
            "service_id": self.var_service_id.get().strip(),
            "carriers": self.var_carriers.get().strip(),
            "include_prefixes": self.var_include_prefixes.get().strip(),
            "exclude_prefixes": self.var_exclude_prefixes.get().strip(),
            "phone_x": self._desktop_coords["phone_x"],
            "phone_y": self._desktop_coords["phone_y"],
            "check_x": self._desktop_coords["check_x"],
            "check_y": self._desktop_coords["check_y"],
            "use_check_click": self._desktop_coords["use_check_click"],
            "roi": self._desktop_coords["roi"],
            "adb_phone_x": self._adb_coords["phone_x"],
            "adb_phone_y": self._adb_coords["phone_y"],
            "adb_check_x": self._adb_coords["check_x"],
            "adb_check_y": self._adb_coords["check_y"],
            "adb_use_check_click": self._adb_coords["use_check_click"],
            "adb_roi": self._adb_coords["roi"],
            "wait_after_click": self.var_wait_after_click.get().strip(),
            "min_rent_interval": self.var_min_rent_interval.get().strip(),
            "waiting_limit_sleep": self.var_waiting_limit_sleep.get().strip(),
            "low_balance_wait_minutes": self.var_low_balance_wait_min.get().strip(),
            "threshold": self.var_threshold.get().strip(),
            "use_typing": bool(self.var_use_typing.get()),
            "test_phones": self.var_test_phones.get().strip(),
        }
        try:
            CONFIG_PATH.write_text(
                json.dumps(cfg, ensure_ascii=False, indent=2), encoding="utf-8"
            )
        except Exception as exc:
            self._log(f"Không lưu được config.json: {exc}")

    def _append_history(
        self,
        rental_id: int | str,
        phone: str,
        balance: int | str,
        score: float | str,
        result: str,
        note: str = "",
    ) -> None:
        write_header = not HISTORY_PATH.exists()
        with HISTORY_PATH.open("a", newline="", encoding="utf-8-sig") as f:
            writer = csv.writer(f)
            if write_header:
                writer.writerow(
                    ["timestamp", "rental_id", "phone", "balance", "match_score", "result", "note"]
                )
            writer.writerow(
                [
                    datetime.now().isoformat(timespec="seconds"),
                    rental_id,
                    phone,
                    balance,
                    f"{score:.3f}" if isinstance(score, float) else score,
                    result,
                    note,
                ]
            )

    # --- Actions ---
    def _on_load_services(self) -> None:
        tokens = self._get_tokens_from_ui()
        if not tokens:
            messagebox.showwarning("Thiếu Token", "Vui lòng nhập ít nhất 1 API Token ViOTP.")
            return
        self.btn_load_services.configure(state="disabled")
        self._log(f"Đang tải danh sách dịch vụ và kiểm tra số dư cho {len(tokens)} API...")

        def _task() -> None:
            total_balance = 0
            ok_count = 0
            services: list[dict] | None = None
            last_err = ""

            for idx, tok in enumerate(tokens, start=1):
                masked = f"#{idx} ({tok[:4]}...{tok[-4:]})" if len(tok) >= 10 else f"#{idx}"
                try:
                    client = ViOTPClient(tok)
                    bal = client.get_balance()
                    total_balance += bal
                    ok_count += 1
                    self._log(f"  API {masked}: dư {bal:,}đ")
                    if services is None:
                        services = sorted(
                            client.get_services(), key=lambda s: str(s.get("name", "")).lower()
                        )
                except Exception as exc:
                    last_err = str(exc)
                    self._log(f"  API {masked} lỗi: {last_err}")

            if ok_count == 0 or services is None:
                def _fail() -> None:
                    self.btn_load_services.configure(state="normal")
                    messagebox.showerror("Lỗi ViOTP", last_err or "Không kết nối được API nào.")

                self.after(0, _fail)
                return

            loaded_services = services

            def _apply() -> None:
                self._services = loaded_services
                items = [
                    f"{s['id']} - {s['name']} ({int(s['price']):,}đ)" for s in loaded_services
                ]
                self.combo_service["values"] = items
                cur_id = self.var_service_id.get().strip()
                matched = next(
                    (
                        f"{s['id']} - {s['name']} ({int(s['price']):,}đ)"
                        for s in loaded_services
                        if str(s["id"]) == cur_id
                    ),
                    None,
                )
                if matched:
                    self.var_service_display.set(matched)
                elif items:
                    self.var_service_display.set(items[0])
                    self.var_service_id.set(str(loaded_services[0]["id"]))
                self.var_balance.set(
                    f"Số dư: {total_balance:,}đ ({ok_count}/{len(tokens)} API)"
                )
                self.btn_load_services.configure(state="normal")
                self._save_config()
                self._log(
                    f"Đã tải {len(loaded_services)} dịch vụ. Tổng số dư ({ok_count}/{len(tokens)} API): {total_balance:,}đ"
                )

            self.after(0, _apply)

        threading.Thread(target=_task, daemon=True).start()

    def _on_service_selected(self, _event: tk.Event) -> None:
        val = self.var_service_display.get()
        if " - " in val:
            self.var_service_id.set(val.split(" - ", 1)[0].strip())

    def _open_adb_picker(
        self,
        mode: str,
        prompt: str,
        on_done: Callable[[tuple[int, ...] | None, np.ndarray | None], None],
    ) -> None:
        ctrl = self._build_adb_controller()
        if ctrl is None:
            return
        self._log("Đang chụp màn hình Android qua ADB...")

        def _task() -> None:
            try:
                bgr = ctrl.screencap_bgr()
                self.after(
                    0,
                    lambda: AdbScreenPickerDialog(
                        self, bgr, mode, prompt, lambda res: on_done(res, bgr)
                    ),
                )
            except Exception as exc:
                err_msg = str(exc)
                self._log(f"Lỗi chụp màn hình ADB: {err_msg}")
                self.after(0, lambda: messagebox.showerror("Lỗi ADB", err_msg))

        threading.Thread(target=_task, daemon=True).start()

    def _pick_point(self, target: str) -> None:
        prompt = (
            "Click vào Ô NHẬP SĐT trên cửa sổ đích"
            if target == "phone"
            else "Click vào điểm kiểm tra / ra ngoài trên cửa sổ đích"
        )

        def _apply(res: tuple[int, ...] | None) -> None:
            if res and len(res) == 2:
                x, y = res
                if target == "phone":
                    self.var_phone_x.set(str(x))
                    self.var_phone_y.set(str(y))
                    self._log(f"Đã chọn tọa độ Ô nhập SĐT ({self.var_mode.get().upper()}): ({x}, {y})")
                else:
                    self.var_check_x.set(str(x))
                    self.var_check_y.set(str(y))
                    self.var_use_check_click.set(True)
                    self._log(
                        f"Đã chọn tọa độ click kiểm tra ({self.var_mode.get().upper()}): ({x}, {y})"
                    )
                self._save_config()

        if self.var_mode.get() == "adb":
            self._open_adb_picker("point", prompt, lambda res, _bgr: _apply(res))
            return

        self.withdraw()
        self.update_idletasks()
        time.sleep(0.2)

        def _done(res: tuple[int, ...] | None) -> None:
            self.deiconify()
            self.lift()
            _apply(res)

        ScreenPickerOverlay(self, "point", prompt, _done)

    def _pick_roi(self) -> None:
        if self.var_mode.get() == "adb":
            def _adb_done(res: tuple[int, ...] | None, _bgr: np.ndarray | None) -> None:
                if res and len(res) == 4:
                    self.roi = list(res)
                    self._update_roi_label()
                    self._save_config()
                    self._log(f"Đã đặt vùng ROI kết quả (ADB): {self.roi}")

            self._open_adb_picker(
                "region", "Kéo chuột khoanh vùng nơi hiện thông báo kết quả", _adb_done
            )
            return

        self.withdraw()
        self.update_idletasks()
        time.sleep(0.2)

        def _done(res: tuple[int, ...] | None) -> None:
            self.deiconify()
            self.lift()
            if res and len(res) == 4:
                self.roi = list(res)
                self._update_roi_label()
                self._save_config()
                self._log(f"Đã đặt vùng ROI kết quả: {self.roi}")

        ScreenPickerOverlay(
            self, "region", "Kéo chuột khoanh vùng nơi hiện thông báo kết quả", _done
        )

    def _clear_roi(self) -> None:
        self.roi = None
        self._update_roi_label()
        self._save_config()
        self._log("Đã chuyển sang quét toàn màn hình.")

    def _recapture_template(self) -> None:
        if self.var_mode.get() == "adb":
            def _adb_done(res: tuple[int, ...] | None, bgr: np.ndarray | None) -> None:
                if res and len(res) == 4 and bgr is not None:
                    x1, y1, x2, y2 = res
                    crop = bgr[y1:y2, x1:x2]
                    ADB_TEMPLATE_PATH.parent.mkdir(parents=True, exist_ok=True)
                    rgb = cv2.cvtColor(crop, cv2.COLOR_BGR2RGB)
                    Image.fromarray(rgb).save(ADB_TEMPLATE_PATH)
                    self._update_template_label()
                    self._log(f"Đã lưu ảnh mẫu ADB mới: {ADB_TEMPLATE_PATH}")

            self._open_adb_picker(
                "region",
                "Kéo chuột khoanh đúng khung thông báo 'Không tìm thấy người dùng'",
                _adb_done,
            )
            return

        self.withdraw()
        self.update_idletasks()
        time.sleep(0.2)

        def _done(res: tuple[int, ...] | None) -> None:
            if res and len(res) == 4:
                time.sleep(0.2)
                try:
                    bgr = capture_screen_bgr(tuple(res))  # type: ignore[arg-type]
                    DEFAULT_TEMPLATE_PATH.parent.mkdir(parents=True, exist_ok=True)
                    rgb = cv2.cvtColor(bgr, cv2.COLOR_BGR2RGB)
                    Image.fromarray(rgb).save(DEFAULT_TEMPLATE_PATH)
                    self._update_template_label()
                    self._log(f"Đã lưu ảnh mẫu mới: {DEFAULT_TEMPLATE_PATH}")
                except Exception as exc:
                    self._log(f"Lỗi chụp lại ảnh mẫu: {exc}")
            self.deiconify()
            self.lift()

        ScreenPickerOverlay(
            self, "region", "Kéo chuột khoanh đúng khung thông báo 'Không tìm thấy người dùng'", _done
        )

    def _test_detect(self) -> None:
        tpl_path = self._active_template_path()
        if not tpl_path.exists():
            messagebox.showwarning("Thiếu ảnh mẫu", "Không tìm thấy ảnh mẫu báo lỗi.")
            return
        try:
            threshold = float(self.var_threshold.get())
        except ValueError:
            messagebox.showwarning("Sai tham số", "Ngưỡng khớp lỗi phải là số (vd 0.78).")
            return

        region = tuple(self.roi) if self.roi and len(self.roi) == 4 else None
        if self.var_mode.get() == "adb":
            ctrl = self._build_adb_controller()
            if ctrl is None:
                return
            self._log("Đang chụp và kiểm tra nhận diện qua ADB...")

            def _task() -> None:
                try:
                    scr = crop_bgr_region(ctrl.screencap_bgr(), region, pad=40)  # type: ignore[arg-type]
                    res = BannerDetector(tpl_path).detect(scr, threshold=threshold)
                    verdict = (
                        "KHÔNG HỢP LỆ (phát hiện banner lỗi)"
                        if res.is_invalid
                        else "HỢP LỆ (không thấy banner lỗi)"
                    )
                    msg = (
                        f"Kết quả: {verdict}\n"
                        f"Score: {res.score:.3f} (ngưỡng: {threshold:.2f}, scale: {res.scale:.2f})"
                    )
                    self._log(
                        f"Test nhận diện ADB -> {verdict} | score={res.score:.3f}, scale={res.scale:.2f}"
                    )
                    self.after(0, lambda: messagebox.showinfo("Test nhận diện (ADB)", msg))
                except Exception as exc:
                    err_msg = str(exc)
                    self._log(f"Lỗi test nhận diện ADB: {err_msg}")
                    self.after(0, lambda: messagebox.showerror("Lỗi ADB", err_msg))

            threading.Thread(target=_task, daemon=True).start()
            return

        self.withdraw()
        self.update_idletasks()
        time.sleep(0.25)
        try:
            scr = capture_screen_bgr(region, pad=40)  # type: ignore[arg-type]
            detector = BannerDetector(tpl_path)
            res = detector.detect(scr, threshold=threshold)
        except Exception as exc:
            self.deiconify()
            self.lift()
            self._log(f"Lỗi test nhận diện: {exc}")
            messagebox.showerror("Lỗi nhận diện", str(exc))
            return

        self.deiconify()
        self.lift()
        verdict = "KHÔNG HỢP LỆ (phát hiện banner lỗi)" if res.is_invalid else "HỢP LỆ (không thấy banner lỗi)"
        msg = f"Kết quả: {verdict}\nScore: {res.score:.3f} (ngưỡng: {threshold:.2f}, scale: {res.scale:.2f})"
        self._log(f"Test nhận diện -> {verdict} | score={res.score:.3f}, scale={res.scale:.2f}")
        messagebox.showinfo("Test nhận diện", msg)

    def _test_paste(self) -> None:
        try:
            px, py = int(self.var_phone_x.get()), int(self.var_phone_y.get())
            cx, cy = int(self.var_check_x.get()), int(self.var_check_y.get())
        except ValueError:
            messagebox.showwarning("Sai tọa độ", "Tọa độ X, Y phải là số nguyên.")
            return
        if px == 0 and py == 0:
            messagebox.showwarning("Chưa chọn tọa độ", "Vui lòng chọn tọa độ Ô nhập SĐT.")
            return
        use_check_click = bool(self.var_use_check_click.get())
        if use_check_click and (cx == 0 and cy == 0):
            messagebox.showwarning(
                "Chưa chọn tọa độ",
                "Bạn đang bật click Kiểm tra / ra ngoài nhưng chưa chọn tọa độ.",
            )
            return

        check_pos = (cx, cy) if use_check_click else None
        if self.var_mode.get() == "adb":
            ctrl = self._build_adb_controller()
            if ctrl is None:
                return
            self._log("Test nhập thử số 0900000001 qua ADB...")

            def _adb_paste() -> None:
                try:
                    ctrl.input_phone("0900000001", px, py, check_tap=check_pos)
                    self._log("Đã gửi lệnh nhập 0900000001 qua ADB.")
                except Exception as exc:
                    err_msg = str(exc)
                    self._log(f"Lỗi ADB test nhập: {err_msg}")
                    self.after(0, lambda: messagebox.showerror("Lỗi ADB", err_msg))

            threading.Thread(target=_adb_paste, daemon=True).start()
            return

        use_typing = bool(self.var_use_typing.get())
        self._log("Test dán thử số 0900000001...")
        threading.Thread(
            target=lambda: paste_phone_and_check("0900000001", (px, py), check_pos, use_typing),
            daemon=True,
        ).start()

    def _copy_valid_phone(self) -> None:
        phone = self.var_valid_phone.get().strip()
        if phone and phone != "--":
            set_clipboard_text(phone)
            self._log(f"Đã copy SĐT {phone} vào clipboard.")

    def _check_valid_otp(self) -> None:
        tokens = self._get_tokens_from_ui()
        token = self._last_valid_token or (tokens[0] if tokens else "")
        if not token or self._last_valid_rental_id is None:
            messagebox.showinfo("Thông báo", "Chưa có lượt thuê hợp lệ nào để kiểm tra OTP.")
            return
        rental_id = self._last_valid_rental_id

        def _task() -> None:
            try:
                data = ViOTPClient(token).get_rental(rental_id)
                status = data.get("status")
                if status == 1:
                    msg = f"Mã OTP: {data.get('code')}\nNội dung: {data.get('content')}"
                elif status == 2:
                    msg = "Lượt thuê đã hết hạn và được hoàn tiền."
                else:
                    msg = "Đang chờ tin nhắn (status = 0)."
                self._log(f"Kiểm tra OTP ID={rental_id}: {msg.replace(chr(10), ' | ')}")
                self.after(0, lambda: messagebox.showinfo("Trạng thái OTP", msg))
            except Exception as exc:
                err_msg = str(exc)
                self._log(f"Lỗi kiểm tra OTP: {err_msg}")
                self.after(0, lambda: messagebox.showerror("Lỗi OTP", err_msg))

        threading.Thread(target=_task, daemon=True).start()

    # --- Loop Control ---
    def _collect_automation_params(self) -> dict | None:
        mode = self.var_mode.get()
        tpl_path = self._active_template_path()
        if not tpl_path.exists():
            messagebox.showwarning("Thiếu ảnh mẫu", f"Không tìm thấy {tpl_path}.")
            return None

        adb_path = self.var_adb_path.get().strip() or find_default_adb_path()
        adb_serial = self.var_adb_serial.get().strip()
        try:
            adb_port = int(self.var_adb_port.get().strip() or "5044")
        except ValueError:
            adb_port = 5044
        if mode == "adb" and not adb_serial:
            messagebox.showwarning(
                "Chưa chọn thiết bị ADB",
                "Hãy mở máy ảo Android rồi bấm 'Quét thiết bị (5044/5037)' để chọn thiết bị.",
            )
            return None

        try:
            phone_pos = (int(self.var_phone_x.get()), int(self.var_phone_y.get()))
            check_coords = (int(self.var_check_x.get()), int(self.var_check_y.get()))
            wait_after_click = float(self.var_wait_after_click.get())
            min_rent_interval = float(self.var_min_rent_interval.get())
            waiting_limit_sleep = float(self.var_waiting_limit_sleep.get())
            low_balance_wait_min = float(self.var_low_balance_wait_min.get())
            threshold = float(self.var_threshold.get())
        except ValueError:
            messagebox.showwarning("Sai tham số", "Vui lòng kiểm tra lại tọa độ và các tham số số.")
            return None

        if phone_pos == (0, 0):
            messagebox.showwarning("Chưa chọn tọa độ", "Vui lòng chọn tọa độ Ô nhập SĐT.")
            return None

        use_check_click = bool(self.var_use_check_click.get())
        if use_check_click and check_coords == (0, 0):
            messagebox.showwarning(
                "Chưa chọn tọa độ",
                "Bạn đang bật 'Click Kiểm tra / ra ngoài' nhưng chưa chọn tọa độ.",
            )
            return None

        return {
            "mode": mode,
            "template_path": tpl_path,
            "adb_path": adb_path,
            "adb_serial": adb_serial,
            "adb_port": adb_port,
            "phone_pos": phone_pos,
            "check_pos": check_coords if use_check_click else None,
            "roi": tuple(self.roi) if self.roi and len(self.roi) == 4 else None,
            "wait_after_click": max(0.2, wait_after_click),
            "min_rent_interval": max(0.5, min_rent_interval),
            "waiting_limit_sleep": max(2.0, waiting_limit_sleep),
            "low_balance_sleep": max(10.0, low_balance_wait_min * 60.0),
            "threshold": threshold,
            "use_typing": bool(self.var_use_typing.get()),
        }

    def _begin_run_ui(self) -> None:
        self._save_config()
        self._stop_event.clear()
        self._attempts = 0
        self.var_attempts.set("Đã thử: 0")
        self.var_valid_phone.set("--")
        self.var_valid_id.set("--")
        self._last_valid_rental_id = None
        self._last_valid_token = ""
        status_text = (
            RUNNING_STATUS_ADB_TEXT if self.var_mode.get() == "adb" else RUNNING_STATUS_TEXT
        )
        self.var_status.set(f"Trạng thái: {status_text}")
        self.btn_start.configure(state="disabled")
        self.btn_start_test.configure(state="disabled")
        self.btn_stop.configure(state="normal")

    def _start_loop(self) -> None:
        if self._worker_thread and self._worker_thread.is_alive():
            return

        tokens = self._get_tokens_from_ui()
        if not tokens:
            messagebox.showwarning("Thiếu Token", "Vui lòng nhập ít nhất 1 API Token ViOTP.")
            return

        try:
            service_id = int(self.var_service_id.get())
        except ValueError:
            messagebox.showwarning("Sai tham số", "Service ID phải là số nguyên.")
            return

        params = self._collect_automation_params()
        if params is None:
            return

        params.update(
            {
                "tokens": tokens,
                "service_id": service_id,
                "carriers": self._parse_csv_list(self.var_carriers.get()),
                "include_prefixes": self._parse_csv_list(self.var_include_prefixes.get()),
                "exclude_prefixes": self._parse_csv_list(self.var_exclude_prefixes.get()),
            }
        )
        self._begin_run_ui()

        self._worker_thread = threading.Thread(
            target=self._worker_loop, args=(params,), daemon=True
        )
        self._worker_thread.start()

    def _start_test_loop(self) -> None:
        if self._worker_thread and self._worker_thread.is_alive():
            return

        phones = parse_test_phones(self.var_test_phones.get())
        if not phones:
            messagebox.showwarning(
                "Thiếu SĐT test", "Vui lòng nhập ít nhất 1 SĐT để chạy thử (không gọi API)."
            )
            return

        params = self._collect_automation_params()
        if params is None:
            return
        params["test_phones"] = phones
        self._begin_run_ui()

        self._worker_thread = threading.Thread(
            target=self._test_worker_loop, args=(params,), daemon=True
        )
        self._worker_thread.start()

    def _stop_loop(self) -> None:
        self._stop_event.set()
        self.var_status.set("Trạng thái: Đang dừng...")

    def _sleep_interruptible(
        self,
        seconds: float,
        status_prefix: str | None = None,
        check_failsafe: bool = True,
        running_text: str = RUNNING_STATUS_TEXT,
    ) -> bool:
        """Sleep up to `seconds`, returning False if stopped by user, F8, or failsafe."""
        deadline = time.monotonic() + seconds
        last_shown_sec = -1
        while time.monotonic() < deadline:
            if self._stop_event.is_set():
                return False
            if is_stop_key_pressed():
                self._log("Đã nhấn F8 -> Dừng tool.")
                self._stop_event.set()
                return False
            if check_failsafe and is_failsafe_corner():
                self._log("Chuột ở góc trên-trái (failsafe) -> Dừng tool.")
                self._stop_event.set()
                return False
            remaining = max(0.0, deadline - time.monotonic())
            if status_prefix is not None:
                rem_sec = int(remaining) + (1 if remaining % 1 > 0 else 0)
                if rem_sec != last_shown_sec:
                    last_shown_sec = rem_sec
                    mins, secs = divmod(rem_sec, 60)
                    text = f"Trạng thái: {status_prefix} còn {mins:02d}:{secs:02d} (F8 để dừng)"
                    self.after(0, lambda t=text: self.var_status.set(t))
            time.sleep(min(0.1, remaining))
        if status_prefix is not None and not self._stop_event.is_set():
            self.after(0, lambda: self.var_status.set(f"Trạng thái: {running_text}"))
        return True

    def _finish_worker(self, status_text: str) -> None:
        def _reset() -> None:
            self.btn_start.configure(state="normal")
            self.btn_start_test.configure(state="normal")
            self.btn_stop.configure(state="disabled")
            self.var_status.set(f"Trạng thái: {status_text}")

        self.after(0, _reset)

    def _paste_and_detect(
        self, phone: str, params: dict, detector: BannerDetector
    ) -> DetectionResult | None:
        is_adb = params["mode"] == "adb"
        if is_adb:
            ctrl = AdbController(
                params["adb_path"],
                serial=params["adb_serial"],
                server_port=params["adb_port"],
            )
            ctrl.input_phone(
                phone,
                params["phone_pos"][0],
                params["phone_pos"][1],
                check_tap=params["check_pos"],
            )
            if not self._sleep_interruptible(
                params["wait_after_click"],
                check_failsafe=False,
                running_text=RUNNING_STATUS_ADB_TEXT,
            ):
                return None
            screen_bgr = crop_bgr_region(ctrl.screencap_bgr(), params["roi"], pad=40)
        else:
            paste_phone_and_check(
                phone,
                params["phone_pos"],
                params["check_pos"],
                use_typing=params["use_typing"],
            )
            if not self._sleep_interruptible(params["wait_after_click"]):
                return None
            screen_bgr = capture_screen_bgr(params["roi"], pad=40)
        return detector.detect(screen_bgr, threshold=params["threshold"])

    def _notify_found_valid(
        self, phone: str, rental_id: int | str, score: float, mode_label: str = ""
    ) -> None:
        try:
            set_clipboard_text(phone)
        except OSError:
            pass
        play_found_alert()
        title_suffix = f" ({mode_label})" if mode_label else ""

        def _show() -> None:
            self.var_valid_phone.set(phone)
            self.var_valid_id.set(str(rental_id))
            self.deiconify()
            self.lift()
            self.attributes("-topmost", True)
            self.after(300, lambda: self.attributes("-topmost", False))
            messagebox.showinfo(
                f"Tìm thấy số hợp lệ!{title_suffix}",
                f"SĐT: {phone}\nID: {rental_id}\nMatch score: {score:.3f}\n\n(Đã tự động copy SĐT vào clipboard)",
            )

        self.after(0, _show)

    def _test_worker_loop(self, params: dict) -> None:
        detector = BannerDetector(params["template_path"])
        phones: list[str] = params["test_phones"]
        is_adb = params["mode"] == "adb"
        running_text = RUNNING_STATUS_ADB_TEXT if is_adb else RUNNING_STATUS_TEXT
        final_status = "Đã dừng"
        last_score = 0.0

        self._log(
            f"Bắt đầu CHẠY THỬ ({'ADB ngầm' if is_adb else 'Desktop'}, không gọi API) với {len(phones)} số: {', '.join(phones)}"
        )
        try:
            def _check_one(phone: str) -> DetectionResult | None:
                nonlocal last_score
                if (
                    self._stop_event.is_set()
                    or is_stop_key_pressed()
                    or (not is_adb and is_failsafe_corner())
                ):
                    return None

                self._attempts += 1
                self.after(0, lambda a=self._attempts: self.var_attempts.set(f"Đã thử: {a}"))
                self._log(f"[TEST #{self._attempts}] Thử nhập số {phone}...")
                res = self._paste_and_detect(phone, params, detector)
                if res is None:
                    return None

                last_score = res.score
                status_tag = "INVALID" if res.is_invalid else "VALID"
                self._append_history("TEST", phone, "-", res.score, status_tag, f"scale={res.scale:.2f}")
                if res.is_invalid:
                    self._log(
                        f"  -> KHÔNG HỢP LỆ (score={res.score:.3f}, scale={res.scale:.2f}) -> thử số tiếp"
                    )
                    self._sleep_interruptible(
                        0.5, check_failsafe=not is_adb, running_text=running_text
                    )
                else:
                    self._log(
                        f">>> [TEST] TÌM THẤY SỐ HỢP LỆ: {phone} (score={res.score:.3f}) <<<"
                    )
                return res

            found = evaluate_test_phones(phones, _check_one)
            if found is not None:
                final_status = f"[TEST] Tìm thấy: {found}"
                self._notify_found_valid(found, "TEST", last_score, mode_label="Chế độ Test")
            elif not self._stop_event.is_set():
                final_status = "[TEST] Không có số hợp lệ"
                self._log("Đã thử hết danh sách số test, không có số nào hợp lệ.")
        except Exception as exc:
            self._log(f"Lỗi chạy thử: {exc}")
            final_status = "Lỗi"
        finally:
            self._finish_worker(final_status)

    def _worker_loop(self, params: dict) -> None:
        pool = TokenPool(params["tokens"])
        clients = {tok: ViOTPClient(tok) for tok in params["tokens"]}
        detector = BannerDetector(params["template_path"])
        is_adb = params["mode"] == "adb"
        running_text = RUNNING_STATUS_ADB_TEXT if is_adb else RUNNING_STATUS_TEXT
        final_status = "Đã dừng"

        self._log(
            f"Bắt đầu vòng lặp thuê số & kiểm tra ({'ADB ngầm' if is_adb else 'Desktop'}, {len(params['tokens'])} API xoay vòng)..."
        )
        try:
            while not self._stop_event.is_set():
                if is_stop_key_pressed() or (not is_adb and is_failsafe_corner()):
                    self._log("Phát hiện tín hiệu dừng khẩn cấp.")
                    break

                slot, pool_wait, earliest = pool.current_or_next_ready()
                if slot is None:
                    if pool_wait < 0:
                        final_status = "Lỗi: tất cả API không hợp lệ"
                        self._log("Không còn API token hợp lệ nào hoạt động -> Dừng tool.")
                        self.after(
                            0,
                            lambda: messagebox.showerror(
                                "Lỗi ViOTP", "Tất cả API Token đều không hợp lệ hoặc bị khóa API."
                            ),
                        )
                        break

                    reason = earliest.cooldown_reason if earliest else "chờ"
                    slot_label = earliest.masked if earliest else ""
                    self._log(
                        f"Tất cả {pool.active_count()} API đang chờ ({reason}). Đợi {pool_wait:.0f}s tới lượt {slot_label}..."
                    )
                    if not self._sleep_interruptible(
                        pool_wait,
                        status_prefix=f"Chờ API xoay vòng ({reason})",
                        check_failsafe=not is_adb,
                        running_text=running_text,
                    ):
                        break
                    continue

                elapsed = time.monotonic() - slot.last_rent_ts
                remaining = params["min_rent_interval"] - elapsed
                if remaining > 0 and slot.last_rent_ts > 0:
                    if not self._sleep_interruptible(
                        remaining, check_failsafe=not is_adb, running_text=running_text
                    ):
                        break

                client = clients[slot.token]
                try:
                    slot.last_rent_ts = time.monotonic()
                    rental = client.rent_number(
                        service_id=params["service_id"],
                        carriers=params["carriers"],
                        include_prefixes=params["include_prefixes"],
                        exclude_prefixes=params["exclude_prefixes"],
                    )
                except ViOTPError as err:
                    if err.code == "insufficient_balance":
                        wait_s = params["low_balance_sleep"]
                        pool.mark_cooldown(slot, wait_s, "hết tiền")
                        self._log(
                            f"[API {slot.masked}] Hết tiền ({err.detail}). Tạm nghỉ {wait_s / 60:.1f}p -> xoay sang API tiếp theo."
                        )
                        continue
                    if err.code == "waiting_limit":
                        wait_s = params["waiting_limit_sleep"]
                        pool.mark_cooldown(slot, wait_s, "waiting_limit")
                        self._log(
                            f"[API {slot.masked}] Chạm waiting_limit -> nghỉ {wait_s:.0f}s, xoay sang API tiếp theo."
                        )
                        continue
                    if err.code == "too_many_requests":
                        wait_s = max(err.retry_after or 5.0, 5.0)
                        pool.mark_cooldown(slot, wait_s, "rate limit")
                        self._log(
                            f"[API {slot.masked}] Rate limit -> nghỉ {wait_s:.1f}s, xoay sang API tiếp theo."
                        )
                        continue
                    if err.code in ("invalid_token", "api_disabled"):
                        pool.mark_disabled(slot, err.code)
                        self._log(
                            f"[API {slot.masked}] Vô hiệu hóa [{err.code}]: {err.detail} (còn {pool.active_count()} API)."
                        )
                        continue
                    if err.code in FATAL_ERROR_CODES:
                        self._log(f"LỖI DỪNG TOOL [{err.code}]: {err.detail}")
                        final_status = f"Lỗi: {err.code}"
                        self.after(
                            0,
                            lambda c=err.code, d=err.detail: messagebox.showerror(
                                "Lỗi ViOTP", f"[{c}] {d}"
                            ),
                        )
                        break

                    self._log(
                        f"[API {slot.masked}] Lỗi tạm thời [{err.code}]: {err.detail}. Thử lại sau 5s..."
                    )
                    if not self._sleep_interruptible(
                        5.0, check_failsafe=not is_adb, running_text=running_text
                    ):
                        break
                    continue
                except requests.RequestException as exc:
                    self._log(f"[API {slot.masked}] Lỗi mạng: {exc}. Thử lại sau 5s...")
                    if not self._sleep_interruptible(
                        5.0, check_failsafe=not is_adb, running_text=running_text
                    ):
                        break
                    continue

                rental_id = int(rental["id"])
                phone = str(rental["phone_display"])
                balance = int(rental.get("balance", 0))
                self._attempts += 1

                self.after(
                    0,
                    lambda idx=slot.index, b=balance, a=self._attempts: (
                        self.var_balance.set(f"Số dư API #{idx}: {b:,}đ"),
                        self.var_attempts.set(f"Đã thử: {a}"),
                    ),
                )
                self._log(
                    f"Lần #{self._attempts} [API #{slot.index}]: Đã thuê {phone} (ID={rental_id}, dư {balance:,}đ)"
                )

                res = self._paste_and_detect(phone, params, detector)
                if res is None:
                    break

                if res.is_invalid:
                    self._append_history(
                        rental_id,
                        phone,
                        balance,
                        res.score,
                        "INVALID",
                        f"api=#{slot.index};scale={res.scale:.2f}",
                    )
                    self._log(
                        f"  -> KHÔNG HỢP LỆ (score={res.score:.3f}, scale={res.scale:.2f}) -> thuê tiếp"
                    )
                    continue

                # Valid number found!
                self._append_history(
                    rental_id,
                    phone,
                    balance,
                    res.score,
                    "VALID",
                    f"api=#{slot.index};scale={res.scale:.2f}",
                )
                self._last_valid_rental_id = rental_id
                self._last_valid_token = slot.token
                self._log(
                    f">>> TÌM THẤY SỐ HỢP LỆ [API #{slot.index}]: {phone} (ID={rental_id}, score={res.score:.3f}) <<<"
                )
                final_status = f"Tìm thấy: {phone}"
                self._notify_found_valid(phone, f"{rental_id} (API #{slot.index})", res.score)
                break
        except Exception as exc:
            self._log(f"Lỗi không mong muốn: {exc}")
            final_status = "Lỗi"
        finally:
            self._finish_worker(final_status)

    def _on_close(self) -> None:
        self._stop_event.set()
        self._save_config()
        self.destroy()


def main() -> None:
    enable_dpi_awareness()
    app = App()
    app.mainloop()


if __name__ == "__main__":
    main()
