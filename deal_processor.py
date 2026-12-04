"""Flight price filtering, booking option extraction, and airline/OTA classification."""

from __future__ import annotations

import re
from typing import Any

from config import MAX_PRICE_EUR, TRUSTED_OTAS
from models import (
    BookingOption,
    FlightItinerary,
    FlightSegment,
    INCLUDED_CHECKED_BAG_LABEL,
    Layover,
    SourceType,
    TAG_DIRECT_AIRLINE,
    TAG_TRUSTED_OTA,
    UNKNOWN_CHECKED_BAG_LABEL,
)

_KNOWN_TLDS = (
    ".com",
    ".co.uk",
    ".de",
    ".fr",
    ".es",
    ".it",
    ".nl",
    ".at",
    ".gr",
    ".net",
    ".org",
)


def _is_valid_price(value: Any) -> bool:
    return isinstance(value, (int, float)) and not isinstance(value, bool)


def _clean_whitespace(text: str) -> str:
    return " ".join(text.strip().split())


def _normalize_provider_name(name: str) -> str:
    cleaned = _clean_whitespace(name).lower()
    if cleaned.startswith("book with "):
        cleaned = cleaned[len("book with ") :].strip()
    return cleaned


def _strip_airline_suffix(normalized_airline: str) -> str:
    for suffix in (" airlines", " airways"):
        if normalized_airline.endswith(suffix):
            core = normalized_airline[: -len(suffix)].strip()
            if len(core) >= 3:
                return core
    return normalized_airline


def _normalize_flight_number(flight_number: str) -> str:
    return _clean_whitespace(flight_number).upper()


def _parse_int(value: Any) -> int | None:
    if isinstance(value, int) and not isinstance(value, bool):
        return value
    if isinstance(value, float):
        return int(value)
    return None


def _itinerary_dedup_signature(itinerary: FlightItinerary) -> tuple[Any, ...]:
    airlines_sig = tuple(a.strip().lower() for a in itinerary.airlines if a.strip())
    flights_sig = tuple(fn.replace(" ", "").upper() for fn in itinerary.flight_numbers if fn.strip())
    return (
        itinerary.origin_code.strip().upper(),
        itinerary.dest_code.strip().upper(),
        itinerary.date.strip(),
        airlines_sig,
        flights_sig,
    )


