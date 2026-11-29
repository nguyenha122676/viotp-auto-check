"""ViOTP API v1 client for renting numbers and checking OTPs."""

from __future__ import annotations

from dataclasses import dataclass
import time
from typing import Any, Callable
import requests


class ViOTPError(Exception):
    """Exception raised when ViOTP API returns a non-2xx response."""

    def __init__(
        self,
        status: int,
        code: str,
        detail: str,
        retry_after: float | None = None,
    ) -> None:
        self.status = status
        self.code = code
        self.detail = detail
        self.retry_after = retry_after
        super().__init__(f"[{status}] {code}: {detail}")


def format_phone_with_zero(phone: str, country_iso: str = "VN") -> str:
    """Normalize a phone number to include a leading '0' for VN numbers."""
    cleaned = str(phone).strip()
    if not cleaned:
        return cleaned
    if country_iso.upper() == "VN":
        if cleaned.startswith("+84"):
            cleaned = cleaned[3:]
        elif cleaned.startswith("84") and len(cleaned) >= 11:
            cleaned = cleaned[2:]
        if not cleaned.startswith("0"):
            cleaned = "0" + cleaned
    return cleaned


class ViOTPClient:
    """HTTP client for ViOTP v1 API (https://api.viotp.net)."""

    def __init__(
        self,
        token: str,
        base_url: str = "https://api.viotp.net",
        timeout: float = 30.0,
        session: requests.Session | None = None,
    ) -> None:
        self.token = token.strip()
        self.base_url = base_url.rstrip("/")
        self.timeout = timeout
        self.session = session or requests.Session()

    def _request(
        self,
        method: str,
        path: str,
        body: dict[str, Any] | None = None,
        params: dict[str, Any] | None = None,
    ) -> Any:
        url = f"{self.base_url}{path}"
        headers = {
            "Authorization": f"Bearer {self.token}",
            "Accept": "application/json",
        }
        if body is not None:
            headers["Content-Type"] = "application/json"

        res = self.session.request(
            method=method,
            url=url,
            headers=headers,
            json=body,
            params=params,
            timeout=self.timeout,
        )

        data: Any = None
        try:
            data = res.json()
        except ValueError:
            data = None

        if not res.ok:
            retry_after: float | None = None
            raw_retry = res.headers.get("Retry-After")
            if raw_retry is not None:
                try:
                    retry_after = float(raw_retry)
                except ValueError:
                    retry_after = None

            if isinstance(data, dict):
                code = str(data.get("code") or f"http_{res.status_code}")
                detail = str(data.get("detail") or data.get("title") or res.text)
            else:
                code = f"http_{res.status_code}"
                detail = res.text or f"HTTP {res.status_code}"

            raise ViOTPError(
                status=res.status_code,
                code=code,
                detail=detail,
                retry_after=retry_after,
            )

        return data

    def get_balance(self) -> int:
        """Return current account balance in VND."""
        data = self._request("GET", "/v1/balance")
        return int(data["balance"])

    def get_carriers(self) -> list[dict[str, Any]]:
        """Return available carriers."""
        data = self._request("GET", "/v1/carriers")
        return list(data)

    def get_services(self) -> list[dict[str, Any]]:
        """Return available services open to the API."""
        data = self._request("GET", "/v1/services")
        return list(data)

    def rent_number(
        self,
        service_id: int,
        carriers: list[str] | None = None,
        include_prefixes: list[str] | None = None,
        exclude_prefixes: list[str] | None = None,
    ) -> dict[str, Any]:
        """Rent a new phone number and attach normalized 'phone_display'."""
        payload: dict[str, Any] = {"serviceId": int(service_id)}
        if carriers:
            payload["carriers"] = [c.strip().upper() for c in carriers if c.strip()]
        if include_prefixes:
            payload["includePrefixes"] = [p.strip() for p in include_prefixes if p.strip()]
        if exclude_prefixes:
            payload["excludePrefixes"] = [p.strip() for p in exclude_prefixes if p.strip()]

        data = self._request("POST", "/v1/rentals", body=payload)
        raw_phone = data.get("phone") or data.get("phoneLocal") or ""
        country_iso = str(data.get("countryIso", "VN"))
        data["phone_display"] = format_phone_with_zero(raw_phone, country_iso)
        return data

    def get_rental(self, rental_id: int) -> dict[str, Any]:
        """Get status and OTP details for a rental."""
        return self._request("GET", f"/v1/rentals/{int(rental_id)}")


@dataclass
class TokenSlot:
    """State of a single ViOTP API token inside a rotating pool."""

    index: int
    token: str
    cooldown_until: float = 0.0
    cooldown_reason: str = ""
    disabled: bool = False
    last_rent_ts: float = 0.0

    @property
    def masked(self) -> str:
        if len(self.token) >= 10:
            return f"#{self.index} ({self.token[:4]}...{self.token[-4:]})"
        return f"#{self.index}"


class TokenPool:
    """Round-robin pool of ViOTP API tokens with per-token cooldown and disable support."""

    def __init__(
        self,
        tokens: list[str],
        clock: Callable[[], float] = time.monotonic,
    ) -> None:
        cleaned = [t.strip() for t in tokens if t and t.strip()]
        if not cleaned:
            raise ValueError("TokenPool requires at least one token")
        self._slots = [TokenSlot(index=i + 1, token=tok) for i, tok in enumerate(cleaned)]
        self._cursor = 0
        self._clock = clock

    def active_count(self) -> int:
        """Return number of non-disabled tokens in the pool."""
        return sum(1 for s in self._slots if not s.disabled)

    def current_or_next_ready(self) -> tuple[TokenSlot | None, float, TokenSlot | None]:
        """Return (ready_slot, 0.0, None) or (None, wait_seconds, earliest_slot), or (None, -1.0, None) if all disabled."""
        active = [s for s in self._slots if not s.disabled]
        if not active:
            return (None, -1.0, None)

        now = self._clock()
        n = len(self._slots)
        for offset in range(n):
            idx = (self._cursor + offset) % n
            slot = self._slots[idx]
            if not slot.disabled and slot.cooldown_until <= now:
                self._cursor = idx
                return (slot, 0.0, None)

        earliest = min(active, key=lambda s: s.cooldown_until)
        wait_s = max(0.0, earliest.cooldown_until - now)
        return (None, wait_s, earliest)

    def mark_cooldown(self, slot: TokenSlot, seconds: float, reason: str = "") -> None:
        """Put `slot` on cooldown and advance the cursor to the next token."""
        slot.cooldown_until = self._clock() + max(0.0, float(seconds))
        slot.cooldown_reason = reason
        self._cursor = (self._slots.index(slot) + 1) % len(self._slots)

    def mark_disabled(self, slot: TokenSlot, reason: str = "") -> None:
        """Permanently disable `slot` for this run and advance cursor to next token."""
        slot.disabled = True
        slot.cooldown_reason = reason
        self._cursor = (self._slots.index(slot) + 1) % len(self._slots)
