"""Realistic mocked SerpApi Google Flights JSON payloads for unit tests."""

from __future__ import annotations

from copy import deepcopy
from typing import Any

STEP1_DISCOVERY_RESPONSE: dict[str, Any] = {
    "search_metadata": {
        "id": "mock_search_1",
        "status": "Success",
        "google_flights_url": "https://www.google.com/travel/flights?hl=en&curr=EUR&tfs=mock_discovery",
    },
    "best_flights": [
        {
            "flights": [
                {
                    "departure_airport": {
                        "name": "Vienna International Airport",
                        "id": "VIE",
                        "time": "2027-08-03 10:15",
                    },
                    "arrival_airport": {
                        "name": "Doha Hamad International Airport",
                        "id": "DOH",
                        "time": "2027-08-03 16:45",
                    },
                    "duration": 330,
                    "airplane": "Boeing 787",
                    "airline": "Austrian Airlines",
                    "flight_number": "OS 891",
                    "travel_class": "Economy",
                },
                {
                    "departure_airport": {
                        "name": "Doha Hamad International Airport",
                        "id": "DOH",
                        "time": "2027-08-03 19:00",
                    },
                    "arrival_airport": {
                        "name": "Suvarnabhumi Airport",
                        "id": "BKK",
                        "time": "2027-08-04 06:15",
                    },
                    "duration": 435,
                    "airplane": "Airbus A350",
                    "airline": "Thai Airways",
                    "flight_number": "TG 921",
                    "travel_class": "Economy",
                    "overnight": True,
                },
            ],
            "layovers": [
                {
                    "duration": 135,
                    "name": "Hamad International Airport",
                    "id": "DOH",
                    "overnight": False,
                }
            ],
            "total_duration": 900,
            "price": 289,
            "type": "One way",
            "booking_token": "tok_vie_bkk_289",
            "ticket_also_sold_by": ["Lufthansa"],
        },
        {
            # Boundary test: exact €380 must be EXCLUDED (strictly < 380)
            "flights": [
                {
                    "departure_airport": {
                        "name": "Frankfurt Airport",
                        "id": "FRA",
                        "time": "2027-08-03 14:00",
                    },
                    "arrival_airport": {
                        "name": "Noi Bai International Airport",
                        "id": "HAN",
                        "time": "2027-08-04 07:00",
                    },
                    "duration": 660,
                    "airline": "Vietnam Airlines",
                    "flight_number": "VN 36",
                }
            ],
            "layovers": [],
            "total_duration": 660,
            "price": 380,
            "type": "One way",
            "booking_token": "tok_fra_han_380",
        },
    ],
    "other_flights": [
        {
            # Fractional price strictly below 320 in other_flights must be INCLUDED
            "flights": [
                {
                    "departure_airport": {
                        "name": "Athens International Airport",
                        "id": "ATH",
                        "time": "2027-08-03 08:30",
                    },
                    "arrival_airport": {
                        "name": "Singapore Changi Airport",
                        "id": "SIN",
                        "time": "2027-08-04 00:40",
                    },
                    "duration": 670,
                    "airline": "Scoot",
                    "flight_number": "TR 713",
                    "overnight": True,
                },
                {
                    "departure_airport": {
                        "name": "Singapore Changi Airport",
                        "id": "SIN",
                        "time": "2027-08-04 06:00",
                    },
                    "arrival_airport": {
                        "name": "Tan Son Nhat International Airport",
                        "id": "SGN",
                        "time": "2027-08-04 07:15",
                    },
                    "duration": 135,
                    "airline": "Scoot",
                    "flight_number": "TR 304",
                },
            ],
            "layovers": [
                {
                    "duration": 320,
                    "name": "Singapore Changi Airport",
                    "id": "SIN",
                    "overnight": True,
                }
            ],
            "total_duration": 1125,
            "price": 319.5,
            "type": "One way",
            "booking_token": "tok_ath_sgn_319_5",
        },
        {
            # Above threshold (€450)
            "flights": [
                {
                    "departure_airport": {
                        "name": "Munich Airport",
                        "id": "MUC",
                        "time": "2027-08-03 12:00",
                    },
                    "arrival_airport": {
                        "name": "Suvarnabhumi Airport",
                        "id": "BKK",
                        "time": "2027-08-04 05:30",
                    },
                    "duration": 690,
                    "airline": "Lufthansa",
                    "flight_number": "LH 772",
                }
            ],
            "layovers": [],
            "total_duration": 690,
            "price": 450,
            "type": "One way",
            "booking_token": "tok_muc_bkk_450",
        },
        {
            # Missing price
            "flights": [
                {
                    "departure_airport": {
                        "name": "Amsterdam Schiphol",
                        "id": "AMS",
                        "time": "2027-08-03 21:00",
                    },
                    "arrival_airport": {
                        "name": "Phuket International",
                        "id": "HKT",
                        "time": "2027-08-04 16:00",
                    },
                    "duration": 780,
                    "airline": "KLM",
                    "flight_number": "KL 875",
                }
            ],
            "layovers": [],
            "total_duration": 780,
            "type": "One way",
            "booking_token": "tok_ams_hkt_none",
        },
    ],
}


