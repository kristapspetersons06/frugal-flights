"""Unit tests for JSON-backed deduplication and the >= €10 price-drop re-alert rule."""

from __future__ import annotations

import tempfile
import unittest
from pathlib import Path

from models import FlightItinerary, FlightSegment
from storage import SeenDealsStore, build_deal_key, build_itinerary_key


def _make_itinerary(
    origin: str = "VIE",
    dest: str = "BKK",
    date: str = "2027-08-03",
    airlines: list[str] | None = None,
    flight_numbers: list[str] | None = None,
    price: float = 289.0,
) -> FlightItinerary:
    airlines_list = airlines if airlines is not None else ["Austrian Airlines", "Thai Airways"]
    flights_list = flight_numbers if flight_numbers is not None else ["OS 891", "TG 921"]
    seg = FlightSegment(
        departure_airport_id=origin,
        departure_airport_name="Vienna",
        departure_time=f"{date} 10:15",
        arrival_airport_id=dest,
        arrival_airport_name="Bangkok",
        arrival_time=f"{date} 23:45",
        duration_minutes=810,
        airline=airlines_list[0],
        flight_number=flights_list[0],
    )
    return FlightItinerary(
        origin_code=origin,
        origin_name="Vienna",
        dest_code=dest,
        dest_name="Bangkok",
        date=date,
        departure_time=f"{date} 10:15",
        arrival_time=f"{date} 23:45",
        total_duration_minutes=810,
        discovery_price=price,
        segments=[seg],
        layovers=[],
        airlines=airlines_list,
        flight_numbers=flights_list,
        booking_token="tok_test",
    )


class TestDeduplication(unittest.TestCase):
    def test_key_normalization_ignores_flight_number_spaces_and_case(self) -> None:
        key1 = build_deal_key(
            "vie",
            "bkk",
            "2027-08-03",
            ["Austrian Airlines", "Thai Airways"],
            ["os 891", "tg 921"],
        )
        key2 = build_deal_key(
            "VIE",
            "BKK",
            "2027-08-03",
            ["austrian airlines", "thai airways"],
            ["OS891", "TG921"],
        )
        self.assertEqual(key1, key2)

    def test_distinct_keys_for_date_origin_and_flight_numbers(self) -> None:
        base = build_itinerary_key(_make_itinerary())
        diff_date = build_itinerary_key(_make_itinerary(date="2027-08-04"))
        diff_origin = build_itinerary_key(_make_itinerary(origin="AMS"))
        diff_flight = build_itinerary_key(_make_itinerary(flight_numbers=["OS 893", "TG 921"]))

        self.assertEqual(len({base, diff_date, diff_origin, diff_flight}), 4)

    def test_empty_or_missing_file_initializes_cleanly_and_persists(self) -> None:
        with tempfile.TemporaryDirectory() as tmpdir:
            seen_path = Path(tmpdir) / "seen_deals.json"

            store = SeenDealsStore(seen_path)
            itin = _make_itinerary(price=289.0)
            key = build_itinerary_key(itin)

            self.assertTrue(store.should_alert(key, 289.0, min_drop_eur=10.0))
            store.record_alert(itin, price=289.0, source_type="direct")

            # Reload from disk and verify persistence + >= €10 price drop logic
            reloaded = SeenDealsStore(seen_path)
            self.assertEqual(reloaded.get_previous_price(key), 289.0)

            # Same price, price increase, €9 drop, €9.99 drop -> suppressed
            self.assertFalse(reloaded.should_alert(key, 289.0, min_drop_eur=10.0))
            self.assertFalse(reloaded.should_alert(key, 305.0, min_drop_eur=10.0))
            self.assertFalse(reloaded.should_alert(key, 280.0, min_drop_eur=10.0))
            self.assertFalse(reloaded.should_alert(key, 279.01, min_drop_eur=10.0))

            # Exact €10 drop and €25 drop -> must alert
            self.assertTrue(reloaded.should_alert(key, 279.0, min_drop_eur=10.0))
            self.assertTrue(reloaded.should_alert(key, 264.0, min_drop_eur=10.0))

            # Blank existing file should also initialize cleanly without JSONDecodeError
            empty_path = Path(tmpdir) / "empty_seen.json"
            empty_path.write_text("", encoding="utf-8")
            empty_store = SeenDealsStore(empty_path)
            self.assertTrue(empty_store.should_alert(key, 289.0))


if __name__ == "__main__":
    unittest.main()
