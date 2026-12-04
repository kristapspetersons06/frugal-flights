"""Unit tests for checked baggage parsing, total-price filtering, and email formatting."""

from __future__ import annotations

import unittest

from deal_processor import extract_booking_options, parse_checked_bag_info
from models import (
    FlightDeal,
    FlightItinerary,
    FlightSegment,
    INCLUDED_CHECKED_BAG_LABEL,
    UNKNOWN_CHECKED_BAG_LABEL,
)
from notifier import build_subject, render_email_html, render_email_text


def _sample_itinerary(price: float = 295.0) -> FlightItinerary:
    seg = FlightSegment(
        departure_airport_id="VIE",
        departure_airport_name="Vienna International Airport",
        departure_time="2027-08-03 10:15",
        arrival_airport_id="BKK",
        arrival_airport_name="Suvarnabhumi Airport",
        arrival_time="2027-08-04 06:15",
        duration_minutes=660,
        airline="Austrian Airlines",
        flight_number="OS 891",
    )
    return FlightItinerary(
        origin_code="VIE",
        origin_name="Vienna International Airport",
        dest_code="BKK",
        dest_name="Suvarnabhumi Airport",
        date="2027-08-03",
        departure_time="2027-08-03 10:15",
        arrival_time="2027-08-04 06:15",
        total_duration_minutes=660,
        discovery_price=price,
        segments=[seg],
        layovers=[],
        airlines=["Austrian Airlines"],
        flight_numbers=["OS 891"],
        booking_token="tok_bag_test",
        google_flights_url="https://www.google.com/travel/flights?hl=en&curr=EUR",
    )