def extract_qualifying_itineraries(
    response: dict[str, Any],
    outbound_date: str,
    max_price_eur: float = MAX_PRICE_EUR,
) -> list[FlightItinerary]:
    """Extract itineraries from best_flights and other_flights strictly below max_price_eur."""
    if not response:
        return []

    google_flights_url = (
        response.get("search_metadata", {}).get("google_flights_url")
        if isinstance(response.get("search_metadata"), dict)
        else None
    )

    raw_candidates: list[dict[str, Any]] = []
    for bucket in ("best_flights", "other_flights"):
        bucket_items = response.get(bucket)
        if isinstance(bucket_items, list):
            for item in bucket_items:
                if isinstance(item, dict):
                    raw_candidates.append(item)

    deduped: dict[tuple[Any, ...], FlightItinerary] = {}

    for item in raw_candidates:
        price = item.get("price")
        if not _is_valid_price(price):
            continue
        price_float = float(price)
        if price_float >= max_price_eur:
            continue

        raw_segments = item.get("flights")
        if not isinstance(raw_segments, list) or not raw_segments:
            continue

        segments: list[FlightSegment] = []
        airlines_ordered: list[str] = []
        seen_airlines: set[str] = set()
        flight_numbers: list[str] = []

        for raw_seg in raw_segments:
            if not isinstance(raw_seg, dict):
                continue
            dep = raw_seg.get("departure_airport") if isinstance(raw_seg.get("departure_airport"), dict) else {}
            arr = raw_seg.get("arrival_airport") if isinstance(raw_seg.get("arrival_airport"), dict) else {}

            dep_id = str(dep.get("id") or "").strip().upper()
            arr_id = str(arr.get("id") or "").strip().upper()
            airline = _clean_whitespace(str(raw_seg.get("airline") or ""))
            flight_number = _normalize_flight_number(str(raw_seg.get("flight_number") or ""))

            if airline and airline.lower() not in seen_airlines:
                seen_airlines.add(airline.lower())
                airlines_ordered.append(airline)

            if flight_number:
                flight_numbers.append(flight_number)

            segments.append(
                FlightSegment(
                    departure_airport_id=dep_id,
                    departure_airport_name=_clean_whitespace(str(dep.get("name") or "")),
                    departure_time=_clean_whitespace(str(dep.get("time") or "")),
                    arrival_airport_id=arr_id,
                    arrival_airport_name=_clean_whitespace(str(arr.get("name") or "")),
                    arrival_time=_clean_whitespace(str(arr.get("time") or "")),
                    duration_minutes=_parse_int(raw_seg.get("duration")),
                    airline=airline,
                    flight_number=flight_number,
                    airplane=_clean_whitespace(str(raw_seg["airplane"])) if raw_seg.get("airplane") else None,
                    travel_class=(
                        _clean_whitespace(str(raw_seg["travel_class"]))
                        if raw_seg.get("travel_class")
                        else None
                    ),
                    overnight=bool(raw_seg.get("overnight", False)),
                )
            )

        if not segments:
            continue

        layovers: list[Layover] = []
        raw_layovers = item.get("layovers")
        if isinstance(raw_layovers, list):
            for raw_lay in raw_layovers:
                if not isinstance(raw_lay, dict):
                    continue
                layovers.append(
                    Layover(
                        airport_id=str(raw_lay.get("id") or "").strip().upper(),
                        airport_name=_clean_whitespace(str(raw_lay.get("name") or "")),
                        duration_minutes=_parse_int(raw_lay.get("duration")),
                        overnight=bool(raw_lay.get("overnight", False)),
                    )
                )

        first_seg = segments[0]
        last_seg = segments[-1]
        also_sold_by_raw = item.get("ticket_also_sold_by")
        also_sold_by = (
            [_clean_whitespace(str(x)) for x in also_sold_by_raw if str(x).strip()]
            if isinstance(also_sold_by_raw, list)
            else []
        )

        itinerary = FlightItinerary(
            origin_code=first_seg.departure_airport_id,
            origin_name=first_seg.departure_airport_name,
            dest_code=last_seg.arrival_airport_id,
            dest_name=last_seg.arrival_airport_name,
            date=outbound_date,
            departure_time=first_seg.departure_time,
            arrival_time=last_seg.arrival_time,
            total_duration_minutes=_parse_int(item.get("total_duration")),
            discovery_price=price_float,
            segments=segments,
            layovers=layovers,
            airlines=airlines_ordered,
            flight_numbers=flight_numbers,
            booking_token=str(item["booking_token"]).strip() if item.get("booking_token") else None,
            google_flights_url=str(google_flights_url).strip() if google_flights_url else None,
            ticket_also_sold_by=also_sold_by,
        )

        sig = _itinerary_dedup_signature(itinerary)
        existing = deduped.get(sig)
        if existing is None or itinerary.discovery_price < existing.discovery_price:
            deduped[sig] = itinerary

    return list(deduped.values())


def classify_booking_provider(
    book_with: str,
    is_airline_flag: bool | None,
    itinerary_airlines: list[str],
    trusted_otas: list[str] = TRUSTED_OTAS,
) -> tuple[SourceType, str]:
    """Classify a booking provider as Direct Airline, Trusted OTA, or Untrusted."""
    if is_airline_flag is True:
        return SourceType.DIRECT_AIRLINE, TAG_DIRECT_AIRLINE

    norm_provider = _normalize_provider_name(book_with or "")
    if not norm_provider:
        return SourceType.UNTRUSTED, ""

    # Match against operating/marketing airlines unless SerpApi explicitly marked airline=False.
    if is_airline_flag is not False:
        norm_provider_core = _strip_airline_suffix(norm_provider)
        for airline in itinerary_airlines:
            norm_airline = _normalize_provider_name(airline)
            if not norm_airline:
                continue
            norm_airline_core = _strip_airline_suffix(norm_airline)
            if norm_provider == norm_airline or norm_provider_core == norm_airline_core:
                return SourceType.DIRECT_AIRLINE, TAG_DIRECT_AIRLINE

    # Strict allowlist matching for trusted OTAs (supporting TLD variants like Expedia.de).
    for ota in trusted_otas:
        norm_ota = _normalize_provider_name(ota)
        if not norm_ota:
            continue
        if norm_provider == norm_ota:
            return SourceType.TRUSTED_OTA, TAG_TRUSTED_OTA

        root_brand = norm_ota
        for tld in _KNOWN_TLDS:
            if root_brand.endswith(tld):
                root_brand = root_brand[: -len(tld)]
                break

        if root_brand and " " not in root_brand:
            if norm_provider == root_brand:
                return SourceType.TRUSTED_OTA, TAG_TRUSTED_OTA
            if re.fullmatch(rf"{re.escape(root_brand)}\.[a-z]{{2,4}}(?:\.[a-z]{{2}})?", norm_provider):
                return SourceType.TRUSTED_OTA, TAG_TRUSTED_OTA

    return SourceType.UNTRUSTED, ""


