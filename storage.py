"""Persistent deduplication storage backed by seen_deals.json."""

from __future__ import annotations

import json
import os
import tempfile
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

from config import MIN_PRICE_DROP_EUR
from models import FlightItinerary

_FLOAT_EPSILON = 1e-9


def _normalize_airlines_field(airlines: list[str] | str) -> str:
    if isinstance(airlines, str):
        parts = [part.strip() for part in airlines.split("+") if part.strip()]
    else:
        parts = [str(part).strip() for part in airlines if str(part).strip()]

    deduped: list[str] = []
    seen: set[str] = set()
    for part in parts:
        lowered = " ".join(part.split()).lower()
        if lowered not in seen:
            seen.add(lowered)
            deduped.append(lowered)
    return "+".join(deduped)


def _normalize_flight_numbers_field(flight_numbers: list[str] | str) -> list[str]:
    if isinstance(flight_numbers, str):
        raw_items = [item for item in flight_numbers.split("|") if item.strip()]
    else:
        raw_items = [str(item) for item in flight_numbers if str(item).strip()]
    return ["".join(item.split()).upper() for item in raw_items]


def build_deal_key(
    origin: str,
    destination: str,
    date: str,
    airlines: list[str] | str,
    flight_numbers: list[str] | str,
) -> str:
    """Build deterministic dedup key from (origin, destination, date, airline, flight_numbers)."""
    norm_origin = origin.strip().upper()
    norm_dest = destination.strip().upper()
    norm_date = date.strip()
    norm_airline = _normalize_airlines_field(airlines)
    norm_flights = "|".join(_normalize_flight_numbers_field(flight_numbers))
    return f"{norm_origin}|{norm_dest}|{norm_date}|{norm_airline}|{norm_flights}"


def build_itinerary_key(itinerary: FlightItinerary) -> str:
    """Build deterministic dedup key directly from a FlightItinerary."""
    return build_deal_key(
        origin=itinerary.origin_code,
        destination=itinerary.dest_code,
        date=itinerary.date,
        airlines=itinerary.airlines,
        flight_numbers=itinerary.flight_numbers,
    )


class SeenDealsStore:
    """JSON-backed persistence tracking previously alerted deals and prices."""

    def __init__(self, file_path: Path | str = Path("seen_deals.json")) -> None:
        self.file_path = Path(file_path)
        self._records: dict[str, dict[str, Any]] = {}
        self.load()

    def load(self) -> None:
        """Load seen deals from disk, initializing cleanly if missing or empty."""
        if not self.file_path.exists():
            self._records = {}
            return

        content = self.file_path.read_text(encoding="utf-8").strip()
        if not content:
            self._records = {}
            return

        data = json.loads(content)
        if not isinstance(data, dict):
            raise ValueError(f"Expected JSON object in {self.file_path}, got {type(data).__name__}")
        self._records = data

    def save(self) -> None:
        """Atomically persist seen deals to disk with stable key ordering."""
        self.file_path.parent.mkdir(parents=True, exist_ok=True)
        serialized = json.dumps(self._records, indent=2, sort_keys=True) + "\n"

        fd, tmp_path = tempfile.mkstemp(
            prefix=f".{self.file_path.name}.",
            suffix=".tmp",
            dir=str(self.file_path.parent),
            text=True,
        )
        try:
            with os.fdopen(fd, "w", encoding="utf-8") as handle:
                handle.write(serialized)
            os.replace(tmp_path, self.file_path)
        except Exception:
            if os.path.exists(tmp_path):
                os.unlink(tmp_path)
            raise

    def get_record(self, key: str) -> dict[str, Any] | None:
        return self._records.get(key)

    def get_previous_price(self, key: str) -> float | None:
        record = self._records.get(key)
        if not isinstance(record, dict):
            return None
        val = record.get("last_alerted_price")
        if isinstance(val, (int, float)) and not isinstance(val, bool):
            return float(val)
        return None

    def should_alert(
        self,
        key: str,
        new_price: float,
        min_drop_eur: float = MIN_PRICE_DROP_EUR,
    ) -> bool:
        """Return True if never alerted before or price dropped by >= min_drop_eur."""
        previous_price = self.get_previous_price(key)
        if previous_price is None:
            return True
        return float(new_price) <= (previous_price - float(min_drop_eur) + _FLOAT_EPSILON)

    def should_fetch_step2(
        self,
        key: str,
        discovery_price: float,
        min_drop_eur: float = MIN_PRICE_DROP_EUR,
    ) -> bool:
        """Return True if Step 2 lookup is needed based on prior total/discovery prices."""
        record = self._records.get(key)
        if not isinstance(record, dict):
            return True
        prev_total = self.get_previous_price(key)
        if prev_total is None:
            return True
        if not self.should_alert(key, discovery_price, min_drop_eur):
            return False
        last_disc = record.get("last_discovery_price")
        if (
            isinstance(last_disc, (int, float))
            and not isinstance(last_disc, bool)
            and prev_total > float(last_disc)
        ):
            return float(discovery_price) <= (float(last_disc) - float(min_drop_eur) + _FLOAT_EPSILON)
        return True

    def record_alert(
        self,
        itinerary: FlightItinerary,
        price: float,
        source_type: str,
        base_price: float | None = None,
        checked_bag_fee: float | None = None,
    ) -> None:
        """Record a successfully sent alert and save atomically to disk."""
        key = build_itinerary_key(itinerary)
        now_iso = datetime.now(timezone.utc).replace(microsecond=0).isoformat()
        existing = self._records.get(key, {})

        first_seen_at = existing.get("first_seen_at", now_iso)
        alert_count = int(existing.get("alert_count", 0)) + 1

        self._records[key] = {
            "origin": itinerary.origin_code.strip().upper(),
            "destination": itinerary.dest_code.strip().upper(),
            "date": itinerary.date.strip(),
            "airline": " + ".join(itinerary.airlines),
            "flight_numbers": _normalize_flight_numbers_field(itinerary.flight_numbers),
            "last_alerted_price": float(price),
            "last_alerted_base_price": float(base_price) if base_price is not None else float(price),
            "last_checked_bag_fee": float(checked_bag_fee) if checked_bag_fee is not None else None,
            "last_discovery_price": float(itinerary.discovery_price),
            "best_source_type": source_type,
            "first_seen_at": first_seen_at,
            "last_alerted_at": now_iso,
            "alert_count": alert_count,
        }
        self.save()
