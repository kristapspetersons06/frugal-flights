"""Unit tests for strict < €320 price filtering in Step 1 and Step 2."""

from __future__ import annotations

import unittest

from deal_processor import extract_booking_options, extract_qualifying_itineraries
from tests.fixtures import STEP1_DISCOVERY_RESPONSE, STEP2_BOOKING_DIRECT_AND_OTA, clone_fixture


class TestPriceFilter(unittest.TestCase):
    def test_extracts_strictly_below_320_from_best_and_other_flights(self) -> None:
        response = clone_fixture(STEP1_DISCOVERY_RESPONSE)
        itineraries = extract_qualifying_itineraries(
            response=response,
            outbound_date="2027-08-03",
            max_price_eur=320.0,
        )

        self.assertEqual(len(itineraries), 2)
        by_origin = {itin.origin_code: itin for itin in itineraries}
        self.assertIn("VIE", by_origin)
        self.assertIn("ATH", by_origin)
        self.assertEqual(by_origin["VIE"].discovery_price, 289.0)
        self.assertEqual(by_origin["ATH"].discovery_price, 319.5)

        # Boundary €320, €450, and None price must be excluded
        self.assertNotIn("FRA", by_origin)
        self.assertNotIn("MUC", by_origin)
        self.assertNotIn("AMS", by_origin)

    def test_rejects_boolean_and_320_01_prices(self) -> None:
        response = {
            "best_flights": [
                {
                    "flights": [
                        {
                            "departure_airport": {"id": "BER", "name": "Berlin", "time": "2027-08-01 10:00"},
                            "arrival_airport": {"id": "DAD", "name": "Da Nang", "time": "2027-08-02 06:00"},
                            "airline": "Qatar Airways",
                            "flight_number": "QR 82",
                        }
                    ],
                    "price": True,  # bool is subclass of int in Python; must be rejected!
                    "booking_token": "tok_bool",
                },
                {
                    "flights": [
                        {
                            "departure_airport": {"id": "DUS", "name": "Dusseldorf", "time": "2027-08-01 11:00"},
                            "arrival_airport": {"id": "BKK", "name": "Bangkok", "time": "2027-08-02 07:00"},
                            "airline": "Etihad",
                            "flight_number": "EY 12",
                        }
                    ],
                    "price": 320.01,
                    "booking_token": "tok_320_01",
                },
                {
                    "flights": [
                        {
                            "departure_airport": {"id": "HAM", "name": "Hamburg", "time": "2027-08-01 09:00"},
                            "arrival_airport": {"id": "BKK", "name": "Bangkok", "time": "2027-08-02 05:00"},
                            "airline": "Emirates",
                            "flight_number": "EK 60",
                        }
                    ],
                    "price": 319,
                    "booking_token": "tok_319",
                },
            ]
        }

        itineraries = extract_qualifying_itineraries(response, "2027-08-01", max_price_eur=320.0)
        self.assertEqual([i.origin_code for i in itineraries], ["HAM"])
        self.assertEqual(itineraries[0].discovery_price, 319.0)

    def test_step1_dedup_within_same_response_keeps_cheapest_price(self) -> None:
        response = clone_fixture(STEP1_DISCOVERY_RESPONSE)
        duplicate_in_other = clone_fixture(response["best_flights"][0])
        duplicate_in_other["price"] = 275
        response["other_flights"].append(duplicate_in_other)

        itineraries = extract_qualifying_itineraries(response, "2027-08-03", max_price_eur=320.0)
        vie = [i for i in itineraries if i.origin_code == "VIE"]
        self.assertEqual(len(vie), 1)
        self.assertEqual(vie[0].discovery_price, 275.0)

    def test_step2_excludes_booking_options_at_or_above_320(self) -> None:
        itineraries = extract_qualifying_itineraries(
            clone_fixture(STEP1_DISCOVERY_RESPONSE),
            outbound_date="2027-08-03",
            max_price_eur=320.0,
        )
        vie_itin = next(i for i in itineraries if i.origin_code == "VIE")

        booking_payload = clone_fixture(STEP2_BOOKING_DIRECT_AND_OTA)
        booking_payload["booking_options"].append(
            {
                "together": {
                    "book_with": "Trip.com",
                    "price": 345,
                    "booking_request": {"url": "https://www.trip.com/flight"},
                }
            }
        )

        options, _ = extract_booking_options(
            booking_response=booking_payload,
            itinerary=vie_itin,
            max_price_eur=320.0,
        )
        prices = [opt.price for opt in options]
        self.assertTrue(all(p < 320.0 for p in prices))
        self.assertNotIn(320.0, prices)
        self.assertNotIn(345.0, prices)


if __name__ == "__main__":
    unittest.main()