_WEIGHT_TOKEN_RE = re.compile(r"\b\d+(?:\.\d+)?\s*(?:kg|kgs|lb|lbs)\b", re.IGNORECASE)
_CHECKED_BAG_TERM_RE = re.compile(r"\b(?:checked\s+(?:bags?|luggage)|hold\s+bag(?:s)?)\b", re.IGNORECASE)
_SECONDARY_BAG_RE = re.compile(r"\b(?:2nd|second|3rd|third|extra|additional)\b", re.IGNORECASE)
_NEGATION_RE = re.compile(r"(?:\b(?:no|not|without|zero)\b|^0\b)", re.IGNORECASE)
_INCLUDED_WORD_RE = re.compile(r"\b(?:free|included)\b", re.IGNORECASE)
_RANGE_FEE_RE = re.compile(
    r"(\d+(?:\.\d+)?)\s*(?:€|EUR)?\s*[-–—]\s*(?:€|EUR|\$)?\s*(\d+(?:\.\d+)?)",
    re.IGNORECASE,
)
_SINGLE_FEE_RE = re.compile(r"(\d+(?:\.\d+)?)")


def _format_bag_amount(amount: float) -> str:
    if abs(amount - round(amount)) < 1e-6:
        return str(int(round(amount)))
    return f"{amount:.2f}"


def parse_checked_bag_info(baggage_items: list[str]) -> tuple[bool | None, float | None, str]:
    """Parse 1st checked bag inclusion/fee from SerpApi baggage_prices strings."""
    for raw_item in baggage_items:
        cleaned = _clean_whitespace(str(raw_item))
        if not cleaned:
            continue
        term_match = _CHECKED_BAG_TERM_RE.search(cleaned)
        if not term_match:
            continue
        if _SECONDARY_BAG_RE.search(cleaned):
            continue

        has_negation = bool(_NEGATION_RE.search(cleaned))
        if not has_negation and _INCLUDED_WORD_RE.search(cleaned):
            return True, 0.0, INCLUDED_CHECKED_BAG_LABEL

        if ":" in cleaned:
            after_part = cleaned.split(":", 1)[1]
        else:
            after_part = cleaned[term_match.end() :]

        fee_text = _WEIGHT_TOKEN_RE.sub("", after_part)
        range_match = _RANGE_FEE_RE.search(fee_text)
        if range_match:
            low = float(range_match.group(1))
            high = float(range_match.group(2))
            fee = max(low, high)
            return False, fee, f"+€{_format_bag_amount(fee)} estimated ({cleaned})"

        single_match = _SINGLE_FEE_RE.search(fee_text)
        if single_match:
            fee = float(single_match.group(1))
            if fee == 0.0 and not has_negation:
                return True, 0.0, INCLUDED_CHECKED_BAG_LABEL
            if fee > 0.0:
                return False, fee, f"+€{_format_bag_amount(fee)} estimated ({cleaned})"

    return None, None, UNKNOWN_CHECKED_BAG_LABEL


def _coerce_baggage_list(raw_baggage: Any) -> list[str]:
    if isinstance(raw_baggage, list):
        return [_clean_whitespace(str(item)) for item in raw_baggage if str(item).strip()]
    if isinstance(raw_baggage, dict):
        together_baggage = raw_baggage.get("together")
        if isinstance(together_baggage, list):
            return [_clean_whitespace(str(item)) for item in together_baggage if str(item).strip()]
    return []


def _merge_baggage_strings(option_baggage: list[str], default_baggage: list[str]) -> list[str]:
    if not option_baggage:
        return list(default_baggage)
    merged = list(option_baggage)
    seen_lower = {item.lower() for item in merged}
    for item in default_baggage:
        if _CHECKED_BAG_TERM_RE.search(item) and item.lower() not in seen_lower:
            merged.append(item)
            seen_lower.add(item.lower())
    return merged


