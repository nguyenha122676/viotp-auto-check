"""Background Android automation over ADB (supports APKStart port 5044 & LDPlayer port 5037)."""

from __future__ import annotations

from dataclasses import dataclass
from io import BytesIO
import os
from pathlib import Path
import re
import shutil
import subprocess
import time

import cv2
import numpy as np
from PIL import Image

DEFAULT_ADB_PORTS: tuple[int, ...] = (5044, 5037)

_NO_WINDOW = getattr(subprocess, "CREATE_NO_WINDOW", 0)


def find_default_adb_path() -> str:
    """Locate adb.exe on Windows (APKStart, PATH, LDPlayer, Android SDK)."""
    candidates = [
        Path(r"D:\Toolapp\apkstart\engine\platform-tools\adb.exe"),
    ]
    which_adb = shutil.which("adb")
    if which_adb:
        candidates.append(Path(which_adb))
    candidates.extend(
        [
            Path(r"C:\LDPlayer\LDPlayer9\adb.exe"),
            Path(r"D:\LDPlayer\LDPlayer9\adb.exe"),
            Path(r"C:\LDPlayer\LDPlayer4.0\adb.exe"),
            Path(r"C:\leidian\LDPlayer9\adb.exe"),
            Path(os.environ.get("LOCALAPPDATA", "")) / "Android" / "Sdk" / "platform-tools" / "adb.exe",
            Path(r"C:\Android\platform-tools\adb.exe"),
        ]
    )
    for path in candidates:
        if path and path.is_file():
            return str(path)
    return "adb"


@dataclass
class AdbDevice:
    """Represents a connected Android emulator or device reported by `adb devices -l`."""

    serial: str
    state: str
    port: int
    model: str = ""

    @property
    def label(self) -> str:
        model_part = f" · {self.model}" if self.model else ""
        return f"{self.serial} | port {self.port}{model_part} ({self.state})"


def parse_adb_devices_output(output: str, port: int) -> list[AdbDevice]:
    """Parse `adb devices -l` stdout into a list of AdbDevice objects."""
    devices: list[AdbDevice] = []
    for raw_line in output.splitlines():
        line = raw_line.strip()
        if not line or line.startswith("*") or line.lower().startswith("list of devices"):
            continue
        parts = line.split()
        if len(parts) < 2:
            continue
        serial, state = parts[0], parts[1]
        model = ""
        for token in parts[2:]:
            if token.startswith("model:"):
                model = token.split(":", 1)[1]
                break
        devices.append(AdbDevice(serial=serial, state=state, port=int(port), model=model))
    return devices


def parse_wm_size(output: str) -> tuple[int, int]:
    """Parse `adb shell wm size` output, preferring Override size over Physical size."""
    override = re.search(r"Override size:\s*(\d+)\s*x\s*(\d+)", output)
    if override:
        return (int(override.group(1)), int(override.group(2)))
    physical = re.search(r"Physical size:\s*(\d+)\s*x\s*(\d+)", output)
    if physical:
        return (int(physical.group(1)), int(physical.group(2)))
    raise ValueError(f"Could not parse screen size from: {output!r}")


def crop_bgr_region(
    img_bgr: np.ndarray,
    region: tuple[int, int, int, int] | None,
    pad: int = 40,
) -> np.ndarray:
    """Crop a BGR image to (x1, y1, x2, y2) expanded by `pad` and clamped to image bounds."""
    if region is None:
        return img_bgr
    h, w = img_bgr.shape[:2]
    x1, y1, x2, y2 = region
    cx1 = max(0, int(x1) - pad)
    cy1 = max(0, int(y1) - pad)
    cx2 = min(w, int(x2) + pad)
    cy2 = min(h, int(y2) + pad)
    if cx2 <= cx1 or cy2 <= cy1:
        return img_bgr
    return img_bgr[cy1:cy2, cx1:cx2]


class AdbController:
    """Executes background ADB input and screen capture against an Android device."""

    def __init__(
        self,
        adb_path: str,
        serial: str = "",
        server_port: int = 5044,
        timeout: float = 15.0,
    ) -> None:
        self.adb_path = adb_path.strip() or "adb"
        self.serial = serial.strip()
        self.server_port = int(server_port)
        self.timeout = float(timeout)

    def _base_cmd(self) -> list[str]:
        cmd = [self.adb_path]
        if self.serial:
            cmd.extend(["-s", self.serial])
        return cmd

    def _run(
        self,
        args: list[str],
        binary: bool = False,
        timeout: float | None = None,
    ) -> bytes | str:
        cmd = self._base_cmd() + args
        env = {**os.environ, "ANDROID_ADB_SERVER_PORT": str(self.server_port)}
        kwargs: dict = {
            "env": env,
            "capture_output": True,
            "timeout": timeout or self.timeout,
        }
        if not binary:
            kwargs["text"] = True
            kwargs["encoding"] = "utf-8"
            kwargs["errors"] = "replace"
        if _NO_WINDOW:
            kwargs["creationflags"] = _NO_WINDOW

        res = subprocess.run(cmd, **kwargs)
        if res.returncode != 0:
            err_msg = (
                res.stderr.decode("utf-8", errors="replace")
                if isinstance(res.stderr, bytes)
                else str(res.stderr)
            ).strip()
            raise RuntimeError(err_msg or f"ADB exited with code {res.returncode}")
        return res.stdout

    @staticmethod
    def discover_devices(
        adb_path: str,
        ports: tuple[int, ...] = DEFAULT_ADB_PORTS,
    ) -> list[AdbDevice]:
        """Scan ADB server ports (e.g. 5044 for APKStart, 5037 for LDPlayer) for devices."""
        found: list[AdbDevice] = []
        seen: set[tuple[str, int]] = set()
        for port in ports:
            ctrl = AdbController(adb_path=adb_path, server_port=port, timeout=5.0)
            try:
                out = ctrl._run(["devices", "-l"], binary=False)
                for dev in parse_adb_devices_output(str(out), port=port):
                    key = (dev.serial, dev.port)
                    if key not in seen:
                        seen.add(key)
                        found.append(dev)
            except (OSError, RuntimeError, subprocess.SubprocessError):
                continue
        return found

    def get_screen_size(self) -> tuple[int, int]:
        """Return (width, height) of the Android display."""
        out = self._run(["shell", "wm", "size"], binary=False)
        return parse_wm_size(str(out))

    def screencap_bgr(self) -> np.ndarray:
        """Capture the Android screen directly in the background as a BGR numpy array."""
        raw = self._run(["exec-out", "screencap", "-p"], binary=True)
        assert isinstance(raw, (bytes, bytearray))
        img = Image.open(BytesIO(raw)).convert("RGB")
        return cv2.cvtColor(np.array(img), cv2.COLOR_RGB2BGR)

    def tap(self, x: int, y: int) -> None:
        """Tap physical Android coordinates (x, y)."""
        self._run(["shell", "input", "tap", str(int(x)), str(int(y))], binary=False)

    def input_phone(
        self,
        phone: str,
        tap_x: int,
        tap_y: int,
        check_tap: tuple[int, int] | None = None,
    ) -> None:
        """Tap field, clear existing digits via MOVE_END + DEL, input phone, optionally tap check."""
        self.tap(tap_x, tap_y)
        time.sleep(0.25)
        self._run(
            ["shell", "input", "keyevent", "123"] + ["67"] * 15,
            binary=False,
        )
        time.sleep(0.10)
        self._run(["shell", "input", "text", str(phone)], binary=False)
        if check_tap is not None:
            time.sleep(0.25)
            self.tap(check_tap[0], check_tap[1])
