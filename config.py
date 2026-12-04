"""Configuration and environment loading for the flight deal automation tool."""

from __future__ import annotations

import os
from dataclasses import dataclass, field
from datetime import date, timedelta
from pathlib import Path
from typing import Iterable

# ---------------------------------------------------------------------------
# SerpApi & Search Scope Constants
# ---------------------------------------------------------------------------

SERPAPI_ENDPOINT = "https://serpapi.com/search.json"
SERPAPI_ENGINE = "google_flights"
FLIGHT_TYPE_ONE_WAY = "2"
CURRENCY = "EUR"
LANGUAGE = "en"
SORT_BY_PRICE = "2"

SEARCH_START_DATE = "2027-08-01"
SEARCH_END_DATE = "2027-08-07"

MAX_PRICE_EUR: float = 320.0
MIN_PRICE_DROP_EUR: float = 10.0

DEFAULT_RECIPIENT_EMAIL = "Kristaps.petersons06@gmail.com"
DEFAULT_SEEN_DEALS_FILE = "seen_deals.json"

SMTP_HOST = "smtp.gmail.com"
SMTP_PORT = 587

# ---------------------------------------------------------------------------
# Batched Origin & Destination Airports
# ---------------------------------------------------------------------------
# Comma-separated IATA batches minimize SerpApi credit consumption:
# 2 origin batches x 2 destination batches x 7 days = 28 Step 1 queries
# instead of 9 x 13 x 7 = 819 single-route queries.
#
# Note: If Google Flights ever truncates results for the 7-airport Thailand
# batch on high-volume routes, you can split "thailand" into two smaller batches:
#   "thailand_main": ["BKK", "DMK", "HKT", "CNX"],
#   "thailand_south": ["USM", "KBV", "HDY"],

ORIGIN_BATCHES: dict[str, list[str]] = {
    "europe_central_greece": ["AMS", "VIE", "ATH", "SKG"],
    "germany_hubs": ["FRA", "MUC", "BER", "DUS", "HAM"],
}

DESTINATION_BATCHES: dict[str, list[str]] = {
    "thailand": ["BKK", "DMK", "HKT", "CNX", "USM", "KBV", "HDY"],
    "vietnam": ["HAN", "SGN", "DAD", "CXR", "PQC", "HPH"],
}

# ---------------------------------------------------------------------------
# Trusted Third-Party Booking Sites (OTAs)
# ---------------------------------------------------------------------------
# Direct airline booking is always prioritized first. Any third-party agency not
# matching the airline itself or this allowlist is filtered out.

TRUSTED_OTAS: list[str] = [
    "Expedia",
    "Booking.com",
    "Trip.com",
    "Agoda",
    "Priceline",
    "Traveloka",
    "Opodo",
    "eDreams",
]

# ---------------------------------------------------------------------------
# Airport Metadata: IATA Code -> (City, Airport Name, Country)
# ---------------------------------------------------------------------------

AIRPORT_INFO: dict[str, tuple[str, str, str]] = {
    # Origins: Central Europe & Greece
    "AMS": ("Amsterdam", "Amsterdam Schiphol", "Netherlands"),
    "FRA": ("Frankfurt", "Frankfurt Airport", "Germany"),
    "MUC": ("Munich", "Munich Airport", "Germany"),
    "BER": ("Berlin", "Berlin Brandenburg", "Germany"),
    "DUS": ("Düsseldorf", "Düsseldorf Airport", "Germany"),
    "HAM": ("Hamburg", "Hamburg Airport", "Germany"),
    "VIE": ("Vienna", "Vienna International", "Austria"),
    "ATH": ("Athens", "Athens International", "Greece"),
    "SKG": ("Thessaloniki", "Thessaloniki Macedonia", "Greece"),
    # Destinations: Thailand
    "BKK": ("Bangkok", "Suvarnabhumi Airport", "Thailand"),
    "DMK": ("Bangkok", "Don Mueang International", "Thailand"),
    "HKT": ("Phuket", "Phuket International", "Thailand"),
    "CNX": ("Chiang Mai", "Chiang Mai International", "Thailand"),
    "USM": ("Koh Samui", "Samui International", "Thailand"),
    "KBV": ("Krabi", "Krabi International", "Thailand"),
    "HDY": ("Hat Yai", "Hat Yai International", "Thailand"),
    # Destinations: Vietnam
    "HAN": ("Hanoi", "Noi Bai International", "Vietnam"),
    "SGN": ("Ho Chi Minh City", "Tan Son Nhat International", "Vietnam"),
    "DAD": ("Da Nang", "Da Nang International", "Vietnam"),
    "CXR": ("Nha Trang", "Cam Ranh International", "Vietnam"),
    "PQC": ("Phu Quoc", "Phu Quoc International", "Vietnam"),
    "HPH": ("Hai Phong", "Cat Bi International", "Vietnam"),
}