def _extract_option_payloads(entry: dict[str, Any]) -> list[dict[str, Any]]:
    payloads: list[dict[str, Any]] = []
    if isinstance(entry.get("together"), dict):
        payloads.append(entry["together"])
    elif isinstance(entry.get("departing"), dict):
        payloads.append(entry["departing"])
    elif "book_with" in entry:
        payloads.append(entry)
    return payloads


def extract_booking_options(
    booking_response: dict[str, Any],
    itinerary: FlightItinerary,
    max_price_eur: float = MAX_PRICE_EUR,
    trusted_otas: list[str] = TRUSTED_OTAS,
) -> tuple[list[BookingOption], str | None]:
    """Filter Step 2 booking options by bag-inclusive price and Direct Airline / Trusted OTA rules."""
    metadata_url = (
        booking_response.get("search_metadata", {}).get("google_flights_url")
        if isinstance(booking_response.get("search_metadata"), dict)
        else None
    )
    google_flights_url = (
        str(metadata_url).strip()
        if metadata_url
        else itinerary.google_flights_url
    )

    default_baggage = _coerce_baggage_list(booking_response.get("baggage_prices"))
    raw_options = booking_response.get("booking_options")
    if not isinstance(raw_options, list):
        return [], google_flights_url

    collected: list[BookingOption] = []
    seen_option_keys: set[tuple[str, float, float | None, str]] = set()

    for entry in raw_options:
        if not isinstance(entry, dict):
            continue
        for payload in _extract_option_payloads(entry):
            price = payload.get("price")
            if not _is_valid_price(price):
                continue
            price_float = float(price)
            if price_float >= max_price_eur:
                continue

            provider = _clean_whitespace(str(payload.get("book_with") or ""))
            if not provider:
                continue

            raw_airline_flag = payload.get("airline")
            airline_flag = raw_airline_flag if isinstance(raw_airline_flag, bool) else None

            source_type, source_tag = classify_booking_provider(
                book_with=provider,
                is_airline_flag=airline_flag,
                itinerary_airlines=itinerary.airlines,
                trusted_otas=trusted_otas,
            )
            if source_type == SourceType.UNTRUSTED:
                continue

            option_baggage = _coerce_baggage_list(payload.get("baggage_prices"))
            checked_included, checked_fee, checked_label = parse_checked_bag_info(option_baggage)
            if checked_included is None and default_baggage:
                checked_included, checked_fee, checked_label = parse_checked_bag_info(default_baggage)

            baggage = _merge_baggage_strings(option_baggage, default_baggage)
            total_with_bag = price_float + (checked_fee or 0.0)
            if total_with_bag >= max_price_eur:
                continue

            option_title = (
                _clean_whitespace(str(payload["option_title"]))
                if payload.get("option_title")
                else None
            )

            booking_req = payload.get("booking_request")
            raw_url: str | None = None
            post_data: str | None = None
            if isinstance(booking_req, dict):
                if booking_req.get("url"):
                    raw_url = str(booking_req["url"]).strip()
                if booking_req.get("post_data"):
                    post_data = str(booking_req["post_data"]).strip()

            if raw_url and not post_data:
                requires_post = False
                primary_url = raw_url
                fallback_url = google_flights_url
            else:
                requires_post = bool(post_data)
                primary_url = google_flights_url
                fallback_url = google_flights_url

            dedup_key = (provider.lower(), price_float, checked_fee, option_title or "")
            if dedup_key in seen_option_keys:
                continue
            seen_option_keys.add(dedup_key)

            collected.append(
                BookingOption(
                    provider=provider,
                    price=price_float,
                    source_type=source_type,
                    source_tag=source_tag,
                    baggage_info=baggage,
                    option_title=option_title,
                    direct_url=raw_url,
                    primary_url=primary_url,
                    fallback_url=fallback_url,
                    requires_post=requires_post,
                    booking_phone=(
                        _clean_whitespace(str(payload["booking_phone"]))
                        if payload.get("booking_phone")
                        else None
                    ),
                    checked_bag_included=checked_included,
                    checked_bag_fee=checked_fee,
                    checked_bag_label=checked_label,
                )
            )

    collected.sort(
        key=lambda opt: (
            0 if opt.source_type == SourceType.DIRECT_AIRLINE else 1,
            opt.total_price_with_bag,
            opt.price,
            opt.provider.lower(),
        )
    )
    return collected, google_flights_url
