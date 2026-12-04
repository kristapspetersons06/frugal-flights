"""Unit tests for Direct Airline vs. Trusted OTA classification and URL extraction."""

from __future__ import annotations

import unittest

from config import TRUSTED_OTAS
from deal_processor import (
    classify_booking_provider,
    extract_booking_options,
    extract_qualifying_itineraries,
)
from models import (
    FlightDeal,
    SourceType,
    TAG_DIRECT_AIRLINE,
    TAG_TRUSTED_OTA,
)
from tests.fixtures import (
    STEP1_DISCOVERY_RESPONSE,
    STEP2_BOOKING_DIRECT_AND_OTA,
    STEP2_BOOKING_SEPARATE_TICKETS,
    clone_fixture,
)


class TestBookingClassifier(unittest.TestCase):
    def test_direct_airline_flag_true(self) -> None:
        source_type, tag = classify_booking_provider(
            book_with="Austrian Airlines",
            is_airline_flag=True,
            itinerary_airlines=["Austrian Airlines"],
            trusted_otas=TRUSTED_OTAS,
        )
        self.assertEqual(source_type, SourceType.DIRECT_AIRLINE)
        self.assertEqual(tag, TAG_DIRECT_AIRLINE)

    def test_airline_matched_by_name_when_flag_absent(self) -> None:
        source_type, tag = classify_booking_provider(
            book_with="Austrian",
            is_airline_flag=None,
            itinerary_airlines=["Austrian Airlines", "Thai Airways"],
            trusted_otas=TRUSTED_OTAS,
        )
        self.assertEqual(source_type, SourceType.DIRECT_AIRLINE)
        self.assertEqual(tag, TAG_DIRECT_AIRLINE)

    def test_budgetair_and_cheapoair_do_not_false_match_airlines(self) -> None:
        for fake_air in ("BudgetAir", "CheapOair", "AirFastTickets"):
            source_type, tag = classify_booking_provider(
                book_with=fake_air,
                is_airline_flag=None,
                itinerary_airlines=["Air India", "Scoot", "Austrian Airlines"],
                trusted_otas=TRUSTED_OTAS,
            )
            self.assertEqual(source_type, SourceType.UNTRUSTED, msg=f"{fake_air} must not match airline")
            self.assertEqual(tag, "")

    def test_trusted_otas_allowlist_and_tld_variants(self) -> None:
        valid_names = list(TRUSTED_OTAS) + [
            "Expedia.de",
            "BOOKING.COM",
            "eDreams.es",
            "Opodo.de",
            "Trip.com",
            "Book with Agoda",
        ]
        for provider in valid_names:
            source_type, tag = classify_booking_provider(
                book_with=provider,
                is_airline_flag=False,
                itinerary_airlines=["Lufthansa"],
                trusted_otas=TRUSTED_OTAS,
            )
            self.assertEqual(source_type, SourceType.TRUSTED_OTA, msg=f"Expected trusted OTA for {provider}")
            self.assertEqual(tag, TAG_TRUSTED_OTA)

    def test_untrusted_otas_are_rejected(self) -> None:
        untrusted = ["Gotogate", "Kiwi.com", "Mytrip", "FakeExpedia", "SuperBooking", "eTraveli"]
        for provider in untrusted:
            source_type, tag = classify_booking_provider(
                book_with=provider,
                is_airline_flag=False,
                itinerary_airlines=["Lufthansa"],
                trusted_otas=TRUSTED_OTAS,
            )
            self.assertEqual(source_type, SourceType.UNTRUSTED, msg=f"Expected untrusted for {provider}")
            self.assertEqual(tag, "")

    def test_direct_and_cheaper_ota_kept_with_direct_first_and_url_fallbacks(self) -> None:
        itineraries = extract_qualifying_itineraries(
            clone_fixture(STEP1_DISCOVERY_RESPONSE),
            outbound_date="2027-08-03",
        )
        vie_itin = next(i for i in itineraries if i.origin_code == "VIE")

        options, gf_url = extract_booking_options(
            booking_response=clone_fixture(STEP2_BOOKING_DIRECT_AND_OTA),
            itinerary=vie_itin,
            max_price_eur=380.0,
            trusted_otas=TRUSTED_OTAS,
        )

        # Gotogate (untrusted) & Booking.com (€335 + €45 = €380) excluded; Direct Austrian + Expedia.de kept
        self.assertEqual(len(options), 2)
        self.assertEqual(options[0].provider, "Austrian Airlines")
        self.assertEqual(options[0].source_type, SourceType.DIRECT_AIRLINE)
        self.assertEqual(options[0].total_price_with_bag, 339.0)
        self.assertTrue(options[0].requires_post)
        # POST-based booking_request falls back primary_url to search_metadata.google_flights_url
        self.assertEqual(options[0].primary_url, gf_url)
        self.assertEqual(options[0].fallback_url, gf_url)

        self.assertEqual(options[1].provider, "Expedia.de")
        self.assertEqual(options[1].source_type, SourceType.TRUSTED_OTA)
        self.assertEqual(options[1].total_price_with_bag, 324.0)
        self.assertFalse(options[1].requires_post)
        self.assertEqual(options[1].primary_url, "https://www.expedia.de/Flight-Booking?token=abc123")
        self.assertEqual(options[1].fallback_url, gf_url)

        deal = FlightDeal(itinerary=vie_itin, booking_options=options, google_flights_url=gf_url)
        self.assertEqual(deal.best_price, 324.0)
        self.assertEqual(deal.subject_source_label, "Direct & OTA")

    def test_separate_tickets_departing_payload_handled_cleanly(self) -> None:
        itineraries = extract_qualifying_itineraries(
            clone_fixture(STEP1_DISCOVERY_RESPONSE),
            outbound_date="2027-08-03",
        )
        ath_itin = next(i for i in itineraries if i.origin_code == "ATH")

        options, _ = extract_booking_options(
            booking_response=clone_fixture(STEP2_BOOKING_SEPARATE_TICKETS),
            itinerary=ath_itin,
            max_price_eur=380.0,
            trusted_otas=TRUSTED_OTAS,
        )
        # BudgetAir excluded; Scoot matched directly by itinerary airline
        self.assertEqual(len(options), 1)
        self.assertEqual(options[0].provider, "Scoot")
        self.assertEqual(options[0].source_type, SourceType.DIRECT_AIRLINE)
        self.assertEqual(options[0].primary_url, "https://www.flyscoot.com/en/book?id=tr713")
        self.assertFalse(options[0].requires_post)


if __name__ == "__main__":
    unittest.main()
