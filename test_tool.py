"""Unit tests for ViOTP client, phone formatting, banner detector, and imports."""

from __future__ import annotations

from pathlib import Path
from unittest.mock import MagicMock

import cv2
import numpy as np
from PIL import Image, ImageDraw
import pytest

import desktop_automation
import main as app_main
from viotp_client import ViOTPClient, ViOTPError, format_phone_with_zero

ASSET_PATH = Path(__file__).resolve().parent / "assets" / "invalid_banner.png"


class TestFormatPhoneWithZero:
    def test_already_has_zero(self) -> None:
        assert format_phone_with_zero("0987654321", "VN") == "0987654321"

    def test_missing_zero_vn(self) -> None:
        assert format_phone_with_zero("987654321", "VN") == "0987654321"

    def test_country_code_84_vn(self) -> None:
        assert format_phone_with_zero("84987654321", "VN") == "0987654321"

    def test_la_number_unchanged(self) -> None:
        assert format_phone_with_zero("2055551234", "LA") == "2055551234"


class TestViOTPClient:
    def _mock_response(
        self,
        status_code: int,
        json_data: object,
        headers: dict[str, str] | None = None,
    ) -> MagicMock:
        res = MagicMock()
        res.status_code = status_code
        res.ok = 200 <= status_code < 300
        res.json.return_value = json_data
        res.headers = headers or {}
        res.text = str(json_data)
        return res

    def test_get_balance_and_services(self) -> None:
        session = MagicMock()
        session.request.side_effect = [
            self._mock_response(200, {"balance": 186500}),
            self._mock_response(200, [{"id": 1, "name": "Momo", "price": 350}]),
        ]
        client = ViOTPClient("test_token_32chars", session=session)

        assert client.get_balance() == 186500
        services = client.get_services()
        assert services == [{"id": 1, "name": "Momo", "price": 350}]

        call_kwargs = session.request.call_args_list[0].kwargs
        assert call_kwargs["headers"]["Authorization"] == "Bearer test_token_32chars"

    def test_rent_number_omits_empty_optional_fields(self) -> None:
        session = MagicMock()
        session.request.return_value = self._mock_response(
            201,
            {
                "id": 1234122,
                "phone": "987654321",
                "phoneLocal": "987654321",
                "countryIso": "VN",
                "countryCode": "84",
                "balance": 185300,
            },
        )
        client = ViOTPClient("tok", session=session)
        rent = client.rent_number(service_id=1, carriers=[], include_prefixes=None)

        assert rent["phone_display"] == "0987654321"
        sent_body = session.request.call_args.kwargs["json"]
        assert sent_body == {"serviceId": 1}

    def test_error_insufficient_balance(self) -> None:
        session = MagicMock()
        session.request.return_value = self._mock_response(
            422,
            {
                "type": "https://otpvn.com/errors/insufficient_balance",
                "title": "Unprocessable Entity",
                "status": 422,
                "code": "insufficient_balance",
                "detail": "Số dư quý khách không đủ !",
            },
        )
        client = ViOTPClient("tok", session=session)
        with pytest.raises(ViOTPError) as exc_info:
            client.rent_number(1)

        assert exc_info.value.status == 422
        assert exc_info.value.code == "insufficient_balance"
        assert exc_info.value.retry_after is None

    def test_error_waiting_limit_and_too_many_requests_retry_after(self) -> None:
        session = MagicMock()
        session.request.side_effect = [
            self._mock_response(
                429,
                {
                    "status": 429,
                    "code": "waiting_limit",
                    "detail": "Max 5 waiting rentals",
                },
            ),
            self._mock_response(
                429,
                {
                    "status": 429,
                    "code": "too_many_requests",
                    "detail": "Too fast",
                },
                headers={"Retry-After": "4"},
            ),
        ]
        client = ViOTPClient("tok", session=session)

        with pytest.raises(ViOTPError) as err1:
            client.rent_number(1)
        assert err1.value.code == "waiting_limit"

        with pytest.raises(ViOTPError) as err2:
            client.rent_number(1)
        assert err2.value.code == "too_many_requests"
        assert err2.value.retry_after == 4.0


