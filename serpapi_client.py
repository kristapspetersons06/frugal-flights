"""Standard-library HTTP client for the SerpApi Google Flights API."""

from __future__ import annotations

import json
import logging
import ssl
import time
import urllib.error
import urllib.parse
import urllib.request
from typing import Any

from config import (
    CURRENCY,
    FLIGHT_TYPE_ONE_WAY,
    LANGUAGE,
    SERPAPI_ENDPOINT,
    SERPAPI_ENGINE,
    SORT_BY_PRICE,
)

try:
    import certifi
except ImportError:  # pragma: no cover - optional fallback when certifi is absent
    certifi = None  # type: ignore[assignment]

logger = logging.getLogger(__name__)


class SerpApiError(RuntimeError):
    """Raised when SerpApi fails or returns a non-recoverable API error."""


def _build_ssl_context() -> ssl.SSLContext:
    """Build default SSL context honoring system CAs / SSL_CERT_FILE, with certifi fallback."""
    ctx = ssl.create_default_context()
    if certifi is not None and ctx.cert_store_stats().get("x509_ca", 0) == 0:
        ctx.load_verify_locations(cafile=certifi.where())
    return ctx


class SerpApiClient:
    """Thin stdlib HTTP wrapper for SerpApi Google Flights discovery and booking lookups."""

    def __init__(
        self,
        api_key: str,
        endpoint: str = SERPAPI_ENDPOINT,
        timeout_seconds: int = 30,
        max_retries: int = 3,
        retry_backoff_seconds: float = 1.0,
    ) -> None:
        if not api_key or not api_key.strip():
            raise ValueError("SERPAPI_KEY must be a non-empty string")
        self.api_key = api_key.strip()
        self.endpoint = endpoint
        self.timeout_seconds = timeout_seconds
        self.max_retries = max(1, max_retries)
        self.retry_backoff_seconds = max(0.0, retry_backoff_seconds)
        self._ssl_context = _build_ssl_context()

    def _redact(self, text: str) -> str:
        return text.replace(self.api_key, "***REDACTED***")

    def _request_json(self, params: dict[str, str]) -> dict[str, Any]:
        query_params = dict(params)
        query_params["api_key"] = self.api_key

        debug_params = {k: ("***REDACTED***" if k == "api_key" else v) for k, v in query_params.items()}
        url = f"{self.endpoint}?{urllib.parse.urlencode(query_params)}"

        last_exc: Exception | None = None
        for attempt in range(self.max_retries):
            try:
                logger.debug("Requesting SerpApi Google Flights params=%s", debug_params)
                req = urllib.request.Request(
                    url,
                    headers={
                        "Accept": "application/json",
                        "User-Agent": "flight-deal-tracker/1.0",
                    },
                    method="GET",
                )
                with urllib.request.urlopen(
                    req,
                    timeout=self.timeout_seconds,
                    context=self._ssl_context,
                ) as response:
                    raw_body = response.read().decode("utf-8")

                payload = json.loads(raw_body)
                if not isinstance(payload, dict):
                    raise SerpApiError("Unexpected non-object JSON payload from SerpApi")

                if "error" in payload and payload["error"]:
                    error_msg = self._redact(str(payload["error"]))
                    if "hasn't returned any results" in error_msg.lower():
                        logger.info("SerpApi returned no flights for query %s: %s", debug_params, error_msg)
                        return {}
                    raise SerpApiError(f"SerpApi returned error: {error_msg}")

                return payload

            except urllib.error.HTTPError as exc:
                body_snippet = ""
                try:
                    body_snippet = self._redact(exc.read().decode("utf-8", errors="replace")[:300])
                except Exception:
                    pass
                status = exc.code
                if status == 429 or 500 <= status < 600:
                    last_exc = SerpApiError(f"HTTP {status} from SerpApi: {body_snippet}")
                    if attempt + 1 < self.max_retries:
                        sleep_for = self.retry_backoff_seconds * (2**attempt)
                        logger.warning(
                            "Transient HTTP %s from SerpApi (attempt %d/%d); retrying in %.1fs",
                            status,
                            attempt + 1,
                            self.max_retries,
                            sleep_for,
                        )
                        if sleep_for > 0:
                            time.sleep(sleep_for)
                        continue
                    raise last_exc from exc
                raise SerpApiError(f"HTTP {status} from SerpApi: {body_snippet}") from exc

            except (urllib.error.URLError, TimeoutError, json.JSONDecodeError) as exc:
                last_exc = SerpApiError(f"Network/JSON error contacting SerpApi: {self._redact(str(exc))}")
                if attempt + 1 < self.max_retries:
                    sleep_for = self.retry_backoff_seconds * (2**attempt)
                    logger.warning(
                        "Transient SerpApi error (attempt %d/%d): %s; retrying in %.1fs",
                        attempt + 1,
                        self.max_retries,
                        self._redact(str(exc)),
                        sleep_for,
                    )
                    if sleep_for > 0:
                        time.sleep(sleep_for)
                    continue
                raise last_exc from exc

        raise last_exc or SerpApiError("SerpApi request failed after retries")

    def search_flights(
        self,
        departure_id: str,
        arrival_id: str,
        outbound_date: str,
    ) -> dict[str, Any]:
        """Step 1: Search one-way flights in EUR for a batched origin/destination query."""
        return self._request_json(
            {
                "engine": SERPAPI_ENGINE,
                "type": FLIGHT_TYPE_ONE_WAY,
                "currency": CURRENCY,
                "hl": LANGUAGE,
                "sort_by": SORT_BY_PRICE,
                "departure_id": departure_id,
                "arrival_id": arrival_id,
                "outbound_date": outbound_date,
            }
        )

    def get_booking_options(
        self,
        booking_token: str,
        departure_id: str,
        arrival_id: str,
        outbound_date: str,
    ) -> dict[str, Any]:
        """Step 2: Fetch detailed booking providers and redirect metadata for a selected itinerary."""
        if not booking_token:
            raise ValueError("booking_token must be non-empty")
        return self._request_json(
            {
                "engine": SERPAPI_ENGINE,
                "type": FLIGHT_TYPE_ONE_WAY,
                "currency": CURRENCY,
                "hl": LANGUAGE,
                "departure_id": departure_id,
                "arrival_id": arrival_id,
                "outbound_date": outbound_date,
                "booking_token": booking_token,
            }
        )
