"""Orchestration pipeline for credit estimation, flight discovery, booking lookups, dedup, and alerting."""

from __future__ import annotations

import logging
from typing import Protocol

from config import AppConfig
from deal_processor import extract_booking_options, extract_qualifying_itineraries
from models import CreditEstimate, FlightDeal, FlightItinerary, RunSummary
from notifier import build_subject, format_price_eur
from storage import SeenDealsStore, build_itinerary_key

logger = logging.getLogger(__name__)


class FlightSearchClient(Protocol):
    """Protocol satisfied by SerpApiClient and unit test mocks."""

    def search_flights(
        self,
        departure_id: str,
        arrival_id: str,
        outbound_date: str,
    ) -> dict: ...

    def get_booking_options(
        self,
        booking_token: str,
        departure_id: str,
        arrival_id: str,
        outbound_date: str,
    ) -> dict: ...


class DealNotifier(Protocol):
    """Protocol satisfied by EmailNotifier and unit test mocks."""

    def send_deal_alert(self, deal: FlightDeal) -> None: ...


def estimate_credits(
    origin_batches: dict[str, list[str]],
    destination_batches: dict[str, list[str]],
    dates: list[str],
) -> CreditEstimate:
    """Calculate Step 1 SerpApi credit usage with batched origin/destination pairs."""
    planned_queries: list[tuple[str, str, str]] = []
    for outbound_date in dates:
        for origin_codes in origin_batches.values():
            dep_str = ",".join(origin_codes)
            for dest_codes in destination_batches.values():
                arr_str = ",".join(dest_codes)
                planned_queries.append((outbound_date, dep_str, arr_str))

    total_origins = sum(len(codes) for codes in origin_batches.values())
    total_dests = sum(len(codes) for codes in destination_batches.values())
    date_count = len(dates)

    step1_calls = len(planned_queries)
    unbatched_calls = total_origins * total_dests * date_count
    saved_calls = max(0, unbatched_calls - step1_calls)

    return CreditEstimate(
        origin_batch_count=len(origin_batches),
        dest_batch_count=len(destination_batches),
        date_count=date_count,
        step1_calls=step1_calls,
        unbatched_calls=unbatched_calls,
        saved_calls=saved_calls,
        planned_queries=planned_queries,
    )


def format_credit_estimate(estimate: CreditEstimate, config: AppConfig) -> str:
    """Format a human-readable dry-run / credit estimate report."""
    monthly_runs_every_4_days = 8
    monthly_step1_credits = estimate.step1_calls * monthly_runs_every_4_days

    lines = [
        "=== SerpApi Flight Search Dry-Run / Credit Estimator ===",
        f"Date window:         {config.search_dates[0]} to {config.search_dates[-1]} ({estimate.date_count} days)",
        f"Price threshold:     strictly below €{config.max_price_eur:.0f} (incl. 1 checked bag)",
        f"Re-alert price drop: >= €{config.min_price_drop_eur:.0f}",
        f"Origin batches ({estimate.origin_batch_count}):",
    ]
    for name, codes in config.origin_batches.items():
        lines.append(f"  - {name}: {','.join(codes)}")

    lines.append(f"Destination batches ({estimate.dest_batch_count}):")
    for name, codes in config.destination_batches.items():
        lines.append(f"  - {name}: {','.join(codes)}")

    lines.extend(
        [
            "",
            f"Step 1 discovery calls per run: {estimate.step1_calls} credits "
            f"({estimate.origin_batch_count} x {estimate.dest_batch_count} x {estimate.date_count})",
            f"Unbatched single-route calls:   {estimate.unbatched_calls} credits "
            f"({estimate.saved_calls} credits saved per run via batching)",
            "Step 2 booking lookups:         +1 credit ONLY per unseen deal (or >= €10 price drop) under threshold",
            f"Est. monthly Step 1 usage (every 4 days): ~{monthly_step1_credits} credits/month (+ Step 2 deals)",
            "",
            f"Planned Step 1 queries ({estimate.step1_calls}):",
        ]
    )
    for outbound_date, dep_id, arr_id in estimate.planned_queries:
        lines.append(f"  [{outbound_date}] {dep_id} -> {arr_id}")

    return "\n".join(lines)