class TestBannerDetector:
    def _load_asset_bgr(self) -> np.ndarray:
        img = Image.open(ASSET_PATH).convert("RGB")
        return cv2.cvtColor(np.array(img), cv2.COLOR_RGB2BGR)

    def _embed_on_canvas(
        self, banner_bgr: np.ndarray, scale: float = 1.0
    ) -> np.ndarray:
        canvas = np.full((800, 1000, 3), 245, dtype=np.uint8)
        h, w = banner_bgr.shape[:2]
        if scale != 1.0:
            banner_bgr = cv2.resize(
                banner_bgr,
                (int(round(w * scale)), int(round(h * scale))),
                interpolation=cv2.INTER_LINEAR,
            )
        bh, bw = banner_bgr.shape[:2]
        canvas[200 : 200 + bh, 250 : 250 + bw] = banner_bgr
        return canvas

    def test_exact_banner_matches(self) -> None:
        detector = desktop_automation.BannerDetector(ASSET_PATH)
        screen = self._embed_on_canvas(self._load_asset_bgr(), scale=1.0)
        res = detector.detect(screen, threshold=0.78)
        assert res.is_invalid is True
        assert res.score > 0.95

    @pytest.mark.parametrize("scale", [0.85, 1.25])
    def test_scaled_banner_matches(self, scale: float) -> None:
        detector = desktop_automation.BannerDetector(ASSET_PATH)
        screen = self._embed_on_canvas(self._load_asset_bgr(), scale=scale)
        res = detector.detect(screen, threshold=0.78)
        assert res.is_invalid is True
        assert res.score >= 0.78

    def test_valid_user_card_does_not_match(self) -> None:
        detector = desktop_automation.BannerDetector(ASSET_PATH)
        img = Image.new("RGB", (1000, 800), (248, 250, 252))
        draw = ImageDraw.Draw(img)
        draw.rectangle([250, 200, 650, 280], fill=(232, 248, 238), outline=(34, 197, 94), width=2)
        draw.ellipse([270, 220, 310, 260], fill=(34, 197, 94))
        draw.text((330, 232), "Nguyen Van A", fill=(20, 40, 30))
        screen = cv2.cvtColor(np.array(img), cv2.COLOR_RGB2BGR)

        res = detector.detect(screen, threshold=0.78)
        assert res.is_invalid is False
        assert res.score < 0.78


def test_smoke_imports_and_ctypes_structs() -> None:
    assert desktop_automation.ctypes.sizeof(desktop_automation.INPUT) in (28, 40)
    assert hasattr(app_main, "App")
    assert hasattr(app_main, "ScreenPickerOverlay")