class TestCheckedBaggage(unittest.TestCase):
    def test_parse_checked_bag_included_variants_and_negation_guard(self) -> None:
        for text in (
            "1 free checked bag",
            "2 free checked bags",
            "Checked bag included",
            "1 checked bag included",
            "1st checked bag: Free",
            "1st checked bag: €0",
        ):
            included, fee, label = parse_checked_bag_info([text])
            self.assertTrue(included, msg=f"Expected included=True for {text!r}")
            self.assertEqual(fee, 0.0)
            self.assertEqual(label, INCLUDED_CHECKED_BAG_LABEL)

        for negated in (
            "No free checked bag",
            "0 free checked bags",
            "Checked bag not included",
            "Without checked bag",
        ):
            included, fee, label = parse_checked_bag_info([negated])
            self.assertIsNone(included, msg=f"Negated string must not match included: {negated!r}")
            self.assertIsNone(fee)
            self.assertEqual(label, UNKNOWN_CHECKED_BAG_LABEL)

    def test_free_checked_bag_included_360_passes_under_380(self) -> None:
        itin = _sample_itinerary(price=360.0)
        booking_resp = {
            "search_metadata": {"google_flights_url": "https://www.google.com/travel/flights/test"},
            "booking_options": [
                {
                    "together": {
                        "book_with": "Austrian Airlines",
                        "airline": True,
                        "price": 360,
                        "baggage_prices": ["1 free carry-on", "1 free checked bag"],
                        "booking_request": {"url": "https://www.austrian.com/book"},
                    }
                }
            ],
        }
        options, gf_url = extract_booking_options(booking_resp, itin, max_price_eur=380.0)
        self.assertEqual(len(options), 1)
        opt = options[0]
        self.assertTrue(opt.checked_bag_included)
        self.assertEqual(opt.checked_bag_fee, 0.0)
        self.assertEqual(opt.total_price_with_bag, 360.0)
        self.assertEqual(opt.checked_bag_label, INCLUDED_CHECKED_BAG_LABEL)

        deal = FlightDeal(itinerary=itin, booking_options=options, google_flights_url=gf_url)
        self.assertEqual(
            build_subject(deal),
            "[FLIGHT DEAL] Vienna (VIE) -> Bangkok (BKK) | €360 incl. bag | Aug 3, 2027 (Direct)",
        )
        text_body = render_email_text(deal)
        html_body = render_email_html(deal)
        self.assertIn("Included (€0)", text_body)
        self.assertIn("Estimated Total with 1 Checked Bag: €360", text_body)
        self.assertIn("Included (€0)", html_body)
        self.assertIn("Estimated Total with 1 Checked Bag: €360", html_body)

    def test_paid_bag_pushes_cheap_fare_over_380_limit_and_filters_out(self) -> None:
        itin = _sample_itinerary(price=315.0)
        booking_resp = {
            "booking_options": [
                {
                    # €330 + €65 = €395 -> must be filtered out
                    "together": {
                        "book_with": "Austrian Airlines",
                        "airline": True,
                        "price": 330,
                        "baggage_prices": ["1st checked bag: €65"],
                        "booking_request": {"url": "https://www.austrian.com/330"},
                    }
                },
                {
                    # Exact boundary €315 + €65 = €380 -> must be filtered out (strictly < 380)
                    "together": {
                        "book_with": "Expedia",
                        "price": 315,
                        "baggage_prices": ["1st checked bag: €65"],
                        "booking_request": {"url": "https://www.expedia.com/315"},
                    }
                },
            ]
        }
        options, _ = extract_booking_options(booking_resp, itin, max_price_eur=380.0)
        self.assertEqual(options, [])

    def test_paid_bag_under_380_passes_and_formats_total(self) -> None:
        itin = _sample_itinerary(price=295.0)
        booking_resp = {
            "search_metadata": {"google_flights_url": "https://www.google.com/travel/flights/test"},
            "booking_options": [
                {
                    # €295 + €65 = €360 -> passes (< €380); currency-less "65" + 23kg weight ignored
                    "together": {
                        "book_with": "Austrian Airlines",
                        "airline": True,
                        "price": 295,
                        "baggage_prices": ["1 free carry-on", "1st checked bag (23kg): 65", "2nd checked bag: 95"],
                        "booking_request": {"url": "https://www.austrian.com/295"},
                    }
                }
            ],
        }
        options, gf_url = extract_booking_options(booking_resp, itin, max_price_eur=380.0)
        self.assertEqual(len(options), 1)
        opt = options[0]
        self.assertFalse(opt.checked_bag_included)
        self.assertEqual(opt.checked_bag_fee, 65.0)
        self.assertEqual(opt.total_price_with_bag, 360.0)

        deal = FlightDeal(itinerary=itin, booking_options=options, google_flights_url=gf_url)
        self.assertEqual(
            build_subject(deal),
            "[FLIGHT DEAL] Vienna (VIE) -> Bangkok (BKK) | €360 incl. bag | Aug 3, 2027 (Direct)",
        )
        text_body = render_email_text(deal)
        html_body = render_email_html(deal)
        self.assertIn("Base ticket: €295", text_body)
        self.assertIn("+€65 estimated", text_body)
        self.assertIn("Estimated Total with 1 Checked Bag: €360", text_body)
        self.assertIn("Checked Luggage", html_body)
        self.assertIn("Estimated Total with 1 Checked Bag: €360", html_body)

    def test_range_bag_fee_uses_conservative_upper_bound_and_fallback_to_top_level(self) -> None:
        itin = _sample_itinerary(price=290.0)
        booking_resp = {
            "baggage_prices": {
                "together": ["1 free carry-on", "1st checked bag: 50-80"],
            },
            "booking_options": [
                {
                    # Option only lists carry-on; inherits top-level range 50-80 -> upper bound 80 -> 290+80=370
                    "together": {
                        "book_with": "Expedia",
                        "price": 290,
                        "baggage_prices": ["1 free carry-on"],
                        "booking_request": {"url": "https://www.expedia.com/290"},
                    }
                },
                {
                    # Range pushes 305 + 80 = 385 -> filtered out
                    "together": {
                        "book_with": "Booking.com",
                        "price": 305,
                        "booking_request": {"url": "https://www.booking.com/305"},
                    }
                },
            ],
        }
        options, _ = extract_booking_options(booking_resp, itin, max_price_eur=380.0)
        self.assertEqual(len(options), 1)
        self.assertEqual(options[0].provider, "Expedia")
        self.assertFalse(options[0].checked_bag_included)
        self.assertEqual(options[0].checked_bag_fee, 80.0)
        self.assertEqual(options[0].total_price_with_bag, 370.0)
        self.assertIn("1st checked bag: 50-80", options[0].checked_bag_label)

    def test_missing_baggage_prices_keeps_option_under_380_with_warning(self) -> None:
        itin = _sample_itinerary(price=340.0)
        booking_resp = {
            "search_metadata": {"google_flights_url": "https://www.google.com/travel/flights/missing-bag"},
            "booking_options": [
                {
                    "together": {
                        "book_with": "Trip.com",
                        "price": 340,
                        "booking_request": {"url": "https://www.trip.com/340"},
                    }
                }
            ],
        }
        options, gf_url = extract_booking_options(booking_resp, itin, max_price_eur=380.0)
        self.assertEqual(len(options), 1)
        opt = options[0]
        self.assertIsNone(opt.checked_bag_included)
        self.assertIsNone(opt.checked_bag_fee)
        self.assertEqual(opt.checked_bag_label, UNKNOWN_CHECKED_BAG_LABEL)
        self.assertEqual(opt.total_price_with_bag, 340.0)

        deal = FlightDeal(itinerary=itin, booking_options=options, google_flights_url=gf_url)
        self.assertEqual(
            build_subject(deal),
            "[FLIGHT DEAL] Vienna (VIE) -> Bangkok (BKK) | €340 (+ bag fee) | Aug 3, 2027 (OTA)",
        )
        text_body = render_email_text(deal)
        html_body = render_email_html(deal)
        self.assertIn("Checked bag fee not listed — verify before booking", text_body)
        self.assertIn("Estimated Total with 1 Checked Bag: €340 (+ bag fee)", text_body)
        self.assertIn("Checked bag fee was not listed by Google Flights", html_body)


if __name__ == "__main__":
    unittest.main()