STEP2_BOOKING_DIRECT_AND_OTA: dict[str, Any] = {
    "search_metadata": {
        "id": "mock_booking_1",
        "status": "Success",
        "google_flights_url": "https://www.google.com/travel/flights/booking?hl=en&curr=EUR&tfs=mock_vie_bkk",
    },
    "baggage_prices": {
        "together": ["1 free carry-on", "1st checked bag: €45"],
    },
    "booking_options": [
        {
            # Untrusted OTA should be excluded even though it is cheapest
            "together": {
                "book_with": "Gotogate",
                "price": 265,
                "baggage_prices": ["1 personal item"],
                "booking_request": {
                    "url": "https://www.google.com/travel/clk/f",
                    "post_data": "u=gotogate_post_payload",
                },
            }
        },
        {
            # Trusted OTA cheaper than Direct Airline -> should appear alongside Direct
            "together": {
                "book_with": "Expedia.de",
                "price": 279,
                "baggage_prices": ["1 free carry-on"],
                "booking_request": {
                    "url": "https://www.expedia.de/Flight-Booking?token=abc123",
                },
            }
        },
        {
            # Direct airline option with POST-only redirect -> primary URL falls back to google_flights_url
            "together": {
                "book_with": "Austrian Airlines",
                "airline": True,
                "price": 289,
                "option_title": "Economy Light",
                "baggage_prices": ["1 free carry-on", "1st checked bag: €50"],
                "booking_request": {
                    "url": "https://www.google.com/travel/clk/f",
                    "post_data": "u=austrian_post_payload",
                },
                "booking_phone": "+43 5 1766 1000",
            }
        },
        {
            # Trusted OTA 335 + 45 bag = €380 total -> must be excluded (strictly < 380)
            "together": {
                "book_with": "Booking.com",
                "price": 335,
                "booking_request": {
                    "url": "https://www.booking.com/flights/example",
                },
            }
        },
    ],
}


STEP2_BOOKING_SEPARATE_TICKETS: dict[str, Any] = {
    "search_metadata": {
        "id": "mock_booking_2",
        "status": "Success",
        "google_flights_url": "https://www.google.com/travel/flights/booking?hl=en&curr=EUR&tfs=mock_ath_sgn",
    },
    "booking_options": [
        {
            "separate_tickets": True,
            "departing": {
                "book_with": "Scoot",
                "price": 319.5,
                "baggage_prices": ["1 carry-on up to 10kg"],
                "booking_request": {
                    "url": "https://www.flyscoot.com/en/book?id=tr713",
                },
            },
        },
        {
            "together": {
                "book_with": "BudgetAir",
                "price": 299,
                "booking_request": {
                    "url": "https://www.budgetair.com/example",
                },
            }
        },
    ],
}


def clone_fixture(data: dict[str, Any]) -> dict[str, Any]:
    """Return a deep copy of a fixture dictionary."""
    return deepcopy(data)