class TestDecideRentErrorAction:
    def test_insufficient_balance_waits_around_7_minutes(self) -> None:
        err = ViOTPError(422, "insufficient_balance", "Số dư quý khách không đủ !")
        action, wait_s, msg = app_main.decide_rent_error_action(
            err, waiting_limit_sleep=15.0, low_balance_sleep=420.0
        )
        assert action == "wait"
        assert wait_s == 420.0
        assert "Hết tiền" in msg

    def test_waiting_limit_waits(self) -> None:
        err = ViOTPError(429, "waiting_limit", "Max 5 waiting rentals")
        action, wait_s, msg = app_main.decide_rent_error_action(
            err, waiting_limit_sleep=15.0, low_balance_sleep=420.0
        )
        assert action == "wait"
        assert wait_s == 15.0
        assert "waiting_limit" in msg

    def test_too_many_requests_uses_retry_after_or_default(self) -> None:
        err_with_header = ViOTPError(429, "too_many_requests", "Too fast", retry_after=8.0)
        action, wait_s, _ = app_main.decide_rent_error_action(
            err_with_header, waiting_limit_sleep=15.0, low_balance_sleep=420.0
        )
        assert action == "wait"
        assert wait_s == 8.0

        err_no_header = ViOTPError(429, "too_many_requests", "Too fast", retry_after=None)
        action2, wait_s2, _ = app_main.decide_rent_error_action(
            err_no_header, waiting_limit_sleep=15.0, low_balance_sleep=420.0
        )
        assert action2 == "wait"
        assert wait_s2 >= 5.0

    @pytest.mark.parametrize("code", ["invalid_token", "api_disabled"])
    def test_fatal_errors_stop(self, code: str) -> None:
        err = ViOTPError(401, code, "Unauthorized")
        action, wait_s, msg = app_main.decide_rent_error_action(
            err, waiting_limit_sleep=15.0, low_balance_sleep=420.0
        )
        assert action == "stop"
        assert wait_s == 0.0
        assert code in msg

    @pytest.mark.parametrize("code", ["out_of_stock", "busy"])
    def test_transient_errors_wait_5s(self, code: str) -> None:
        err = ViOTPError(503, code, "Try again")
        action, wait_s, _ = app_main.decide_rent_error_action(
            err, waiting_limit_sleep=15.0, low_balance_sleep=420.0
        )
        assert action == "wait"
        assert wait_s == 5.0


class TestDryRunAndOptionalCheckClick:
    def test_parse_test_phones_normalizes_and_splits(self) -> None:
        raw = "0900000001, 0900000002\n987654321;  "
        assert app_main.parse_test_phones(raw) == [
            "0900000001",
            "0900000002",
            "0987654321",
        ]

    def test_paste_phone_and_check_optional_second_click(self, monkeypatch) -> None:
        clicks: list[tuple[int, int]] = []
        monkeypatch.setattr(desktop_automation, "click_at", lambda x, y: clicks.append((x, y)))
        monkeypatch.setattr(desktop_automation, "send_hotkey_ctrl", lambda _vk: None)
        monkeypatch.setattr(desktop_automation, "send_vk", lambda _vk, *_a, **_kw: None)
        monkeypatch.setattr(desktop_automation, "set_clipboard_text", lambda _txt: None)
        monkeypatch.setattr(desktop_automation, "deactivate_foreground_window", lambda: None)
        monkeypatch.setattr(desktop_automation.time, "sleep", lambda _s: None)

        desktop_automation.paste_phone_and_check("0900000001", (100, 200), check_pos=None)
        assert clicks == [(100, 200)]

        clicks.clear()
        desktop_automation.paste_phone_and_check("0900000002", (100, 200), check_pos=(300, 400))
        assert clicks == [(100, 200), (300, 400)]

    def test_evaluate_test_phones_stops_on_first_valid(self) -> None:
        seen: list[str] = []

        def fake_check(phone: str):
            seen.append(phone)
            if phone == "0900000001":
                return desktop_automation.DetectionResult(
                    is_invalid=True, score=0.99, scale=1.0, match_box=(1, 2, 3, 4)
                )
            return desktop_automation.DetectionResult(
                is_invalid=False, score=0.12, scale=1.0, match_box=None
            )

        found = app_main.evaluate_test_phones(
            ["0900000001", "0900000002", "0911111111"], fake_check
        )
        assert found == "0900000002"
        assert seen == ["0900000001", "0900000002"]

    def test_paste_sequence_exact_order_no_backspace(self, monkeypatch) -> None:
        events: list[tuple] = []
        monkeypatch.setattr(
            desktop_automation, "set_clipboard_text", lambda txt: events.append(("clip", txt))
        )
        monkeypatch.setattr(
            desktop_automation, "deactivate_foreground_window", lambda: events.append(("deact",))
        )
        monkeypatch.setattr(
            desktop_automation, "click_at", lambda x, y: events.append(("click", x, y))
        )
        monkeypatch.setattr(
            desktop_automation, "send_hotkey_ctrl", lambda vk: events.append(("ctrl", vk))
        )
        monkeypatch.setattr(
            desktop_automation, "send_vk", lambda vk, *_a, **_kw: events.append(("vk", vk))
        )
        monkeypatch.setattr(
            desktop_automation, "type_unicode_text", lambda txt: events.append(("type", txt))
        )
        monkeypatch.setattr(desktop_automation.time, "sleep", lambda _s: None)

        desktop_automation.paste_phone_and_check(
            "0900000001", (100, 200), check_pos=None, use_typing=False
        )
        assert events == [
            ("clip", "0900000001"),
            ("deact",),
            ("click", 100, 200),
            ("ctrl", desktop_automation.VK_A),
            ("ctrl", desktop_automation.VK_V),
        ]

        events.clear()
        desktop_automation.paste_phone_and_check(
            "0900000002", (100, 200), check_pos=None, use_typing=True
        )
        assert events == (
            [
                ("click", 100, 200),
                ("ctrl", desktop_automation.VK_A),
                ("vk", desktop_automation.VK_BACK),
                ("vk", desktop_automation.VK_END),
            ]
            + [("vk", desktop_automation.VK_BACK)] * 12
            + [("type", "0900000002")]
        )


