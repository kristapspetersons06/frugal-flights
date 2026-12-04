"""End-to-end mocked pipeline, credit estimation, and email formatting tests."""

from __future__ import annotations

import html
import io
import tempfile
import unittest
from contextlib import redirect_stdout
from pathlib import Path
from unittest.mock import patch

from config import AppConfig, DEFAULT_RECIPIENT_EMAIL, ORIGIN_BATCHES, DESTINATION_BATCHES, get_search_dates, load_config
from deal_processor import extract_booking_options, extract_qualifying_itineraries
from main import main as cli_main
from models import BookingOption, FlightDeal, SourceType, TAG_TRUSTED_OTA
from notifier import build_subject, render_email_html, render_email_text
from pipeline import estimate_credits, run_flight_check
from storage import SeenDealsStore, build_itinerary_key
from tests.fixtures import STEP1_DISCOVERY_RESPONSE, STEP2_BOOKING_DIRECT_AND_OTA, clone_fixture


class MockSerpApiClient:
    """In-memory mock SerpApi client tracking Step 1 and Step 2 calls."""

    def __init__(
        self,
        step1_by_query: dict[tuple[str, str, str], dict] | None = None,
        step2_by_token: dict[str, dict] | None = None,
    ) -> None:
        self.step1_by_query = step1_by_query or {}
        self.step2_by_token = step2_by_token or {}
        self.step1_calls: list[tuple[str, str, str]] = []
        self.step2_calls: list[str] = []

    def search_flights(
        self,
        departure_id: str,
        arrival_id: str,
        outbound_date: str,
    ) -> dict:
        self.step1_calls.append((outbound_date, departure_id, arrival_id))
        return clone_fixture(self.step1_by_query.get((outbound_date, departure_id, arrival_id), {}))

    def get_booking_options(
        self,
        booking_token: str,
        departure_id: str,
        arrival_id: str,
        outbound_date: str,
    ) -> dict:
        self.step2_calls.append(booking_token)
        return clone_fixture(self.step2_by_token.get(booking_token, {}))


class MockNotifier:
    """In-memory mock SMTP notifier that can optionally raise to test failure safety."""

    def __init__(self, should_fail: bool = False) -> None:
        self.should_fail = should_fail
        self.sent_deals: list[FlightDeal] = []

    def send_deal_alert(self, deal: FlightDeal) -> None:
        if self.should_fail:
            raise RuntimeError("Simulated SMTP failure")
        self.sent_deals.append(deal)