def run_flight_check(
    config: AppConfig,
    client: FlightSearchClient | None,
    store: SeenDealsStore,
    notifier: DealNotifier | None,
    dry_run: bool = False,
    send_email: bool = True,
) -> RunSummary:
    """Run the two-step flight deal check pipeline."""
    summary = RunSummary()
    estimate = estimate_credits(
        origin_batches=config.origin_batches,
        destination_batches=config.destination_batches,
        dates=config.search_dates,
    )

    if dry_run:
        print(format_credit_estimate(estimate, config))
        return summary

    if client is None:
        raise ValueError("SerpApi client is required when dry_run is False")
    if send_email and notifier is None:
        raise ValueError("Email notifier is required when send_email is True")

    candidates_by_key: dict[str, FlightItinerary] = {}

    for outbound_date, dep_id, arr_id in estimate.planned_queries:
        logger.info("Step 1 discovery: date=%s departure_id=%s arrival_id=%s", outbound_date, dep_id, arr_id)
        try:
            response = client.search_flights(
                departure_id=dep_id,
                arrival_id=arr_id,
                outbound_date=outbound_date,
            )
            summary.step1_calls += 1
        except Exception as exc:
            summary.step1_calls += 1
            msg = f"Step 1 query failed ({outbound_date} {dep_id}->{arr_id}): {exc}"
            logger.error(msg)
            summary.errors.append(msg)
            continue

        for itinerary in extract_qualifying_itineraries(
            response=response,
            outbound_date=outbound_date,
            max_price_eur=config.max_price_eur,
        ):
            key = build_itinerary_key(itinerary)
            existing = candidates_by_key.get(key)
            if existing is None or itinerary.discovery_price < existing.discovery_price:
                candidates_by_key[key] = itinerary

    candidates = sorted(
        candidates_by_key.values(),
        key=lambda itin: (itin.discovery_price, itin.date, itin.origin_code, itin.dest_code),
    )
    summary.candidates_under_threshold = len(candidates)
    logger.info(
        "Step 1 complete: %d API calls, %d unique itineraries strictly under €%.2f",
        summary.step1_calls,
        summary.candidates_under_threshold,
        config.max_price_eur,
    )

    for itinerary in candidates:
        key = build_itinerary_key(itinerary)

        # Pre-Step-2 dedup optimization: skip booking_token lookup if discovery price
        # indicates the deal cannot meet the >= €10 total price-drop threshold.
        if not store.should_fetch_step2(key, itinerary.discovery_price, config.min_price_drop_eur):
            logger.info(
                "Skipping Step 2 lookup for already-alerted deal %s (discovery %s, prev %s)",
                key,
                format_price_eur(itinerary.discovery_price),
                format_price_eur(store.get_previous_price(key) or 0.0),
            )
            summary.skipped_dedup += 1
            continue

        if not itinerary.booking_token:
            msg = f"Missing booking_token for qualifying candidate {key}; skipping Step 2"
            logger.warning(msg)
            summary.errors.append(msg)
            continue

        try:
            booking_response = client.get_booking_options(
                booking_token=itinerary.booking_token,
                departure_id=itinerary.origin_code,
                arrival_id=itinerary.dest_code,
                outbound_date=itinerary.date,
            )
            summary.step2_calls += 1
        except Exception as exc:
            summary.step2_calls += 1
            msg = f"Step 2 booking lookup failed ({key}): {exc}"
            logger.error(msg)
            summary.errors.append(msg)
            continue

        options, resolved_gf_url = extract_booking_options(
            booking_response=booking_response,
            itinerary=itinerary,
            max_price_eur=config.max_price_eur,
            trusted_otas=config.trusted_otas,
        )
        if not options:
            logger.info(
                "No Direct Airline or Trusted OTA options under €%.2f (incl. bag) for %s",
                config.max_price_eur,
                key,
            )
            summary.skipped_untrusted_or_over_budget += 1
            continue

        prev_price = store.get_previous_price(key)
        deal = FlightDeal(
            itinerary=itinerary,
            booking_options=options,
            google_flights_url=resolved_gf_url,
            previous_alerted_price=prev_price,
        )

        # Post-Step-2 dedup check: verify the best qualifying bag-inclusive
        # price satisfies the >= €10 price-drop rule.
        if not store.should_alert(key, deal.best_price, config.min_price_drop_eur):
            logger.info(
                "Skipping alert after Step 2 for %s: qualifying best total %s did not drop >= €%.2f from %s",
                key,
                format_price_eur(deal.best_price),
                config.min_price_drop_eur,
                format_price_eur(prev_price or 0.0),
            )
            summary.skipped_dedup += 1
            continue

        subject = build_subject(deal)
        if not send_email:
            logger.info("[--no-email preview] Would send alert: %s", subject)
            continue

        try:
            assert notifier is not None
            notifier.send_deal_alert(deal)
            best_opt = deal.best_option
            store.record_alert(
                itinerary=itinerary,
                price=deal.best_price,
                source_type=best_opt.source_type.value,
                base_price=best_opt.price,
                checked_bag_fee=best_opt.checked_bag_fee,
            )
            summary.alerts_sent += 1
        except Exception as exc:
            msg = f"Failed to send email alert for {key}: {exc}"
            logger.error(msg)
            summary.alerts_failed += 1
            summary.errors.append(msg)

    return summary