class TestTightRoiAndExpandRegion:
    def test_expand_region_pads_and_clamps_to_bounds(self) -> None:
        assert desktop_automation.expand_region(
            (1122, 367, 1541, 440), pad=40, bounds=(0, 0, 1920, 1080)
        ) == (1082, 327, 1581, 480)
        assert desktop_automation.expand_region(
            (10, 15, 200, 100), pad=40, bounds=(0, 0, 1920, 1080)
        ) == (0, 0, 240, 140)
        assert desktop_automation.expand_region(
            (-1910, 10, -1500, 100), pad=40, bounds=(-1920, 0, 3840, 1080)
        ) == (-1920, 0, -1460, 140)

    def test_tight_clipped_roi_still_detects_banner(self) -> None:
        detector = desktop_automation.BannerDetector(ASSET_PATH)
        banner = cv2.cvtColor(
            np.array(Image.open(ASSET_PATH).convert("RGB")), cv2.COLOR_RGB2BGR
        )
        bh, bw = banner.shape[:2]
        canvas = np.full((200, 500, 3), 255, dtype=np.uint8)
        canvas[25 : 25 + bh, 10 : 10 + bw] = banner
        # Tight 419x73 crop clipping ~12px off the bottom of the 402x77 banner
        crop = canvas[17:90, 0:419]
        res = detector.detect(crop, threshold=0.78)
        assert res.is_invalid is True

    def test_exact_size_roi_matches(self) -> None:
        detector = desktop_automation.BannerDetector(ASSET_PATH)
        banner = cv2.cvtColor(
            np.array(Image.open(ASSET_PATH).convert("RGB")), cv2.COLOR_RGB2BGR
        )
        res = detector.detect(banner, threshold=0.78)
        assert res.is_invalid is True
        assert res.score > 0.95