class TestPipelineAndEmail(unittest.TestCase):
    def test_credit_estimator_and_dry_run(self) -> None:
        dates = get_search_dates()
        estimate = estimate_credits(ORIGIN_BATCHES, DESTINATION_BATCHES, dates)
        self.assertEqual(estimate.origin_batch_count, 2)
        self.assertEqual(estimate.dest_batch_count, 2)
        self.assertEqual(estimate.date_count, 7)
        self.assertEqual(estimate.step1_calls, 28)
        self.assertEqual(estimate.unbatched_calls, 819)
        self.assertEqual(estimate.saved_calls, 791)

        with tempfile.TemporaryDirectory() as tmpdir:
            seen_path = Path(tmpdir) / "seen.json"
            config = AppConfig(seen_deals_file=seen_path)
            store = SeenDealsStore(seen_path)
            client = MockSerpApiClient()
            notifier = MockNotifier()

            buf = io.StringIO()
            with redirect_stdout(buf):
                run_flight_check(
                    config=config,
                    client=client,
                    store=store,
                    notifier=notifier,
                    dry_run=True,
                    send_email=True,
                )
            output = buf.getvalue()
            self.assertIn("28 credits", output)
            self.assertIn("819 credits", output)
            self.assertIn("791 credits saved", output)
            self.assertEqual(len(client.step1_calls), 0)
            self.assertEqual(len(client.step2_calls), 0)
            self.assertEqual(len(notifier.sent_deals), 0)

    def test_cli_dry_run_exits_zero_without_env(self) -> None:
        buf = io.StringIO()
        with tempfile.TemporaryDirectory() as tmpdir:
            seen_path = Path(tmpdir) / "seen.json"
            with redirect_stdout(buf):
                rc = cli_main(["--dry-run", "--seen-file", str(seen_path)])
        self.assertEqual(rc, 0)
        self.assertIn("Step 1 discovery calls per run: 28 credits", buf.getvalue())

    def test_email_subject_and_body_formatting_and_escaping(self) -> None:
        itineraries = extract_qualifying_itineraries(
            clone_fixture(STEP1_DISCOVERY_RESPONSE),
            outbound_date="2027-08-03",
        )
        vie = next(i for i in itineraries if i.origin_code == "VIE")
        options, gf_url = extract_booking_options(
            clone_fixture(STEP2_BOOKING_DIRECT_AND_OTA),
            vie,
        )

        # Case 1: Direct only (when Direct <= OTA or no cheaper OTA)
        direct_only_deal = FlightDeal(
            itinerary=vie,
            booking_options=[options[0]],  # Austrian Direct €289
            google_flights_url=gf_url,
        )
        self.assertEqual(
            build_subject(direct_only_deal),
            "[FLIGHT DEAL] Vienna (VIE) -> Bangkok (BKK) | €289 | Aug 3, 2027 (Direct)",
        )

        # Case 2: Direct + cheaper OTA -> (Direct & OTA) with best price €279
        both_deal = FlightDeal(
            itinerary=vie,
            booking_options=options,
            google_flights_url=gf_url,
            previous_alerted_price=305.0,
        )
        self.assertEqual(
            build_subject(both_deal),
            "[FLIGHT DEAL] Vienna (VIE) -> Bangkok (BKK) | €279 | Aug 3, 2027 (Direct & OTA)",
        )

        # Case 3: OTA only -> (OTA)
        ota_only_deal = FlightDeal(
            itinerary=vie,
            booking_options=[
                BookingOption(
                    provider="Expedia <script>alert(1)</script>",
                    price=295.0,
                    source_type=SourceType.TRUSTED_OTA,
                    source_tag=TAG_TRUSTED_OTA,
                    baggage_info=["1 free carry-on"],
                    primary_url="https://www.expedia.com/book",
                    fallback_url=gf_url,
                    requires_post=False,
                )
            ],
            google_flights_url=gf_url,
        )
        self.assertEqual(
            build_subject(ota_only_deal),
            "[FLIGHT DEAL] Vienna (VIE) -> Bangkok (BKK) | €295 | Aug 3, 2027 (OTA)",
        )

        html_body = render_email_html(both_deal)
        text_body = render_email_text(both_deal)
        for body in (html_body, text_body):
            self.assertIn("Vienna", body)
            self.assertIn("VIE", body)
            self.assertIn("Bangkok", body)
            self.assertIn("BKK", body)
            self.assertIn("Aug 3, 2027", body)
            self.assertIn("Austrian Airlines", body)
            self.assertIn("Thai Airways", body)
            self.assertIn("OS 891", body)
            self.assertIn("TG 921", body)
            self.assertIn("DOH", body)
            self.assertIn("15h", body)
            self.assertIn("Book Ticket Here", body)
            self.assertIn("Direct from Airline (Recommended)", body)
            self.assertIn("Trusted Third-Party Site (OTA)", body)

        self.assertIn(gf_url or "", text_body)
        self.assertIn(html.escape(gf_url or "", quote=True), html_body)

        # Verify dynamic strings are escaped in HTML
        escaped_html = render_email_html(ota_only_deal)
        self.assertNotIn("<script>alert(1)</script>", escaped_html)
        self.assertIn("&lt;script&gt;alert(1)&lt;/script&gt;", escaped_html)

    def test_end_to_end_pipeline_two_step_dedup_and_smtp_failure_safety(self) -> None:
        with tempfile.TemporaryDirectory() as tmpdir:
            seen_path = Path(tmpdir) / "seen_deals.json"
            config = AppConfig(
                serpapi_key="test_key",
                gmail_user="sender@gmail.com",
                gmail_app_password="app_password",
                recipient_email=DEFAULT_RECIPIENT_EMAIL,
                seen_deals_file=seen_path,
                origin_batches={"test_origins": ["AMS", "VIE", "ATH", "SKG"]},
                destination_batches={"test_dests": ["BKK", "DMK"]},
                search_dates=["2027-08-03"],
            )

            query_key = ("2027-08-03", "AMS,VIE,ATH,SKG", "BKK,DMK")
            step1_payload = clone_fixture(STEP1_DISCOVERY_RESPONSE)
            # Keep only VIE (€289) and FRA (€320) & MUC (€450) in Step 1 so only 1 token qualifies
            step1_payload["other_flights"] = [step1_payload["other_flights"][1]]

            client = MockSerpApiClient(
                step1_by_query={query_key: step1_payload},
                step2_by_token={"tok_vie_bkk_289": clone_fixture(STEP2_BOOKING_DIRECT_AND_OTA)},
            )
            store = SeenDealsStore(seen_path)

            # 1. Simulate SMTP failure: Step 2 runs, alert fails, seen_deals.json MUST NOT be updated
            failing_notifier = MockNotifier(should_fail=True)
            fail_summary = run_flight_check(config, client, store, failing_notifier)
            self.assertEqual(fail_summary.step1_calls, 1)
            self.assertEqual(fail_summary.step2_calls, 1)
            self.assertEqual(fail_summary.alerts_sent, 0)
            self.assertEqual(fail_summary.alerts_failed, 1)
            self.assertEqual(client.step2_calls, ["tok_vie_bkk_289"])
            self.assertEqual(SeenDealsStore(seen_path)._records, {})

            # 2. Successful SMTP send: alert succeeds and persists €279 (Expedia.de best qualifying price)
            client2 = MockSerpApiClient(
                step1_by_query={query_key: step1_payload},
                step2_by_token={"tok_vie_bkk_289": clone_fixture(STEP2_BOOKING_DIRECT_AND_OTA)},
            )
            ok_notifier = MockNotifier(should_fail=False)
            ok_summary = run_flight_check(config, client2, store, ok_notifier)
            self.assertEqual(ok_summary.alerts_sent, 1)
            self.assertEqual(ok_summary.alerts_failed, 0)
            self.assertEqual(len(ok_notifier.sent_deals), 1)
            self.assertEqual(ok_notifier.sent_deals[0].best_price, 279.0)

            itins = extract_qualifying_itineraries(step1_payload, "2027-08-03")
            vie_key = build_itinerary_key(itins[0])
            self.assertEqual(SeenDealsStore(seen_path).get_previous_price(vie_key), 279.0)

            # 3. Re-run with small drop (€271 -> only €8 drop): pre-Step-2 dedup skips Step 2 completely!
            smaller_drop_step1 = clone_fixture(step1_payload)
            smaller_drop_step1["best_flights"][0]["price"] = 271
            client3 = MockSerpApiClient(
                step1_by_query={query_key: smaller_drop_step1},
                step2_by_token={"tok_vie_bkk_289": clone_fixture(STEP2_BOOKING_DIRECT_AND_OTA)},
            )
            notifier3 = MockNotifier()
            recheck_summary = run_flight_check(config, client3, SeenDealsStore(seen_path), notifier3)
            self.assertEqual(recheck_summary.step1_calls, 1)
            self.assertEqual(recheck_summary.step2_calls, 0)
            self.assertEqual(recheck_summary.skipped_dedup, 1)
            self.assertEqual(recheck_summary.alerts_sent, 0)

            # 4. Re-run where Step 1 dropped €15 via untrusted Gotogate (€264), while qualifying
            #    booking option stays €275 (only €4 drop): post-Step-2 dedup suppresses re-alert!
            untrusted_drop_step1 = clone_fixture(step1_payload)
            untrusted_drop_step1["best_flights"][0]["price"] = 264
            step2_only_4_drop = clone_fixture(STEP2_BOOKING_DIRECT_AND_OTA)
            step2_only_4_drop["booking_options"][1]["together"]["price"] = 275  # Expedia.de €275
            client4 = MockSerpApiClient(
                step1_by_query={query_key: untrusted_drop_step1},
                step2_by_token={"tok_vie_bkk_289": step2_only_4_drop},
            )
            notifier4 = MockNotifier()
            post_dedup_summary = run_flight_check(config, client4, SeenDealsStore(seen_path), notifier4)
            self.assertEqual(post_dedup_summary.step2_calls, 1)
            self.assertEqual(post_dedup_summary.skipped_dedup, 1)
            self.assertEqual(post_dedup_summary.alerts_sent, 0)

    def test_load_config_env_aliases_and_dotenv_loading(self) -> None:
        with tempfile.TemporaryDirectory() as tmpdir:
            env_path = Path(tmpdir) / ".env"
            env_path.write_text(
                "\n".join(
                    [
                        "# comment line",
                        "export SERPAPI_KEY='secret_serp'",
                        'SMTP_USER="alias@gmail.com"',
                        "SMTP_PASSWORD=abcd efgh ijkl mnop",
                    ]
                ),
                encoding="utf-8",
            )
            with patch.dict("os.environ", {}, clear=True):
                cfg = load_config(env_file=env_path)
                self.assertEqual(cfg.serpapi_key, "secret_serp")
                self.assertEqual(cfg.gmail_user, "alias@gmail.com")
                self.assertEqual(cfg.gmail_app_password, "abcd efgh ijkl mnop")
                self.assertEqual(cfg.recipient_email, DEFAULT_RECIPIENT_EMAIL)


if __name__ == "__main__":
    unittest.main()
