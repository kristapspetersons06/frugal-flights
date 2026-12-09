"""CLI entrypoint for the flight deal automation tool."""

from __future__ import annotations

import argparse
import logging
import sys
from pathlib import Path

from config import load_config
from notifier import EmailNotifier
from pipeline import run_flight_check
from serpapi_client import SerpApiClient
from storage import SeenDealsStore


def parse_args(argv: list[str] | None = None) -> argparse.Namespace:
    parser = argparse.ArgumentParser(
        description="Search Central Europe & Greece -> Vietnam & Thailand flights via SerpApi and alert on deals under €380 (incl. 1 checked bag).",
    )
    parser.add_argument(
        "--dry-run",
        "--estimate-credits",
        dest="dry_run",
        action="store_true",
        help="Show batched queries and estimated SerpApi credit cost without making API calls or sending emails.",
    )
    parser.add_argument(
        "--max-price",
        type=float,
        default=None,
        help="Override maximum total price threshold in EUR including 1 checked bag (strict < comparison; default: 380).",
    )
    parser.add_argument(
        "--no-email",
        action="store_true",
        help="Run live SerpApi searches and print matching deals without sending SMTP emails or modifying seen_deals.json.",
    )
    parser.add_argument(
        "--seen-file",
        type=Path,
        default=None,
        help="Path to the seen deals JSON file (default: seen_deals.json).",
    )
    parser.add_argument(
        "--test-email",
        action="store_true",
        help="Send a test verification email via Gmail SMTP without calling SerpApi or modifying seen_deals.json.",
    )
    parser.add_argument(
        "--verbose",
        action="store_true",
        help="Enable verbose debug logging.",
    )
    return parser.parse_args(argv)


def main(argv: list[str] | None = None) -> int:
    args = parse_args(argv)
    logging.basicConfig(
        level=logging.DEBUG if args.verbose else logging.INFO,
        format="%(asctime)s [%(levelname)s] %(name)s: %(message)s",
    )
    logger = logging.getLogger("flight_deal_tracker")

    config = load_config(
        max_price_eur=args.max_price,
        seen_deals_file=args.seen_file,
    )
    store = SeenDealsStore(config.seen_deals_file)

    if args.dry_run:
        run_flight_check(
            config=config,
            client=None,
            store=store,
            notifier=None,
            dry_run=True,
            send_email=False,
        )
        return 0

    if args.test_email:
        if not config.gmail_user or not config.gmail_app_password:
            logger.error("GMAIL_USER (or SMTP_USER) and GMAIL_APP_PASSWORD must be configured to send a test email.")
            return 2
        notifier = EmailNotifier(
            gmail_user=config.gmail_user,
            gmail_app_password=config.gmail_app_password,
            recipient_email=config.recipient_email,
            smtp_host=config.smtp_host,
            smtp_port=config.smtp_port,
        )
        try:
            notifier.send_test_email()
        except Exception as exc:
            logger.error("Test email failed: %s: %s", type(exc).__name__, exc)
            return 1
        logger.info("Test email sent successfully to %s", config.recipient_email)
        return 0

    if not config.serpapi_key:
        logger.error("SERPAPI_KEY is required for live searches. Set it in .env or environment variables.")
        return 2

    send_email = not args.no_email
    notifier: EmailNotifier | None = None
    if send_email:
        if not config.gmail_user or not config.gmail_app_password:
            logger.error(
                "GMAIL_USER (or SMTP_USER) and GMAIL_APP_PASSWORD must be configured to send alerts. "
                "Use --no-email to test searches without email delivery."
            )
            return 2
        notifier = EmailNotifier(
            gmail_user=config.gmail_user,
            gmail_app_password=config.gmail_app_password,
            recipient_email=config.recipient_email,
            smtp_host=config.smtp_host,
            smtp_port=config.smtp_port,
        )

    client = SerpApiClient(api_key=config.serpapi_key)
    summary = run_flight_check(
        config=config,
        client=client,
        store=store,
        notifier=notifier,
        dry_run=False,
        send_email=send_email,
    )

    logger.info(
        "Run finished: step1_calls=%d step2_calls=%d candidates=%d skipped_dedup=%d "
        "skipped_untrusted_or_over_budget=%d alerts_sent=%d alerts_failed=%d",
        summary.step1_calls,
        summary.step2_calls,
        summary.candidates_under_threshold,
        summary.skipped_dedup,
        summary.skipped_untrusted_or_over_budget,
        summary.alerts_sent,
        summary.alerts_failed,
    )

    if summary.alerts_failed > 0 or (summary.errors and summary.step1_calls == 0):
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