class TestEnvTokenStorage:
    def test_missing_env_returns_empty(self, tmp_path: Path, monkeypatch) -> None:
        monkeypatch.delenv("VIOTP_API_TOKEN", raising=False)
        assert app_main.load_env_token(tmp_path / ".env") == ""

    def test_save_and_load_token(self, tmp_path: Path, monkeypatch) -> None:
        monkeypatch.delenv("VIOTP_API_TOKEN", raising=False)
        env_file = tmp_path / ".env"
        app_main.save_env_token("abc123token", env_file)
        assert app_main.load_env_token(env_file) == "abc123token"

    def test_save_preserves_comments_and_other_keys(self, tmp_path: Path, monkeypatch) -> None:
        monkeypatch.delenv("VIOTP_API_TOKEN", raising=False)
        env_file = tmp_path / ".env"
        env_file.write_text("# comment\nOTHER_KEY=1\nVIOTP_API_TOKEN=old\n", encoding="utf-8")

        app_main.save_env_token("new_tok", env_file)
        text = env_file.read_text(encoding="utf-8")
        assert "# comment" in text
        assert "OTHER_KEY=1" in text
        assert app_main.load_env_token(env_file) == "new_tok"

    def test_falls_back_to_process_env(self, tmp_path: Path, monkeypatch) -> None:
        monkeypatch.setenv("VIOTP_API_TOKEN", "from_os_env")
        env_file = tmp_path / ".env"
        env_file.write_text("VIOTP_API_TOKEN=\n", encoding="utf-8")
        assert app_main.load_env_token(env_file) == "from_os_env"


class TestLDPlayerInputCompatibility:
    def test_map_vk_to_scan_returns_hardware_scancodes(self) -> None:
        assert desktop_automation._map_vk_to_scan(desktop_automation.VK_CONTROL) > 0
        assert desktop_automation._map_vk_to_scan(desktop_automation.VK_A) > 0
        assert desktop_automation._map_vk_to_scan(desktop_automation.VK_V) > 0
        assert desktop_automation._map_vk_to_scan(ord("0")) > 0

    def test_send_hotkey_ctrl_uses_scancodes_and_separate_events(self, monkeypatch) -> None:
        sent_batches: list[list[tuple[int, int, int]]] = []
        sleeps: list[float] = []

        def fake_send(*inputs) -> None:
            sent_batches.append(
                [(inp.ki.wVk, inp.ki.wScan, inp.ki.dwFlags) for inp in inputs]
            )

        monkeypatch.setattr(desktop_automation, "_send_inputs", fake_send)
        monkeypatch.setattr(desktop_automation.time, "sleep", lambda s: sleeps.append(s))

        desktop_automation.send_hotkey_ctrl(desktop_automation.VK_A)
        assert len(sent_batches) == 4
        assert [batch[0][0] for batch in sent_batches] == [
            desktop_automation.VK_CONTROL,
            desktop_automation.VK_A,
            desktop_automation.VK_A,
            desktop_automation.VK_CONTROL,
        ]
        assert all(batch[0][1] > 0 for batch in sent_batches)
        assert sent_batches[2][0][2] & desktop_automation.KEYEVENTF_KEYUP
        assert sent_batches[3][0][2] & desktop_automation.KEYEVENTF_KEYUP
        assert len(sleeps) >= 3

    def test_type_unicode_text_uses_hardware_vk_for_digits(self, monkeypatch) -> None:
        vks: list[int] = []
        monkeypatch.setattr(
            desktop_automation, "send_vk", lambda vk, *_a, **_kw: vks.append(vk)
        )
        monkeypatch.setattr(desktop_automation.time, "sleep", lambda _s: None)

        desktop_automation.type_unicode_text("09")
        assert vks == [ord("0"), ord("9")]

    def test_is_running_as_admin_returns_bool(self) -> None:
        assert isinstance(desktop_automation.is_running_as_admin(), bool)

    def test_deactivate_foreground_window_exists_and_safe(self) -> None:
        desktop_automation.deactivate_foreground_window()