def get_search_dates(
    start_date: str = SEARCH_START_DATE,
    end_date: str = SEARCH_END_DATE,
) -> list[str]:
    """Return inclusive ISO date strings from start_date through end_date."""
    start = date.fromisoformat(start_date)
    end = date.fromisoformat(end_date)
    if end < start:
        raise ValueError(f"SEARCH_END_DATE ({end_date}) cannot precede SEARCH_START_DATE ({start_date})")
    days = (end - start).days + 1
    return [(start + timedelta(days=offset)).isoformat() for offset in range(days)]


def get_airport_city(code: str, fallback_name: str = "") -> str:
    """Resolve the display city name for an IATA airport code."""
    normalized = (code or "").strip().upper()
    if normalized in AIRPORT_INFO:
        return AIRPORT_INFO[normalized][0]
    if fallback_name:
        return fallback_name
    return normalized or "Unknown"


def get_airport_display_name(code: str, fallback_name: str = "") -> str:
    """Resolve the human-friendly airport name for an IATA airport code."""
    normalized = (code or "").strip().upper()
    if normalized in AIRPORT_INFO:
        return AIRPORT_INFO[normalized][1]
    return fallback_name or normalized


def load_env_file(path: Path | str = Path(".env")) -> None:
    """Load key=value pairs from a .env file without overriding existing env vars."""
    env_path = Path(path)
    if not env_path.is_file():
        return

    for raw_line in env_path.read_text(encoding="utf-8").splitlines():
        line = raw_line.strip()
        if not line or line.startswith("#"):
            continue
        if line.startswith("export "):
            line = line[len("export ") :].strip()
        if "=" not in line:
            continue

        key, value = line.split("=", 1)
        key = key.strip()
        value = value.strip()
        if not key:
            continue

        if len(value) >= 2 and value[0] == value[-1] and value[0] in {"'", '"'}:
            value = value[1:-1]

        os.environ.setdefault(key, value)


def _copy_batches(batches: dict[str, Iterable[str]]) -> dict[str, list[str]]:
    return {name: list(codes) for name, codes in batches.items()}


@dataclass
class AppConfig:
    """Runtime configuration for the flight deal checker."""

    serpapi_key: str = ""
    gmail_user: str = ""
    gmail_app_password: str = ""
    recipient_email: str = DEFAULT_RECIPIENT_EMAIL
    smtp_host: str = SMTP_HOST
    smtp_port: int = SMTP_PORT
    max_price_eur: float = MAX_PRICE_EUR
    min_price_drop_eur: float = MIN_PRICE_DROP_EUR
    seen_deals_file: Path = Path(DEFAULT_SEEN_DEALS_FILE)
    origin_batches: dict[str, list[str]] = field(default_factory=lambda: _copy_batches(ORIGIN_BATCHES))
    destination_batches: dict[str, list[str]] = field(
        default_factory=lambda: _copy_batches(DESTINATION_BATCHES)
    )
    search_dates: list[str] = field(default_factory=get_search_dates)
    trusted_otas: list[str] = field(default_factory=lambda: list(TRUSTED_OTAS))


def load_config(
    env_file: Path | str | None = Path(".env"),
    max_price_eur: float | None = None,
    seen_deals_file: Path | str | None = None,
    recipient_email: str | None = None,
) -> AppConfig:
    """Build AppConfig from environment variables (and optional .env file)."""
    if env_file is not None:
        load_env_file(env_file)

    serpapi_key = os.environ.get("SERPAPI_KEY", "").strip()
    gmail_user = (os.environ.get("GMAIL_USER") or os.environ.get("SMTP_USER") or "").strip()
    gmail_app_password = (
        os.environ.get("GMAIL_APP_PASSWORD") or os.environ.get("SMTP_PASSWORD") or ""
    ).strip()
    resolved_recipient = (
        recipient_email
        or os.environ.get("RECIPIENT_EMAIL")
        or DEFAULT_RECIPIENT_EMAIL
    ).strip()

    smtp_host = (os.environ.get("SMTP_HOST") or SMTP_HOST).strip()
    smtp_port_raw = os.environ.get("SMTP_PORT", str(SMTP_PORT)).strip()
    smtp_port = int(smtp_port_raw) if smtp_port_raw else SMTP_PORT

    resolved_max_price = (
        float(max_price_eur)
        if max_price_eur is not None
        else float(os.environ.get("MAX_PRICE_EUR", str(MAX_PRICE_EUR)))
    )
    resolved_min_drop = float(os.environ.get("MIN_PRICE_DROP_EUR", str(MIN_PRICE_DROP_EUR)))

    resolved_seen_path = Path(
        seen_deals_file
        or os.environ.get("SEEN_DEALS_FILE")
        or DEFAULT_SEEN_DEALS_FILE
    )

    return AppConfig(
        serpapi_key=serpapi_key,
        gmail_user=gmail_user,
        gmail_app_password=gmail_app_password,
        recipient_email=resolved_recipient,
        smtp_host=smtp_host,
        smtp_port=smtp_port,
        max_price_eur=resolved_max_price,
        min_price_drop_eur=resolved_min_drop,
        seen_deals_file=resolved_seen_path,
    )
