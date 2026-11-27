"""ViOTP API v1 client for renting numbers and checking OTPs."""

from __future__ import annotations

from typing import Any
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