class TestAdbAutomation:
    def test_parse_adb_devices_output(self) -> None:
        import adb_automation

        raw = (
            "* daemon not running; starting now at tcp:5044\n"
            "* daemon started successfully\n"
            "List of devices attached\n"
            "emulator-5554          device product:sdk_gphone64 model:Pixel_6 transport_id:1\n"
            "127.0.0.1:5555         offline\n"
        )
        devices = adb_automation.parse_adb_devices_output(raw, port=5044)
        assert len(devices) == 2
        assert devices[0].serial == "emulator-5554"
        assert devices[0].state == "device"
        assert devices[0].model == "Pixel_6"
        assert devices[0].port == 5044
        assert devices[1].serial == "127.0.0.1:5555"
        assert devices[1].state == "offline"

    def test_parse_wm_size(self) -> None:
        import adb_automation

        assert adb_automation.parse_wm_size("Physical size: 720x1280\n") == (720, 1280)
        assert (
            adb_automation.parse_wm_size(
                "Physical size: 1080x1920\nOverride size: 720x1280\n"
            )
            == (720, 1280)
        )

    def test_crop_bgr_region_pads_and_clamps(self) -> None:
        import adb_automation

        img = np.zeros((200, 300, 3), dtype=np.uint8)
        full = adb_automation.crop_bgr_region(img, None, pad=40)
        assert full.shape == (200, 300, 3)

        cropped = adb_automation.crop_bgr_region(img, (10, 20, 100, 120), pad=40)
        # x: max(0, 10-40)=0 .. min(300, 100+40)=140 -> width 140
        # y: max(0, 20-40)=0 .. min(200, 120+40)=160 -> height 160
        assert cropped.shape == (160, 140, 3)

    def test_adb_input_phone_runs_tap_clear_text_without_desktop_input(
        self, monkeypatch
    ) -> None:
        import adb_automation

        calls: list[tuple[list[str], dict[str, str]]] = []

        def fake_run(cmd, **kwargs):
            calls.append((list(cmd), dict(kwargs.get("env", {}))))
            res = MagicMock()
            res.returncode = 0
            res.stdout = ""
            res.stderr = ""
            return res

        monkeypatch.setattr(adb_automation.subprocess, "run", fake_run)
        monkeypatch.setattr(adb_automation.time, "sleep", lambda _s: None)

        ctrl = adb_automation.AdbController(
            "adb.exe", serial="emulator-5554", server_port=5044
        )
        ctrl.input_phone("0900000001", 360, 420, check_tap=None)

        assert len(calls) == 3
        assert all(env["ANDROID_ADB_SERVER_PORT"] == "5044" for _, env in calls)
        assert calls[0][0] == ["adb.exe", "-s", "emulator-5554", "shell", "input", "tap", "360", "420"]
        assert calls[1][0][:6] == ["adb.exe", "-s", "emulator-5554", "shell", "input", "keyevent"]
        assert "123" in calls[1][0] and "67" in calls[1][0]
        assert calls[2][0] == ["adb.exe", "-s", "emulator-5554", "shell", "input", "text", "0900000001"]

        calls.clear()
        ctrl.input_phone("0900000002", 360, 420, check_tap=(360, 800))
        assert len(calls) == 4
        assert calls[3][0] == ["adb.exe", "-s", "emulator-5554", "shell", "input", "tap", "360", "800"]

    def test_adb_screencap_bgr_decodes_png(self, monkeypatch) -> None:
        import adb_automation

        png_bytes = ASSET_PATH.read_bytes()
        expected_size = Image.open(ASSET_PATH).size

        def fake_run(cmd, **kwargs):
            res = MagicMock()
            res.returncode = 0
            res.stdout = png_bytes
            res.stderr = b""
            return res

        monkeypatch.setattr(adb_automation.subprocess, "run", fake_run)
        ctrl = adb_automation.AdbController("adb.exe", serial="emulator-5554", server_port=5044)
        bgr = ctrl.screencap_bgr()
        assert bgr.shape == (expected_size[1], expected_size[0], 3)

    def test_banner_detector_matches_android_720p_scale(self) -> None:
        detector = desktop_automation.BannerDetector(ASSET_PATH)
        banner_bgr = cv2.cvtColor(
            np.array(Image.open(ASSET_PATH).convert("RGB")), cv2.COLOR_RGB2BGR
        )
        bh, bw = banner_bgr.shape[:2]
        scaled_banner = cv2.resize(
            banner_bgr,
            (int(round(bw * 1.6)), int(round(bh * 1.6))),
            interpolation=cv2.INTER_LINEAR,
        )
        canvas = np.full((1280, 720, 3), 248, dtype=np.uint8)
        sh, sw = scaled_banner.shape[:2]
        canvas[300 : 300 + sh, 40 : 40 + sw] = scaled_banner

        res = detector.detect(canvas, threshold=0.78)
        assert res.is_invalid is True
        assert res.score >= 0.78


