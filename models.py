"""Data models for flight search results, booking options, and run summaries."""

from __future__ import annotations

from dataclasses import dataclass, field
from enum import Enum


class SourceType(str, Enum):
    """Classification of a flight booking provider."""

    DIRECT_AIRLINE = "direct"
    TRUSTED_OTA = "ota"
    UNTRUSTED = "untrusted"


TAG_DIRECT_AIRLINE = "Direct from Airline (Recommended)"
TAG_TRUSTED_OTA = "Trusted Third-Party Site (OTA) — Verify baggage & refund rules before paying"

INCLUDED_CHECKED_BAG_LABEL = "1 checked bag included"
UNKNOWN_CHECKED_BAG_LABEL = "Checked bag fee not listed — verify before booking"


@dataclass(frozen=True)
class FlightSegment:
    """Single flight leg within an itinerary."""

    departure_airport_id: str
    departure_airport_name: str
    departure_time: str
    arrival_airport_id: str
    arrival_airport_name: str
    arrival_time: str
    duration_minutes: int | None
    airline: str
    flight_number: str
    airplane: str | None = None
    travel_class: str | None = None
    overnight: bool = False


@dataclass(frozen=True)
class Layover:
    """Layover stop between flight segments."""

    airport_id: str
    airport_name: str
    duration_minutes: int | None
    overnight: bool = False


@dataclass
class FlightItinerary:
    """Candidate one-way itinerary extracted from SerpApi Step 1 discovery."""

    origin_code: str
    origin_name: str
    dest_code: str
    dest_name: str
    date: str
    departure_time: str
    arrival_time: str
    total_duration_minutes: int | None
    discovery_price: float
    segments: list[FlightSegment]
    layovers: list[Layover]
    airlines: list[str]
    flight_numbers: list[str]
    booking_token: str | None = None
    google_flights_url: str | None = None
    ticket_also_sold_by: list[str] = field(default_factory=list)


@dataclass(frozen=True)
class BookingOption:
    """Single filtered & classified booking provider option from Step 2."""

    provider: str
    price: float
    source_type: SourceType
    source_tag: str
    baggage_info: list[str] = field(default_factory=list)
    option_title: str | None = None
    direct_url: str | None = None
    primary_url: str | None = None
    fallback_url: str | None = None
    requires_post: bool = False
    booking_phone: str | None = None
    checked_bag_included: bool | None = None
    checked_bag_fee: float | None = None
    checked_bag_label: str = UNKNOWN_CHECKED_BAG_LABEL

    @property
    def total_price_with_bag(self) -> float:
        return self.price + (self.checked_bag_fee or 0.0)


@dataclass
class FlightDeal:
    """Actionable flight deal ready for notification."""

    itinerary: FlightItinerary
    booking_options: list[BookingOption]
    google_flights_url: str | None = None
    previous_alerted_price: float | None = None

    @property
    def direct_options(self) -> list[BookingOption]:
        return [opt for opt in self.booking_options if opt.source_type == SourceType.DIRECT_AIRLINE]

    @property
    def ota_options(self) -> list[BookingOption]:
        return [opt for opt in self.booking_options if opt.source_type == SourceType.TRUSTED_OTA]

    @property
    def best_option(self) -> BookingOption:
        return min(
            self.booking_options,
            key=lambda opt: (
                opt.total_price_with_bag,
                0 if opt.checked_bag_fee is not None else 1,
                0 if opt.source_type == SourceType.DIRECT_AIRLINE else 1,
            ),
        )

    @property
    def best_price(self) -> float:
        return self.best_option.total_price_with_bag

    @property
    def subject_source_label(self) -> str:
        direct = self.direct_options
        otas = self.ota_options
        if direct and otas:
            cheapest_direct = min(opt.total_price_with_bag for opt in direct)
            cheapest_ota = min(opt.total_price_with_bag for opt in otas)
            if cheapest_ota < cheapest_direct:
                return "Direct & OTA"
            return "Direct"
        if direct:
            return "Direct"
        return "OTA"


@dataclass(frozen=True)
class CreditEstimate:
    """Estimated SerpApi Step 1 credit usage for a configured scan."""

    origin_batch_count: int
    dest_batch_count: int
    date_count: int
    step1_calls: int
    unbatched_calls: int
    saved_calls: int
    planned_queries: list[tuple[str, str, str]]


@dataclass
class RunSummary:
    """Telemetry counters collected across a full pipeline run."""

    step1_calls: int = 0
    step2_calls: int = 0
    candidates_under_threshold: int = 0
    skipped_dedup: int = 0
    skipped_untrusted_or_over_budget: int = 0
    alerts_sent: int = 0
    alerts_failed: int = 0
    errors: list[str] = field(default_factory=list)