class TestMultiApiRotation:
    def test_parse_api_tokens_multiline_dedup_and_ignores_comments(self) -> None:
        raw = "tok1\n\n  tok2  \n# note\ntok1\ntok3\n"
        assert app_main.parse_api_tokens(raw) == ["tok1", "tok2", "tok3"]

    def test_save_and_load_multiple_env_tokens(self, tmp_path: Path, monkeypatch) -> None:
        monkeypatch.delenv("VIOTP_API_TOKEN", raising=False)
        monkeypatch.delenv("VIOTP_API_TOKENS", raising=False)
        env_file = tmp_path / ".env"
        env_file.write_text("# header\nOTHER_KEY=1\n", encoding="utf-8")

        app_main.save_env_tokens(["tok1", "tok2", "tok3"], env_file)
        text = env_file.read_text(encoding="utf-8")
        assert "# header" in text
        assert "OTHER_KEY=1" in text
        assert app_main.load_env_tokens(env_file) == ["tok1", "tok2", "tok3"]
        assert app_main.load_env_token(env_file) == "tok1"

    def test_token_pool_rotates_on_insufficient_balance_and_cycles_around(self) -> None:
        from viotp_client import TokenPool

        now = 100.0
        pool = TokenPool(["tokA", "tokB", "tokC"], clock=lambda: now)

        slot, wait_s, _ = pool.current_or_next_ready()
        assert slot is not None and slot.index == 1 and slot.token == "tokA"
        assert wait_s == 0.0

        # #1 runs out of balance -> immediately switch to #2
        pool.mark_cooldown(slot, 420.0, "Hết tiền")
        slot2, wait_s2, _ = pool.current_or_next_ready()
        assert slot2 is not None and slot2.index == 2 and slot2.token == "tokB"
        assert wait_s2 == 0.0

        # +60s, #2 runs out of balance -> immediately switch to #3
        now += 60.0
        pool.mark_cooldown(slot2, 420.0, "Hết tiền")
        slot3, wait_s3, _ = pool.current_or_next_ready()
        assert slot3 is not None and slot3.index == 3 and slot3.token == "tokC"
        assert wait_s3 == 0.0

        # +60s, #3 runs out of balance -> all 3 on cooldown; earliest is #1 (300s left)
        now += 60.0
        pool.mark_cooldown(slot3, 420.0, "Hết tiền")
        slot_none, wait_all, earliest = pool.current_or_next_ready()
        assert slot_none is None
        assert wait_all == pytest.approx(300.0)
        assert earliest is not None and earliest.index == 1

        # +300s -> #1 becomes ready again (cycles around)
        now += 300.0
        slot_back, wait_back, _ = pool.current_or_next_ready()
        assert slot_back is not None and slot_back.index == 1 and wait_back == 0.0

    def test_token_pool_disables_invalid_token_and_stops_when_all_disabled(self) -> None:
        from viotp_client import TokenPool

        pool = TokenPool(["bad1", "bad2"])
        s1, _, _ = pool.current_or_next_ready()
        assert s1 is not None and s1.index == 1
        pool.mark_disabled(s1, "invalid_token")

        s2, wait_s, _ = pool.current_or_next_ready()
        assert s2 is not None and s2.index == 2 and wait_s == 0.0
        pool.mark_disabled(s2, "api_disabled")

        s_end, wait_end, earliest = pool.current_or_next_ready()
        assert s_end is None
        assert wait_end == -1.0
        assert earliest is None
        assert pool.active_count() == 0
